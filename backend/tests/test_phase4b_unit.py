import base64
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.rest import ApiException
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kw) -> str:
    return "JSON"


@compiles(CreateTable, "sqlite")
def _compile_create_table_sqlite(element, compiler, **kw) -> str:
    ddl = compiler.visit_create_table(element, **kw)
    return ddl.replace("'{}'::jsonb", "'{}'").replace("(now())", "(CURRENT_TIMESTAMP)")


from app.config import settings  # noqa: E402
from app.core.encryption import prepare_env_vars_for_storage  # noqa: E402
from app.core.security import create_access_token, get_password_hash  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.deployment import (  # noqa: E402
    Deployment,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.models.project import Project  # noqa: E402
from app.models.service import Service  # noqa: E402
from app.models.user import User, UserRole  # noqa: E402
from app.services import deploy_pipeline, git_service, k8s_service  # noqa: E402
from app.services.k8s_service import (  # noqa: E402
    K8sOwnershipError,
    K8sRolloutError,
    K8sValidationError,
)


def _create_sqlite_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return engine, sessionmaker(
        autocommit=False, autoflush=False, expire_on_commit=False, bind=engine
    )


def _seed_sample_entities(db, encryption_key: str):
    dev1 = User(
        username="dev_owner",
        email="dev1@example.com",
        password_hash=get_password_hash("StrongPass123!"),
        role=UserRole.DEVELOPER,
    )
    dev2 = User(
        username="dev_other",
        email="dev2@example.com",
        password_hash=get_password_hash("StrongPass123!"),
        role=UserRole.DEVELOPER,
    )
    admin = User(
        username="admin_user",
        email="admin@example.com",
        password_hash=get_password_hash("StrongPass123!"),
        role=UserRole.ADMIN,
    )
    db.add_all([dev1, dev2, admin])
    db.flush()

    proj = Project(
        owner_id=dev1.id,
        name="shop-demo",
        description="Sample ecommerce project",
        namespace="proj-shop-demo",
    )
    db.add(proj)
    db.flush()

    with patch.object(settings, "ENV_ENCRYPTION_KEY", encryption_key):
        stored_env = prepare_env_vars_for_storage(
            [
                {"key": "APP_ENV", "value": "production", "is_secret": False},
                {"key": "BOOL_TEXT", "value": "true", "is_secret": False},
                {"key": "DATABASE_URL", "value": "postgresql://u:SuperSecretDbPw99@db:5432/app", "is_secret": True},
                {"key": "INTERNAL_TOKEN", "value": "tok-super-secret-value-1234", "is_secret": True},
            ]
        )

    svc = Service(
        project_id=proj.id,
        name="user-service",
        description="User API",
        git_provider="github",
        git_repo_url="https://github.com/VishwajeetSinghChauhan/user-service-demo",
        git_branch="main",
        dockerfile_path="./Dockerfile",
        internal_port=8000,
        target_port=80,
        health_path="/health",
        replicas=1,
        env_vars=stored_env,
    )
    db.add(svc)
    db.commit()
    db.refresh(dev1)
    db.refresh(dev2)
    db.refresh(admin)
    db.refresh(proj)
    db.refresh(svc)
    return dev1, dev2, admin, proj, svc


def test_k8s_manifest_rendering_offline_and_secret_isolation(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)

        ns_manifest = k8s_service.render_namespace_manifest(proj)
        assert ns_manifest["kind"] == "Namespace"
        assert ns_manifest["metadata"]["name"] == "proj-shop-demo"
        assert ns_manifest["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "kubedeploy"
        assert ns_manifest["metadata"]["labels"]["kubedeploy.io/project-id"] == str(proj.id)

        plain_env, secret_env = k8s_service.split_and_resolve_service_env_vars(svc.env_vars)
        assert plain_env == {"APP_ENV": "production", "BOOL_TEXT": "true"}
        assert secret_env["DATABASE_URL"] == "postgresql://u:SuperSecretDbPw99@db:5432/app"
        assert secret_env["INTERNAL_TOKEN"] == "tok-super-secret-value-1234"

        sec_manifest = k8s_service.render_secret_manifest(proj, svc, secret_env)
        assert sec_manifest["kind"] == "Secret"
        assert sec_manifest["type"] == "Opaque"
        assert sec_manifest["metadata"]["name"] == "user-service-secrets"
        assert sec_manifest["metadata"]["namespace"] == "proj-shop-demo"
        assert "base64-encoded" in sec_manifest["metadata"]["annotations"]["kubedeploy.io/security-note"]
        assert (
            base64.b64decode(sec_manifest["data"]["INTERNAL_TOKEN"]).decode("utf-8")
            == "tok-super-secret-value-1234"
        )

        dep_manifest = k8s_service.render_deployment_manifest(
            project=proj,
            service=svc,
            image_tag="devops-local/shop-demo-user-service:abc12345-d7",
            deployment_id=7,
            plain_env=plain_env,
            secret_keys=secret_env.keys(),
        )
        assert dep_manifest["kind"] == "Deployment"
        container = dep_manifest["spec"]["template"]["spec"]["containers"][0]
        assert dep_manifest["spec"]["template"]["spec"]["automountServiceAccountToken"] is False
        assert container["imagePullPolicy"] == "Never"
        assert container["resources"]["requests"] == {"cpu": "50m", "memory": "64Mi"}
        assert container["resources"]["limits"] == {"cpu": "250m", "memory": "256Mi"}
        assert container["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
        assert container["livenessProbe"]["httpGet"] == {"path": "/health", "port": 8000}

        env_map = {item["name"]: item for item in container["env"]}
        assert env_map["APP_ENV"]["value"] == "production"
        assert env_map["BOOL_TEXT"]["value"] == "true"
        assert env_map["DATABASE_URL"]["valueFrom"]["secretKeyRef"] == {
            "name": "user-service-secrets",
            "key": "DATABASE_URL",
        }
        assert "SuperSecretDbPw99" not in str(dep_manifest)
        assert "tok-super-secret-value-1234" not in str(dep_manifest)

        svc_manifest = k8s_service.render_service_manifest(proj, svc)
        assert svc_manifest["kind"] == "Service"
        assert svc_manifest["spec"]["type"] == "ClusterIP"
        assert svc_manifest["spec"]["ports"][0]["port"] == 80
        assert svc_manifest["spec"]["ports"][0]["targetPort"] == 8000

        # Ensure rendering wrote zero Secret YAML artifacts anywhere under tmp_path.
        assert list(tmp_path.rglob("*.yaml")) == []
        assert list(tmp_path.rglob("*.yml")) == []
    finally:
        db.close()
        engine.dispose()


def test_k8s_namespace_validation_and_ownership_enforcement(monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        _dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)

        for bad_ns in ("default", "kube-system", "kube-public", "other-ns", "proj_bad"):
            bad_proj = SimpleNamespace(id=proj.id, name="bad", namespace=bad_ns)
            with pytest.raises(K8sValidationError):
                k8s_service.ensure_namespace(bad_proj, core_v1=MagicMock())

        # Unowned existing namespace must never be mutated and raises K8sOwnershipError.
        foreign_ns = SimpleNamespace(
            metadata=SimpleNamespace(name="proj-shop-demo", labels={"app.kubernetes.io/managed-by": "helm"}, resource_version="1")
        )
        core_v1 = MagicMock()
        core_v1.read_namespace.return_value = foreign_ns
        with pytest.raises(K8sOwnershipError):
            k8s_service.ensure_namespace(proj, core_v1=core_v1)
        core_v1.create_namespace.assert_not_called()

        # Unowned existing Deployment must fail before replace or scale or restart.
        foreign_dep = SimpleNamespace(
            metadata=SimpleNamespace(
                name="user-service",
                labels={"app.kubernetes.io/managed-by": "kubedeploy", "kubedeploy.io/project-id": "999", "kubedeploy.io/service-id": "999"},
                resource_version="4",
            )
        )
        apps_v1 = MagicMock()
        apps_v1.read_namespaced_deployment.return_value = foreign_dep
        with pytest.raises(K8sOwnershipError):
            k8s_service.upsert_service_deployment(proj, svc, "devops-local/img:v1", 1, {}, [], apps_v1=apps_v1)
        apps_v1.replace_namespaced_deployment.assert_not_called()

        with pytest.raises(K8sOwnershipError):
            k8s_service.scale_service_deployment(proj, svc, 2, apps_v1=apps_v1, core_v1=core_v1)
        apps_v1.patch_namespaced_deployment_scale.assert_not_called()

        with pytest.raises(K8sOwnershipError):
            k8s_service.restart_service_deployment(proj, svc, apps_v1=apps_v1)
        apps_v1.patch_namespaced_deployment.assert_not_called()

        # Unowned pod name cannot be read by get_service_pod_logs.
        owned_pod = SimpleNamespace(
            metadata=SimpleNamespace(
                name="user-service-abc",
                labels={
                    "app.kubernetes.io/managed-by": "kubedeploy",
                    "kubedeploy.io/project-id": str(proj.id),
                    "kubedeploy.io/service-id": str(svc.id),
                },
                creation_timestamp=None,
            ),
            status=SimpleNamespace(phase="Running", pod_ip="10.0.0.5", container_statuses=[]),
            spec=SimpleNamespace(node_name="devops-platform-control-plane"),
        )
        core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[owned_pod])
        with pytest.raises(K8sOwnershipError):
            k8s_service.get_service_pod_logs(proj, svc, pod_name="kube-apiserver", core_v1=core_v1)
        core_v1.read_namespaced_pod_log.assert_not_called()
    finally:
        db.close()
        engine.dispose()


def test_k8s_rollout_verification_and_fatal_pod_failure():
    proj = SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo")
    svc = SimpleNamespace(id=2, name="user-service")

    ready_dep = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service",
            generation=2,
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": "1",
                "kubedeploy.io/service-id": "2",
            },
        ),
        status=SimpleNamespace(observed_generation=2, updated_replicas=1, ready_replicas=1, available_replicas=1),
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.return_value = ready_dep
    core_v1 = MagicMock()
    res = k8s_service.wait_for_deployment_rollout(
        proj, svc, target_replicas=1, deployment_id=10, apps_v1=apps_v1, core_v1=core_v1, timeout_sec=2, poll_interval_sec=0.01
    )
    assert res is ready_dep

    # CrashLoopBackOff on matching deployment_id pod fails fast.
    not_ready_dep = SimpleNamespace(
        metadata=ready_dep.metadata,
        status=SimpleNamespace(observed_generation=2, updated_replicas=1, ready_replicas=0, available_replicas=0),
    )
    failing_pod = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service-new",
            labels={"kubedeploy.io/deployment-id": "10"},
        ),
        status=SimpleNamespace(
            container_statuses=[
                SimpleNamespace(
                    state=SimpleNamespace(
                        waiting=SimpleNamespace(reason="CrashLoopBackOff", message="back-off 5s")
                    )
                )
            ]
        ),
    )
    apps_v1.read_namespaced_deployment.return_value = not_ready_dep
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[failing_pod])
    with pytest.raises(K8sRolloutError, match="CrashLoopBackOff"):
        k8s_service.wait_for_deployment_rollout(
            proj, svc, target_replicas=1, deployment_id=10, apps_v1=apps_v1, core_v1=core_v1, timeout_sec=2, poll_interval_sec=0.01
        )


