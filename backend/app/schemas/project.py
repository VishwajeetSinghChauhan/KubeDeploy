import re
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import settings
from app.models.project import Project
from sqlalchemy.orm import object_session
from app.schemas.service import (
    ServiceResponse,
    resolve_deployed_commit_sha_map,
    service_to_response,
)

# Strictly enforces 3-48 characters: lowercase alphanumeric start/end, hyphens allowed internally.
PROJECT_NAME_REGEX = re.compile(r"^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$")
RESERVED_NAMESPACES = {
    "default",
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "monitoring",
    "local-path-storage",
}


class ProjectCreate(BaseModel):
    """Payload for creating a new project workspace and immutable Kubernetes namespace."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=3, max_length=48)
    description: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def validate_project_name(cls, v: str) -> str:
        clean = v.strip()
        if not PROJECT_NAME_REGEX.match(clean):
            raise ValueError(
                "Project name must be 3-48 lowercase alphanumeric or hyphen characters, starting and ending with a letter or digit."
            )
        candidate_ns = f"{settings.DEFAULT_NAMESPACE_PREFIX}{clean}"
        if len(candidate_ns) > 63 or candidate_ns in RESERVED_NAMESPACES:
            raise ValueError("Generated Kubernetes namespace exceeds limits or uses a reserved name.")
        return clean

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned if cleaned else None


class ProjectUpdate(BaseModel):
    """Payload for updating mutable project metadata (name and namespace are immutable)."""

    model_config = ConfigDict(extra="forbid")

    description: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned if cleaned else None


class ProjectResponse(BaseModel):
    """Project summary representation."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    owner_id: int
    owner_username: Optional[str] = None
    name: str
    description: Optional[str] = None
    namespace: str
    service_count: int = 0
    created_at: datetime
    updated_at: datetime


class ProjectDetailResponse(ProjectResponse):
    """Detailed project representation including registered services."""

    services: list[ServiceResponse] = Field(default_factory=list)


def project_to_response(project: Project) -> ProjectResponse:
    return ProjectResponse(
        id=project.id,
        owner_id=project.owner_id,
        owner_username=project.owner.username if project.owner else None,
        name=project.name,
        description=project.description,
        namespace=project.namespace,
        service_count=len(project.services) if project.services is not None else 0,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def project_to_detail_response(project: Project) -> ProjectDetailResponse:
    sorted_services = sorted(project.services, key=lambda svc: svc.id)
    session = object_session(project)
    deployed_shas = resolve_deployed_commit_sha_map(session, sorted_services)
    return ProjectDetailResponse(
        id=project.id,
        owner_id=project.owner_id,
        owner_username=project.owner.username if project.owner else None,
        name=project.name,
        description=project.description,
        namespace=project.namespace,
        service_count=len(sorted_services),
        created_at=project.created_at,
        updated_at=project.updated_at,
        services=[
            service_to_response(
                svc, db=session, deployed_commit_sha=deployed_shas.get(svc.id)
            )
            for svc in sorted_services
        ],
    )
