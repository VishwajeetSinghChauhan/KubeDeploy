import sys
import time
from pathlib import Path

# Add backend directory to sys.path so app modules are resolvable
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import text, inspect
from app.database import engine, Base, SessionLocal
from app.models.user import User, UserRole
from app.core.security import get_password_hash, verify_password

def run_verification():
    print("[1/5] Testing database connectivity via SQLAlchemy URL.create()...")
    start = time.time()
    with engine.connect() as conn:
        result = conn.execute(text("SELECT version();")).scalar()
        print(f"      Connected successfully: {result[:50]}...")

    print("[2/5] Creating database tables (Base.metadata.create_all)...")
    Base.metadata.create_all(bind=engine)
    
    inspector = inspect(engine)
    tables = inspector.get_table_names()
    assert "users" in tables, f"Expected 'users' table in {tables}"
    print(f"      Verified table 'users' exists. Current tables: {tables}")

    print("[3/5] Verifying 'users' table columns and schema...")
    columns = {col["name"]: col["type"] for col in inspector.get_columns("users")}
    expected_cols = ["id", "username", "email", "password_hash", "role", "created_at"]
    for col in expected_cols:
        assert col in columns, f"Column '{col}' missing from 'users' table"
    print(f"      Verified all required columns: {list(columns.keys())}")

    print("[4/5] Testing pwdlib with Argon2 password hashing...")
    plain = "TestPassword_12345!"
    hashed = get_password_hash(plain)
    assert hashed.startswith("$argon2id$"), f"Hash does not use argon2id algorithm: {hashed[:15]}..."
    assert verify_password(plain, hashed), "Password verification failed"
    assert not verify_password("WrongPassword!", hashed), "Invalid password accepted"
    print(f"      Argon2id hash verified successfully: {hashed[:30]}...")

    print("[5/5] Testing transactional session insert and rollback/delete...")
    db = SessionLocal()
    try:
        # Check if test user exists
        existing = db.query(User).filter(User.username == "__test_verification_user__").first()
        if existing:
            db.delete(existing)
            db.commit()

        test_user = User(
            username="__test_verification_user__",
            email="test_verify@devops.local",
            password_hash=hashed,
            role=UserRole.ADMIN
        )
        db.add(test_user)
        db.commit()
        db.refresh(test_user)
        assert test_user.id is not None
        assert test_user.role == UserRole.ADMIN
        print(f"      Inserted and read test user: ID={test_user.id}, Role={test_user.role.value}")
        
        # Cleanup test user
        db.delete(test_user)
        db.commit()
        print("      Cleaned up test user successfully.")
    finally:
        db.close()

    elapsed = round(time.time() - start, 2)
    print(f"\n[OK] All database, schema, and Argon2 verifications passed in {elapsed}s.")

if __name__ == "__main__":
    try:
        run_verification()
    except Exception as e:
        print(f"\n[FAIL] Verification error: {e}", file=sys.stderr)
        sys.exit(1)
