"""Kubernetes manifest rendering and ownership-enforced cluster operations.

Security notes:
- Plaintext secret values are decrypted ONLY in backend memory immediately prior to
  constructing the Kubernetes Secret payload and are never written to disk or logged.
- Sensitive variables are stored exclusively in Kubernetes Secret resources (never ConfigMaps).
  Note that Kubernetes Secrets are base64-encoded by default and are not inherently
  encrypted at rest unless cluster-level etcd EncryptionConfiguration is enabled.
- All Kubernetes reads/mutations enforce KubeDeploy ownership labels and validated
  project namespaces (`proj-*`), preventing modification of unrelated resources.
"""

from __future__ import annotations

import base64
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional

import jinja2
import yaml
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config
from kubernetes.client.rest import ApiException

from app.config import settings
from app.core.encryption import decrypt_env_value, is_sensitive_key
from app.schemas.deployment import (
    ClusterHealthResponse,
    PodStatusResponse,
    ServiceRuntimeResponse,
)
from app.services.docker_service import BoundedLogWriter, redact_secrets

if TYPE_CHECKING:
    from app.models.project import Project
    from app.models.service import Service

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "k8s"

MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY_VALUE = "kubedeploy"
COMPONENT_LABEL = "app.kubernetes.io/component"
DB_COMPONENT_VALUE = "database"
APP_NAME_LABEL = "app.kubernetes.io/name"
PART_OF_LABEL = "app.kubernetes.io/part-of"
PROJECT_ID_LABEL = "kubedeploy.io/project-id"
SERVICE_ID_LABEL = "kubedeploy.io/service-id"
DB_FOR_SERVICE_ID_LABEL = "kubedeploy.io/database-for-service-id"
DEPLOYMENT_ID_LABEL = "kubedeploy.io/deployment-id"

DEFAULT_MANAGED_POSTGRES_IMAGE = "postgres:16-alpine"
DEFAULT_DB_CPU_REQUEST = "50m"
DEFAULT_DB_CPU_LIMIT = "250m"
DEFAULT_DB_MEMORY_REQUEST = "128Mi"
DEFAULT_DB_MEMORY_LIMIT = "256Mi"

RESERVED_NAMESPACES = frozenset(
    {"default", "kube-system", "kube-public", "kube-node-lease", "local-path-storage"}
)
PROJECT_NAMESPACE_REGEX = re.compile(r"^proj-[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
SERVICE_K8S_NAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
POSTGRES_IDENTIFIER_REGEX = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
DEPLOYMENT_CONFIG_WAIT_REASONS = frozenset(
    {
        "ImagePullBackOff",
        "ErrImagePull",
        "ErrImageNeverPull",
        "CreateContainerConfigError",
        "InvalidImageName",
        "RunContainerError",
        "CreateContainerError",
    }
)
HEALTH_CHECK_WAIT_REASONS = frozenset({"CrashLoopBackOff"})


class K8sValidationError(ValueError):
    """Raised when namespace, resource name, or manifest contract validation fails."""


class K8sOwnershipError(PermissionError):
    """Raised when an existing Kubernetes resource lacks matching KubeDeploy ownership labels."""


class K8sDeploymentError(RuntimeError):
    """Raised when applying Kubernetes manifests or querying resources fails."""


class K8sRolloutError(RuntimeError):
    """Raised when Deployment rollout verification times out or pods fail health/startup."""


@dataclass
class K8sClientBundle:
    core_v1: Any
    apps_v1: Any


def _get_jinja_env() -> jinja2.Environment:
    return jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        undefined=jinja2.StrictUndefined,
    )


def get_k8s_clients() -> K8sClientBundle:
    """Lazily initializes Kubernetes CoreV1Api and AppsV1Api using kind/kubeconfig context."""
    preferred_context = f"kind-{settings.KIND_CLUSTER_NAME}"
    loaded = False
    try:
        contexts, active = k8s_config.list_kube_config_contexts()
        ctx_names = {c.get("name") for c in (contexts or [])}
        if preferred_context in ctx_names:
            k8s_config.load_kube_config(context=preferred_context)
            loaded = True
        elif active is not None:
            k8s_config.load_kube_config()
            loaded = True
    except k8s_config.ConfigException:
        loaded = False

    if not loaded:
        try:
            k8s_config.load_incluster_config()
            loaded = True
        except k8s_config.ConfigException as exc:
            raise K8sDeploymentError(
                f"Failed to load Kubernetes configuration for cluster '{settings.KIND_CLUSTER_NAME}'."
            ) from exc

    return K8sClientBundle(
        core_v1=k8s_client.CoreV1Api(),
        apps_v1=k8s_client.AppsV1Api(),
    )


def validate_managed_namespace(namespace: str) -> str:
    """Validates that the target Kubernetes namespace is a strict `proj-*` tenant namespace."""
    clean = (namespace or "").strip()
    if not clean or clean in RESERVED_NAMESPACES:
        raise K8sValidationError(f"Namespace '{namespace}' is reserved and cannot be mutated.")
    if not clean.startswith(settings.DEFAULT_NAMESPACE_PREFIX) or not PROJECT_NAMESPACE_REGEX.match(
        clean
    ):
        raise K8sValidationError(
            f"Namespace '{namespace}' violates RFC 1123 managed project namespace policy."
        )
    return clean


def validate_service_k8s_name(name: str) -> str:
    clean = (name or "").strip()
    if not SERVICE_K8S_NAME_REGEX.match(clean):
        raise K8sValidationError(f"Service name '{name}' is not a valid RFC 1123 resource name.")
    return clean


def secret_resource_name(service_name: str) -> str:
    clean_svc = validate_service_k8s_name(service_name)
    return f"{clean_svc}-secrets"


def managed_db_service_name(service_name: str) -> str:
    clean_svc = validate_service_k8s_name(service_name)
    name = f"{clean_svc}-db"
    if len(name) > 63:
        raise K8sValidationError(f"Derived DB resource name '{name}' exceeds 63 characters.")
    return name


def managed_db_secret_name(service_name: str) -> str:
    clean_svc = validate_service_k8s_name(service_name)
    name = f"{clean_svc}-db-secret"
    if len(name) > 63:
        raise K8sValidationError(f"Derived DB secret name '{name}' exceeds 63 characters.")
    return name


def managed_db_pvc_name(service_name: str) -> str:
    clean_svc = validate_service_k8s_name(service_name)
    name = f"{clean_svc}-db-pvc"
    if len(name) > 63:
        raise K8sValidationError(f"Derived DB PVC name '{name}' exceeds 63 characters.")
    return name


def _extract_metadata(obj: Any) -> tuple[dict[str, str], Optional[str], Optional[str]]:
    if isinstance(obj, dict):
        meta = obj.get("metadata") or {}
        labels = dict(meta.get("labels") or {})
        return labels, meta.get("resourceVersion"), meta.get("name")
    meta = getattr(obj, "metadata", None)
    if meta is None:
        return {}, None, None
    labels = dict(getattr(meta, "labels", None) or {})
    return labels, getattr(meta, "resource_version", None), getattr(meta, "name", None)


def assert_resource_ownership(
    obj: Any,
    resource_kind: str,
    project_id: int,
    service_id: Optional[int] = None,
) -> None:
    """Verifies an existing Kubernetes resource bears KubeDeploy ownership labels."""
    labels, _rv, name = _extract_metadata(obj)
    if labels.get(MANAGED_BY_LABEL) != MANAGED_BY_VALUE:
        raise K8sOwnershipError(
            f"Refusing to modify {resource_kind} '{name or 'unknown'}': missing managed-by ownership label."
        )
    if labels.get(PROJECT_ID_LABEL) != str(project_id):
        raise K8sOwnershipError(
            f"Refusing to modify {resource_kind} '{name or 'unknown'}': project ownership label mismatch."
        )
    if service_id is not None and labels.get(SERVICE_ID_LABEL) != str(service_id):
        raise K8sOwnershipError(
            f"Refusing to modify {resource_kind} '{name or 'unknown'}': service ownership label mismatch."
        )


def assert_managed_db_ownership(
    obj: Any,
    resource_kind: str,
    project_id: int,
    service_id: int,
) -> None:
    """Verifies an existing database Kubernetes resource belongs strictly to this service."""
    assert_resource_ownership(obj, resource_kind, project_id, service_id)
    labels, _rv, name = _extract_metadata(obj)
    if labels.get(COMPONENT_LABEL) != DB_COMPONENT_VALUE:
        raise K8sOwnershipError(
            f"Refusing to modify {resource_kind} '{name or 'unknown'}': missing database component label."
        )
    if labels.get(DB_FOR_SERVICE_ID_LABEL) != str(service_id):
        raise K8sOwnershipError(
            f"Refusing to modify {resource_kind} '{name or 'unknown'}': database service ownership mismatch."
        )


