from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session, selectinload

from app.api.projects import get_project_with_access
from app.api.services import _get_service_with_access
from app.config import settings
from app.core.dependencies import get_current_user, require_trusted_deploy_user
from app.core.encryption import EncryptionConfigError, SecretDecryptionError
from app.database import get_db
from app.models.deployment import Deployment, DeploymentStatus
from app.models.project import Project
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.deployment import (
    ClusterHealthResponse,
    DeploymentDetailResponse,
    DeploymentLogResponse,
    DeploymentResponse,
    DeploymentTriggerRequest,
    PodStatusResponse,
    RollbackRequest,
    ScaleRequest,
    ServicePodLogsResponse,
    ServiceRestartResponse,
    ServiceRuntimeResponse,
)
from app.schemas.service import ServiceResponse, service_to_response
from app.services import deploy_pipeline, k8s_service
from app.services.deploy_pipeline import (
    DeploymentConfigError,
    DeploymentNotFoundError,
    DuplicateDeploymentError,
    RollbackValidationError,
    enqueue_project_deployment,
    enqueue_rollback_deployment,
    enqueue_service_deployment,
    has_active_deployment,
)
from app.services.docker_service import redact_secrets
from app.services.k8s_service import (
    K8sDeploymentError,
    K8sOwnershipError,
    K8sRolloutError,
    K8sValidationError,
)

router = APIRouter(tags=["Deployments"])


def _has_valid_rollback_snapshot(dep: Deployment) -> bool:
    return bool(
        dep.status == DeploymentStatus.SUCCESS.value
        and dep.image_tag
        and deploy_pipeline._is_valid_workload_snapshot(
            dep.workload_snapshot, expected_image=dep.image_tag
        )
    )


def _deployment_to_response(dep: Deployment) -> DeploymentResponse:
    return DeploymentResponse(
        id=dep.id,
        service_id=dep.service_id,
        triggered_by_user_id=dep.triggered_by_user_id,
        commit_sha=dep.commit_sha,
        commit_message=dep.commit_message,
        image_tag=dep.image_tag,
        previous_image_tag=dep.previous_image_tag,
        trigger_type=dep.trigger_type,
        status=dep.status,
        current_stage=dep.current_stage,
        log_file_path=dep.log_file_path,
        error_summary=dep.error_summary,
        rollback_of_deployment_id=dep.rollback_of_deployment_id,
        has_rollback_snapshot=_has_valid_rollback_snapshot(dep),
        started_at=dep.started_at,
        finished_at=dep.finished_at,
        duration_sec=dep.duration_sec,
        created_at=dep.created_at,
    )


def _deployment_to_detail(dep: Deployment) -> DeploymentDetailResponse:
    svc = dep.service
    proj = svc.project if svc else None
    return DeploymentDetailResponse(
        id=dep.id,
        service_id=dep.service_id,
        triggered_by_user_id=dep.triggered_by_user_id,
        commit_sha=dep.commit_sha,
        commit_message=dep.commit_message,
        image_tag=dep.image_tag,
        previous_image_tag=dep.previous_image_tag,
        trigger_type=dep.trigger_type,
        status=dep.status,
        current_stage=dep.current_stage,
        log_file_path=dep.log_file_path,
        error_summary=dep.error_summary,
        rollback_of_deployment_id=dep.rollback_of_deployment_id,
        has_rollback_snapshot=_has_valid_rollback_snapshot(dep),
        started_at=dep.started_at,
        finished_at=dep.finished_at,
        duration_sec=dep.duration_sec,
        created_at=dep.created_at,
        service_name=svc.name if svc else None,
        project_name=proj.name if proj else None,
        project_namespace=proj.namespace if proj else None,
    )


def _get_deployment_with_access(
    db: Session, deployment_id: int, current_user: User
) -> Deployment:
    dep = (
        db.query(Deployment)
        .options(selectinload(Deployment.service).selectinload(Service.project))
        .filter(Deployment.id == deployment_id)
        .first()
    )
    if dep is None or dep.service is None or dep.service.project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Deployment with id={deployment_id} was not found.",
        )

    if (
        current_user.role != UserRole.ADMIN
        and dep.service.project.owner_id != current_user.id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not have permission to access this deployment.",
        )
    return dep


def _read_bounded_deployment_log(log_file_path: Optional[str]) -> tuple[str, bool]:
    if not log_file_path:
        return "", False

    logs_root = settings.LOGS_DIR.resolve()
    try:
        candidate = Path(log_file_path).resolve()
    except OSError:
        return "", False

    if not candidate.is_relative_to(logs_root) or not candidate.is_file():
        return "", False

    max_read = settings.MAX_LOG_BYTES
    file_size = candidate.stat().st_size
    truncated = file_size > max_read
    with candidate.open("rb") as fh:
        if truncated:
            fh.seek(file_size - max_read)
        raw_bytes = fh.read(max_read)

    text = raw_bytes.decode("utf-8", errors="replace")
    return redact_secrets(text), truncated


