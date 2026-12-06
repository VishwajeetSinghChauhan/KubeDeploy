"""Phase 7C comprehensive tests for tunnel-free GitHub CI polling, ETag caching, and dedup."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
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
from app.models.service import AutoDeployMode, Service  # noqa: E402
from app.models.webhook_delivery import WebhookDelivery  # noqa: E402
from app.services import (  # noqa: E402
    ci_poller,
    deploy_pipeline,
    git_service,
    github_ci_service,
    webhook_service,
)
from app.services.ci_poller import (  # noqa: E402
    CIPollingManager,
    compute_effective_poll_interval,
)
from app.services.github_ci_service import (  # noqa: E402
    GitHubCIError,
    GitHubETagCache,
    GitHubRateLimitError,
)
from tests.test_phase4b_unit import (  # noqa: E402
    _create_sqlite_session_factory,
    _seed_sample_entities,
)


def _mock_transport_from_routes(routes_fn):
    return httpx.Client(transport=httpx.MockTransport(routes_fn))


def _branch_json(branch: str, sha: str, msg: str = "automated commit") -> dict:
    return {
        "name": branch,
        "commit": {
            "sha": sha,
            "commit": {"message": msg},
        },
    }


def _checks_json(test_state=("completed", "success"), build_state=("completed", "success"), extra_runs=None) -> dict:
    runs = []
    if test_state is not None:
        runs.append({"name": "CI / test", "status": test_state[0], "conclusion": test_state[1]})
    if build_state is not None:
        runs.append({"name": "CI / docker-build", "status": build_state[0], "conclusion": build_state[1]})
    runs.append({"name": "trigger-kubedeploy", "status": "in_progress", "conclusion": None})
    if extra_runs:
        runs.extend(extra_runs)
    return {"check_runs": runs}


def test_disabled_and_webhook_only_services_are_not_polled(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        assert svc.auto_deploy_enabled is False
        assert svc.auto_deploy_mode == AutoDeployMode.CI_POLLING.value
    finally:
        db.close()

    spy_verify = MagicMock()
    monkeypatch.setattr(github_ci_service, "verify_branch_head_ci", spy_verify)
    poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())

    # 1. Disabled service -> not polled, 0 GitHub calls
    assert poller.run_poll_cycle(force=True) == {}
    spy_verify.assert_not_called()

    # 2. Enabled but webhook-only -> not polled, 0 GitHub calls
    db = session_factory()
    try:
        s = db.query(Service).filter(Service.id == svc_id).one()
        s.auto_deploy_enabled = True
        s.auto_deploy_mode = AutoDeployMode.WEBHOOK.value
        db.commit()
    finally:
        db.close()

    assert poller.run_poll_cycle(force=True) == {}
    spy_verify.assert_not_called()
    engine.dispose()


def test_polling_new_passed_commit_queues_ci_poll_without_webhook_secret_and_handles_pending_failed_missing(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())
    engine, session_factory = _create_sqlite_session_factory()

    db = session_factory()
    try:
        _dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.auto_deploy_mode = AutoDeployMode.CI_POLLING.value
        svc.ci_required = True
        svc.webhook_secret_encrypted = None  # Tunnel-free: no webhook secret required!
        db.commit()
        svc_id = svc.id
    finally:
        db.close()

    sha_pending = "1" * 40
    sha_failed = "2" * 40
    sha_missing = "3" * 40
    sha_missing_build = "4" * 40
    sha_ok = "5" * 40

    state = {"sha": sha_pending, "mode": "pending"}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/branches/main"):
            return httpx.Response(200, json=_branch_json("main", state["sha"], f"msg-{state['sha'][:6]}"))
        if path.endswith(f"/commits/{sha_pending}/check-runs"):
            return httpx.Response(200, json=_checks_json(build_state=("in_progress", None)))
        if path.endswith(f"/commits/{sha_failed}/check-runs"):
            return httpx.Response(200, json=_checks_json(test_state=("completed", "failure")))
        if path.endswith(f"/commits/{sha_missing}/check-runs"):
            return httpx.Response(200, json={"check_runs": []})
        if path.endswith(f"/commits/{sha_missing_build}/check-runs"):
            return httpx.Response(200, json=_checks_json(build_state=None))
        if path.endswith(f"/commits/{sha_ok}/check-runs"):
            return httpx.Response(200, json=_checks_json())
        raise AssertionError(f"Unexpected GitHub path queried: {path}")

    poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())
    with _mock_transport_from_routes(_handler) as client:
        # Pending CI -> does not deploy
        res = poller.run_poll_cycle(http_client=client, force=True)
        assert res[svc_id] == "PENDING_CI"

        # Failed CI -> does not deploy
        state["sha"] = sha_failed
        res = poller.run_poll_cycle(http_client=client, force=True)
        assert res[svc_id] == "CI_FAILED"

        # Missing all checks -> does not deploy (and never falls back to any older commit!)
        state["sha"] = sha_missing
        res = poller.run_poll_cycle(http_client=client, force=True)
        assert res[svc_id] == "MISSING_CI"

        # Missing required docker-build check -> does not deploy
        state["sha"] = sha_missing_build
        res = poller.run_poll_cycle(http_client=client, force=True)
        assert res[svc_id] == "PENDING_CI"

        # Passed test + docker-build on branch HEAD -> queues ONE CI_POLL deployment!
        state["sha"] = sha_ok
        res = poller.run_poll_cycle(http_client=client, force=True)
        assert res[svc_id] == "QUEUED"

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).all()
        assert len(deps) == 1
        assert deps[0].trigger_type == DeploymentTrigger.CI_POLL.value
        assert deps[0].commit_sha == sha_ok
        assert deps[0].status == DeploymentStatus.QUEUED.value

        s = db.query(Service).filter(Service.id == svc_id).one()
        assert s.latest_remote_commit_sha == sha_ok
        assert s.last_ci_commit_sha == sha_ok
        assert s.last_ci_status == "PASSED"
        assert s.last_poll_status == "QUEUED"

        # CI_POLL never fabricates WebhookDelivery rows!
        deliveries = db.query(WebhookDelivery).filter(WebhookDelivery.service_id == svc_id).all()
        assert len(deliveries) == 0
    finally:
        db.close()
        engine.dispose()


def test_never_deploys_older_successful_commit_when_branch_head_is_not_passed():
    old_ok_sha = "a" * 40
    new_head_sha = "b" * 40

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/branches/main"):
            return httpx.Response(200, json=_branch_json("main", new_head_sha, "new unbuilt commit"))
        if request.url.path.endswith(f"/commits/{new_head_sha}/check-runs"):
            return httpx.Response(200, json=_checks_json(build_state=("queued", None)))
        if old_ok_sha in request.url.path:
            raise AssertionError("Poller must not verify or deploy an older commit instead of branch HEAD!")
        raise AssertionError(f"Unexpected path {request.url.path}")

    with _mock_transport_from_routes(_handler) as client:
        head_info, ci_res = github_ci_service.verify_branch_head_ci(
            "https://github.com/VishwajeetSinghChauhan/user-service-demo",
            "main",
            http_client=client,
            etag_cache=None,
        )
    assert head_info.commit_sha == new_head_sha
    assert ci_res is not None
    assert ci_res.passed is False
    assert ci_res.status == "PENDING"


def test_already_deployed_failed_and_rollback_commits_skipped_plus_manual_retry_preserved(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())
    engine, session_factory = _create_sqlite_session_factory()

    deployed_sha = "a" * 40
    failed_sha = "b" * 40
    check_calls = {"count": 0}

    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.auto_deploy_mode = AutoDeployMode.CI_POLLING.value
        svc.current_image = "devops-local/shop-demo-user-service:aaaaaaaa-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:aaaaaaaa-d1"
        svc.last_failed_commit_sha = failed_sha
        db.flush()
        d1 = Deployment(
            service_id=svc.id,
            triggered_by_user_id=dev1.id,
            commit_sha=deployed_sha,
            image_tag=svc.current_image,
            trigger_type=DeploymentTrigger.AUTO_ROLLBACK.value,
            status=DeploymentStatus.SUCCESS.value,
            current_stage=DeploymentStatus.SUCCESS.value,
        )
        db.add(d1)
        db.commit()
        svc_id, dev_id = svc.id, dev1.id
    finally:
        db.close()

    state = {"sha": deployed_sha}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/branches/main"):
            return httpx.Response(200, json=_branch_json("main", state["sha"]))
        check_calls["count"] += 1
        return httpx.Response(200, json=_checks_json())

    poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())
    with _mock_transport_from_routes(_handler) as client:
        # Branch HEAD == already deployed / rolled-back healthy SHA -> skipped, and 0 check-runs calls!
        assert poller.run_poll_cycle(http_client=client, force=True)[svc_id] == "SKIPPED_DEPLOYED"
        assert check_calls["count"] == 0

        # Branch HEAD == previously failed commit SHA -> skipped (no infinite deploy-rollback loop!)
        state["sha"] = failed_sha
        assert poller.run_poll_cycle(http_client=client, force=True)[svc_id] == "SKIPPED_FAILED"
        assert check_calls["count"] == 0

    # Manual retry of a previously failed service remains allowed!
    db = session_factory()
    try:
        s = db.query(Service).filter(Service.id == svc_id).one()
        manual_dep = deploy_pipeline.enqueue_service_deployment(
            db, s, triggered_by_user_id=dev_id, enqueue_worker=False
        )
        assert manual_dep.trigger_type == DeploymentTrigger.MANUAL.value

        # Active deployment (e.g. QUEUED or active AUTO_ROLLBACK) blocks poller cleanly!
        assert poller.run_poll_cycle(force=True)[svc_id] == "BLOCKED_ACTIVE"
    finally:
        db.close()
        engine.dispose()


def test_cross_trigger_deduplication_webhook_and_polling_in_both_mode(monkeypatch):
    webhook_service.webhook_rate_limiter.clear()
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())
    engine, session_factory = _create_sqlite_session_factory()

    commit_sha = "c" * 40
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.ci_required = True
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
        lambda repo_url, commit_sha, http_client=None, **kwargs: github_ci_service.CIVerificationResult(
            passed=True, status="PASSED", commit_sha=commit_sha, reason="ok", check_summary={}
        ),
    )

    try:
        client = TestClient(app)
        secret = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()["webhook_secret"]
        client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={"auto_deploy_mode": "both", "auto_deploy_enabled": True, "ci_required": True},
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )

        # 1. Poller queues CI_POLL for commit_sha
        def _gh_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/branches/main"):
                return httpx.Response(200, json=_branch_json("main", commit_sha))
            return httpx.Response(200, json=_checks_json())

        poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())
        with _mock_transport_from_routes(_gh_handler) as gh_client:
            assert poller.run_poll_cycle(http_client=gh_client, force=True)[svc_id] == "QUEUED"

        # 2. Simultaneous webhook for SAME commit_sha returns 409 Conflict!
        body = json.dumps(
            {
                "ref": "refs/heads/main",
                "after": commit_sha,
                "repository": {
                    "full_name": "VishwajeetSinghChauhan/user-service-demo",
                    "clone_url": "https://github.com/VishwajeetSinghChauhan/user-service-demo.git",
                },
                "head_commit": {"id": commit_sha, "message": "dup"},
            }
        ).encode("utf-8")
        sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
        rw = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=body,
            headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "cross-dup-1", "X-Hub-Signature-256": sig},
        )
        assert rw.status_code == 409

        # 3. Even after commit_sha finishes SUCCESS, second poller/webhook for SAME commit_sha cannot double-deploy!
        db = session_factory()
        try:
            dep = db.query(Deployment).filter(Deployment.service_id == svc_id).one()
            dep.status = DeploymentStatus.SUCCESS.value
            dep.current_stage = DeploymentStatus.SUCCESS.value
            dep.image_tag = "devops-local/shop-demo-user-service:cccccccc-d1"
            s = db.query(Service).filter(Service.id == svc_id).one()
            s.current_image = dep.image_tag
            s.last_healthy_img = dep.image_tag
            db.commit()
        finally:
            db.close()

        rw2 = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=body,
            headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "cross-dup-2", "X-Hub-Signature-256": sig},
        )
        assert rw2.status_code == 409
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_etag_conditional_requests_timeouts_backoff_rate_limit_and_token_redaction(monkeypatch):
    secret_token = "ghp_super_secret_test_token_987654"
    monkeypatch.setattr(settings, "GITHUB_CI_READ_TOKEN", secret_token)
    cache = GitHubETagCache()
    sha = "e" * 40
    calls = {"branch": 0, "checks": 0, "seen_if_none_match": []}

    def _etag_handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("If-None-Match")
        calls["seen_if_none_match"].append(inm)
        if request.url.path.endswith("/branches/main"):
            calls["branch"] += 1
            if calls["branch"] == 1:
                return httpx.Response(200, headers={"ETag": '"b-etag-1"', "X-RateLimit-Remaining": "4999"}, json=_branch_json("main", sha))
            return httpx.Response(304, headers={"ETag": '"b-etag-1"', "X-RateLimit-Remaining": "4999"})
        calls["checks"] += 1
        if calls["checks"] == 1:
            return httpx.Response(200, headers={"ETag": '"c-etag-1"'}, json=_checks_json())
        return httpx.Response(304, headers={"ETag": '"c-etag-1"'})

    with _mock_transport_from_routes(_etag_handler) as client:
        h1, c1 = github_ci_service.verify_branch_head_ci(
            "https://github.com/VishwajeetSinghChauhan/user-service-demo",
            "main",
            http_client=client,
            etag_cache=cache,
        )
        h2, c2 = github_ci_service.verify_branch_head_ci(
            "https://github.com/VishwajeetSinghChauhan/user-service-demo",
            "main",
            http_client=client,
            etag_cache=cache,
        )
    assert h1.not_modified is False and h2.not_modified is True
    assert h2.commit_sha == sha and c2 is not None and c2.passed is True
    assert '"b-etag-1"' in calls["seen_if_none_match"]
    assert '"c-etag-1"' in calls["seen_if_none_match"]

    # Conservative unauthenticated intervals vs authenticated intervals
    assert compute_effective_poll_interval(30, 1, False) >= 150
    assert compute_effective_poll_interval(30, 2, False) >= 160
    assert compute_effective_poll_interval(30, 3, False) >= 240
    assert compute_effective_poll_interval(45, 3, True) == 45

    # Exponential backoff on timeouts + secret token redaction in raised error & poll error
    sleeps: list[float] = []

    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"Timed out calling API with Bearer {secret_token}")

    with _mock_transport_from_routes(_timeout_handler) as tclient:
        with pytest.raises(GitHubCIError) as exc_info:
            github_ci_service.fetch_branch_head_commit(
                "https://github.com/VishwajeetSinghChauhan/user-service-demo",
                "main",
                http_client=tclient,
                sleep_fn=sleeps.append,
            )
    assert sleeps == [0.5, 1.0]
    assert secret_token not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)

    # Rate limit + network failure surfaced safely without hurting healthy service image
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _d1, _d2, _ad, _pr, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.current_image = "devops-local/shop-demo-user-service:aaaaaaaa-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:aaaaaaaa-d1"
        db.commit()
        svc_id = svc.id
    finally:
        db.close()

    poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())

    def _net_err(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"Connection refused token={secret_token}")

    monkeypatch.setattr(time, "sleep", lambda _s: None)
    with _mock_transport_from_routes(_net_err) as nclient:
        assert poller.run_poll_cycle(http_client=nclient, force=True)[svc_id] == "ERROR"

    def _rl_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"X-RateLimit-Remaining": "0", "Retry-After": "1800"},
            text="rate limit",
        )

    with _mock_transport_from_routes(_rl_err) as rclient:
        t0 = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
        assert poller.run_poll_cycle(now=t0, http_client=rclient, force=True)[svc_id] == "RATE_LIMITED"
        # Respects Retry-After > 900s (e.g. 1800s): still backed off at +950s!
        assert poller.run_poll_cycle(now=t0 + timedelta(seconds=30), http_client=rclient, force=False) == {}
        assert poller.run_poll_cycle(now=t0 + timedelta(seconds=950), http_client=rclient, force=False) == {}

    # Also test X-RateLimit-Reset > 900s (2400s in future relative to request time)
    poller.reset_backoff()
    t1 = datetime(2026, 12, 6, 11, 0, tzinfo=timezone.utc)
    reset_ts = int(t1.timestamp() + 2400)

    def _rl_reset_err(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset_ts)},
            text="API rate limit exceeded",
        )

    monkeypatch.setattr(github_ci_service.time, "time", lambda: t1.timestamp())
    with _mock_transport_from_routes(_rl_reset_err) as rclient2:
        assert poller.run_poll_cycle(now=t1, http_client=rclient2, force=True)[svc_id] == "RATE_LIMITED"
        assert poller.run_poll_cycle(now=t1 + timedelta(seconds=1200), http_client=rclient2, force=False) == {}
        # After reset window expires (+2405s), polling resumes
        assert poller.run_poll_cycle(now=t1 + timedelta(seconds=2405), http_client=rclient2, force=False)[svc_id] == "RATE_LIMITED"

    db = session_factory()
    try:
        s = db.query(Service).filter(Service.id == svc_id).one()
        assert s.last_poll_status == "RATE_LIMITED"
        assert secret_token not in (s.last_poll_error or "")
        assert s.current_image == "devops-local/shop-demo-user-service:aaaaaaaa-d1"
        assert s.last_healthy_img == "devops-local/shop-demo-user-service:aaaaaaaa-d1"
    finally:
        db.close()
        engine.dispose()


def test_scheduler_no_overlap_clean_shutdown_restart_recovery_and_exact_sha_pinning(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    engine, session_factory = _create_sqlite_session_factory()

    db = session_factory()
    try:
        dev1, _d2, _ad, _pr, svc = _seed_sample_entities(db, key)
        svc_id, dev_id = svc.id, dev1.id
        # Interrupted CI_POLL deployment recovers safely without losing last_healthy_img
        svc.current_image = "devops-local/shop-demo-user-service:11111111-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:11111111-d1"
        stuck = Deployment(
            service_id=svc_id,
            triggered_by_user_id=dev_id,
            commit_sha="f" * 40,
            trigger_type=DeploymentTrigger.CI_POLL.value,
            status=DeploymentStatus.CLONING.value,
            current_stage=DeploymentStatus.CLONING.value,
        )
        db.add(stuck)
        db.commit()
    finally:
        db.close()

    assert deploy_pipeline.recover_interrupted_deployments(session_factory=session_factory) == 1

    # Verify CI_POLL pins target_commit_sha during clone_repository!
    seen_target_shas: list[str | None] = []
    target_sha = "7" * 40

    def _capture_clone(**kwargs):
        seen_target_shas.append(kwargs.get("target_commit_sha"))
        raise git_service.GitExecutionError("stop cleanly after clone check")

    monkeypatch.setattr(git_service, "clone_repository", _capture_clone)
    db = session_factory()
    try:
        s = db.query(Service).filter(Service.id == svc_id).one()
        s.auto_deploy_enabled = True
        s.auto_deploy_mode = AutoDeployMode.CI_POLLING.value
        s.ci_required = True
        db.commit()
        d = deploy_pipeline.enqueue_automated_deployment(
            db, s, commit_sha=target_sha, trigger_type=DeploymentTrigger.CI_POLL, enqueue_worker=False
        )
        d_id = d.id
    finally:
        db.close()

    deploy_pipeline.execute_deployment_job(d_id, session_factory=session_factory)
    assert seen_target_shas == [target_sha]

    # Non-overlapping lock + start/stop lifecycle
    poller = CIPollingManager(session_factory=session_factory, tick_interval_sec=0.05)
    assert poller._cycle_lock.acquire(blocking=False)
    try:
        assert poller.run_poll_cycle(force=True) == {}  # skipped overlap cleanly
    finally:
        poller._cycle_lock.release()

    poller.start()
    poller.start()  # idempotent
    assert poller.is_running() is True
    poller.stop(timeout=2.0)
    assert poller.is_running() is False
    engine.dispose()


def test_automation_api_rbac_ci_gate_enforcement_and_no_snapshot_exposure(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, dev2, admin, _pr, svc = _seed_sample_entities(db, key)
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
    try:
        client = TestClient(app)

        # Unauthenticated rejected
        assert client.get(f"/api/v1/services/{svc_id}/webhook").status_code == 401
        assert client.patch(f"/api/v1/services/{svc_id}/webhook", json={"auto_deploy_enabled": True}).status_code == 401

        # Cross-tenant developer rejected with 403
        assert (
            client.patch(
                f"/api/v1/services/{svc_id}/webhook",
                json={"auto_deploy_enabled": True, "auto_deploy_mode": "ci_polling"},
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )

        # Cannot disable mandatory CI verification when enabling auto-deploy (422)
        assert (
            client.patch(
                f"/api/v1/services/{svc_id}/webhook",
                json={"auto_deploy_enabled": True, "ci_required": False, "auto_deploy_mode": "ci_polling"},
                headers={"Authorization": f"Bearer {dev1_tok}"},
            ).status_code
            == 422
        )

        # Polling mode works without webhook secret and serializes clean automation fields
        ok = client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={
                "auto_deploy_enabled": True,
                "auto_deploy_mode": "ci_polling",
                "poll_interval_sec": 90,
                "auto_rollback_enabled": True,
            },
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["auto_deploy_enabled"] is True
        assert body["auto_deploy_mode"] == "ci_polling"
        assert body["poll_interval_sec"] == 90
        assert body["effective_poll_interval_sec"] >= 90
        assert body["auto_rollback_enabled"] is True
        assert body["webhook_configured"] is False
        assert "workload_snapshot" not in body

        # Webhook push rejected with 403 when mode is ci_polling
        push_body = b"{}"
        r_wh = client.post(
            f"/api/v1/webhooks/github/{svc_id}",
            content=push_body,
            headers={"X-GitHub-Event": "push", "X-GitHub-Delivery": "blocked-ci-poll-1"},
        )
        assert r_wh.status_code == 403

        # Admin can read and adjust configuration
        r_admin = client.get(
            f"/api/v1/services/{svc_id}/webhook",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_admin.status_code == 200
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_stage1_safety_secret_gen_never_switches_mode_and_midflight_disable_aborts_enqueue(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _ad, _pr, svc = _seed_sample_entities(db, key)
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
    try:
        client = TestClient(app)

        # Generating secret while disabled leaves mode in ci_polling
        r_sec_dis = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_sec_dis.status_code == 200
        cfg1 = client.get(
            f"/api/v1/services/{svc_id}/webhook",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()
        assert cfg1["auto_deploy_mode"] == "ci_polling"

        # Enable active polling, then rotate secret -> STILL ci_polling (no silent switch to webhook!)
        client.patch(
            f"/api/v1/services/{svc_id}/webhook",
            json={"auto_deploy_enabled": True, "auto_deploy_mode": "ci_polling", "ci_required": True},
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        r_sec_rot = client.post(
            f"/api/v1/services/{svc_id}/webhook/secret",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        )
        assert r_sec_rot.status_code == 200
        cfg2 = client.get(
            f"/api/v1/services/{svc_id}/webhook",
            headers={"Authorization": f"Bearer {dev1_tok}"},
        ).json()
        assert cfg2["auto_deploy_enabled"] is True
        assert cfg2["auto_deploy_mode"] == "ci_polling"

        # Simulate disabling auto_deploy_enabled mid-flight while polling GitHub API!
        sha_new = "7" * 40
        poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())

        def _midflight_disable_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/branches/main"):
                return httpx.Response(200, json=_branch_json("main", sha_new, "midflight"))
            # Disable automation in another DB session before check-runs returns
            other_db = session_factory()
            try:
                s_other = other_db.query(Service).filter(Service.id == svc_id).one()
                s_other.auto_deploy_enabled = False
                other_db.commit()
            finally:
                other_db.close()
            return httpx.Response(200, json=_checks_json())

        with _mock_transport_from_routes(_midflight_disable_handler) as client_gh:
            outcomes = poller.run_poll_cycle(http_client=client_gh, force=True)
            assert outcomes[svc_id] == "DISABLED"

        vdb = session_factory()
        try:
            assert vdb.query(Deployment).filter(Deployment.service_id == svc_id).count() == 0
            # Direct locked enqueue check also rejects switched mode and ci_required=False
            s_locked = vdb.query(Service).filter(Service.id == svc_id).one()
            s_locked.auto_deploy_enabled = True
            s_locked.auto_deploy_mode = AutoDeployMode.WEBHOOK.value
            vdb.commit()
            with pytest.raises(deploy_pipeline.AutomationDisabledError):
                deploy_pipeline.enqueue_automated_deployment(
                    vdb, s_locked, commit_sha=sha_new, trigger_type=DeploymentTrigger.CI_POLL, enqueue_worker=False
                )
            s_locked.auto_deploy_mode = AutoDeployMode.CI_POLLING.value
            s_locked.ci_required = False
            vdb.commit()
            with pytest.raises(deploy_pipeline.AutomationDisabledError):
                deploy_pipeline.enqueue_automated_deployment(
                    vdb, s_locked, commit_sha=sha_new, trigger_type=DeploymentTrigger.CI_POLL, enqueue_worker=False
                )
        finally:
            vdb.close()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_stage1_safety_auto_rollback_prevents_ci_poll_redeploy_of_failed_commit(tmp_path, monkeypatch):
    from app.services.deploy_pipeline import K8sRolloutError, _build_workload_snapshot

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    engine, session_factory = _create_sqlite_session_factory()

    good_sha = "1" * 40
    bad_sha = "2" * 40

    db = session_factory()
    try:
        dev1, _d2, _ad, proj, svc = _seed_sample_entities(db, key)
        svc.auto_deploy_enabled = True
        svc.auto_deploy_mode = AutoDeployMode.CI_POLLING.value
        svc.ci_required = True
        svc.auto_rollback_enabled = True
        good_img = "devops-local/shop-demo-user-service:11111111-d1"
        svc.current_image = good_img
        svc.last_healthy_img = good_img
        db.commit()

        d_good = Deployment(
            service_id=svc.id,
            triggered_by_user_id=dev1.id,
            commit_sha=good_sha,
            image_tag=good_img,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.SUCCESS.value,
            current_stage=DeploymentStatus.SUCCESS.value,
            workload_snapshot=_build_workload_snapshot(proj, svc, good_img, good_sha),
        )
        db.add(d_good)
        db.commit()
        svc_id = svc.id
    finally:
        db.close()

    def fake_git(cmd, **_kwargs):
        if cmd[1] == "clone":
            p = Path(cmd[-1])
            p.mkdir(parents=True, exist_ok=True)
            (p / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=bad_sha + "\n", stderr="")
        if "log" in cmd:
            return SimpleNamespace(returncode=0, stdout="bad runtime commit\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("app.services.git_service.subprocess.run", fake_git)
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **_kw: None)
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **_kw: None)
    monkeypatch.setattr("app.services.docker_service.verify_image_in_kind_runtime", lambda **_kw: None)
    monkeypatch.setattr("app.services.k8s_service.ensure_namespace", lambda **_kw: None)
    monkeypatch.setattr("app.services.k8s_service.upsert_service_secret", lambda **_kw: None)
    monkeypatch.setattr("app.services.k8s_service.upsert_service_deployment", lambda **_kw: None)
    monkeypatch.setattr("app.services.k8s_service.upsert_kubernetes_service", lambda **_kw: None)
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())

    # 1. Poller queues bad_sha when CI passes on GitHub
    def _gh_bad_head(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/branches/main"):
            return httpx.Response(200, json=_branch_json("main", bad_sha, "bad runtime"))
        return httpx.Response(200, json=_checks_json())

    poller = CIPollingManager(session_factory=session_factory, etag_cache=GitHubETagCache())
    with _mock_transport_from_routes(_gh_bad_head) as gh_client:
        assert poller.run_poll_cycle(http_client=gh_client, force=True)[svc_id] == "QUEUED"

        pdb = session_factory()
        try:
            d_bad = (
                pdb.query(Deployment)
                .filter(Deployment.service_id == svc_id, Deployment.commit_sha == bad_sha)
                .one()
            )
            bad_id = d_bad.id
        finally:
            pdb.close()

        # 2. Bad commit fails health check -> auto-rollback queued and succeeds back to good_img
        def _rollout_behavior(**kwargs):
            if "11111111" in (kwargs.get("expected_image") or ""):
                return None
            raise K8sRolloutError("Readiness probe failed for bad runtime")

        monkeypatch.setattr("app.services.k8s_service.wait_for_deployment_rollout", _rollout_behavior)
        deploy_pipeline.execute_deployment_job(
            bad_id,
            session_factory=session_factory,
            core_v1=MagicMock(),
            apps_v1=MagicMock(),
        )

        # 3. Next poll sees HEAD still at bad_sha (with passing GitHub CI) -> SKIPPED_FAILED, NO redeploy!
        assert poller.run_poll_cycle(http_client=gh_client, force=True)[svc_id] == "SKIPPED_FAILED"

    vdb = session_factory()
    try:
        svc_after = vdb.query(Service).filter(Service.id == svc_id).one()
        assert svc_after.current_image == good_img
        assert svc_after.last_healthy_img == good_img
        assert svc_after.last_failed_commit_sha == bad_sha
        # Only d_good (1) + d_bad (1) + auto_rollback (1) = 3 deployments total
        assert vdb.query(Deployment).filter(Deployment.service_id == svc_id).count() == 3
    finally:
        vdb.close()
        engine.dispose()


def test_stage1_safety_scheduler_no_duplicate_workers_under_restarts():
    _eng, session_factory = _create_sqlite_session_factory()
    entered = threading.Event()
    release = threading.Event()

    class SlowPoller(CIPollingManager):
        def run_poll_cycle(self, **kwargs):
            entered.set()
            release.wait(timeout=1.0)
            return {}

    poller = SlowPoller(session_factory=session_factory, tick_interval_sec=0.05)
    try:
        for _ in range(5):
            poller.start()
        assert entered.wait(timeout=1.0)
        workers = [t for t in threading.enumerate() if t.name == "kubedeploy-ci-poller" and t.is_alive()]
        assert len(workers) == 1

        # Stop while cycle hasn't exited yet -> start() must NOT spawn a 2nd thread before 1st finishes
        poller.stop(timeout=0.05)
        workers_during_drain = [t for t in threading.enumerate() if t.name == "kubedeploy-ci-poller" and t.is_alive()]
        assert len(workers_during_drain) <= 1

        release.set()
        poller.stop(timeout=2.0)
        assert not poller.is_running()
        assert [t for t in threading.enumerate() if t.name == "kubedeploy-ci-poller" and t.is_alive()] == []
    finally:
        release.set()
        poller.stop(timeout=2.0)
        _eng.dispose()


def test_service_response_exposes_authoritative_deployed_commit_sha_and_excludes_failed_rollouts():
    from app.models.project import Project
    from app.models.user import User
    from app.schemas.project import project_to_detail_response
    from app.schemas.service import resolve_deployed_commit_sha_map, service_to_response

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        user = User(
            username="phase7h_user",
            email="phase7h@example.com",
            password_hash="hash",
            role="developer",
        )
        db.add(user)
        db.flush()
        project = Project(owner_id=user.id, name="demo7h", namespace="proj-demo7h")
        db.add(project)
        db.flush()

        good_sha = "1111111111111111111111111111111111111111"
        bad_sha = "2222222222222222222222222222222222222222"
        good_img = "devops-local/demo7h-orders:11111111-d1"
        bad_img = "devops-local/demo7h-orders:22222222-d2"

        svc = Service(
            project_id=project.id,
            name="orders-svc",
            git_provider="github",
            git_repo_url="https://github.com/example/orders-svc",
            git_branch="main",
            dockerfile_path="./Dockerfile",
            internal_port=8000,
            target_port=80,
            health_path="/health",
            replicas=1,
            env_vars={},
            current_image=good_img,
            last_healthy_img=good_img,
            auto_deploy_enabled=True,
            auto_deploy_mode="ci_polling",
            last_ci_status="PASSED",
            last_ci_commit_sha=bad_sha,
            latest_remote_commit_sha=good_sha,
            last_poll_status="SKIPPED_DEPLOYED",
        )
        svc_unready = Service(
            project_id=project.id,
            name="undeployed-svc",
            git_provider="github",
            git_repo_url="https://github.com/example/undeployed-svc",
            git_branch="main",
            dockerfile_path="./Dockerfile",
            internal_port=8000,
            target_port=80,
            health_path="/health",
            replicas=1,
            env_vars={},
            current_image=None,
            last_healthy_img=None,
            auto_deploy_enabled=True,
            auto_deploy_mode="ci_polling",
            last_ci_status="PASSED",
            last_ci_commit_sha=good_sha,
            latest_remote_commit_sha=good_sha,
        )
        db.add_all([svc, svc_unready])
        db.flush()

        db.add_all(
            [
                Deployment(
                    service_id=svc.id,
                    commit_sha=good_sha,
                    image_tag=good_img,
                    trigger_type="CI_POLL",
                    status="SUCCESS",
                    current_stage="SUCCESS",
                ),
                Deployment(
                    service_id=svc.id,
                    commit_sha=bad_sha,
                    image_tag=bad_img,
                    trigger_type="CI_POLL",
                    status="HEALTH_CHECK_FAILED",
                    current_stage="VERIFYING",
                ),
            ]
        )
        db.commit()

        sha_map = resolve_deployed_commit_sha_map(db, [svc, svc_unready])
        assert sha_map.get(svc.id) == good_sha
        assert sha_map.get(svc_unready.id) is None

        resp = service_to_response(svc, db=db)
        assert resp.deployed_commit_sha == good_sha
        resp_unready = service_to_response(svc_unready, db=db)
        assert resp_unready.deployed_commit_sha is None

        proj_detail = project_to_detail_response(project)
        by_name = {s.name: s for s in proj_detail.services}
        assert by_name["orders-svc"].deployed_commit_sha == good_sha
        assert by_name["undeployed-svc"].deployed_commit_sha is None
    finally:
        db.close()
        engine.dispose()