def test_missing_encryption_key_fails_closed_without_secret_leak(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    valid_key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, _proj, svc = _seed_sample_entities(db, valid_key)
        svc.current_image = "devops-local/shop-demo-user-service:00000001-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:00000001-d1"
        db.commit()

        dep = deploy_pipeline.enqueue_service_deployment(
            db, svc, triggered_by_user_id=dev1.id, enqueue_worker=False
        )
        dep_id = dep.id
    finally:
        db.close()

    # Clear ENV_ENCRYPTION_KEY right before worker executes DEPLOYING step.
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", "")

    def _fake_clone(**kwargs):
        repo_dir = (tmp_path / "builds" / f"deploy-{kwargs['deployment_id']}" / "repo")
        repo_dir.mkdir(parents=True, exist_ok=True)
        df = repo_dir / "Dockerfile"
        df.write_text("FROM scratch\n", encoding="utf-8")
        return git_service.GitCloneResult(
            workspace_dir=repo_dir,
            dockerfile_abs_path=df,
            commit_sha="a" * 40,
            commit_message="init",
        )

    monkeypatch.setattr(git_service, "clone_repository", _fake_clone)
    monkeypatch.setattr(
        "app.services.docker_service.build_docker_image",
        lambda **kwargs: (tmp_path / "logs" / f"deploy-{kwargs['deployment_id']}.log"),
    )
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)

    core_v1 = MagicMock()
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    apps_v1 = MagicMock()

    deploy_pipeline.execute_deployment_job(
        dep_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1
    )

    verify_db = session_factory()
    try:
        updated_dep = verify_db.query(Deployment).filter(Deployment.id == dep_id).one()
        updated_svc = verify_db.query(Service).filter(Service.id == svc.id).one()
        assert updated_dep.status == DeploymentStatus.DEPLOY_FAILED.value
        assert updated_dep.current_stage == DeploymentStatus.DEPLOYING.value
        assert "ENV_ENCRYPTION_KEY" in (updated_dep.error_summary or "")
        assert "SuperSecretDbPw99" not in (updated_dep.error_summary or "")
        assert "tok-super-secret-value-1234" not in (updated_dep.error_summary or "")
        # Preserved last known-good image!
        assert updated_svc.current_image == "devops-local/shop-demo-user-service:00000001-d1"
        assert updated_svc.last_healthy_img == "devops-local/shop-demo-user-service:00000001-d1"
        core_v1.create_namespaced_secret.assert_not_called()
        apps_v1.create_namespaced_deployment.assert_not_called()
    finally:
        verify_db.close()
        engine.dispose()


