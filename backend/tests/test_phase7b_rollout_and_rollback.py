"""Phase 7B automated tests for rollout hardening and automatic rollback safety."""

from __future__ import annotations

import base64
import sys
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
from app.core.encryption import CIPHERTEXT_PREFIX, decrypt_env_value, prepare_env_vars_for_storage  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.database import get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models.deployment import (  # noqa: E402
    Deployment,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.models.service import Service  # noqa: E402
from app.services import deploy_pipeline, docker_service, git_service, k8s_service  # noqa: E402
from app.services.docker_service import DockerBuildError, KindLoadError  # noqa: E402
from app.services.k8s_service import K8sDeploymentError, K8sRolloutError  # noqa: E402
from tests.test_phase4b_unit import (  # noqa: E402
    _create_sqlite_session_factory,
    _seed_sample_entities,
)


def _mock_clone_factory(tmp_path: Path, commit_sha: str, commit_msg: str = "release commit"):
    def _mock_clone(**kwargs):
        repo_dir = tmp_path / "builds" / f"deploy-{kwargs['deployment_id']}" / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        df = repo_dir / "Dockerfile"
        df.write_text("FROM scratch\n", encoding="utf-8")
        return git_service.GitCloneResult(
            workspace_dir=repo_dir,
            dockerfile_abs_path=df,
            commit_sha=commit_sha,
            commit_message=commit_msg,
        )

    return _mock_clone


def _make_ready_dep(
    proj_id: int,
    svc_id: int,
    svc_name: str,
    dep_id: int,
    image_tag: str,
    replicas: int = 1,
    generation: int = 1,
):
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=svc_name,
            generation=generation,
            resource_version=str(generation + 10),
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": str(proj_id),
                "kubedeploy.io/service-id": str(svc_id),
            },
            annotations={"kubedeploy.io/deployment-id": str(dep_id)},
        ),
        spec=SimpleNamespace(
            replicas=replicas,
            template=SimpleNamespace(
                spec=SimpleNamespace(containers=[SimpleNamespace(image=image_tag)])
            ),
        ),
        status=SimpleNamespace(
            observed_generation=generation,
            updated_replicas=replicas,
            ready_replicas=replicas,
            available_replicas=replicas,
            conditions=[],
        ),
    )


def _make_pod(
    name: str,
    proj_id: int,
    svc_id: int,
    dep_id: int,
    image_tag: str,
    ready: bool = True,
    phase: str = "Running",
    waiting_reason: str | None = None,
    started: bool = True,
):
    waiting = (
        SimpleNamespace(reason=waiting_reason, message=f"{waiting_reason} detail")
        if waiting_reason
        else None
    )
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=name,
            labels={
                "app.kubernetes.io/managed-by": "kubedeploy",
                "kubedeploy.io/project-id": str(proj_id),
                "kubedeploy.io/service-id": str(svc_id),
                "kubedeploy.io/deployment-id": str(dep_id),
            },
        ),
        spec=SimpleNamespace(containers=[SimpleNamespace(image=image_tag)]),
        status=SimpleNamespace(
            phase=phase,
            container_statuses=[
                SimpleNamespace(
                    ready=ready,
                    started=started,
                    image=image_tag,
                    state=SimpleNamespace(
                        waiting=waiting,
                        running=(SimpleNamespace(started_at="2026-12-06T00:00:00Z") if phase == "Running" and not waiting else None),
                    ),
                )
            ],
        ),
    )


