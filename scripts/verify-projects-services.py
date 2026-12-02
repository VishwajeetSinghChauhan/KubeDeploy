import asyncio
import json
import sys
import time
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND_DIR))

import httpx
from sqlalchemy import text

from app.config import settings
from app.core.encryption import (
    EncryptionConfigError,
    SecretDecryptionError,
    decrypt_env_value,
    decrypt_service_env_vars,
    encrypt_env_value,
)
from app.core.security import get_password_hash
from app.database import SessionLocal, engine
from app.main import app
from app.models import Project, Service, User, UserRole

TEST_USERNAMES = ["__test_day3_admin__", "__test_day3_dev_a__", "__test_day3_dev_b__"]


def cleanup_test_records() -> None:
    """Deletes ONLY records created by this verification script; never touches real accounts."""
    db = SessionLocal()
    try:
        test_users = db.query(User).filter(User.username.in_(TEST_USERNAMES)).all()
        test_user_ids = [u.id for u in test_users]
        if test_user_ids:
            test_projects = db.query(Project).filter(Project.owner_id.in_(test_user_ids)).all()
            test_project_ids = [p.id for p in test_projects]
            if test_project_ids:
                db.query(Service).filter(Service.project_id.in_(test_project_ids)).delete(
                    synchronize_session=False
                )
                db.query(Project).filter(Project.id.in_(test_project_ids)).delete(
                    synchronize_session=False
                )
            db.query(User).filter(User.id.in_(test_user_ids)).delete(synchronize_session=False)
            db.commit()
    finally:
        db.close()


