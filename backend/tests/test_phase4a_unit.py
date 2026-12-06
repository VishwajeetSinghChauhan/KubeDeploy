import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings
from app.models.deployment import (
    ACTIVE_DEPLOYMENT_STATUSES,
    TERMINAL_DEPLOYMENT_STATUSES,
    DeploymentStatus,
    DeploymentTrigger,
)
from app.schemas.deployment import RollbackRequest, ScaleRequest
from app.services import docker_service, git_service


def test_deployment_status_partitions_and_triggers():
    all_statuses = {s.value for s in DeploymentStatus}
    assert ACTIVE_DEPLOYMENT_STATUSES.isdisjoint(TERMINAL_DEPLOYMENT_STATUSES)
    assert ACTIVE_DEPLOYMENT_STATUSES | TERMINAL_DEPLOYMENT_STATUSES == all_statuses
    assert {t.value for t in DeploymentTrigger} == {
        "MANUAL",
        "ROLLBACK",
        "AUTO_ROLLBACK",
        "WEBHOOK",
        "CI_POLL",
    }


def test_deployment_schemas_validation():
    assert ScaleRequest(replicas=1).replicas == 1
    assert ScaleRequest(replicas=3).replicas == 3

    for bad_replicas in (0, 4, -1):
        with pytest.raises(ValidationError):
            ScaleRequest(replicas=bad_replicas)

    with pytest.raises(ValidationError):
        ScaleRequest(replicas=2, extra_field="bad")

    assert RollbackRequest(target_deployment_id=5).target_deployment_id == 5
    assert RollbackRequest().target_deployment_id is None
    with pytest.raises(ValidationError):
        RollbackRequest(target_deployment_id=0)


@pytest.mark.parametrize(
    "provider,url,branch,dockerfile",
    [
        ("gitlab", "https://gitlab.com/org/repo", "main", "./Dockerfile"),
        ("github", "http://github.com/org/repo", "main", "./Dockerfile"),
        ("github", "ssh://git@github.com/org/repo", "main", "./Dockerfile"),
        ("github", "file:///C:/repo", "main", "./Dockerfile"),
        ("github", "https://github.com/org/repo", "main..bad", "./Dockerfile"),
        ("github", "https://github.com/org/repo", "main;rm -rf /", "./Dockerfile"),
        ("github", "https://github.com/org/repo", "main", "../../Dockerfile"),
        ("github", "https://github.com/org/repo", "main", "/etc/passwd"),
        ("github", "https://github.com/org/repo", "main", "C:\\Dockerfile"),
    ],
)
def test_git_service_rejects_invalid_inputs(provider: str, url: str, branch: str, dockerfile: str):
    with pytest.raises(git_service.GitExecutionError, match="validation failed"):
        git_service.clone_repository(
            deployment_id=999001,
            git_provider=provider,
            git_repo_url=url,
            git_branch=branch,
            dockerfile_path=dockerfile,
        )


