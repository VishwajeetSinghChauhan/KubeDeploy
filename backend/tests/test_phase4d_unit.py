import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.deployment import Deployment, DeploymentStatus  # noqa: E402
from app.models.service import Service  # noqa: E402
from app.services import deploy_pipeline, git_service, k8s_service  # noqa: E402
from app.services.k8s_service import K8sDeploymentError, K8sRolloutError  # noqa: E402
from tests.test_phase4b_unit import _create_sqlite_session_factory, _seed_sample_entities  # noqa: E402


def test_create_container_config_error_classifies_as_deploy_failed(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.current_image = "devops-local/shop-demo-user-service:11111111-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:11111111-d1"
        db.commit()
        dep = deploy_pipeline.enqueue_service_deployment(
            db, svc, triggered_by_user_id=dev1.id, enqueue_worker=False
        )
        dep_id = dep.id
    finally:
        db.close()

    def _mock_clone(**kwargs):
        repo_dir = tmp_path / "builds" / f"deploy-{kwargs['deployment_id']}" / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        df = repo_dir / "Dockerfile"
        df.write_text("FROM scratch\n", encoding="utf-8")
        return git_service.GitCloneResult(
            workspace_dir=repo_dir,
            dockerfile_abs_path=df,
            commit_sha="c" * 40,
            commit_message="test config error",
        )

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone)
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)

    core_v1 = MagicMock()
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")

    # Simulate pod failing with CreateContainerConfigError before workload startup
    failing_pod = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service-cfg-err",
            labels={"kubedeploy.io/deployment-id": str(dep_id)},
        ),
        status=SimpleNamespace(
            phase="Pending",
            container_statuses=[
                SimpleNamespace(
                    state=SimpleNamespace(
                        waiting=SimpleNamespace(
                            reason="CreateContainerConfigError",
                            message="container has runAsNonRoot and image has non-numeric user",
                        )
                    )
                )
            ],
        ),
    )
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[failing_pod])

    not_ready_dep = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service",
            generation=1,
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": str(proj.id),
                "kubedeploy.io/service-id": str(svc.id),
            },
        ),
        status=SimpleNamespace(observed_generation=1, updated_replicas=1, ready_replicas=0, available_replicas=0),
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        not_ready_dep,
    ]

    deploy_pipeline.execute_deployment_job(
        dep_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    verify_db = session_factory()
    try:
        res = verify_db.query(Deployment).filter(Deployment.id == dep_id).one()
        svc_after = verify_db.query(Service).filter(Service.id == svc.id).one()
        assert res.status == DeploymentStatus.DEPLOY_FAILED.value
        assert res.current_stage == DeploymentStatus.VERIFYING.value
        assert "CreateContainerConfigError" in (res.error_summary or "")
        # Preserved last known-good image reference
        assert svc_after.current_image == "devops-local/shop-demo-user-service:11111111-d1"
        assert svc_after.last_healthy_img == "devops-local/shop-demo-user-service:11111111-d1"
    finally:
        verify_db.close()
        engine.dispose()


def test_probe_timeout_classification_started_vs_unscheduled():
    proj = SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo")
    svc = SimpleNamespace(id=2, name="user-service")
    dep_meta = SimpleNamespace(
        name="user-service",
        generation=1,
        labels={
            "app.kubernetes.io/managed-by": "kubedeploy",
            "kubedeploy.io/project-id": "1",
            "kubedeploy.io/service-id": "2",
        },
    )

    # 1. Container started and Running, readiness probe never passed -> K8sRolloutError (HEALTH_CHECK_FAILED)
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.return_value = SimpleNamespace(
        metadata=dep_meta,
        status=SimpleNamespace(observed_generation=1, updated_replicas=1, ready_replicas=0, available_replicas=0),
    )
    core_v1 = MagicMock()
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            SimpleNamespace(
                metadata=SimpleNamespace(name="user-service-pod", labels={"kubedeploy.io/deployment-id": "5"}),
                status=SimpleNamespace(
                    phase="Running",
                    container_statuses=[
                        SimpleNamespace(
                            started=True,
                            state=SimpleNamespace(running=SimpleNamespace(started_at="2026-12-02T00:00:00Z"), waiting=None),
                        )
                    ],
                ),
            )
        ]
    )
    with pytest.raises(K8sRolloutError, match="timed out"):
        k8s_service.wait_for_deployment_rollout(
            proj, svc, target_replicas=1, deployment_id=5, apps_v1=apps_v1, core_v1=core_v1, timeout_sec=0, poll_interval_sec=0.01
        )

    # 2. Pod never became Running (updated_replicas=0, Pending) -> K8sDeploymentError (DEPLOY_FAILED)
    apps_v1.read_namespaced_deployment.return_value = SimpleNamespace(
        metadata=dep_meta,
        status=SimpleNamespace(observed_generation=1, updated_replicas=0, ready_replicas=0, available_replicas=0),
    )
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[])
    with pytest.raises(K8sDeploymentError, match="timed out"):
        k8s_service.wait_for_deployment_rollout(
            proj, svc, target_replicas=1, deployment_id=5, apps_v1=apps_v1, core_v1=core_v1, timeout_sec=0, poll_interval_sec=0.01
        )