def _collect_secret_scrub_values(service: Service) -> list[str]:
    """Best-effort in-memory extraction of secret strings solely for scrubbing pod stdout logs."""
    try:
        _plain, secrets = k8s_service.split_and_resolve_service_env_vars(service.env_vars)
        return list(secrets.values())
    except (EncryptionConfigError, SecretDecryptionError, K8sDeploymentError):
        return []


@router.post(
    "/services/{service_id}/deploy",
    response_model=DeploymentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger Microservice Deployment",
)
def trigger_service_deployment(
    service_id: int,
    _payload: Optional[DeploymentTriggerRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> DeploymentResponse:
    """Queues an automated Git -> Docker -> kind -> Kubernetes deployment for a service."""
    service = _get_service_with_access(db, service_id, current_user)
    try:
        dep = enqueue_service_deployment(
            db=db,
            service=service,
            triggered_by_user_id=current_user.id,
        )
    except DuplicateDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except DeploymentConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except DeploymentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return _deployment_to_response(dep)


@router.post(
    "/projects/{project_id}/deploy",
    response_model=list[DeploymentResponse],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Deploy All Microservices in Project",
)
def trigger_project_deployment(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> list[DeploymentResponse]:
    """Queues sequential deployments for every service registered in the project."""
    project = get_project_with_access(db, project_id, current_user)
    try:
        deployments = enqueue_project_deployment(
            db=db,
            project=project,
            triggered_by_user_id=current_user.id,
        )
    except DuplicateDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except DeploymentConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    return [_deployment_to_response(dep) for dep in deployments]


@router.post(
    "/services/{service_id}/rollback",
    response_model=DeploymentResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Rollback Microservice to Previous Healthy Release",
)
def trigger_service_rollback(
    service_id: int,
    payload: Optional[RollbackRequest] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> DeploymentResponse:
    """Queues a rollback to a prior verified successful image release."""
    service = _get_service_with_access(db, service_id, current_user)
    target_id = payload.target_deployment_id if payload is not None else None
    try:
        dep = enqueue_rollback_deployment(
            db=db,
            service=service,
            triggered_by_user_id=current_user.id,
            target_deployment_id=target_id,
        )
    except DuplicateDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except DeploymentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except RollbackValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc

    return _deployment_to_response(dep)


@router.post(
    "/services/{service_id}/scale",
    response_model=ServiceResponse,
    summary="Scale Microservice Replicas in Kubernetes",
)
def scale_service(
    service_id: int,
    payload: ScaleRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> ServiceResponse:
    """Scales a deployed service within cluster safety limits and verifies pod readiness."""
    service = _get_service_with_access(db, service_id, current_user)
    if has_active_deployment(db, service.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot scale service while a deployment is actively in progress.",
        )
    if not service.current_image:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Service must complete an initial deployment before scaling.",
        )

    try:
        k8s_service.scale_service_deployment(
            project=service.project,
            service=service,
            replicas=payload.replicas,
        )
    except K8sValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except K8sOwnershipError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (K8sDeploymentError, K8sRolloutError) as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    service.replicas = payload.replicas
    db.commit()
    db.refresh(service)
    loaded = _get_service_with_access(db, service.id, current_user)
    return service_to_response(loaded)


@router.post(
    "/services/{service_id}/restart",
    response_model=ServiceRestartResponse,
    summary="Rolling Restart Microservice Pods",
)
def restart_service(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> ServiceRestartResponse:
    """Triggers a rolling restart of KubeDeploy-owned Kubernetes pods for the service."""
    service = _get_service_with_access(db, service_id, current_user)
    if has_active_deployment(db, service.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot restart service while a deployment is actively in progress.",
        )
    if not service.current_image:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Service must complete an initial deployment before restarting.",
        )

    try:
        k8s_service.restart_service_deployment(project=service.project, service=service)
    except K8sValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except K8sOwnershipError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except K8sDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return ServiceRestartResponse(
        status="restarting",
        service_id=service.id,
        namespace=service.project.namespace,
        deployment=service.name,
    )


@router.get(
    "/services/{service_id}/deployments",
    response_model=list[DeploymentResponse],
    summary="List Service Deployment History",
)
def list_service_deployments(
    service_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DeploymentResponse]:
    """Returns paginated deployment history for a single microservice."""
    service = _get_service_with_access(db, service_id, current_user)
    deps = (
        db.query(Deployment)
        .filter(Deployment.service_id == service.id)
        .order_by(Deployment.created_at.desc(), Deployment.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [_deployment_to_response(dep) for dep in deps]


@router.get(
    "/deployments",
    response_model=list[DeploymentDetailResponse],
    summary="List Accessible Deployments",
)
def list_deployments(
    project_id: Optional[int] = Query(default=None, ge=1),
    service_id: Optional[int] = Query(default=None, ge=1),
    status_filter: Optional[DeploymentStatus] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DeploymentDetailResponse]:
    """Lists deployments across accessible projects (Admin sees all; Developer sees own)."""
    if project_id is not None:
        get_project_with_access(db, project_id, current_user)
    if service_id is not None:
        _get_service_with_access(db, service_id, current_user)

    query = (
        db.query(Deployment)
        .join(Service, Deployment.service_id == Service.id)
        .join(Project, Service.project_id == Project.id)
        .options(selectinload(Deployment.service).selectinload(Service.project))
    )

    if current_user.role != UserRole.ADMIN:
        query = query.filter(Project.owner_id == current_user.id)
    if project_id is not None:
        query = query.filter(Project.id == project_id)
    if service_id is not None:
        query = query.filter(Service.id == service_id)
    if status_filter is not None:
        query = query.filter(Deployment.status == status_filter.value)

    deps = (
        query.order_by(Deployment.created_at.desc(), Deployment.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [_deployment_to_detail(dep) for dep in deps]


@router.get(
    "/deployments/{deployment_id}",
    response_model=DeploymentDetailResponse,
    summary="Get Deployment Details",
)
def get_deployment_detail(
    deployment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeploymentDetailResponse:
    """Retrieves detailed status and metadata for a single deployment."""
    dep = _get_deployment_with_access(db, deployment_id, current_user)
    return _deployment_to_detail(dep)


@router.get(
    "/deployments/{deployment_id}/logs",
    response_model=DeploymentLogResponse,
    summary="Get Deployment Build & Rollout Logs",
)
def get_deployment_logs(
    deployment_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DeploymentLogResponse:
    """Retrieves bounded, redacted deployment logs from controlled storage."""
    dep = _get_deployment_with_access(db, deployment_id, current_user)
    content, truncated = _read_bounded_deployment_log(dep.log_file_path)
    secret_vals = _collect_secret_scrub_values(dep.service)
    try:
        if secret_vals and content:
            content = redact_secrets(content, secret_vals)
    finally:
        secret_vals.clear()

    return DeploymentLogResponse(
        deployment_id=dep.id,
        status=DeploymentStatus(dep.status),
        current_stage=dep.current_stage,
        log_content=content,
        truncated=truncated,
    )


@router.get(
    "/cluster/health",
    response_model=ClusterHealthResponse,
    summary="Check Live Kubernetes Cluster Connectivity",
)
def get_cluster_connectivity(
    _current_user: User = Depends(get_current_user),
) -> ClusterHealthResponse:
    """Probes Kubernetes API server and node Ready status separately from backend HTTP health."""
    return k8s_service.get_cluster_health()


@router.get(
    "/services/{service_id}/runtime",
    response_model=ServiceRuntimeResponse,
    summary="Inspect Live Kubernetes Deployment and Pod Runtime",
)
def get_service_runtime(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ServiceRuntimeResponse:
    """Derives live service runtime state directly from Kubernetes Deployment and Pod objects."""
    service = _get_service_with_access(db, service_id, current_user)
    try:
        return k8s_service.get_service_runtime_status(project=service.project, service=service)
    except K8sValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.get(
    "/services/{service_id}/pods",
    response_model=list[PodStatusResponse],
    summary="List Running Kubernetes Pods for Service",
)
def get_service_pods_status(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PodStatusResponse]:
    """Queries live pod phase, readiness, and restart counts scoped to service ownership labels."""
    service = _get_service_with_access(db, service_id, current_user)
    try:
        return k8s_service.get_service_pods(project=service.project, service=service)
    except K8sValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except K8sDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc


@router.get(
    "/services/{service_id}/logs",
    response_model=ServicePodLogsResponse,
    summary="Fetch Live Pod Container Logs",
)
def get_service_runtime_logs(
    service_id: int,
    pod_name: Optional[str] = Query(default=None, min_length=1, max_length=253),
    tail_lines: int = Query(default=200, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ServicePodLogsResponse:
    """Fetches bounded, secret-redacted runtime stdout/stderr logs from a service pod."""
    service = _get_service_with_access(db, service_id, current_user)
    secret_vals = _collect_secret_scrub_values(service)
    try:
        selected_pod, log_content = k8s_service.get_service_pod_logs(
            project=service.project,
            service=service,
            pod_name=pod_name,
            tail_lines=tail_lines,
            secret_values=secret_vals,
        )
    except K8sValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except K8sOwnershipError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except K8sDeploymentError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        secret_vals.clear()

    return ServicePodLogsResponse(
        service_id=service.id,
        namespace=service.project.namespace,
        pod_name=selected_pod,
        tail_lines=tail_lines,
        log_content=log_content,
    )
