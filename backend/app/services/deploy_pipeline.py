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

import copy
import logging
import queue
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Optional

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, selectinload

from app.core.encryption import (
    CIPHERTEXT_PREFIX,
    EncryptionConfigError,
    SecretDecryptionError,
    decrypt_env_value,
    encrypt_env_value,
    is_sensitive_key,
)
from app.core.metrics import (
    KUBEDEPLOY_DEPLOYMENTS_ACTIVE,
    record_deployment_outcome,
)
from app.core.git_providers import (
    enforce_approved_git_repository,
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
from app.models.service import AutoDeployMode, DatabaseMode, Service
from app.schemas.service import derive_postgres_db_name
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


class AutomationDisabledError(DeploymentConfigError):
    """Raised when automation, mode, or mandatory CI gates are no longer satisfied under lock."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _compute_duration_sec(started_at: datetime, finished_at: datetime) -> int:
    start = started_at if started_at.tzinfo else started_at.replace(tzinfo=timezone.utc)
    return max(0, int((finished_at - start).total_seconds()))


def _validate_service_deploy_contract(service: Service) -> None:
    try:
        enforce_approved_git_repository(service.git_provider, service.git_repo_url)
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


def get_deployed_commit_sha(db: Session, service: Service) -> Optional[str]:
    """Resolves the verified commit SHA corresponding to the service's active healthy image."""
    active_image = service.current_image or service.last_healthy_img
    if not active_image:
        return None
    dep = (
        db.query(Deployment)
        .filter(
            Deployment.service_id == service.id,
            Deployment.status == DeploymentStatus.SUCCESS.value,
            Deployment.image_tag == active_image,
        )
        .order_by(Deployment.id.desc())
        .first()
    )
    if dep is not None and dep.commit_sha:
        return dep.commit_sha
    return None


def _has_existing_automated_commit_deployment(
    db: Session, service_id: int, commit_sha: str
) -> bool:
    """Checks if an automated WEBHOOK or CI_POLL deployment already succeeded or is active for commit_sha."""
    target_statuses = ACTIVE_DEPLOYMENT_STATUSES | {DeploymentStatus.SUCCESS.value}
    return (
        db.query(Deployment.id)
        .filter(
            Deployment.service_id == service_id,
            Deployment.commit_sha == commit_sha,
            Deployment.trigger_type.in_(
                (DeploymentTrigger.WEBHOOK.value, DeploymentTrigger.CI_POLL.value)
            ),
            Deployment.status.in_(target_statuses),
        )
        .first()
        is not None
    )


def enqueue_automated_deployment(
    db: Session,
    service: Service,
    commit_sha: str,
    commit_message: Optional[str] = None,
    triggered_by_user_id: Optional[int] = None,
    trigger_type: DeploymentTrigger = DeploymentTrigger.CI_POLL,
    enqueue_worker: bool = True,
    deduplicate_commit: bool = True,
    enforce_enabled: bool = True,
    enforce_mode: bool = True,
    enforce_ci_required: bool = True,
) -> Deployment:
    """Locks the service row, rechecks automation/CI eligibility & dedup, and enqueues automated CD."""
    if trigger_type not in (DeploymentTrigger.WEBHOOK, DeploymentTrigger.CI_POLL):
        raise ValueError(f"Unsupported automated trigger type '{trigger_type.value}'.")

    clean_sha = git_service.validate_commit_sha(commit_sha)
    locked_service = (
        db.query(Service)
        .filter(Service.id == service.id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if locked_service is None:
        raise DeploymentNotFoundError(f"Service id={service.id} was not found.")

    if enforce_enabled and not bool(locked_service.auto_deploy_enabled):
        raise AutomationDisabledError(
            f"Automatic deployment is disabled for service '{locked_service.name}'."
        )
    if enforce_mode:
        allowed_modes = (
            (AutoDeployMode.CI_POLLING.value, AutoDeployMode.BOTH.value)
            if trigger_type == DeploymentTrigger.CI_POLL
            else (AutoDeployMode.WEBHOOK.value, AutoDeployMode.BOTH.value)
        )
        if locked_service.auto_deploy_mode not in allowed_modes:
            raise AutomationDisabledError(
                f"Automation mode '{locked_service.auto_deploy_mode}' does not allow '{trigger_type.value}' for service '{locked_service.name}'."
            )
    if enforce_ci_required and not bool(locked_service.ci_required):
        raise AutomationDisabledError(
            f"Mandatory CI verification (ci_required) is disabled for service '{locked_service.name}'."
        )

    if has_active_deployment(db, locked_service.id):
        raise DuplicateDeploymentError(
            f"Service '{locked_service.name}' already has a deployment in progress."
        )

    if deduplicate_commit:
        if locked_service.last_failed_commit_sha == clean_sha:
            raise DuplicateDeploymentError(
                f"Commit {clean_sha[:8]} previously failed for service '{locked_service.name}'; use manual deploy to retry."
            )
        deployed_sha = get_deployed_commit_sha(db, locked_service)
        if deployed_sha == clean_sha:
            raise DuplicateDeploymentError(
                f"Commit {clean_sha[:8]} is already the active healthy release for service '{locked_service.name}'."
            )
        if _has_existing_automated_commit_deployment(db, locked_service.id, clean_sha):
            raise DuplicateDeploymentError(
                f"Automated deployment already completed or active for commit {clean_sha[:8]} on '{locked_service.name}'."
            )

    _validate_service_deploy_contract(locked_service)

    dep = Deployment(
        service_id=locked_service.id,
        triggered_by_user_id=triggered_by_user_id,
        commit_sha=clean_sha,
        commit_message=commit_message[:500] if commit_message else None,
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
    enforce_mode: bool = True,
) -> Deployment:
    """Locks the service row, pins exact commit_sha, prevents duplicates, and enqueues WEBHOOK deploy."""
    return enqueue_automated_deployment(
        db=db,
        service=service,
        commit_sha=commit_sha,
        commit_message=commit_message,
        triggered_by_user_id=triggered_by_user_id,
        trigger_type=DeploymentTrigger.WEBHOOK,
        enqueue_worker=enqueue_worker,
        deduplicate_commit=True,
        enforce_mode=enforce_mode,
    )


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

    snapshot = (
        copy.deepcopy(target.workload_snapshot)
        if isinstance(target.workload_snapshot, dict)
        else None
    )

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
        workload_snapshot=snapshot,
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


REQUIRED_WORKLOAD_SNAPSHOT_KEYS = frozenset(
    {
        "snapshot_version",
        "template_version",
        "image_tag",
        "replicas",
        "internal_port",
        "target_port",
        "health_path",
        "env_vars",
        "strategy",
        "probes",
        "resources",
        "security_context",
        "labels",
        "annotations",
        "service_config",
    }
)


def _build_workload_snapshot(
    project: Project,
    service_like: Any,
    image_tag: str,
    commit_sha: Optional[str],
) -> dict[str, Any]:
    """Captures complete compatible workload settings with secrets strictly Fernet-encrypted."""
    contract = k8s_service.build_default_workload_contract(project, service_like)
    return {
        "snapshot_version": 2,
        "template_version": contract["template_version"],
        "image_tag": image_tag,
        "commit_sha": commit_sha,
        "replicas": contract["replicas"],
        "internal_port": contract["internal_port"],
        "target_port": contract["target_port"],
        "health_path": contract["health_path"],
        "env_vars": copy.deepcopy(getattr(service_like, "env_vars", None) or {}),
        "strategy": contract["strategy"],
        "probes": contract["probes"],
        "resources": contract["resources"],
        "security_context": contract["security_context"],
        "labels": contract["labels"],
        "annotations": contract["annotations"],
        "service_config": contract["service_config"],
    }


def _env_vars_are_properly_encrypted(env_vars: dict[str, Any]) -> bool:
    """Ensures no plaintext sensitive values exist inside stored snapshot env_vars."""
    for key, entry in env_vars.items():
        if not isinstance(entry, dict):
            return False
        secret_flagged = bool(entry.get("is_secret", False)) or is_sensitive_key(str(key))
        if secret_flagged:
            ct = entry.get("ciphertext")
            if entry.get("value") is not None:
                return False
            if not isinstance(ct, str) or not ct.startswith(CIPHERTEXT_PREFIX):
                return False
    return True


def _is_valid_workload_snapshot(
    snapshot: Any,
    expected_image: Optional[str] = None,
) -> bool:
    """Validates a complete post-migration release snapshot safe for automatic rollback."""
    if not isinstance(snapshot, dict):
        return False
    if not REQUIRED_WORKLOAD_SNAPSHOT_KEYS.issubset(snapshot.keys()):
        return False
    if snapshot.get("snapshot_version") != 2 or not snapshot.get("template_version"):
        return False
    img = snapshot.get("image_tag")
    if not isinstance(img, str) or not img.strip():
        return False
    if expected_image and img.strip() != expected_image.strip():
        return False

    probes = snapshot.get("probes")
    resources = snapshot.get("resources")
    sec_ctx = snapshot.get("security_context")
    env_vars = snapshot.get("env_vars")
    if not (isinstance(probes, dict) and isinstance(probes.get("readiness"), dict) and isinstance(probes.get("liveness"), dict)):
        return False
    if not (isinstance(resources, dict) and isinstance(resources.get("requests"), dict) and isinstance(resources.get("limits"), dict)):
        return False
    if not (isinstance(sec_ctx, dict) and isinstance(sec_ctx.get("pod"), dict) and isinstance(sec_ctx.get("container"), dict)):
        return False
    for dict_key in ("strategy", "labels", "annotations", "service_config", "env_vars"):
        if not isinstance(snapshot.get(dict_key), dict):
            return False
    if not _env_vars_are_properly_encrypted(env_vars):
        return False
    return True


def _build_proxy_service(service: Service, snapshot: dict[str, Any]) -> Any:
    """Constructs a read-only service proxy from a preserved release snapshot."""
    return SimpleNamespace(
        id=service.id,
        project_id=service.project_id,
        name=service.name,
        replicas=int(snapshot.get("replicas", service.replicas)),
        internal_port=int(snapshot.get("internal_port", service.internal_port)),
        target_port=int(snapshot.get("target_port", service.target_port)),
        health_path=str(snapshot.get("health_path", service.health_path)),
        env_vars=copy.deepcopy(snapshot.get("env_vars", {})),
    )


def _sync_service_from_snapshot(service: Service, snapshot: dict[str, Any]) -> None:
    """Updates DB service runtime configuration after a verified rollback restores a snapshot."""
    if "replicas" in snapshot:
        service.replicas = int(snapshot["replicas"])
    if "internal_port" in snapshot:
        service.internal_port = int(snapshot["internal_port"])
    if "target_port" in snapshot:
        service.target_port = int(snapshot["target_port"])
    if "health_path" in snapshot:
        service.health_path = str(snapshot["health_path"])
    if "env_vars" in snapshot and isinstance(snapshot["env_vars"], dict):
        preserved_db_url = (
            copy.deepcopy(service.env_vars["DATABASE_URL"])
            if getattr(service, "database_mode", None) == DatabaseMode.MANAGED_POSTGRES.value
            and isinstance(service.env_vars, dict)
            and "DATABASE_URL" in service.env_vars
            else None
        )
        restored_env = copy.deepcopy(snapshot["env_vars"])
        if preserved_db_url is not None and "DATABASE_URL" not in restored_env:
            restored_env["DATABASE_URL"] = preserved_db_url
        service.env_vars = restored_env


def _derive_postgres_user(service_name: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (service_name or "").strip().lower()).strip("_") or "svc"
    candidate = f"kd_{clean[:55]}_usr"
    if not k8s_service.POSTGRES_IDENTIFIER_REGEX.match(candidate):
        raise K8sValidationError(f"Derived PostgreSQL role name '{candidate}' is invalid.")
    return candidate


def _ensure_managed_postgres_credentials(
    db: Session,
    service: Service,
) -> tuple[str, str, str, str]:
    """Reuses existing encrypted DATABASE_URL credentials or generates and persists them once."""
    stored_env = dict(service.env_vars or {})
    existing_entry = stored_env.get("DATABASE_URL")
    if (
        isinstance(existing_entry, dict)
        and isinstance(existing_entry.get("ciphertext"), str)
        and existing_entry["ciphertext"].startswith(CIPHERTEXT_PREFIX)
    ):
        db_url = decrypt_env_value(existing_entry["ciphertext"])
        parsed = make_url(db_url)
        db_name = str(parsed.database or service.db_name or derive_postgres_db_name(service.name))
        db_user = str(parsed.username or _derive_postgres_user(service.name))
        db_password = str(parsed.password or "")
        if not db_password:
            raise K8sDeploymentError("Stored managed DATABASE_URL is missing a password.")
        if service.db_name != db_name:
            service.db_name = db_name
            db.commit()
        return db_user, db_password, db_name, db_url

    db_name = service.db_name or derive_postgres_db_name(service.name)
    db_user = _derive_postgres_user(service.name)
    db_password = secrets.token_urlsafe(24)
    db_host = k8s_service.managed_db_service_name(service.name)
    db_url = f"postgresql+psycopg://{db_user}:{db_password}@{db_host}:5432/{db_name}"

    stored_env["DATABASE_URL"] = {
        "is_secret": True,
        "value": None,
        "ciphertext": encrypt_env_value(db_url),
    }
    service.env_vars = stored_env
    service.db_name = db_name
    service.db_last_error = None
    db.commit()
    return db_user, db_password, db_name, db_url


def _capture_pre_mutation_snapshot(
    db: Session,
    service: Service,
    next_image_tag: str,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Resolves a verified post-migration release snapshot BEFORE mutating Kubernetes.

    Legacy releases with NULL or incomplete `workload_snapshot` are intentionally rejected
    so automatic rollback never restores from unverified state.
    """
    try:
        target = resolve_rollback_target(db, service)
    except RollbackValidationError:
        return None, "no previous verified healthy release exists."

    if not target.image_tag or target.image_tag == next_image_tag:
        return None, "no distinct previous verified healthy image is available."

    if not _is_valid_workload_snapshot(target.workload_snapshot, expected_image=target.image_tag):
        return (
            None,
            f"prior deployment #{target.id} lacks a complete post-migration release snapshot.",
        )

    snap = copy.deepcopy(target.workload_snapshot)
    if not snap.get("commit_sha") and target.commit_sha:
        snap["commit_sha"] = target.commit_sha
    return snap, None


def execute_deployment_job(
    deployment_id: int,
    session_factory: Callable[[], Session] = SessionLocal,
    core_v1: Any = None,
    apps_v1: Any = None,
) -> None:
    """Executes one queued deployment and runs single-step automatic recovery if eligible."""
    pending_auto_rollback_id = _execute_single_deployment_job(
        deployment_id=deployment_id,
        session_factory=session_factory,
        core_v1=core_v1,
        apps_v1=apps_v1,
    )
    if pending_auto_rollback_id is not None:
        _execute_single_deployment_job(
            deployment_id=pending_auto_rollback_id,
            session_factory=session_factory,
            core_v1=core_v1,
            apps_v1=apps_v1,
        )


def _execute_single_deployment_job(
    deployment_id: int,
    session_factory: Callable[[], Session] = SessionLocal,
    core_v1: Any = None,
    apps_v1: Any = None,
) -> Optional[int]:
    """Executes one queued deployment end-to-end; returns an auto-rollback deployment ID if queued."""
    db = session_factory()
    secret_vals_for_scrub: list[str] = []
    clone_workspace_root: Optional[Path] = None
    active_counted = False
    pending_auto_rollback_id: Optional[int] = None

    try:
        deployment = (
            db.query(Deployment)
            .options(selectinload(Deployment.service).selectinload(Service.project))
            .filter(Deployment.id == deployment_id)
            .first()
        )
        if deployment is None or deployment.service is None or deployment.service.project is None:
            return None
        if deployment.status not in ACTIVE_DEPLOYMENT_STATUSES:
            return None

        KUBEDEPLOY_DEPLOYMENTS_ACTIVE.inc()
        active_counted = True

        service = deployment.service
        project = service.project
        log_writer = BoundedLogWriter(deployment.id)
        deployment.log_file_path = str(log_writer.log_path)
        db.commit()

        is_rollback_trigger = deployment.trigger_type in (
            DeploymentTrigger.ROLLBACK.value,
            DeploymentTrigger.AUTO_ROLLBACK.value,
        )
        effective_service: Any = service
        rollback_snapshot: Optional[dict[str, Any]] = None
        if is_rollback_trigger and isinstance(deployment.workload_snapshot, dict):
            if _is_valid_workload_snapshot(
                deployment.workload_snapshot, expected_image=deployment.image_tag
            ):
                rollback_snapshot = copy.deepcopy(deployment.workload_snapshot)
                effective_service = _build_proxy_service(service, rollback_snapshot)
                log_writer.write_line(
                    f"Prepared preserved workload configuration for rollback "
                    f"(replicas={effective_service.replicas}, port={effective_service.internal_port}, "
                    f"health_path='{effective_service.health_path}', "
                    f"template='{rollback_snapshot.get('template_version')}')."
                )

        pre_mutation_snapshot: Optional[dict[str, Any]] = None
        pre_mutation_skip_reason: Optional[str] = None
        workload_mutated = False

        def _transition(status: DeploymentStatus, stage: Optional[DeploymentStatus] = None) -> None:
            deployment.status = status.value
            deployment.current_stage = (stage or status).value
            db.commit()
            log_writer.write_line(f"Stage transitioned to {deployment.status}")

        def _fail(
            status: DeploymentStatus,
            message: str,
            *,
            eligible_for_auto_rollback: bool = False,
        ) -> None:
            nonlocal pending_auto_rollback_id
            sanitized = redact_secrets(message, secret_vals_for_scrub)[:1000]
            log_writer.write_line(f"ERROR [{status.value}]: {sanitized}")
            now = _utc_now()
            deployment.status = status.value
            deployment.finished_at = now
            deployment.duration_sec = _compute_duration_sec(deployment.started_at, now)
            deployment.error_summary = sanitized

            if deployment.commit_sha and not is_rollback_trigger:
                service.last_failed_commit_sha = deployment.commit_sha
                service.last_failed_at = now

            if (
                eligible_for_auto_rollback
                and not is_rollback_trigger
                and workload_mutated
                and bool(getattr(service, "auto_rollback_enabled", False))
                and isinstance(pre_mutation_snapshot, dict)
                and _is_valid_workload_snapshot(pre_mutation_snapshot)
                and pre_mutation_snapshot["image_tag"] != deployment.image_tag
            ):
                auto_rb = Deployment(
                    service_id=service.id,
                    triggered_by_user_id=deployment.triggered_by_user_id,
                    commit_sha=pre_mutation_snapshot.get("commit_sha"),
                    commit_message=f"Auto-rollback after failed deployment #{deployment.id}"[:500],
                    image_tag=pre_mutation_snapshot["image_tag"],
                    previous_image_tag=deployment.image_tag,
                    trigger_type=DeploymentTrigger.AUTO_ROLLBACK.value,
                    status=DeploymentStatus.QUEUED.value,
                    current_stage=DeploymentStatus.QUEUED.value,
                    rollback_of_deployment_id=deployment.id,
                    workload_snapshot=copy.deepcopy(pre_mutation_snapshot),
                )
                db.add(auto_rb)
                db.commit()
                db.refresh(auto_rb)
                pending_auto_rollback_id = auto_rb.id
                log_writer.write_line(
                    f"Queued automatic rollback deployment #{auto_rb.id} to verified release "
                    f"'{auto_rb.image_tag}'."
                )
            else:
                if eligible_for_auto_rollback and not is_rollback_trigger and workload_mutated:
                    if not bool(getattr(service, "auto_rollback_enabled", False)):
                        log_writer.write_line(
                            "Automatic rollback skipped: auto_rollback_enabled is disabled for this service."
                        )
                    elif pre_mutation_snapshot is None:
                        log_writer.write_line(
                            f"Automatic rollback skipped: {pre_mutation_skip_reason or 'no valid post-migration release snapshot exists.'}"
                        )
                db.commit()

            record_deployment_outcome(
                deployment.trigger_type, deployment.status, deployment.duration_sec
            )

        image_tag: Optional[str] = deployment.image_tag

        if is_rollback_trigger:
            if not image_tag:
                _fail(DeploymentStatus.DEPLOY_FAILED, "Rollback record is missing target image_tag.")
                return None
            log_writer.write_line(
                f"Starting {deployment.trigger_type.lower()} to image '{image_tag}'..."
            )
            try:
                docker_service.verify_image_in_kind_runtime(image_tag=image_tag)
                log_writer.write_line(f"Verified rollback image '{image_tag}' in kind runtime.")
            except KindLoadError as exc:
                _fail(DeploymentStatus.DEPLOY_FAILED, str(exc))
                return None
        else:
            # Stage 1: CLONING
            _transition(DeploymentStatus.CLONING)
            target_sha = (
                deployment.commit_sha
                if deployment.trigger_type
                in (DeploymentTrigger.WEBHOOK.value, DeploymentTrigger.CI_POLL.value)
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
                return None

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
                return None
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
                return None

        if not is_rollback_trigger and image_tag:
            pre_mutation_snapshot, pre_mutation_skip_reason = _capture_pre_mutation_snapshot(
                db=db,
                service=service,
                next_image_tag=image_tag,
            )

        # Stage 4: DEPLOYING
        _transition(DeploymentStatus.DEPLOYING)
        secret_env: dict[str, str] = {}
        try:
            k8s_service.ensure_namespace(project=project, core_v1=core_v1)

            if (
                not is_rollback_trigger
                and getattr(service, "database_mode", DatabaseMode.NONE.value)
                == DatabaseMode.MANAGED_POSTGRES.value
            ):
                db_password = ""
                db_url = ""
                try:
                    k8s_service.validate_managed_db_quota(
                        project=project,
                        service=service,
                        core_v1=core_v1,
                        apps_v1=apps_v1,
                    )
                    service.db_status = "PROVISIONING"
                    service.db_last_error = None
                    db.commit()

                    db_user, db_password, db_name, db_url = _ensure_managed_postgres_credentials(
                        db, service
                    )
                    secret_vals_for_scrub.extend([db_password, db_url])
                    log_writer.add_secret_values(secret_vals_for_scrub)

                    k8s_service.upsert_managed_database_resources(
                        project=project,
                        service=service,
                        db_user=db_user,
                        db_password=db_password,
                        db_name=db_name,
                        core_v1=core_v1,
                        apps_v1=apps_v1,
                        secret_values=secret_vals_for_scrub,
                    )
                    k8s_service.wait_for_managed_database_ready(
                        project=project,
                        service=service,
                        core_v1=core_v1,
                        apps_v1=apps_v1,
                        log_writer=log_writer,
                    )
                    service.db_status = "READY"
                    service.db_last_error = None
                    if service.db_provisioned_at is None:
                        service.db_provisioned_at = _utc_now()
                    db.commit()
                    effective_service = service
                except Exception as db_exc:
                    service.db_status = "FAILED"
                    service.db_last_error = redact_secrets(str(db_exc), secret_vals_for_scrub)[:500]
                    db.commit()
                    raise
                finally:
                    db_password = ""
                    db_url = ""

            plain_env, secret_env = k8s_service.split_and_resolve_service_env_vars(
                effective_service.env_vars
            )
            secret_vals_for_scrub.extend(secret_env.values())
            log_writer.add_secret_values(secret_vals_for_scrub)

            workload_mutated = True
            k8s_service.upsert_service_secret(
                project=project,
                service=effective_service,
                secret_env=secret_env,
                core_v1=core_v1,
            )
            secret_keys = sorted(secret_env.keys())
            secret_env.clear()

            k8s_service.upsert_service_deployment(
                project=project,
                service=effective_service,
                image_tag=image_tag,
                deployment_id=deployment.id,
                plain_env=plain_env,
                secret_keys=secret_keys,
                snapshot=rollback_snapshot,
                apps_v1=apps_v1,
            )
            k8s_service.upsert_kubernetes_service(
                project=project,
                service=effective_service,
                snapshot=rollback_snapshot,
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
        ) as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc), eligible_for_auto_rollback=False)
            return pending_auto_rollback_id
        except K8sDeploymentError as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc), eligible_for_auto_rollback=True)
            return pending_auto_rollback_id
        finally:
            secret_env.clear()

        # Stage 5: VERIFYING
        _transition(DeploymentStatus.VERIFYING)
        try:
            k8s_service.wait_for_deployment_rollout(
                project=project,
                service=effective_service,
                target_replicas=effective_service.replicas,
                deployment_id=deployment.id,
                expected_image=image_tag,
                apps_v1=apps_v1,
                core_v1=core_v1,
                log_writer=log_writer,
            )
        except (K8sOwnershipError, K8sValidationError) as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc), eligible_for_auto_rollback=False)
            return pending_auto_rollback_id
        except K8sDeploymentError as exc:
            _fail(DeploymentStatus.DEPLOY_FAILED, str(exc), eligible_for_auto_rollback=True)
            return pending_auto_rollback_id
        except K8sRolloutError as exc:
            _fail(
                DeploymentStatus.HEALTH_CHECK_FAILED,
                str(exc),
                eligible_for_auto_rollback=True,
            )
            return pending_auto_rollback_id

        # Terminal SUCCESS: promote current_image and last_healthy_img ONLY after verified rollout.
        now = _utc_now()
        success_snapshot = (
            copy.deepcopy(rollback_snapshot)
            if rollback_snapshot is not None
            else _build_workload_snapshot(
                project, effective_service, image_tag, deployment.commit_sha
            )
        )
        service.current_image = image_tag
        service.last_healthy_img = image_tag
        if is_rollback_trigger:
            _sync_service_from_snapshot(service, success_snapshot)
        else:
            service.last_failed_commit_sha = None
            service.last_failed_at = None

        deployment.workload_snapshot = success_snapshot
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

    return pending_auto_rollback_id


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
