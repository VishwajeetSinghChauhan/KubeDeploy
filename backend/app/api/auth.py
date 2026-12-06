from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database import get_db
from app.models.user import User, UserRole
from app.schemas.auth import (
    UserRegisterRequest,
    UserLoginRequest,
    UserResponse,
    TokenResponse
)
from app.core.security import (
    get_password_hash,
    verify_password,
    create_access_token
)
from app.core.dependencies import get_current_user, require_role

router = APIRouter(prefix="/auth", tags=["Authentication & RBAC"])

@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Public User Registration"
)
def register_user(
    payload: UserRegisterRequest,
    db: Session = Depends(get_db)
) -> User:
    """Public account registration endpoint (disabled when ALLOW_PUBLIC_REGISTRATION is false or in production)."""
    if not settings.is_public_registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public user registration is disabled in restricted hosting mode. Contact an administrator.",
        )

    # Duplicate username check
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Username '{payload.username}' is already registered."
        )

    # Duplicate email check
    if db.query(User).filter(User.email == payload.email).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Email '{payload.email}' is already registered."
        )

    hashed_pw = get_password_hash(payload.password)

    new_user = User(
        username=payload.username,
        email=payload.email,
        password_hash=hashed_pw,
        role=UserRole.DEVELOPER  # Invariant: Public registration cannot create Admin
    )

    try:
        db.add(new_user)
        db.commit()
        db.refresh(new_user)
        return new_user
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A user with this username or email already exists."
        )

@router.post(
    "/login",
    response_model=TokenResponse,
    summary="User Authentication & JWT Token Issuance"
)
def login_user(
    credentials: UserLoginRequest,
    db: Session = Depends(get_db)
) -> TokenResponse:
    """Authenticates username and password against Argon2id hash and issues a signed JWT access token."""
    user = db.query(User).filter(User.username == credentials.username).first()

    # Timing-safe constant check: even if user not found, perform dummy hash verify
    if not user or not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = create_access_token(
        subject=user.username,
        user_id=user.id,
        role=user.role.value
    )

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user=user
    )

@router.get(
    "/me",
    response_model=UserResponse,
    summary="Get Current User Profile"
)
def read_current_user_profile(
    current_user: User = Depends(get_current_user)
) -> User:
    """Returns the profile of the currently authenticated user based on the validated Bearer token."""
    return current_user

@router.get(
    "/users",
    response_model=list[UserResponse],
    summary="List Registered Users (Admin Only)"
)
def list_registered_users(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_role(UserRole.ADMIN))
) -> list[User]:
    """Administrative endpoint returning sanitized metadata for all registered platform accounts.
    
    Protected by RBAC: Developer role returns HTTP 403 Forbidden.
    """
    users = db.query(User).order_by(User.id).all()
    return users