async def run_verifications() -> None:
    print("=== Starting Bounded Day 3 Projects & Services Verification ===")
    start_time = time.time()

    cleanup_test_records()

    db = SessionLocal()
    try:
        initial_user_count = db.query(User).count()
        print(f"[Setup] Existing users preserved: count={initial_user_count}")

        admin_user = User(
            username="__test_day3_admin__",
            email="test_day3_admin@devops.local",
            password_hash=get_password_hash("AdminTestPass123!"),
            role=UserRole.ADMIN,
        )
        dev_a = User(
            username="__test_day3_dev_a__",
            email="test_day3_deva@devops.local",
            password_hash=get_password_hash("DevATestPass123!"),
            role=UserRole.DEVELOPER,
        )
        dev_b = User(
            username="__test_day3_dev_b__",
            email="test_day3_devb@devops.local",
            password_hash=get_password_hash("DevBTestPass123!"),
            role=UserRole.DEVELOPER,
        )
        db.add_all([admin_user, dev_a, dev_b])
        db.commit()
    finally:
        db.close()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver", timeout=5.0
    ) as client:
        # 1. Health & Auth preservation
        print("\n[Test 1] Public /health & Auth preservation...")
        r = await client.get("/health")
        assert r.status_code == 200
        assert (await client.get("/api/v1/projects")).status_code == 401
        assert (await client.get("/api/v1/services")).status_code == 401

        admin_tok = (
            await client.post(
                "/api/v1/auth/login",
                json={"username": "__test_day3_admin__", "password": "AdminTestPass123!"},
            )
        ).json()["access_token"]
        dev_a_tok = (
            await client.post(
                "/api/v1/auth/login",
                json={"username": "__test_day3_dev_a__", "password": "DevATestPass123!"},
            )
        ).json()["access_token"]
        dev_b_tok = (
            await client.post(
                "/api/v1/auth/login",
                json={"username": "__test_day3_dev_b__", "password": "DevBTestPass123!"},
            )
        ).json()["access_token"]

        assert (
            await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {dev_a_tok}"})
        ).status_code == 200
        assert (
            await client.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {dev_a_tok}"})
        ).status_code == 403
        assert (
            await client.get("/api/v1/auth/users", headers={"Authorization": f"Bearer {admin_tok}"})
        ).status_code == 200
        print("         Passed: /health, JWT /me, and RBAC /users preserved.")

        headers_a = {"Authorization": f"Bearer {dev_a_tok}"}
        headers_b = {"Authorization": f"Bearer {dev_b_tok}"}
        headers_admin = {"Authorization": f"Bearer {admin_tok}"}

        # 2. Project validation boundaries & CRUD
        print("\n[Test 2] Project validation boundaries (3-48 chars) & CRUD...")
        for bad_slug in ["a", "ab", "a" + "b" * 47 + "c", "MyApp", "my_app", "-app", "app-"]:
            bad_res = await client.post(
                "/api/v1/projects", json={"name": bad_slug}, headers=headers_a
            )
            assert bad_res.status_code == 422, f"Slug '{bad_slug}' should fail 422, got {bad_res.status_code}"

        # 3-char minimum boundary
        r_min = await client.post(
            "/api/v1/projects",
            json={"name": "app", "description": "Min length project"},
            headers=headers_a,
        )
        assert r_min.status_code == 201, r_min.text
        proj_min = r_min.json()
        assert proj_min["namespace"] == "proj-app"

        # 48-char maximum boundary
        max_slug = "a" + "b" * 46 + "c"
        r_max = await client.post(
            "/api/v1/projects", json={"name": max_slug}, headers=headers_a
        )
        assert r_max.status_code == 201, r_max.text
        assert len(r_max.json()["namespace"]) == 53 <= 63

        # Duplicate project 409
        r_dup = await client.post("/api/v1/projects", json={"name": "app"}, headers=headers_a)
        assert r_dup.status_code == 409

        # Immutable name/namespace on PATCH
        r_bad_patch = await client.patch(
            f"/api/v1/projects/{proj_min['id']}",
            json={"name": "renamed", "description": "updated"},
            headers=headers_a,
        )
        assert r_bad_patch.status_code == 422

        r_patch = await client.patch(
            f"/api/v1/projects/{proj_min['id']}",
            json={"description": "Updated description"},
            headers=headers_a,
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["description"] == "Updated description"
        assert r_patch.json()["namespace"] == "proj-app"

        # No project DELETE in Day 3
        r_del_proj = await client.delete(
            f"/api/v1/projects/{proj_min['id']}", headers=headers_a
        )
        assert r_del_proj.status_code == 405
        print("         Passed: 3-48 char boundaries, immutable namespace, 409 duplicate, PATCH, no DELETE.")

        # 3. Service validation & CRUD + Fernet encryption
        print("\n[Test 3] Service contract validation, CRUD & Fernet encryption...")
        invalid_services = [
            {"name": "svc", "git_provider": "gitlab", "git_repo_url": "https://gitlab.com/org/repo"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "http://github.com/org/repo"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "ssh://git@github.com/org/repo"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "file:///etc/passwd"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "dockerfile_path": "../../Dockerfile"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "git_branch": "main..bad"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "internal_port": 70000},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "health_path": "health"},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "replicas": 0},
            {"name": "svc", "git_provider": "github", "git_repo_url": "https://github.com/org/repo", "replicas": 4},
            {
                "name": "svc",
                "git_provider": "github",
                "git_repo_url": "https://github.com/org/repo",
                "env_vars": [{"key": "API_SECRET", "value": "********", "is_secret": True}],
            },
        ]
        for bad_svc in invalid_services:
            res_bad = await client.post(
                f"/api/v1/projects/{proj_min['id']}/services", json=bad_svc, headers=headers_a
            )
            assert res_bad.status_code == 422, f"Expected 422 for {bad_svc}, got {res_bad.status_code}: {res_bad.text}"

        # Register User Service, Product Service, and Custom Service
        secret_plaintext = "SuperSecretValue_98765!"
        r_user_svc = await client.post(
            f"/api/v1/projects/{proj_min['id']}/services",
            json={
                "name": "user-service",
                "description": "FastAPI auth service",
                "git_provider": "github",
                "git_repo_url": "https://github.com/example-org/user-service",
                "git_branch": "main",
                "dockerfile_path": "./Dockerfile",
                "internal_port": 8000,
                "target_port": 80,
                "health_path": "/health",
                "replicas": 1,
                "env_vars": [
                    {"key": "JWT_SECRET", "value": secret_plaintext, "is_secret": False},
                    {"key": "APP_ENV", "value": "development", "is_secret": False},
                ],
            },
            headers=headers_a,
        )
        assert r_user_svc.status_code == 201, r_user_svc.text
        user_svc = r_user_svc.json()

        # Assert API masking even though client sent is_secret=False on JWT_SECRET
        env_map = {e["key"]: e for e in user_svc["env_vars"]}
        assert env_map["JWT_SECRET"]["is_secret"] is True
        assert env_map["JWT_SECRET"]["value"] == "********"
        assert env_map["APP_ENV"]["is_secret"] is False
        assert env_map["APP_ENV"]["value"] == "development"

        # Register Product Service and Custom Service
        r_prod_svc = await client.post(
            f"/api/v1/projects/{proj_min['id']}/services",
            json={
                "name": "product-service",
                "git_provider": "github",
                "git_repo_url": "https://github.com/example-org/product-service.git",
            },
            headers=headers_a,
        )
        assert r_prod_svc.status_code == 201

        r_custom_svc = await client.post(
            f"/api/v1/projects/{proj_min['id']}/services",
            json={
                "name": "custom-worker",
                "git_provider": "github",
                "git_repo_url": "https://github.com/example-org/custom-worker",
                "internal_port": 9000,
                "replicas": 3,
            },
            headers=headers_a,
        )
        assert r_custom_svc.status_code == 201

        # Duplicate service in same project -> 409
        r_dup_svc = await client.post(
            f"/api/v1/projects/{proj_min['id']}/services",
            json={
                "name": "user-service",
                "git_provider": "github",
                "git_repo_url": "https://github.com/example-org/user-service",
            },
            headers=headers_a,
        )
        assert r_dup_svc.status_code == 409
        print("         Passed: Contract validation, 3 services registered, duplicate 409, API masking.")

        # 4. Raw PostgreSQL encryption-at-rest, tamper & fail-closed checks
        print("\n[Test 4] Encryption at rest, tamper detection & PATCH secret preservation...")
        with engine.connect() as conn:
            raw_jsonb = conn.execute(
                text("SELECT env_vars FROM services WHERE id = :sid"),
                {"sid": user_svc["id"]},
            ).scalar()
        raw_dump = json.dumps(raw_jsonb)
        assert secret_plaintext not in raw_dump, "CRITICAL: Plaintext secret leaked into JSONB!"
        assert raw_jsonb["JWT_SECRET"]["is_secret"] is True
        assert raw_jsonb["JWT_SECRET"]["value"] is None
        orig_ciphertext = raw_jsonb["JWT_SECRET"]["ciphertext"]
        assert orig_ciphertext.startswith("enc:v1:")
        assert decrypt_service_env_vars(raw_jsonb) == {
            "JWT_SECRET": secret_plaintext,
            "APP_ENV": "development",
        }

        # Tamper detection
        tampered = orig_ciphertext[:-2] + ("AA" if not orig_ciphertext.endswith("AA") else "BB")
        try:
            decrypt_env_value(tampered)
            raise AssertionError("Tampered ciphertext must fail authentication!")
        except SecretDecryptionError:
            pass

        # Fail-closed when key missing/invalid
        saved_key = settings.ENV_ENCRYPTION_KEY
        try:
            settings.ENV_ENCRYPTION_KEY = None
            try:
                encrypt_env_value("should_fail")
                raise AssertionError("Missing ENV_ENCRYPTION_KEY must fail closed!")
            except EncryptionConfigError:
                pass
        finally:
            settings.ENV_ENCRYPTION_KEY = saved_key

        # Partial PATCH without env_vars preserves secret
        r_patch_rep = await client.patch(
            f"/api/v1/services/{user_svc['id']}",
            json={"replicas": 2},
            headers=headers_a,
        )
        assert r_patch_rep.status_code == 200
        assert r_patch_rep.json()["replicas"] == 2

        # Partial PATCH sending '********' preserves exact ciphertext & plaintext secret
        r_patch_mask = await client.patch(
            f"/api/v1/services/{user_svc['id']}",
            json={
                "internal_port": 8080,
                "env_vars": [
                    {"key": "JWT_SECRET", "value": "********", "is_secret": True},
                    {"key": "APP_ENV", "value": "staging", "is_secret": False},
                ],
            },
            headers=headers_a,
        )
        assert r_patch_mask.status_code == 200
        assert r_patch_mask.json()["internal_port"] == 8080

        with engine.connect() as conn:
            updated_jsonb = conn.execute(
                text("SELECT env_vars FROM services WHERE id = :sid"),
                {"sid": user_svc["id"]},
            ).scalar()
        assert updated_jsonb["JWT_SECRET"]["ciphertext"] == orig_ciphertext
        assert decrypt_service_env_vars(updated_jsonb) == {
            "JWT_SECRET": secret_plaintext,
            "APP_ENV": "staging",
        }
        print("         Passed: Fernet encryption at rest, tamper failure, fail-closed, secret preservation.")

        # 5. Complete ownership isolation & Admin access
        print("\n[Test 5] Ownership isolation (Dev B -> 403) & Admin visibility (200)...")
        pid = proj_min["id"]
        sid = user_svc["id"]

        assert (await client.get("/api/v1/projects", headers=headers_b)).json() == []
        assert (await client.get("/api/v1/services", headers=headers_b)).json() == []

        for method, path, body in [
            ("GET", f"/api/v1/projects/{pid}", None),
            ("PATCH", f"/api/v1/projects/{pid}", {"description": "hijack"}),
            ("POST", f"/api/v1/projects/{pid}/services", {"name": "evil", "git_repo_url": "https://github.com/a/b"}),
            ("GET", f"/api/v1/projects/{pid}/services", None),
            ("GET", f"/api/v1/services?project_id={pid}", None),
            ("GET", f"/api/v1/services/{sid}", None),
            ("PATCH", f"/api/v1/services/{sid}", {"replicas": 3}),
            ("DELETE", f"/api/v1/services/{sid}", None),
        ]:
            resp = await client.request(method, path, json=body, headers=headers_b)
            assert resp.status_code == 403, f"{method} {path} by Dev B expected 403, got {resp.status_code}"

        # Admin access across all endpoints (still masked)
        admin_projs = await client.get("/api/v1/projects", headers=headers_admin)
        assert admin_projs.status_code == 200
        assert any(p["id"] == pid for p in admin_projs.json())
        admin_proj_detail = await client.get(f"/api/v1/projects/{pid}", headers=headers_admin)
        assert admin_proj_detail.status_code == 200
        assert len(admin_proj_detail.json()["services"]) == 3
        admin_svc = await client.get(f"/api/v1/services/{sid}", headers=headers_admin)
        assert admin_svc.status_code == 200
        assert {e["key"]: e["value"] for e in admin_svc.json()["env_vars"]}["JWT_SECRET"] == "********"

        # Owner deletes custom-worker service
        del_resp = await client.delete(
            f"/api/v1/services/{r_custom_svc.json()['id']}", headers=headers_a
        )
        assert del_resp.status_code == 204
        assert (
            await client.get(f"/api/v1/services/{r_custom_svc.json()['id']}", headers=headers_a)
        ).status_code == 404
        print("         Passed: Developer B isolated (403 on all read/write); Admin read ok; service delete ok.")

    # Cleanup
    print("\n[Cleanup] Removing temporary test records...")
    cleanup_test_records()
    db_after = SessionLocal()
    try:
        final_user_count = db_after.query(User).count()
        assert final_user_count == initial_user_count, (
            f"User count mismatch! before={initial_user_count}, after={final_user_count}"
        )
        print(f"         Passed: Existing users preserved (count={final_user_count}).")
    finally:
        db_after.close()

    elapsed = round(time.time() - start_time, 2)
    print(f"\n=== [SUCCESS] All Day 3 Bounded Verifications Passed in {elapsed}s ===")


if __name__ == "__main__":
    try:
        asyncio.run(asyncio.wait_for(run_verifications(), timeout=30.0))
    except Exception as exc:
        print(f"\n[FAIL] Verification failed: {exc}", file=sys.stderr)
        try:
            cleanup_test_records()
        except Exception:
            pass
        sys.exit(1)