def test_deployment_template_explicit_rolling_update_and_preservations():
    proj = SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo")
    svc = SimpleNamespace(
        id=2,
        name="orders-svc",
        replicas=2,
        internal_port=8000,
        target_port=80,
        health_path="/health",
    )
    manifest = k8s_service.render_deployment_manifest(
        project=proj,
        service=svc,
        image_tag="devops-local/shop-demo-orders-svc:aaaaaaaa-d1",
        deployment_id=1,
        plain_env={"APP_ENV": "prod"},
        secret_keys=["SECRET_KEY"],
    )
    spec = manifest["spec"]
    assert spec["replicas"] == 2
    assert spec["revisionHistoryLimit"] == 5
    assert spec["progressDeadlineSeconds"] == max(30, int(settings.K8S_ROLLOUT_TIMEOUT_SEC))
    assert spec["strategy"] == {
        "type": "RollingUpdate",
        "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
    }
    container = spec["template"]["spec"]["containers"][0]
    assert container["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
    assert container["livenessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
    assert container["securityContext"]["runAsNonRoot"] is True
    assert container["resources"]["limits"] == {"cpu": "250m", "memory": "256Mi"}


def test_wait_for_rollout_rejects_old_pods_until_target_pod_ready_and_progress_deadline():
    proj = SimpleNamespace(id=1, name="shop-demo", namespace="proj-shop-demo")
    svc = SimpleNamespace(id=2, name="user-service")
    new_img = "devops-local/shop-demo-user-service:bbbbbbbb-d12"
    old_img = "devops-local/shop-demo-user-service:aaaaaaaa-d11"

    ready_dep = _make_ready_dep(1, 2, "user-service", dep_id=12, image_tag=new_img, replicas=1)
    old_pod = _make_pod("user-service-old", 1, 2, dep_id=11, image_tag=old_img, ready=True)
    new_pod_unready = _make_pod("user-service-new", 1, 2, dep_id=12, image_tag=new_img, ready=False)
    new_pod_ready = _make_pod("user-service-new", 1, 2, dep_id=12, image_tag=new_img, ready=True)

    # First poll has ONLY old ReplicaSet pod Ready -> must NOT pass! Second poll has new pod Ready -> passes.
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.return_value = ready_dep
    core_v1 = MagicMock()
    core_v1.list_namespaced_pod.side_effect = [
        SimpleNamespace(items=[old_pod]),
        SimpleNamespace(items=[old_pod, new_pod_unready]),
        SimpleNamespace(items=[new_pod_ready]),
    ]

    dep = k8s_service.wait_for_deployment_rollout(
        proj,
        svc,
        target_replicas=1,
        deployment_id=12,
        expected_image=new_img,
        apps_v1=apps_v1,
        core_v1=core_v1,
        timeout_sec=3,
        poll_interval_sec=0.01,
    )
    assert dep is ready_dep
    assert core_v1.list_namespaced_pod.call_count == 3

    # Old-only pods hitting timeout must fail rather than passing as ready.
    core_old_only = MagicMock()
    core_old_only.list_namespaced_pod.return_value = SimpleNamespace(items=[old_pod])
    with pytest.raises(K8sDeploymentError, match="timed out"):
        k8s_service.wait_for_deployment_rollout(
            proj,
            svc,
            target_replicas=1,
            deployment_id=12,
            expected_image=new_img,
            apps_v1=apps_v1,
            core_v1=core_old_only,
            timeout_sec=0,
            poll_interval_sec=0.01,
        )

    # ProgressDeadlineExceeded condition fails fast with K8sDeploymentError (unstarted) / K8sRolloutError (started).
    deadline_dep = SimpleNamespace(
        metadata=ready_dep.metadata,
        spec=ready_dep.spec,
        status=SimpleNamespace(
            observed_generation=1,
            updated_replicas=0,
            ready_replicas=0,
            available_replicas=0,
            conditions=[
                SimpleNamespace(
                    type="Progressing",
                    status="False",
                    reason="ProgressDeadlineExceeded",
                    message='ReplicaSet "user-service-xyz" has timed out progressing.',
                )
            ],
        ),
    )
    apps_deadline = MagicMock()
    apps_deadline.read_namespaced_deployment.return_value = deadline_dep
    core_deadline = MagicMock()
    core_deadline.list_namespaced_pod.return_value = SimpleNamespace(items=[])
    with pytest.raises(K8sDeploymentError, match="ProgressDeadlineExceeded"):
        k8s_service.wait_for_deployment_rollout(
            proj,
            svc,
            target_replicas=1,
            deployment_id=12,
            expected_image=new_img,
            apps_v1=apps_deadline,
            core_v1=core_deadline,
            timeout_sec=10,
            poll_interval_sec=0.01,
        )


def test_build_failure_before_k8s_mutation_skips_auto_rollback_and_records_failed_sha(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc_id, dev_id, proj_id = svc.id, dev1.id, proj.id
        d1 = deploy_pipeline.enqueue_service_deployment(db, svc, dev_id, enqueue_worker=False)
        d1_id = d1.id
    finally:
        db.close()

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "1" * 40, "v1"))
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b1.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)

    img1 = f"devops-local/shop-demo-user-service:{'1' * 8}-d{d1_id}"
    captured_secret_data: list[dict[str, str]] = []
    core_v1 = MagicMock()
    core_v1.create_namespaced_secret.side_effect = lambda **kw: captured_secret_data.append(
        dict(kw["body"].get("data") or {})
    )
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-1", proj_id, svc_id, d1_id, img1)]
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        _make_ready_dep(proj_id, svc_id, "user-service", d1_id, img1),
    ]
    deploy_pipeline.execute_deployment_job(d1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    # Now fail during Docker build AND Kind load on d2 -> NO auto-rollback triggered!
    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "2" * 40, "bad build"))
    monkeypatch.setattr(
        "app.services.docker_service.build_docker_image",
        MagicMock(side_effect=DockerBuildError("Dockerfile syntax failure")),
    )
    db = session_factory()
    try:
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        d2 = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d2_id = d2.id
    finally:
        db.close()

    deploy_pipeline.execute_deployment_job(d2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        svc_after = db.query(Service).filter(Service.id == svc_id).one()
        assert len(deps) == 2  # No AUTO_ROLLBACK created!
        assert deps[1].status == DeploymentStatus.BUILD_FAILED.value
        assert svc_after.current_image == img1
        assert svc_after.last_healthy_img == img1
        assert svc_after.last_failed_commit_sha == "2" * 40
    finally:
        db.close()
        engine.dispose()


def test_first_deployment_failure_and_disabled_auto_rollback_and_missing_kind_image(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        assert svc.auto_rollback_enabled is False
        assert svc.auto_deploy_enabled is False
        svc.auto_rollback_enabled = True
        db.commit()
        svc_id, dev_id, proj_id = svc.id, dev1.id, proj.id
        d_first = deploy_pipeline.enqueue_service_deployment(db, svc, dev_id, enqueue_worker=False)
        d_first_id = d_first.id
    finally:
        db.close()

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "a" * 40, "first"))
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)

    img_first = f"devops-local/shop-demo-user-service:{'a' * 8}-d{d_first_id}"
    captured_secret_data: list[dict[str, str]] = []
    core_v1 = MagicMock()
    core_v1.create_namespaced_secret.side_effect = lambda **kw: captured_secret_data.append(
        dict(kw["body"].get("data") or {})
    )
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-bad", proj_id, svc_id, d_first_id, img_first, ready=False, waiting_reason="CrashLoopBackOff")]
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        _make_ready_dep(proj_id, svc_id, "user-service", d_first_id, img_first),
    ]
    # 1. First deployment failure without any previous verified release -> no rollback!
    deploy_pipeline.execute_deployment_job(d_first_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        assert len(deps) == 1
        assert deps[0].status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert svc_obj.current_image is None
        assert svc_obj.last_healthy_img is None

        # 2. Deploy a valid baseline d_good, then disable auto_rollback_enabled and fail d_disabled -> no rollback!
        d_good = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d_good_id = d_good.id
    finally:
        db.close()

    img_good = f"devops-local/shop-demo-user-service:{'b' * 8}-d{d_good_id}"
    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "b" * 40, "good"))
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-good", proj_id, svc_id, d_good_id, img_good)]
    )
    apps_v1.read_namespaced_deployment.side_effect = None
    apps_v1.read_namespaced_deployment.return_value = _make_ready_dep(proj_id, svc_id, "user-service", d_good_id, img_good)
    deploy_pipeline.execute_deployment_job(d_good_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        svc_obj.auto_rollback_enabled = False
        db.commit()
        d_dis = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d_dis_id = d_dis.id
    finally:
        db.close()

    img_dis = f"devops-local/shop-demo-user-service:{'c' * 8}-d{d_dis_id}"
    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "c" * 40, "bad disabled"))
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-dis", proj_id, svc_id, d_dis_id, img_dis, ready=False, waiting_reason="CrashLoopBackOff")]
    )
    apps_v1.read_namespaced_deployment.return_value = _make_ready_dep(proj_id, svc_id, "user-service", d_dis_id, img_dis)
    deploy_pipeline.execute_deployment_job(d_dis_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        assert len(deps) == 3  # d_first, d_good, d_dis (no AUTO_ROLLBACK)
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        svc_obj.auto_rollback_enabled = True
        db.commit()
        d_miss = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d_miss_id = d_miss.id
    finally:
        db.close()

    # 3. Missing previous image in kind runtime -> AUTO_ROLLBACK aborts cleanly BEFORE mutating K8s!
    img_miss = f"devops-local/shop-demo-user-service:{'d' * 8}-d{d_miss_id}"
    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "d" * 40, "missing prev"))
    monkeypatch.setattr(
        "app.services.docker_service.verify_image_in_kind_runtime",
        MagicMock(side_effect=KindLoadError("Image missing in kind containerd")),
    )
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-miss", proj_id, svc_id, d_miss_id, img_miss, ready=False, waiting_reason="CrashLoopBackOff")]
    )
    apps_v1.read_namespaced_deployment.return_value = _make_ready_dep(proj_id, svc_id, "user-service", d_miss_id, img_miss)
    apps_v1.replace_namespaced_deployment.reset_mock()

    deploy_pipeline.execute_deployment_job(d_miss_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        assert len(deps) == 5
        rb_missing = deps[-1]
        assert rb_missing.trigger_type == DeploymentTrigger.AUTO_ROLLBACK.value
        assert rb_missing.rollback_of_deployment_id == d_miss_id
        assert rb_missing.status == DeploymentStatus.DEPLOY_FAILED.value
        assert "missing" in (rb_missing.error_summary or "").lower()
        # Only d_miss replaced the deployment; aborted AUTO_ROLLBACK did NOT push missing image to K8s!
        assert apps_v1.replace_namespaced_deployment.call_count == 1
    finally:
        db.close()
        engine.dispose()


def test_legacy_null_or_incomplete_snapshot_blocks_auto_rollback_until_verified_post_migration_release(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        assert svc.auto_rollback_enabled is False
        svc.auto_rollback_enabled = True
        legacy_img = "devops-local/shop-demo-user-service:00001111-d1"
        svc.current_image = legacy_img
        svc.last_healthy_img = legacy_img
        db.flush()

        # Pre-migration legacy SUCCESS deployment has NULL workload_snapshot.
        d_legacy = Deployment(
            service_id=svc.id,
            triggered_by_user_id=dev1.id,
            commit_sha="0" * 40,
            commit_message="legacy pre-0005 release",
            image_tag=legacy_img,
            trigger_type=DeploymentTrigger.MANUAL.value,
            status=DeploymentStatus.SUCCESS.value,
            current_stage=DeploymentStatus.SUCCESS.value,
            workload_snapshot=None,
        )
        db.add(d_legacy)
        db.commit()
        svc_id, dev_id, proj_id, d_legacy_id = svc.id, dev1.id, proj.id, d_legacy.id
        d_fail = deploy_pipeline.enqueue_service_deployment(db, svc, dev_id, enqueue_worker=False)
        d_fail_id = d_fail.id
    finally:
        db.close()

    # Validate snapshot validator rejects plaintext secrets and incomplete dicts.
    assert not deploy_pipeline._is_valid_workload_snapshot(None)
    assert not deploy_pipeline._is_valid_workload_snapshot({"image_tag": legacy_img})
    bad_plain_snap = deploy_pipeline._build_workload_snapshot(
        SimpleNamespace(id=proj_id, name="shop-demo", namespace="proj-shop-demo"),
        SimpleNamespace(id=svc_id, name="user-service", replicas=1, internal_port=8000, target_port=80, health_path="/health", env_vars={"API_KEY": {"is_secret": True, "value": "plaintext-leak", "ciphertext": None}}),
        legacy_img,
        "0" * 40,
    )
    assert not deploy_pipeline._is_valid_workload_snapshot(bad_plain_snap)

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "1" * 40, "broken on legacy"))
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)
    monkeypatch.setattr("app.services.docker_service.verify_image_in_kind_runtime", lambda **kwargs: True)

    img_fail = f"devops-local/shop-demo-user-service:{'1' * 8}-d{d_fail_id}"
    core_v1 = MagicMock()
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[_make_pod("u-fail", proj_id, svc_id, d_fail_id, img_fail, ready=False, waiting_reason="CrashLoopBackOff")]
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        _make_ready_dep(proj_id, svc_id, "user-service", d_fail_id, img_fail),
    ]

    deploy_pipeline.execute_deployment_job(d_fail_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        assert len(deps) == 2  # d_legacy, d_fail -> NO AUTO_ROLLBACK allowed from NULL snapshot!
        assert deps[1].status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        fail_log = Path(deps[1].log_file_path).read_text(encoding="utf-8")
        assert f"prior deployment #{d_legacy_id} lacks a complete post-migration release snapshot" in fail_log
    finally:
        db.close()
        engine.dispose()


def test_auto_rollback_restores_previous_workload_config_secrets_and_blocks_races(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.auto_rollback_enabled = True
        svc.replicas = 2
        svc.internal_port = 8000
        svc.target_port = 80
        svc.health_path = "/health"
        svc.env_vars = prepare_env_vars_for_storage(
            [
                {"key": "APP_MODE", "value": "v1-stable", "is_secret": False},
                {"key": "API_SECRET", "value": "super-good-secret-v1", "is_secret": True},
            ]
        )
        db.commit()
        svc_id, dev_id, proj_id = svc.id, dev1.id, proj.id
        d1 = deploy_pipeline.enqueue_service_deployment(db, svc, dev_id, enqueue_worker=False)
        d1_id = d1.id
    finally:
        db.close()

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "e" * 40, "stable v1"))
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b1.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)
    monkeypatch.setattr("app.services.docker_service.verify_image_in_kind_runtime", lambda **kwargs: True)

    img1 = f"devops-local/shop-demo-user-service:{'e' * 8}-d{d1_id}"
    captured_secret_data: list[dict[str, str]] = []
    core_v1 = MagicMock()
    core_v1.create_namespaced_secret.side_effect = lambda **kw: captured_secret_data.append(
        dict(kw["body"].get("data") or {})
    )
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(
        items=[
            _make_pod("u-v1-a", proj_id, svc_id, d1_id, img1),
            _make_pod("u-v1-b", proj_id, svc_id, d1_id, img1),
        ]
    )
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        _make_ready_dep(proj_id, svc_id, "user-service", d1_id, img1, replicas=2),
    ]
    deploy_pipeline.execute_deployment_job(d1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    # Verify d1 persisted complete snapshot with Fernet-encrypted secrets (NO plaintext in DB).
    db = session_factory()
    try:
        d1_done = db.query(Deployment).filter(Deployment.id == d1_id).one()
        assert d1_done.status == DeploymentStatus.SUCCESS.value
        assert deploy_pipeline._is_valid_workload_snapshot(d1_done.workload_snapshot, expected_image=img1)
        assert "super-good-secret-v1" not in str(d1_done.workload_snapshot)
        enc_entry = d1_done.workload_snapshot["env_vars"]["API_SECRET"]
        assert enc_entry["ciphertext"].startswith(CIPHERTEXT_PREFIX)

        # Mutate BOTH global defaults AND service config BEFORE broken d2.
        monkeypatch.setattr(settings, "DEFAULT_POD_CPU_LIMIT", "500m")
        monkeypatch.setattr(settings, "DEFAULT_POD_MEMORY_LIMIT", "512Mi")
        monkeypatch.setattr(settings, "K8S_ROLLOUT_TIMEOUT_SEC", 240)

        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        svc_obj.replicas = 3
        svc_obj.internal_port = 9090
        svc_obj.target_port = 8080
        svc_obj.health_path = "/bad-health"
        svc_obj.env_vars = prepare_env_vars_for_storage(
            [
                {"key": "APP_MODE", "value": "v2-broken", "is_secret": False},
                {"key": "API_SECRET", "value": "bad-secret-v2", "is_secret": True},
            ]
        )
        db.commit()
        d2 = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d2_id = d2.id
    finally:
        db.close()

    img2 = f"devops-local/shop-demo-user-service:{'f' * 8}-d{d2_id}"
    bad_commit = "f" * 40
    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, bad_commit, "broken v2"))

    dep_live_for_d2 = _make_ready_dep(proj_id, svc_id, "user-service", d2_id, img2, replicas=3)
    dep_restored = _make_ready_dep(proj_id, svc_id, "user-service", dep_id=3, image_tag=img1, replicas=2)

    apps_v1.read_namespaced_deployment.side_effect = [
        dep_live_for_d2,  # d2 upsert
        dep_live_for_d2,  # d2 rollout check -> triggers CrashLoopBackOff
        dep_live_for_d2,  # auto_rb upsert
        dep_restored,     # auto_rb rollout check -> succeeds!
    ]
    core_v1.list_namespaced_pod.side_effect = [
        SimpleNamespace(items=[_make_pod("u-v2-bad", proj_id, svc_id, d2_id, img2, ready=False, waiting_reason="CrashLoopBackOff")]),
        SimpleNamespace(
            items=[
                _make_pod("u-rb-a", proj_id, svc_id, 3, img1),
                _make_pod("u-rb-b", proj_id, svc_id, 3, img1),
            ]
        ),
    ]
    # Also assert PVC / database Deployments are never touched.
    core_v1.delete_namespaced_persistent_volume_claim = MagicMock()
    core_v1.patch_namespaced_persistent_volume_claim = MagicMock()

    deploy_pipeline.execute_deployment_job(d2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        assert len(deps) == 3
        d2_row, rb_row = deps[1], deps[2]
        assert d2_row.status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert d2_row.current_stage == DeploymentStatus.VERIFYING.value

        assert rb_row.trigger_type == DeploymentTrigger.AUTO_ROLLBACK.value
        assert rb_row.rollback_of_deployment_id == d2_row.id
        assert rb_row.status == DeploymentStatus.SUCCESS.value
        assert rb_row.image_tag == img1
        assert rb_row.previous_image_tag == img2

        svc_after = db.query(Service).filter(Service.id == svc_id).one()
        assert svc_after.current_image == img1
        assert svc_after.last_healthy_img == img1
        # Durable failed-commit SHA preserved after rollback to block future CI loops!
        assert svc_after.last_failed_commit_sha == bad_commit
        assert svc_after.last_failed_at is not None

        # Restored workload configuration synced cleanly onto DB and K8s!
        assert svc_after.replicas == 2
        assert svc_after.internal_port == 8000
        assert svc_after.target_port == 80
        assert svc_after.health_path == "/health"
        assert svc_after.env_vars["APP_MODE"]["value"] == "v1-stable"
        assert decrypt_env_value(svc_after.env_vars["API_SECRET"]["ciphertext"]) == "super-good-secret-v1"

        # Inspect final Kubernetes Secret, Deployment & Service calls made during AUTO_ROLLBACK.
        assert len(captured_secret_data) == 3  # d1, d2 (bad), rb (restored)
        assert base64.b64decode(captured_secret_data[1]["API_SECRET"]).decode("utf-8") == "bad-secret-v2"
        assert base64.b64decode(captured_secret_data[2]["API_SECRET"]).decode("utf-8") == "super-good-secret-v1"
        last_dep_body = apps_v1.replace_namespaced_deployment.call_args.kwargs["body"]
        assert last_dep_body["spec"]["replicas"] == 2
        assert last_dep_body["spec"]["progressDeadlineSeconds"] == 120
        assert last_dep_body["spec"]["strategy"] == {
            "type": "RollingUpdate",
            "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0},
        }
        ctr = last_dep_body["spec"]["template"]["spec"]["containers"][0]
        assert ctr["image"] == img1
        assert ctr["resources"] == {
            "requests": {"cpu": "50m", "memory": "64Mi"},
            "limits": {"cpu": "250m", "memory": "256Mi"},
        }
        assert ctr["readinessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
        assert ctr["readinessProbe"]["initialDelaySeconds"] == 5
        assert ctr["livenessProbe"]["httpGet"] == {"path": "/health", "port": 8000}
        assert ctr["livenessProbe"]["initialDelaySeconds"] == 15
        assert ctr["securityContext"]["allowPrivilegeEscalation"] is False

        last_svc_body = core_v1.create_namespaced_service.call_args.kwargs["body"]
        assert last_svc_body["spec"]["ports"][0]["port"] == 80
        assert last_svc_body["spec"]["ports"][0]["targetPort"] == 8000

        # Ensure secrets never leaked in logs or snapshots.
        d2_log = Path(d2_row.log_file_path).read_text(encoding="utf-8")
        rb_log = Path(rb_row.log_file_path).read_text(encoding="utf-8")
        assert "super-good-secret-v1" not in d2_log + rb_log
        assert "bad-secret-v2" not in d2_log + rb_log
        core_v1.delete_namespaced_persistent_volume_claim.assert_not_called()
        core_v1.patch_namespaced_persistent_volume_claim.assert_not_called()
    finally:
        db.close()
        engine.dispose()


def test_auto_rollback_failure_never_recurses_and_concurrent_deploy_blocked(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "ENV_ENCRYPTION_KEY", key)
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    engine, session_factory = _create_sqlite_session_factory()
    db = session_factory()
    try:
        dev1, _dev2, _admin, proj, svc = _seed_sample_entities(db, key)
        svc.auto_rollback_enabled = True
        db.commit()
        svc_id, dev_id, proj_id = svc.id, dev1.id, proj.id
        d1 = deploy_pipeline.enqueue_service_deployment(db, svc, dev_id, enqueue_worker=False)
        d1_id = d1.id
    finally:
        db.close()

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "1" * 40, "v1"))
    monkeypatch.setattr("app.services.docker_service.build_docker_image", lambda **kwargs: tmp_path / "logs" / "b.log")
    monkeypatch.setattr("app.services.docker_service.load_image_into_kind", lambda **kwargs: None)
    monkeypatch.setattr("app.services.docker_service.verify_image_in_kind_runtime", lambda **kwargs: True)

    img1 = f"devops-local/shop-demo-user-service:{'1' * 8}-d{d1_id}"
    captured_secret_data: list[dict[str, str]] = []
    core_v1 = MagicMock()
    core_v1.create_namespaced_secret.side_effect = lambda **kw: captured_secret_data.append(
        dict(kw["body"].get("data") or {})
    )
    core_v1.read_namespace.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_secret.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.read_namespaced_service.side_effect = ApiException(status=404, reason="Not Found")
    core_v1.list_namespaced_pod.return_value = SimpleNamespace(items=[_make_pod("u-1", proj_id, svc_id, d1_id, img1)])
    apps_v1 = MagicMock()
    apps_v1.read_namespaced_deployment.side_effect = [
        ApiException(status=404, reason="Not Found"),
        _make_ready_dep(proj_id, svc_id, "user-service", d1_id, img1),
    ]
    deploy_pipeline.execute_deployment_job(d1_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    # Now fail BOTH d2 AND the resulting AUTO_ROLLBACK -> must stop after ONE AUTO_ROLLBACK (no recursion),
    # and while AUTO_ROLLBACK is pending, concurrent deploys must be rejected with 409/DuplicateDeploymentError!
    db = session_factory()
    try:
        svc_obj = db.query(Service).filter(Service.id == svc_id).one()
        d2 = deploy_pipeline.enqueue_service_deployment(db, svc_obj, dev_id, enqueue_worker=False)
        d2_id = d2.id
        dev1_token = create_access_token("dev_owner", dev_id, "DEVELOPER")
    finally:
        db.close()

    monkeypatch.setattr(git_service, "clone_repository", _mock_clone_factory(tmp_path, "2" * 40, "v2"))
    apps_v1.read_namespaced_deployment.side_effect = None
    apps_v1.read_namespaced_deployment.return_value = _make_ready_dep(proj_id, svc_id, "user-service", d2_id, img1)

    race_results: list[bool] = []
    orig_wait = k8s_service.wait_for_deployment_rollout

    def _failing_wait_and_race_probe(**kwargs):
        dep_check = kwargs.get("deployment_id")
        if dep_check != d2_id:
            # Inside AUTO_ROLLBACK execution: assert active deployment lock blocks concurrent manual deploy!
            probe_db = session_factory()
            try:
                s_locked = probe_db.query(Service).filter(Service.id == svc_id).one()
                assert deploy_pipeline.has_active_deployment(probe_db, svc_id) is True
                with pytest.raises(deploy_pipeline.DuplicateDeploymentError):
                    deploy_pipeline.enqueue_service_deployment(probe_db, s_locked, dev_id, enqueue_worker=False)
                race_results.append(True)
            finally:
                probe_db.close()
        raise K8sRolloutError("Simulated probe failure")

    monkeypatch.setattr(k8s_service, "wait_for_deployment_rollout", _failing_wait_and_race_probe)
    deploy_pipeline.execute_deployment_job(d2_id, session_factory=session_factory, core_v1=core_v1, apps_v1=apps_v1)

    assert race_results == [True]
    db = session_factory()
    try:
        deps = db.query(Deployment).filter(Deployment.service_id == svc_id).order_by(Deployment.id).all()
        assert len(deps) == 3  # d1, d2 (failed), d3 (AUTO_ROLLBACK failed, NO d4!)
        assert deps[1].status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert deps[2].trigger_type == DeploymentTrigger.AUTO_ROLLBACK.value
        assert deps[2].status == DeploymentStatus.HEALTH_CHECK_FAILED.value
        assert deps[2].rollback_of_deployment_id == d2_id

        # Verify API serialization preserves rollback_of_deployment_id and omits internal workload_snapshot!
        def _override_db():
            sess = session_factory()
            try:
                yield sess
            finally:
                sess.close()

        app.dependency_overrides[get_db] = _override_db
        try:
            client = TestClient(app)
            resp = client.get(
                f"/api/v1/services/{svc_id}/deployments",
                headers={"Authorization": f"Bearer {dev1_token}"},
            )
            assert resp.status_code == 200
            items = resp.json()
            auto_item = next(x for x in items if x["id"] == deps[2].id)
            assert auto_item["trigger_type"] == "AUTO_ROLLBACK"
            assert auto_item["rollback_of_deployment_id"] == d2_id
            assert "workload_snapshot" not in auto_item
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()
        engine.dispose()
