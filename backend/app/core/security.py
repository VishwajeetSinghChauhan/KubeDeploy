from datetime import datetime, timedelta, timezone
from typing import Any, Optional
import jwt
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from app.config import settings

# Initialize PasswordHash using Argon2id hasher
password_hash_engine = PasswordHash((Argon2Hasher(),))

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plain-text password against an Argon2 password hash."""
    return password_hash_engine.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    """Generates an Argon2id password hash for persistent storage."""
    return password_hash_engine.hash(password)

def create_access_token(subject: str, user_id: int, role: str, expires_delta: Optional[timedelta] = None) -> str:
    """Creates a signed JWT access token containing user identity and role claims."""
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    
    payload: dict[str, Any] = {
        "sub": subject,
        "uid": user_id,
        "role": role,
        "exp": expire,
        "iat": datetime.now(timezone.utc)
    }
    encoded_jwt = jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt

def decode_access_token(token: str) -> dict[str, Any]:
    """Decodes and validates a JWT access token signature and expiration timestamp.
    
    Raises:
        jwt.ExpiredSignatureError: When the token expiration timestamp has passed.
        jwt.InvalidTokenError: When the token signature or format is invalid.
    """
    decoded = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    return decoded
