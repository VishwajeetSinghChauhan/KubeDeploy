"""Phase 7I-2 security hardening and restricted hosting trust-boundary tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.core.encryption import encrypt_env_value  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.service import Service  # noqa: E402
from app.services.ci_poller import CIPollingManager  # noqa: E402
from tests.test_phase4b_unit import (  # noqa: E402
    _create_sqlite_session_factory,
    _seed_sample_entities,
)


def test_public_health_strips_infra_and_system_info_requires_auth_and_admin(monkeypatch):
    engine, session_factory = _create_sqlite_session_factory()
    fernet_key = Fernet.generate_key().decode("ascii")
    db = session_factory()
    try:
        dev1, _dev2, admin, _proj, _svc = _seed_sample_entities(db, fernet_key)
        admin_id, admin_name = admin.id, admin.username
        dev_id, dev_name = dev1.id, dev1.username
    finally:
        db.close()

    def _override_db():
        db_req = session_factory()
        try:
            yield db_req
        finally:
            db_req.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        with TestClient(app) as client:
            r_health = client.get("/health")
            assert r_health.status_code == 200
            hb = r_health.json()
            assert hb["status"] == "healthy"
            assert hb["cluster"] == "devops-platform"
            assert "storage_path" not in hb
            assert "database_engine" not in hb

            # Unauthenticated system-info rejected
            assert client.get("/api/v1/system/info").status_code == 401

            # Developer gets sanitized metadata without storage_path
            dev_tok = create_access_token(subject=dev_name, user_id=dev_id, role="developer")
            r_dev = client.get("/api/v1/system/info", headers={"Authorization": f"Bearer {dev_tok}"})
            assert r_dev.status_code == 200
            assert r_dev.json()["storage_path"] is None
            assert r_dev.json()["database_engine"] == "PostgreSQL 16"

            # Admin gets storage_path
            adm_tok = create_access_token(subject=admin_name, user_id=admin_id, role="admin")
            r_adm = client.get("/api/v1/system/info", headers={"Authorization": f"Bearer {adm_tok}"})
            assert r_adm.status_code == 200
            assert r_adm.json()["storage_path"] == str(settings.BUILDS_DIR)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_production_mode_rejects_insecure_defaults_and_blocks_public_registration(monkeypatch):
    # Insecure SECRET_KEY rejected
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "SECRET_KEY", "dev-secret-key-change-in-production-32bytesmin")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        settings.validate_production_security()

    # Insecure POSTGRES_PASSWORD rejected
    monkeypatch.setattr(settings, "SECRET_KEY", "a" * 48)
    monkeypatch.setattr(settings, "POSTGRES_PASSWORD", "placeholder_pass")
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        settings.validate_production_security()

    # Missing/invalid ENV_ENCRYPTION_KEY rejected
    monkeypatch.setattr(settings, "POSTGRES_PASSWORD", "strong_runtime_pass_99")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", None)
    with pytest.raises(RuntimeError, match="ENV_ENCRYPTION_KEY"):
        settings.validate_production_security()

    # Valid production config passes
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    settings.validate_production_security()

    # Public registration automatically disabled in production
    assert settings.is_public_registration_enabled is False
    with TestClient(app) as client:
        r_reg = client.post(
            "/api/v1/auth/register",
            json={"username": "stranger9", "email": "s9@example.com", "password": "Password123"},
        )
        assert r_reg.status_code == 403


def test_restricted_hosting_enforces_repo_allowlist_trusted_users_and_metrics_access(monkeypatch):
    engine, session_factory = _create_sqlite_session_factory()
    fernet_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", fernet_key)

    db = session_factory()
    try:
        from app.models.project import Project

        dev1, _dev2, admin, proj, _svc = _seed_sample_entities(db, fernet_key)
        admin_id, admin_name = admin.id, admin.username
        dev_id, dev_name = dev1.id, dev1.username
        proj_id = proj.id

        admin_proj = Project(owner_id=admin_id, name="admproj", namespace="proj-admproj")
        db.add(admin_proj)
        db.flush()
        admin_proj_id = admin_proj.id

        bad_svc = Service(
            project_id=admin_proj.id,
            name="untrusted-svc",
            git_provider="github",
            git_repo_url="https://github.com/untrusted-org/evil-repo",
            git_branch="main",
            dockerfile_path="./Dockerfile",
            internal_port=8000,
            target_port=80,
            health_path="/health",
            replicas=1,
            auto_deploy_enabled=True,
            auto_deploy_mode="both",
            webhook_secret_encrypted=encrypt_env_value("whsec_test_value_123"),
        )
        db.add(bad_svc)
        db.commit()
        bad_svc_id = bad_svc.id
        dev_proj_id = proj_id
    finally:
        db.close()

    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(
        settings,
        "ALLOWED_GIT_REPOSITORIES",
        "VishwajeetSinghChauhan/user-service-demo,VishwajeetSinghChauhan/product-service-demo,VishwajeetSinghChauhan/notification-service",
    )
    monkeypatch.setattr(settings, "TRUSTED_DEPLOY_USERS", "")

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        adm_tok = create_access_token(subject=admin_name, user_id=admin_id, role="admin")
        dev_tok = create_access_token(subject=dev_name, user_id=dev_id, role="developer")
        with TestClient(app) as client:
            # 1. Untrusted developer blocked in production from registering/deploying
            r_untrusted_reg = client.post(
                f"/api/v1/projects/{dev_proj_id}/services",
                headers={"Authorization": f"Bearer {dev_tok}"},
                json={
                    "name": "any-app",
                    "git_repo_url": "https://github.com/VishwajeetSinghChauhan/notification-service",
                },
            )
            assert r_untrusted_reg.status_code == 403

            # 2. Admin blocked from registering unapproved repository
            r_bad_repo = client.post(
                f"/api/v1/projects/{admin_proj_id}/services",
                headers={"Authorization": f"Bearer {adm_tok}"},
                json={
                    "name": "evil-app",
                    "git_repo_url": "https://github.com/untrusted-org/evil-repo",
                },
            )
            assert r_bad_repo.status_code == 403

            # 3. Admin allowed to register approved demo repository
            r_good_repo = client.post(
                f"/api/v1/projects/{admin_proj_id}/services",
                headers={"Authorization": f"Bearer {adm_tok}"},
                json={
                    "name": "notif-app",
                    "git_repo_url": "https://github.com/VishwajeetSinghChauhan/notification-service",
                },
            )
            assert r_good_repo.status_code == 201

            # 4. Admin blocked from triggering deployment on existing unapproved service
            r_bad_dep = client.post(
                f"/api/v1/services/{bad_svc_id}/deploy",
                headers={"Authorization": f"Bearer {adm_tok}"},
            )
            assert r_bad_dep.status_code == 422

            # 5. Webhook rejected cleanly when service repository violates allowlist
            wh_body = json.dumps({"ref": "refs/heads/main", "after": "a" * 40, "repository": {"full_name": "untrusted-org/evil-repo"}}).encode()
            sig = "sha256=" + hmac.new(b"whsec_test_value_123", wh_body, hashlib.sha256).hexdigest()
            r_wh = client.post(
                f"/api/v1/webhooks/github/{bad_svc_id}",
                content=wh_body,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "deliv-blocked-repo-1",
                    "X-Hub-Signature-256": sig,
                },
            )
            assert r_wh.status_code == 403

            # 6. Polling blocks unapproved repo without touching GitHub
            poller = CIPollingManager(session_factory=session_factory)
            outcomes = poller.run_poll_cycle(http_client=MagicMock(), force=True)
            assert outcomes.get(bad_svc_id) == "ERROR"

            # 7. /metrics blocks external/forwarded clients in production & supports bearer token
            assert client.get("/metrics", headers={"X-Forwarded-For": "203.0.113.5"}).status_code == 403
            monkeypatch.setattr(settings, "METRICS_AUTH_TOKEN", "prom_scrape_secret_token")
            assert client.get("/metrics").status_code == 403
            assert (
                client.get(
                    "/metrics",
                    headers={"Authorization": "Bearer prom_scrape_secret_token"},
                ).status_code
                == 200
            )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
