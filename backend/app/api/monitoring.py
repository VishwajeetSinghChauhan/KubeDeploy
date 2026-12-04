"""Authenticated, RBAC-scoped read-only monitoring overview endpoint."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, selectinload

from app.core.dependencies import get_current_user
from app.database import get_db
from app.models.project import Project
from app.models.service import Service
from app.models.user import User, UserRole
from app.schemas.monitoring import MonitoringOverviewResponse
from app.services import monitoring_service

router = APIRouter(tags=["Monitoring"])


@router.get(
    "/monitoring/overview",
    response_model=MonitoringOverviewResponse,
    summary="Read-Only Prometheus Cluster & Microservice Telemetry Overview",
)
def get_monitoring_overview(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MonitoringOverviewResponse:
    """Returns RBAC-filtered telemetry from allowlisted PromQL queries."""
    query = db.query(Service).options(selectinload(Service.project))
    is_admin = current_user.role == UserRole.ADMIN
    if not is_admin:
        query = query.join(Project, Service.project_id == Project.id).filter(
            Project.owner_id == current_user.id
        )

    services = query.order_by(Service.id.asc()).all()
    return monitoring_service.get_monitoring_overview(
        services=services,
        include_all_namespaces=is_admin,
    )