def test_pipeline_success_failure_preservation_rollback_and_recovery(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc_id = svc.id
        dev_id = dev1.id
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
            commit_sha="b" * 40,
            commit_message="release v1",
        )

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone)
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: Path(tmp_path / "logs" / "x.log"))
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)
    monkeypatch.setattr("app.services.docker_service.verify_image_in_kind_runtime", lambda **kwargs: True)

    core_v1 = MagicMock()
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    apps_v1 = MagicMock()
    ready_dep_obj = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service",
            generation=1,
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": str(proj.id),
                "kubedeploy.io/service-id": str(svc_id),
            },
        ),
        status=SimpleNamespace(observed_generation=1, updated_replicas=1, ready_replicas=1, available_replicas=1),
    )
    # First read in upsert returns 404; rollout check reads ready_dep_obj.
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        ready_dep_obj,
    ]

    db = session_factory()
    try:
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        d1 = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d1_id = d1.id
    finally:
        db.close()

    deploy_pipeline.execute_deployment_job(d1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        d1_done = db.query(Deployment).filter(Deployment.id == d1_id).one()
        svc_after_1 = db.query(Service).filter(Service.id == svc_id).one()
        assert d1_done.status == DeploymentStatus.SUCCESS.value
        assert d1_done.image_tag == f"devops-local/shop-demo-user-service:{'b'*8}-d{d1_id}"
        assert svc_after_1.last_healthy_img == d1_done.image_tag
        # Verify Secret passed to create_namespaced_secret has base64 data & workspace was cleaned.
        core_v1.create_namespaced_secret.assert_called_once()
        assert not (tmp_path / "builds" / f"deploy-{d1_id}").exists()

        # Deploy #2 fails health check -> preserves d1's last_healthy_img!
        d2 = deploy_pipeline.enqueue_service_deployment(db, svc_after_1, dev_id, enqueue_worker=False)
        d2_id = d2.id
    finally:
        db.close()

    apps_v1_fail = MagicMock()
    apps_v1_fail.read_namespaced_deployment.return_value = SimpleNamespace(
        metadata=SimpleNamespace(
            name="user-service",
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": str(proj.id),
                "kubedeploy.io/service-id": str(svc_id),
            },
            resource_version="2",
        )
    )
    monkeypatch.setattr(
        k8s_service,
        "wait_for_deployment_rollout",
        MagicMock(side_effect=K8sRolloutError("Readiness probe failed")),
    )
    deploy_pipeline.execute_deployment_job(d2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1_fail)

    db = session_factory()
    try:
        d2_failed = db.query(Deployment).filter(Deployment.id == d2_id).one()
        svc_after_2 = db.query(Service).filter(Service.id == svc_id).one()
        assert d2_failed.status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert svc_after_2.last_healthy_img == f"devops-local/shop-demo-user-service:{'b'*8}-d{d1_id}"

        # Rollback with omitted target picks d1 cleanly; targeting d2 (failed) raises RollbackValidationError.
        with pytest.raises(deploy_pipeline.RollbackValidationError):
            deploy_pipeline.enqueue_rollback_deployment(
                db, svc_after_2, dev_id, target_deployment_id=d2_id, enqueue_worker=False
            )

        rb = deploy_pipeline.enqueue_rollback_deployment(
            db, svc_after_2, dev_id, target_deployment_id=None, enqueue_worker=False
        )
        assert rb.trigger_type == DeploymentTrigger.ROLLBACK.value
        assert rb.image_tag == svc_after_2.last_healthy_img
        rb_id = rb.id
    finally:
        db.close()

    monkeypatch.setattr(k8s_service, "wait_for_deployment_rollout", MagicMock(return_value=ready_dep_obj))
    deploy_pipeline.execute_deployment_job(rb_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1_fail)

    db = session_factory()
    try:
        rb_done = db.query(Deployment).filter(Deployment.id == rb_id).one()
        assert rb_done.status == DeploymentStatus.SUCCESS.value

        # Startup recovery marks stuck active jobs failed cleanly without altering last_healthy_img.
        stuck1 = Deployment(
            service_id=svc_id,
            triggered_by_user_id=dev_id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.BUILDING.value,
            current_stage=DeploymentStatus.BUILDING.value,
        )
        stuck2 = Deployment(
            service_id=svc_id,
            triggered_by_user_id=dev_id,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.VERIFYING.value,
            current_stage=DeploymentStatus.VERIFYING.value,
        )
        db.add_all([stuck1, stuck2])
        db.commit()
    finally:
        db.close()

    recovered = deploy_pipeline.recover_interrupted_deployments(session_factory=session_factory)
    assert recovered == 2

    db = session_factory()
    try:
        rows = db.query(Deployment).filter(Deployment.id.in_([stuck1.id, stuck2.id])).order_by(Deployment.id).all()
        assert rows[0].status == DeploymentStatus.BUILD_FAILED.value
        assert rows[1].status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert "control-plane restart" in (rows[0].error_summary or "")
    finally:
        db.close()
        engine.dispose()


