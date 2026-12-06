import enum
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional
from sqlalchemy import DateTime, ForeignKey, Identity, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.database import Base

if TYPE_CHECKING:
    from app.models.service import Service
    from app.models.user import User


class DeploymentStatus(str, enum.Enum):
    QUEUED = "QUEUED"
    CLONING = "CLONING"
    BUILDING = "BUILDING"
    LOADING_IMAGE = "LOADING_IMAGE"
    DEPLOYING = "DEPLOYING"
    VERIFYING = "VERIFYING"
    SUCCESS = "SUCCESS"
    BUILD_FAILED = "BUILD_FAILED"
    DEPLOY_FAILED = "DEPLOY_FAILED"
    HEALTH_CHECK_FAILED = "HEALTH_CHECK_FAILED"


ACTIVE_DEPLOYMENT_STATUSES: frozenset[str] = frozenset(
    {
        DeploymentStatus.QUEUED.value,
        DeploymentStatus.CLONING.value,
        DeploymentStatus.BUILDING.value,
        DeploymentStatus.LOADING_IMAGE.value,
        DeploymentStatus.DEPLOYING.value,
        DeploymentStatus.VERIFYING.value,
    }
)

TERMINAL_DEPLOYMENT_STATUSES: frozenset[str] = frozenset(
    {
        DeploymentStatus.SUCCESS.value,
        DeploymentStatus.BUILD_FAILED.value,
        DeploymentStatus.DEPLOY_FAILED.value,
        DeploymentStatus.HEALTH_CHECK_FAILED.value,
    }
)


class DeploymentTrigger(str, enum.Enum):
    MANUAL = "MANUAL"
    ROLLBACK = "ROLLBACK"
    AUTO_ROLLBACK = "AUTO_ROLLBACK"
    WEBHOOK = "WEBHOOK"
    CI_POLL = "CI_POLL"


class Deployment(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        Index("ix_deployments_service_created", "service_id", "created_at"),
        Index("ix_deployments_status", "status"),
        Index("ix_deployments_rollback_of_deployment_id", "rollback_of_deployment_id"),
    )

    id: Mapped[int] = mapped_column(
        Integer, Identity(always=False), primary_key=True
    )
    service_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey(
            "services.id",
            name="fk_deployments_service_id_services",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    triggered_by_user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "users.id",
            name="fk_deployments_triggered_by_user_id_users",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    commit_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    image_tag: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    previous_image_tag: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    current_stage: Mapped[str] = mapped_column(String(32), nullable=False)
    log_file_path: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    error_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    rollback_of_deployment_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "deployments.id",
            name="fk_deployments_rollback_of_deployment_id_deployments",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    workload_snapshot: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
        nullable=False,
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    duration_sec: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
        nullable=False,
    )

    service: Mapped["Service"] = relationship("Service", back_populates="deployments")
    triggered_by: Mapped[Optional["User"]] = relationship("User")

    def __repr__(self) -> str:
        return (
            f"<Deployment(id={self.id}, service_id={self.service_id}, "
            f"status='{self.status}', stage='{self.current_stage}')>"
        )
