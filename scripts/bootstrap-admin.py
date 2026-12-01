import argparse
import getpass
import os
import sys
from pathlib import Path

# Add backend directory to sys.path so app modules are resolvable
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.database import SessionLocal, engine, Base
from app.models.user import User, UserRole
from app.core.security import get_password_hash

def bootstrap_admin(username: str, email: str, password: str | None = None) -> None:
    # Ensure database schema is initialized
    Base.metadata.create_all(bind=engine)

    # Prompt interactively if password not provided via argument or env var
    if not password:
        password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD")

    if not password:
        print(f"--- Bootstrapping Initial Admin Account: {username} ---")
        p1 = getpass.getpass("Enter password for Admin: ")
        p2 = getpass.getpass("Confirm password: ")
        if p1 != p2:
            print("Error: Passwords do not match.", file=sys.stderr)
            sys.exit(1)
        if len(p1) < 8:
            print("Error: Password must be at least 8 characters long.", file=sys.stderr)
            sys.exit(1)
        password = p1

    db = SessionLocal()
    try:
        # Check if user already exists
        user = db.query(User).filter((User.username == username) | (User.email == email)).first()
        hashed = get_password_hash(password)

        if user:
            print(f"[IDEMPOTENT] User '{user.username}' exists. Ensuring role is ADMIN and updating password...")
            user.role = UserRole.ADMIN
            user.password_hash = hashed
            db.commit()
            print(f"[OK] Admin account '{user.username}' successfully updated.")
        else:
            print(f"Creating new Admin account '{username}' ({email})...")
            new_admin = User(
                username=username,
                email=email,
                password_hash=hashed,
                role=UserRole.ADMIN
            )
            db.add(new_admin)
            db.commit()
            print(f"[OK] Initial Admin account '{username}' successfully created.")
    except Exception as e:
        db.rollback()
        print(f"Error during bootstrap: {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        db.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Bootstrap the initial platform Admin account.")
    parser.add_argument("--username", default="admin", help="Admin username (default: admin)")
    parser.add_argument("--email", default="admin@devops.local", help="Admin email (default: admin@devops.local)")
    parser.add_argument("--password", default=None, help="Admin password (optional; prompts securely if omitted)")
    
    args = parser.parse_args()
    bootstrap_admin(args.username, args.email, args.password)
