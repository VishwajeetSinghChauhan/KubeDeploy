"""Secure GitHub webhook validation, secret lifecycle, replay protection, and CI sync."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from fastapi import HTTPException, Request, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.encryption import (
    EncryptionConfigError,
    SecretDecryptionError,
    decrypt_env_value,
    encrypt_env_value,
)
from app.core.git_providers import (
    canonicalize_github_repo_key,
    enforce_approved_git_repository,
)
from app.models.service import AutoDeployMode, Service
from app.models.webhook_delivery import WebhookDelivery
from app.schemas.webhook import (
    CISyncResponse,
    WebhookConfigResponse,
    WebhookIngestResponse,
)
from app.services import deploy_pipeline, github_ci_service
from app.services.deploy_pipeline import (
    AutomationDisabledError,
    DeploymentConfigError,
    DuplicateDeploymentError,
)
from app.services.docker_service import redact_secrets
from app.services.git_service import validate_commit_sha
from app.services.github_ci_service import GitHubCIError

SIGNATURE_REGEX = re.compile(r"^sha256=[0-9a-f]{64}$")
DELIVERY_ID_REGEX = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
EVENT_TYPE_REGEX = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class WebhookRateLimiter:
    """Thread-safe bounded sliding-window rate limiter per service_id."""

    def __init__(self) -> None:
        self._buckets: dict[int, deque[float]] = {}
        self._lock = threading.Lock()

    def check_and_record(
        self,
        service_id: int,
        max_requests: Optional[int] = None,
        window_sec: float = 60.0,
    ) -> bool:
        limit = max_requests if max_requests is not None else settings.WEBHOOK_RATE_LIMIT_PER_MIN
        now = time.monotonic()
        cutoff = now - window_sec
        with self._lock:
            dq = self._buckets.setdefault(service_id, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            return True

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


webhook_rate_limiter = WebhookRateLimiter()


def verify_github_signature(secret: str, raw_body: bytes, signature_header: Optional[str]) -> bool:
    """Performs strict constant-time HMAC-SHA256 verification over raw webhook bytes."""
    if not secret or not signature_header:
        return False
    clean_sig = signature_header.strip()
    if not SIGNATURE_REGEX.match(clean_sig):
        return False
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(expected, clean_sig)


async def read_bounded_request_body(request: Request, max_bytes: Optional[int] = None) -> bytes:
    """Reads raw HTTP body streaming cleanly while aborting payloads over max_bytes (HTTP 413)."""
    limit = max_bytes if max_bytes is not None else settings.WEBHOOK_MAX_PAYLOAD_BYTES
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=f"Webhook payload exceeds maximum allowed size of {limit} bytes.",
                )
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Webhook payload exceeds maximum allowed size of {limit} bytes.",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def build_webhook_config_response(
    service: Service, db: Optional[Session] = None
) -> WebhookConfigResponse:
    from app.services.ci_poller import (
        ci_polling_manager,
        compute_effective_poll_interval,
    )

    deployed_sha = deploy_pipeline.get_deployed_commit_sha(db, service) if db is not None else None
    auto_rollback_ready = False
    if db is not None:
        from app.models.deployment import Deployment, DeploymentStatus

        recent_success = (
            db.query(Deployment)
            .filter(
                Deployment.service_id == service.id,
                Deployment.status == DeploymentStatus.SUCCESS.value,
                Deployment.image_tag.isnot(None),
            )
            .order_by(Deployment.id.desc())
            .limit(10)
            .all()
        )
        auto_rollback_ready = any(
            deploy_pipeline._is_valid_workload_snapshot(
                d.workload_snapshot, expected_image=d.image_tag
            )
            for d in recent_success
        )
    mode = str(getattr(service, "auto_deploy_mode", AutoDeployMode.CI_POLLING.value) or AutoDeployMode.CI_POLLING.value)
    configured_interval = int(getattr(service, "poll_interval_sec", 120) or 120)
    active_poll_count = 1
    if db is not None:
        active_poll_count = max(
            1,
            db.query(Service.id)
            .filter(
                Service.auto_deploy_enabled.is_(True),
                Service.auto_deploy_mode.in_(
                    (AutoDeployMode.CI_POLLING.value, AutoDeployMode.BOTH.value)
                ),
            )
            .count(),
        )
    has_tok = github_ci_service.has_github_read_token()
    effective_interval = (
        compute_effective_poll_interval(configured_interval, active_poll_count, has_tok)
        if mode in (AutoDeployMode.CI_POLLING.value, AutoDeployMode.BOTH.value)
        else None
    )
    tok = (settings.GITHUB_CI_READ_TOKEN or "").strip()
    scrub = [tok] if tok else []
    raw_err = getattr(service, "last_poll_error", None)
    clean_err = redact_secrets(str(raw_err), scrub) if raw_err else None

    return WebhookConfigResponse(
        service_id=service.id,
        service_name=service.name,
        git_repo_url=service.git_repo_url,
        git_branch=service.git_branch,
        auto_deploy_enabled=bool(service.auto_deploy_enabled),
        auto_deploy_mode=mode,
        poll_interval_sec=configured_interval,
        effective_poll_interval_sec=effective_interval,
        ci_required=bool(service.ci_required),
        auto_rollback_enabled=bool(getattr(service, "auto_rollback_enabled", False)),
        auto_rollback_ready=auto_rollback_ready,
        webhook_configured=bool(service.webhook_secret_encrypted),
        webhook_endpoint=f"/api/v1/webhooks/github/{service.id}",
        latest_remote_commit_sha=getattr(service, "latest_remote_commit_sha", None),
        last_ci_status=service.last_ci_status,
        last_ci_commit_sha=service.last_ci_commit_sha,
        last_ci_checked_at=service.last_ci_checked_at,
        deployed_commit_sha=deployed_sha,
        last_failed_commit_sha=getattr(service, "last_failed_commit_sha", None),
        last_poll_at=getattr(service, "last_poll_at", None),
        last_poll_status=getattr(service, "last_poll_status", None),
        last_poll_error=clean_err,
        ci_polling_active=bool(
            service.auto_deploy_enabled
            and mode in (AutoDeployMode.CI_POLLING.value, AutoDeployMode.BOTH.value)
            and ci_polling_manager.is_running()
        ),
    )


def generate_and_store_webhook_secret(db: Session, service: Service) -> str:
    """Generates a strong per-service secret, stores Fernet ciphertext, and returns plaintext once.

    Does not silently alter `auto_deploy_mode`; mode changes must be explicit and authorized.
    """
    plaintext_secret = secrets.token_urlsafe(32)
    service.webhook_secret_encrypted = encrypt_env_value(plaintext_secret)
    db.commit()
    db.refresh(service)
    return plaintext_secret


def revoke_webhook_secret(db: Session, service: Service) -> Service:
    """Revokes webhook secret and fails closed by disabling auto-deploy when webhook mode is active."""
    service.webhook_secret_encrypted = None
    if service.auto_deploy_mode in (AutoDeployMode.WEBHOOK.value, AutoDeployMode.BOTH.value):
        service.auto_deploy_enabled = False
    db.commit()
    db.refresh(service)
    return service


def _record_delivery(
    db: Session,
    *,
    service_id: Optional[int],
    delivery_id: str,
    delivery_dedup_key: Optional[str],
    event_type: str,
    repository_full_name: Optional[str] = None,
    git_ref: Optional[str] = None,
    commit_sha: Optional[str] = None,
    ci_status: Optional[str] = None,
    signature_valid: bool,
    outcome: str,
    detail: str,
    deployment_id: Optional[int] = None,
) -> WebhookDelivery:
    row = WebhookDelivery(
        service_id=service_id,
        delivery_id=delivery_id[:128],
        delivery_dedup_key=delivery_dedup_key[:160] if delivery_dedup_key else None,
        event_type=event_type[:64],
        repository_full_name=repository_full_name[:255] if repository_full_name else None,
        git_ref=git_ref[:255] if git_ref else None,
        commit_sha=commit_sha[:40] if commit_sha else None,
        ci_status=ci_status[:32] if ci_status else None,
        signature_valid=signature_valid,
        outcome=outcome[:32],
        detail=redact_secrets(detail)[:1000],
        deployment_id=deployment_id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _extract_payload_repo_key(payload: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    """Extracts canonical 'owner/repo' and display full_name without trusting arbitrary schemes."""
    repo_obj = payload.get("repository")
    if not isinstance(repo_obj, dict):
        return None, None

    full_name = repo_obj.get("full_name")
    full_name_str = str(full_name).strip() if isinstance(full_name, str) else None

    for candidate_url in (
        repo_obj.get("clone_url"),
        repo_obj.get("html_url"),
        f"https://github.com/{full_name_str}" if full_name_str else None,
    ):
        if not isinstance(candidate_url, str) or not candidate_url.strip():
            continue
        try:
            key = canonicalize_github_repo_key(candidate_url)
            return key, full_name_str or key
        except ValueError:
            return None, full_name_str
    return None, full_name_str


def process_github_webhook(
    db: Session,
    service_id: int,
    raw_body: bytes,
    event_header: Optional[str],
    delivery_header: Optional[str],
    signature_header: Optional[str],
    ci_http_client: Optional[httpx.Client] = None,
) -> tuple[int, WebhookIngestResponse]:
    """Validates, deduplicates, CI-verifies, and dispatches a GitHub webhook for service_id."""
    if not event_header or not EVENT_TYPE_REGEX.match(event_header.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing or invalid X-GitHub-Event header.",
        )
    if not delivery_header or not DELIVERY_ID_REGEX.match(delivery_header.strip()):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing or invalid X-GitHub-Delivery header.",
        )

    event_type = event_header.strip().lower()
    delivery_id = delivery_header.strip()

    if not webhook_rate_limiter.check_and_record(service_id):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Webhook rate limit exceeded for this service.",
        )

    service = (
        db.query(Service)
        .options(selectinload(Service.project))
        .filter(Service.id == service_id)
        .first()
    )
    if service is None:
        _record_delivery(
            db,
            service_id=None,
            delivery_id=delivery_id,
            delivery_dedup_key=None,
            event_type=event_type,
            signature_valid=False,
            outcome="REJECTED",
            detail=f"Unknown service_id={service_id}.",
        )
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Service with id={service_id} was not found.",
        )

    if not service.auto_deploy_enabled:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=None,
            event_type=event_type,
            signature_valid=False,
            outcome="DISABLED",
            detail="Automatic webhook deployment is disabled for this service.",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Automatic webhook deployment is disabled for service '{service.name}'.",
        )

    if service.auto_deploy_mode == AutoDeployMode.CI_POLLING.value:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=None,
            event_type=event_type,
            signature_valid=False,
            outcome="DISABLED",
            detail="Webhook ingestion is disabled while automation mode is 'ci_polling'.",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Webhook automation is disabled while service '{service.name}' is in 'ci_polling' mode.",
        )

    if not service.webhook_secret_encrypted:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=None,
            event_type=event_type,
            signature_valid=False,
            outcome="REJECTED",
            detail="Webhook secret is not configured for this service.",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Webhook secret is not configured for service '{service.name}'.",
        )

    plain_secret = ""
    try:
        plain_secret = decrypt_env_value(service.webhook_secret_encrypted)
        sig_ok = verify_github_signature(plain_secret, raw_body, signature_header)
    except (EncryptionConfigError, SecretDecryptionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Webhook secret decryption failed: {exc}",
        ) from exc
    finally:
        plain_secret = ""

    if not sig_ok:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=None,
            event_type=event_type,
            signature_valid=False,
            outcome="REJECTED",
            detail="Invalid or missing X-Hub-Signature-256 HMAC signature.",
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing webhook signature.",
        )

    # Signature verified: enforce DB-backed X-GitHub-Delivery deduplication.
    existing_dup = (
        db.query(WebhookDelivery.id)
        .filter(WebhookDelivery.delivery_dedup_key == delivery_id)
        .first()
    )
    if existing_dup is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Duplicate X-GitHub-Delivery '{delivery_id}' already processed.",
        )

    try:
        payload = json.loads(raw_body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON root must be an object.")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            signature_valid=True,
            outcome="REJECTED",
            detail="Malformed JSON webhook payload.",
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload.",
        ) from exc

    repo_key, repo_full_name = _extract_payload_repo_key(payload)

    if event_type == "ping":
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type="ping",
            repository_full_name=repo_full_name,
            signature_valid=True,
            outcome="IGNORED",
            detail="GitHub webhook ping acknowledged (no deployment triggered).",
        )
        return status.HTTP_200_OK, WebhookIngestResponse(
            outcome="IGNORED",
            delivery_id=delivery_id,
            event_type="ping",
            service_id=service.id,
            detail="GitHub webhook ping acknowledged.",
        )

    if event_type != "push":
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            signature_valid=True,
            outcome="IGNORED",
            detail=f"Ignored unsupported event type '{event_type}'.",
        )
        return status.HTTP_202_ACCEPTED, WebhookIngestResponse(
            outcome="IGNORED",
            delivery_id=delivery_id,
            event_type=event_type,
            service_id=service.id,
            detail=f"Event '{event_type}' acknowledged and ignored.",
        )

    # Validate repository matches registered service repository (zero trust in payload repo URLs).
    try:
        enforce_approved_git_repository(service.git_provider, service.git_repo_url)
        expected_repo_key = canonicalize_github_repo_key(service.git_repo_url)
    except ValueError as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            signature_valid=True,
            outcome="REJECTED",
            detail=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    if not repo_key or repo_key != expected_repo_key:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            signature_valid=True,
            outcome="REJECTED",
            detail=f"Repository mismatch: expected '{expected_repo_key}', got '{repo_full_name or 'unknown'}'.",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook payload repository does not match the registered service repository.",
        )

    # Validate configured target branch.
    raw_ref = str(payload.get("ref") or "").strip()
    expected_ref = f"refs/heads/{service.git_branch}"
    if raw_ref != expected_ref:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref or None,
            signature_valid=True,
            outcome="IGNORED",
            detail=f"Ignored push to '{raw_ref}'; configured branch is '{expected_ref}'.",
        )
        return status.HTTP_202_ACCEPTED, WebhookIngestResponse(
            outcome="IGNORED",
            delivery_id=delivery_id,
            event_type=event_type,
            service_id=service.id,
            detail=f"Push ref '{raw_ref}' does not match configured branch '{service.git_branch}'.",
        )

    # Extract and strictly validate exact commit SHA (never rejecting on commit author timestamp).
    raw_after = str(payload.get("after") or "").strip()
    try:
        clean_sha = validate_commit_sha(raw_after)
    except ValueError as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref,
            commit_sha=raw_after[:40] or None,
            signature_valid=True,
            outcome="REJECTED",
            detail="Invalid or deleted commit SHA ('after') in push payload.",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Push payload 'after' commit SHA is missing or invalid.",
        ) from exc

    head_commit = payload.get("head_commit")
    commit_msg = (
        str(head_commit.get("message") or "").strip()[:500]
        if isinstance(head_commit, dict)
        else None
    )

    ci_status_label = "SKIPPED"
    if service.ci_required:
        try:
            ci_result = github_ci_service.verify_commit_ci_passed(
                repo_url=service.git_repo_url,
                commit_sha=clean_sha,
                http_client=ci_http_client,
            )
        except GitHubCIError as exc:
            _record_delivery(
                db,
                service_id=service.id,
                delivery_id=delivery_id,
                delivery_dedup_key=delivery_id,
                event_type=event_type,
                repository_full_name=repo_full_name,
                git_ref=raw_ref,
                commit_sha=clean_sha,
                ci_status="ERROR",
                signature_valid=True,
                outcome="CI_ERROR",
                detail=str(exc),
            )
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

        ci_status_label = ci_result.status
        service.last_ci_status = ci_result.status
        service.last_ci_commit_sha = clean_sha
        service.last_ci_checked_at = datetime.now(timezone.utc)
        db.commit()

        if not ci_result.passed:
            _record_delivery(
                db,
                service_id=service.id,
                delivery_id=delivery_id,
                delivery_dedup_key=delivery_id,
                event_type=event_type,
                repository_full_name=repo_full_name,
                git_ref=raw_ref,
                commit_sha=clean_sha,
                ci_status=ci_result.status,
                signature_valid=True,
                outcome="CI_FAILED",
                detail=ci_result.reason,
            )
            raise HTTPException(
                status_code=status.HTTP_412_PRECONDITION_FAILED,
                detail=ci_result.reason,
            )

    try:
        owner_id = service.project.owner_id if service.project else None
        dep = deploy_pipeline.enqueue_webhook_deployment(
            db=db,
            service=service,
            commit_sha=clean_sha,
            commit_message=commit_msg,
            triggered_by_user_id=owner_id,
        )
    except DuplicateDeploymentError as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref,
            commit_sha=clean_sha,
            ci_status=ci_status_label,
            signature_valid=True,
            outcome="CONFLICT",
            detail=str(exc),
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except AutomationDisabledError as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref,
            commit_sha=clean_sha,
            ci_status=ci_status_label,
            signature_valid=True,
            outcome="DISABLED",
            detail=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)
        ) from exc
    except DeploymentConfigError as exc:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref,
            commit_sha=clean_sha,
            ci_status=ci_status_label,
            signature_valid=True,
            outcome="REJECTED",
            detail=str(exc),
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    try:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=delivery_id,
            delivery_dedup_key=delivery_id,
            event_type=event_type,
            repository_full_name=repo_full_name,
            git_ref=raw_ref,
            commit_sha=clean_sha,
            ci_status=ci_status_label,
            signature_valid=True,
            outcome="ACCEPTED",
            detail=f"Queued WEBHOOK deployment #{dep.id} for commit {clean_sha[:8]}.",
            deployment_id=dep.id,
        )
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Duplicate X-GitHub-Delivery '{delivery_id}' already processed.",
        ) from exc

    return status.HTTP_202_ACCEPTED, WebhookIngestResponse(
        outcome="ACCEPTED",
        delivery_id=delivery_id,
        event_type=event_type,
        service_id=service.id,
        commit_sha=clean_sha,
        ci_status=ci_status_label,
        deployment_id=dep.id,
        detail=f"Queued automated WEBHOOK deployment #{dep.id} for commit {clean_sha[:8]}.",
    )


def sync_service_ci_and_deploy(
    db: Session,
    service: Service,
    triggered_by_user_id: int,
    ci_http_client: Optional[httpx.Client] = None,
) -> CISyncResponse:
    """Tunnel-free CI Sync: inspects GitHub Actions CI for configured branch and triggers CD if qualifying."""
    try:
        enforce_approved_git_repository(service.git_provider, service.git_repo_url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    try:
        commit_sha, ci_result = github_ci_service.find_latest_successful_branch_commit(
            repo_url=service.git_repo_url,
            branch=service.git_branch,
            http_client=ci_http_client,
        )
    except GitHubCIError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    service.last_ci_status = ci_result.status
    service.last_ci_commit_sha = commit_sha or None
    service.latest_remote_commit_sha = commit_sha or None
    now_ts = datetime.now(timezone.utc)
    service.last_ci_checked_at = now_ts
    service.last_poll_at = now_ts
    service.last_poll_error = None
    db.commit()

    sync_delivery_id = f"ci-sync-svc{service.id}-{uuid.uuid4().hex[:12]}"

    if not commit_sha or not ci_result.passed:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=sync_delivery_id,
            delivery_dedup_key=None,
            event_type="ci_sync",
            git_ref=f"refs/heads/{service.git_branch}",
            commit_sha=commit_sha,
            ci_status=ci_result.status,
            signature_valid=True,
            outcome="CI_FAILED",
            detail=ci_result.reason,
        )
        return CISyncResponse(
            service_id=service.id,
            branch=service.git_branch,
            commit_sha=commit_sha,
            ci_status=ci_result.status,
            queued=False,
            detail=ci_result.reason,
        )

    if not service.auto_deploy_enabled:
        _record_delivery(
            db,
            service_id=service.id,
            delivery_id=sync_delivery_id,
            delivery_dedup_key=None,
            event_type="ci_sync",
            git_ref=f"refs/heads/{service.git_branch}",
            commit_sha=commit_sha,
            ci_status=ci_result.status,
            signature_valid=True,
            outcome="DISABLED",
            detail=f"CI passed for {commit_sha[:8]}, but auto-deploy is disabled.",
        )
        return CISyncResponse(
            service_id=service.id,
            branch=service.git_branch,
            commit_sha=commit_sha,
            ci_status=ci_result.status,
            queued=False,
            detail=f"CI passed for commit {commit_sha[:8]}, but automatic deployment is disabled for this service.",
        )

    if service.last_healthy_img and f":{commit_sha[:8]}-d" in service.last_healthy_img:
        return CISyncResponse(
            service_id=service.id,
            branch=service.git_branch,
            commit_sha=commit_sha,
            ci_status=ci_result.status,
            queued=False,
            detail=f"Commit {commit_sha[:8]} is already deployed as the active healthy release.",
        )

    try:
        dep = deploy_pipeline.enqueue_webhook_deployment(
            db=db,
            service=service,
            commit_sha=commit_sha,
            commit_message=f"CI Sync verified deploy for {commit_sha[:8]}",
            triggered_by_user_id=triggered_by_user_id,
            enforce_mode=False,
        )
    except AutomationDisabledError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except DuplicateDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except DeploymentConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc

    _record_delivery(
        db,
        service_id=service.id,
        delivery_id=sync_delivery_id,
        delivery_dedup_key=None,
        event_type="ci_sync",
        git_ref=f"refs/heads/{service.git_branch}",
        commit_sha=commit_sha,
        ci_status=ci_result.status,
        signature_valid=True,
        outcome="ACCEPTED",
        detail=f"CI Sync queued WEBHOOK deployment #{dep.id} for {commit_sha[:8]}.",
        deployment_id=dep.id,
    )
    return CISyncResponse(
        service_id=service.id,
        branch=service.git_branch,
        commit_sha=commit_sha,
        ci_status=ci_result.status,
        queued=True,
        deployment_id=dep.id,
        detail=f"Verified CI and queued deployment #{dep.id} for commit {commit_sha[:8]}.",
    )
