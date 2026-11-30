from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

# Initialize PasswordHash using Argon2id hasher
password_hash_engine = PasswordHash((Argon2Hasher(),))

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verifies a plain-text password against an Argon2 password hash."""
    return password_hash_engine.verify(plain_password, hashed_password)

def get_password_hash(password: str) -> str:
    """Generates an Argon2id password hash for persistent storage."""
    return password_hash_engine.hash(password)
