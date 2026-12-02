import json
import re
import subprocess
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.config import settings

TAG_SEGMENT_REGEX = re.compile(r"^[a-z0-9][a-z0-9-]*$")
URL_CREDS_REGEX = re.compile(r"(https?://)[^@\s/]+@", re.IGNORECASE)
BEARER_REGEX = re.compile(r"(Authorization:\s*Bearer\s+)\S+", re.IGNORECASE)


class DockerBuildError(RuntimeError):
    """Raised when Docker image building fails or times out."""


class KindLoadError(RuntimeError):
    """Raised when loading or verifying an image in the kind cluster fails."""


def build_deterministic_image_tag(
    project_name: str, service_name: str, commit_sha: str, deployment_id: int
) -> str:
    """Constructs a lowercase, deterministic local image tag traceable to service, commit, and deployment."""
    clean_proj = project_name.strip().lower()
    clean_svc = service_name.strip().lower()
    clean_sha = commit_sha.strip().lower()

    if not TAG_SEGMENT_REGEX.match(clean_proj) or not TAG_SEGMENT_REGEX.match(clean_svc):
        raise ValueError("Project or service name contains invalid characters for Docker image tag.")
    if len(clean_sha) < 8 or not re.match(r"^[0-9a-f]+$", clean_sha):
        raise ValueError("Invalid commit SHA for Docker image tag.")
    if deployment_id < 1:
        raise ValueError("Invalid deployment ID for Docker image tag.")

    return f"devops-local/{clean_proj}-{clean_svc}:{clean_sha[:8]}-d{deployment_id}"


def redact_secrets(text: str, secret_values: Optional[Iterable[str]] = None) -> str:
    """Scrubs known secret values, embedded URL credentials, and Bearer tokens from log output."""
    redacted = URL_CREDS_REGEX.sub(r"\1[REDACTED]@", text)
    redacted = BEARER_REGEX.sub(r"\1[REDACTED]", redacted)
    if secret_values:
        for secret in secret_values:
            if secret and len(secret) >= 3:
                redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


class BoundedLogWriter:
    """Thread-safe bounded deployment log file writer with secret redaction."""

    def __init__(
        self,
        deployment_id: int,
        secret_values: Optional[Iterable[str]] = None,
        max_bytes: Optional[int] = None,
    ) -> None:
        logs_root = settings.LOGS_DIR.resolve()
        logs_root.mkdir(parents=True, exist_ok=True)
        target = (logs_root / f"deploy-{deployment_id}.log").resolve()
        if not target.is_relative_to(logs_root):
            raise ValueError("Resolved log file path escapes LOGS_DIR.")

        self.log_path = target
        self.secret_values = list(secret_values or [])
        self.max_bytes = max_bytes if max_bytes is not None else settings.MAX_LOG_BYTES
        self._written_bytes = 0
        self._truncated = False
        self._lock = threading.Lock()

    def add_secret_values(self, values: Iterable[str]) -> None:
        """Registers additional plaintext values to redact from subsequent log lines."""
        with self._lock:
            for val in values:
                if val and val not in self.secret_values:
                    self.secret_values.append(val)

    def write_line(self, line: str) -> None:
        with self._lock:
            sanitized = redact_secrets(line.rstrip("\r\n"), self.secret_values)
            timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            formatted = f"[{timestamp}] {sanitized}\n"
            encoded = formatted.encode("utf-8", errors="replace")

            if self._truncated:
                return
            if self._written_bytes + len(encoded) > self.max_bytes:
                remaining = max(0, self.max_bytes - self._written_bytes)
                notice = b"\n...[LOG TRUNCATED AT MAX_LOG_BYTES]...\n"
                with self.log_path.open("ab") as fh:
                    if remaining > 0:
                        fh.write(encoded[:remaining])
                    fh.write(notice)
                self._written_bytes = self.max_bytes
                self._truncated = True
                return

            with self.log_path.open("ab") as fh:
                fh.write(encoded)
            self._written_bytes += len(encoded)


