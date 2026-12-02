from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.config import settings
from app.core.dependencies import get_current_user
from app.database import get_db
from app.models.project import Project
from app.models.user import User, UserRole
from app.schemas.project import (
    ProjectCreate,
    ProjectDetailResponse,
    ProjectResponse,
    ProjectUpdate,
    project_to_detail_response,
    project_to_response,
)

router = APIRouter(prefix="/projects", tags=["Projects"])


def get_project_with_access(db: Session, project_id: int, current_user: User) -> Project:
    """Fetches a project by ID and enforces owner-or-admin authorization."""
    project = (
        db.query(Project)
        .options(selectinload(Project.owner), selectinload(Project.services))
        .filter(Project.id == project_id)
        .first()
    )
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project with id={project_id} was not found.",
        )

    if current_user.role != UserRole.ADMIN and project.owner_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not own this project.",
        )
    return project


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create Project Workspace",
)
def create_project(
    payload: ProjectCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectResponse:
    """Registers a new project with a unique, immutable RFC 1123 Kubernetes namespace."""
    namespace = f"{settings.DEFAULT_NAMESPACE_PREFIX}{payload.name}"

    existing = (
        db.query(Project)
        .filter((Project.name == payload.name) | (Project.namespace == namespace))
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project '{payload.name}' or namespace '{namespace}' already exists.",
        )

    project = Project(
        owner_id=current_user.id,
        name=payload.name,
        description=payload.description,
        namespace=namespace,
    )

    try:
        db.add(project)
        db.commit()
        db.refresh(project)
        # Re-load with relationships for consistent serialization
        loaded = get_project_with_access(db, project.id, current_user)
        return project_to_response(loaded)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Project '{payload.name}' or namespace '{namespace}' already exists.",
        )


@router.get(
    "",
    response_model=list[ProjectResponse],
    summary="List Accessible Projects",
)
def list_projects(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ProjectResponse]:
    """Lists all projects owned by the current developer, or all projects for Admins."""
    query = db.query(Project).options(
        selectinload(Project.owner), selectinload(Project.services)
    )
    if current_user.role != UserRole.ADMIN:
        query = query.filter(Project.owner_id == current_user.id)

    projects = query.order_by(Project.id.desc()).all()
    return [project_to_response(proj) for proj in projects]


@router.get(
    "/{project_id}",
    response_model=ProjectDetailResponse,
    summary="Get Project Details",
)
def get_project_detail(
    project_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectDetailResponse:
    """Retrieves project metadata and registered services (owner or Admin only)."""
    project = get_project_with_access(db, project_id, current_user)
    return project_to_detail_response(project)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Update Project Description",
)
def update_project(
    project_id: int,
    payload: ProjectUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectResponse:
    """Updates mutable project metadata while preserving immutable name and namespace."""
    project = get_project_with_access(db, project_id, current_user)

    if "description" in payload.model_fields_set:
        project.description = payload.description

    db.commit()
    db.refresh(project)
    loaded = get_project_with_access(db, project.id, current_user)
    return project_to_response(loaded)
