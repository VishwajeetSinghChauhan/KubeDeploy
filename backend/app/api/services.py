from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.projects import get_project_with_access
from app.core.dependencies import get_current_user, require_trusted_deploy_user
from app.core.encryption import (
    EncryptionConfigError,
    MASK_SENTINEL,
    SecretPlaceholderError,
    prepare_env_vars_for_storage,
)
from app.core.git_providers import enforce_approved_git_repository, validate_git_repository
from app.database import get_db
from app.models.deployment import ACTIVE_DEPLOYMENT_STATUSES, Deployment
from app.models.project import Project
from app.models.service import DatabaseMode, Service
from app.models.user import User, UserRole
from app.schemas.service import (
    ServiceCreate,
    ServiceResponse,
    ServiceUpdate,
    derive_postgres_db_name,
    resolve_deployed_commit_sha_map,
    service_to_response,
)

router = APIRouter(tags=["Microservices"])


def _get_service_with_access(db: Session, service_id: int, current_user: User) -> Service:
    """Fetches a service by ID and enforces parent project owner-or-admin authorization."""
    service = (
        db.query(Service)
        .options(selectinload(Service.project))
        .filter(Service.id == service_id)
        .first()
    )
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Service with id={service_id} was not found.",
        )

    if current_user.role != UserRole.ADMIN and service.project.owner_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not have permission to access this service.",
        )
    return service


@router.post(
    "/projects/{project_id}/services",
    response_model=ServiceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register Microservice in Project",
)
def create_service(
    project_id: int,
    payload: ServiceCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> ServiceResponse:
    """Registers a microservice contract inside the specified project."""
    try:
        enforce_approved_git_repository(payload.git_provider, payload.git_repo_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    project = get_project_with_access(db, project_id, current_user)

    duplicate = (
        db.query(Service)
        .filter(Service.project_id == project.id, Service.name == payload.name)
        .first()
    )
    if duplicate:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Service '{payload.name}' already exists in project '{project.name}'.",
        )

    try:
        stored_env = prepare_env_vars_for_storage(
            [item.model_dump() for item in payload.env_vars],
            existing_stored=None,
        )
    except SecretPlaceholderError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except EncryptionConfigError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    resolved_db_mode = (payload.database_mode or DatabaseMode.NONE).value
    if resolved_db_mode == DatabaseMode.MANAGED_POSTGRES.value:
        initial_db_name = derive_postgres_db_name(payload.name)
        initial_db_status = "PENDING"
    elif resolved_db_mode == DatabaseMode.EXTERNAL.value:
        initial_db_name = None
        initial_db_status = "EXTERNAL"
    else:
        initial_db_name = None
        initial_db_status = "NOT_APPLICABLE"

    service = Service(
        project_id=project.id,
        name=payload.name,
        description=payload.description,
        git_provider=payload.git_provider,
        git_repo_url=payload.git_repo_url,
        git_branch=payload.git_branch,
        dockerfile_path=payload.dockerfile_path,
        internal_port=payload.internal_port,
        target_port=payload.target_port,
        health_path=payload.health_path,
        replicas=payload.replicas,
        auto_rollback_enabled=payload.auto_rollback_enabled,
        database_mode=resolved_db_mode,
        db_storage_size=payload.db_storage_size,
        db_name=initial_db_name,
        db_status=initial_db_status,
        env_vars=stored_env,
    )

    try:
        db.add(service)
        db.commit()
        db.refresh(service)
        loaded = _get_service_with_access(db, service.id, current_user)
        return service_to_response(loaded)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Service '{payload.name}' already exists in project '{project.name}'.",
        )


@router.get(
    "/projects/{project_id}/services",
    response_model=list[ServiceResponse],
    summary="List Project Microservices",
)
def list_project_services(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ServiceResponse]:
    """Lists all microservices registered under a specific project."""
    project = get_project_with_access(db, project_id, current_user)
    services = (
        db.query(Service)
        .options(selectinload(Service.project))
        .filter(Service.project_id == project.id)
        .order_by(Service.id.desc())
        .all()
    )
    deployed_shas = resolve_deployed_commit_sha_map(db, services)
    return [
        service_to_response(svc, db=db, deployed_commit_sha=deployed_shas.get(svc.id))
        for svc in services
    ]


@router.get(
    "/services",
    response_model=list[ServiceResponse],
    summary="List Accessible Microservices",
)
def list_all_services(
    project_id: Optional[int] = Query(default=None, ge=1),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ServiceResponse]:
    """Lists services accessible to the current user, optionally filtered by project_id."""
    if project_id is not None:
        # Enforces 404 if project missing and 403 if Developer lacks ownership.
        get_project_with_access(db, project_id, current_user)
        services = (
            db.query(Service)
            .options(selectinload(Service.project))
            .filter(Service.project_id == project_id)
            .order_by(Service.id.desc())
            .all()
        )
        deployed_shas = resolve_deployed_commit_sha_map(db, services)
        return [
            service_to_response(svc, db=db, deployed_commit_sha=deployed_shas.get(svc.id))
            for svc in services
        ]

    query = db.query(Service).join(Project).options(selectinload(Service.project))
    if current_user.role != UserRole.ADMIN:
        query = query.filter(Project.owner_id == current_user.id)

    services = query.order_by(Service.id.desc()).all()
    deployed_shas = resolve_deployed_commit_sha_map(db, services)
    return [
        service_to_response(svc, db=db, deployed_commit_sha=deployed_shas.get(svc.id))
        for svc in services
    ]


