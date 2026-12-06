"""Bounded background CI polling worker for tunnel-free automated GitHub CD."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Callable, Optional

import httpx
from sqlalchemy.orm import Session, selectinload

from app.core.git_providers import enforce_approved_git_repository
from app.database import SessionLocal
from app.models.deployment import DeploymentTrigger
from app.models.service import AutoDeployMode, Service
from app.services import deploy_pipeline, github_ci_service
from app.services.deploy_pipeline import (
    AutomationDisabledError,
    DeploymentConfigError,
    DuplicateDeploymentError,
)
from app.services.docker_service import redact_secrets
from app.services.github_ci_service import (
    GitHubCIError,
    GitHubETagCache,
    GitHubRateLimitError,
    github_etag_cache,
)

logger = logging.getLogger(__name__)

DEFAULT_SCHEDULER_TICK_SEC = 15.0
UNAUTH_SAFE_BASE_INTERVAL_SEC = 150
UNAUTH_PER_SERVICE_SEC = 80
RATE_LIMIT_MAX_BACKOFF_SEC = 7200.0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def compute_effective_poll_interval(
    configured_interval_sec: int,
    active_poll_service_count: int,
    has_token: bool,
) -> int:
    """Enforces safe conservative intervals when GitHub API requests are unauthenticated."""
    base = max(30, min(3600, int(configured_interval_sec or 120)))
    if has_token:
        return base
    count = max(1, int(active_poll_service_count))
    unauth_floor = max(UNAUTH_SAFE_BASE_INTERVAL_SEC, count * UNAUTH_PER_SERVICE_SEC)
    return max(base, unauth_floor)


def _token_scrub() -> list[str]:
    from app.config import settings

    tok = (settings.GITHUB_CI_READ_TOKEN or "").strip()
    return [tok] if tok else []


class CIPollingManager:
    """Single-thread non-overlapping scheduler polling enabled CI_POLLING services."""

    def __init__(
        self,
        session_factory: Callable[[], Session] = SessionLocal,
        tick_interval_sec: float = DEFAULT_SCHEDULER_TICK_SEC,
        etag_cache: GitHubETagCache = github_etag_cache,
    ) -> None:
        self._session_factory = session_factory
        self._tick_interval_sec = max(0.05, float(tick_interval_sec))
        self._etag_cache = etag_cache
        self._stop_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._cycle_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._rate_limit_until_epoch: float = 0.0

    def start(self) -> None:
        retiring_thread: Optional[threading.Thread] = None
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                if not self._stop_event.is_set():
                    return
                retiring_thread = self._thread
        if retiring_thread is not None:
            retiring_thread.join(timeout=5.0)
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            worker_stop = threading.Event()
            self._stop_event = worker_stop
            self._thread = threading.Thread(
                target=self._poll_loop,
                args=(worker_stop,),
                name="kubedeploy-ci-poller",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        thread_to_join: Optional[threading.Thread] = None
        with self._lifecycle_lock:
            if self._thread is None:
                return
            self._stop_event.set()
            thread_to_join = self._thread
        if thread_to_join is not None and thread_to_join.is_alive():
            thread_to_join.join(timeout=timeout)
        with self._lifecycle_lock:
            if self._thread is thread_to_join and not thread_to_join.is_alive():
                self._thread = None

    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    def reset_backoff(self) -> None:
        self._rate_limit_until_epoch = 0.0

    def _poll_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.is_set():
            try:
                self.run_poll_cycle()
            except Exception:
                logger.exception("Unhandled exception in CI polling scheduler cycle")
            if stop_event.wait(timeout=self._tick_interval_sec):
                break

    def run_poll_cycle(
        self,
        *,
        now: Optional[datetime] = None,
        http_client: Optional[httpx.Client] = None,
        force: bool = False,
    ) -> dict[int, str]:
        """Executes one non-overlapping polling sweep across eligible enabled services."""
        if not self._cycle_lock.acquire(blocking=False):
            return {}

        outcomes: dict[int, str] = {}
        try:
            current_time = now or _utc_now()
            current_epoch = current_time.timestamp()
            if not force and current_epoch < self._rate_limit_until_epoch:
                return outcomes

            db = self._session_factory()
            try:
                eligible_services = (
                    db.query(Service)
                    .options(selectinload(Service.project))
                    .filter(
                        Service.auto_deploy_enabled.is_(True),
                        Service.auto_deploy_mode.in_(
                            (AutoDeployMode.CI_POLLING.value, AutoDeployMode.BOTH.value)
                        ),
                    )
                    .order_by(Service.id.asc())
                    .all()
                )
                eligible_count = len(eligible_services)
                if eligible_count == 0:
                    return outcomes

                has_token = github_ci_service.has_github_read_token()
                for svc in eligible_services:
                    if self._stop_event.is_set():
                        break
                    if not force and current_time.timestamp() < self._rate_limit_until_epoch:
                        outcomes[svc.id] = "RATE_LIMITED_BACKOFF"
                        continue
                    outcome = self.poll_service(
                        db=db,
                        service=svc,
                        eligible_count=eligible_count,
                        has_token=has_token,
                        now=current_time,
                        http_client=http_client,
                        force=force,
                    )
                    outcomes[svc.id] = outcome
            finally:
                db.close()
        finally:
            self._cycle_lock.release()
        return outcomes

    def poll_service(
        self,
        *,
        db: Session,
        service: Service,
        eligible_count: int = 1,
        has_token: Optional[bool] = None,
        now: Optional[datetime] = None,
        http_client: Optional[httpx.Client] = None,
        force: bool = False,
    ) -> str:
        """Evaluates one eligible service and enqueues CI_POLL deployment iff safe & qualified."""
        current_time = now or _utc_now()
        token_present = github_ci_service.has_github_read_token() if has_token is None else has_token

        if not service.auto_deploy_enabled:
            return "DISABLED"
        if service.auto_deploy_mode not in (
            AutoDeployMode.CI_POLLING.value,
            AutoDeployMode.BOTH.value,
        ):
            return "MODE_NOT_POLLING"
        if not service.ci_required:
            service.last_poll_at = current_time
            service.last_poll_status = "CI_REQUIRED_FALSE"
            service.last_poll_error = "Automatic CI polling requires mandatory CI checks (ci_required=true)."
            db.commit()
            return "CI_REQUIRED_FALSE"

        effective_interval = compute_effective_poll_interval(
            service.poll_interval_sec, eligible_count, token_present
        )
        if not force and service.last_poll_at is not None:
            prev_poll = (
                service.last_poll_at
                if service.last_poll_at.tzinfo
                else service.last_poll_at.replace(tzinfo=timezone.utc)
            )
            elapsed = (current_time - prev_poll).total_seconds()
            if elapsed < effective_interval:
                return "INTERVAL_NOT_ELAPSED"

        if deploy_pipeline.has_active_deployment(db, service.id):
            service.last_poll_at = current_time
            service.last_poll_status = "BLOCKED_ACTIVE"
            service.last_poll_error = None
            db.commit()
            return "BLOCKED_ACTIVE"

        try:
            enforce_approved_git_repository(service.git_provider, service.git_repo_url)
        except ValueError as exc:
            service.last_poll_at = current_time
            service.last_poll_status = "ERROR"
            service.last_poll_error = redact_secrets(str(exc), _token_scrub())[:1000]
            db.commit()
            return "ERROR"

        deployed_sha = deploy_pipeline.get_deployed_commit_sha(db, service)
        skip_shas = frozenset(
            sha for sha in (deployed_sha, service.last_failed_commit_sha) if sha
        )

        try:
            head_info, ci_res = github_ci_service.verify_branch_head_ci(
                repo_url=service.git_repo_url,
                branch=service.git_branch,
                http_client=http_client,
                etag_cache=self._etag_cache,
                skip_check_runs_for_shas=skip_shas,
            )
        except GitHubRateLimitError as exc:
            reset_wait_sec = (
                max(0.0, float(exc.reset_epoch) - current_time.timestamp() + 2.0)
                if exc.reset_epoch is not None
                else 0.0
            )
            backoff_sec = min(
                RATE_LIMIT_MAX_BACKOFF_SEC,
                max(60.0, float(exc.retry_after_sec), reset_wait_sec),
            )
            self._rate_limit_until_epoch = current_time.timestamp() + backoff_sec
            service.last_poll_at = current_time
            service.last_poll_status = "RATE_LIMITED"
            service.last_poll_error = redact_secrets(str(exc), _token_scrub())[:1000]
            db.commit()
            return "RATE_LIMITED"
        except GitHubCIError as exc:
            service.last_poll_at = current_time
            service.last_poll_status = "ERROR"
            service.last_poll_error = redact_secrets(str(exc), _token_scrub())[:1000]
            db.commit()
            return "ERROR"

        head_sha = head_info.commit_sha

        def _apply_telemetry() -> None:
            service.latest_remote_commit_sha = head_sha
            service.last_poll_at = current_time
            service.last_poll_error = None

        if ci_res is None:
            _apply_telemetry()
            if head_sha == service.last_failed_commit_sha:
                service.last_poll_status = "SKIPPED_FAILED"
                db.commit()
                return "SKIPPED_FAILED"
            service.last_poll_status = "SKIPPED_DEPLOYED"
            db.commit()
            return "SKIPPED_DEPLOYED"

        def _apply_ci_telemetry() -> None:
            _apply_telemetry()
            service.last_ci_status = ci_res.status
            service.last_ci_commit_sha = head_sha
            service.last_ci_checked_at = current_time

        if not ci_res.passed:
            _apply_ci_telemetry()
            status_map = {
                "PENDING": "PENDING_CI",
                "FAILED": "CI_FAILED",
                "NOT_FOUND": "MISSING_CI",
            }
            service.last_poll_status = status_map.get(ci_res.status, "CI_NOT_PASSED")
            db.commit()
            return service.last_poll_status

        owner_id = service.project.owner_id if service.project else None
        try:
            dep = deploy_pipeline.enqueue_automated_deployment(
                db=db,
                service=service,
                commit_sha=head_sha,
                commit_message=head_info.commit_message or f"CI Poll verified deploy for {head_sha[:8]}",
                triggered_by_user_id=owner_id,
                trigger_type=DeploymentTrigger.CI_POLL,
                deduplicate_commit=True,
            )
        except AutomationDisabledError as exc:
            _apply_ci_telemetry()
            msg = str(exc)
            if "ci_required" in msg.lower():
                service.last_poll_status = "CI_REQUIRED_FALSE"
            elif "mode" in msg.lower():
                service.last_poll_status = "MODE_NOT_POLLING"
            else:
                service.last_poll_status = "DISABLED"
            db.commit()
            return service.last_poll_status
        except DuplicateDeploymentError as exc:
            _apply_ci_telemetry()
            service.last_poll_status = "SKIPPED_DUPLICATE"
            db.commit()
            logger.debug("CI poll skipped duplicate for service %s: %s", service.id, exc)
            return "SKIPPED_DUPLICATE"
        except DeploymentConfigError as exc:
            _apply_ci_telemetry()
            service.last_poll_status = "ERROR"
            service.last_poll_error = redact_secrets(str(exc), _token_scrub())[:1000]
            db.commit()
            return "ERROR"

        _apply_ci_telemetry()
        service.last_poll_status = "QUEUED"
        db.commit()
        return "QUEUED"


ci_polling_manager = CIPollingManager()
