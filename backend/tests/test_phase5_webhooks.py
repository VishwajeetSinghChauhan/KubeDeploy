import hashlib
import hmac
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.deployment import (  # noqa: E402
    Deployment,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.models.service import Service  # noqa: E402
from app.models.webhook_delivery import WebhookDelivery  # noqa: E402
from app.services import (  # noqa: E402
    deploy_pipeline,
    git_service,
    github_ci_service,
    webhook_service,
)
from app.services.github_ci_service import CIVerificationResult  # noqa: E402
from tests.test_phase4b_unit import (  # noqa: E402
    _create_sqlite_session_factory,
    _seed_sample_entities,
)


def _sign_payload(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _sample_push_payload(
    *,
    full_name: str = "VishwajeetSinghChauhan/user-service-demo",
    branch: str = "main",
    after: str = "a" * 40,
    timestamp: str = "2020-01-01T00:00:00Z",
) -> bytes:
    return json.dumps(
        {
            "ref": f"refs/heads/{branch}",
            "after": after,
            "repository": {
                "full_name": full_name,
                "clone_url": f"https://github.com/{full_name}.git",
                "html_url": f"https://github.com/{full_name}",
            },
            "head_commit": {
                "id": after,
                "message": "ci/cd automated commit",
                "timestamp": timestamp,
            },
        }
    ).encode("utf-8")


def test_webhook_secret_management_rbac_and_encryption(monkeypatch):
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, dev2, admin, _proj, svc = _seed_sample_entities(db, key)
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
        dev2_tok = create_access_token(dev2.username, dev2.id, dev2.role.value)
        admin_tok = create_access_token(admin.username, admin.id, admin.role.value)
    finally:
        db.close()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        assert client.get(f"/api/v1/services/{svc.id}/webhook").status_code == 401
        assert client.post(f"/api/v1/services/{svc.id}/webhook/secret").status_code == 401

        # Cross-tenant developer denied
        assert (
            client.get(
                f"/api/v1/services/{svc.id}/webhook",
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/services/{svc.id}/webhook/secret",
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )

        # Owner generates secret once; stored ciphertext in DB, never returned again
        r_sec = client.post(
            f"/api/v1/services/{svc.id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_sec.status_code == 200
        plaintext_secret = r_sec.json()["webhook_secret"]
        assert len(plaintext_secret) >= 32

        verify_db = session_factory()
        try:
            db_svc = verify_db.query(Service).filter(Service.id == svc.id).one()
            assert db_svc.webhook_secret_encrypted is not None
            assert db_svc.webhook_secret_encrypted.startswith("enc:v1:")
            assert plaintext_secret not in db_svc.webhook_secret_encrypted
        finally:
            verify_db.close()

        # Config and service GET responses never leak secret
        r_cfg = client.get(
            f"/api/v1/services/{svc.id}/webhook",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_cfg.status_code == 200
        assert r_cfg.json()["webhook_configured"] is True
        assert plaintext_secret not in r_cfg.text

        r_svc = client.get(
            f"/api/v1/services/{svc.id}",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_svc.status_code == 200
        assert plaintext_secret not in r_svc.text

        # Enable webhook auto-deploy explicitly, then revoke secret -> fails closed back to auto_deploy_enabled=False
        r_enable = client.patch(
            f"/api/v1/services/{svc.id}/webhook",
            json={"auto_deploy_enabled": True, "auto_deploy_mode": "webhook", "ci_required": True},
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_enable.status_code == 200
        assert r_enable.json()["auto_deploy_enabled"] is True

        r_revoke = client.delete(
            f"/api/v1/services/{svc.id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_revoke.status_code == 200
        assert r_revoke.json()["webhook_configured"] is False
        assert r_revoke.json()["auto_deploy_enabled"] is False
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_webhook_signature_validation_replay_events_rate_and_limits(monkeypatch):
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
    finally:
        db.close()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    enqueue_spy = MagicMock()
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", enqueue_spy)
    monkeypatch.setattr(
        github_ci_service,
        "verify_commit_ci_passed",
        lambda repo_url, commit_sha, http_client=None: CIVerificationResult(
            passed=True,
            status="PASSED",
            commit_sha=commit_sha,
            reason="Verified required checks passed.",
            check_summary={"test": "completed:success", "docker-build": "completed:success"},
        ),
    )

    try:
        client = TestClient(app)

        # Disabled auto-deploy returns 403
        raw_ok = _sample_push_payload()
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-run1-attempt1",
                    "X-Hub-Signature-256": _sign_payload("unused", raw_ok),
                },
            ).status_code
            == 403
        )

        # Generate secret and enable auto-deploy
        secret = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()["webhook_secret"]
        assert (
            client.patch(
                f"/api/v1/services/{svc_id}/webhook",
                json={"auto_deploy_enabled": True, "auto_deploy_mode": "webhook", "ci_required": True},
                headers={"Authorization": f"Bearer {dev1_tok}"},
            ).status_code
            == 200
        )

        # Unknown service returns 404
        assert (
            client.post(
                "/api/v1/webhooks/github/9999",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "unknown-svc-run1-attempt1",
                },
            ).status_code
            == 404
        )

        # Missing or invalid HMAC signature returns 401 AND does not poison delivery_id
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-run10-1",
                },
            ).status_code
            == 401
        )
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-run10-1",
                    "X-Hub-Signature-256": _sign_payload("wrong-secret", raw_ok),
                },
            ).status_code
            == 401
        )

        # Ping event -> 200 IGNORED without deployment
        ping_body = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")
        r_ping = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=ping_body,
            headers={
                "X-GitHub-Event": "ping",
                "X-GitHub-Delivery": "user-svc5-ping-001",
                "X-Hub-Signature-256": _sign_payload(secret, ping_body),
            },
        )
        assert r_ping.status_code == 200
        assert r_ping.json()["outcome"] == "IGNORED"

        # Unsupported valid GitHub event -> 202 IGNORED without deployment (Decision 4)
        pr_body = json.dumps({"action": "opened"}).encode("utf-8")
        r_pr = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=pr_body,
            headers={
                "X-GitHub-Event": "pull_request",
                "X-GitHub-Delivery": "user-svc5-pr-001",
                "X-Hub-Signature-256": _sign_payload(secret, pr_body),
            },
        )
        assert r_pr.status_code == 202
        assert r_pr.json()["outcome"] == "IGNORED"

        # Wrong repository -> 403 REJECTED
        bad_repo = _sample_push_payload(full_name="attacker/user-service-demo")
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=bad_repo,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-badrepo-1",
                    "X-Hub-Signature-256": _sign_payload(secret, bad_repo),
                },
            ).status_code
            == 403
        )

        # Wrong branch -> 202 IGNORED
        bad_branch = _sample_push_payload(branch="feature/wip")
        r_branch = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=bad_branch,
            headers={
                "X-GitHub-Event": "push",
                "X-GitHub-Delivery": "user-svc5-badbranch-1",
                "X-Hub-Signature-256": _sign_payload(secret, bad_branch),
            },
        )
        assert r_branch.status_code == 202
        assert r_branch.json()["outcome"] == "IGNORED"

        # Valid signed push with OLD commit author timestamp STILL succeeds (Decision 6),
        # even reusing delivery_id after earlier invalid-sig probe!
        r_accept = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=raw_ok,
            headers={
                "X-GitHub-Event": "push",
                "X-GitHub-Delivery": "user-svc5-run10-1",
                "X-Hub-Signature-256": _sign_payload(secret, raw_ok),
            },
        )
        assert r_accept.status_code == 202
        body_ok = r_accept.json()
        assert body_ok["outcome"] == "ACCEPTED"
        assert body_ok["commit_sha"] == "a" * 40
        dep_id = body_ok["deployment_id"]
        enqueue_spy.assert_called_once_with(dep_id)

        # Duplicate X-GitHub-Delivery replay -> 409 Conflict
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-run10-1",
                    "X-Hub-Signature-256": _sign_payload(secret, raw_ok),
                },
            ).status_code
            == 409
        )

        # Duplicate concurrent deployment prevention with new delivery_id -> 409 Conflict
        raw_next = _sample_push_payload(after="b" * 40)
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_next,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-run11-1",
                    "X-Hub-Signature-256": _sign_payload(secret, raw_next),
                },
            ).status_code
            == 409
        )

        # Oversized payload rejected with 413
        monkeypatch.setattr(settings, "WEBHOOK_MAX_PAYLOAD_BYTES", 128)
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=raw_ok,
                headers={
                    "X-GitHub-Event": "push",
                    "X-GitHub-Delivery": "user-svc5-big-1",
                    "X-Hub-Signature-256": _sign_payload(secret, raw_ok),
                },
            ).status_code
            == 413
        )
        monkeypatch.setattr(settings, "WEBHOOK_MAX_PAYLOAD_BYTES", 1024 * 1024)

        # Deliveries audit table never leaks webhook secret
        r_deliv = client.get(
            f"/api/v1/services/{svc_id}/webhook/deliveries",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_deliv.status_code == 200
        assert secret not in r_deliv.text
        assert len(r_deliv.json()) >= 6

        # Rate limiter returns 429 once limit exceeded
        monkeypatch.setattr(settings, "WEBHOOK_RATE_LIMIT_PER_MIN", 2)
        webhook_service.webhook_rate_limiter.clear()
        for idx in range(2):
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=ping_body,
                headers={
                    "X-GitHub-Event": "ping",
                    "X-GitHub-Delivery": f"user-svc5-rl-{idx}-001",
                    "X-Hub-Signature-256": _sign_payload(secret, ping_body),
                },
            )
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=ping_body,
                headers={
                    "X-GitHub-Event": "ping",
                    "X-GitHub-Delivery": "user-svc5-rl-over-001",
                    "X-Hub-Signature-256": _sign_payload(secret, ping_body),
                },
            ).status_code
            == 429
        )
    finally:
        webhook_service.webhook_rate_limiter.clear()
        app.dependency_overrides.clear()
        engine.dispose()


