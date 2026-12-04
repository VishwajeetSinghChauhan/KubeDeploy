"""Pydantic response schemas for read-only Prometheus monitoring integration."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class ServiceTelemetryItem(BaseModel):
    service_id: int
    service_name: str
    namespace: str
    cpu_millicores: Optional[float] = None
    memory_mib: Optional[float] = None
    ready_replicas: Optional[int] = None
    desired_replicas: Optional[int] = None
    pod_restarts: int = 0
    running_pods: int = 0
    app_metrics_up: Optional[bool] = None
    request_rate_rps: Optional[float] = None
    error_rate_5xx_pct: Optional[float] = None
    p95_latency_ms: Optional[float] = None


class MonitoringPodMetricItem(BaseModel):
    name: str
    namespace: str
    cpu_millicores: Optional[float] = None
    memory_mib: Optional[float] = None
    restarts: int = 0
    ready: bool = False


class MonitoringAlertItem(BaseModel):
    name: str
    severity: str
    state: str
    namespace: Optional[str] = None
    pod: Optional[str] = None
    summary: str


class MonitoringOverviewResponse(BaseModel):
    prometheus_connected: bool
    prometheus_url: str
    grafana_url: str
    grafana_dashboard_url: str
    targets_up: int = 0
    targets_total: int = 0
    services: list[ServiceTelemetryItem] = []
    monitoring_pods: list[MonitoringPodMetricItem] = []
    alerts: list[MonitoringAlertItem] = []
    checked_at: datetime
    error: Optional[str] = None