@router.get(
    "/services/{service_id}",
    response_model=ServiceResponse,
    summary="Get Microservice Details",
)
def get_service_detail(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ServiceResponse:
    """Retrieves a single microservice contract with sensitive environment variables masked."""
    service = _get_service_with_access(db, service_id, current_user)
    return service_to_response(service)


@router.patch(
    "/services/{service_id}",
    response_model=ServiceResponse,
    summary="Update Microservice Configuration",
)
def update_service(
    service_id: int,
    payload: ServiceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> ServiceResponse:
    """Updates microservice configuration while preserving existing encrypted secrets when masked."""
    service = _get_service_with_access(db, service_id, current_user)

    # Validate merged git provider and URL together when either changes
    next_provider = payload.git_provider if payload.git_provider is not None else service.git_provider
    next_repo_url = payload.git_repo_url if payload.git_repo_url is not None else service.git_repo_url
    try:
        normalized_provider, normalized_url = validate_git_repository(next_provider, next_repo_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    try:
        enforce_approved_git_repository(normalized_provider, normalized_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    service.git_provider = normalized_provider
    service.git_repo_url = normalized_url

    current_db_mode = str(getattr(service, "database_mode", DatabaseMode.NONE.value) or DatabaseMode.NONE.value)
    next_db_mode = payload.database_mode.value if payload.database_mode is not None else current_db_mode
    is_db_provisioned = (
        getattr(service, "db_provisioned_at", None) is not None
        or getattr(service, "db_status", None) in ("PROVISIONING", "READY")
        or (
            current_db_mode == DatabaseMode.MANAGED_POSTGRES.value
            and "DATABASE_URL" in (service.env_vars or {})
        )
    )

    if current_db_mode == DatabaseMode.MANAGED_POSTGRES.value and next_db_mode != current_db_mode:
        if is_db_provisioned:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Cannot change database_mode after managed PostgreSQL resources have been provisioned.",
            )

    if payload.db_storage_size is not None and payload.db_storage_size != service.db_storage_size:
        if current_db_mode == DatabaseMode.MANAGED_POSTGRES.value and is_db_provisioned:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Managed PostgreSQL storage size cannot be modified after provisioning.",
            )
        service.db_storage_size = payload.db_storage_size

    if next_db_mode == DatabaseMode.MANAGED_POSTGRES.value:
        if payload.env_vars is not None:
            for item in payload.env_vars:
                if item.key == "DATABASE_URL" and item.value != MASK_SENTINEL:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=(
                            "DATABASE_URL is managed and encrypted automatically when database_mode is "
                            "'managed_postgres'. Remove manual DATABASE_URL or select 'external' mode."
                        ),
                    )
        elif current_db_mode != DatabaseMode.MANAGED_POSTGRES.value and "DATABASE_URL" in (service.env_vars or {}):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Existing manual DATABASE_URL conflicts with 'managed_postgres'. "
                    "Remove DATABASE_URL before switching to managed PostgreSQL."
                ),
            )

    if "description" in payload.model_fields_set:
        service.description = payload.description
    if payload.git_branch is not None:
        service.git_branch = payload.git_branch
    if payload.dockerfile_path is not None:
        service.dockerfile_path = payload.dockerfile_path
    if payload.internal_port is not None:
        service.internal_port = payload.internal_port
    if payload.target_port is not None:
        service.target_port = payload.target_port
    if payload.health_path is not None:
        service.health_path = payload.health_path
    if payload.replicas is not None:
        service.replicas = payload.replicas
    if payload.auto_rollback_enabled is not None:
        service.auto_rollback_enabled = payload.auto_rollback_enabled

    if payload.env_vars is not None:
        try:
            existing_env = dict(service.env_vars or {})
            next_env = prepare_env_vars_for_storage(
                [item.model_dump() for item in payload.env_vars],
                existing_stored=existing_env,
            )
            if (
                next_db_mode == DatabaseMode.MANAGED_POSTGRES.value
                and is_db_provisioned
                and "DATABASE_URL" in existing_env
                and "DATABASE_URL" not in next_env
            ):
                next_env["DATABASE_URL"] = existing_env["DATABASE_URL"]
            service.env_vars = next_env
        except SecretPlaceholderError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        except EncryptionConfigError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc

    if payload.database_mode is not None and next_db_mode != current_db_mode:
        service.database_mode = next_db_mode
        service.db_last_error = None
        if next_db_mode == DatabaseMode.MANAGED_POSTGRES.value:
            service.db_name = service.db_name or derive_postgres_db_name(service.name)
            service.db_status = "PENDING"
        elif next_db_mode == DatabaseMode.EXTERNAL.value:
            service.db_name = None
            service.db_status = "EXTERNAL"
        else:
            service.db_name = None
            service.db_status = "NOT_APPLICABLE"

    db.commit()
    db.refresh(service)
    loaded = _get_service_with_access(db, service.id, current_user)
    return service_to_response(loaded)


@router.delete(
    "/services/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Registered Microservice",
)
def delete_service(
    service_id: int,
    confirm_delete_history: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    """Deletes a registered microservice record (parent project owner or Admin only)."""
    service = _get_service_with_access(db, service_id, current_user)
    active = (
        db.query(Deployment.id)
        .filter(
            Deployment.service_id == service.id,
            Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
        )
        .first()
    )
    if active is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete service while a deployment is actively queued or running.",
        )

    if not confirm_delete_history:
        has_history = (
            db.query(Deployment.id)
            .filter(Deployment.service_id == service.id)
            .first()
        )
        if has_history is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Service has deployment audit history; deleting it will cascade-remove "
                    "deployment records. Pass confirm_delete_history=true to confirm."
                ),
            )

    db.delete(service)
    db.commit()
