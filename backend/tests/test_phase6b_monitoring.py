"""Unit and API tests for Phase 6B Prometheus monitoring integration and manifests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.security import create_access_token, get_password_hash  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.project import Project  # noqa: E402
from app.models.service import Service  # noqa: E402
from app.models.user import User, UserRole  # noqa: E402
from app.services import monitoring_service  # noqa: E402

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402


def _make_test_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, TestingSession()


def test_monitoring_overview_requires_auth():
    with TestClient(app) as client:
        resp = client.get("/api/v1/monitoring/overview")
        assert resp.status_code == 401


def test_monitoring_overview_rbac_allowlist_and_metrics_mapping(monkeypatch):
    engine, db = _make_test_session()
    try:
        admin = User(
            username="admin_mon",
            email="admin_mon@example.com",
            password_hash=get_password_hash("AdminPass123!"),
            role=UserRole.ADMIN,
        )
        dev1 = User(
            username="dev_mon1",
            email="dev1@example.com",
            password_hash=get_password_hash("DevPass123!"),
            role=UserRole.DEVELOPER,
        )
        dev2 = User(
            username="dev_mon2",
            email="dev2@example.com",
            password_hash=get_password_hash("DevPass123!"),
            role=UserRole.DEVELOPER,
        )
        db.add_all([admin, dev1, dev2])
        db.commit()
        db.refresh(admin)
        db.refresh(dev1)
        db.refresh(dev2)

        proj1 = Project(
            name="team-alpha",
            namespace="proj-team-alpha",
            owner_id=dev1.id,
        )
        proj2 = Project(
            name="team-beta",
            namespace="proj-team-beta",
            owner_id=dev2.id,
        )
        db.add_all([proj1, proj2])
        db.commit()
        db.refresh(proj1)
        db.refresh(proj2)

        svc1 = Service(
            project_id=proj1.id,
            name="alpha-api",
            git_repo_url="https://github.com/org/alpha",
            git_branch="main",
            internal_port=8000,
        )
        svc2 = Service(
            project_id=proj2.id,
            name="beta-api",
            git_repo_url="https://github.com/org/beta",
            git_branch="main",
            internal_port=8000,
        )
        db.add_all([svc1, svc2])
        db.commit()

        observed_queries: list[str] = []

        def mock_handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/api/v1/targets":
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "activeTargets": [
                                {"health": "up"},
                                {"health": "up"},
                                {"health": "up"},
                            ]
                        },
                    },
                )
            if path == "/api/v1/alerts":
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "alerts": [
                                {
                                    "state": "firing",
                                    "labels": {
                                        "alertname": "PodNotReady",
                                        "severity": "warning",
                                        "namespace": "proj-team-alpha",
                                        "pod": "alpha-api-123",
                                    },
                                    "annotations": {"summary": "Alpha pod not ready"},
                                },
                                {
                                    "state": "firing",
                                    "labels": {
                                        "alertname": "PodNotReady",
                                        "severity": "warning",
                                        "namespace": "proj-team-beta",
                                        "pod": "beta-api-456",
                                    },
                                    "annotations": {"summary": "Beta pod not ready"},
                                },
                            ]
                        },
                    },
                )
            if path == "/api/v1/query":
                q = request.url.params.get("query", "")
                observed_queries.append(q)
                assert q in monitoring_service.ALLOWED_PROMQL_QUERIES.values()

                if "container_cpu_usage_seconds_total" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-123"},
                                        "value": [1700000000, "0.0125"],
                                    },
                                    {
                                        "metric": {"namespace": "monitoring", "pod": "prometheus-abc"},
                                        "value": [1700000000, "0.021"],
                                    },
                                ]
                            },
                        },
                    )
                if "container_memory_working_set_bytes" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-123"},
                                        "value": [1700000000, str(64 * 1024 * 1024)],
                                    },
                                    {
                                        "metric": {"namespace": "monitoring", "pod": "prometheus-abc"},
                                        "value": [1700000000, str(110 * 1024 * 1024)],
                                    },
                                ]
                            },
                        },
                    )
                if "kube_pod_container_status_restarts_total" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-123"},
                                        "value": [1700000000, "2"],
                                    },
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-db-6cf576cbff-zk8pc"},
                                        "value": [1700000000, "9"],
                                    },
                                ]
                            },
                        },
                    )
                if "kube_pod_status_ready" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-123"},
                                        "value": [1700000000, "1"],
                                    },
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "pod": "alpha-api-db-6cf576cbff-zk8pc"},
                                        "value": [1700000000, "1"],
                                    },
                                    {
                                        "metric": {"namespace": "monitoring", "pod": "prometheus-abc"},
                                        "value": [1700000000, "1"],
                                    },
                                ]
                            },
                        },
                    )
                if "kube_deployment_status_replicas_available" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "deployment": "alpha-api"},
                                        "value": [1700000000, "1"],
                                    }
                                ]
                            },
                        },
                    )
                if "kube_deployment_spec_replicas" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "deployment": "alpha-api"},
                                        "value": [1700000000, "1"],
                                    }
                                ]
                            },
                        },
                    )
                if 'status_code=~"5.."' in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "service": "alpha-api"},
                                        "value": [1700000000, "0.2"],
                                    }
                                ]
                            },
                        },
                    )
                if "http_requests_total" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "service": "alpha-api"},
                                        "value": [1700000000, "4.0"],
                                    }
                                ]
                            },
                        },
                    )
                if "http_request_duration_seconds_bucket" in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "service": "alpha-api"},
                                        "value": [1700000000, "42.5"],
                                    },
                                    {
                                        "metric": {"namespace": "proj-team-beta", "service": "beta-api"},
                                        "value": [1700000000, "NaN"],
                                    },
                                ]
                            },
                        },
                    )
                if 'up{job="kubedeploy-microservices"}' in q:
                    return httpx.Response(
                        200,
                        json={
                            "status": "success",
                            "data": {
                                "result": [
                                    {
                                        "metric": {"namespace": "proj-team-alpha", "service": "alpha-api"},
                                        "value": [1700000000, "1"],
                                    }
                                ]
                            },
                        },
                    )
            return httpx.Response(404)

        mock_transport = httpx.MockTransport(mock_handler)
        orig_get = monitoring_service.get_monitoring_overview

        def wrapped_overview(*, services, include_all_namespaces, http_client=None):
            with httpx.Client(transport=mock_transport, timeout=2.0) as c:
                return orig_get(
                    services=services,
                    include_all_namespaces=include_all_namespaces,
                    http_client=c,
                )

        monkeypatch.setattr(monitoring_service, "get_monitoring_overview", wrapped_overview)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            dev1_token = create_access_token(dev1.username, dev1.id, dev1.role.value)
            admin_token = create_access_token(admin.username, admin.id, admin.role.value)

            with TestClient(app) as client:
                r_dev1 = client.get(
                    "/api/v1/monitoring/overview?query=up",
                    headers={"Authorization": f"Bearer {dev1_token}"},
                )
                assert r_dev1.status_code == 200
                body1 = r_dev1.json()
                assert body1["prometheus_connected"] is True
                assert body1["targets_up"] == 3
                assert body1["targets_total"] == 3
                assert len(body1["services"]) == 1
                assert body1["services"][0]["service_name"] == "alpha-api"
                assert body1["services"][0]["cpu_millicores"] == 12.5
                assert body1["services"][0]["memory_mib"] == 64.0
                assert body1["services"][0]["pod_restarts"] == 2
                assert body1["services"][0]["running_pods"] == 1
                assert body1["services"][0]["ready_replicas"] == 1
                assert body1["services"][0]["desired_replicas"] == 1
                assert body1["services"][0]["app_metrics_up"] is True
                assert body1["services"][0]["request_rate_rps"] == 4.0
                assert body1["services"][0]["error_rate_5xx_pct"] == 5.0
                assert body1["services"][0]["p95_latency_ms"] == 42.5
                # RBAC alert isolation: dev1 must not see beta's alert
                assert len(body1["alerts"]) == 1
                assert body1["alerts"][0]["namespace"] == "proj-team-alpha"
                # User-supplied ?query=up ignored completely
                assert len(observed_queries) == len(monitoring_service.ALLOWED_PROMQL_QUERIES)

                r_admin = client.get(
                    "/api/v1/monitoring/overview",
                    headers={"Authorization": f"Bearer {admin_token}"},
                )
                assert r_admin.status_code == 200
                body_admin = r_admin.json()
                assert len(body_admin["services"]) == 2
                beta_svc = next(s for s in body_admin["services"] if s["service_name"] == "beta-api")
                assert beta_svc["app_metrics_up"] is None
                assert beta_svc["request_rate_rps"] is None
                assert beta_svc["error_rate_5xx_pct"] is None
                assert beta_svc["p95_latency_ms"] is None
                assert len(body_admin["alerts"]) == 2
                assert body_admin["monitoring_pods"][0]["name"] == "prometheus-abc"
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()
        engine.dispose()


def test_monitoring_overview_graceful_offline_fallback(monkeypatch):
    engine, db = _make_test_session()
    try:
        admin = User(
            username="admin_off",
            email="admin_off@example.com",
            password_hash=get_password_hash("AdminPass123!"),
            role=UserRole.ADMIN,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

        def failing_handler(_request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused")

        orig_get = monitoring_service.get_monitoring_overview

        def wrapped_overview(*, services, include_all_namespaces, http_client=None):
            with httpx.Client(transport=httpx.MockTransport(failing_handler), timeout=1.0) as c:
                return orig_get(
                    services=services,
                    include_all_namespaces=include_all_namespaces,
                    http_client=c,
                )

        monkeypatch.setattr(monitoring_service, "get_monitoring_overview", wrapped_overview)

        def override_db():
            yield db

        app.dependency_overrides[get_db] = override_db
        try:
            tok = create_access_token(admin.username, admin.id, admin.role.value)
            with TestClient(app) as client:
                r = client.get(
                    "/api/v1/monitoring/overview",
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert r.status_code == 200
                data = r.json()
                assert data["prometheus_connected"] is False
                assert "unreachable" in data["error"].lower()
                assert data["alerts"] == []
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()
        engine.dispose()


def test_phase6b_k8s_monitoring_manifests_security_and_bounds():
    mon_dir = REPO_ROOT / "k8s" / "monitoring"
    rbac = (mon_dir / "00-rbac-kube-state-metrics.yaml").read_text(encoding="utf-8")
    prom_cfg = (mon_dir / "10-prometheus-config.yaml").read_text(encoding="utf-8")
    deployments = (mon_dir / "20-prometheus-and-ksm.yaml").read_text(encoding="utf-8")
    grafana = (mon_dir / "30-grafana.yaml").read_text(encoding="utf-8")

    # No secrets RBAC permission for kube-state-metrics
    assert "- secrets" not in rbac
    assert 'verbs: ["list", "watch"]' in rbac

    # Bounded 24h retention and alert rules configured
    assert "--storage.tsdb.retention.time=24h" in deployments
    assert "--storage.tsdb.retention.size=512MB" in deployments
    for alert_name in ("PodNotReady", "HighPodRestarts", "ControlPlaneDown"):
        assert alert_name in prom_cfg

    # ClusterIP only and non-default secretRef for Grafana
    assert "NodePort" not in deployments + grafana
    assert "LoadBalancer" not in deployments + grafana
    assert "GF_SECURITY_ADMIN_PASSWORD" in grafana
    assert "name: grafana-admin" in grafana
    assert "runAsNonRoot: true" in deployments
    assert "runAsNonRoot: true" in grafana

    # Validate dashboard JSON embeds valid JSON via YAML parsing
    import yaml

    docs = [doc for doc in yaml.safe_load_all(grafana) if isinstance(doc, dict)]
    dash_cm = next(
        d for d in docs
        if d.get("kind") == "ConfigMap" and (d.get("metadata") or {}).get("name") == "grafana-dashboards"
    )
    parsed = json.loads(dash_cm["data"]["kubedeploy-overview.json"])
    assert parsed["uid"] == "kubedeploy-overview"
    assert len(parsed["panels"]) >= 9

    panels_by_id = {p["id"]: p for p in parsed["panels"]}
    # Application CPU/Memory must target proj-ecommerce-demo apps only (no monitoring, no -db-)
    app_cpu_expr = panels_by_id[5]["targets"][0]["expr"]
    app_mem_expr = panels_by_id[6]["targets"][0]["expr"]
    for expr in (app_cpu_expr, app_mem_expr):
        assert 'namespace="proj-ecommerce-demo"' in expr
        assert 'pod!~".*-db-.*"' in expr
        assert "monitoring" not in expr

    # Deployment Replica Availability table must show Desired & Available for proj-ecommerce-demo
    table_panel = panels_by_id[7]
    assert table_panel["type"] == "table"
    table_exprs = [t["expr"] for t in table_panel["targets"]]
    assert any("kube_deployment_status_replicas_available" in e and 'namespace="proj-ecommerce-demo"' in e for e in table_exprs)
    assert any("kube_deployment_spec_replicas" in e and 'namespace="proj-ecommerce-demo"' in e for e in table_exprs)
    assert all(t.get("format") == "table" and t.get("instant") is True for t in table_panel["targets"])

    # Restart events vs cumulative restarts must be explicitly distinguished
    assert "increase(kube_pod_container_status_restarts_total" in panels_by_id[4]["targets"][0]["expr"]
    assert "increase(" not in panels_by_id[8]["targets"][0]["expr"]
    assert "kube_pod_container_status_restarts_total" in panels_by_id[8]["targets"][0]["expr"]

    # Dedicated monitoring namespace panel retained separately
    assert 'namespace="monitoring"' in panels_by_id[9]["targets"][0]["expr"]
    assert 'namespace="monitoring"' in panels_by_id[10]["targets"][0]["expr"]
