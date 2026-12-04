"""Unit and integration tests for Phase 6C application & deployment metrics."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.metrics import record_deployment_outcome  # noqa: E402
from app.main import app  # noqa: E402
from app.services import k8s_service  # noqa: E402
from types import SimpleNamespace  # noqa: E402


def test_backend_metrics_endpoint_and_route_template_labels():
    with TestClient(app) as client:
        client.get("/health")
        client.get("/api/v1/deployments/99887766")
        client.get("/secret-probe/user@example.com/tok_abc123")

        resp = client.get("/metrics")
        assert resp.status_code == 200
        body = resp.text
        http_lines = "\n".join(
            line for line in body.splitlines() if line.startswith("http_")
        )

        assert "http_requests_total" in http_lines
        assert "http_request_duration_seconds_bucket" in http_lines
        assert 'path="/health"' in http_lines
        assert 'path="/api/v1/deployments/{deployment_id}"' in http_lines
        assert 'path="unmatched"' in http_lines

        # Raw URL parameters, emails, tokens, and /metrics self-scrapes must never appear in labels
        assert "99887766" not in body
        assert "user@example.com" not in body
        assert "tok_abc123" not in body
        assert 'path="/metrics"' not in http_lines


def test_kubedeploy_deployment_metrics_recording():
    record_deployment_outcome("WEBHOOK", "SUCCESS", 37)
    with TestClient(app) as client:
        resp = client.get("/metrics")
        assert resp.status_code == 200
        body = resp.text
        assert 'kubedeploy_deployments_total{status="SUCCESS",trigger_type="WEBHOOK"}' in body
        assert "kubedeploy_deployment_duration_seconds_bucket" in body
        assert "kubedeploy_deployments_active" in body


def test_service_manifest_template_includes_prometheus_scrape_annotations():
    project = SimpleNamespace(id=1, name="ecommerce-demo", namespace="proj-ecommerce-demo")
    service = SimpleNamespace(id=5, name="user-service", target_port=80, internal_port=8000)

    rendered = k8s_service.render_service_manifest(project, service)
    annotations = rendered["metadata"].get("annotations") or {}
    assert annotations.get("prometheus.io/scrape") == "true"
    assert annotations.get("prometheus.io/path") == "/metrics"
    assert annotations.get("prometheus.io/port") == "8000"


def test_prometheus_and_grafana_phase6c_config_validity():
    import json
    import yaml

    prom_cm = yaml.safe_load((REPO_ROOT / "k8s" / "monitoring" / "10-prometheus-config.yaml").read_text(encoding="utf-8"))
    prom_yml = yaml.safe_load(prom_cm["data"]["prometheus.yml"])
    jobs = {j["job_name"]: j for j in prom_yml["scrape_configs"]}
    assert "kubedeploy-microservices" in jobs
    relabel_rules = jobs["kubedeploy-microservices"]["relabel_configs"]
    assert any(r.get("regex") == "proj-.*" for r in relabel_rules)

    graf_raw = (REPO_ROOT / "k8s" / "monitoring" / "30-grafana.yaml").read_text(encoding="utf-8")
    docs = [d for d in yaml.safe_load_all(graf_raw) if isinstance(d, dict)]
    dash_cm = next(
        d for d in docs
        if d.get("kind") == "ConfigMap" and (d.get("metadata") or {}).get("name") == "grafana-dashboards"
    )
    dash = json.loads(dash_cm["data"]["kubedeploy-overview.json"])
    assert len(dash["panels"]) == 13
    panels = {p["id"]: p for p in dash["panels"]}
    assert "http_requests_total" in panels[11]["targets"][0]["expr"]
    assert "status_code=~\"5..\"" in panels[12]["targets"][0]["expr"]
    assert "histogram_quantile(0.95" in panels[13]["targets"][0]["expr"]
