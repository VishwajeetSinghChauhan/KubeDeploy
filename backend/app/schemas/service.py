import re
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings
from app.core.encryption import mask_env_vars_for_response
from app.core.git_providers import (
    validate_dockerfile_path,
    validate_git_branch,
    validate_git_repository,
)
from app.models.service import Service

SERVICE_NAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
ENV_KEY_REGEX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
HEALTH_PATH_REGEX = re.compile(r"^/[A-Za-z0-9/_-]*$")
RESERVED_ENV_KEYS = {
    "PATH",
    "HOME",
    "HOSTNAME",
    "KUBERNETES_SERVICE_HOST",
    "KUBERNETES_SERVICE_PORT",
}


class EnvVarItem(BaseModel):
    """Single environment variable entry for service configuration."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(..., min_length=1, max_length=64)
    value: str = Field(..., max_length=2000)
    is_secret: bool = False

    @field_validator("key")
    @classmethod
    def validate_key(cls, v: str) -> str:
        clean = v.strip()
        if not ENV_KEY_REGEX.match(clean):
            raise ValueError(
                "Environment variable key must start with a letter or underscore and contain only letters, digits, and underscores."
            )
        if clean.upper() in RESERVED_ENV_KEYS:
            raise ValueError(f"Environment variable key '{clean}' is reserved by the runtime.")
        return clean


class ServiceCreate(BaseModel):
    """Payload to register a microservice within a project."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=50)
    description: Optional[str] = Field(default=None, max_length=1000)
    git_provider: str = Field(default="github", min_length=2, max_length=20)
    git_repo_url: str = Field(..., min_length=10, max_length=255)
    git_branch: str = Field(default="main", min_length=1, max_length=100)
    dockerfile_path: str = Field(default="./Dockerfile", min_length=1, max_length=120)
    internal_port: int = Field(default=8000, ge=1, le=65535)
    target_port: int = Field(default=80, ge=1, le=65535)
    health_path: str = Field(default="/health", min_length=1, max_length=100)
    replicas: int = Field(default=1, ge=settings.MIN_REPLICAS, le=settings.MAX_REPLICAS)
    env_vars: list[EnvVarItem] = Field(default_factory=list, max_length=50)

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        clean = v.strip()
        if not SERVICE_NAME_REGEX.match(clean):
            raise ValueError(
                "Service name must be 1-50 lowercase alphanumeric or hyphen characters, starting and ending with alphanumeric."
            )
        return clean

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned if cleaned else None

    @field_validator("git_branch")
    @classmethod
    def validate_branch(cls, v: str) -> str:
        return validate_git_branch(v)

    @field_validator("dockerfile_path")
    @classmethod
    def validate_dockerfile(cls, v: str) -> str:
        return validate_dockerfile_path(v)

    @field_validator("health_path")
    @classmethod
    def validate_health_path(cls, v: str) -> str:
        clean = v.strip()
        if not HEALTH_PATH_REGEX.match(clean):
            raise ValueError(
                "Health check path must start with '/' and contain only alphanumeric, '/', '_', or '-' characters."
            )
        return clean

    @field_validator("env_vars")
    @classmethod
    def validate_unique_env_keys(cls, items: list[EnvVarItem]) -> list[EnvVarItem]:
        seen: set[str] = set()
        for item in items:
            if item.key in seen:
                raise ValueError(f"Duplicate environment variable key '{item.key}'.")
            seen.add(item.key)
        return items

    @model_validator(mode="after")
    def validate_repository_contract(self) -> "ServiceCreate":
        provider, url = validate_git_repository(self.git_provider, self.git_repo_url)
        self.git_provider = provider
        self.git_repo_url = url
        return self


