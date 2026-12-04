"""Bounded, allowlist-only read-only Prometheus telemetry client."""

from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from typing import Any, Optional

import httpx

from app.config import settings
from app.models.service import Service
from app.schemas.monitoring import (
    MonitoringAlertItem,
    MonitoringOverviewResponse,
    MonitoringPodMetricItem,
    ServiceTelemetryItem,
)

# Strictly fixed PromQL allowlist — zero arbitrary user query input accepted or interpolated.
ALLOWED_PROMQL_QUERIES: dict[str, str] = {
    "cpu_by_pod": (
        'sum by (namespace, pod) (rate(container_cpu_usage_seconds_total'
        '{namespace=~"proj-.*|monitoring", container!="", container!="POD"}[2m]))'
    ),
    "memory_by_pod_bytes": (
        'sum by (namespace, pod) (container_memory_working_set_bytes'
        '{namespace=~"proj-.*|monitoring", container!="", container!="POD"})'
    ),
    "restarts_by_pod": (
        'sum by (namespace, pod) (kube_pod_container_status_restarts_total'
        '{namespace=~"proj-.*|monitoring"})'
    ),
    "ready_pods_by_pod": (
        'max by (namespace, pod) (kube_pod_status_ready'
        '{condition="true", namespace=~"proj-.*|monitoring"})'
    ),
    "available_replicas_by_deployment": (
        'kube_deployment_status_replicas_available{namespace=~"proj-.*|monitoring"}'
    ),
    "desired_replicas_by_deployment": (
        'kube_deployment_spec_replicas{namespace=~"proj-.*|monitoring"}'
    ),
    "http_req_rate_by_service": (
        'sum by (namespace, service) (rate(http_requests_total{namespace=~"proj-.*"}[2m]))'
    ),
    "http_5xx_rate_by_service": (
        'sum by (namespace, service) (rate(http_requests_total{namespace=~"proj-.*", status_code=~"5.."}[2m]))'
    ),
    "http_p95_latency_ms_by_service": (
        'histogram_quantile(0.95, sum by (le, namespace, service) '
        '(rate(http_request_duration_seconds_bucket{namespace=~"proj-.*"}[5m]))) * 1000'
    ),
    "http_target_up_by_service": (
        'max by (namespace, service) (up{job="kubedeploy-microservices"})'
    ),
}

GRAFANA_DASHBOARD_PATH = "/d/kubedeploy-overview/kubedeploy-cluster-and-microservices-overview"


def _parse_scalar_float(raw_value: Any) -> Optional[float]:
    if not isinstance(raw_value, (list, tuple)) or len(raw_value) < 2:
        return None
    try:
        parsed = float(raw_value[1])
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return parsed


def _query_prometheus_instant(
    client: httpx.Client,
    base_url: str,
    query_key: str,
) -> list[dict[str, Any]]:
    promql = ALLOWED_PROMQL_QUERIES[query_key]
    resp = client.get(f"{base_url}/api/v1/query", params={"query": promql})
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("status") != "success":
        raise ValueError(f"Prometheus query '{query_key}' returned non-success status.")
    data = payload.get("data") or {}
    result = data.get("result")
    return result if isinstance(result, list) else []


def _fetch_targets_counts(client: httpx.Client, base_url: str) -> tuple[int, int]:
    resp = client.get(f"{base_url}/api/v1/targets")
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("status") != "success":
        return 0, 0
    active = ((payload.get("data") or {}).get("activeTargets")) or []
    if not isinstance(active, list):
        return 0, 0
    total = len(active)
    up = sum(1 for item in active if isinstance(item, dict) and item.get("health") == "up")
    return up, total


def _fetch_alerts(client: httpx.Client, base_url: str) -> list[MonitoringAlertItem]:
    resp = client.get(f"{base_url}/api/v1/alerts")
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("status") != "success":
        return []
    raw_alerts = ((payload.get("data") or {}).get("alerts")) or []
    items: list[MonitoringAlertItem] = []
    for raw in raw_alerts:
        if not isinstance(raw, dict):
            continue
        labels = raw.get("labels") or {}
        annotations = raw.get("annotations") or {}
        items.append(
            MonitoringAlertItem(
                name=str(labels.get("alertname") or "UnknownAlert"),
                severity=str(labels.get("severity") or "warning"),
                state=str(raw.get("state") or "inactive"),
                namespace=labels.get("namespace"),
                pod=labels.get("pod"),
                summary=str(
                    annotations.get("summary")
                    or annotations.get("description")
                    or labels.get("alertname")
                    or "Alert triggered"
                ),
            )
        )
    return items


def _pod_matches_service(pod_name: str, service_name: str) -> bool:
    """Matches Deployment pod names (<svc>-<rs-hash>-<pod-hash>) while excluding <svc>-db-* pods."""
    if pod_name == service_name:
        return True
    pattern = rf"^{re.escape(service_name)}-(?:[a-z0-9]+-[a-z0-9]{{5}}|[0-9]+)$"
    return bool(re.match(pattern, pod_name))


