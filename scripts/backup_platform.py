"""Phase 6D-1 Backup Runner for KubeDeploy PostgreSQL, Kubernetes, and Terraform state.

Creates timestamped, SHA-256 verified backups strictly outside the Git repository
(default: G:\\KubeDeploy-Backups\\snapshots\\<YYYYMMDD-HHMMSS>\\). Never restores or
mutates databases, never exports Kubernetes Secret payloads, and never hardcodes credentials.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Iterator, Optional, Sequence

import yaml

def get_default_backup_root() -> Path:
    override = os.environ.get("KUBEDEPLOY_BACKUP_ROOT", "").strip()
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(r"G:\KubeDeploy-Backups")
    return Path.home() / "kubedeploy-backups"


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BACKUP_ROOT = get_default_backup_root()
SNAPSHOT_NAME_RE = re.compile(r"^\d{8}-\d{6}$")
DEFAULT_MIN_FREE_MB = 512
BACKUP_LOCK_FILENAME = ".backup.lock"

CONTROL_PLANE_CONTAINER = "devops-platform-postgres"
CONTROL_PLANE_DB_NAME = "devops_platform"
KIND_CONTROL_PLANE_CONTAINER = "devops-platform-control-plane"

K8S_DB_NAMESPACE = "proj-ecommerce-demo"
K8S_MONITORING_NAMESPACE = "monitoring"

APP_NAMESPACES = (K8S_DB_NAMESPACE, K8S_MONITORING_NAMESPACE)
NAMESPACED_NON_SECRET_KINDS = (
    "deployments.apps",
    "services",
    "configmaps",
    "persistentvolumeclaims",
    "resourcequotas",
    "limitranges",
    "serviceaccounts",
    "roles.rbac.authorization.k8s.io",
    "rolebindings.rbac.authorization.k8s.io",
)
CLUSTER_RBAC_NAMES = (
    "clusterrole.rbac.authorization.k8s.io/monitoring-prometheus-reader",
    "clusterrole.rbac.authorization.k8s.io/monitoring-kube-state-metrics-reader",
    "clusterrolebinding.rbac.authorization.k8s.io/monitoring-prometheus-reader-binding",
    "clusterrolebinding.rbac.authorization.k8s.io/monitoring-kube-state-metrics-reader-binding",
    "storageclass.storage.k8s.io/standard",
)


class BackupError(RuntimeError):
    """Raised when any backup, validation, checksum, or path safety check fails."""


@dataclass(frozen=True)
class DatabaseTarget:
    name: str
    source_kind: str  # "kubectl" | "docker"
    target: str
    namespace: Optional[str] = None


DEFAULT_DB_TARGETS: tuple[DatabaseTarget, ...] = (
    DatabaseTarget(
        name="user_service_db",
        source_kind="kubectl",
        namespace=K8S_DB_NAMESPACE,
        target="deploy/user-service-db",
    ),
    DatabaseTarget(
        name="product_service_db",
        source_kind="kubectl",
        namespace=K8S_DB_NAMESPACE,
        target="deploy/product-service-db",
    ),
    DatabaseTarget(
        name="devops_platform",
        source_kind="docker",
        target=CONTROL_PLANE_CONTAINER,
    ),
)


def discover_managed_k8s_db_targets(
    *,
    namespace_prefix: str = "proj-",
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> list[DatabaseTarget]:
    """Discovers KubeDeploy-managed PostgreSQL Deployments across tenant namespaces."""
    proc = runner(
        [
            "kubectl",
            "get",
            "deployments",
            "--all-namespaces",
            "-l",
            "app.kubernetes.io/component=database,app.kubernetes.io/managed-by=kubedeploy",
            "-o",
            "json",
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"Failed to discover Kubernetes PostgreSQL databases: {err}")

    try:
        payload = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise BackupError(f"Invalid JSON returned while discovering Kubernetes databases: {exc}") from exc

    discovered: list[DatabaseTarget] = []
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        meta = item.get("metadata") or {}
        dep_name = str(meta.get("name") or "").strip()
        ns = str(meta.get("namespace") or "").strip()
        if not dep_name or not ns:
            continue
        if ns != K8S_DB_NAMESPACE and not ns.startswith(namespace_prefix):
            continue
        artifact_name = re.sub(r"[^a-z0-9_]+", "_", dep_name.lower()).strip("_")
        if not artifact_name:
            continue
        discovered.append(
            DatabaseTarget(
                name=artifact_name,
                source_kind="kubectl",
                namespace=ns,
                target=f"deploy/{dep_name}",
            )
        )

    return sorted(discovered, key=lambda t: (t.namespace or "", t.target))


def resolve_db_targets(
    *,
    discover_k8s: bool = True,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> tuple[DatabaseTarget, ...]:
    """Combines baseline DB targets with dynamically discovered KubeDeploy PostgreSQL DBs."""
    merged: list[DatabaseTarget] = list(DEFAULT_DB_TARGETS)
    seen_targets = {(t.source_kind, t.namespace or "", t.target) for t in merged}
    seen_names = {t.name for t in merged}

    if discover_k8s:
        for candidate in discover_managed_k8s_db_targets(runner=runner):
            key = (candidate.source_kind, candidate.namespace or "", candidate.target)
            if key in seen_targets:
                continue
            ns_slug = re.sub(r"[^a-z0-9_]+", "_", (candidate.namespace or "default").lower()).strip("_")
            name = f"{ns_slug}__{candidate.name}"
            if name in seen_names:
                suffix = 2
                while f"{name}_{suffix}" in seen_names:
                    suffix += 1
                name = f"{name}_{suffix}"
            merged.append(
                DatabaseTarget(
                    name=name,
                    source_kind=candidate.source_kind,
                    namespace=candidate.namespace,
                    target=candidate.target,
                )
            )
            seen_targets.add(key)
            seen_names.add(name)

    return tuple(merged)


def _is_within_directory(candidate: Path, parent: Path) -> bool:
    try:
        candidate.relative_to(parent)
        return True
    except ValueError:
        return False


def validate_backup_root(backup_root: Path, repo_root: Path = REPO_ROOT) -> Path:
    """Ensures backup_root is an absolute non-root directory strictly outside Git repo."""
    if not backup_root.is_absolute():
        raise BackupError(f"Backup root must be an absolute path: {backup_root}")

    resolved_root = backup_root.resolve(strict=False)
    resolved_repo = repo_root.resolve(strict=False)

    if resolved_root == Path(resolved_root.anchor):
        raise BackupError(f"Backup root cannot be a filesystem drive root: {resolved_root}")

    if _is_within_directory(resolved_root, resolved_repo):
        raise BackupError(
            f"Backup root '{resolved_root}' must be outside repository '{resolved_repo}'."
        )

    if _is_within_directory(resolved_repo, resolved_root):
        raise BackupError(
            f"Backup root '{resolved_root}' cannot enclose repository '{resolved_repo}'."
        )

    return resolved_root


def validate_snapshot_dir(snapshot_dir: Path, snapshots_base: Path) -> Path:
    """Validates a snapshot path is a direct, non-symlink child matching YYYYMMDD-HHMMSS."""
    resolved_base = snapshots_base.resolve(strict=False)
    if snapshot_dir.is_symlink():
        raise BackupError(f"Snapshot path cannot be a symlink: {snapshot_dir}")

    resolved_snap = snapshot_dir.resolve(strict=False)
    if resolved_snap.parent != resolved_base:
        raise BackupError(
            f"Refusing path outside '{resolved_base}': {resolved_snap}"
        )

    if not SNAPSHOT_NAME_RE.match(resolved_snap.name):
        raise BackupError(
            f"Snapshot directory name must match YYYYMMDD-HHMMSS: {resolved_snap.name}"
        )

    return resolved_snap


def apply_owner_only_acl(
    target_path: Path,
    *,
    is_dir: bool,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Optional[str]:
    """Restricts permissions to current owner (NTFS icacls on Windows, chmod 700/600 on POSIX)."""
    if os.name != "nt":
        if target_path.exists():
            os.chmod(target_path, 0o700 if is_dir else 0o600)
            if is_dir:
                for child in target_path.rglob("*"):
                    if not child.is_symlink():
                        os.chmod(child, 0o700 if child.is_dir() else 0o600)
        return None

    whoami_proc = runner(["whoami"], capture_output=True, check=False)
    if whoami_proc.returncode != 0:
        raise BackupError(
            f"Failed to determine current Windows user for ACL hardening: "
            f"{whoami_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    owner = whoami_proc.stdout.decode("utf-8", errors="replace").strip()
    if not owner or any(ch in owner for ch in ("\r", "\n", '"', "&", "|", ";")):
        raise BackupError(f"Unsafe Windows owner identity resolved: {owner!r}")

    perm_spec = f"{owner}:(OI)(CI)F" if is_dir else f"{owner}:F"
    icacls_cmd = ["icacls", str(target_path), "/inheritance:r", "/grant:r", perm_spec]
    acl_proc = runner(icacls_cmd, capture_output=True, check=False)
    if acl_proc.returncode != 0:
        raise BackupError(
            f"icacls failed for '{target_path}': "
            f"{acl_proc.stderr.decode('utf-8', errors='replace').strip() or acl_proc.stdout.decode('utf-8', errors='replace').strip()}"
        )
    return owner


def _exec_in_db_container(
    target: DatabaseTarget,
    shell_cmd: str,
    *,
    stdin_bytes: Optional[bytes] = None,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> subprocess.CompletedProcess[bytes]:
    if target.source_kind == "kubectl":
        if not target.namespace:
            raise BackupError(f"Namespace is required for kubectl DB target '{target.name}'.")
        cmd = [
            "kubectl",
            "exec",
            "-n",
            target.namespace,
            target.target,
        ]
        if stdin_bytes is not None:
            cmd.append("-i")
        cmd.extend(["--", "sh", "-c", shell_cmd])
    elif target.source_kind == "docker":
        cmd = ["docker", "exec"]
        if stdin_bytes is not None:
            cmd.append("-i")
        cmd.extend([target.target, "sh", "-c", shell_cmd])
    else:
        raise BackupError(f"Unsupported DB source_kind: {target.source_kind}")

    return runner(cmd, input=stdin_bytes, capture_output=True, check=False)


def dump_and_validate_database(
    target: DatabaseTarget,
    db_dir: Path,
    *,
    validator_container: str = CONTROL_PLANE_CONTAINER,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Dumps a PostgreSQL DB in custom (-Fc) and schema-only SQL formats and runs pg_restore --list."""
    db_dir.mkdir(parents=True, exist_ok=True)
    dump_path = db_dir / f"{target.name}.dump"
    schema_path = db_dir / f"{target.name}.schema.sql"

    custom_cmd = (
        'PGPASSWORD="$POSTGRES_PASSWORD" '
        'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc --no-owner --no-acl'
    )
    dump_proc = _exec_in_db_container(target, custom_cmd, runner=runner)
    if dump_proc.returncode != 0:
        err = dump_proc.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"pg_dump (-Fc) failed for '{target.name}': {err}")
    if not dump_proc.stdout.startswith(b"PGDMP"):
        raise BackupError(
            f"Archive for '{target.name}' lacks valid PostgreSQL PGDMP custom-format header."
        )
    dump_path.write_bytes(dump_proc.stdout)

    schema_cmd = (
        'PGPASSWORD="$POSTGRES_PASSWORD" '
        'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --schema-only --no-owner --no-acl'
    )
    schema_proc = _exec_in_db_container(target, schema_cmd, runner=runner)
    if schema_proc.returncode != 0:
        err = schema_proc.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"pg_dump (--schema-only) failed for '{target.name}': {err}")
    schema_text = schema_proc.stdout.decode("utf-8", errors="replace")
    if "PostgreSQL database dump" not in schema_text:
        raise BackupError(f"Schema dump for '{target.name}' appears incomplete or invalid.")
    schema_path.write_bytes(schema_proc.stdout)

    toc_proc = runner(
        ["docker", "exec", "-i", validator_container, "pg_restore", "--list"],
        input=dump_path.read_bytes(),
        capture_output=True,
        check=False,
    )
    if toc_proc.returncode != 0:
        err = toc_proc.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"pg_restore --list failed for '{target.name}': {err}")

    toc_lines = [
        line
        for line in toc_proc.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip() and not line.strip().startswith(";")
    ]
    if not toc_lines:
        raise BackupError(f"pg_restore --list returned zero TOC entries for '{target.name}'.")

    return {
        "database": target.name,
        "dump_file": dump_path.name,
        "dump_bytes": dump_path.stat().st_size,
        "schema_file": schema_path.name,
        "schema_bytes": schema_path.stat().st_size,
        "pg_restore_list_valid": True,
        "toc_entry_count": len(toc_lines),
    }


