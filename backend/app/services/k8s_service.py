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
APP_NAME_LABEL = "app.kubernetes.io/name"
PART_OF_LABEL = "app.kubernetes.io/part-of"
PROJECT_ID_LABEL = "kubedeploy.io/project-id"
SERVICE_ID_LABEL = "kubedeploy.io/service-id"
DEPLOYMENT_ID_LABEL = "kubedeploy.io/deployment-id"

RESERVED_NAMESPACES = frozenset(
    {"default", "kube-system", "kube-public", "kube-node-lease", "local-path-storage"}
)
PROJECT_NAMESPACE_REGEX = re.compile(r"^proj-[a-z0-9](?:[a-z0-9-]{0,46}[a-z0-9])?$")
SERVICE_K8S_NAME_REGEX = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$")
DEPLOYMENT_CONFIG_WAIT_REASONS = frozenset(
    {
        "ImagePullBackOff",
        "ErrImagePull",
        "ErrImageNeverPull",
        "CreateContainerConfigError",
        "InvalidImageName",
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


def render_deployment_manifest(
    project: "Project",
    service: "Service",
    image_tag: str,
    deployment_id: int,
    plain_env: dict[str, str],
    secret_keys: Iterable[str],
) -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    if not image_tag or not image_tag.strip():
        raise K8sValidationError("Deployment image_tag cannot be empty.")
    if service.replicas < settings.MIN_REPLICAS or service.replicas > settings.MAX_REPLICAS:
        raise K8sValidationError(
            f"Replica count {service.replicas} outside [{settings.MIN_REPLICAS}, {settings.MAX_REPLICAS}]."
        )

    return _render_yaml_template(
        "deployment.yaml.j2",
        {
            "namespace": namespace,
            "service_name": svc_name,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "deployment_id": deployment_id,
            "replicas": service.replicas,
            "image_tag": image_tag.strip(),
            "internal_port": service.internal_port,
            "health_path": service.health_path,
            "secret_name": secret_resource_name(svc_name),
            "plain_env": dict(plain_env),
            "secret_keys": sorted(set(secret_keys)),
            "cpu_request": settings.DEFAULT_POD_CPU_REQUEST,
            "memory_request": settings.DEFAULT_POD_MEMORY_REQUEST,
            "cpu_limit": settings.DEFAULT_POD_CPU_LIMIT,
            "memory_limit": settings.DEFAULT_POD_MEMORY_LIMIT,
        },
    )


def render_service_manifest(project: "Project", service: "Service") -> dict[str, Any]:
    namespace = validate_managed_namespace(project.namespace)
    svc_name = validate_service_k8s_name(service.name)
    return _render_yaml_template(
        "service.yaml.j2",
        {
            "namespace": namespace,
            "service_name": svc_name,
            "project_name": project.name,
            "project_id": project.id,
            "service_id": service.id,
            "target_port": service.target_port,
            "internal_port": service.internal_port,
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


def upsert_service_deployment(
    project: "Project",
    service: "Service",
    image_tag: str,
    deployment_id: int,
    plain_env: dict[str, str],
    secret_keys: Iterable[str],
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
    core_v1: Any = None,
    timeout_sec: int = 15,
) -> Any:
    """Creates or patches the managed ClusterIP Service for a microservice."""
    manifest = render_service_manifest(project, service)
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


def _detect_fatal_pod_error(
    pods: list[Any], deployment_id: Optional[int]
) -> Optional[tuple[type[RuntimeError], str]]:
    """Classifies pre-start config/image errors as K8sDeploymentError and runtime crashes as K8sRolloutError."""
    for pod in pods:
        meta = getattr(pod, "metadata", None)
        labels = dict(getattr(meta, "labels", None) or {})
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


def wait_for_deployment_rollout(
    project: "Project",
    service: "Service",
    target_replicas: int,
    deployment_id: Optional[int] = None,
    apps_v1: Any = None,
    core_v1: Any = None,
    timeout_sec: Optional[int] = None,
    poll_interval_sec: float = 2.0,
    log_writer: Optional[BoundedLogWriter] = None,
) -> Any:
    """Polls Deployment rollout status and owned Pods until ready replicas satisfy target_replicas."""
    namespace = validate_managed_namespace(project.namespace)
    dep_name = validate_service_k8s_name(service.name)
    if apps_v1 is None or core_v1 is None:
        bundle = get_k8s_clients()
        apps_v1 = apps_v1 or bundle.apps_v1
        core_v1 = core_v1 or bundle.core_v1

    max_wait = timeout_sec if timeout_sec is not None else settings.K8S_ROLLOUT_TIMEOUT_SEC
    deadline = time.monotonic() + max_wait
    selector = _service_label_selector(service)

    while True:
        try:
            dep = apps_v1.read_namespaced_deployment(
                name=dep_name, namespace=namespace, _request_timeout=15
            )
            assert_resource_ownership(dep, "Deployment", project.id, service.id)
        except ApiException as exc:
            raise K8sDeploymentError(_format_api_exception(exc)) from exc

        meta = getattr(dep, "metadata", None)
        status = getattr(dep, "status", None)
        generation = getattr(meta, "generation", 1) or 1
        observed_gen = getattr(status, "observed_generation", 0) or 0
        updated = getattr(status, "updated_replicas", 0) or 0
        ready = getattr(status, "ready_replicas", 0) or 0
        available = getattr(status, "available_replicas", 0) or 0

        if (
            observed_gen >= generation
            and updated >= target_replicas
            and ready >= target_replicas
            and available >= target_replicas
        ):
            if log_writer:
                log_writer.write_line(
                    f"Rollout verified: {ready}/{target_replicas} ready pods in '{namespace}'."
                )
            return dep

        pod_items: list[Any] = []
        try:
            pod_list = core_v1.list_namespaced_pod(
                namespace=namespace, label_selector=selector, _request_timeout=15
            )
            pod_items = getattr(pod_list, "items", None) or []
            fatal = _detect_fatal_pod_error(pod_items, deployment_id)
            if fatal is not None:
                err_cls, fatal_err = fatal
                if log_writer:
                    log_writer.write_line(f"ERROR: {fatal_err}")
                raise err_cls(fatal_err)
        except ApiException:
            pass

        if time.monotonic() >= deadline:
            # Reserve K8sRolloutError (HEALTH_CHECK_FAILED) for started workloads failing readiness.
            workload_started = updated >= target_replicas and any(
                getattr(getattr(p, "status", None), "phase", None) == "Running"
                and any(
                    bool(getattr(cs, "started", False))
                    or getattr(getattr(cs, "state", None), "running", None) is not None
                    for cs in (getattr(getattr(p, "status", None), "container_statuses", None) or [])
                )
                for p in pod_items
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