class ServiceUpdate(BaseModel):
    """Partial update payload for an existing registered microservice (name is immutable)."""

    model_config = ConfigDict(extra="forbid")

    description: Optional[str] = Field(default=None, max_length=1000)
    git_provider: Optional[str] = Field(default=None, min_length=2, max_length=20)
    git_repo_url: Optional[str] = Field(default=None, min_length=10, max_length=255)
    git_branch: Optional[str] = Field(default=None, min_length=1, max_length=100)
    dockerfile_path: Optional[str] = Field(default=None, min_length=1, max_length=120)
    internal_port: Optional[int] = Field(default=None, ge=1, le=65535)
    target_port: Optional[int] = Field(default=None, ge=1, le=65535)
    health_path: Optional[str] = Field(default=None, min_length=1, max_length=100)
    replicas: Optional[int] = Field(default=None, ge=settings.MIN_REPLICAS, le=settings.MAX_REPLICAS)
    env_vars: Optional[list[EnvVarItem]] = Field(default=None, max_length=50)

    @field_validator("description")
    @classmethod
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned if cleaned else None

    @field_validator("git_branch")
    @classmethod
    def validate_branch(cls, v: Optional[str]) -> Optional[str]:
        return validate_git_branch(v) if v is not None else None

    @field_validator("dockerfile_path")
    @classmethod
    def validate_dockerfile(cls, v: Optional[str]) -> Optional[str]:
        return validate_dockerfile_path(v) if v is not None else None

    @field_validator("health_path")
    @classmethod
    def validate_health_path(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        clean = v.strip()
        if not HEALTH_PATH_REGEX.match(clean):
            raise ValueError(
                "Health check path must start with '/' and contain only alphanumeric, '/', '_', or '-' characters."
            )
        return clean

    @field_validator("env_vars")
    @classmethod
    def validate_unique_env_keys(
        cls, items: Optional[list[EnvVarItem]]
    ) -> Optional[list[EnvVarItem]]:
        if items is None:
            return None
        seen: set[str] = set()
        for item in items:
            if item.key in seen:
                raise ValueError(f"Duplicate environment variable key '{item.key}'.")
            seen.add(item.key)
        return items


class ServiceResponse(BaseModel):
    """Sanitized microservice registry response with secret env vars masked."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    project_name: Optional[str] = None
    project_namespace: Optional[str] = None
    name: str
    description: Optional[str] = None
    git_provider: str
    git_repo_url: str
    git_branch: str
    dockerfile_path: str
    internal_port: int
    target_port: int
    health_path: str
    replicas: int
    env_vars: list[EnvVarItem] = Field(default_factory=list)
    current_image: Optional[str] = None
    last_healthy_img: Optional[str] = None
    auto_deploy_enabled: bool = False
    ci_required: bool = True
    webhook_configured: bool = False
    last_ci_status: Optional[str] = None
    last_ci_commit_sha: Optional[str] = None
    last_ci_checked_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


def service_to_response(service: Service) -> ServiceResponse:
    """Converts a Service ORM entity into a masked ServiceResponse schema."""
    masked_items = [EnvVarItem(**item) for item in mask_env_vars_for_response(service.env_vars)]
    return ServiceResponse(
        id=service.id,
        project_id=service.project_id,
        project_name=service.project.name if service.project else None,
        project_namespace=service.project.namespace if service.project else None,
        name=service.name,
        description=service.description,
        git_provider=service.git_provider,
        git_repo_url=service.git_repo_url,
        git_branch=service.git_branch,
        dockerfile_path=service.dockerfile_path,
        internal_port=service.internal_port,
        target_port=service.target_port,
        health_path=service.health_path,
        replicas=service.replicas,
        env_vars=masked_items,
        current_image=service.current_image,
        last_healthy_img=service.last_healthy_img,
        auto_deploy_enabled=bool(getattr(service, "auto_deploy_enabled", False)),
        ci_required=bool(getattr(service, "ci_required", True)),
        webhook_configured=bool(getattr(service, "webhook_secret_encrypted", None)),
        last_ci_status=getattr(service, "last_ci_status", None),
        last_ci_commit_sha=getattr(service, "last_ci_commit_sha", None),
        last_ci_checked_at=getattr(service, "last_ci_checked_at", None),
        created_at=service.created_at,
        updated_at=service.updated_at,
    )
