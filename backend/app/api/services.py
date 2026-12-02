from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.projects import get_project_with_access
from app.core.dependencies import get_current_user
from app.core.encryption import (
    EncryptionConfigError,
    SecretPlaceholderError,
    prepare_env_vars_for_storage,
)
from app.core.git_providers import validate_git_repository
from app.database import get_db
from app.models.deployment import ACTIVE_DEPLOYMENT_STATUSES, Deployment
from app.models.project import Project
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.service import (
    ServiceCreate,
    ServiceResponse,
    ServiceUpdate,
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
    current_user: User = Depends(get_current_user),
) -> ServiceResponse:
    """Registers a microservice contract inside the specified project."""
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
    return [service_to_response(svc) for svc in services]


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
        return [service_to_response(svc) for svc in services]

    query = db.query(Service).join(Project).options(selectinload(Service.project))
    if current_user.role != UserRole.ADMIN:
        query = query.filter(Project.owner_id == current_user.id)

    services = query.order_by(Service.id.desc()).all()
    return [service_to_response(svc) for svc in services]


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
    current_user: User = Depends(get_current_user),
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

    service.git_provider = normalized_provider
    service.git_repo_url = normalized_url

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

    if payload.env_vars is not None:
        try:
            service.env_vars = prepare_env_vars_for_storage(
                [item.model_dump() for item in payload.env_vars],
                existing_stored=service.env_vars,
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