def test_ci_verification_self_reporter_and_ci_failure_handling(monkeypatch):
    sha = "c" * 40
    # Decision 9: trigger-kubedeploy still in_progress must NOT deadlock when test + docker-build passed
    res_pass = github_ci_service.evaluate_check_runs_payload(
        sha,
        {
            "check_runs": [
                {"name": "test", "status": "completed", "conclusion": "success"},
                {"name": "docker-build", "status": "completed", "conclusion": "success"},
                {"name": "trigger-kubedeploy", "status": "in_progress", "conclusion": None},
            ]
        },
    )
    assert res_pass.passed is True
    assert res_pass.status == "PASSED"

    # Failed check -> FAILED
    res_fail = github_ci_service.evaluate_check_runs_payload(
        sha,
        {
            "check_runs": [
                {"name": "test", "status": "completed", "conclusion": "failure"},
                {"name": "docker-build", "status": "completed", "conclusion": "success"},
            ]
        },
    )
    assert res_fail.passed is False
    assert res_fail.status == "FAILED"

    # Pending check -> PENDING
    res_pend = github_ci_service.evaluate_check_runs_payload(
        sha,
        {
            "check_runs": [
                {"name": "test", "status": "completed", "conclusion": "success"},
                {"name": "docker-build", "status": "in_progress", "conclusion": None},
            ]
        },
    )
    assert res_pend.passed is False
    assert res_pend.status == "PENDING"

    # End-to-end webhook rejection (412) when CI fails
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
    finally:
        db.close()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(
        github_ci_service,
        "verify_commit_ci_passed",
        lambda repo_url, commit_sha, http_client=None: res_fail,
    )
    try:
        client = TestClient(app)
        secret = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()["webhook_secret"]
        client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={"auto_deploy_enabled": True, "auto_deploy_mode": "webhook", "ci_required": True},
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        body = _sample_push_payload(after=sha)
        r = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=body,
            headers={
                "X-GitHub-Event": "push",
                "X-GitHub-Delivery": "user-svc5-cifail-1",
                "X-Hub-Signature-256": _sign_payload(secret, body),
            },
        )
        assert r.status_code == 412

        verify_db = session_factory()
        try:
            assert verify_db.query(Deployment).count() == 0
            s_after = verify_db.query(Service).filter(Service.id == svc_id).one()
            assert s_after.last_ci_status == "FAILED"
            assert s_after.last_ci_commit_sha == sha
        finally:
            verify_db.close()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ci_sync_tunnel_free_and_manual_deploy_preserved(monkeypatch):
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
    finally:
        db.close()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())
    target_sha = "d" * 40
    monkeypatch.setattr(
        github_ci_service,
        "find_latest_successful_branch_commit",
        lambda repo_url, branch, http_client=None: (
            target_sha,
            CIVerificationResult(
                passed=True,
                status="PASSED",
                commit_sha=target_sha,
                reason="CI passed",
                check_summary={"test": "completed:success", "docker-build": "completed:success"},
            ),
        ),
    )

    try:
        client = TestClient(app)

        # Disabled auto_deploy_enabled -> sync reports queued=False cleanly
        r_dis = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_dis.status_code == 200
        assert r_dis.json()["queued"] is False
        assert r_dis.json()["ci_status"] == "PASSED"

        # Enable auto_deploy -> sync queues WEBHOOK deployment for exact target_sha
        client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={"auto_deploy_enabled": True, "ci_required": True},
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        r_sync = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_sync.status_code == 200
        assert r_sync.json()["queued"] is True
        assert r_sync.json()["commit_sha"] == target_sha

        # Mark that deployment finished so manual deploy can also be verified
        dep_id = r_sync.json()["deployment_id"]
        d_db = session_factory()
        try:
            dep_row = d_db.query(Deployment).filter(Deployment.id == dep_id).one()
            assert dep_row.trigger_type == DeploymentTrigger.WEBHOOK.value
            dep_row.status = DeploymentStatus.SUCCESS.value
            dep_row.current_stage = DeploymentStatus.SUCCESS.value
            d_db.commit()
        finally:
            d_db.close()

        # Existing manual deployment continues working
        r_manual = client.post(
            f"/api/v1/services/{svc_id}/deploy",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_manual.status_code == 202
        assert r_manual.json()["trigger_type"] == "MANUAL"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_exact_commit_checkout_and_webhook_failure_preserves_last_healthy(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    exact_sha = "e1f2a3b4c5d60718293a4b5c6d7e8f9012345678"

    seen_cmds = []

    def fake_git_ok(cmd, **_kwargs):
        seen_cmds.append(cmd)
        if cmd[1] == "clone":
            repo_path = Path(cmd[-1])
            repo_path.mkdir(parents=True, exist_ok=True)
            (repo_path / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=exact_sha + "\n", stderr="")
        if "log" in cmd:
            return SimpleNamespace(returncode=0, stdout="exact commit\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch("app.services.git_service.subprocess.run", side_effect=fake_git_ok):
        res = git_service.clone_repository(
            deployment_id=77,
            git_provider="github",
            git_repo_url="https://github.com/example/service",
            git_branch="main",
            dockerfile_path="./Dockerfile",
            target_commit_sha=exact_sha,
        )
        try:
            assert res.commit_sha == exact_sha
            assert any("merge-base" in c for c in seen_cmds)
            assert any("checkout" in c and exact_sha in c for c in seen_cmds)
        finally:
            git_service.cleanup_workspace(res.workspace_dir.parent)

    # Commit not belonging to configured branch fails cleanly
    def fake_git_wrong_branch(cmd, **_kwargs):
        if cmd[1] == "clone":
            Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "merge-base" in cmd:
            return SimpleNamespace(returncode=1, stdout="", stderr="not an ancestor")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with patch("app.services.git_service.subprocess.run", side_effect=fake_git_wrong_branch):
        with pytest.raises(git_service.GitExecutionError, match="does not belong to branch"):
            git_service.clone_repository(
                deployment_id=78,
                git_provider="github",
                git_repo_url="https://github.com/example/service",
                git_branch="main",
                dockerfile_path="./Dockerfile",
                target_commit_sha=exact_sha,
            )

    # Full WEBHOOK pipeline build failure preserves last_healthy_img
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.auto_deploy_mode = "webhook"
        svc.ci_required = True
        svc.current_image = "devops-local/shop-demo-user-service:00000001-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:00000001-d1"
        db.commit()
        dep = deploy_pipeline.enqueue_webhook_deployment(
            db, svc, commit_sha=exact_sha, commit_message="auto", triggered_by_user_id=dev1.id, enqueue_worker=False
        )
        dep_id = dep.id
        svc_id = svc.id
    finally:
        db.close()

    monkeypatch.setattr("app.services.git_service.subprocess.run", fake_git_ok)
    monkeypatch.setattr(
        "app.services.docker_service.build_docker_image",
        MagicMock(side_effect=deploy_pipeline.DockerBuildError("syntax error in Dockerfile")),
    )
    deploy_pipeline.execute_deployment_job(dep_id, session_factory=session_factory)

    vdb = session_factory()
    try:
        dep_after = vdb.query(Deployment).filter(Deployment.id == dep_id).one()
        svc_after = vdb.query(Service).filter(Service.id == svc_id).one()
        assert dep_after.status == DeploymentStatus.BUILD_FAILED.value
        assert dep_after.commit_sha == exact_sha
        assert svc_after.last_healthy_img == "devops-local/shop-demo-user-service:00000001-d1"
        assert svc_after.current_image == "devops-local/shop-demo-user-service:00000001-d1"
    finally:
        vdb.close()
        engine.dispose()


def test_ci_sync_pending_failed_duplicate_rotation_and_rbac_isolation(monkeypatch):
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, dev2, admin, _proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
        dev2_tok = create_access_token(dev2.username, dev2.id, dev2.role.value)
        admin_tok = create_access_token(admin.username, admin.id, admin.role.value)
    finally:
        db.close()

    def _override_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())

    pending_sha = "f" * 40
    failed_sha = "1" * 40
    passed_sha = "2" * 40
    ci_state = {"mode": "pending"}

    def _mock_find_ci(repo_url, branch, http_client=None):
        if ci_state["mode"] == "pending":
            return pending_sha, CIVerificationResult(
                passed=False,
                status="PENDING",
                commit_sha=pending_sha,
                reason="docker-build check is still in_progress",
                check_summary={"test": "completed:success", "docker-build": "in_progress:none"},
            )
        if ci_state["mode"] == "failed":
            return failed_sha, CIVerificationResult(
                passed=False,
                status="FAILED",
                commit_sha=failed_sha,
                reason="test check failed",
                check_summary={"test": "completed:failure"},
            )
        return passed_sha, CIVerificationResult(
            passed=True,
            status="PASSED",
            commit_sha=passed_sha,
            reason="All checks passed",
            check_summary={"test": "completed:success", "docker-build": "completed:success"},
        )

    monkeypatch.setattr(github_ci_service, "find_latest_successful_branch_commit", _mock_find_ci)
    monkeypatch.setattr(
        github_ci_service,
        "verify_commit_ci_passed",
        lambda repo_url, sha, http_client=None: _mock_find_ci(repo_url, "main")[1],
    )

    try:
        client = TestClient(app)

        # Cross-tenant Developer blocked from sync-ci, deliveries, and webhook config
        assert (
            client.post(
                f"/api/v1/services/{svc_id}/webhook/sync-ci",
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/services/{svc_id}/webhook/deliveries",
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )

        # Enable webhook auto-deploy explicitly via Admin token
        r_cfg = client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={"auto_deploy_enabled": True, "auto_deploy_mode": "webhook", "ci_required": True},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_cfg.status_code == 200
        assert r_cfg.json()["auto_deploy_enabled"] is True

        # Secret rotation invalidates old secret immediately
        sec1 = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()["webhook_secret"]
        sec2 = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()["webhook_secret"]
        assert sec1 != sec2
        ping_body = json.dumps({"zen": "rotate check"}).encode("utf-8")
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=ping_body,
                headers={
                    "X-GitHub-Event": "ping",
                    "X-GitHub-Delivery": "rot-old-secret-1",
                    "X-Hub-Signature-256": _sign_payload(sec1, ping_body),
                },
            ).status_code
            == 401
        )
        assert (
            client.post(
                f"/api/v1/webhooks/github/{svc_id}",
                content=ping_body,
                headers={
                    "X-GitHub-Event": "ping",
                    "X-GitHub-Delivery": "rot-new-secret-1",
                    "X-Hub-Signature-256": _sign_payload(sec2, ping_body),
                },
            ).status_code
            == 200
        )

        # PENDING CI -> queued=False, no deployment created
        r_pend = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_pend.status_code == 200
        assert r_pend.json()["queued"] is False
        assert r_pend.json()["ci_status"] == "PENDING"

        # FAILED CI -> queued=False, no deployment created
        ci_state["mode"] = "failed"
        r_fail = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["queued"] is False
        assert r_fail.json()["ci_status"] == "FAILED"

        # PASSED CI -> queues 1 WEBHOOK deployment, then second sync rejects duplicate 409
        ci_state["mode"] = "passed"
        r_pass = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_pass.status_code == 200
        assert r_pass.json()["queued"] is True
        assert r_pass.json()["deployment_id"] is not None

        r_dup = client.post(
            f"/api/v1/services/{svc_id}/webhook/sync-ci",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_dup.status_code == 409

        r_hist = client.get(
            f"/api/v1/services/{svc_id}/webhook/deliveries",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_hist.status_code == 200
        assert sec1 not in r_hist.text
        assert sec2 not in r_hist.text
    finally:
        webhook_service.webhook_rate_limiter.clear()
        app.dependency_overrides.clear()
        engine.dispose()