def test_cluster_health_and_service_runtime_derivation():
    # Connected healthy node
    core_ok = MagicMock()
    core_ok.list_node.return_value = SimpleNamespace(
        items=[
            SimpleNamespace(
                metadata=SimpleNamespace(name="devops-platform-control-plane"),
                status=SimpleNamespace(
                    conditions=[SimpleNamespace(type="Ready", status="True")],
                    node_info=SimpleNamespace(kubelet_version="v1.37.0"),
                ),
            )
        ]
    )
    health_ok = k8s_service.get_cluster_health(core_v1=core_ok)
    assert health_ok.connected is True
    assert health_ok.node_ready is True
    assert health_ok.kubernetes_version == "v1.37.0"

    # Unreachable cluster returns connected=False cleanly
    core_down = MagicMock()
    core_down.list_node.side_effect = ConnectionError("connection refused")
    health_down = k8s_service.get_cluster_health(core_v1=core_down)
    assert health_down.connected is False
    assert health_down.node_ready is False
    assert "connection refused" in (health_down.error or "")

    # Service runtime never assumes RUNNING if K8s deployment returns 404
    proj = SimpleNamespace(id=4, name="ecommerce-demo", namespace="proj-ecommerce-demo")
    svc = SimpleNamespace(id=5, name="user-service", current_image="old-img:v1")
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = ApiException(status=404, reason="Not Found")
    rt_missing = k8s_service.get_service_runtime_status(proj, svc, apps_v1=apps_v1, core_v1=core_ok)
    assert rt_missing.runtime_status == "NOT_DEPLOYED"
    assert rt_missing.deployed is False

    # Running deployment + pod returns RUNNING with live container image
    dep_live = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service",
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": "4",
                "kubedeploy.io/service-id": "5",
            },
        ),
        spec=SimpleNamespace(
            replicas=1,
            template=SimpleNamespace(
                spec=SimpleNamespace(
                    containers=[SimpleNamespace(image="devops-local/ecommerce-demo-user-service:a2dbb5f7-d2")]
                )
            ),
        ),
        status=SimpleNamespace(ready_replicas=1, available_replicas=1, updated_replicas=1),
    )
    apps_v1.read_namespaced_deployment.side_effect = None
    apps_v1.read_namespaced_deployment.return_value = dep_live
    core_ok.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            SimpleNamespace(
                metadata=SimpleNamespace(
                    name="user-service-74b756549d-9n82f",
                    labels={
                        "app.kubernetes.io/managed-by": "kubedeploy",
                        "kubedeploy.io/project-id": "4",
                        "kubedeploy.io/service-id": "5",
                    },
                    creation_timestamp=None,
                ),
                status=SimpleNamespace(
                    phase="Running",
                    pod_ip="10.244.0.10",
                    container_statuses=[SimpleNamespace(ready=True, restart_count=0, image="devops-local/ecommerce-demo-user-service:a2dbb5f7-d2")],
                ),
                spec=SimpleNamespace(
                    node_name="devops-platform-control-plane",
                    containers=[SimpleNamespace(image="devops-local/ecommerce-demo-user-service:a2dbb5f7-d2")],
                ),
            )
        ]
    )
    rt_live = k8s_service.get_service_runtime_status(proj, svc, apps_v1=apps_v1, core_v1=core_ok)
    assert rt_live.runtime_status == "RUNNING"
    assert rt_live.deployed is True
    assert rt_live.running_image == "devops-local/ecommerce-demo-user-service:a2dbb5f7-d2"
    assert rt_live.pods[0].image == "devops-local/ecommerce-demo-user-service:a2dbb5f7-d2"


def test_phase4d_api_cluster_health_and_runtime_rbac(monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, dev2, admin, _proj, svc = _seed_sample_entities(db, key)
        dev1_tok = create_access_token(dev1.username, dev1.id, dev1.role.value)
        dev2_tok = create_access_token(dev2.username, dev2.id, dev2.role.value)
        admin_tok = create_access_token(admin.username, admin.id, admin.role.value)
    finally:
        db.close()

    def _override_db():
        sess = session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _override_db
    monkeypatch.setattr(
        k8s_service,
        "get_cluster_health",
        MagicMock(
            return_value=k8s_service.ClusterHealthResponse(
                cluster_name="devops-platform",
                connected=True,
                kubernetes_version="v1.37.0",
                node_name="devops-platform-control-plane",
                node_ready=True,
            )
        ),
    )
    monkeypatch.setattr(
        k8s_service,
        "get_service_runtime_status",
        MagicMock(
            return_value=k8s_service.ServiceRuntimeResponse(
                service_id=svc.id,
                namespace="proj-shop-demo",
                cluster_reachable=True,
                deployed=False,
                runtime_status="NOT_DEPLOYED",
            )
        ),
    )

    try:
        client = TestClient(app)
        assert client.get("/api/v1/cluster/health").status_code == 401
        assert client.get(f"/api/v1/services/{svc.id}/runtime").status_code == 401

        r_ch = client.get("/api/v1/cluster/health", headers={"Authorization": f"Bearer {dev1_tok}"})
        assert r_ch.status_code == 200
        assert r_ch.json()["connected"] is True

        # Cross-tenant developer denied (403); owner & admin allowed (200)
        assert (
            client.get(
                f"/api/v1/services/{svc.id}/runtime",
                headers={"Authorization": f"Bearer {dev2_tok}"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/services/{svc.id}/runtime",
                headers={"Authorization": f"Bearer {dev1_tok}"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/services/{svc.id}/runtime",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 200
        )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
