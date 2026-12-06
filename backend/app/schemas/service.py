import re
from datetime import datetime
from typing import Optional, Sequence
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy.orm import Session, object_session

from app.config import settings
from app.core.encryption import MASK_SENTINEL, mask_env_vars_for_response
from app.core.git_providers import (
    validate_dockerfile_path,
    validate_git_branch,
    validate_git_repository,
)
from app.models.service import DatabaseMode, Service

SERVICE_NAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
ENV_KEY_REGEX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
HEALTH_PATH_REGEX = re.compile(r"^/[A-Za-z0-9/_-]*$")
POSTGRES_IDENTIFIER_REGEX = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
ALLOWED_DB_STORAGE_SIZES: tuple[str, ...] = ("256Mi", "512Mi", "1Gi", "2Gi")


def derive_postgres_db_name(service_name: str) -> str:
    """Derives a safe lowercase PostgreSQL database identifier from a service name."""
    clean = re.sub(r"[^a-z0-9]+", "_", (service_name or "").strip().lower()).strip("_")
    if not clean or clean[0].isdigit() or clean.startswith("pg_"):
        clean = f"svc_{clean}" if clean else "svc"
    candidate = f"{clean[:56]}_db"
    if not POSTGRES_IDENTIFIER_REGEX.match(candidate):
        raise ValueError(f"Derived PostgreSQL database name '{candidate}' is invalid.")
    return candidate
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
    auto_rollback_enabled: bool = False
    database_mode: Optional[DatabaseMode] = None
    db_storage_size: str = Field(default="512Mi", min_length=3, max_length=16)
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

    @field_validator("db_storage_size")
    @classmethod
    def validate_db_storage_size(cls, v: str) -> str:
        clean = v.strip()
        if clean not in ALLOWED_DB_STORAGE_SIZES:
            raise ValueError(
                f"db_storage_size must be one of: {', '.join(ALLOWED_DB_STORAGE_SIZES)}."
            )
        return clean

    @model_validator(mode="after")
    def validate_repository_contract(self) -> "ServiceCreate":
        provider, url = validate_git_repository(self.git_provider, self.git_repo_url)
        self.git_provider = provider
        self.git_repo_url = url

        has_manual_db_url = any(item.key == "DATABASE_URL" for item in self.env_vars)
        if self.database_mode is None:
            self.database_mode = (
                DatabaseMode.EXTERNAL if has_manual_db_url else DatabaseMode.NONE
            )

        if self.database_mode == DatabaseMode.MANAGED_POSTGRES and has_manual_db_url:
            raise ValueError(
                "DATABASE_URL is managed and encrypted automatically when database_mode is "
                "'managed_postgres'. Remove manual DATABASE_URL or select 'external' mode."
            )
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
    auto_rollback_enabled: Optional[bool] = None
    database_mode: Optional[DatabaseMode] = None
    db_storage_size: Optional[str] = Field(default=None, min_length=3, max_length=16)
    env_vars: Optional[list[EnvVarItem]] = Field(default=None, max_length=50)

    @field_validator("db_storage_size")
    @classmethod
    def validate_db_storage_size(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        clean = v.strip()
        if clean not in ALLOWED_DB_STORAGE_SIZES:
            raise ValueError(
                f"db_storage_size must be one of: {', '.join(ALLOWED_DB_STORAGE_SIZES)}."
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
    database_mode: str = DatabaseMode.NONE.value
    db_storage_size: str = "512Mi"
    db_name: Optional[str] = None
    db_status: str = "NOT_APPLICABLE"
    db_last_error: Optional[str] = None
    db_provisioned_at: Optional[datetime] = None
    current_image: Optional[str] = None
    last_healthy_img: Optional[str] = None
    deployed_commit_sha: Optional[str] = None
    auto_deploy_enabled: bool = False
    auto_deploy_mode: str = "ci_polling"
    poll_interval_sec: int = 120
    ci_required: bool = True
    webhook_configured: bool = False
    last_ci_status: Optional[str] = None
    last_ci_commit_sha: Optional[str] = None
    last_ci_checked_at: Optional[datetime] = None
    latest_remote_commit_sha: Optional[str] = None
    last_poll_at: Optional[datetime] = None
    last_poll_status: Optional[str] = None
    last_poll_error: Optional[str] = None
    auto_rollback_enabled: bool = False
    last_failed_commit_sha: Optional[str] = None
    last_failed_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


def resolve_deployed_commit_sha_map(
    db: Optional[Session], services: Sequence[Service]
) -> dict[int, Optional[str]]:
    """Batch-resolves authoritative deployed commit SHAs for active service images."""
    if db is None or not services:
        return {}
    from app.models.deployment import Deployment, DeploymentStatus

    target_images_by_service: dict[int, str] = {}
    for svc in services:
        active_img = svc.current_image or svc.last_healthy_img
        if svc.id is not None and active_img:
            target_images_by_service[svc.id] = active_img

    if not target_images_by_service:
        return {}

    rows = (
        db.query(Deployment.service_id, Deployment.image_tag, Deployment.commit_sha)
        .filter(
            Deployment.service_id.in_(list(target_images_by_service.keys())),
            Deployment.status == DeploymentStatus.SUCCESS.value,
            Deployment.image_tag.isnot(None),
            Deployment.commit_sha.isnot(None),
        )
        .order_by(Deployment.id.desc())
        .all()
    )
    resolved: dict[int, Optional[str]] = {}
    for svc_id, img_tag, commit_sha in rows:
        if svc_id not in resolved and img_tag == target_images_by_service.get(svc_id):
            resolved[svc_id] = commit_sha
            if len(resolved) == len(target_images_by_service):
                break
    return resolved


def service_to_response(
    service: Service,
    *,
    db: Optional[Session] = None,
    deployed_commit_sha: Optional[str] = None,
) -> ServiceResponse:
    """Converts a Service ORM entity into a masked ServiceResponse schema."""
    resolved_deployed_sha = deployed_commit_sha
    if resolved_deployed_sha is None:
        session = db or object_session(service)
        if session is not None and service.id is not None:
            resolved_deployed_sha = resolve_deployed_commit_sha_map(session, [service]).get(
                service.id
            )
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
        database_mode=str(getattr(service, "database_mode", DatabaseMode.NONE.value) or DatabaseMode.NONE.value),
        db_storage_size=str(getattr(service, "db_storage_size", "512Mi") or "512Mi"),
        db_name=getattr(service, "db_name", None),
        db_status=str(getattr(service, "db_status", "NOT_APPLICABLE") or "NOT_APPLICABLE"),
        db_last_error=getattr(service, "db_last_error", None),
        db_provisioned_at=getattr(service, "db_provisioned_at", None),
        current_image=service.current_image,
        last_healthy_img=service.last_healthy_img,
        deployed_commit_sha=resolved_deployed_sha,
        auto_deploy_enabled=bool(getattr(service, "auto_deploy_enabled", False)),
        auto_deploy_mode=str(getattr(service, "auto_deploy_mode", "ci_polling") or "ci_polling"),
        poll_interval_sec=int(getattr(service, "poll_interval_sec", 120) or 120),
        ci_required=bool(getattr(service, "ci_required", True)),
        webhook_configured=bool(getattr(service, "webhook_secret_encrypted", None)),
        last_ci_status=getattr(service, "last_ci_status", None),
        last_ci_commit_sha=getattr(service, "last_ci_commit_sha", None),
        last_ci_checked_at=getattr(service, "last_ci_checked_at", None),
        latest_remote_commit_sha=getattr(service, "latest_remote_commit_sha", None),
        last_poll_at=getattr(service, "last_poll_at", None),
        last_poll_status=getattr(service, "last_poll_status", None),
        last_poll_error=getattr(service, "last_poll_error", None),
        auto_rollback_enabled=bool(getattr(service, "auto_rollback_enabled", False)),
        last_failed_commit_sha=getattr(service, "last_failed_commit_sha", None),
        last_failed_at=getattr(service, "last_failed_at", None),
        created_at=service.created_at,
        updated_at=service.updated_at,
    )