def get_monitoring_overview(
    *,
    services: list[Service],
    include_all_namespaces: bool,
    http_client: Optional[httpx.Client] = None,
) -> MonitoringOverviewResponse:
    """Queries fixed PromQL metrics and maps them to accessible services safely."""
    prom_base = settings.PROMETHEUS_URL.rstrip("/")
    grafana_base = settings.GRAFANA_URL.rstrip("/")
    checked_at = datetime.now(timezone.utc)

    empty_services = [
        ServiceTelemetryItem(
            service_id=svc.id,
            service_name=svc.name,
            namespace=svc.project.namespace if svc.project else "unknown",
        )
        for svc in services
    ]

    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.PROMETHEUS_TIMEOUT_SEC)

    try:
        targets_up, targets_total = _fetch_targets_counts(client, prom_base)
        cpu_series = _query_prometheus_instant(client, prom_base, "cpu_by_pod")
        mem_series = _query_prometheus_instant(client, prom_base, "memory_by_pod_bytes")
        restart_series = _query_prometheus_instant(client, prom_base, "restarts_by_pod")
        ready_series = _query_prometheus_instant(client, prom_base, "ready_pods_by_pod")
        avail_dep_series = _query_prometheus_instant(
            client, prom_base, "available_replicas_by_deployment"
        )
        desired_dep_series = _query_prometheus_instant(
            client, prom_base, "desired_replicas_by_deployment"
        )
        req_rate_series = _query_prometheus_instant(
            client, prom_base, "http_req_rate_by_service"
        )
        err_rate_series = _query_prometheus_instant(
            client, prom_base, "http_5xx_rate_by_service"
        )
        p95_latency_series = _query_prometheus_instant(
            client, prom_base, "http_p95_latency_ms_by_service"
        )
        app_target_up_series = _query_prometheus_instant(
            client, prom_base, "http_target_up_by_service"
        )
        raw_alerts = _fetch_alerts(client, prom_base)
    except (httpx.HTTPError, ValueError) as exc:
        return MonitoringOverviewResponse(
            prometheus_connected=False,
            prometheus_url=prom_base,
            grafana_url=grafana_base,
            grafana_dashboard_url=f"{grafana_base}{GRAFANA_DASHBOARD_PATH}",
            services=empty_services,
            monitoring_pods=[],
            alerts=[],
            checked_at=checked_at,
            error=(
                "Prometheus telemetry endpoint is unreachable. "
                f"Ensure port-forward or PROMETHEUS_URL is active ({exc})."
            ),
        )
    finally:
        if close_client:
            client.close()

    cpu_map: dict[tuple[str, str], float] = {}
    mem_map: dict[tuple[str, str], float] = {}
    restart_map: dict[tuple[str, str], int] = {}
    ready_map: dict[tuple[str, str], bool] = {}

    for item in cpu_series:
        metric = item.get("metric") or {}
        ns, pod = metric.get("namespace"), metric.get("pod")
        val = _parse_scalar_float(item.get("value"))
        if ns and pod and val is not None:
            cpu_map[(str(ns), str(pod))] = val

    for item in mem_series:
        metric = item.get("metric") or {}
        ns, pod = metric.get("namespace"), metric.get("pod")
        val = _parse_scalar_float(item.get("value"))
        if ns and pod and val is not None:
            mem_map[(str(ns), str(pod))] = val

    for item in restart_series:
        metric = item.get("metric") or {}
        ns, pod = metric.get("namespace"), metric.get("pod")
        val = _parse_scalar_float(item.get("value"))
        if ns and pod and val is not None:
            restart_map[(str(ns), str(pod))] = int(round(val))

    for item in ready_series:
        metric = item.get("metric") or {}
        ns, pod = metric.get("namespace"), metric.get("pod")
        val = _parse_scalar_float(item.get("value"))
        if ns and pod and val is not None:
            ready_map[(str(ns), str(pod))] = val >= 1.0

    avail_dep_map: dict[tuple[str, str], int] = {}
    desired_dep_map: dict[tuple[str, str], int] = {}

    for item in avail_dep_series:
        metric = item.get("metric") or {}
        ns, dep = metric.get("namespace"), metric.get("deployment")
        val = _parse_scalar_float(item.get("value"))
        if ns and dep and val is not None:
            avail_dep_map[(str(ns), str(dep))] = int(round(val))

    for item in desired_dep_series:
        metric = item.get("metric") or {}
        ns, dep = metric.get("namespace"), metric.get("deployment")
        val = _parse_scalar_float(item.get("value"))
        if ns and dep and val is not None:
            desired_dep_map[(str(ns), str(dep))] = int(round(val))

    req_rate_map: dict[tuple[str, str], float] = {}
    err_rate_map: dict[tuple[str, str], float] = {}
    p95_map: dict[tuple[str, str], float] = {}
    app_up_map: dict[tuple[str, str], bool] = {}

    for item in req_rate_series:
        metric = item.get("metric") or {}
        ns, svc_label = metric.get("namespace"), metric.get("service")
        val = _parse_scalar_float(item.get("value"))
        if ns and svc_label and val is not None:
            req_rate_map[(str(ns), str(svc_label))] = val

    for item in err_rate_series:
        metric = item.get("metric") or {}
        ns, svc_label = metric.get("namespace"), metric.get("service")
        val = _parse_scalar_float(item.get("value"))
        if ns and svc_label and val is not None:
            err_rate_map[(str(ns), str(svc_label))] = val

    for item in p95_latency_series:
        metric = item.get("metric") or {}
        ns, svc_label = metric.get("namespace"), metric.get("service")
        val = _parse_scalar_float(item.get("value"))
        if ns and svc_label and val is not None:
            p95_map[(str(ns), str(svc_label))] = val

    for item in app_target_up_series:
        metric = item.get("metric") or {}
        ns, svc_label = metric.get("namespace"), metric.get("service")
        val = _parse_scalar_float(item.get("value"))
        if ns and svc_label and val is not None:
            app_up_map[(str(ns), str(svc_label))] = val >= 1.0

    all_pod_keys = set(cpu_map) | set(mem_map) | set(restart_map) | set(ready_map)

    svc_items: list[ServiceTelemetryItem] = []
    allowed_namespaces: set[str] = {"monitoring"}
    for svc in services:
        ns = svc.project.namespace if svc.project else "unknown"
        allowed_namespaces.add(ns)
        matching_pods = [
            (p_ns, p_name)
            for (p_ns, p_name) in all_pod_keys
            if p_ns == ns and _pod_matches_service(p_name, svc.name)
        ]

        cpu_vals = [cpu_map[k] for k in matching_pods if k in cpu_map]
        mem_vals = [mem_map[k] for k in matching_pods if k in mem_map]
        restarts_sum = sum(restart_map.get(k, 0) for k in matching_pods)
        running_ready = sum(1 for k in matching_pods if ready_map.get(k, False))

        svc_key = (ns, svc.name)
        req_rate = req_rate_map.get(svc_key)
        err_rate = err_rate_map.get(svc_key)
        p95_ms = p95_map.get(svc_key)

        error_pct: Optional[float] = None
        if req_rate is not None:
            if req_rate > 0:
                error_pct = round(((err_rate or 0.0) / req_rate) * 100.0, 2)
            else:
                error_pct = 0.0

        svc_items.append(
            ServiceTelemetryItem(
                service_id=svc.id,
                service_name=svc.name,
                namespace=ns,
                cpu_millicores=round(sum(cpu_vals) * 1000.0, 2) if cpu_vals else None,
                memory_mib=round(sum(mem_vals) / (1024.0 * 1024.0), 2) if mem_vals else None,
                ready_replicas=avail_dep_map.get(svc_key),
                desired_replicas=desired_dep_map.get(svc_key),
                pod_restarts=restarts_sum,
                running_pods=running_ready,
                app_metrics_up=app_up_map.get(svc_key),
                request_rate_rps=round(req_rate, 3) if req_rate is not None else None,
                error_rate_5xx_pct=error_pct,
                p95_latency_ms=round(p95_ms, 2) if p95_ms is not None else None,
            )
        )

    monitoring_pods = [
        MonitoringPodMetricItem(
            name=p_name,
            namespace=p_ns,
            cpu_millicores=round(cpu_map[(p_ns, p_name)] * 1000.0, 2)
            if (p_ns, p_name) in cpu_map
            else None,
            memory_mib=round(mem_map[(p_ns, p_name)] / (1024.0 * 1024.0), 2)
            if (p_ns, p_name) in mem_map
            else None,
            restarts=restart_map.get((p_ns, p_name), 0),
            ready=ready_map.get((p_ns, p_name), False),
        )
        for (p_ns, p_name) in sorted(all_pod_keys)
        if p_ns == "monitoring"
    ]

    filtered_alerts = [
        a
        for a in raw_alerts
        if include_all_namespaces or (a.namespace is None) or (a.namespace in allowed_namespaces)
    ]

    return MonitoringOverviewResponse(
        prometheus_connected=True,
        prometheus_url=prom_base,
        grafana_url=grafana_base,
        grafana_dashboard_url=f"{grafana_base}{GRAFANA_DASHBOARD_PATH}",
        targets_up=targets_up,
        targets_total=targets_total,
        services=svc_items,
        monitoring_pods=monitoring_pods,
        alerts=filtered_alerts,
        checked_at=checked_at,
        error=None,
    )