def _run_logged_subprocess(
    cmd: list[str],
    cwd: Optional[Path],
    timeout_sec: int,
    log_writer: Optional[BoundedLogWriter],
) -> tuple[int, str]:
    """Executes a fixed-argument command (shell=False) while streaming bounded output and enforcing timeout."""
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
        shell=False,
    )
    collected_tail: list[str] = []

    def _reader() -> None:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if log_writer is not None:
                log_writer.write_line(raw_line)
            collected_tail.append(raw_line.rstrip("\r\n"))
            if len(collected_tail) > 50:
                collected_tail.pop(0)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    try:
        returncode = proc.wait(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        reader_thread.join(timeout=2)
        raise

    reader_thread.join(timeout=5)
    return returncode, "\n".join(collected_tail)


def build_docker_image(
    deployment_id: int,
    repo_dir: Path,
    dockerfile_path: Path,
    image_tag: str,
    secret_values: Optional[Iterable[str]] = None,
    log_writer: Optional[BoundedLogWriter] = None,
) -> Path:
    """Builds a Docker image from a validated repository context without passing secrets in build args."""
    builds_root = settings.BUILDS_DIR.resolve()
    resolved_repo = repo_dir.resolve()
    resolved_df = dockerfile_path.resolve()

    if not resolved_repo.is_relative_to(builds_root):
        raise DockerBuildError("Build context must reside inside configured builds workspace.")
    if not resolved_df.is_relative_to(resolved_repo) or not resolved_df.is_file():
        raise DockerBuildError("Dockerfile path escapes build context or does not exist.")

    writer = log_writer or BoundedLogWriter(deployment_id, secret_values=secret_values)
    writer.write_line(f"Starting Docker build for tag '{image_tag}'...")

    cmd = [
        "docker",
        "build",
        "--platform",
        "linux/amd64",
        "--provenance=false",
        "-t",
        image_tag,
        "-f",
        str(resolved_df),
        str(resolved_repo),
    ]

    try:
        returncode, tail = _run_logged_subprocess(
            cmd=cmd,
            cwd=resolved_repo,
            timeout_sec=settings.DOCKER_BUILD_TIMEOUT_SEC,
            log_writer=writer,
        )
    except subprocess.TimeoutExpired as exc:
        writer.write_line(f"ERROR: Docker build timed out after {settings.DOCKER_BUILD_TIMEOUT_SEC}s.")
        raise DockerBuildError(
            f"Docker build timed out after {settings.DOCKER_BUILD_TIMEOUT_SEC}s."
        ) from exc
    except FileNotFoundError as exc:
        writer.write_line("ERROR: Docker CLI executable not found.")
        raise DockerBuildError("Docker CLI executable was not found on the host PATH.") from exc

    if returncode != 0:
        sanitized_tail = redact_secrets(tail[-400:], secret_values)
        writer.write_line(f"ERROR: Docker build failed with exit code {returncode}.")
        raise DockerBuildError(f"Docker build failed (exit {returncode}): {sanitized_tail}")

    writer.write_line(f"Docker build succeeded: {image_tag}")
    return writer.log_path


def parse_crictl_images_has_tag(crictl_json_output: str, image_tag: str) -> bool:
    """Checks `crictl images --output json` payload for the target image tag."""
    data = json.loads(crictl_json_output)
    expected_variants = {image_tag, f"docker.io/{image_tag}"}
    for img in data.get("images", []):
        for repo_tag in img.get("repoTags") or []:
            if repo_tag in expected_variants:
                return True
    return False


def load_image_into_kind(
    image_tag: str,
    log_writer: Optional[BoundedLogWriter] = None,
    cluster_name: Optional[str] = None,
) -> None:
    """Loads a locally built Docker image into the target kind cluster and verifies containerd presence."""
    target_cluster = cluster_name or settings.KIND_CLUSTER_NAME
    if log_writer:
        log_writer.write_line(f"Loading image '{image_tag}' into kind cluster '{target_cluster}'...")

    load_cmd = [
        "kind",
        "load",
        "docker-image",
        image_tag,
        "--name",
        target_cluster,
    ]
    try:
        returncode, tail = _run_logged_subprocess(
            cmd=load_cmd,
            cwd=None,
            timeout_sec=settings.KIND_LOAD_TIMEOUT_SEC,
            log_writer=log_writer,
        )
    except subprocess.TimeoutExpired as exc:
        raise KindLoadError(
            f"kind load timed out after {settings.KIND_LOAD_TIMEOUT_SEC}s."
        ) from exc
    except FileNotFoundError as exc:
        raise KindLoadError("kind CLI executable was not found on the host PATH.") from exc

    if returncode != 0:
        raise KindLoadError(f"kind load failed (exit {returncode}): {tail[-300:]}")

    verify_image_in_kind_runtime(image_tag=image_tag, cluster_name=target_cluster)
    if log_writer:
        log_writer.write_line(f"Verified image '{image_tag}' in kind containerd runtime.")


def verify_image_in_kind_runtime(
    image_tag: str,
    cluster_name: Optional[str] = None,
) -> bool:
    """Verifies via crictl inside the kind control-plane node that the image exists in containerd."""
    target_cluster = cluster_name or settings.KIND_CLUSTER_NAME
    control_plane_container = f"{target_cluster}-control-plane"

    try:
        proc = subprocess.run(
            [
                "docker",
                "exec",
                control_plane_container,
                "crictl",
                "images",
                "--output",
                "json",
            ],
            shell=False,
            timeout=30,
            capture_output=True,
            text=True,
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        raise KindLoadError("Timed out querying kind containerd runtime via crictl.") from exc
    except FileNotFoundError as exc:
        raise KindLoadError("Docker CLI executable was not found for kind runtime check.") from exc

    if proc.returncode != 0:
        raise KindLoadError(
            f"Failed to inspect kind runtime images: {(proc.stderr or proc.stdout).strip()[:300]}"
        )

    try:
        found = parse_crictl_images_has_tag(proc.stdout, image_tag)
    except json.JSONDecodeError as exc:
        raise KindLoadError("Received invalid JSON from crictl images.") from exc

    if not found:
        raise KindLoadError(
            f"Image '{image_tag}' was not found in '{control_plane_container}' containerd runtime after load."
        )
    return True
