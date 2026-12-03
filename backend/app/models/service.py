from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Optional
from sqlalchemy import Boolean, DateTime, ForeignKey, Identity, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

if TYPE_CHECKING:
    from app.models.deployment import Deployment
    from app.models.project import Project
    from app.models.webhook_delivery import WebhookDelivery


class Service(Base):
    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("project_id", "name", name="uq_services_project_name"),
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
    current_image: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    last_healthy_img: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    auto_deploy_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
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