def test_git_service_workspace_jail_and_cleanup_on_failure(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")

    # Refuse deleting paths outside BUILDS_DIR
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(git_service.GitExecutionError, match="outside builds workspace jail"):
        git_service.cleanup_workspace(outside)
    assert outside.exists()

    # Simulated clone failure cleans up deploy workspace
    with patch("app.services.git_service.subprocess.run") as mock_run:
        mock_run.return_value = SimpleNamespace(returncode=128, stdout="", stderr="fatal: repository not found")
        with pytest.raises(git_service.GitExecutionError, match="Git clone failed"):
            git_service.clone_repository(
                deployment_id=42,
                git_provider="github",
                git_repo_url="https://github.com/example/missing-repo",
                git_branch="main",
                dockerfile_path="./Dockerfile",
            )
    assert not (tmp_path / "builds" / "deploy-42").exists()

    # Simulated clone timeout cleans up deploy workspace
    with patch("app.services.git_service.subprocess.run") as mock_run:
        mock_run.side_effect = subprocess.TimeoutExpired(cmd=["git"], timeout=120)
        with pytest.raises(git_service.GitExecutionError, match="timed out"):
            git_service.clone_repository(
                deployment_id=43,
                git_provider="github",
                git_repo_url="https://github.com/example/slow-repo",
                git_branch="main",
                dockerfile_path="./Dockerfile",
            )
    assert not (tmp_path / "builds" / "deploy-43").exists()


def test_git_service_clone_success_and_missing_dockerfile(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "BUILDS_DIR", tmp_path / "builds")
    fake_sha = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"

    def fake_run_missing_df(cmd, **_kwargs):
        if cmd[1] == "clone":
            Path(cmd[-1]).mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=fake_sha + "\n", stderr="")
        if "log" in cmd:
            return SimpleNamespace(returncode=0, stdout="initial commit\n", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    with patch("app.services.git_service.subprocess.run", side_effect=fake_run_missing_df):
        with pytest.raises(git_service.GitExecutionError, match="Dockerfile not found"):
            git_service.clone_repository(
                deployment_id=44,
                git_provider="github",
                git_repo_url="https://github.com/example/no-df",
                git_branch="main",
                dockerfile_path="./Dockerfile",
            )
    assert not (tmp_path / "builds" / "deploy-44").exists()

    def fake_run_valid(cmd, **_kwargs):
        if cmd[1] == "clone":
            repo_path = Path(cmd[-1])
            repo_path.mkdir(parents=True, exist_ok=True)
            (repo_path / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=fake_sha + "\n", stderr="")
        if "log" in cmd:
            return SimpleNamespace(returncode=0, stdout="feat: add health check\n", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    with patch("app.services.git_service.subprocess.run", side_effect=fake_run_valid):
        result = git_service.clone_repository(
            deployment_id=45,
            git_provider="github",
            git_repo_url="https://github.com/example/valid-repo",
            git_branch="main",
            dockerfile_path="./Dockerfile",
        )
        try:
            assert result.commit_sha == fake_sha
            assert result.commit_message == "feat: add health check"
            assert result.dockerfile_abs_path.is_file()
            assert result.workspace_dir.is_relative_to((tmp_path / "builds").resolve())
        finally:
            git_service.cleanup_workspace(result.workspace_dir.parent)
    assert not (tmp_path / "builds" / "deploy-45").exists()


def test_deterministic_image_tag():
    tag = docker_service.build_deterministic_image_tag(
        project_name="ecommerce-demo",
        service_name="user-service",
        commit_sha="a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        deployment_id=12,
    )
    assert tag == "devops-local/ecommerce-demo-user-service:a1b2c3d4-d12"

    with pytest.raises(ValueError):
        docker_service.build_deterministic_image_tag("Bad_Proj", "svc", "a1b2c3d4", 1)


def test_secret_redaction_and_bounded_log_writer(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    secret = "SuperSecretDbPass999!"
    writer = docker_service.BoundedLogWriter(
        deployment_id=77,
        secret_values=[secret],
        max_bytes=160,
    )
    writer.write_line(f"Connecting with {secret} and https://user:ghp_tok123@github.com/org/repo")
    writer.write_line("Authorization: Bearer eyJ_secret_jwt_token")
    writer.write_line("A" * 200)

    content = writer.log_path.read_text(encoding="utf-8", errors="replace")
    assert secret not in content
    assert "ghp_tok123" not in content
    assert "eyJ_secret_jwt_token" not in content
    assert "[REDACTED]" in content
    assert "LOG TRUNCATED AT MAX_LOG_BYTES" in content


def test_docker_build_validation_failure_timeout_and_success(tmp_path: Path, monkeypatch):
    builds_dir = tmp_path / "builds"
    logs_dir = tmp_path / "logs"
    monkeypatch.setattr(settings, "BUILDS_DIR", builds_dir)
    monkeypatch.setattr(settings, "LOGS_DIR", logs_dir)

    outside_repo = tmp_path / "outside_repo"
    outside_repo.mkdir()
    outside_df = outside_repo / "Dockerfile"
    outside_df.write_text("FROM scratch\n", encoding="utf-8")

    # Reject context outside BUILDS_DIR
    with pytest.raises(docker_service.DockerBuildError, match="builds workspace"):
        docker_service.build_docker_image(1, outside_repo, outside_df, "devops-local/a-b:12345678-d1")

    repo_dir = builds_dir / "deploy-88" / "repo"
    repo_dir.mkdir(parents=True)
    df_path = repo_dir / "Dockerfile"
    df_path.write_text("FROM python:3.12-slim\n", encoding="utf-8")

    # Failed build (non-zero returncode)
    with patch("app.services.docker_service._run_logged_subprocess", return_value=(1, "COPY failed")):
        with pytest.raises(docker_service.DockerBuildError, match="exit 1"):
            docker_service.build_docker_image(88, repo_dir, df_path, "devops-local/a-b:12345678-d88")

    # Timed out build
    with patch(
        "app.services.docker_service._run_logged_subprocess",
        side_effect=subprocess.TimeoutExpired(cmd=["docker"], timeout=300),
    ):
        with pytest.raises(docker_service.DockerBuildError, match="timed out"):
            docker_service.build_docker_image(89, repo_dir, df_path, "devops-local/a-b:12345678-d89")

    # Successful build verifies no secret passed in command args
    with patch("app.services.docker_service._run_logged_subprocess", return_value=(0, "Successfully built")) as mock_exec:
        log_path = docker_service.build_docker_image(
            90,
            repo_dir,
            df_path,
            "devops-local/a-b:12345678-d90",
            secret_values=["DoNotLeakMe!"],
        )
        cmd_passed = mock_exec.call_args.kwargs["cmd"]
        assert "--build-arg" not in cmd_passed
        assert "DoNotLeakMe!" not in " ".join(cmd_passed)
        assert log_path.is_file()


def test_crictl_parser_and_kind_load(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings, "LOGS_DIR", tmp_path / "logs")
    tag = "devops-local/ecommerce-demo-user-service:abcd1234-d5"

    sample_present = json.dumps(
        {"images": [{"id": "sha256:111", "repoTags": [f"docker.io/{tag}"]}]}
    )
    sample_absent = json.dumps(
        {"images": [{"id": "sha256:222", "repoTags": ["docker.io/library/postgres:16-alpine"]}]}
    )
    assert docker_service.parse_crictl_images_has_tag(sample_present, tag) is True
    assert docker_service.parse_crictl_images_has_tag(sample_absent, tag) is False

    with (
        patch("app.services.docker_service._run_logged_subprocess", return_value=(0, "Loaded")),
        patch(
            "app.services.docker_service.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=sample_present, stderr=""),
        ),
    ):
        docker_service.load_image_into_kind(tag)

    with (
        patch("app.services.docker_service._run_logged_subprocess", return_value=(0, "Loaded")),
        patch(
            "app.services.docker_service.subprocess.run",
            return_value=SimpleNamespace(returncode=0, stdout=sample_absent, stderr=""),
        ),
    ):
        with pytest.raises(docker_service.KindLoadError, match="not found"):
            docker_service.load_image_into_kind(tag)