def sanitize_k8s_resources(resources: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Removes Secret objects and volatile status/managedFields from exported K8s manifests."""
    cleaned: list[dict[str, Any]] = []
    for raw in resources:
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("kind") or "")
        if kind == "Secret":
            continue
        if kind == "List" and isinstance(raw.get("items"), list):
            cleaned.extend(sanitize_k8s_resources(raw["items"]))
            continue

        item = json.loads(json.dumps(raw))
        item.pop("status", None)
        meta = item.get("metadata")
        if isinstance(meta, dict):
            meta.pop("managedFields", None)
            meta.pop("uid", None)
            meta.pop("resourceVersion", None)
            meta.pop("generation", None)
            meta.pop("creationTimestamp", None)
            annotations = meta.get("annotations")
            if isinstance(annotations, dict):
                annotations.pop("kubectl.kubernetes.io/last-applied-configuration", None)
                if not annotations:
                    meta.pop("annotations", None)
        cleaned.append(item)
    return cleaned


def _render_yaml_documents(docs: Sequence[dict[str, Any]]) -> str:
    if not docs:
        return ""
    rendered = yaml.safe_dump_all(list(docs), sort_keys=False, default_flow_style=False)
    for line in rendered.splitlines():
        if re.match(r"^\s*kind:\s*['\"]?Secret['\"]?\s*$", line):
            raise BackupError("Safety assertion failed: exported Kubernetes YAML contains a Secret.")
    return rendered


def export_kubernetes_resources(
    k8s_dir: Path,
    *,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Exports non-secret Kubernetes manifests and application container image inventory."""
    k8s_dir.mkdir(parents=True, exist_ok=True)
    exported_files: dict[str, int] = {}

    for ns in APP_NAMESPACES:
        docs_for_ns: list[dict[str, Any]] = []
        ns_proc = runner(
            ["kubectl", "get", "namespace", ns, "-o", "json"],
            capture_output=True,
            check=False,
        )
        if ns_proc.returncode != 0:
            err = ns_proc.stderr.decode("utf-8", errors="replace").strip()
            raise BackupError(f"Failed to export namespace '{ns}': {err}")
        docs_for_ns.extend(sanitize_k8s_resources([json.loads(ns_proc.stdout.decode("utf-8"))]))

        kinds_arg = ",".join(NAMESPACED_NON_SECRET_KINDS)
        res_proc = runner(
            ["kubectl", "get", kinds_arg, "-n", ns, "-o", "json"],
            capture_output=True,
            check=False,
        )
        if res_proc.returncode != 0:
            err = res_proc.stderr.decode("utf-8", errors="replace").strip()
            raise BackupError(f"Failed to export resources in namespace '{ns}': {err}")
        docs_for_ns.extend(sanitize_k8s_resources([json.loads(res_proc.stdout.decode("utf-8"))]))

        out_path = k8s_dir / f"{ns}.yaml"
        out_path.write_text(_render_yaml_documents(docs_for_ns), encoding="utf-8")
        exported_files[out_path.name] = len(docs_for_ns)

    cluster_docs: list[dict[str, Any]] = []
    for ref in CLUSTER_RBAC_NAMES:
        proc = runner(
            ["kubectl", "get", ref, "-o", "json"],
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise BackupError(f"Failed to export cluster resource '{ref}': {err}")
        cluster_docs.extend(sanitize_k8s_resources([json.loads(proc.stdout.decode("utf-8"))]))

    pv_proc = runner(
        ["kubectl", "get", "pv", "-o", "json"],
        capture_output=True,
        check=False,
    )
    if pv_proc.returncode != 0:
        err = pv_proc.stderr.decode("utf-8", errors="replace").strip()
        raise BackupError(f"Failed to export PersistentVolumes: {err}")
    pv_list = json.loads(pv_proc.stdout.decode("utf-8")).get("items") or []
    app_pvs = [
        pv
        for pv in pv_list
        if ((pv.get("spec") or {}).get("claimRef") or {}).get("namespace") in APP_NAMESPACES
    ]
    cluster_docs.extend(sanitize_k8s_resources(app_pvs))

    cluster_path = k8s_dir / "cluster-rbac-storage.yaml"
    cluster_path.write_text(_render_yaml_documents(cluster_docs), encoding="utf-8")
    exported_files[cluster_path.name] = len(cluster_docs)

    inventory = collect_image_inventory(runner=runner)
    inv_path = k8s_dir / "image-inventory.json"
    inv_path.write_text(json.dumps(inventory, indent=2), encoding="utf-8")

    return {
        "exported_yaml_counts": exported_files,
        "secrets_excluded": True,
        "image_inventory_file": inv_path.name,
        "active_deployments_count": len(inventory["active_k8s_deployments"]),
        "preserved_0_1_1_tags": inventory["preserved_versions"]["0.1.1"],
        "preserved_0_1_2_tags": inventory["preserved_versions"]["0.1.2"],
    }


def collect_image_inventory(
    *,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Captures active K8s images, kind containerd images, and host Docker images."""
    docker_proc = runner(
        ["docker", "images", "--format", "{{json .}}"],
        capture_output=True,
        check=False,
    )
    if docker_proc.returncode != 0:
        raise BackupError(
            f"Failed to inspect host Docker images: "
            f"{docker_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    docker_images: list[dict[str, Any]] = []
    for line in docker_proc.stdout.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        repo = str(parsed.get("Repository") or "")
        if "ecommerce-demo" in repo or "kubedeploy" in repo:
            docker_images.append(
                {
                    "repository": repo,
                    "tag": parsed.get("Tag"),
                    "id": parsed.get("ID"),
                    "size": parsed.get("Size"),
                }
            )

    crictl_proc = runner(
        ["docker", "exec", KIND_CONTROL_PLANE_CONTAINER, "crictl", "images", "-o", "json"],
        capture_output=True,
        check=False,
    )
    if crictl_proc.returncode != 0:
        raise BackupError(
            f"Failed to inspect kind containerd images: "
            f"{crictl_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    kind_images: list[dict[str, Any]] = []
    for item in (json.loads(crictl_proc.stdout.decode("utf-8")).get("images") or []):
        tags = [str(t) for t in (item.get("repoTags") or [])]
        if any("ecommerce-demo" in t for t in tags):
            kind_images.append({"id": item.get("id"), "repo_tags": tags, "size": item.get("size")})

    dep_proc = runner(
        ["kubectl", "get", "deployments", "-n", K8S_DB_NAMESPACE, "-o", "json"],
        capture_output=True,
        check=False,
    )
    if dep_proc.returncode != 0:
        raise BackupError(
            f"Failed to inspect active K8s deployments: "
            f"{dep_proc.stderr.decode('utf-8', errors='replace').strip()}"
        )
    active_k8s: list[dict[str, Any]] = []
    for dep in (json.loads(dep_proc.stdout.decode("utf-8")).get("items") or []):
        name = (dep.get("metadata") or {}).get("name")
        containers = (((dep.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
        imgs = [c.get("image") for c in containers]
        active_k8s.append({"deployment": name, "images": imgs})

    all_tags = {t for img in kind_images for t in img.get("repo_tags", [])}
    all_tags.update(
        f"docker.io/{d['repository']}:{d['tag']}"
        for d in docker_images
        if d.get("repository") and d.get("tag")
    )
    v011_tags = sorted(t for t in all_tags if "87f2306e-d4" in t or "18bbb682-d5" in t)
    v012_tags = sorted(t for t in all_tags if "4f4bbd6d-d6" in t or "810a5440-d7" in t)

    return {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "preserved_versions": {
            "0.1.1": v011_tags,
            "0.1.2": v012_tags,
        },
        "active_k8s_deployments": active_k8s,
        "kind_containerd_images": kind_images,
        "host_docker_images": docker_images,
    }


def backup_terraform_state(
    tf_backup_dir: Path,
    *,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Backs up terraform.tfstate and .terraform.lock.hcl without modifying local backend."""
    tf_src_dir = repo_root / "terraform"
    src_state = tf_src_dir / "terraform.tfstate"
    src_lock = tf_src_dir / ".terraform.lock.hcl"

    if not src_state.is_file():
        raise BackupError(f"Terraform state file not found: {src_state}")
    if not src_lock.is_file():
        raise BackupError(f"Terraform lock file not found: {src_lock}")

    parsed_state = json.loads(src_state.read_text(encoding="utf-8"))
    if "resources" not in parsed_state or "version" not in parsed_state:
        raise BackupError(f"Terraform state file '{src_state}' is malformed.")

    tf_backup_dir.mkdir(parents=True, exist_ok=True)
    dst_state = tf_backup_dir / "terraform.tfstate"
    dst_lock = tf_backup_dir / ".terraform.lock.hcl"

    shutil.copy2(src_state, dst_state)
    shutil.copy2(src_lock, dst_lock)

    src_state_hash = compute_sha256(src_state)
    dst_state_hash = compute_sha256(dst_state)
    src_lock_hash = compute_sha256(src_lock)
    dst_lock_hash = compute_sha256(dst_lock)

    if src_state_hash != dst_state_hash:
        raise BackupError("Terraform state copy SHA-256 mismatch.")
    if src_lock_hash != dst_lock_hash:
        raise BackupError("Terraform lock file copy SHA-256 mismatch.")

    return {
        "backend_type": "local",
        "state_file": dst_state.name,
        "state_bytes": dst_state.stat().st_size,
        "state_sha256": dst_state_hash,
        "resource_count": len(parsed_state.get("resources") or []),
        "lock_file": dst_lock.name,
        "lock_sha256": dst_lock_hash,
    }


def compute_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with file_path.open("rb") as fh:
        while chunk := fh.read(65536):
            h.update(chunk)
    return h.hexdigest()


def generate_checksum_manifest(snapshot_dir: Path, exclude_names: set[str]) -> Path:
    """Generates sha256sums.txt for all backup payload files inside snapshot_dir."""
    entries: list[str] = []
    for path in sorted(snapshot_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(snapshot_dir).as_posix()
        if rel in exclude_names or path.name == "sha256sums.txt":
            continue
        digest = compute_sha256(path)
        entries.append(f"{digest}  {rel}")

    if not entries:
        raise BackupError(f"No backup artifacts found in snapshot '{snapshot_dir}'.")

    sums_path = snapshot_dir / "sha256sums.txt"
    sums_path.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return sums_path


def verify_checksum_manifest(snapshot_dir: Path, sums_path: Path) -> dict[str, str]:
    """Re-reads every artifact listed in sha256sums.txt and verifies exact SHA-256 digests."""
    if not sums_path.is_file():
        raise BackupError(f"Checksum manifest missing: {sums_path}")

    verified: dict[str, str] = {}
    for raw_line in sums_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("  ", 1)
        if len(parts) != 2 or not re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            raise BackupError(f"Malformed checksum line in '{sums_path}': {line!r}")
        expected_hex, rel_path = parts
        candidate = (snapshot_dir / rel_path).resolve(strict=False)
        if not _is_within_directory(candidate, snapshot_dir.resolve(strict=False)):
            raise BackupError(f"Checksum path escapes snapshot directory: {rel_path}")
        if not candidate.is_file():
            raise BackupError(f"Checksum target missing on disk: {candidate}")
        actual_hex = compute_sha256(candidate)
        if actual_hex != expected_hex:
            raise BackupError(
                f"SHA-256 mismatch for '{rel_path}': expected {expected_hex}, got {actual_hex}"
            )
        verified[rel_path] = actual_hex

    if not verified:
        raise BackupError(f"Checksum manifest '{sums_path}' contained zero verified files.")
    return verified


def _parse_snapshot_timestamp(name: str) -> Optional[datetime]:
    if not SNAPSHOT_NAME_RE.match(name):
        return None
    try:
        return datetime.strptime(name, "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def select_snapshots_to_prune(
    snapshot_names: Sequence[str],
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    protected_name: Optional[str] = None,
) -> tuple[list[str], list[str]]:
    """Computes (retained_names, prune_names) preserving keep_daily newest + keep_weekly ISO weeks."""
    if keep_daily < 1:
        raise BackupError("keep_daily must be at least 1.")
    if keep_weekly < 0:
        raise BackupError("keep_weekly cannot be negative.")

    parsed: list[tuple[datetime, str]] = []
    for name in snapshot_names:
        ts = _parse_snapshot_timestamp(name)
        if ts is not None:
            parsed.append((ts, name))

    parsed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    if not parsed:
        return [], []

    keep_set: set[str] = set()
    for _ts, name in parsed[:keep_daily]:
        keep_set.add(name)

    seen_weeks: set[tuple[int, int]] = set()
    for ts, name in parsed:
        iso_year, iso_week, _ = ts.isocalendar()
        week_key = (iso_year, iso_week)
        if week_key not in seen_weeks:
            if len(seen_weeks) < keep_weekly:
                seen_weeks.add(week_key)
                keep_set.add(name)

    if protected_name and any(name == protected_name for _ts, name in parsed):
        keep_set.add(protected_name)

    retained = [name for _ts, name in parsed if name in keep_set]
    to_prune = [name for _ts, name in parsed if name not in keep_set]
    return retained, to_prune


def apply_retention_policy(
    snapshots_base: Path,
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    protected_name: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Prunes expired snapshot directories strictly inside snapshots_base."""
    if not snapshots_base.exists():
        return {"retained": [], "pruned": [], "dry_run": dry_run}

    valid_dirs = [
        p.name
        for p in snapshots_base.iterdir()
        if p.is_dir() and not p.is_symlink() and _parse_snapshot_timestamp(p.name) is not None
    ]
    retained, to_prune = select_snapshots_to_prune(
        valid_dirs,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
        protected_name=protected_name,
    )

    pruned_actual: list[str] = []
    if not dry_run:
        for name in to_prune:
            victim = validate_snapshot_dir(snapshots_base / name, snapshots_base)
            shutil.rmtree(victim)
            pruned_actual.append(name)

    return {
        "keep_daily": keep_daily,
        "keep_weekly": keep_weekly,
        "retained": retained,
        "pruned": to_prune if dry_run else pruned_actual,
        "dry_run": dry_run,
    }


def _directory_size_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def check_sufficient_disk_space(
    target_dir: Path,
    *,
    min_free_mb: int = DEFAULT_MIN_FREE_MB,
    disk_usage_fn: Callable[[Path], Any] = shutil.disk_usage,
) -> dict[str, Any]:
    """Ensures backup destination has at least min_free_mb free before starting dumps."""
    if min_free_mb < 1:
        raise BackupError("min_free_mb must be at least 1 MiB.")

    probe = target_dir if target_dir.exists() else target_dir.anchor or Path(target_dir.anchor)
    usage = disk_usage_fn(Path(probe))
    required_bytes = min_free_mb * 1024 * 1024
    free_mb = round(usage.free / (1024 * 1024), 2)
    if usage.free < required_bytes:
        raise BackupError(
            f"Insufficient disk space at '{target_dir}': {free_mb} MiB free, "
            f"requires at least {min_free_mb} MiB."
        )
    return {"free_bytes": usage.free, "free_mb": free_mb, "min_required_mb": min_free_mb}


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in proc.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@contextmanager
def acquire_backup_lock(
    backup_root: Path,
    *,
    is_pid_running_fn: Callable[[int], bool] = _is_pid_running,
) -> Iterator[Path]:
    """Prevents overlapping backup runs using an atomic lock file outside snapshots/."""
    lock_path = backup_root / BACKUP_LOCK_FILENAME
    payload = json.dumps({"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()})

    def _try_create() -> bool:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            return False

    if not _try_create():
        existing_pid: Optional[int] = None
        try:
            existing_data = json.loads(lock_path.read_text(encoding="utf-8"))
            raw_pid = existing_data.get("pid")
            if isinstance(raw_pid, int):
                existing_pid = raw_pid
        except (OSError, ValueError, TypeError):
            existing_pid = None

        if existing_pid is None or is_pid_running_fn(existing_pid):
            raise BackupError(
                f"Overlapping backup execution blocked: lock '{lock_path}' is already held"
                + (f" by active PID {existing_pid}." if existing_pid else ".")
            )

        # Stale lock from dead PID: remove safely and re-acquire atomically
        lock_path.unlink(missing_ok=True)
        if not _try_create():
            raise BackupError(
                f"Overlapping backup execution blocked while acquiring '{lock_path}'."
            )

    try:
        yield lock_path
    finally:
        lock_path.unlink(missing_ok=True)


REQUIRED_SNAPSHOT_RELPATHS: tuple[str, ...] = (
    "sha256sums.txt",
    "manifest.json",
    "db/user_service_db.dump",
    "db/user_service_db.schema.sql",
    "db/product_service_db.dump",
    "db/product_service_db.schema.sql",
    "db/devops_platform.dump",
    "db/devops_platform.schema.sql",
    "k8s/proj-ecommerce-demo.yaml",
    "k8s/monitoring.yaml",
    "k8s/cluster-rbac-storage.yaml",
    "k8s/image-inventory.json",
    "terraform/terraform.tfstate",
    "terraform/.terraform.lock.hcl",
)


def is_snapshot_complete(snapshot_dir: Path) -> bool:
    """Returns True only when a snapshot has manifest status=SUCCESS and all required artifacts."""
    manifest_path = snapshot_dir / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if manifest.get("status") != "SUCCESS" or manifest.get("sha256_verified") is not True:
        return False
    if not all((snapshot_dir / rel).is_file() for rel in REQUIRED_SNAPSHOT_RELPATHS):
        return False
    for db_entry in manifest.get("databases") or []:
        if not isinstance(db_entry, dict):
            return False
        for key in ("dump_file", "schema_file"):
            rel = db_entry.get(key)
            if not rel or not (snapshot_dir / "db" / str(rel)).is_file():
                return False
    return True


def find_incomplete_snapshots(snapshots_base: Path) -> list[str]:
    """Detects any timestamped snapshot directories that lack complete verified artifacts."""
    if not snapshots_base.exists():
        return []
    incomplete: list[str] = []
    for p in sorted(snapshots_base.iterdir()):
        if p.is_dir() and not p.is_symlink() and _parse_snapshot_timestamp(p.name) is not None:
            if not is_snapshot_complete(p):
                incomplete.append(p.name)
    return incomplete


def apply_retention_policy_safe(
    snapshots_base: Path,
    *,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    protected_name: Optional[str] = None,
    dry_run: bool = False,
    require_complete_anchors: bool = False,
) -> dict[str, Any]:
    """Prunes expired snapshot directories safely while preserving verified recovery anchors."""
    if not snapshots_base.exists():
        return {"retained": [], "pruned": [], "incomplete": [], "dry_run": dry_run}

    all_ts_dirs = [
        p.name
        for p in snapshots_base.iterdir()
        if p.is_dir() and not p.is_symlink() and _parse_snapshot_timestamp(p.name) is not None
    ]
    incomplete_dirs = [name for name in all_ts_dirs if not is_snapshot_complete(snapshots_base / name)]
    anchor_candidates = (
        [name for name in all_ts_dirs if name not in set(incomplete_dirs)]
        if require_complete_anchors
        else all_ts_dirs
    )

    if require_complete_anchors and not anchor_candidates:
        return {
            "keep_daily": keep_daily,
            "keep_weekly": keep_weekly,
            "retained": [],
            "pruned": [],
            "incomplete": incomplete_dirs,
            "dry_run": dry_run,
        }

    retained, to_prune = select_snapshots_to_prune(
        anchor_candidates,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
        protected_name=protected_name,
    )
    if require_complete_anchors and not retained:
        raise BackupError("Retention safeguard aborted pruning: no verified complete snapshots would remain.")

    pruned_actual: list[str] = []
    if not dry_run:
        for name in to_prune:
            victim = validate_snapshot_dir(snapshots_base / name, snapshots_base)
            shutil.rmtree(victim)
            pruned_actual.append(name)

    return {
        "keep_daily": keep_daily,
        "keep_weekly": keep_weekly,
        "retained": retained,
        "pruned": to_prune if dry_run else pruned_actual,
        "incomplete": incomplete_dirs,
        "dry_run": dry_run,
    }


def run_preflight(
    *,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    min_free_mb: int = DEFAULT_MIN_FREE_MB,
    repo_root: Path = REPO_ROOT,
    disk_usage_fn: Callable[[Path], Any] = shutil.disk_usage,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    """Verifies backup paths, disk space, lock state, tools, and container reachability without writing."""
    resolved_root = validate_backup_root(backup_root, repo_root=repo_root)
    disk_info = check_sufficient_disk_space(
        resolved_root, min_free_mb=min_free_mb, disk_usage_fn=disk_usage_fn
    )
    lock_exists = (resolved_root / BACKUP_LOCK_FILENAME).exists()
    if lock_exists:
        raise BackupError(f"Active backup lock detected: {resolved_root / BACKUP_LOCK_FILENAME}")

    docker_ps = runner(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, check=False)
    if docker_ps.returncode != 0:
        raise BackupError("Docker daemon is unreachable during backup preflight.")
    running_containers = {
        line.strip()
        for line in docker_ps.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    }
    if CONTROL_PLANE_CONTAINER not in running_containers:
        raise BackupError(f"Control-plane DB container '{CONTROL_PLANE_CONTAINER}' is not running.")

    k8s_pods = runner(
        ["kubectl", "get", "pods", "-n", K8S_DB_NAMESPACE, "-o", "name"],
        capture_output=True,
        check=False,
    )
    if k8s_pods.returncode != 0:
        raise BackupError(
            f"Kubernetes API unreachable during backup preflight: "
            f"{k8s_pods.stderr.decode('utf-8', errors='replace').strip()}"
        )

    discovered_targets = resolve_db_targets(discover_k8s=True, runner=runner)
    incomplete = find_incomplete_snapshots(resolved_root / "snapshots")
    return {
        "preflight": "OK",
        "backup_root": str(resolved_root),
        "disk": disk_info,
        "incomplete_snapshots": incomplete,
        "discovered_db_targets": [t.name for t in discovered_targets],
        "docker_control_plane_db_up": True,
        "kubernetes_reachable": True,
    }


def run_backup(
    *,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    min_free_mb: int = DEFAULT_MIN_FREE_MB,
    snapshot_name: Optional[str] = None,
    repo_root: Path = REPO_ROOT,
    harden_acl: bool = True,
    disk_usage_fn: Callable[[Path], Any] = shutil.disk_usage,
    is_pid_running_fn: Callable[[int], bool] = _is_pid_running,
    db_targets: Optional[Sequence[DatabaseTarget]] = None,
    discover_runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    dump_fn: Callable[[DatabaseTarget, Path], dict[str, Any]] = dump_and_validate_database,
    k8s_export_fn: Callable[[Path], dict[str, Any]] = export_kubernetes_resources,
    tf_backup_fn: Callable[..., dict[str, Any]] = backup_terraform_state,
) -> dict[str, Any]:
    """Executes an end-to-end verified Phase 6D backup run with strict failure detection."""
    started_monotonic = time.perf_counter()
    started_at = datetime.now(timezone.utc)
    current_stage = "path_validation"

    resolved_root = validate_backup_root(backup_root, repo_root=repo_root)
    snapshots_base = resolved_root / "snapshots"
    resolved_root.mkdir(parents=True, exist_ok=True)
    snapshots_base.mkdir(parents=True, exist_ok=True)

    snap_label = snapshot_name or started_at.strftime("%Y%m%d-%H%M%S")
    snapshot_dir: Optional[Path] = None

    status_record: dict[str, Any] = {
        "snapshot_name": snap_label,
        "snapshot_path": str(snapshots_base / snap_label),
        "status": "FAILED",
        "failed_stage": None,
        "started_at": started_at.isoformat(),
        "finished_at": None,
        "duration_sec": None,
        "error": None,
    }

    try:
        current_stage = "disk_space"
        disk_info = check_sufficient_disk_space(
            resolved_root, min_free_mb=min_free_mb, disk_usage_fn=disk_usage_fn
        )

        current_stage = "lock"
        with acquire_backup_lock(resolved_root, is_pid_running_fn=is_pid_running_fn):
            current_stage = "snapshot_init"
            snapshot_dir = validate_snapshot_dir(snapshots_base / snap_label, snapshots_base)
            if snapshot_dir.exists():
                raise BackupError(
                    f"Refusing to overwrite existing snapshot directory: {snapshot_dir}"
                )

            db_dir = snapshot_dir / "db"
            k8s_dir = snapshot_dir / "k8s"
            tf_dir = snapshot_dir / "terraform"
            snapshot_dir.mkdir(parents=True, exist_ok=False)

            current_stage = "database_dump"
            resolved_db_targets = (
                list(db_targets)
                if db_targets is not None
                else list(resolve_db_targets(discover_k8s=True, runner=discover_runner))
            )
            db_results = [dump_fn(target, db_dir) for target in resolved_db_targets]

            current_stage = "k8s_export"
            k8s_result = k8s_export_fn(k8s_dir)

            current_stage = "terraform_backup"
            tf_result = tf_backup_fn(tf_dir, repo_root=repo_root)

            current_stage = "checksum_verify"
            sums_path = generate_checksum_manifest(snapshot_dir, exclude_names={"manifest.json"})
            verified_checksums = verify_checksum_manifest(snapshot_dir, sums_path)

            finished_at = datetime.now(timezone.utc)
            duration_sec = round(time.perf_counter() - started_monotonic, 3)

            manifest = {
                "snapshot_name": snap_label,
                "snapshot_path": str(snapshot_dir),
                "status": "SUCCESS",
                "created_at": started_at.isoformat(),
                "completed_at": finished_at.isoformat(),
                "duration_sec": duration_sec,
                "disk": disk_info,
                "databases": db_results,
                "kubernetes": k8s_result,
                "terraform": tf_result,
                "sha256_file_count": len(verified_checksums),
                "sha256_verified": True,
                "total_snapshot_bytes": _directory_size_bytes(snapshot_dir),
            }

            current_stage = "completeness_verify"
            manifest_path = snapshot_dir / "manifest.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            if not is_snapshot_complete(snapshot_dir):
                raise BackupError(
                    f"Completeness check failed for snapshot '{snapshot_dir}'."
                )

            current_stage = "retention"
            retention_result = apply_retention_policy_safe(
                snapshots_base,
                keep_daily=keep_daily,
                keep_weekly=keep_weekly,
                protected_name=snap_label,
                require_complete_anchors=True,
            )
            manifest["retention"] = retention_result
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            acl_owner: Optional[str] = None
            if harden_acl:
                current_stage = "acl"
                acl_owner = apply_owner_only_acl(resolved_root, is_dir=True)
                manifest["ntfs_acl_owner"] = acl_owner
                manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

            status_record.update(
                {
                    "status": "SUCCESS",
                    "failed_stage": None,
                    "finished_at": finished_at.isoformat(),
                    "duration_sec": duration_sec,
                    "sha256_file_count": len(verified_checksums),
                    "total_snapshot_bytes": manifest["total_snapshot_bytes"],
                    "databases": [d["database"] for d in db_results],
                    "retention": retention_result,
                    "incomplete_snapshots_detected": retention_result.get("incomplete", []),
                    "ntfs_acl_owner": acl_owner,
                }
            )
            return manifest
    except Exception as exc:
        finished_at = datetime.now(timezone.utc)
        status_record["finished_at"] = finished_at.isoformat()
        status_record["duration_sec"] = round(time.perf_counter() - started_monotonic, 3)
        status_record["failed_stage"] = current_stage
        status_record["error"] = str(exc)
        if snapshot_dir is not None:
            try:
                validated_failed = validate_snapshot_dir(snapshot_dir, snapshots_base)
                if validated_failed.exists():
                    shutil.rmtree(validated_failed)
            except OSError:
                pass
        raise
    finally:
        history_path = resolved_root / "backup-history.jsonl"
        status_path = resolved_root / "last_backup_status.json"
        with history_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(status_record) + "\n")
        status_path.write_text(json.dumps(status_record, indent=2), encoding="utf-8")
        if harden_acl:
            try:
                apply_owner_only_acl(history_path, is_dir=False)
                apply_owner_only_acl(status_path, is_dir=False)
            except BackupError:
                pass


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run verified Phase 6D PostgreSQL, Kubernetes, and Terraform backups."
    )
    parser.add_argument(
        "--backup-root",
        type=Path,
        default=DEFAULT_BACKUP_ROOT,
        help="Absolute backup root strictly outside Git repo (OS-aware default).",
    )
    parser.add_argument(
        "--keep-daily",
        type=int,
        default=7,
        help="Number of newest daily snapshots to retain (default: 7).",
    )
    parser.add_argument(
        "--keep-weekly",
        type=int,
        default=4,
        help="Number of distinct ISO weekly anchor snapshots to retain (default: 4).",
    )
    parser.add_argument(
        "--min-free-mb",
        type=int,
        default=DEFAULT_MIN_FREE_MB,
        help="Minimum free disk space in MiB required before starting backup (default: 512).",
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Run read-only preflight checks (path, disk space, lock, Docker, K8s) without dumping.",
    )
    parser.add_argument(
        "--skip-acl",
        action="store_true",
        help="Skip Windows icacls NTFS ACL enforcement.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.preflight_only:
            result = run_preflight(
                backup_root=args.backup_root,
                min_free_mb=args.min_free_mb,
            )
            print(json.dumps(result, indent=2))
            return 0

        manifest = run_backup(
            backup_root=args.backup_root,
            keep_daily=args.keep_daily,
            keep_weekly=args.keep_weekly,
            min_free_mb=args.min_free_mb,
            harden_acl=not args.skip_acl,
            db_targets=resolve_db_targets(discover_k8s=True),
        )
    except BackupError as exc:
        print(f"BACKUP FAILED: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
