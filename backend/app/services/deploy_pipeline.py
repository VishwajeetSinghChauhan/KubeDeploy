"""Serialized deployment execution pipeline, queue worker, and crash recovery.

Design constraints:
- Single worker thread strictly serializes Git/Docker/kind/K8s deployments so host
  RAM (7.44 GiB budget) is protected from concurrent image builds.
- Every pipeline stage transition is committed persistently to PostgreSQL.
- Duplicate active deployments on the same service are rejected with DuplicateDeploymentError.
- Startup recovery marks interrupted in-progress jobs as failed and preserves the
  service's last known-good image reference (`current_image` / `last_healthy_img`).
- Rollback transitions to SUCCESS only after verifying K8s deployment rollout health.
"""

from __future__ import annotations

import logging
import queue
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session, selectinload

from app.core.encryption import EncryptionConfigError, SecretDecryptionError
from app.core.metrics import (
    KUBEDEPLOY_DEPLOYMENTS_ACTIVE,
    record_deployment_outcome,
)
from app.core.git_providers import (
    validate_dockerfile_path,
    validate_git_branch,
    validate_git_repository,
)
from app.database import SessionLocal
from app.models.deployment import (
    ACTIVE_DEPLOYMENT_STATUSES,
    Deployment,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.models.project import Project
from app.models.service import Service
from app.services import docker_service, git_service, k8s_service
from app.services.docker_service import (
    BoundedLogWriter,
    DockerBuildError,
    KindLoadError,
    redact_secrets,
)
from app.services.git_service import GitExecutionError
from app.services.k8s_service import (
    K8sDeploymentError,
    K8sOwnershipError,
    K8sRolloutError,
    K8sValidationError,
)

logger = logging.getLogger(__name__)


class DuplicateDeploymentError(RuntimeError):
    """Raised when an active deployment is already queued or running for a service."""


class RollbackValidationError(ValueError):
    """Raised when no valid prior successful deployment exists for rollback."""


class DeploymentNotFoundError(LookupError):
    """Raised when a requested deployment record does not exist for the target service."""


class DeploymentConfigError(ValueError):
    """Raised when a service's repository/dockerfile configuration fails pre-flight validation."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _compute_duration_sec(started_at: datetime, finished_at: datetime) -> int:
    start = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
    return max(0, int((finished_at - start).total_seconds()))


def _validate_service_deploy_contract(service: Service) -> None:
    try:
        validate_git_repository(service.git_provider, service.git_repo_url)
        validate_git_branch(service.git_branch)
        validate_dockerfile_path(service.dockerfile_path)
    except ValueError as exc:
        raise DeploymentConfigError(f"Service '{service.name}' failed pre-flight validation: {exc}") from exc


def has_active_deployment(db: Session, service_id: int) -> bool:
    return (
        db.query(Deployment.id)
        .filter(
            Deployment.service_id == service_id,
            Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
        )
        .first()
        is not None
    )


def resolve_rollback_target(
    db: Session,
    service: Service,
    target_deployment_id: Optional[int] = None,
) -> Deployment:
    """Selects and validates a prior successful deployment to roll back to."""
    if target_deployment_id is not None:
        target = (
            db.query(Deployment)
            .filter(
                Deployment.id == target_deployment_id,
                Deployment.service_id == service.id,
            )
            .first()
        )
        if target is None:
            raise DeploymentNotFoundError(
                f"Deployment id={target_deployment_id} was not found for service '{service.name}'."
            )
        if target.status != DeploymentStatus.SUCCESS.value or not target.image_tag:
            raise RollbackValidationError(
                f"Deployment id={target_deployment_id} is not a verified successful release."
            )
        return target

    latest_dep = (
        db.query(Deployment)
        .filter(Deployment.service_id == service.id)
        .order_by(Deployment.id.desc())
        .first()
    )
    successful_deps = (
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
    if not successful_deps:
        raise RollbackValidationError(
            f"No prior successful deployment exists for service '{service.name}'."
        )

    # If the latest attempt failed, roll back to the latest known-good SUCCESS release.
    if latest_dep is not None and latest_dep.status != DeploymentStatus.SUCCESS.value:
        return successful_deps[0]

    # Otherwise latest deployment was SUCCESS: roll back to a prior distinct image release.
    current_healthy = service.last_healthy_img or service.current_image
    for candidate in successful_deps:
        if candidate.image_tag and candidate.image_tag != current_healthy:
            return candidate

    raise RollbackValidationError(
        f"No earlier distinct successful deployment version is available to roll back '{service.name}'."
    )


def enqueue_service_deployment(
    db: Session,
    service: Service,
    triggered_by_user_id: int,
    trigger_type: DeploymentTrigger = DeploymentTrigger.MANUAL,
    enqueue_worker: bool = True,
) -> Deployment:
    """Locks the service row, prevents duplicates, persists QUEUED Deployment, and enqueues work."""
    locked_service = (
        db.query(Service)
        .filter(Service.id == service.id)
        .with_for_update()
        .first()
    )
    if locked_service is None:
        raise DeploymentNotFoundError(f"Service id={service.id} was not found.")

    if has_active_deployment(db, locked_service.id):
        raise DuplicateDeploymentError(
            f"Service '{locked_service.name}' already has a deployment in progress."
        )

    _validate_service_deploy_contract(locked_service)

    dep = Deployment(
        service_id=locked_service.id,
        triggered_by_user_id=triggered_by_user_id,
        previous_image_tag=locked_service.last_healthy_img or locked_service.current_image,
        trigger_type=trigger_type.value,
        status=DeploymentStatus.QUEUED.value,
        current_stage=DeploymentStatus.QUEUED.value,
    )
    db.add(dep)
    db.commit()
    db.refresh(dep)

    if enqueue_worker:
        deployment_queue.enqueue(dep.id)
    return dep


def enqueue_webhook_deployment(
    db: Session,
    service: Service,
    commit_sha: str,
    commit_message: Optional[str] = None,
    triggered_by_user_id: Optional[int] = None,
    enqueue_worker: bool = True,
) -> Deployment:
    """Locks the service row, pins exact commit_sha, prevents duplicates, and enqueues WEBHOOK deploy."""
    clean_sha = git_service.validate_commit_sha(commit_sha)
    locked_service = (
        db.query(Service)
        .filter(Service.id == service.id)
        .with_for_update()
        .first()
    )
    if locked_service is None:
        raise DeploymentNotFoundError(f"Service id={service.id} was not found.")

    if has_active_deployment(db, locked_service.id):
        raise DuplicateDeploymentError(
            f"Service '{locked_service.name}' already has a deployment in progress."
        )

    _validate_service_deploy_contract(locked_service)

    dep = Deployment(
        service_id=locked_service.id,
        triggered_by_user_id=triggered_by_user_id,
        commit_sha=clean_sha,
        commit_message=commit_message[:500] if commit_message else None,
        previous_image_tag=locked_service.last_healthy_img or locked_service.current_image,
        trigger_type=DeploymentTrigger.WEBHOOK.value,
        status=DeploymentStatus.QUEUED.value,
        current_stage=DeploymentStatus.QUEUED.value,
    )
    db.add(dep)
    db.commit()
    db.refresh(dep)

    if enqueue_worker:
        deployment_queue.enqueue(dep.id)
    return dep


def enqueue_project_deployment(
    db: Session,
    project: Project,
    triggered_by_user_id: int,
    enqueue_worker: bool = True,
) -> list[Deployment]:
    """Queues deployments for all services in a project atomically in deterministic ID order."""
    services = (
        db.query(Service)
        .filter(Service.project_id == project.id)
        .order_by(Service.id.asc())
        .with_for_update()
        .all()
    )
    if not services:
        raise DeploymentConfigError(
            f"Project '{project.name}' has no registered microservices to deploy."
        )

    for svc in services:
        if has_active_deployment(db, svc.id):
            raise DuplicateDeploymentError(
                f"Service '{svc.name}' already has a deployment in progress."
            )
        _validate_service_deploy_contract(svc)

    created: list[Deployment] = []
    for svc in services:
        dep = Deployment(
            service_id=svc.id,
            triggered_by_user_id=triggered_by_user_id,
            previous_image_tag=svc.last_healthy_img or svc.current_image,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep)
        created.append(dep)

    db.commit()
    for dep in created:
        db.refresh(dep)
        if enqueue_worker:
            deployment_queue.enqueue(dep.id)

    return created


def enqueue_rollback_deployment(
    db: Session,
    service: Service,
    triggered_by_user_id: int,
    target_deployment_id: Optional[int] = None,
    enqueue_worker: bool = True,
) -> Deployment:
    """Locks the service row, validates rollback target, persists QUEUED rollback, and enqueues."""
    locked_service = (
        db.query(Service)
        .filter(Service.id == service.id)
        .with_for_update()
        .first()
    )
    if locked_service is None:
        raise DeploymentNotFoundError(f"Service id={service.id} was not found.")

    if has_active_deployment(db, locked_service.id):
        raise DuplicateDeploymentError(
            f"Service '{locked_service.name}' already has a deployment in progress."
        )

    target = resolve_rollback_target(db, locked_service, target_deployment_id)
    summary_msg = f"Rollback to deployment #{target.id}"
    if target.commit_message:
        summary_msg = f"{summary_msg}: {target.commit_message}"

    dep = Deployment(
        service_id=locked_service.id,
        triggered_by_user_id=triggered_by_user_id,
        commit_sha=target.commit_sha,
        commit_message=summary_msg[:500],
        image_tag=target.image_tag,
        previous_image_tag=locked_service.last_healthy_img or locked_service.current_image,
        trigger_type=DeploymentTrigger.ROLLBACK.value,
        status=DeploymentStatus.QUEUED.value,
        current_stage=DeploymentStatus.QUEUED.value,
    )
    db.add(dep)
    db.commit()
    db.refresh(dep)

    if enqueue_worker:
        deployment_queue.enqueue(dep.id)
    return dep


def enqueue_webhook_deployment(
    db: Session,
    service: Service,
    commit_sha: str,
    commit_message: Optional[str] = None,
    triggered_by_user_id: Optional[int] = None,
    enqueue_worker: bool = True,
) -> Deployment:
    """Locks the service row, pins exact commit_sha, prevents duplicates, and enqueues WEBHOOK deploy."""
    clean_sha = git_service.validate_commit_sha(commit_sha)
    locked_service = (
        db.query(Service)
        .filter(Service.id == service.id)
        .with_for_update()
        .first()
    )
    if locked_service is None:
        raise DeploymentNotFoundError(f"Service id={service.id} was not found.")

    if has_active_deployment(db, locked_service.id):
        raise DuplicateDeploymentError(
            f"Service '{locked_service.name}' already has a deployment in progress."
        )

    _validate_service_deploy_contract(locked_service)

    dep = Deployment(
        service_id=locked_service.id,
        triggered_by_user_id=triggered_by_user_id,
        commit_sha=clean_sha,
        commit_message=commit_message[:500] if commit_message else None,
        previous_image_tag=locked_service.last_healthy_img or locked_service.current_image,
        trigger_type=DeploymentTrigger.WEBHOOK.value,
        status=DeploymentStatus.QUEUED.value,
        current_stage=DeploymentStatus.QUEUED.value,
    )
    db.add(dep)
    db.commit()
    db.refresh(dep)

    if enqueue_worker:
        deployment_queue.enqueue(dep.id)
    return dep


def recover_interrupted_deployments(
    session_factory: Callable[[], Session] = SessionLocal,
) -> int:
    """Marks in-progress deployments left over from a prior server process as failed.

    Preserves `service.current_image` and `service.last_healthy_img`.
    """
    db = session_factory()
    recovered = 0
    try:
        interrupted = (
            db.query(Deployment)
            .filter(Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES))
            .all()
        )
        now = _utc_now()
        for dep in interrupted:
            stage = dep.current_stage or dep.status
            if stage in {
                DeploymentStatus.CLONING.value,
                DeploymentStatus.BUILDING.value,
                DeploymentStatus.LOADING_IMAGE.value,
            }:
                dep.status = DeploymentStatus.BUILD_FAILED.value
            elif stage == DeploymentStatus.VERIFYING.value:
                dep.status = DeploymentStatus.HEALTH_CHECK_FAILED.value
            else:
                dep.status = DeploymentStatus.DEPLOY_FAILED.value

            dep.finished_at = now
            dep.duration_sec = _compute_duration_sec(dep.started_at, now)
            dep.error_summary = (
                f"Deployment interrupted during stage '{stage}' due to control-plane restart."
            )
            record_deployment_outcome(
                dep.trigger_type, dep.status, dep.duration_sec
            )
            recovered += 1

        if recovered:
            db.commit()
        return recovered
    finally:
        db.close()


def execute_deployment_job(
    deployment_id: int,
    session_factory: Callable[[], Session] = SessionLocal,
    core_v1: Any = None,
    apps_v1: Any = None,
) -> None:
    """Executes one queued deployment end-to-end with persistent stage updates and cleanup."""
    db = session_factory()
    secret_vals_for_scrub: list[str] = []
    clone_workspace_root: Optional[Path] = None
    active_counted = False

    try:
        deployment = (
            db.query(Deployment)
            .options(selectinload(Deployment.service).selectinload(Service.project))
            .filter(Deployment.id == deployment_id)
            .first()
        )
        if deployment is None or deployment.service is None or deployment.service.project is None:
            return
        if deployment.status not in ACTIVE_DEPLOYMENT_STATUSES:
            return

        KUBEDEPLOY_DEPLOYMENTS_ACTIVE.inc()
        active_counted = True

        service = deployment.service
        project = service.project
        log_writer = BoundedLogWriter(deployment.id)
        deployment.log_file_path = str(log_writer.log_path)
        db.commit()

        def _transition(status: DeploymentStatus, stage: Optional[DeploymentStatus] = None) -> None:
            deployment.status = status.value
            deployment.current_stage = (stage or status).value
            db.commit()
            log_writer.write_line(f"Stage transitioned to {deployment.status}")

        def _fail(status: DeploymentStatus, message: str) -> None:
            sanitized = redact_secrets(message, secret_vals_for_scrub)[:1000]
            log_writer.write_line(f"ERROR [{status.value}]: {sanitized}")
            now = _utc_now()
            deployment.status = status.value
            deployment.finished_at = now
            deployment.duration_sec = _compute_duration_sec(deployment.started_at, now)
            deployment.error_summary = sanitized
            db.commit()
            record_deployment_outcome(
                deployment.trigger_type, deployment.status, deployment.duration_sec
            )

        image_tag: Optional[str] = deployment.image_tag

        if deployment.trigger_type == DeploymentTrigger.ROLLBACK.value:
            if not image_tag:
                _fail(DeploymentStatus.DEPLOY_FAILED, "Rollback record is missing target image_tag.")
                return
            log_writer.write_line(f"Starting rollback to image '{image_tag}'...")
            try:
                docker_service.verify_image_in_kind_runtime(image_tag=image_tag)
                log_writer.write_line(f"Verified rollback image '{image_tag}' in kind runtime.")
            except KindLoadError as exc:
                _fail(DeploymentStatus.DEPLOY_FAILED, str(exc))
                return
        else:
            # Stage 1: CLONING
            _transition(DeploymentStatus.CLONING)
            target_sha = (
                deployment.commit_sha
                if deployment.trigger_type == DeploymentTrigger.WEBHOOK.value
                and deployment.commit_sha
                else None
            )
            try:
                clone_result = git_service.clone_repository(
                    deployment_id=deployment.id,
                    git_provider=service.git_provider,
                    git_repo_url=service.git_repo_url,
                    git_branch=service.git_branch,
                    dockerfile_path=service.dockerfile_path,
                    target_commit_sha=target_sha,
                )
                clone_workspace_root = clone_result.workspace_dir.parent
                deployment.commit_sha = clone_result.commit_sha
                deployment.commit_message = clone_result.commit_message
                db.commit()
                log_writer.write_line(
                    f"Checked out {clone_result.commit_sha[:8]} ({clone_result.commit_message})"
                )
            except GitExecutionError as exc:
                _fail(DeploymentStatus.BUILD_FAILED, str(exc))
                return

            # Stage 2: BUILDING (always cleans up cloned source workspace afterwards)
            _transition(DeploymentStatus.BUILDING)
            try:
                image_tag = docker_service.build_deterministic_image_tag(
                    project_name=project.name,
                    service_name=service.name,
                    commit_sha=clone_result.commit_sha,
                    deployment_id=deployment.id,
                )
                deployment.image_tag = image_tag
                db.commit()
                docker_service.build_docker_image(
                    deployment_id=deployment.id,
                    repo_dir=clone_result.workspace_dir,
                    dockerfile_path=clone_result.dockerfile_abs_path,
                    image_tag=image_tag,
                    log_writer=log_writer,
                )
            except (DockerBuildError, ValueError) as exc:
                _fail(DeploymentStatus.BUILD_FAILED, str(exc))
                return
            finally:
                if clone_workspace_root is not None:
                    try:
                        git_service.cleanup_workspace(clone_workspace_root)
                    except GitExecutionError:
                        logger.warning("Workspace cleanup warning for deployment %s", deployment.id)
                    clone_workspace_root = None

            # Stage 3: LOADING_IMAGE
            _transition(DeploymentStatus.LOADING_IMAGE)
            try:
                docker_service.load_image_into_kind(image_tag=image_tag, log_writer=log_writer)
            except KindLoadError as exc:
                _fail(DeploymentStatus.BUILD_FAILED, str(exc))
                return

        # Stage 4: DEPLOYING
        _transition(DeploymentStatus.DEPLOYING)
        secret_env: dict[str, str] = {}
        try:
            k8s_service.ensure_namespace(project=project, core_v1=core_v1)
            plain_env, secret_env = k8s_service.split_and_resolve_service_env_vars(service.env_vars)
            secret_vals_for_scrub.extend(secret_env.values())
            log_writer.add_secret_values(secret_vals_for_scrub)

            k8s_service.upsert_service_secret(
                project=project,
                service=service,
                secret_env=secret_env,
                core_v1=core_v1,
            )
            secret_keys = sorted(secret_env.keys())
            secret_env.clear()

            k8s_service.upsert_service_deployment(
                project=project,
                service=service,
                image_tag=image_tag,
                deployment_id=deployment.id,
                plain_env=plain_env,
                secret_keys=secret_keys,
                apps_v1=apps_v1,
            )
            k8s_service.upsert_kubernetes_service(
                project=project,
                service=service,
                core_v1=core_v1,
            )
            log_writer.write_line(
                f"Applied Kubernetes Secret, Deployment, and Service in '{project.namespace}'."
            )
        except (
            EncryptionConfigError,
            SecretDecryptionError,
            K8sValidationError,
            K8sOwnershipError,
            K8sDeploymentError,
        ) as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc))
            return
        finally:
            secret_env.clear()

        # Stage 5: VERIFYING
        _transition(DeploymentStatus.VERIFYING)
        try:
            k8s_service.wait_for_deployment_rollout(
                project=project,
                service=service,
                target_replicas=service.replicas,
                deployment_id=deployment.id,
                apps_v1=apps_v1,
                core_v1=core_v1,
                log_writer=log_writer,
            )
        except (K8sOwnershipError, K8sDeploymentError, K8sValidationError) as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc))
            return
        except K8sRolloutError as exc:
            _fail(DeploymentStatus.HEALTH_CHECK_FAILED, str(exc))
            return

        # Terminal SUCCESS: promote current_image and last_healthy_img ONLY after verified rollout.
        now = _utc_now()
        service.current_image = image_tag
        service.last_healthy_img = image_tag
        deployment.status = DeploymentStatus.SUCCESS.value
        deployment.current_stage = DeploymentStatus.SUCCESS.value
        deployment.finished_at = now
        deployment.duration_sec = _compute_duration_sec(deployment.started_at, now)
        deployment.error_summary = None
        db.commit()
        record_deployment_outcome(
            deployment.trigger_type, deployment.status, deployment.duration_sec
        )
        log_writer.write_line(f"Deployment #{deployment.id} succeeded with image '{image_tag}'.")
    except Exception as exc:
        logger.exception("Unhandled error in deployment job %s", deployment_id)
        try:
            deployment = db.query(Deployment).filter(Deployment.id == deployment_id).first()
            if deployment is not None and deployment.status in ACTIVE_DEPLOYMENT_STATUSES:
                now = _utc_now()
                deployment.status = DeploymentStatus.DEPLOY_FAILED.value
                deployment.finished_at = now
                deployment.duration_sec = _compute_duration_sec(deployment.started_at, now)
                deployment.error_summary = redact_secrets(
                    f"Unexpected pipeline failure: {exc}", secret_vals_for_scrub
                )[:1000]
                db.commit()
                record_deployment_outcome(
                    deployment.trigger_type, deployment.status, deployment.duration_sec
                )
        except Exception:
            db.rollback()
    finally:
        if active_counted:
            KUBEDEPLOY_DEPLOYMENTS_ACTIVE.dec()
        secret_vals_for_scrub.clear()
        if clone_workspace_root is not None:
            try:
                git_service.cleanup_workspace(clone_workspace_root)
            except Exception:
                pass
        db.close()


class DeploymentQueueManager:
    """Serialized single-worker FIFO queue for executing deployment jobs."""

    def __init__(
        self,
        job_runner: Callable[[int], None] = execute_deployment_job,
    ) -> None:
        self._queue: queue.Queue[Optional[int]] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._job_runner = job_runner

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._worker_loop,
                name="kubedeploy-worker",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        thread_to_join: Optional[threading.Thread] = None
        with self._lock:
            if self._thread is None:
                return
            self._stop_event.set()
            self._queue.put(None)
            thread_to_join = self._thread
            self._thread = None
        if thread_to_join is not None and thread_to_join.is_alive():
            thread_to_join.join(timeout=timeout)

    def enqueue(self, deployment_id: int) -> None:
        self._queue.put(deployment_id)

    def pending_count(self) -> int:
        return self._queue.qsize()

    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue

            if item is None:
                self._queue.task_done()
                break

            try:
                self._job_runner(item)
            except Exception:
                logger.exception("Deployment worker caught unhandled exception for job %s", item)
            finally:
                self._queue.task_done()


deployment_queue = DeploymentQueueManager()
