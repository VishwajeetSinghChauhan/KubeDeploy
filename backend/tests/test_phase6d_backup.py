"""Automated unit tests for Phase 6D-1 backup, validation, Secret exclusion, ACLs, and retention."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import backup_platform as bp  # noqa: E402


def _cp(stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def test_backup_path_isolation_and_snapshot_validation(tmp_path: Path):
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    outside = tmp_path / "KubeDeploy-Backups"

    assert bp.validate_backup_root(outside, repo_root=fake_repo) == outside.resolve()

    # Reject repo-internal paths
    with pytest.raises(bp.BackupError, match="outside repository"):
        bp.validate_backup_root(fake_repo / "backups", repo_root=fake_repo)

    # Reject enclosing parent path
    with pytest.raises(bp.BackupError, match="cannot enclose"):
        bp.validate_backup_root(tmp_path, repo_root=fake_repo)

    # Reject relative path and drive root
    with pytest.raises(bp.BackupError, match="absolute path"):
        bp.validate_backup_root(Path("relative/backups"), repo_root=fake_repo)

    drive_root = Path(outside.resolve().anchor)
    with pytest.raises(bp.BackupError, match="drive root"):
        bp.validate_backup_root(drive_root, repo_root=fake_repo)

    # Reject traversal or non-timestamp snapshot names
    snaps_base = outside / "snapshots"
    snaps_base.mkdir(parents=True)
    valid = bp.validate_snapshot_dir(snaps_base / "20261204-141000", snaps_base)
    assert valid.name == "20261204-141000"

    with pytest.raises(bp.BackupError, match="Refusing path outside"):
        bp.validate_snapshot_dir(outside / "20261204-141000", snaps_base)

    with pytest.raises(bp.BackupError, match="YYYYMMDD-HHMMSS"):
        bp.validate_snapshot_dir(snaps_base / "latest", snaps_base)


def test_database_archive_validation_and_no_cli_password(tmp_path: Path):
    target = bp.DatabaseTarget(
        name="user_service_db",
        source_kind="kubectl",
        namespace="proj-ecommerce-demo",
        target="deploy/user-service-db",
    )
    recorded_cmds: list[list[str]] = []

    def fake_runner(cmd, input=None, capture_output=True, check=False):  # noqa: A002
        recorded_cmds.append(list(cmd))
        joined = " ".join(cmd)
        if "-Fc" in joined:
            return _cp(stdout=b"PGDMP\x01\x0e\x00dummy-custom-archive")
        if "--schema-only" in joined:
            return _cp(stdout=b"--\n-- PostgreSQL database dump\n--\nCREATE TABLE users (id int);\n")
        if "pg_restore" in joined:
            assert input and input.startswith(b"PGDMP")
            return _cp(stdout=b"; Archive TOC\n1; 1259 16385 TABLE public users\n")
        raise AssertionError(f"Unexpected command: {cmd}")

    res = bp.dump_and_validate_database(target, tmp_path / "db", runner=fake_runner)
    assert res["pg_restore_list_valid"] is True
    assert res["toc_entry_count"] == 1
    assert (tmp_path / "db" / "user_service_db.dump").is_file()
    assert (tmp_path / "db" / "user_service_db.schema.sql").is_file()

    # Never embed literal credentials in command lines
    for cmd in recorded_cmds:
        assert not any("placeholder" in tok.lower() for tok in cmd)

    # Fail if pg_restore --list fails
    def bad_toc_runner(cmd, input=None, capture_output=True, check=False):  # noqa: A002
        if "pg_restore" in cmd:
            return _cp(stderr=b"pg_restore: error: input file is corrupt", returncode=1)
        return fake_runner(cmd, input=input, capture_output=capture_output, check=check)

    with pytest.raises(bp.BackupError, match="pg_restore --list failed"):
        bp.dump_and_validate_database(target, tmp_path / "db_bad", runner=bad_toc_runner)

    # Fail if archive lacks PGDMP magic bytes
    def bad_magic_runner(cmd, input=None, capture_output=True, check=False):  # noqa: A002
        if "-Fc" in " ".join(cmd):
            return _cp(stdout=b"NOT_PGDMP")
        return fake_runner(cmd, input=input, capture_output=capture_output, check=check)

    with pytest.raises(bp.BackupError, match="PGDMP"):
        bp.dump_and_validate_database(target, tmp_path / "db_magic", runner=bad_magic_runner)


def test_checksum_generation_and_tamper_detection(tmp_path: Path):
    snap = tmp_path / "20261204-141000"
    (snap / "db").mkdir(parents=True)
    dump_file = snap / "db" / "user_service_db.dump"
    dump_file.write_bytes(b"PGDMP_TEST_PAYLOAD")
    (snap / "manifest.json").write_text("{}", encoding="utf-8")

    sums_path = bp.generate_checksum_manifest(snap, exclude_names={"manifest.json"})
    verified = bp.verify_checksum_manifest(snap, sums_path)
    assert list(verified.keys()) == ["db/user_service_db.dump"]

    # Corrupt 1 byte and confirm verification rejects archive
    dump_file.write_bytes(b"PGDMP_TEST_PAYLOAX")
    with pytest.raises(bp.BackupError, match="SHA-256 mismatch"):
        bp.verify_checksum_manifest(snap, sums_path)


def test_k8s_secret_exclusion_and_render_guard():
    payload = [
        {
            "apiVersion": "v1",
            "kind": "List",
            "items": [
                {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "metadata": {"name": "user-service-secrets", "namespace": "proj-ecommerce-demo"},
                    "data": {"JWT_SECRET_KEY": "c3VwZXItc2VjcmV0LXZhbHVl"},
                },
                {
                    "apiVersion": "apps/v1",
                    "kind": "Deployment",
                    "metadata": {
                        "name": "user-service",
                        "namespace": "proj-ecommerce-demo",
                        "managedFields": [{"manager": "kubectl"}],
                        "annotations": {
                            "kubectl.kubernetes.io/last-applied-configuration": "{secret}",
                            "kubedeploy.io/deployment-id": "6",
                        },
                    },
                    "spec": {
                        "template": {
                            "spec": {
                                "containers": [
                                    {
                                        "name": "user-service",
                                        "env": [
                                            {
                                                "name": "JWT_SECRET_KEY",
                                                "valueFrom": {
                                                    "secretKeyRef": {
                                                        "name": "user-service-secrets",
                                                        "key": "JWT_SECRET_KEY",
                                                    }
                                                },
                                            }
                                        ],
                                    }
                                ]
                            }
                        }
                    },
                    "status": {"readyReplicas": 1},
                },
            ],
        }
    ]

    cleaned = bp.sanitize_k8s_resources(payload)
    assert len(cleaned) == 1
    assert cleaned[0]["kind"] == "Deployment"
    assert "status" not in cleaned[0]
    assert "managedFields" not in cleaned[0]["metadata"]
    assert "kubectl.kubernetes.io/last-applied-configuration" not in cleaned[0]["metadata"]["annotations"]

    rendered = bp._render_yaml_documents(cleaned)
    assert "c3VwZXItc2VjcmV0LXZhbHVl" not in rendered
    assert "secretKeyRef" in rendered

    with pytest.raises(bp.BackupError, match="contains a Secret"):
        bp._render_yaml_documents([{"apiVersion": "v1", "kind": "Secret", "data": {"K": "dg=="}}])


def test_retention_policy_daily_and_weekly_safety(tmp_path: Path):
    snapshots_base = tmp_path / "KubeDeploy-Backups" / "snapshots"
    snapshots_base.mkdir(parents=True)
    # Create an unrelated directory that must NEVER be touched by pruning
    keep_unmanaged = snapshots_base / "manual-keep-note"
    keep_unmanaged.mkdir()

    # 10 consecutive days + 4 prior weekly anchors across distinct ISO weeks
    names = [
        "20261102-120000",  # ISO week 45 (oldest -> prune if >4 weekly)
        "20261109-120000",  # ISO week 46 (4th oldest kept week)
        "20261116-120000",  # ISO week 47
        "20261123-120000",  # ISO week 48
        "20261125-120000",
        "20261126-120000",
        "20261127-120000",
        "20261128-120000",
        "20261129-120000",
        "20261130-120000",  # ISO week 49
        "20261201-120000",
        "20261202-120000",
        "20261203-120000",
        "20261204-120000",  # newest daily (week 49)
    ]
    for name in names:
        (snapshots_base / name).mkdir()

    result = bp.apply_retention_policy(
        snapshots_base,
        keep_daily=7,
        keep_weekly=4,
        protected_name="20261204-120000",
    )

    # 7 newest daily = Nov 28..Dec 04 (covers W49 and newest of W48: Nov 29)
    for recent in names[-7:]:
        assert recent in result["retained"]
        assert (snapshots_base / recent).is_dir()

    # Weekly anchors for W47 (Nov 16) and W46 (Nov 09) are retained alongside W49 & W48 (4 ISO weeks total)
    for weekly_anchor in ("20261129-120000", "20261116-120000", "20261109-120000"):
        assert weekly_anchor in result["retained"]
        assert (snapshots_base / weekly_anchor).is_dir()

    # W45 (Nov 02) plus older non-anchor days in W48 outside daily window (Nov 23..Nov 27) should be pruned
    assert sorted(result["pruned"]) == sorted(
        [
            "20261102-120000",
            "20261123-120000",
            "20261125-120000",
            "20261126-120000",
            "20261127-120000",
        ]
    )
    for gone in result["pruned"]:
        assert not (snapshots_base / gone).exists()

    # Non-snapshot dir untouched
    assert keep_unmanaged.is_dir()


def test_refuses_to_overwrite_existing_snapshot_and_validates_tf_state(tmp_path: Path):
    fake_repo = tmp_path / "repo"
    tf_dir = fake_repo / "terraform"
    tf_dir.mkdir(parents=True)
    (tf_dir / "terraform.tfstate").write_text(
        json.dumps({"version": 4, "resources": [{"type": "kubernetes_namespace_v1"}]}),
        encoding="utf-8",
    )
    (tf_dir / ".terraform.lock.hcl").write_text('provider "registry.terraform.io/hashicorp/kubernetes" {}\n', encoding="utf-8")

    tf_res = bp.backup_terraform_state(tmp_path / "tf_out", repo_root=fake_repo)
    assert tf_res["backend_type"] == "local"
    assert tf_res["resource_count"] == 1
    assert len(tf_res["state_sha256"]) == 64

    backup_root = tmp_path / "KubeDeploy-Backups"
    existing = backup_root / "snapshots" / "20261204-141500"
    existing.mkdir(parents=True)
    with pytest.raises(bp.BackupError, match="overwrite existing snapshot"):
        bp.run_backup(
            backup_root=backup_root,
            snapshot_name="20261204-141500",
            repo_root=fake_repo,
            harden_acl=False,
        )


def test_windows_owner_only_acl_enforcement(tmp_path: Path):
    acl_target = tmp_path / "acl-protected-dir"
    acl_target.mkdir()
    calls: list[list[str]] = []

    def fake_runner(cmd, capture_output=True, check=False):
        calls.append(list(cmd))
        if cmd[0] == "whoami":
            return _cp(stdout=b"LAPTOP-TEST\\Admin\r\n")
        return _cp(stdout=b"Successfully processed 1 files; Failed processing 0 files\n")

    if os.name == "nt":
        owner = bp.apply_owner_only_acl(acl_target, is_dir=True, runner=fake_runner)
        assert owner == "LAPTOP-TEST\\Admin"
        assert calls[0] == ["whoami"]
        assert calls[1] == [
            "icacls",
            str(acl_target),
            "/inheritance:r",
            "/grant:r",
            "LAPTOP-TEST\\Admin:(OI)(CI)F",
        ]

        # Reject unsafe owner identity strings
        with pytest.raises(bp.BackupError, match="Unsafe Windows owner"):
            bp.apply_owner_only_acl(
                acl_target,
                is_dir=False,
                runner=lambda *_a, **_kw: _cp(stdout=b'bad"user\n'),
            )
    else:
        assert bp.apply_owner_only_acl(acl_target, is_dir=True) is None


def test_default_backup_root_env_override_and_os_awareness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    custom_root = tmp_path / "custom-backups"
    monkeypatch.setenv("KUBEDEPLOY_BACKUP_ROOT", str(custom_root))
    assert bp.get_default_backup_root() == custom_root

    monkeypatch.delenv("KUBEDEPLOY_BACKUP_ROOT", raising=False)
    resolved = bp.get_default_backup_root()
    if os.name == "nt":
        assert str(resolved) == r"G:\KubeDeploy-Backups"
    else:
        assert resolved == Path.home() / "kubedeploy-backups"


def test_cluster_rbac_targets_match_repo_manifests():
    import yaml

    rbac_raw = (REPO_ROOT / "k8s" / "monitoring" / "00-rbac-kube-state-metrics.yaml").read_text(encoding="utf-8")
    docs = [d for d in yaml.safe_load_all(rbac_raw) if isinstance(d, dict)]
    names = {f"{d['kind'].lower()}": d["metadata"]["name"] for d in docs if d.get("kind") in ("ClusterRole", "ClusterRoleBinding")}
    assert f"clusterrole.rbac.authorization.k8s.io/{names['clusterrole']}" in bp.CLUSTER_RBAC_NAMES
    assert f"clusterrolebinding.rbac.authorization.k8s.io/{names['clusterrolebinding']}" in bp.CLUSTER_RBAC_NAMES


def test_disaster_recovery_runbook_completeness():
    runbook = (REPO_ROOT / "docs" / "disaster-recovery-runbook.md").read_text(encoding="utf-8")
    required_sections = [
        "RPO / RTO Targets vs. Measured Recovery Timings",
        "3.798 s",
        "3.719 s",
        "6.500 s",
        "1.063 s",
        "user_service_db",
        "product_service_db",
        "devops_platform",
        "local-path",
        "terraform.tfstate",
        "87f2306e-d4",
        "18bbb682-d5",
        "kubedeploy-api-proxy",
        "16443",
        "Secret Recovery",
        "Post-Recovery Validation Checklist",
    ]
    for marker in required_sections:
        assert marker in runbook, f"Missing runbook section/content: {marker}"


def test_scheduled_task_spec_is_disabled_and_prevents_overlap():
    import register_backup_task as rbt

    spec = rbt.build_task_spec(user_id="LAPTOP-TEST\\Admin", enabled=False)
    assert spec.task_name == "KubeDeploy-Daily-Backup"
    assert spec.enabled is False
    assert spec.multiple_instances == "IgnoreNew"
    assert spec.trigger_time == "02:00"
    assert spec.keep_daily == 7
    assert spec.keep_weekly == 4
    assert spec.user_id == "LAPTOP-TEST\\Admin"
    assert "backup_platform.py" in spec.arguments

    ps = rbt.build_powershell_registration_script(spec)
    assert "Disable-ScheduledTask" in ps
    assert "-MultipleInstances IgnoreNew" in ps
    assert "LAPTOP-TEST\\Admin" in ps

    with pytest.raises(ValueError, match="enabled=False"):
        rbt.build_task_spec(user_id="LAPTOP-TEST\\Admin", enabled=True)


def test_failure_reporting_missing_container_and_disk_space(tmp_path: Path):
    fake_repo = tmp_path / "repo"
    (fake_repo / "terraform").mkdir(parents=True)
    backup_root = tmp_path / "KubeDeploy-Backups"

    # 1. Insufficient disk space must fail before starting dumps and record FAILED status
    class LowDisk:
        free = 100 * 1024 * 1024  # 100 MiB < 512 MiB

    with pytest.raises(bp.BackupError, match="Insufficient disk space"):
        bp.run_backup(
            backup_root=backup_root,
            snapshot_name="20261204-150001",
            repo_root=fake_repo,
            harden_acl=False,
            disk_usage_fn=lambda _p: LowDisk(),
        )

    last_status = json.loads((backup_root / "last_backup_status.json").read_text(encoding="utf-8"))
    assert last_status["status"] == "FAILED"
    assert last_status["failed_stage"] == "disk_space"
    assert isinstance(last_status["duration_sec"], float)
    assert not (backup_root / "snapshots" / "20261204-150001").exists()

    # 2. Missing container / database failure records database_dump stage and cleans incomplete dir
    def failing_db_runner(cmd, input=None, capture_output=True, check=False):  # noqa: A002
        return _cp(stderr=b"Error response from daemon: No such container: devops-platform-postgres", returncode=1)

    with pytest.raises(bp.BackupError, match="pg_dump"):
        bp.run_backup(
            backup_root=backup_root,
            snapshot_name="20261204-150002",
            repo_root=fake_repo,
            harden_acl=False,
            dump_fn=lambda t, d: bp.dump_and_validate_database(t, d, runner=failing_db_runner),
        )

    last_status = json.loads((backup_root / "last_backup_status.json").read_text(encoding="utf-8"))
    assert last_status["status"] == "FAILED"
    assert last_status["failed_stage"] == "database_dump"
    assert "No such container" in last_status["error"]
    assert not (backup_root / "snapshots" / "20261204-150002").exists()
    history_lines = (backup_root / "backup-history.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(history_lines) == 2


def test_overlapping_execution_prevention_and_stale_lock_recovery(tmp_path: Path):
    fake_repo = tmp_path / "repo"
    (fake_repo / "terraform").mkdir(parents=True)
    backup_root = tmp_path / "KubeDeploy-Backups"
    backup_root.mkdir(parents=True)
    lock_file = backup_root / bp.BACKUP_LOCK_FILENAME
    lock_file.write_text(json.dumps({"pid": 999999}), encoding="utf-8")

    # Active PID holds lock -> reject without deleting lock or creating snapshot
    with pytest.raises(bp.BackupError, match="Overlapping backup execution blocked"):
        bp.run_backup(
            backup_root=backup_root,
            snapshot_name="20261204-150003",
            repo_root=fake_repo,
            harden_acl=False,
            is_pid_running_fn=lambda pid: pid == 999999,
        )
    assert lock_file.is_file()
    last_status = json.loads((backup_root / "last_backup_status.json").read_text(encoding="utf-8"))
    assert last_status["status"] == "FAILED"
    assert last_status["failed_stage"] == "lock"

    # Dead PID stale lock is recovered safely
    with bp.acquire_backup_lock(backup_root, is_pid_running_fn=lambda _pid: False):
        data = json.loads(lock_file.read_text(encoding="utf-8"))
        assert data["pid"] == os.getpid()
    assert not lock_file.exists()


def test_incomplete_snapshot_detection_and_retention_safeguard(tmp_path: Path):
    snaps_base = tmp_path / "KubeDeploy-Backups" / "snapshots"
    complete_snap = snaps_base / "20261204-085539"
    for rel in bp.REQUIRED_SNAPSHOT_RELPATHS:
        target = complete_snap / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel == "manifest.json":
            target.write_text(json.dumps({"status": "SUCCESS", "sha256_verified": True}), encoding="utf-8")
        else:
            target.write_text("ok", encoding="utf-8")

    incomplete_snap = snaps_base / "20261204-085500"
    incomplete_snap.mkdir(parents=True)
    (incomplete_snap / "manifest.json").write_text(json.dumps({"status": "FAILED"}), encoding="utf-8")

    assert bp.is_snapshot_complete(complete_snap) is True
    assert bp.is_snapshot_complete(incomplete_snap) is False
    assert bp.find_incomplete_snapshots(snaps_base) == ["20261204-085500"]

    ret = bp.apply_retention_policy_safe(
        snaps_base,
        keep_daily=1,
        keep_weekly=1,
        protected_name="20261204-085539",
        require_complete_anchors=True,
    )
    assert ret["retained"] == ["20261204-085539"]
    assert ret["pruned"] == []
    assert ret["incomplete"] == ["20261204-085500"]
    assert complete_snap.is_dir()


def test_generic_k8s_database_discovery_includes_new_managed_dbs_and_deduplicates(tmp_path: Path):
    fake_deployments = {
        "apiVersion": "v1",
        "kind": "List",
        "items": [
            {
                "metadata": {
                    "name": "user-service-db",
                    "namespace": "proj-ecommerce-demo",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "product-service-db",
                    "namespace": "proj-ecommerce-demo",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "alerts-worker-db",
                    "namespace": "proj-ecommerce-demo",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "orders-db",
                    "namespace": "proj-orders",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "alerts-db",
                    "namespace": "proj-alpha",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "alerts-db",
                    "namespace": "proj-beta",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
            {
                "metadata": {
                    "name": "ignored-other-ns-db",
                    "namespace": "kube-system",
                    "labels": {
                        "app.kubernetes.io/component": "database",
                        "app.kubernetes.io/managed-by": "kubedeploy",
                    },
                }
            },
        ],
    }

    def fake_runner(cmd, capture_output=True, check=False):
        if cmd[:3] == ["kubectl", "get", "deployments"]:
            return _cp(stdout=json.dumps(fake_deployments).encode("utf-8"))
        return _cp(stdout=b"{}")

    resolved = bp.resolve_db_targets(discover_k8s=True, runner=fake_runner)
    names = [t.name for t in resolved]
    assert "user_service_db" in names
    assert "product_service_db" in names
    assert "devops_platform" in names
    assert "proj_ecommerce_demo__alerts_worker_db" in names
    assert "proj_orders__orders_db" in names; assert "proj_alpha__alerts_db" in names; assert "proj_beta__alerts_db" in names
    assert "ignored_other_ns_db" not in names
    assert len(names) == len(set(names)) == 7

    # Historical 3-DB snapshot remains complete even after newer DBs exist in cluster
    historical_snap = tmp_path / "20261204-085539"
    for rel in bp.REQUIRED_SNAPSHOT_RELPATHS:
        target = historical_snap / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel == "manifest.json":
            target.write_text(
                json.dumps(
                    {
                        "status": "SUCCESS",
                        "sha256_verified": True,
                        "databases": [
                            {"database": "user_service_db", "dump_file": "user_service_db.dump", "schema_file": "user_service_db.schema.sql"},
                            {"database": "product_service_db", "dump_file": "product_service_db.dump", "schema_file": "product_service_db.schema.sql"},
                            {"database": "devops_platform", "dump_file": "devops_platform.dump", "schema_file": "devops_platform.schema.sql"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
        else:
            target.write_text("ok", encoding="utf-8")
    assert bp.is_snapshot_complete(historical_snap) is True

    # Failure to dump a discovered DB must fail backup explicitly (never misleading SUCCESS)
    fake_repo = tmp_path / "repo"
    (fake_repo / "terraform").mkdir(parents=True)
    backup_root = tmp_path / "KubeDeploy-Backups-Fail"
    with pytest.raises(bp.BackupError, match="pg_dump"):
        bp.run_backup(
            backup_root=backup_root,
            snapshot_name="20261206-091500",
            repo_root=fake_repo,
            harden_acl=False,
            discover_runner=fake_runner,
            dump_fn=lambda t, d: (_ for _ in ()).throw(
                bp.BackupError(f"pg_dump failed for {t.name}")
            )
            if t.name == "proj_orders__orders_db"
            else {"database": t.name, "dump_file": f"{t.name}.dump", "schema_file": f"{t.name}.schema.sql"},
        )
    fail_status = json.loads((backup_root / "last_backup_status.json").read_text(encoding="utf-8"))
    assert fail_status["status"] == "FAILED"
    assert fail_status["failed_stage"] == "database_dump"

    # Missing dynamic DB dump file in manifest invalidates completeness check
    snap = tmp_path / "20261206-090000"
    for rel in bp.REQUIRED_SNAPSHOT_RELPATHS:
        target = snap / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel == "manifest.json":
            target.write_text(
                json.dumps(
                    {
                        "status": "SUCCESS",
                        "sha256_verified": True,
                        "databases": [
                            {"database": "alerts_worker_db", "dump_file": "alerts_worker_db.dump", "schema_file": "alerts_worker_db.schema.sql"}
                        ],
                    }
                ),
                encoding="utf-8",
            )
        else:
            target.write_text("ok", encoding="utf-8")
    assert bp.is_snapshot_complete(snap) is False
    (snap / "db" / "alerts_worker_db.dump").write_text("ok", encoding="utf-8")
    (snap / "db" / "alerts_worker_db.schema.sql").write_text("ok", encoding="utf-8")
    assert bp.is_snapshot_complete(snap) is True
