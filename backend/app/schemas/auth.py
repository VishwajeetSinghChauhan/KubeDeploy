import re
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.models.user import UserRole

# RFC 5322 compliant practical email pattern
EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$")

class UserRegisterRequest(BaseModel):
    """Schema for public user registration.
    
    Strictly forbids extra fields (such as 'role') to prevent privilege escalation attacks.
    """
    model_config = ConfigDict(extra="forbid")

    username: str = Field(..., min_length=3, max_length=50, description="Alphanumeric username")
    email: str = Field(..., min_length=5, max_length=100, description="Valid user email address")
    password: str = Field(..., min_length=8, max_length=128, description="Strong account password")

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        clean_user = v.strip()
        if not re.match(r"^[a-zA-Z0-9_]+$", clean_user):
            raise ValueError("Username must contain only alphanumeric characters and underscores.")
        return clean_user

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        clean_email = v.strip().lower()
        if not EMAIL_REGEX.match(clean_email):
            raise ValueError("Invalid email address format.")
        return clean_email

    @field_validator("password")
    @classmethod
    def validate_password_complexity(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long.")
        if not re.search(r"[A-Z]", v):
            raise ValueError("Password must contain at least one uppercase letter.")
        if not re.search(r"[a-z]", v):
            raise ValueError("Password must contain at least one lowercase letter.")
        if not re.search(r"[0-9]", v):
            raise ValueError("Password must contain at least one numeric digit.")
        return v

class UserLoginRequest(BaseModel):
    """Schema for user credentials authentication."""
    model_config = ConfigDict(extra="ignore")

    username: str
    password: str

class UserResponse(BaseModel):
    """Sanitized user representation excluding password hashes and internal security metadata."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    role: UserRole
    created_at: datetime

class TokenResponse(BaseModel):
    """JWT Bearer token response payload."""
    access_token: str
    token_type: str = "bearer"
    user: UserResponse
