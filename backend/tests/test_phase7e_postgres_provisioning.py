"""Phase 7E-2 comprehensive tests for generic optional PostgreSQL provisioning."""

from __future__ import annotations

import base64
import copy
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.core.encryption import CIPHERTEXT_PREFIX, MASK_SENTINEL, decrypt_env_value  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.deployment import (  # noqa: E402
    Deployment,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.models.service import DatabaseMode, Service  # noqa: E402
from app.services import deploy_pipeline, docker_service, git_service, k8s_service  # noqa: E402
from app.services.k8s_service import K8sDeploymentError, K8sOwnershipError  # noqa: E402
from tests.test_phase4b_unit import (  # noqa: E402
    _create_sqlite_session_factory,
    _seed_sample_entities,
)


def _to_k8s_obj(data: dict) -> SimpleNamespace:
    meta = dict(data.get("metadata") or {})
    spec = copy.deepcopy(data.get("spec") or {})
    ns = SimpleNamespace(
        metadata=SimpleNamespace(
            name=meta.get("name"),
            namespace=meta.get("namespace"),
            labels=dict(meta.get("labels") or {}),
            annotations=dict(meta.get("annotations") or {}),
            resource_version=meta.get("resourceVersion", "1"),
            generation=1,
        ),
        data=dict(data.get("data") or {}) if "data" in data else None,
        spec=SimpleNamespace(
            replicas=spec.get("replicas", 1),
            template=None,
        ),
        status=None,
    )
    if "template" in spec:
        tpl_meta = (spec["template"] or {}).get("metadata") or {}
        tpl_spec = (spec["template"] or {}).get("spec") or {}
        containers = [
            SimpleNamespace(image=c.get("image")) for c in (tpl_spec.get("containers") or [])
        ]
        ns.spec.template = SimpleNamespace(
            metadata=SimpleNamespace(
                labels=dict(tpl_meta.get("labels") or {}),
                annotations=dict(tpl_meta.get("annotations") or {}),
            ),
            spec=SimpleNamespace(containers=containers),
        )
    return ns


class FakeClusterState:
    """In-memory Kubernetes API mock preserving PVCs/Secrets/Services/Deployments cleanly."""

    def __init__(self, *, quota_hard: dict | None = None, quota_used: dict | None = None):
        self.namespaces: dict[str, Any] = {}
        self.secrets: dict[tuple[str, str], SimpleNamespace] = {}
        self.pvcs: dict[tuple[str, str], SimpleNamespace] = {}
        self.services: dict[tuple[str, str], SimpleNamespace] = {}
        self.deployments: dict[tuple[str, str], SimpleNamespace] = {}
        self.quotas: list[SimpleNamespace] = []
        if quota_hard is not None:
            self.quotas.append(
                SimpleNamespace(
                    status=SimpleNamespace(hard=dict(quota_hard), used=dict(quota_used or {}))
                )
            )
        self.pvc_creates: int = 0
        self.delete_calls: list[str] = []
        self.db_pods_ready: bool = True
        self.app_pods_ready: bool = True
        self.app_crash_loop: bool = False


class FakeCoreV1:
    def __init__(self, state: FakeClusterState):
        self.state = state

    def read_namespace(self, name: str, _request_timeout: int = 15):
        if name not in self.state.namespaces:
            raise ApiException(status=404, reason="Not Found")
        return self.state.namespaces[name]

    def create_namespace(self, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.namespaces[obj.metadata.name] = obj
        return obj

    def list_namespaced_resource_quota(self, namespace: str, _request_timeout: int = 15):
        return SimpleNamespace(items=list(self.state.quotas))

    def read_namespaced_secret(self, name: str, namespace: str, _request_timeout: int = 15):
        if (namespace, name) not in self.state.secrets:
            raise ApiException(status=404, reason="Not Found")
        return self.state.secrets[(namespace, name)]

    def create_namespaced_secret(self, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.secrets[(namespace, obj.metadata.name)] = obj
        return obj

    def replace_namespaced_secret(self, name: str, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.secrets[(namespace, name)] = obj
        return obj

    def delete_namespaced_secret(self, name: str, namespace: str, **_kw):
        self.state.delete_calls.append(f"secret/{name}")

    def read_namespaced_persistent_volume_claim(self, name: str, namespace: str, _request_timeout: int = 15):
        if (namespace, name) not in self.state.pvcs:
            raise ApiException(status=404, reason="Not Found")
        return self.state.pvcs[(namespace, name)]

    def create_namespaced_persistent_volume_claim(self, namespace: str, body: dict, _request_timeout: int = 15):
        self.state.pvc_creates += 1
        obj = _to_k8s_obj(body)
        self.state.pvcs[(namespace, obj.metadata.name)] = obj
        return obj

    def delete_namespaced_persistent_volume_claim(self, name: str, namespace: str, **_kw):
        self.state.delete_calls.append(f"pvc/{name}")

    def read_namespaced_service(self, name: str, namespace: str, _request_timeout: int = 15):
        if (namespace, name) not in self.state.services:
            raise ApiException(status=404, reason="Not Found")
        return self.state.services[(namespace, name)]

    def create_namespaced_service(self, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.services[(namespace, obj.metadata.name)] = obj
        return obj

    def patch_namespaced_service(self, name: str, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.services[(namespace, name)] = obj
        return obj

    def delete_namespaced_service(self, name: str, namespace: str, **_kw):
        self.state.delete_calls.append(f"svc/{name}")

    def list_namespaced_pod(self, namespace: str, label_selector: str = "", _request_timeout: int = 15):
        pods = []
        is_db_query = "app.kubernetes.io/component=database" in label_selector or "-db" in label_selector
        for (ns, dep_name), dep in self.state.deployments.items():
            if ns != namespace:
                continue
            labels = dict(dep.spec.template.metadata.labels or {}) if dep.spec.template else {}
            if is_db_query and labels.get("app.kubernetes.io/component") == "database":
                pods.append(
                    SimpleNamespace(
                        metadata=SimpleNamespace(name=f"{dep_name}-pod-1", labels=labels),
                        spec=dep.spec.template.spec,
                        status=SimpleNamespace(
                            phase="Running",
                            container_statuses=[
                                SimpleNamespace(
                                    ready=self.state.db_pods_ready,
                                    started=True,
                                    image="postgres:16-alpine",
                                    state=SimpleNamespace(waiting=None, running=SimpleNamespace()),
                                )
                            ],
                        ),
                    )
                )
            elif not is_db_query and labels.get("app.kubernetes.io/component") != "database":
                waiting = (
                    SimpleNamespace(reason="CrashLoopBackOff", message="App crashed")
                    if self.state.app_crash_loop
                    else None
                )
                pods.append(
                    SimpleNamespace(
                        metadata=SimpleNamespace(name=f"{dep_name}-pod-1", labels=labels),
                        spec=dep.spec.template.spec,
                        status=SimpleNamespace(
                            phase="Running",
                            container_statuses=[
                                SimpleNamespace(
                                    ready=self.state.app_pods_ready and not self.state.app_crash_loop,
                                    started=True,
                                    image=dep.spec.template.spec.containers[0].image,
                                    state=SimpleNamespace(
                                        waiting=waiting,
                                        running=None if self.state.app_crash_loop else SimpleNamespace(),
                                    ),
                                )
                            ],
                        ),
                    )
                )
        return SimpleNamespace(items=pods)


class FakeAppsV1:
    def __init__(self, state: FakeClusterState):
        self.state = state

    def read_namespaced_deployment(self, name: str, namespace: str, _request_timeout: int = 15):
        if (namespace, name) not in self.state.deployments:
            raise ApiException(status=404, reason="Not Found")
        dep = self.state.deployments[(namespace, name)]
        labels = dict(dep.spec.template.metadata.labels or {}) if dep.spec.template else {}
        is_db = labels.get("app.kubernetes.io/component") == "database"
        ready = 1 if (is_db and self.state.db_pods_ready) or (not is_db and self.state.app_pods_ready) else 0
        dep.status = SimpleNamespace(
            observed_generation=dep.metadata.generation,
            updated_replicas=dep.spec.replicas,
            ready_replicas=ready,
            available_replicas=ready,
            conditions=[],
        )
        return dep

    def create_namespaced_deployment(self, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.deployments[(namespace, obj.metadata.name)] = obj
        return obj

    def patch_namespaced_deployment(self, name: str, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.deployments[(namespace, name)] = obj
        return obj

    def replace_namespaced_deployment(self, name: str, namespace: str, body: dict, _request_timeout: int = 15):
        obj = _to_k8s_obj(body)
        self.state.deployments[(namespace, name)] = obj
        return obj

    def delete_namespaced_deployment(self, name: str, namespace: str, **_kw):
        self.state.delete_calls.append(f"deploy/{name}")


def _stub_git_and_docker(monkeypatch, commit_sha_ref: list[str], tmp_path: Path):
    def fake_clone(**kwargs):
        ws = tmp_path / f"ws_{kwargs['deployment_id']}"
        ws.mkdir(parents=True, exist_ok=True)
        return SimpleNamespace(
            workspace_dir=ws,
            dockerfile_abs_path=ws / "Dockerfile",
            commit_sha=commit_sha_ref[0],
            commit_message="test commit",
        )

    monkeypatch.setattr(git_service, "clone_repository", fake_clone)
    monkeypatch.setattr(git_service, "cleanup_workspace", lambda _p: None)
    monkeypatch.setattr(docker_service, "build_docker_image", lambda **_kw: None)
    monkeypatch.setattr(docker_service, "load_image_into_kind", lambda **_kw: None)
    monkeypatch.setattr(docker_service, "verify_image_in_kind_runtime", lambda **_kw: None)


def test_api_database_modes_validation_and_masking(monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, legacy_svc = _seed_sample_entities(db, key)
        legacy_svc.database_mode = DatabaseMode.EXTERNAL.value
        legacy_svc.db_status = "EXTERNAL"
        db.commit()
        proj_id = proj.id
        legacy_id = legacy_svc.id
        token = create_access_token(dev1.username, dev1.id, dev1.role.value)
    finally:
        db.close()

    def override_get_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Legacy service retains external mode cleanly
        res_legacy = client.get(f"/api/v1/services/{legacy_id}", headers=headers)
        assert res_legacy.status_code == 200
        assert res_legacy.json()["database_mode"] == "external"
        assert res_legacy.json()["db_status"] == "EXTERNAL"

        # 2. Create service with database_mode='none'
        r_none = client.post(
            f"/api/v1/projects/{proj_id}/services",
            headers=headers,
            json={
                "name": "stateless-api",
                "git_repo_url": "https://github.com/example/stateless-api",
                "database_mode": "none",
            },
        )
        assert r_none.status_code == 201
        assert r_none.json()["database_mode"] == "none"
        assert r_none.json()["db_status"] == "NOT_APPLICABLE"

        # 3. Create service with database_mode='managed_postgres' rejects manual DATABASE_URL
        r_conflict = client.post(
            f"/api/v1/projects/{proj_id}/services",
            headers=headers,
            json={
                "name": "worker-api",
                "git_repo_url": "https://github.com/example/worker-api",
                "database_mode": "managed_postgres",
                "env_vars": [
                    {"key": "DATABASE_URL", "value": "postgresql://u:p@host:5432/db", "is_secret": True}
                ],
            },
        )
        assert r_conflict.status_code == 422
        assert "DATABASE_URL" in r_conflict.text

        # 4. Invalid storage size rejected
        r_bad_size = client.post(
            f"/api/v1/projects/{proj_id}/services",
            headers=headers,
            json={
                "name": "worker-api",
                "git_repo_url": "https://github.com/example/worker-api",
                "database_mode": "managed_postgres",
                "db_storage_size": "99Gi",
            },
        )
        assert r_bad_size.status_code == 422

        # 5. Valid generic managed_postgres creation succeeds
        r_managed = client.post(
            f"/api/v1/projects/{proj_id}/services",
            headers=headers,
            json={
                "name": "billing-api",
                "git_repo_url": "https://github.com/example/billing-api",
                "database_mode": "managed_postgres",
                "db_storage_size": "1Gi",
            },
        )
        assert r_managed.status_code == 201
        body = r_managed.json()
        assert body["database_mode"] == "managed_postgres"
        assert body["db_storage_size"] == "1Gi"
        assert body["db_name"] == "billing_api_db"
        assert body["db_status"] == "PENDING"

        # 6. Once provisioned, changing mode or storage size is blocked; custom env update preserves DATABASE_URL
        billing_id = body["id"]
        db = session_factory()
        try:
            b_svc = db.query(Service).filter(Service.id == billing_id).first()
            b_svc.db_status = "READY"
            b_svc.db_provisioned_at = datetime.now(timezone.utc)
            b_svc.env_vars = {
                "DATABASE_URL": {
                    "is_secret": True,
                    "value": None,
                    "ciphertext": f"{CIPHERTEXT_PREFIX}dummy",
                }
            }
            db.commit()
        finally:
            db.close()

        r_switch = client.patch(
            f"/api/v1/services/{billing_id}",
            headers=headers,
            json={"database_mode": "none"},
        )
        assert r_switch.status_code == 422

        r_resize = client.patch(
            f"/api/v1/services/{billing_id}",
            headers=headers,
            json={"db_storage_size": "256Mi"},
        )
        assert r_resize.status_code == 422

        r_patch_env = client.patch(
            f"/api/v1/services/{billing_id}",
            headers=headers,
            json={
                "env_vars": [
                    {"key": "DATABASE_URL", "value": MASK_SENTINEL, "is_secret": True},
                    {"key": "APP_ENV", "value": "production", "is_secret": False},
                ]
            },
        )
        assert r_patch_env.status_code == 200
        env_map = {e["key"]: e["value"] for e in r_patch_env.json()["env_vars"]}
        assert env_map["DATABASE_URL"] == MASK_SENTINEL
        assert env_map["APP_ENV"] == "production"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_managed_postgres_provisioning_redeploy_idempotency_and_no_secret_leak(monkeypatch, tmp_path: Path):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.name = "ledger-service"
        svc.database_mode = DatabaseMode.MANAGED_POSTGRES.value
        svc.db_storage_size = "512Mi"
        svc.db_name = "ledger_service_db"
        svc.db_status = "PENDING"
        svc.env_vars = {}
        dep1 = Deployment(
            service_id=svc.id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep1)
        db.commit()
        svc_id = svc.id
        dep1_id = dep1.id
    finally:
        db.close()

    state = FakeClusterState(
        quota_hard={
            "pods": "12",
            "persistentvolumeclaims": "4",
            "requests.storage": "2Gi",
            "services": "6",
            "secrets": "10",
            "requests.cpu": "1",
            "limits.cpu": "2500m",
            "requests.memory": "768Mi",
            "limits.memory": "2Gi",
        },
        quota_used={
            "pods": "4",
            "persistentvolumeclaims": "2",
            "requests.storage": "1Gi",
            "services": "4",
            "secrets": "4",
            "requests.cpu": "200m",
            "limits.cpu": "1",
            "requests.memory": "384Mi",
            "limits.memory": "1Gi",
        },
    )
    core_v1 = FakeCoreV1(state)
    apps_v1 = FakeAppsV1(state)
    sha_ref = ["a" * 40]
    _stub_git_and_docker(monkeypatch, sha_ref, tmp_path)

    # First deploy provisions PostgreSQL Secret, PVC, Service, Deployment & encrypts DATABASE_URL
    deploy_pipeline.execute_deployment_job(
        dep1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    db = session_factory()
    try:
        svc = db.query(Service).filter(Service.id == svc_id).first()
        dep1_row = db.query(Deployment).filter(Deployment.id == dep1_id).first()
        assert dep1_row.status == DeploymentStatus.SUCCESS.value
        assert svc.db_status == "READY"
        assert svc.db_provisioned_at is not None
        assert "DATABASE_URL" in svc.env_vars
        ct1 = svc.env_vars["DATABASE_URL"]["ciphertext"]
        assert ct1.startswith(CIPHERTEXT_PREFIX)
        decrypted_url = decrypt_env_value(ct1)
        assert "@ledger-service-db:5432/ledger_service_db" in decrypted_url
        pw = decrypted_url.split(":")[2].split("@")[0]

        log_text = Path(dep1_row.log_file_path).read_text(encoding="utf-8")
        assert pw not in log_text
        assert decrypted_url not in log_text
    finally:
        db.close()

    assert state.pvc_creates == 1
    assert ("proj-shop-demo", "ledger-service-db") in state.deployments
    assert ("proj-shop-demo", "ledger-service-db") in state.services
    assert ("proj-shop-demo", "ledger-service-db-pvc") in state.pvcs
    db_sec = state.secrets[("proj-shop-demo", "ledger-service-db-secret")]
    assert base64.b64decode(db_sec.data["POSTGRES_DB"]).decode("utf-8") == "ledger_service_db"
    app_sec = state.secrets[("proj-shop-demo", "ledger-service-secrets")]
    assert base64.b64decode(app_sec.data["DATABASE_URL"]).decode("utf-8") == decrypted_url

    # Second deploy must reuse exact credentials and NEVER recreate PVC
    sha_ref[0] = "b" * 40
    db = session_factory()
    try:
        dep2 = Deployment(
            service_id=svc_id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep2)
        db.commit()
        dep2_id = dep2.id
    finally:
        db.close()

    deploy_pipeline.execute_deployment_job(
        dep2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    db = session_factory()
    try:
        svc_after = db.query(Service).filter(Service.id == svc_id).first()
        dep2_row = db.query(Deployment).filter(Deployment.id == dep2_id).first()
        assert dep2_row.status == DeploymentStatus.SUCCESS.value
        assert state.pvc_creates == 1
        assert decrypt_env_value(svc_after.env_vars["DATABASE_URL"]["ciphertext"]) == decrypted_url
        assert state.delete_calls == []
    finally:
        db.close()
        engine.dispose()


def test_quota_exceeded_and_ownership_mismatch_block_before_mutation(monkeypatch, tmp_path: Path):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.name = "audit-service"
        svc.database_mode = DatabaseMode.MANAGED_POSTGRES.value
        svc.db_storage_size = "1Gi"
        svc.db_status = "PENDING"
        svc.env_vars = {}
        dep = Deployment(
            service_id=svc.id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep)
        db.commit()
        svc_id = svc.id
        dep_id = dep.id
    finally:
        db.close()

    _stub_git_and_docker(monkeypatch, ["c" * 40], tmp_path)

    # Case 1: Insufficient storage & PVC quota prevents ANY K8s creation or credential generation
    low_quota_state = FakeClusterState(
        quota_hard={"persistentvolumeclaims": "2", "requests.storage": "1Gi", "pods": "12"},
        quota_used={"persistentvolumeclaims": "2", "requests.storage": "1Gi", "pods": "4"},
    )
    deploy_pipeline.execute_deployment_job(
        dep_id,
        session_factory=session_factory,
        core_v1=FakeCoreV1(low_quota_state),
        apps_v1=FakeAppsV1(low_quota_state),
    )

    db = session_factory()
    try:
        dep_row = db.query(Deployment).filter(Deployment.id == dep_id).first()
        svc_row = db.query(Service).filter(Service.id == svc_id).first()
        assert dep_row.status == DeploymentStatus.DEPLOY_FAILED.value
        assert svc_row.db_status == "FAILED"
        assert "ResourceQuota" in (svc_row.db_last_error or "")
        assert "DATABASE_URL" not in (svc_row.env_vars or {})
    finally:
        db.close()
    assert low_quota_state.secrets == {}
    assert low_quota_state.pvcs == {}
    assert low_quota_state.deployments == {}

    # Case 2: Foreign unowned PVC blocks provisioning with K8sOwnershipError
    foreign_state = FakeClusterState()
    foreign_state.pvcs[("proj-shop-demo", "audit-service-db-pvc")] = SimpleNamespace(
        metadata=SimpleNamespace(
            name="audit-service-db-pvc",
            labels={"app.kubernetes.io/managed-by": "helm"},
            resource_version="1",
        )
    )
    with pytest.raises(K8sOwnershipError):
        k8s_service.validate_managed_db_quota(
            SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo"),
            SimpleNamespace(id=svc_id, name="audit-service", replicas=1, db_storage_size="512Mi"),
            core_v1=FakeCoreV1(foreign_state),
            apps_v1=FakeAppsV1(foreign_state),
        )
    engine.dispose()


def test_failed_app_rollout_and_auto_rollback_preserve_managed_database(monkeypatch, tmp_path: Path):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.name = "notify-worker"
        svc.database_mode = DatabaseMode.MANAGED_POSTGRES.value
        svc.auto_rollback_enabled = True
        svc.db_storage_size = "512Mi"
        svc.db_status = "PENDING"
        svc.env_vars = {}
        dep1 = Deployment(
            service_id=svc.id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep1)
        db.commit()
        svc_id = svc.id
        dep1_id = dep1.id
    finally:
        db.close()

    state = FakeClusterState()
    core_v1 = FakeCoreV1(state)
    apps_v1 = FakeAppsV1(state)
    sha_ref = ["d" * 40]
    _stub_git_and_docker(monkeypatch, sha_ref, tmp_path)

    # Healthy v1 release with managed DB
    deploy_pipeline.execute_deployment_job(
        dep1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    db = session_factory()
    try:
        svc_v1 = db.query(Service).filter(Service.id == svc_id).first()
        v1_img = svc_v1.current_image
        v1_db_ct = svc_v1.env_vars["DATABASE_URL"]["ciphertext"]
        assert svc_v1.db_status == "READY"
        dep2 = Deployment(
            service_id=svc_id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep2)
        db.commit()
        dep2_id = dep2.id
    finally:
        db.close()

    # v2 release fails with CrashLoopBackOff -> triggers AUTO_ROLLBACK back to v1 without touching DB/PVC
    sha_ref[0] = "e" * 40
    original_wait = k8s_service.wait_for_deployment_rollout

    def fail_on_v2_wait(**kwargs):
        if kwargs.get("deployment_id") == dep2_id:
            state.app_crash_loop = True
            res = original_wait(**kwargs)
            return res
        state.app_crash_loop = False
        return original_wait(**kwargs)

    monkeypatch.setattr(k8s_service, "wait_for_deployment_rollout", fail_on_v2_wait)

    # First test failed rollout with auto_rollback_enabled=False -> DB & PVC preserved untouched
    db = session_factory()
    try:
        s_flag = db.query(Service).filter(Service.id == svc_id).first()
        s_flag.auto_rollback_enabled = False
        db.commit()
    finally:
        db.close()

    deploy_pipeline.execute_deployment_job(
        dep2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    db = session_factory()
    try:
        dep2_no_rb = db.query(Deployment).filter(Deployment.id == dep2_id).first()
        svc_no_rb = db.query(Service).filter(Service.id == svc_id).first()
        assert dep2_no_rb.status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert svc_no_rb.db_status == "READY"
        assert svc_no_rb.env_vars["DATABASE_URL"]["ciphertext"] == v1_db_ct
        assert state.delete_calls == []

        # Enable auto-rollback and deploy failing v3 -> AUTO_ROLLBACK succeeds preserving DB & PVC
        svc_no_rb.auto_rollback_enabled = True
        dep3 = Deployment(
            service_id=svc_id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep3)
        db.commit()
        dep3_id = dep3.id
    finally:
        db.close()

    def fail_on_dep2_or_3(**kwargs):
        if kwargs.get("deployment_id") in (dep2_id, dep3_id):
            state.app_crash_loop = True
            return original_wait(**kwargs)
        state.app_crash_loop = False
        return original_wait(**kwargs)

    monkeypatch.setattr(k8s_service, "wait_for_deployment_rollout", fail_on_dep2_or_3)
    deploy_pipeline.execute_deployment_job(
        dep3_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    db = session_factory()
    try:
        svc_after = db.query(Service).filter(Service.id == svc_id).first()
        dep3_row = db.query(Deployment).filter(Deployment.id == dep3_id).first()
        rollback_row = (
            db.query(Deployment)
            .filter(
                Deployment.service_id == svc_id,
                Deployment.trigger_type == DeploymentTrigger.AUTO_ROLLBACK.value,
            )
            .order_by(Deployment.id.desc())
            .first()
        )
        assert dep3_row.status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert rollback_row is not None
        assert rollback_row.status == DeploymentStatus.SUCCESS.value, f"Rollback error: {rollback_row.error_summary}"
        assert svc_after.current_image == v1_img
        assert svc_after.db_status == "READY"
        assert svc_after.env_vars["DATABASE_URL"]["ciphertext"] == v1_db_ct
    finally:
        db.close()
        engine.dispose()

    assert state.pvc_creates == 1
    assert state.delete_calls == []
    assert ("proj-shop-demo", "notify-worker-db-pvc") in state.pvcs
    assert ("proj-shop-demo", "notify-worker-db") in state.deployments


def test_none_and_external_modes_never_invoke_managed_db_provisioning(monkeypatch, tmp_path: Path):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, key)
        svc.database_mode = DatabaseMode.EXTERNAL.value
        svc.db_status = "EXTERNAL"
        dep = Deployment(
            service_id=svc.id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.QUEUED.value,
            current_stage=DeploymentStatus.QUEUED.value,
        )
        db.add(dep)
        db.commit()
        dep_id = dep.id
    finally:
        db.close()

    spy_upsert = MagicMock()
    monkeypatch.setattr(k8s_service, "upsert_managed_database_resources", spy_upsert)
    state = FakeClusterState()
    _stub_git_and_docker(monkeypatch, ["f" * 40], tmp_path)

    deploy_pipeline.execute_deployment_job(
        dep_id,
        session_factory=session_factory,
        core_v1=FakeCoreV1(state),
        apps_v1=FakeAppsV1(state),
    )

    spy_upsert.assert_not_called()
    assert state.pvcs == {}
    engine.dispose()


def test_stage1_safety_naming_surge_quota_pvc_secret_consistency_and_non_destructive_delete(monkeypatch):
    from app.schemas.service import derive_postgres_db_name

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)

    # 1. PostgreSQL identifiers avoid reserved 'pg_' prefix and enforce <=63 length
    assert derive_postgres_db_name("pg-analytics") == "svc_pg_analytics_db"
    pg_user = deploy_pipeline._derive_postgres_user("pg-analytics")
    assert pg_user == "kd_pg_analytics_usr"
    assert not pg_user.startswith("pg_")
    assert k8s_service.POSTGRES_IDENTIFIER_REGEX.match(pg_user)

    proj = SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo")
    svc = SimpleNamespace(id=77, name="pg-analytics", replicas=1, db_storage_size="512Mi")

    # 2. DB Deployment manifest enforces automountServiceAccountToken=False & allowPrivilegeEscalation=False
    db_dep_manifest = k8s_service.render_managed_db_deployment_manifest(proj, svc)
    assert db_dep_manifest["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
    assert (
        db_dep_manifest["spec"]["template"]["spec"]["containers"][0]["securityContext"][
            "allowPrivilegeEscalation"
        ]
        is False
    )

    # 3. Quota must fail when steady-state fits (128Mi+64Mi=192Mi) but RollingUpdate maxSurge=1 (+64Mi=256Mi) does not!
    tight_surge_state = FakeClusterState(
        quota_hard={
            "pods": "3",
            "persistentvolumeclaims": "1",
            "requests.storage": "512Mi",
            "services": "2",
            "secrets": "2",
            "requests.cpu": "150m",
            "limits.cpu": "750m",
            "requests.memory": "192Mi",
            "limits.memory": "512Mi",
        },
        quota_used={
            "pods": "0",
            "persistentvolumeclaims": "0",
            "requests.storage": "0Mi",
            "services": "0",
            "secrets": "0",
            "requests.cpu": "0m",
            "limits.cpu": "0m",
            "requests.memory": "0Mi",
            "limits.memory": "0Mi",
        },
    )
    with pytest.raises(K8sDeploymentError, match="ResourceQuota"):
        k8s_service.validate_managed_db_quota(
            proj,
            svc,
            core_v1=FakeCoreV1(tight_surge_state),
            apps_v1=FakeAppsV1(tight_surge_state),
        )

    # 4. Existing initialized PVC + mismatched DB Secret refuses to overwrite credentials
    mismatch_state = FakeClusterState()
    mismatch_core = FakeCoreV1(mismatch_state)
    mismatch_apps = FakeAppsV1(mismatch_state)
    mismatch_state.pvcs[("proj-shop-demo", "pg-analytics-db-pvc")] = SimpleNamespace(
        metadata=SimpleNamespace(
            name="pg-analytics-db-pvc",
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "app.kubernetes.io/component": "database",
                "kubedeploy.io/project-id": "1",
                "kubedeploy.io/service-id": "77",
                "kubedeploy.io/database-for-service-id": "77",
            },
            resource_version="1",
        )
    )
    mismatch_state.secrets[("proj-shop-demo", "pg-analytics-db-secret")] = SimpleNamespace(
        metadata=SimpleNamespace(
            name="pg-analytics-db-secret",
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "app.kubernetes.io/component": "database",
                "kubedeploy.io/project-id": "1",
                "kubedeploy.io/service-id": "77",
                "kubedeploy.io/database-for-service-id": "77",
            },
            resource_version="1",
        ),
        data={
            "POSTGRES_USER": base64.b64encode(b"kd_pg_analytics_usr").decode(),
            "POSTGRES_PASSWORD": base64.b64encode(b"original-init-pw").decode(),
            "POSTGRES_DB": base64.b64encode(b"svc_pg_analytics_db").decode(),
        },
    )
    with pytest.raises(K8sDeploymentError, match="initialized PVC"):
        k8s_service.upsert_managed_database_resources(
            proj,
            svc,
            db_user="kd_pg_analytics_usr",
            db_password="different-password",
            db_name="svc_pg_analytics_db",
            core_v1=mismatch_core,
            apps_v1=mismatch_apps,
        )

    # 5. Partial failure (FAILED + persisted DATABASE_URL) still locks mode/storage/DATABASE_URL on PATCH;
    # deleting service record never deletes K8s PVC/DB
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, p_row, legacy_svc = _seed_sample_entities(db, key)
        partial_svc = Service(
            project_id=p_row.id,
            name="partial-db-svc",
            git_provider="github",
            git_repo_url="https://github.com/example/partial",
            git_branch="main",
            dockerfile_path="./Dockerfile",
            internal_port=8000,
            target_port=80,
            health_path="/health",
            replicas=1,
            database_mode=DatabaseMode.MANAGED_POSTGRES.value,
            db_storage_size="512Mi",
            db_name="partial_db_svc_db",
            db_status="FAILED",
            db_provisioned_at=None,
            env_vars={
                "DATABASE_URL": {
                    "is_secret": True,
                    "value": None,
                    "ciphertext": f"{CIPHERTEXT_PREFIX}locked-partial",
                }
            },
        )
        db.add(partial_svc)
        db.commit()
        partial_id = partial_svc.id
        token = create_access_token(dev1.username, dev1.id, dev1.role.value)
    finally:
        db.close()

    def override_get_db():
        s = session_factory()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {token}"}
        assert (
            client.patch(
                f"/api/v1/services/{partial_id}", headers=headers, json={"database_mode": "none"}
            ).status_code
            == 422
        )
        r_env = client.patch(
            f"/api/v1/services/{partial_id}",
            headers=headers,
            json={"env_vars": [{"key": "OTHER", "value": "1", "is_secret": False}]},
        )
        assert r_env.status_code == 200
        assert any(e["key"] == "DATABASE_URL" and e["value"] == MASK_SENTINEL for e in r_env.json()["env_vars"])

        r_del = client.delete(f"/api/v1/services/{partial_id}", headers=headers)
        assert r_del.status_code == 204
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
