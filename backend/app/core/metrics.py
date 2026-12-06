"""Prometheus HTTP and deployment pipeline metrics with strict label cardinality bounds."""

from __future__ import annotations

import hmac
import time
from typing import Optional

from fastapi import FastAPI, HTTPException, Request, Response, status
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from app.config import settings

HTTP_LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
DEPLOYMENT_DURATION_BUCKETS = (5.0, 10.0, 20.0, 30.0, 45.0, 60.0, 90.0, 120.0, 180.0, 300.0)

HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total HTTP requests handled by KubeDeploy control plane",
    ["method", "path", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "path"],
    buckets=HTTP_LATENCY_BUCKETS,
)

KUBEDEPLOY_DEPLOYMENTS_TOTAL = Counter(
    "kubedeploy_deployments_total",
    "Total deployments completed or failed in KubeDeploy",
    ["trigger_type", "status"],
)

KUBEDEPLOY_DEPLOYMENT_DURATION_SECONDS = Histogram(
    "kubedeploy_deployment_duration_seconds",
    "Deployment pipeline execution duration in seconds",
    ["trigger_type", "status"],
    buckets=DEPLOYMENT_DURATION_BUCKETS,
)

KUBEDEPLOY_DEPLOYMENTS_ACTIVE = Gauge(
    "kubedeploy_deployments_active",
    "Number of deployments currently executing in the pipeline worker",
)


def resolve_route_template(request: Request) -> str:
    """Returns matched FastAPI route template (never raw URL paths or user identifiers)."""
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if isinstance(route_path, str) and route_path:
        api_prefix = settings.API_V1_STR.rstrip("/")
        if (
            api_prefix
            and not route_path.startswith(api_prefix)
            and request.url.path.startswith(f"{api_prefix}/")
        ):
            return f"{api_prefix}{route_path}"
        return route_path
    return "unmatched"


def record_deployment_outcome(
    trigger_type: str,
    status: str,
    duration_sec: Optional[float | int] = None,
) -> None:
    """Records bounded terminal deployment counters and duration observations."""
    trig = (trigger_type or "UNKNOWN").upper()
    st = (status or "UNKNOWN").upper()
    KUBEDEPLOY_DEPLOYMENTS_TOTAL.labels(trigger_type=trig, status=st).inc()
    if duration_sec is not None and duration_sec >= 0:
        KUBEDEPLOY_DEPLOYMENT_DURATION_SECONDS.labels(
            trigger_type=trig, status=st
        ).observe(float(duration_sec))


def register_metrics(app: FastAPI) -> None:
    """Attaches low-cardinality Prometheus HTTP middleware and /metrics endpoint."""
    if getattr(app.state, "_kubedeploy_metrics_registered", False):
        return
    app.state._kubedeploy_metrics_registered = True

    @app.middleware("http")
    async def prometheus_http_middleware(request: Request, call_next):
        start = time.perf_counter()
        status_code = "500"
        try:
            response = await call_next(request)
            status_code = str(response.status_code)
            return response
        finally:
            route_template = resolve_route_template(request)
            if route_template != "/metrics":
                elapsed = max(0.0, time.perf_counter() - start)
                method = request.method.upper()
                HTTP_REQUESTS_TOTAL.labels(
                    method=method,
                    path=route_template,
                    status_code=status_code,
                ).inc()
                HTTP_REQUEST_DURATION_SECONDS.labels(
                    method=method,
                    path=route_template,
                ).observe(elapsed)

    @app.get("/metrics", include_in_schema=False)
    def metrics_endpoint(request: Request) -> Response:
        metrics_token = (settings.METRICS_AUTH_TOKEN or "").strip()
        if metrics_token:
            auth_header = (request.headers.get("authorization") or "").strip()
            expected = f"Bearer {metrics_token}"
            if not hmac.compare_digest(auth_header, expected):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Unauthorized access to metrics endpoint.",
                )
        else:
            has_proxy_headers = bool(
                request.headers.get("x-forwarded-for")
                or request.headers.get("forwarded")
                or request.headers.get("x-real-ip")
            )
            client_host = request.client.host if request.client else ""
            if has_proxy_headers or (
                settings.is_production
                and client_host not in {"127.0.0.1", "::1", "localhost"}
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Metrics endpoint is restricted to authorized local scraping.",
                )
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
