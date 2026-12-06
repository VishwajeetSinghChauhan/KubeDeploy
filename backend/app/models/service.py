import enum
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional
from sqlalchemy import Boolean, DateTime, ForeignKey, Identity, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

if TYPE_CHECKING:
    from app.models.deployment import Deployment
    from app.models.project import Project
    from app.models.webhook_delivery import WebhookDelivery


class AutoDeployMode(str, enum.Enum):
    WEBHOOK = "webhook"
    CI_POLLING = "ci_polling"
    BOTH = "both"


class DatabaseMode(str, enum.Enum):
    NONE = "none"
    EXTERNAL = "external"
    MANAGED_POSTGRES = "managed_postgres"


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_services_project_name"),
        Index("ix_services_auto_deploy_polling", "auto_deploy_enabled", "auto_deploy_mode"),
    )

    id: Mapped[int] = mapped_column(
        Integer, Identity(always=False), primary_key=True, index=True
    )
    project_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("projects.id", name="fk_services_project_id_projects", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    git_provider: Mapped[str] = mapped_column(
        String(20), default="github", server_default="github", nullable=False
    )
    git_repo_url: Mapped[str] = mapped_column(String(255), nullable=False)
    git_branch: Mapped[str] = mapped_column(
        String(100), default="main", server_default="main", nullable=False
    )
    dockerfile_path: Mapped[str] = mapped_column(
        String(120), default="./Dockerfile", server_default="./Dockerfile", nullable=False
    )
    internal_port: Mapped[int] = mapped_column(
        Integer, default=8000, server_default=text("8000"), nullable=False
    )
    target_port: Mapped[int] = mapped_column(
        Integer, default=80, server_default=text("80"), nullable=False
    )
    health_path: Mapped[str] = mapped_column(
        String(100), default="/health", server_default="/health", nullable=False
    )
    replicas: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False
    )
    env_vars: Mapped[dict[str, Any]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb"), nullable=False
    )
    database_mode: Mapped[str] = mapped_column(
        String(24),
        default=DatabaseMode.NONE.value,
        server_default="external",
        nullable=False,
    )
    db_storage_size: Mapped[str] = mapped_column(
        String(16),
        default="512Mi",
        server_default="512Mi",
        nullable=False,
    )
    db_name: Mapped[Optional[str]] = mapped_column(String(63), nullable=True)
    db_status: Mapped[str] = mapped_column(
        String(32),
        default="NOT_APPLICABLE",
        server_default="NOT_APPLICABLE",
        nullable=False,
    )
    db_last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    db_provisioned_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_image: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_healthy_img: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    auto_deploy_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    auto_deploy_mode: Mapped[str] = mapped_column(
        String(16),
        default=AutoDeployMode.CI_POLLING.value,
        server_default=AutoDeployMode.CI_POLLING.value,
        nullable=False,
    )
    poll_interval_sec: Mapped[int] = mapped_column(
        Integer, default=120, server_default=text("120"), nullable=False
    )
    ci_required: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    webhook_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    last_ci_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_ci_commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_ci_checked_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    latest_remote_commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_poll_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_poll_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    last_poll_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    auto_rollback_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    last_failed_commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    last_failed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
        nullable=False,
    )

    project: Mapped["Project"] = relationship("Project", back_populates="services")
    deployments: Mapped[list["Deployment"]] = relationship(
        "Deployment", back_populates="service", cascade="all, delete-orphan"
    )
    webhook_deliveries: Mapped[list["WebhookDelivery"]] = relationship(
        "WebhookDelivery", back_populates="service", passive_deletes=True
    )

    def __repr__(self) -> str:
        return f"<Service(id={self.id}, project_id={self.project_id}, name='{self.name}')>"