def split_and_resolve_service_env_vars(
    stored_env: dict[str, Any] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Splits non-secret env vars and decrypts secret env vars in memory only.

    Raises EncryptionConfigError or SecretDecryptionError fail-closed if a secret
    entry cannot be decrypted.
    """
    if not stored_env:
        return {}, {}

    plain_env: dict[str, str] = {}
    secret_env: dict[str, str] = {}

    for key in sorted(stored_env.keys()):
        entry = stored_env[key]
        if not isinstance(entry, dict):
            continue
        is_secret = (
            bool(entry.get("is_secret", False))
            or bool(entry.get("ciphertext"))
            or is_sensitive_key(key)
        )
        if is_secret:
            ciphertext = entry.get("ciphertext")
            if not isinstance(ciphertext, str):
                raise K8sDeploymentError(f"Secret environment variable '{key}' has no ciphertext.")
            secret_env[key] = decrypt_env_value(ciphertext)
        else:
            raw_val = entry.get("value")
            plain_env[key] = "" if raw_val is None else str(raw_val)

    return plain_env, secret_env


def _render_yaml_template(template_name: str, context: dict[str, Any]) -> dict[str, Any]:
    rendered = _get_jinja_env().get_template(template_name).render(**context)
    parsed = yaml.safe_load(rendered)
    if not isinstance(parsed, dict) or "kind" not in parsed or "metadata" not in parsed:
        raise K8sValidationError(f"Rendered template '{template_name}' did not produce valid manifest.")
    return parsed


def render_namespace_manifest(project: "Project") -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    return _render_yaml_template(
        "namespace.yaml.j2",
        {
            "namespace": namespace,
            "project_id": project.id,
            "project_name": project.name,
        },
    )


def render_secret_manifest(
    project: "Project",
    service: "Service",
    secret_env: dict[str, str],
) -> dict[str, Any]:
    """Renders a Kubernetes Opaque Secret manifest purely in memory.

    Never write the returned dictionary to disk or logs.
    """
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    encoded_secret_data: dict[str, str] = {}
    try:
        for key, plain_val in secret_env.items():
            encoded_secret_data[key] = base64.b64encode(plain_val.encode("utf-8")).decode("ascii")
        manifest = _render_yaml_template(
            "secret.yaml.j2",
            {
                "secret_name": secret_resource_name(svc_name),
                "namespace": namespace,
                "service_name": svc_name,
                "project_name": project.name,
                "project_id": project.id,
                "service_id": service.id,
                "encoded_secret_data": encoded_secret_data,
            },
        )
        return manifest
    finally:
        encoded_secret_data.clear()


WORKLOAD_TEMPLATE_VERSION = "kubedeploy-k8s-v2"


def build_default_workload_contract(
    project: "Project",
    service: Any,
) -> dict[str, Any]:
    """Builds canonical runtime settings dictionary used both for rendering and snapshots."""
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    internal_port = int(service.internal_port)
    target_port = int(service.target_port)
    health_path = str(getattr(service, "health_path", "/health") or "/health")
    replicas = int(getattr(service, "replicas", 1) or 1)

    return {
        "template_version": WORKLOAD_TEMPLATE_VERSION,
        "replicas": replicas,
        "internal_port": internal_port,
        "target_port": target_port,
        "health_path": health_path,
        "strategy": {
            "type": "RollingUpdate",
            "maxSurge": 1,
            "maxUnavailable": 0,
            "progressDeadlineSeconds": max(30, int(settings.K8S_ROLLOUT_TIMEOUT_SEC)),
            "revisionHistoryLimit": 5,
        },
        "probes": {
            "readiness": {
                "path": health_path,
                "port": internal_port,
                "initialDelaySeconds": 5,
                "periodSeconds": 5,
                "timeoutSeconds": 3,
                "failureThreshold": 3,
            },
            "liveness": {
                "path": health_path,
                "port": internal_port,
                "initialDelaySeconds": 15,
                "periodSeconds": 10,
                "timeoutSeconds": 3,
                "failureThreshold": 3,
            },
        },
        "resources": {
            "requests": {
                "cpu": str(settings.DEFAULT_POD_CPU_REQUEST),
                "memory": str(settings.DEFAULT_POD_MEMORY_REQUEST),
            },
            "limits": {
                "cpu": str(settings.DEFAULT_POD_CPU_LIMIT),
                "memory": str(settings.DEFAULT_POD_MEMORY_LIMIT),
            },
        },
        "security_context": {
            "automountServiceAccountToken": False,
            "pod": {
                "runAsNonRoot": True,
                "runAsUser": 100,
                "runAsGroup": 101,
                "fsGroup": 101,
                "seccompProfileType": "RuntimeDefault",
            },
            "container": {
                "allowPrivilegeEscalation": False,
                "runAsNonRoot": True,
                "runAsUser": 100,
                "runAsGroup": 101,
                "capabilitiesDrop": ["ALL"],
            },
        },
        "labels": {
            MANAGED_BY_LABEL: MANAGED_BY_VALUE,
            APP_NAME_LABEL: svc_name,
            PART_OF_LABEL: str(project.name),
            PROJECT_ID_LABEL: str(project.id),
            SERVICE_ID_LABEL: str(service.id),
        },
        "annotations": {
            "kubedeploy.io/template-version": WORKLOAD_TEMPLATE_VERSION,
        },
        "service_config": {
            "type": "ClusterIP",
            "protocol": "TCP",
            "port": target_port,
            "target_port": internal_port,
            "annotations": {
                "prometheus.io/scrape": "true",
                "prometheus.io/path": "/metrics",
                "prometheus.io/port": str(internal_port),
                "kubedeploy.io/template-version": WORKLOAD_TEMPLATE_VERSION,
            },
        },
        "namespace": namespace,
        "service_name": svc_name,
    }


def render_deployment_manifest(
    project: "Project",
    service: "Service",
    image_tag: str,
    deployment_id: int,
    plain_env: dict[str, str],
    secret_keys: Iterable[str],
    snapshot: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    if not image_tag or not image_tag.strip():
        raise K8sValidationError("Deployment image_tag cannot be empty.")

    defaults = build_default_workload_contract(project, service)
    snap = snapshot if isinstance(snapshot, dict) else {}

    replicas = int(snap.get("replicas", defaults["replicas"]))
    if replicas < settings.MIN_REPLICAS or replicas > settings.MAX_REPLICAS:
        raise K8sValidationError(
            f"Replica count {replicas} outside [{settings.MIN_REPLICAS}, {settings.MAX_REPLICAS}]."
        )

    strategy = snap.get("strategy") if isinstance(snap.get("strategy"), dict) else defaults["strategy"]
    probes = snap.get("probes") if isinstance(snap.get("probes"), dict) else defaults["probes"]
    readiness = probes.get("readiness") if isinstance(probes.get("readiness"), dict) else defaults["probes"]["readiness"]
    liveness = probes.get("liveness") if isinstance(probes.get("liveness"), dict) else defaults["probes"]["liveness"]
    resources = snap.get("resources") if isinstance(snap.get("resources"), dict) else defaults["resources"]
    req_res = resources.get("requests") if isinstance(resources.get("requests"), dict) else defaults["resources"]["requests"]
    lim_res = resources.get("limits") if isinstance(resources.get("limits"), dict) else defaults["resources"]["limits"]
    sec_ctx = snap.get("security_context") if isinstance(snap.get("security_context"), dict) else defaults["security_context"]
    pod_sec = sec_ctx.get("pod") if isinstance(sec_ctx.get("pod"), dict) else defaults["security_context"]["pod"]
    ctr_sec = sec_ctx.get("container") if isinstance(sec_ctx.get("container"), dict) else defaults["security_context"]["container"]
    labels = {str(k): str(v) for k, v in (snap.get("labels") if isinstance(snap.get("labels"), dict) else defaults["labels"]).items()}
    annotations = {str(k): str(v) for k, v in (snap.get("annotations") if isinstance(snap.get("annotations"), dict) else defaults["annotations"]).items()}

    return _render_yaml_template(
        "deployment.yaml.j2",
        {
            "namespace": namespace,
            "service_name": svc_name,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "deployment_id": deployment_id,
            "replicas": replicas,
            "revision_history_limit": int(strategy.get("revisionHistoryLimit", 5)),
            "progress_deadline_seconds": int(strategy.get("progressDeadlineSeconds", defaults["strategy"]["progressDeadlineSeconds"])),
            "strategy_type": str(strategy.get("type", "RollingUpdate")),
            "strategy_max_surge": strategy.get("maxSurge", 1),
            "strategy_max_unavailable": strategy.get("maxUnavailable", 0),
            "image_tag": image_tag.strip(),
            "internal_port": int(snap.get("internal_port", defaults["internal_port"])),
            "secret_name": secret_resource_name(svc_name),
            "plain_env": dict(plain_env),
            "secret_keys": sorted(set(secret_keys)),
            "labels": labels,
            "annotations": annotations,
            "pod_automount_service_account_token": bool(sec_ctx.get("automountServiceAccountToken", False)),
            "pod_run_as_non_root": bool(pod_sec.get("runAsNonRoot", True)),
            "pod_run_as_user": int(pod_sec.get("runAsUser", 100)),
            "pod_run_as_group": int(pod_sec.get("runAsGroup", 101)),
            "pod_fs_group": int(pod_sec.get("fsGroup", 101)),
            "pod_seccomp_profile_type": str(pod_sec.get("seccompProfileType", "RuntimeDefault")),
            "container_allow_privilege_escalation": bool(ctr_sec.get("allowPrivilegeEscalation", False)),
            "container_run_as_non_root": bool(ctr_sec.get("runAsNonRoot", True)),
            "container_run_as_user": int(ctr_sec.get("runAsUser", 100)),
            "container_run_as_group": int(ctr_sec.get("runAsGroup", 101)),
            "container_capabilities_drop": list(ctr_sec.get("capabilitiesDrop", ["ALL"])),
            "cpu_request": str(req_res.get("cpu", defaults["resources"]["requests"]["cpu"])),
            "memory_request": str(req_res.get("memory", defaults["resources"]["requests"]["memory"])),
            "cpu_limit": str(lim_res.get("cpu", defaults["resources"]["limits"]["cpu"])),
            "memory_limit": str(lim_res.get("memory", defaults["resources"]["limits"]["memory"])),
            "readiness_path": str(readiness.get("path", defaults["health_path"])),
            "readiness_port": int(readiness.get("port", defaults["internal_port"])),
            "readiness_initial_delay": int(readiness.get("initialDelaySeconds", 5)),
            "readiness_period": int(readiness.get("periodSeconds", 5)),
            "readiness_timeout": int(readiness.get("timeoutSeconds", 3)),
            "readiness_failure_threshold": int(readiness.get("failureThreshold", 3)),
            "liveness_path": str(liveness.get("path", defaults["health_path"])),
            "liveness_port": int(liveness.get("port", defaults["internal_port"])),
            "liveness_initial_delay": int(liveness.get("initialDelaySeconds", 15)),
            "liveness_period": int(liveness.get("periodSeconds", 10)),
            "liveness_timeout": int(liveness.get("timeoutSeconds", 3)),
            "liveness_failure_threshold": int(liveness.get("failureThreshold", 3)),
        },
    )


def render_service_manifest(
    project: "Project",
    service: "Service",
    snapshot: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    defaults = build_default_workload_contract(project, service)
    snap = snapshot if isinstance(snapshot, dict) else {}
    svc_cfg = snap.get("service_config") if isinstance(snap.get("service_config"), dict) else defaults["service_config"]
    labels = {str(k): str(v) for k, v in (snap.get("labels") if isinstance(snap.get("labels"), dict) else defaults["labels"]).items()}
    svc_annotations = {
        str(k): str(v)
        for k, v in (
            svc_cfg.get("annotations")
            if isinstance(svc_cfg.get("annotations"), dict)
            else defaults["service_config"]["annotations"]
        ).items()
    }
    return _render_yaml_template(
        "service.yaml.j2",
        {
            "namespace": namespace,
            "service_name": svc_name,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "labels": labels,
            "service_annotations": svc_annotations,
            "service_type": str(svc_cfg.get("type", "ClusterIP")),
            "service_protocol": str(svc_cfg.get("protocol", "TCP")),
            "target_port": int(svc_cfg.get("port", snap.get("target_port", defaults["target_port"]))),
            "internal_port": int(svc_cfg.get("target_port", snap.get("internal_port", defaults["internal_port"]))),
        },
    )


def _format_api_exception(exc: ApiException, secret_values: Optional[Iterable[str]] = None) -> str:
    msg = f"Kubernetes API error ({exc.status}): {exc.reason or 'Unknown'}"
    return redact_secrets(msg, secret_values)


def ensure_namespace(
    project: "Project",
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Creates or verifies ownership of the project's managed Kubernetes Namespace."""
    manifest = render_namespace_manifest(project)
    namespace = manifest["metadata"]["name"]
    api = core_v1 or get_k8s_clients().core_v1

    try:
        existing = api.read_namespace(name=namespace, _request_timeout=timeout_sec)
        assert_resource_ownership(existing, "Namespace", project.id)
        return existing
    except ApiException as exc:
        if exc.status != 404:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

    try:
        return api.create_namespace(body=manifest, _request_timeout=timeout_sec)
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc


def upsert_service_secret(
    project: "Project",
    service: "Service",
    secret_env: dict[str, str],
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Applies a Kubernetes Secret strictly in memory without disk persistence or secret logging."""
    manifest = render_secret_manifest(project, service, secret_env)
    namespace = manifest["metadata"]["namespace"]
    sec_name = manifest["metadata"]["name"]
    api = core_v1 or get_k8s_clients().core_v1
    secret_vals = list(secret_env.values())

    try:
        existing = api.read_namespaced_secret(
            name=sec_name, namespace=namespace, _request_timeout=timeout_sec
        )
        assert_resource_ownership(existing, "Secret", project.id, service.id)
        _labels, rv, _name = _extract_metadata(existing)
        if rv:
            manifest["metadata"]["resourceVersion"] = rv
        return api.replace_namespaced_secret(
            name=sec_name,
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        if exc.status != 404:
            raise K8sDeploymentError(_format_api_exception(exc, secret_vals)) from exc

    try:
        return api.create_namespaced_secret(
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, secret_vals)) from exc
    finally:
        manifest.pop("data", None)


_BYTES_MULTIPLIERS: dict[str, int] = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "Pi": 1024**5,
    "K": 1000,
    "k": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
    "P": 1000**5,
}


def parse_k8s_quantity(raw_val: Any, *, kind: str) -> int:
    """Parses Kubernetes quantities into canonical integer units (millicores, bytes, or count)."""
    text = str(raw_val or "0").strip()
    if not text:
        return 0
    if kind == "cpu":
        if text.endswith("m"):
            return int(round(float(text[:-1])))
        return int(round(float(text) * 1000))
    if kind == "bytes":
        for suffix, mult in sorted(_BYTES_MULTIPLIERS.items(), key=lambda kv: -len(kv[0])):
            if text.endswith(suffix):
                return int(round(float(text[: -len(suffix)]) * mult))
        if text.endswith("m"):
            return max(0, int(float(text[:-1]) / 1000))
        return int(round(float(text)))
    return int(round(float(text)))


def _format_quota_quantity(val: int, kind: str) -> str:
    if kind == "cpu":
        return f"{val}m"
    if kind == "bytes":
        if val % (1024**3) == 0 and val > 0:
            return f"{val // (1024**3)}Gi"
        if val % (1024**2) == 0 and val > 0:
            return f"{val // (1024**2)}Mi"
        return f"{val}B"
    return str(val)


def _read_existing_or_none(read_fn: Any, *, name: str, namespace: str, timeout_sec: int) -> Any:
    try:
        return read_fn(name=name, namespace=namespace, _request_timeout=timeout_sec)
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise K8sDeploymentError(_format_api_exception(exc)) from exc


def validate_managed_db_quota(
    project: "Project",
    service: "Service",
    *,
    core_v1: Any = None,
    apps_v1: Any = None,
    timeout_sec: int = 15,
) -> None:
    """Validates ownership of existing resources and ResourceQuota headroom BEFORE mutating cluster/DB."""
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    db_svc_name = managed_db_service_name(svc_name)
    db_sec_name = managed_db_secret_name(svc_name)
    db_pvc_name = managed_db_pvc_name(svc_name)
    app_sec_name = secret_resource_name(svc_name)

    if core_v1 is None or apps_v1 is None:
        bundle = get_k8s_clients()
        core_v1 = core_v1 or bundle.core_v1
        apps_v1 = apps_v1 or bundle.apps_v1

    # Verify ownership of any pre-existing resources before quota/credential decisions.
    existing_db_sec = _read_existing_or_none(
        core_v1.read_namespaced_secret, name=db_sec_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_db_sec is not None:
        assert_managed_db_ownership(existing_db_sec, "Secret", project.id, service.id)

    existing_db_pvc = _read_existing_or_none(
        core_v1.read_namespaced_persistent_volume_claim,
        name=db_pvc_name,
        namespace=namespace,
        timeout_sec=timeout_sec,
    )
    if existing_db_pvc is not None:
        assert_managed_db_ownership(existing_db_pvc, "PersistentVolumeClaim", project.id, service.id)

    existing_db_svc = _read_existing_or_none(
        core_v1.read_namespaced_service, name=db_svc_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_db_svc is not None:
        assert_managed_db_ownership(existing_db_svc, "Service", project.id, service.id)

    existing_db_dep = _read_existing_or_none(
        apps_v1.read_namespaced_deployment, name=db_svc_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_db_dep is not None:
        assert_managed_db_ownership(existing_db_dep, "Deployment", project.id, service.id)

    existing_app_sec = _read_existing_or_none(
        core_v1.read_namespaced_secret, name=app_sec_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_app_sec is not None:
        assert_resource_ownership(existing_app_sec, "Secret", project.id, service.id)

    existing_app_svc = _read_existing_or_none(
        core_v1.read_namespaced_service, name=svc_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_app_svc is not None:
        assert_resource_ownership(existing_app_svc, "Service", project.id, service.id)

    existing_app_dep = _read_existing_or_none(
        apps_v1.read_namespaced_deployment, name=svc_name, namespace=namespace, timeout_sec=timeout_sec
    )
    if existing_app_dep is not None:
        assert_resource_ownership(existing_app_dep, "Deployment", project.id, service.id)

    list_quota_fn = getattr(core_v1, "list_namespaced_resource_quota", None)
    if not callable(list_quota_fn):
        return

    try:
        quota_list = list_quota_fn(namespace=namespace, _request_timeout=timeout_sec)
    except ApiException as exc:
        if exc.status == 404:
            return
        raise K8sDeploymentError(_format_api_exception(exc)) from exc

    quotas = getattr(quota_list, "items", None) or []
    if not quotas:
        return

    existing_db_replicas = int(getattr(getattr(existing_db_dep, "spec", None), "replicas", 0) or 0)
    db_pod_delta = max(0, 1 - existing_db_replicas)
    existing_app_replicas = int(getattr(getattr(existing_app_dep, "spec", None), "replicas", 0) or 0)
    target_app_replicas = int(getattr(service, "replicas", 1) or 1)
    # Include maxSurge=1 rolling-update surge capacity so rollouts cannot stall at quota limit.
    app_pod_delta = max(0, target_app_replicas + 1 - existing_app_replicas)

    storage_size = str(getattr(service, "db_storage_size", "512Mi") or "512Mi")
    deltas: dict[str, tuple[int, str]] = {
        "pods": (db_pod_delta + app_pod_delta, "count"),
        "persistentvolumeclaims": (1 if existing_db_pvc is None else 0, "count"),
        "requests.storage": (
            parse_k8s_quantity(storage_size, kind="bytes") if existing_db_pvc is None else 0,
            "bytes",
        ),
        "services": (
            (1 if existing_db_svc is None else 0) + (1 if existing_app_svc is None else 0),
            "count",
        ),
        "secrets": (
            (1 if existing_db_sec is None else 0) + (1 if existing_app_sec is None else 0),
            "count",
        ),
        "requests.cpu": (
            db_pod_delta * parse_k8s_quantity(DEFAULT_DB_CPU_REQUEST, kind="cpu")
            + app_pod_delta * parse_k8s_quantity(settings.DEFAULT_POD_CPU_REQUEST, kind="cpu"),
            "cpu",
        ),
        "limits.cpu": (
            db_pod_delta * parse_k8s_quantity(DEFAULT_DB_CPU_LIMIT, kind="cpu")
            + app_pod_delta * parse_k8s_quantity(settings.DEFAULT_POD_CPU_LIMIT, kind="cpu"),
            "cpu",
        ),
        "requests.memory": (
            db_pod_delta * parse_k8s_quantity(DEFAULT_DB_MEMORY_REQUEST, kind="bytes")
            + app_pod_delta * parse_k8s_quantity(settings.DEFAULT_POD_MEMORY_REQUEST, kind="bytes"),
            "bytes",
        ),
        "limits.memory": (
            db_pod_delta * parse_k8s_quantity(DEFAULT_DB_MEMORY_LIMIT, kind="bytes")
            + app_pod_delta * parse_k8s_quantity(settings.DEFAULT_POD_MEMORY_LIMIT, kind="bytes"),
            "bytes",
        ),
    }
    deltas["cpu"] = deltas["requests.cpu"]
    deltas["memory"] = deltas["requests.memory"]

    violations: list[str] = []
    for quota in quotas:
        status_obj = quota.get("status") if isinstance(quota, dict) else getattr(quota, "status", None)
        if not status_obj:
            continue
        hard_map = dict(
            (status_obj.get("hard") if isinstance(status_obj, dict) else getattr(status_obj, "hard", None)) or {}
        )
        used_map = dict(
            (status_obj.get("used") if isinstance(status_obj, dict) else getattr(status_obj, "used", None)) or {}
        )
        for key, (needed, unit_kind) in deltas.items():
            if needed <= 0 or key not in hard_map:
                continue
            hard_val = parse_k8s_quantity(hard_map[key], kind=unit_kind)
            used_val = parse_k8s_quantity(used_map.get(key, 0), kind=unit_kind)
            if used_val + needed > hard_val:
                violations.append(
                    f"{key} (needs {_format_quota_quantity(needed, unit_kind)}, "
                    f"used {_format_quota_quantity(used_val, unit_kind)} / "
                    f"hard {_format_quota_quantity(hard_val, unit_kind)})"
                )

    if violations:
        raise K8sDeploymentError(
            f"Namespace '{namespace}' lacks sufficient ResourceQuota for managed PostgreSQL "
            f"and service resources: {'; '.join(violations)}."
        )


def render_managed_db_secret_manifest(
    project: "Project",
    service: "Service",
    *,
    db_user: str,
    db_password: str,
    db_name: str,
) -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    encoded_secret_data: dict[str, str] = {}
    try:
        for key, plain_val in (
            ("POSTGRES_USER", db_user),
            ("POSTGRES_PASSWORD", db_password),
            ("POSTGRES_DB", db_name),
        ):
            encoded_secret_data[key] = base64.b64encode(plain_val.encode("utf-8")).decode("ascii")
        return _render_yaml_template(
            "db_secret.yaml.j2",
            {
                "db_secret_name": managed_db_secret_name(svc_name),
                "db_service_name": managed_db_service_name(svc_name),
                "namespace": namespace,
                "project_name": project.name,
                "project_id": project.id,
                "service_id": service.id,
                "encoded_secret_data": encoded_secret_data,
            },
        )
    finally:
        encoded_secret_data.clear()


def render_managed_db_pvc_manifest(project: "Project", service: "Service") -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    storage_size = str(getattr(service, "db_storage_size", "512Mi") or "512Mi")
    return _render_yaml_template(
        "db_pvc.yaml.j2",
        {
            "db_pvc_name": managed_db_pvc_name(svc_name),
            "db_service_name": managed_db_service_name(svc_name),
            "namespace": namespace,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "storage_size": storage_size,
        },
    )


def render_managed_db_service_manifest(project: "Project", service: "Service") -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    return _render_yaml_template(
        "db_service.yaml.j2",
        {
            "db_service_name": managed_db_service_name(svc_name),
            "namespace": namespace,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
        },
    )


def render_managed_db_deployment_manifest(
    project: "Project",
    service: "Service",
    *,
    db_image: str = DEFAULT_MANAGED_POSTGRES_IMAGE,
) -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    return _render_yaml_template(
        "db_deployment.yaml.j2",
        {
            "db_service_name": managed_db_service_name(svc_name),
            "db_secret_name": managed_db_secret_name(svc_name),
            "db_pvc_name": managed_db_pvc_name(svc_name),
            "namespace": namespace,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "db_image": db_image,
            "db_cpu_request": DEFAULT_DB_CPU_REQUEST,
            "db_cpu_limit": DEFAULT_DB_CPU_LIMIT,
            "db_memory_request": DEFAULT_DB_MEMORY_REQUEST,
            "db_memory_limit": DEFAULT_DB_MEMORY_LIMIT,
        },
    )


def upsert_managed_database_resources(
    project: "Project",
    service: "Service",
    *,
    db_user: str,
    db_password: str,
    db_name: str,
    core_v1: Any = None,
    apps_v1: Any = None,
    secret_values: Optional[Iterable[str]] = None,
    timeout_sec: int = 15,
) -> dict[str, Any]:
    """Idempotently provisions managed PostgreSQL Secret, PVC, Service, and Deployment.

    Existing PVCs belonging to this service are preserved verbatim (never deleted or shrunk).
    """
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    if core_v1 is None or apps_v1 is None:
        bundle = get_k8s_clients()
        core_v1 = core_v1 or bundle.core_v1
        apps_v1 = apps_v1 or bundle.apps_v1

    redact_vals = list(secret_values or []) + [db_password]

    pvc_manifest = render_managed_db_pvc_manifest(project, service)
    pvc_name = pvc_manifest["metadata"]["name"]
    try:
        existing_pvc = _read_existing_or_none(
            core_v1.read_namespaced_persistent_volume_claim,
            name=pvc_name,
            namespace=namespace,
            timeout_sec=timeout_sec,
        )
        if existing_pvc is not None:
            assert_managed_db_ownership(existing_pvc, "PersistentVolumeClaim", project.id, service.id)
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, redact_vals)) from exc

    secret_manifest = render_managed_db_secret_manifest(
        project, service, db_user=db_user, db_password=db_password, db_name=db_name
    )
    sec_name = secret_manifest["metadata"]["name"]
    try:
        existing_sec = _read_existing_or_none(
            core_v1.read_namespaced_secret, name=sec_name, namespace=namespace, timeout_sec=timeout_sec
        )
        if existing_pvc is not None:
            if existing_sec is None:
                raise K8sDeploymentError(
                    f"Existing PostgreSQL PVC '{pvc_name}' lacks matching DB Secret '{sec_name}'; "
                    "refusing to synthesize mismatched database credentials."
                )
            assert_managed_db_ownership(existing_sec, "Secret", project.id, service.id)
            raw_data = (
                existing_sec.get("data")
                if isinstance(existing_sec, dict)
                else getattr(existing_sec, "data", None)
            ) or {}
            decoded_matches = True
            for k, expected in (
                ("POSTGRES_USER", db_user),
                ("POSTGRES_PASSWORD", db_password),
                ("POSTGRES_DB", db_name),
            ):
                b64_val = raw_data.get(k)
                try:
                    decoded = base64.b64decode(b64_val).decode("utf-8") if b64_val else ""
                except Exception:
                    decoded = ""
                if decoded != expected:
                    decoded_matches = False
                    break
            if not decoded_matches:
                raise K8sDeploymentError(
                    f"Existing DB Secret '{sec_name}' credentials do not match stored DATABASE_URL "
                    f"for initialized PVC '{pvc_name}'; refusing to overwrite credentials."
                )
            sec_res = existing_sec
        elif existing_sec is not None:
            assert_managed_db_ownership(existing_sec, "Secret", project.id, service.id)
            _labels, rv, _name = _extract_metadata(existing_sec)
            if rv:
                secret_manifest["metadata"]["resourceVersion"] = rv
            sec_res = core_v1.replace_namespaced_secret(
                name=sec_name, namespace=namespace, body=secret_manifest, _request_timeout=timeout_sec
            )
        else:
            sec_res = core_v1.create_namespaced_secret(
                namespace=namespace, body=secret_manifest, _request_timeout=timeout_sec
            )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, redact_vals)) from exc
    finally:
        secret_manifest.pop("data", None)

    try:
        if existing_pvc is not None:
            pvc_res = existing_pvc
        else:
            pvc_res = core_v1.create_namespaced_persistent_volume_claim(
                namespace=namespace, body=pvc_manifest, _request_timeout=timeout_sec
            )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, redact_vals)) from exc

    svc_manifest = render_managed_db_service_manifest(project, service)
    db_svc_name = svc_manifest["metadata"]["name"]
    try:
        existing_svc = _read_existing_or_none(
            core_v1.read_namespaced_service, name=db_svc_name, namespace=namespace, timeout_sec=timeout_sec
        )
        if existing_svc is not None:
            assert_managed_db_ownership(existing_svc, "Service", project.id, service.id)
            svc_res = core_v1.patch_namespaced_service(
                name=db_svc_name, namespace=namespace, body=svc_manifest, _request_timeout=timeout_sec
            )
        else:
            svc_res = core_v1.create_namespaced_service(
                namespace=namespace, body=svc_manifest, _request_timeout=timeout_sec
            )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, redact_vals)) from exc

    dep_manifest = render_managed_db_deployment_manifest(project, service)
    db_dep_name = dep_manifest["metadata"]["name"]
    try:
        existing_dep = _read_existing_or_none(
            apps_v1.read_namespaced_deployment, name=db_dep_name, namespace=namespace, timeout_sec=timeout_sec
        )
        if existing_dep is not None:
            assert_managed_db_ownership(existing_dep, "Deployment", project.id, service.id)
            dep_res = apps_v1.patch_namespaced_deployment(
                name=db_dep_name, namespace=namespace, body=dep_manifest, _request_timeout=timeout_sec
            )
        else:
            dep_res = apps_v1.create_namespaced_deployment(
                namespace=namespace, body=dep_manifest, _request_timeout=timeout_sec
            )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, redact_vals)) from exc

    return {
        "secret": sec_res,
        "pvc": pvc_res,
        "service": svc_res,
        "deployment": dep_res,
        "db_service_name": db_svc_name,
        "db_pvc_name": pvc_name,
        "db_secret_name": sec_name,
        "service_name": svc_name,
    }


def wait_for_managed_database_ready(
    project: "Project",
    service: "Service",
    *,
    apps_v1: Any = None,
    core_v1: Any = None,
    timeout_sec: Optional[int] = None,
    poll_interval_sec: float = 2.0,
    log_writer: Optional[BoundedLogWriter] = None,
) -> Any:
    """Waits for the managed PostgreSQL Deployment and pg_isready pod readiness probe."""
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    db_dep_name = managed_db_service_name(svc_name)
    if apps_v1 is None or core_v1 is None:
        bundle = get_k8s_clients()
        apps_v1 = apps_v1 or bundle.apps_v1
        core_v1 = core_v1 or bundle.core_v1

    max_wait = int(timeout_sec if timeout_sec is not None else settings.K8S_ROLLOUT_TIMEOUT_SEC)
    deadline = time.monotonic() + max_wait
    selector = f"{DB_FOR_SERVICE_ID_LABEL}={service.id},{APP_NAME_LABEL}={db_dep_name}"

    if log_writer:
        log_writer.write_line(
            f"Waiting for managed PostgreSQL '{db_dep_name}' in '{namespace}' to become ready (timeout={max_wait}s)..."
        )

    while True:
        try:
            dep = apps_v1.read_namespaced_deployment(
                name=db_dep_name, namespace=namespace, _request_timeout=15
            )
        except ApiException as exc:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

        assert_managed_db_ownership(dep, "Deployment", project.id, service.id)
        meta = getattr(dep, "metadata", None)
        status = getattr(dep, "status", None)
        generation = getattr(meta, "generation", 1) or 1
        observed_gen = getattr(status, "observed_generation", 0) or 0
        updated = getattr(status, "updated_replicas", 0) or 0
        ready = getattr(status, "ready_replicas", 0) or 0
        available = getattr(status, "available_replicas", 0) or 0

        raw_pod_items: Any = None
        pod_items: list[Any] = []
        try:
            pod_list = core_v1.list_namespaced_pod(
                namespace=namespace, label_selector=selector, _request_timeout=15
            )
            raw_pod_items = getattr(pod_list, "items", None)
            if isinstance(raw_pod_items, (list, tuple)):
                pod_items = list(raw_pod_items)
                fatal = _detect_fatal_pod_error(
                    pod_items, deployment_id=None, project_id=project.id, service_id=service.id
                )
                if fatal is not None:
                    _err_cls, fatal_err = fatal
                    err_msg = f"Managed PostgreSQL pod failure: {fatal_err}"
                    if log_writer:
                        log_writer.write_line(f"ERROR: {err_msg}")
                    raise K8sDeploymentError(err_msg)
        except ApiException:
            pass

        dep_ready = (
            observed_gen >= generation and updated >= 1 and ready >= 1 and available >= 1
        )
        pods_verified = True
        if isinstance(raw_pod_items, (list, tuple)):
            verified = 0
            for pod in pod_items:
                p_meta = getattr(pod, "metadata", None)
                p_labels = dict(getattr(p_meta, "labels", None) or {})
                if (
                    not _is_owned_by_service_if_labeled(p_labels, project.id, service.id)
                    or p_labels.get(DB_FOR_SERVICE_ID_LABEL) != str(service.id)
                    or p_labels.get(COMPONENT_LABEL) != DB_COMPONENT_VALUE
                ):
                    continue
                p_status = getattr(pod, "status", None)
                if getattr(p_status, "phase", None) != "Running":
                    continue
                statuses = getattr(p_status, "container_statuses", None) or []
                if statuses and all(bool(getattr(cs, "ready", False)) for cs in statuses):
                    verified += 1
            pods_verified = verified >= 1

        if dep_ready and pods_verified:
            if log_writer:
                log_writer.write_line(
                    f"Managed PostgreSQL '{db_dep_name}' is ready in '{namespace}'."
                )
            return dep

        deadline_exceeded = _detect_progress_deadline_exceeded(dep)
        if deadline_exceeded is not None:
            err_msg = (
                f"Managed PostgreSQL '{db_dep_name}' exceeded ProgressDeadlineSeconds: {deadline_exceeded}"
            )
            if log_writer:
                log_writer.write_line(f"ERROR: {err_msg}")
            raise K8sDeploymentError(err_msg)

        if time.monotonic() >= deadline:
            err_msg = (
                f"Timed out after {max_wait}s waiting for managed PostgreSQL '{db_dep_name}' in '{namespace}' "
                f"(ready={ready}/1, updated={updated}, available={available})."
            )
            if log_writer:
                log_writer.write_line(f"ERROR: {err_msg}")
            raise K8sDeploymentError(err_msg)

        time.sleep(poll_interval_sec)


def upsert_service_deployment(
    project: "Project",
    service: "Service",
    image_tag: str,
    deployment_id: int,
    plain_env: dict[str, str],
    secret_keys: Iterable[str],
    snapshot: Optional[dict[str, Any]] = None,
    apps_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Creates or updates the managed Kubernetes Deployment for a microservice."""
    manifest = render_deployment_manifest(
        project=project,
        service=service,
        image_tag=image_tag,
        deployment_id=deployment_id,
        plain_env=plain_env,
        secret_keys=secret_keys,
        snapshot=snapshot,
    )
    namespace = manifest["metadata"]["namespace"]
    dep_name = manifest["metadata"]["name"]
    api = apps_v1 or get_k8s_clients().apps_v1

    try:
        existing = api.read_namespaced_deployment(
            name=dep_name, namespace=namespace, _request_timeout=timeout_sec
        )
        assert_resource_ownership(existing, "Deployment", project.id, service.id)
        _labels, rv, _name = _extract_metadata(existing)
        if rv:
            manifest["metadata"]["resourceVersion"] = rv
        return api.replace_namespaced_deployment(
            name=dep_name,
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        if exc.status != 404:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

    try:
        return api.create_namespaced_deployment(
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc


def upsert_kubernetes_service(
    project: "Project",
    service: "Service",
    snapshot: Optional[dict[str, Any]] = None,
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Creates or patches the managed ClusterIP Service for a microservice."""
    manifest = render_service_manifest(project, service, snapshot=snapshot)
    namespace = manifest["metadata"]["namespace"]
    svc_name = manifest["metadata"]["name"]
    api = core_v1 or get_k8s_clients().core_v1

    try:
        existing = api.read_namespaced_service(
            name=svc_name, namespace=namespace, _request_timeout=timeout_sec
        )
        assert_resource_ownership(existing, "Service", project.id, service.id)
        return api.patch_namespaced_service(
            name=svc_name,
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        if exc.status != 404:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

    try:
        return api.create_namespaced_service(
            namespace=namespace,
            body=manifest,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc


def _service_label_selector(service: "Service") -> str:
    clean_name = validate_service_k8s_name(service.name)
    return f"{SERVICE_ID_LABEL}={service.id},{APP_NAME_LABEL}={clean_name}"


def _is_owned_by_service_if_labeled(
    labels: dict[str, str], project_id: int, service_id: int
) -> bool:
    """Checks ownership labels when present so foreign pods never spoof status."""
    managed_by = labels.get(MANAGED_BY_LABEL)
    if managed_by is not None and managed_by != MANAGED_BY_VALUE:
        return False
    proj_val = labels.get(PROJECT_ID_LABEL)
    if proj_val is not None and proj_val != str(project_id):
        return False
    svc_val = labels.get(SERVICE_ID_LABEL)
    if svc_val is not None and svc_val != str(service_id):
        return False
    return True


def _extract_pod_container_image(pod: Any) -> Optional[str]:
    spec = getattr(pod, "spec", None)
    containers = getattr(spec, "containers", None)
    if isinstance(containers, (list, tuple)) and containers:
        img = getattr(containers[0], "image", None)
        if isinstance(img, str) and img.strip():
            return img.strip()
    status = getattr(pod, "status", None)
    statuses = getattr(status, "container_statuses", None)
    if isinstance(statuses, (list, tuple)) and statuses:
        img = getattr(statuses[0], "image", None)
        if isinstance(img, str) and img.strip():
            return img.strip()
    return None


def _count_verified_ready_target_pods(
    pods: list[Any],
    project_id: int,
    service_id: int,
    deployment_id: Optional[int],
    expected_image: Optional[str],
) -> int:
    """Counts Running & Ready pods strictly matching ownership, deployment_id, and expected_image."""
    ready_count = 0
    clean_expected_img = expected_image.strip() if expected_image else None
    for pod in pods:
        meta = getattr(pod, "metadata", None)
        labels = dict(getattr(meta, "labels", None) or {})
        if not _is_owned_by_service_if_labeled(labels, project_id, service_id):
            continue
        if deployment_id is not None and labels.get(DEPLOYMENT_ID_LABEL) != str(deployment_id):
            continue
        if clean_expected_img:
            pod_image = _extract_pod_container_image(pod)
            if pod_image != clean_expected_img:
                continue
        status = getattr(pod, "status", None)
        if getattr(status, "phase", None) != "Running":
            continue
        statuses = getattr(status, "container_statuses", None)
        if not isinstance(statuses, (list, tuple)) or not statuses:
            continue
        if all(bool(getattr(cs, "ready", False)) for cs in statuses):
            ready_count += 1
    return ready_count


def _detect_progress_deadline_exceeded(dep: Any) -> Optional[str]:
    status = getattr(dep, "status", None)
    conditions = getattr(status, "conditions", None)
    if not isinstance(conditions, (list, tuple)):
        return None
    for cond in conditions:
        if (
            getattr(cond, "type", None) == "Progressing"
            and getattr(cond, "status", None) == "False"
            and getattr(cond, "reason", None) == "ProgressDeadlineExceeded"
        ):
            msg = getattr(cond, "message", "") or "Deployment exceeded progressDeadlineSeconds."
            return str(msg)[:300]
    return None


def _detect_fatal_pod_error(
    pods: list[Any],
    deployment_id: Optional[int],
    project_id: Optional[int] = None,
    service_id: Optional[int] = None,
) -> Optional[tuple[type[RuntimeError], str]]:
    """Classifies pre-start config/image errors as K8sDeploymentError and runtime crashes as K8sRolloutError."""
    for pod in pods:
        meta = getattr(pod, "metadata", None)
        labels = dict(getattr(meta, "labels", None) or {})
        if (
            project_id is not None
            and service_id is not None
            and not _is_owned_by_service_if_labeled(labels, project_id, service_id)
        ):
            continue
        if deployment_id is not None and labels.get(DEPLOYMENT_ID_LABEL) != str(deployment_id):
            continue
        status = getattr(pod, "status", None)
        statuses = getattr(status, "container_statuses", None) or []
        for cs in statuses:
            state = getattr(cs, "state", None)
            waiting = getattr(state, "waiting", None) if state else None
            reason = getattr(waiting, "reason", None) if waiting else None
            if not reason:
                continue
            message = getattr(waiting, "message", "") or ""
            pod_name = getattr(meta, "name", "unknown-pod")
            detail = f"Pod '{pod_name}' failed with {reason}: {message[:200]}".strip()
            if reason in DEPLOYMENT_CONFIG_WAIT_REASONS:
                return K8sDeploymentError, detail
            if reason in HEALTH_CHECK_WAIT_REASONS:
                return K8sRolloutError, detail
    return None


def _has_started_target_workload(
    pods: list[Any], deployment_id: Optional[int], updated: int, target_replicas: int
) -> bool:
    if updated < target_replicas:
        return False
    for pod in pods:
        meta = getattr(pod, "metadata", None)
        labels = dict(getattr(meta, "labels", None) or {})
        if deployment_id is not None and labels.get(DEPLOYMENT_ID_LABEL) != str(deployment_id):
            continue
        status = getattr(pod, "status", None)
        if getattr(status, "phase", None) != "Running":
            continue
        for cs in (getattr(status, "container_statuses", None) or []):
            if bool(getattr(cs, "started", False)) or (
                getattr(getattr(cs, "state", None), "running", None) is not None
            ):
                return True
    return False


def wait_for_deployment_rollout(
    project: "Project",
    service: "Service",
    target_replicas: int,
    deployment_id: Optional[int] = None,
    expected_image: Optional[str] = None,
    apps_v1: Any = None,
    core_v1: Any = None,
    timeout_sec: Optional[int] = None,
    poll_interval_sec: float = 2.0,
    log_writer: Optional[BoundedLogWriter] = None,
) -> Any:
    """Polls Deployment rollout status and owned Pods until verified target pods satisfy target_replicas."""
    namespace = validate_managed_namespace(project.namespace)
    dep_name = validate_service_k8s_name(service.name)
    if apps_v1 is None or core_v1 is None:
        bundle = get_k8s_clients()
        apps_v1 = apps_v1 or bundle.apps_v1
        core_v1 = core_v1 or bundle.core_v1

    max_wait = timeout_sec if timeout_sec is not None else settings.K8S_ROLLOUT_TIMEOUT_SEC
    deadline = time.monotonic() + max_wait
    selector = _service_label_selector(service)
    clean_expected_image = expected_image.strip() if expected_image else None

    while True:
        try:
            dep = apps_v1.read_namespaced_deployment(
                name=dep_name, namespace=namespace, _request_timeout=15
            )
            assert_resource_ownership(dep, "Deployment", project.id, service.id)
        except ApiException as exc:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

        meta = getattr(dep, "metadata", None)
        annotations = getattr(meta, "annotations", None)
        if (
            deployment_id is not None
            and isinstance(annotations, dict)
            and DEPLOYMENT_ID_LABEL in annotations
            and annotations.get(DEPLOYMENT_ID_LABEL) != str(deployment_id)
        ):
            raise K8sDeploymentError(
                f"Deployment '{dep_name}' annotation drifted to deployment-id={annotations.get(DEPLOYMENT_ID_LABEL)} "
                f"(expected {deployment_id})."
            )

        dep_spec = getattr(dep, "spec", None)
        spec_replicas = getattr(dep_spec, "replicas", None)
        if isinstance(spec_replicas, int) and spec_replicas != target_replicas:
            raise K8sDeploymentError(
                f"Deployment '{dep_name}' spec.replicas={spec_replicas} does not match expected {target_replicas}."
            )

        if clean_expected_image:
            tpl = getattr(dep_spec, "template", None)
            tpl_spec = getattr(tpl, "spec", None)
            tpl_containers = getattr(tpl_spec, "containers", None)
            if isinstance(tpl_containers, (list, tuple)) and tpl_containers:
                actual_dep_img = getattr(tpl_containers[0], "image", None)
                if actual_dep_img != clean_expected_image:
                    raise K8sDeploymentError(
                        f"Deployment '{dep_name}' image '{actual_dep_img}' does not match expected '{clean_expected_image}'."
                    )

        status = getattr(dep, "status", None)
        generation = getattr(meta, "generation", 1) or 1
        observed_gen = getattr(status, "observed_generation", 0) or 0
        updated = getattr(status, "updated_replicas", 0) or 0
        ready = getattr(status, "ready_replicas", 0) or 0
        available = getattr(status, "available_replicas", 0) or 0

        raw_pod_items: Any = None
        pod_items: list[Any] = []
        try:
            pod_list = core_v1.list_namespaced_pod(
                namespace=namespace, label_selector=selector, _request_timeout=15
            )
            raw_pod_items = getattr(pod_list, "items", None)
            if isinstance(raw_pod_items, (list, tuple)):
                pod_items = list(raw_pod_items)
                fatal = _detect_fatal_pod_error(
                    pod_items, deployment_id, project_id=project.id, service_id=service.id
                )
                if fatal is not None:
                    err_cls, fatal_err = fatal
                    if log_writer:
                        log_writer.write_line(f"ERROR: {fatal_err}")
                    raise err_cls(fatal_err)
        except ApiException:
            pass

        dep_counts_ready = (
            observed_gen >= generation
            and updated >= target_replicas
            and ready >= target_replicas
            and available >= target_replicas
        )

        pods_verified = True
        if isinstance(raw_pod_items, (list, tuple)):
            verified_target_pods = _count_verified_ready_target_pods(
                pod_items,
                project_id=project.id,
                service_id=service.id,
                deployment_id=deployment_id,
                expected_image=clean_expected_image,
            )
            pods_verified = verified_target_pods >= target_replicas

        if dep_counts_ready and pods_verified:
            if log_writer:
                log_writer.write_line(
                    f"Rollout verified: {ready}/{target_replicas} ready pods in '{namespace}'."
                )
            return dep

        deadline_exceeded = _detect_progress_deadline_exceeded(dep)
        if deadline_exceeded is not None:
            workload_started = _has_started_target_workload(
                pod_items, deployment_id, updated, target_replicas
            )
            err_msg = f"Deployment '{dep_name}' reported ProgressDeadlineExceeded: {deadline_exceeded}"
            if log_writer:
                log_writer.write_line(f"ERROR: {err_msg}")
            if workload_started:
                raise K8sRolloutError(err_msg)
            raise K8sDeploymentError(err_msg)

        if time.monotonic() >= deadline:
            workload_started = _has_started_target_workload(
                pod_items, deployment_id, updated, target_replicas
            )
            err_msg = (
                f"Rollout timed out after {max_wait}s for '{dep_name}' in '{namespace}' "
                f"(ready={ready}/{target_replicas}, updated={updated}, available={available})."
            )
            if log_writer:
                log_writer.write_line(f"ERROR: {err_msg}")
            if workload_started:
                raise K8sRolloutError(err_msg)
            raise K8sDeploymentError(err_msg)

        time.sleep(poll_interval_sec)


def scale_service_deployment(
    project: "Project",
    service: "Service",
    replicas: int,
    apps_v1: Any = None,
    core_v1: Any = None,
    timeout_sec: Optional[int] = None,
    poll_interval_sec: float = 2.0,
) -> Any:
    """Scales a KubeDeploy-owned Kubernetes Deployment and verifies readiness."""
    if replicas < settings.MIN_REPLICAS or replicas > settings.MAX_REPLICAS:
        raise K8sValidationError(
            f"Replicas must be between {settings.MIN_REPLICAS} and {settings.MAX_REPLICAS}."
        )
    namespace = validate_managed_namespace(project.namespace)
    dep_name = validate_service_k8s_name(service.name)
    if apps_v1 is None or core_v1 is None:
        bundle = get_k8s_clients()
        apps_v1 = apps_v1 or bundle.apps_v1
        core_v1 = core_v1 or bundle.core_v1

    try:
        existing = apps_v1.read_namespaced_deployment(
            name=dep_name, namespace=namespace, _request_timeout=15
        )
        assert_resource_ownership(existing, "Deployment", project.id, service.id)
        apps_v1.patch_namespaced_deployment_scale(
            name=dep_name,
            namespace=namespace,
            body={"spec": {"replicas": replicas}},
            _request_timeout=15,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc

    return wait_for_deployment_rollout(
        project=project,
        service=service,
        target_replicas=replicas,
        apps_v1=apps_v1,
        core_v1=core_v1,
        timeout_sec=timeout_sec,
        poll_interval_sec=poll_interval_sec,
    )


def restart_service_deployment(
    project: "Project",
    service: "Service",
    apps_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Triggers a rolling restart on a KubeDeploy-owned Deployment via pod template annotation."""
    namespace = validate_managed_namespace(project.namespace)
    dep_name = validate_service_k8s_name(service.name)
    api = apps_v1 or get_k8s_clients().apps_v1
    restarted_at = datetime.now(timezone.utc).isoformat()

    try:
        existing = api.read_namespaced_deployment(
            name=dep_name, namespace=namespace, _request_timeout=timeout_sec
        )
        assert_resource_ownership(existing, "Deployment", project.id, service.id)
        return api.patch_namespaced_deployment(
            name=dep_name,
            namespace=namespace,
            body={
                "spec": {
                    "template": {
                        "metadata": {
                            "annotations": {"kubedeploy.io/restartedAt": restarted_at}
                        }
                    }
                }
            },
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc


def get_service_pods(
    project: "Project",
    service: "Service",
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> list[PodStatusResponse]:
    """Lists runtime status of Pods owned by the target microservice."""
    namespace = validate_managed_namespace(project.namespace)
    selector = _service_label_selector(service)
    api = core_v1 or get_k8s_clients().core_v1

    try:
        pod_list = api.list_namespaced_pod(
            namespace=namespace, label_selector=selector, _request_timeout=timeout_sec
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc)) from exc

    results: list[PodStatusResponse] = []
    for pod in getattr(pod_list, "items", None) or []:
        meta = getattr(pod, "metadata", None)
        labels = dict(getattr(meta, "labels", None) or {})
        if (
            labels.get(MANAGED_BY_LABEL) != MANAGED_BY_VALUE
            or labels.get(PROJECT_ID_LABEL) != str(project.id)
            or labels.get(SERVICE_ID_LABEL) != str(service.id)
        ):
            continue

        status = getattr(pod, "status", None)
        spec = getattr(pod, "spec", None)
        container_statuses = getattr(status, "container_statuses", None) or []
        containers = getattr(spec, "containers", None) or []
        pod_image = None
        if containers:
            pod_image = getattr(containers[0], "image", None)
        if not pod_image and container_statuses:
            pod_image = getattr(container_statuses[0], "image", None)

        ready = bool(container_statuses) and all(
            bool(getattr(cs, "ready", False)) for cs in container_statuses
        )
        restart_count = sum(int(getattr(cs, "restart_count", 0) or 0) for cs in container_statuses)

        results.append(
            PodStatusResponse(
                name=getattr(meta, "name", "unknown"),
                phase=getattr(status, "phase", None) or "Unknown",
                ready=ready,
                restart_count=restart_count,
                node_name=getattr(spec, "node_name", None),
                pod_ip=getattr(status, "pod_ip", None),
                created_at=getattr(meta, "creation_timestamp", None),
                image=pod_image,
            )
        )
    return results


def get_cluster_health(
    core_v1: Any = None,
    timeout_sec: int = 3,
) -> ClusterHealthResponse:
    """Read-only probe checking real Kubernetes API server connectivity and node readiness."""
    cluster_name = settings.KIND_CLUSTER_NAME
    try:
        api = core_v1 or get_k8s_clients().core_v1
        node_list = api.list_node(_request_timeout=timeout_sec)
        nodes = getattr(node_list, "items", None) or []
        if not nodes:
            return ClusterHealthResponse(
                cluster_name=cluster_name,
                connected=True,
                node_ready=False,
                error="Kubernetes API reachable, but no nodes returned.",
            )
        node = nodes[0]
        meta = getattr(node, "metadata", None)
        status = getattr(node, "status", None)
        conditions = getattr(status, "conditions", None) or []
        node_ready = any(
            getattr(cond, "type", None) == "Ready" and getattr(cond, "status", None) == "True"
            for cond in conditions
        )
        node_info = getattr(status, "node_info", None)
        return ClusterHealthResponse(
            cluster_name=cluster_name,
            connected=True,
            kubernetes_version=getattr(node_info, "kubelet_version", None),
            node_name=getattr(meta, "name", None),
            node_ready=node_ready,
            error=None if node_ready else "Kubernetes node reported NotReady condition.",
        )
    except (ApiException, K8sDeploymentError, Exception) as exc:
        detail = _format_api_exception(exc) if isinstance(exc, ApiException) else str(exc)
        return ClusterHealthResponse(
            cluster_name=cluster_name,
            connected=False,
            node_ready=False,
            error=redact_secrets(detail)[:300],
        )


def get_service_runtime_status(
    project: "Project",
    service: "Service",
    apps_v1: Any = None,
    core_v1: Any = None,
    timeout_sec: int = 5,
) -> ServiceRuntimeResponse:
    """Derives true microservice runtime status directly from Kubernetes Deployment and Pods."""
    namespace = validate_managed_namespace(project.namespace)
    dep_name = validate_service_k8s_name(service.name)
    try:
        if apps_v1 is None or core_v1 is None:
            bundle = get_k8s_clients()
            apps_v1 = apps_v1 or bundle.apps_v1
            core_v1 = core_v1 or bundle.core_v1
    except K8sDeploymentError as exc:
        return ServiceRuntimeResponse(
            service_id=service.id,
            namespace=namespace,
            cluster_reachable=False,
            deployed=False,
            runtime_status="CLUSTER_UNREACHABLE",
            error=str(exc),
        )

    try:
        dep = apps_v1.read_namespaced_deployment(
            name=dep_name, namespace=namespace, _request_timeout=timeout_sec
        )
        assert_resource_ownership(dep, "Deployment", project.id, service.id)
    except ApiException as exc:
        if exc.status == 404:
            return ServiceRuntimeResponse(
                service_id=service.id,
                namespace=namespace,
                cluster_reachable=True,
                deployed=False,
                runtime_status="NOT_DEPLOYED",
            )
        return ServiceRuntimeResponse(
            service_id=service.id,
            namespace=namespace,
            cluster_reachable=False,
            deployed=False,
            runtime_status="CLUSTER_UNREACHABLE",
            error=_format_api_exception(exc),
        )
    except K8sOwnershipError as exc:
        return ServiceRuntimeResponse(
            service_id=service.id,
            namespace=namespace,
            cluster_reachable=True,
            deployed=False,
            runtime_status="OWNERSHIP_MISMATCH",
            error=str(exc),
        )
    except Exception as exc:
        return ServiceRuntimeResponse(
            service_id=service.id,
            namespace=namespace,
            cluster_reachable=False,
            deployed=False,
            runtime_status="CLUSTER_UNREACHABLE",
            error=redact_secrets(str(exc))[:300],
        )

    spec = getattr(dep, "spec", None)
    status = getattr(dep, "status", None)
    desired = int(getattr(spec, "replicas", 0) or 0)
    ready = int(getattr(status, "ready_replicas", 0) or 0)
    available = int(getattr(status, "available_replicas", 0) or 0)
    updated = int(getattr(status, "updated_replicas", 0) or 0)

    tpl = getattr(spec, "template", None)
    tpl_spec = getattr(tpl, "spec", None) if tpl else None
    containers = getattr(tpl_spec, "containers", None) or []
    running_image = getattr(containers[0], "image", None) if containers else None

    pods = get_service_pods(project, service, core_v1=core_v1, timeout_sec=timeout_sec)
    is_running = desired > 0 and ready >= desired and any(p.ready and p.phase == "Running" for p in pods)

    return ServiceRuntimeResponse(
        service_id=service.id,
        namespace=namespace,
        cluster_reachable=True,
        deployed=True,
        runtime_status="RUNNING" if is_running else "DEGRADED",
        desired_replicas=desired,
        ready_replicas=ready,
        available_replicas=available,
        updated_replicas=updated,
        running_image=running_image,
        pods=pods,
    )


def get_service_pod_logs(
    project: "Project",
    service: "Service",
    pod_name: Optional[str] = None,
    tail_lines: int = 200,
    secret_values: Optional[Iterable[str]] = None,
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> tuple[str, str]:
    """Reads bounded, redacted logs from a Pod strictly owned by the target microservice."""
    namespace = validate_managed_namespace(project.namespace)
    api = core_v1 or get_k8s_clients().core_v1
    bounded_lines = max(1, min(int(tail_lines), 500))

    pods = get_service_pods(project, service, core_v1=api, timeout_sec=timeout_sec)
    if not pods:
        raise K8sDeploymentError(
            f"No running or managed pods found for service '{service.name}' in '{namespace}'."
        )

    if pod_name is not None:
        owned_names = {p.name for p in pods}
        if pod_name not in owned_names:
            raise K8sOwnershipError(
                f"Pod '{pod_name}' is not owned by service '{service.name}' in namespace '{namespace}'."
            )
        selected_pod = pod_name
    else:
        ready_pods = [p for p in pods if p.ready]
        selected_pod = (ready_pods[0] if ready_pods else pods[0]).name

    try:
        raw_log = api.read_namespaced_pod_log(
            name=selected_pod,
            namespace=namespace,
            tail_lines=bounded_lines,
            _request_timeout=timeout_sec,
        )
    except ApiException as exc:
        raise K8sDeploymentError(_format_api_exception(exc, secret_values)) from exc

    return selected_pod, redact_secrets(raw_log or "", secret_values)
