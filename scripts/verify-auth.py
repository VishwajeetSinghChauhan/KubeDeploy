import asyncio
import sys
import time
from pathlib import Path
import importlib.util

# Add backend directory to sys.path so app modules are resolvable
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

# Dynamic import for scripts/bootstrap-admin.py (handles hyphen in filename)
bootstrap_path = Path(__file__).resolve().parent / "bootstrap-admin.py"
spec = importlib.util.spec_from_file_location("bootstrap_admin_mod", str(bootstrap_path))
if spec is None or spec.loader is None:
    raise ImportError(f"Cannot load module from {bootstrap_path}")
bootstrap_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap_mod)
bootstrap_admin = bootstrap_mod.bootstrap_admin

import httpx
from app.main import app
from app.database import SessionLocal, engine, Base
from app.models.user import User
from app.core.security import decode_access_token

async def run_bounded_auth_tests_async():
    print("=== Starting Bounded Authentication & RBAC Verification ===")
    start_time = time.time()
    
    # 1. Initialize schema
    Base.metadata.create_all(bind=engine)
    
    # Use httpx.AsyncClient with ASGITransport for bounded non-blocking execution
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", timeout=5.0) as client:

        # 2. Public /health check
        print("\n[Test 1] Public unauthenticated /health endpoint...")
        res = await client.get("/health")
        assert res.status_code == 200, f"Expected 200, got {res.status_code}"
        health_data = res.json()
        assert health_data["status"] == "healthy"
        print("         Passed: /health is open and healthy.")

        # 3. Bootstrap Admin User
        print("\n[Test 2] Idempotent Admin Bootstrap...")
        admin_user = "platform_admin_test"
        admin_email = "admin_test@devops.local"
        admin_pass = "AdminSecretPass123!"
        bootstrap_admin(username=admin_user, email=admin_email, password=admin_pass)
        print("         Passed: Admin bootstrap created successfully.")

        dev_user = "test_dev_auth_user"
        dev_email = "dev_auth@devops.local"
        dev_pass = "DeveloperPass123!"

        # Clean up prior test users if left behind
        cleanup_db = SessionLocal()
        try:
            cleanup_db.query(User).filter(User.username.in_([dev_user, "duplicate_user"])).delete(synchronize_session=False)
            cleanup_db.commit()
        finally:
            cleanup_db.close()

        # 4. Public Registration (Developer role)
        print("\n[Test 3] Public Registration (POST /api/v1/auth/register)...")
        reg_payload = {
            "username": dev_user,
            "email": dev_email,
            "password": dev_pass
        }
        res = await client.post("/api/v1/auth/register", json=reg_payload)
        assert res.status_code == 201, f"Expected 201, got {res.status_code}: {res.text}"
        user_data = res.json()
        assert user_data["username"] == dev_user
        assert user_data["role"] == "developer", f"Expected developer, got {user_data['role']}"
        assert "password_hash" not in user_data, "Security leak: password_hash returned in response!"
        print("         Passed: Registered developer, password_hash excluded.")

        # 5. Role Escalation Attack Prevention (extra='forbid')
        print("\n[Test 4] Role Escalation Prevention (attempting to submit role='admin')...")
        hack_payload = {
            "username": "hacker_user",
            "email": "hacker@devops.local",
            "password": "HackerPass123!",
            "role": "admin"
        }
        res = await client.post("/api/v1/auth/register", json=hack_payload)
        assert res.status_code == 422, f"Expected 422 validation error, got {res.status_code}: {res.text}"
        print("         Passed: Extra 'role' parameter strictly rejected with 422.")

        # 6. Duplicate Username Rejection
        print("\n[Test 5] Duplicate Username Rejection (HTTP 409 Conflict)...")
        dup_user_payload = {
            "username": dev_user,
            "email": "another_email@devops.local",
            "password": "AnotherPass123!"
        }
        res = await client.post("/api/v1/auth/register", json=dup_user_payload)
        assert res.status_code == 409, f"Expected 409, got {res.status_code}: {res.text}"
        assert "already registered" in res.json()["detail"].lower()
        print("         Passed: Duplicate username rejected with 409 Conflict.")

        # 7. Duplicate Email Rejection
        print("\n[Test 6] Duplicate Email Rejection (HTTP 409 Conflict)...")
        dup_email_payload = {
            "username": "unique_username_999",
            "email": dev_email,
            "password": "AnotherPass123!"
        }
        res = await client.post("/api/v1/auth/register", json=dup_email_payload)
        assert res.status_code == 409, f"Expected 409, got {res.status_code}: {res.text}"
        assert "already registered" in res.json()["detail"].lower()
        print("         Passed: Duplicate email rejected with 409 Conflict.")

        # 8. Login & JWT Issuance
        print("\n[Test 7] Developer Login (POST /api/v1/auth/login)...")
        login_payload = {
            "username": dev_user,
            "password": dev_pass
        }
        res = await client.post("/api/v1/auth/login", json=login_payload)
        assert res.status_code == 200, f"Expected 200, got {res.status_code}: {res.text}"
        token_data = res.json()
        assert "access_token" in token_data
        dev_token = token_data["access_token"]
        
        # Decode token claims
        claims = decode_access_token(dev_token)
        assert claims["sub"] == dev_user
        assert claims["role"] == "developer"
        assert "exp" in claims
        print("         Passed: Issued valid JWT containing developer claims.")

        # 9. Invalid Credentials Rejection
        print("\n[Test 8] Invalid Credentials Rejection...")
        res = await client.post("/api/v1/auth/login", json={"username": dev_user, "password": "WrongPassword!"})
        assert res.status_code == 401, f"Expected 401, got {res.status_code}"
        assert res.json()["detail"] == "Invalid username or password."
        print("         Passed: Generic timing-safe 401 on bad password.")

        # 10. Protected Current User (/api/v1/auth/me)
        print("\n[Test 9] Current User Profile (GET /api/v1/auth/me)...")
        # With token
        res = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {dev_token}"})
        assert res.status_code == 200, f"Expected 200, got {res.status_code}"
        assert res.json()["username"] == dev_user
        assert res.json()["role"] == "developer"
        
        # Without token
        res_no_token = await client.get("/api/v1/auth/me")
        assert res_no_token.status_code == 401, f"Expected 401, got {res_no_token.status_code}"
        print("         Passed: /me authenticated with Bearer token; 401 without token.")

        # 11. RBAC Guard: Developer attempts Admin endpoint
        print("\n[Test 10] RBAC: Developer Access to Admin Directory (/api/v1/auth/users)...")
        res = await client.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {dev_token}"})
        assert res.status_code == 403, f"Expected 403 Forbidden, got {res.status_code}: {res.text}"
        assert "access denied" in res.json()["detail"].lower()
        print("         Passed: Developer receives HTTP 403 Forbidden.")

        # 12. RBAC Guard: Admin accesses Admin endpoint
        print("\n[Test 11] RBAC: Admin Access to Admin Directory (/api/v1/auth/users)...")
        admin_login = await client.post("/api/v1/auth/login", json={"username": admin_user, "password": admin_pass})
        assert admin_login.status_code == 200
        admin_token = admin_login.json()["access_token"]
        
        res = await client.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {admin_token}"})
        assert res.status_code == 200, f"Expected 200 OK, got {res.status_code}: {res.text}"
        users_list = res.json()
        assert isinstance(users_list, list)
        assert len(users_list) >= 1
        for u in users_list:
            assert "password_hash" not in u
        print(f"         Passed: Admin retrieved {len(users_list)} registered users with zero password_hash leaks.")

        # 13. Cleanup Test Users
        print("\n[Cleanup] Removing temporary test accounts from PostgreSQL...")
        db = SessionLocal()
        try:
            db.query(User).filter(User.username.in_([dev_user, admin_user])).delete(synchronize_session=False)
            db.commit()
            print("         Passed: Test accounts cleaned up cleanly.")
        finally:
            db.close()

        elapsed = round(time.time() - start_time, 2)
        print(f"\n=== [SUCCESS] All 11 Bounded Auth & RBAC Verifications Passed in {elapsed}s ===")

if __name__ == "__main__":
    try:
        asyncio.run(run_bounded_auth_tests_async())
    except Exception as e:
        print(f"\n[FAIL] Test failure: {e}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        sys.exit(1)
