from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.deployment import Deployment
    from app.models.service import Service


class WebhookDelivery(Base):
    """Audit and deduplication record for GitHub webhook receipts and CI-Sync checks."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        UniqueConstraint("delivery_dedup_key", name="uq_webhook_deliveries_dedup_key"),
        Index("ix_webhook_deliveries_service_received", "service_id", "received_at"),
        Index("ix_webhook_deliveries_delivery_id", "delivery_id"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(always=False), primary_key=True)
    service_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "services.id",
            name="fk_webhook_deliveries_service_id_services",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    delivery_id: Mapped[str] = mapped_column(String(128), nullable=False)
    # Enforces unique deduplication strictly for signature-verified deliveries.
    delivery_dedup_key: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    repository_full_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    git_ref: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    commit_sha: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    ci_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    signature_valid: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    deployment_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey(
            "deployments.id",
            name="fk_webhook_deliveries_deployment_id_deployments",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("now()"),
        nullable=False,
    )

    service: Mapped[Optional["Service"]] = relationship(
        "Service", back_populates="webhook_deliveries"
    )
    deployment: Mapped[Optional["Deployment"]] = relationship("Deployment")

    def __repr__(self) -> str:
        return (
            f"<WebhookDelivery(id={self.id}, service_id={self.service_id}, "
            f"delivery_id='{self.delivery_id}', outcome='{self.outcome}')>"
        )