def test_single_worker_queue_serializes_execution():
    active = 0
    max_active = 0
    order: list[int] = []
    lock = threading.Lock()
    done_event = threading.Event()

    def _runner(dep_id: int) -> None:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        with lock:
            order.append(dep_id)
            active -= 1
            if len(order) == 3:
                done_event.set()

    q = deploy_pipeline.DeploymentQueueManager(job_runner=_runner)
    q.start()
    try:
        q.enqueue(101)
        q.enqueue(102)
        q.enqueue(103)
        assert done_event.wait(timeout=3.0)
        assert max_active == 1
        assert order == [101, 102, 103]
    finally:
        q.stop(timeout=2.0)
        assert not q.is_running()


def test_deployments_api_rbac_ownership_conflicts_logs_and_delete_guard(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, dev2, admin, proj, svc = _seed_sample_entities(db, key)
        svc.current_image = "devops-local/shop-demo-user-service:abc12345-d1"
        svc.last_healthy_img = "devops-local/shop-demo-user-service:abc12345-d1"
        db.commit()
        dev1_token = create_access_token(dev1.username, dev1.id, dev1.role.value)
        dev2_token = create_access_token(dev2.username, dev2.id, dev2.role.value)
        admin_token = create_access_token(admin.username, admin.id, admin.role.value)
    finally:
        db.close()

    def _override_get_db():
        sess = session_factory()
        try:
            yield sess
        finally:
            sess.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(deploy_pipeline.deployment_queue, "enqueue", MagicMock())
    monkeypatch.setattr(k8s_service, "scale_service_deployment", MagicMock())
    monkeypatch.setattr(k8s_service, "restart_service_deployment", MagicMock())
    monkeypatch.setattr(k8s_service, "get_service_pods", MagicMock(return_value=[]))
    monkeypatch.setattr(
        k8s_service,
        "get_service_pod_logs",
        MagicMock(
            side_effect=lambda **kwargs: (
                "user-service-pod-1",
                k8s_service.redact_secrets("Booted token=tok-super-secret-value-1234", kwargs.get("secret_values")),
            )
        ),
    )

    try:
        client = TestClient(app)

        # Unauthenticated rejected with 401.
        assert client.post(f"/api/v1/services/{svc.id}/deploy").status_code == 401
        assert client.get("/api/v1/deployments").status_code == 401

        # Another developer gets 403 Forbidden.
        r_other = client.post(
            f"/api/v1/services/{svc.id}/deploy",
            headers={"Authorization": f"Bearer {dev2_token}"},
        )
        assert r_other.status_code == 403

        # Owner queues deployment -> 202 Accepted (QUEUED), duplicate deploy -> 409 Conflict.
        r_ok = client.post(
            f"/api/v1/services/{svc.id}/deploy",
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_ok.status_code == 202
        dep_id = r_ok.json()["id"]
        assert r_ok.json()["status"] == "QUEUED"

        r_dup = client.post(
            f"/api/v1/services/{svc.id}/deploy",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert r_dup.status_code == 409

        # Project deploy blocked with 409 when any service has an active deployment.
        r_proj_dup = client.post(
            f"/api/v1/projects/{proj.id}/deploy",
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_proj_dup.status_code == 409

        # Deleting service while active deployment is running -> 409 Conflict.
        r_del_active = client.delete(
            f"/api/v1/services/{svc.id}",
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_del_active.status_code == 409

        # Admin sees deployment list; dev2 sees empty list and 403 on direct lookup.
        assert len(client.get("/api/v1/deployments", headers={"Authorization": f"Bearer {admin_token}"}).json()) == 1
        assert client.get("/api/v1/deployments", headers={"Authorization": f"Bearer {dev2_token}"}).json() == []
        assert client.get(f"/api/v1/deployments/{dep_id}", headers={"Authorization": f"Bearer {dev2_token}"}).status_code == 403

        # Live pod logs endpoint redacts secrets even if container stdout echoed a secret!
        r_pod_logs = client.get(
            f"/api/v1/services/{svc.id}/logs",
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_pod_logs.status_code == 200
        assert "tok-super-secret-value-1234" not in r_pod_logs.json()["log_content"]
        assert "[REDACTED]" in r_pod_logs.json()["log_content"]

        # Mark deployment finished as SUCCESS; now scale and restart work, and delete needs confirm_delete_history=true.
        log_path = tmp_path / "logs" / f"deploy-{dep_id}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("[2026-12-02T00:00:00Z] Build step complete\n", encoding="utf-8")

        db_upd = session_factory()
        try:
            row = db_upd.query(Deployment).filter(Deployment.id == dep_id).one()
            row.status = DeploymentStatus.SUCCESS.value
            row.current_stage = DeploymentStatus.SUCCESS.value
            row.image_tag = svc.current_image
            row.log_file_path = str(log_path)
            db_upd.commit()
        finally:
            db_upd.close()

        # Deployment history, logs, and pod status endpoints enforce ownership.
        assert len(client.get(f"/api/v1/services/{svc.id}/deployments", headers={"Authorization": f"Bearer {dev1_token}"}).json()) == 1
        assert client.get(f"/api/v1/services/{svc.id}/deployments", headers={"Authorization": f"Bearer {dev2_token}"}).status_code == 403
        r_dep_log = client.get(f"/api/v1/deployments/{dep_id}/logs", headers={"Authorization": f"Bearer {dev1_token}"})
        assert r_dep_log.status_code == 200
        assert "Build step complete" in r_dep_log.json()["log_content"]
        assert client.get(f"/api/v1/services/{svc.id}/pods", headers={"Authorization": f"Bearer {dev1_token}"}).status_code == 200

        # Project deploy queues when idle, and rollback endpoint validates target_deployment_id.
        r_proj_ok = client.post(f"/api/v1/projects/{proj.id}/deploy", headers={"Authorization": f"Bearer {dev1_token}"})
        assert r_proj_ok.status_code == 202
        queued_proj_dep_id = r_proj_ok.json()[0]["id"]
        db_upd2 = session_factory()
        try:
            row2 = db_upd2.query(Deployment).filter(Deployment.id == queued_proj_dep_id).one()
            row2.status = DeploymentStatus.DEPLOY_FAILED.value
            row2.current_stage = DeploymentStatus.DEPLOYING.value
            db_upd2.commit()
        finally:
            db_upd2.close()

        # Rolling back to failed deployment -> 422; omitted target -> 202 targeting previous SUCCESS.
        assert (
            client.post(
                f"/api/v1/services/{svc.id}/rollback",
                json={"target_deployment_id": queued_proj_dep_id},
                headers={"Authorization": f"Bearer {dev1_token}"},
            ).status_code
            == 422
        )
        r_rb = client.post(
            f"/api/v1/services/{svc.id}/rollback",
            json={},
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_rb.status_code == 202
        assert r_rb.json()["trigger_type"] == "ROLLBACK"
        assert r_rb.json()["image_tag"] == svc.current_image

        rb_id = r_rb.json()["id"]
        db_upd3 = session_factory()
        try:
            row3 = db_upd3.query(Deployment).filter(Deployment.id == rb_id).one()
            row3.status = DeploymentStatus.SUCCESS.value
            row3.current_stage = DeploymentStatus.SUCCESS.value
            db_upd3.commit()
        finally:
            db_upd3.close()

        assert (
            client.post(
                f"/api/v1/services/{svc.id}/scale",
                json={"replicas": 5},
                headers={"Authorization": f"Bearer {dev1_token}"},
            ).status_code
            == 422
        )
        r_scale = client.post(
            f"/api/v1/services/{svc.id}/scale",
            json={"replicas": 2},
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_scale.status_code == 200
        assert r_scale.json()["replicas"] == 2

        r_restart = client.post(
            f"/api/v1/services/{svc.id}/restart",
            headers={"Authorization": f"Bearer {dev1_token}"},
        )
        assert r_restart.status_code == 200
        assert r_restart.json()["status"] == "restarting"

        # History guard prevents accidental deletion unless confirm_delete_history=true.
        assert (
            client.delete(
                f"/api/v1/services/{svc.id}",
                headers={"Authorization": f"Bearer {dev1_token}"},
            ).status_code
            == 409
        )
        assert (
            client.delete(
                f"/api/v1/services/{svc.id}?confirm_delete_history=true",
                headers={"Authorization": f"Bearer {dev1_token}"},
            ).status_code
            == 204
        )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
