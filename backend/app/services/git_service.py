import os
import re
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from app.config import settings
from app.core.git_providers import (
    validate_dockerfile_path,
    validate_git_branch,
    validate_git_repository,
)

COMMIT_SHA_REGEX = re.compile(r"^[0-9a-f]{40}$")


def validate_commit_sha(commit_sha: str) -> str:
    """Validates a full 40-character lowercase hexadecimal Git commit SHA."""
    clean = commit_sha.strip().lower()
    if not COMMIT_SHA_REGEX.match(clean) or clean == "0" * 40:
        raise ValueError("Invalid 40-character Git commit SHA.")
    return clean


class GitExecutionError(RuntimeError):
    """Raised when repository validation, cloning, or metadata extraction fails."""


@dataclass(frozen=True)
class GitCloneResult:
    workspace_dir: Path
    dockerfile_abs_path: Path
    commit_sha: str
    commit_message: str


def _handle_readonly_remove(func: Callable[[str], None], path: str, _exc: BaseException) -> None:
    """Clears Windows read-only attributes (e.g., .git packfiles) during rmtree cleanup."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def prepare_deployment_workspace(deployment_id: int) -> Path:
    """Creates an isolated workspace path inside BUILDS_DIR for a single deployment."""
    if deployment_id < 1:
        raise GitExecutionError("Invalid deployment ID for workspace creation.")
    builds_root = settings.BUILDS_DIR.resolve()
    builds_root.mkdir(parents=True, exist_ok=True)

    workspace_dir = (builds_root / f"deploy-{deployment_id}").resolve()
    if not workspace_dir.is_relative_to(builds_root) or workspace_dir == builds_root:
        raise GitExecutionError("Resolved workspace escapes configured builds root.")

    if workspace_dir.exists():
        cleanup_workspace(workspace_dir)

    workspace_dir.mkdir(parents=True, exist_ok=True)
    return workspace_dir


def cleanup_workspace(workspace_dir: Path) -> None:
    """Safely removes a deployment workspace inside BUILDS_DIR."""
    builds_root = settings.BUILDS_DIR.resolve()
    resolved = workspace_dir.resolve()
    if not resolved.is_relative_to(builds_root) or resolved == builds_root:
        raise GitExecutionError("Refusing to delete directory outside builds workspace jail.")
    if resolved.exists():
        shutil.rmtree(resolved, onexc=_handle_readonly_remove)


def clone_repository(
    deployment_id: int,
    git_provider: str,
    git_repo_url: str,
    git_branch: str,
    dockerfile_path: str,
    target_commit_sha: Optional[str] = None,
) -> GitCloneResult:
    """Validates repository inputs and performs an HTTPS clone (optionally pinned to exact SHA)."""
    try:
        _provider, clean_url = validate_git_repository(git_provider, git_repo_url)
        clean_branch = validate_git_branch(git_branch)
        clean_df_path = validate_dockerfile_path(dockerfile_path)
        clean_target_sha = (
            validate_commit_sha(target_commit_sha) if target_commit_sha is not None else None
        )
    except ValueError as exc:
        raise GitExecutionError(f"Repository contract validation failed: {exc}") from exc

    workspace_dir = prepare_deployment_workspace(deployment_id)
    repo_dir = (workspace_dir / "repo").resolve()
    if not repo_dir.is_relative_to(workspace_dir):
        cleanup_workspace(workspace_dir)
        raise GitExecutionError("Repository checkout path escaped deployment workspace.")

    git_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}

    try:
        clone_cmd = ["git", "clone"]
        if clean_target_sha is None:
            clone_cmd.extend(["--depth", "1"])
        clone_cmd.extend(["--branch", clean_branch, "--single-branch", clean_url, str(repo_dir)])

        clone_proc = subprocess.run(
            clone_cmd,
            env=git_env,
            shell=False,
            timeout=settings.GIT_CLONE_TIMEOUT_SEC,
            capture_output=True,
            text=True,
            errors="replace",
        )
        if clone_proc.returncode != 0:
            err_detail = (clone_proc.stderr or clone_proc.stdout or "Unknown git clone error").strip()
            raise GitExecutionError(f"Git clone failed: {err_detail[:400]}")

        if clean_target_sha is not None:
            # Verify the requested commit exists AND is an ancestor on the configured remote branch.
            exists_proc = subprocess.run(
                ["git", "-C", str(repo_dir), "cat-file", "-e", f"{clean_target_sha}^{{commit}}"],
                env=git_env,
                shell=False,
                timeout=15,
                capture_output=True,
                text=True,
                errors="replace",
            )
            if exists_proc.returncode != 0:
                raise GitExecutionError(
                    f"Target commit '{clean_target_sha}' was not found on branch '{clean_branch}'."
                )

            ancestor_proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_dir),
                    "merge-base",
                    "--is-ancestor",
                    clean_target_sha,
                    f"origin/{clean_branch}",
                ],
                env=git_env,
                shell=False,
                timeout=15,
                capture_output=True,
                text=True,
                errors="replace",
            )
            if ancestor_proc.returncode != 0:
                raise GitExecutionError(
                    f"Target commit '{clean_target_sha}' does not belong to branch '{clean_branch}'."
                )

            checkout_proc = subprocess.run(
                ["git", "-C", str(repo_dir), "checkout", "--detach", clean_target_sha],
                env=git_env,
                shell=False,
                timeout=15,
                capture_output=True,
                text=True,
                errors="replace",
            )
            if checkout_proc.returncode != 0:
                raise GitExecutionError(
                    f"Failed to check out target commit '{clean_target_sha}'."
                )

        sha_proc = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
            env=git_env,
            shell=False,
            timeout=15,
            capture_output=True,
            text=True,
            errors="replace",
        )
        if sha_proc.returncode != 0:
            raise GitExecutionError("Failed to resolve checked-out commit SHA.")

        commit_sha = sha_proc.stdout.strip().lower()
        if not COMMIT_SHA_REGEX.match(commit_sha):
            raise GitExecutionError("Resolved commit SHA failed validation.")
        if clean_target_sha is not None and commit_sha != clean_target_sha:
            raise GitExecutionError(
                f"Checked-out commit SHA '{commit_sha}' does not match expected '{clean_target_sha}'."
            )

        msg_proc = subprocess.run(
            ["git", "-C", str(repo_dir), "log", "-1", "--pretty=%s"],
            env=git_env,
            shell=False,
            timeout=15,
            capture_output=True,
            text=True,
            errors="replace",
        )
        commit_message = msg_proc.stdout.strip()[:500] if msg_proc.returncode == 0 else ""

        dockerfile_abs = (repo_dir / clean_df_path).resolve()
        if not dockerfile_abs.is_relative_to(repo_dir) or not dockerfile_abs.is_file():
            raise GitExecutionError(
                f"Dockerfile not found at relative path '{clean_df_path}' in repository."
            )

        return GitCloneResult(
            workspace_dir=repo_dir,
            dockerfile_abs_path=dockerfile_abs,
            commit_sha=commit_sha,
            commit_message=commit_message,
        )
    except subprocess.TimeoutExpired as exc:
        cleanup_workspace(workspace_dir)
        raise GitExecutionError(
            f"Git clone timed out after {settings.GIT_CLONE_TIMEOUT_SEC}s."
        ) from exc
    except FileNotFoundError as exc:
        cleanup_workspace(workspace_dir)
        raise GitExecutionError("Git executable was not found on the host PATH.") from exc
    except GitExecutionError:
        cleanup_workspace(workspace_dir)
        raise
    except Exception as exc:
        cleanup_workspace(workspace_dir)
        raise GitExecutionError(f"Unexpected error during Git retrieval: {exc}") from exc
