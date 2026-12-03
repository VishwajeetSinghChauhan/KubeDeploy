"""Bounded GitHub REST API client for verifying Actions CI checks on exact commits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import httpx

from app.config import settings
from app.core.git_providers import extract_github_owner_repo
from app.services.docker_service import redact_secrets
from app.services.git_service import validate_commit_sha

REQUIRED_CI_CHECKS: tuple[str, ...] = ("test", "docker-build")
IGNORED_REPORTER_CHECKS: frozenset[str] = frozenset({"trigger-kubedeploy"})
FAILURE_CONCLUSIONS: frozenset[str] = frozenset(
    {"failure", "timed_out", "cancelled", "action_required"}
)


class GitHubCIError(RuntimeError):
    """Raised when querying GitHub Actions CI status fails or times out."""


@dataclass(frozen=True)
class CIVerificationResult:
    passed: bool
    status: str  # PASSED | FAILED | PENDING | NOT_FOUND
    commit_sha: str
    reason: str
    check_summary: dict[str, str]


def _normalize_check_matches(check_name: str, expected_job: str) -> bool:
    clean = (check_name or "").strip().lower()
    target = expected_job.strip().lower()
    return clean == target or clean.endswith(f"/ {target}") or clean.endswith(f"/{target}")


def _is_ignored_reporter(check_name: str) -> bool:
    return any(_normalize_check_matches(check_name, ignored) for ignored in IGNORED_REPORTER_CHECKS)


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "KubeDeploy-ControlPlane/1.0",
    }
    token = (settings.GITHUB_CI_READ_TOKEN or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def evaluate_check_runs_payload(commit_sha: str, payload: dict[str, Any]) -> CIVerificationResult:
    """Evaluates GitHub `/commits/{sha}/check-runs` JSON deterministically.

    Ignores in-progress reporter jobs (`trigger-kubedeploy`) so self-dispatch
    inside the same workflow does not deadlock verification.
    """
    raw_runs = payload.get("check_runs")
    if not isinstance(raw_runs, list):
        return CIVerificationResult(
            passed=False,
            status="FAILED",
            commit_sha=commit_sha,
            reason="Malformed check-runs response from GitHub API.",
            check_summary={},
        )

    summary: dict[str, str] = {}
    non_ignored_runs: list[tuple[str, str, Optional[str]]] = []

    for item in raw_runs:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or _is_ignored_reporter(name):
            continue
        status = str(item.get("status") or "").strip().lower()
        conclusion_raw = item.get("conclusion")
        conclusion = str(conclusion_raw).strip().lower() if conclusion_raw else None
        summary[name] = f"{status}:{conclusion or 'none'}"
        non_ignored_runs.append((name, status, conclusion))

    if not non_ignored_runs:
        return CIVerificationResult(
            passed=False,
            status="NOT_FOUND",
            commit_sha=commit_sha,
            reason=f"No CI check runs found on GitHub for commit {commit_sha[:8]}.",
            check_summary=summary,
        )

    for name, _status, conclusion in non_ignored_runs:
        if conclusion in FAILURE_CONCLUSIONS:
            return CIVerificationResult(
                passed=False,
                status="FAILED",
                commit_sha=commit_sha,
                reason=f"Required CI check '{name}' failed with conclusion '{conclusion}'.",
                check_summary=summary,
            )

    for required in REQUIRED_CI_CHECKS:
        matched = [run for run in non_ignored_runs if _normalize_check_matches(run[0], required)]
        if not matched:
            return CIVerificationResult(
                passed=False,
                status="PENDING",
                commit_sha=commit_sha,
                reason=f"Required CI check '{required}' has not reported yet for {commit_sha[:8]}.",
                check_summary=summary,
            )
        if not any(status == "completed" and conclusion == "success" for _n, status, conclusion in matched):
            return CIVerificationResult(
                passed=False,
                status="PENDING",
                commit_sha=commit_sha,
                reason=f"Required CI check '{required}' is not completed+success for {commit_sha[:8]}.",
                check_summary=summary,
            )

    for name, status, _conclusion in non_ignored_runs:
        if status != "completed":
            return CIVerificationResult(
                passed=False,
                status="PENDING",
                commit_sha=commit_sha,
                reason=f"CI check '{name}' is still '{status}' for commit {commit_sha[:8]}.",
                check_summary=summary,
            )

    return CIVerificationResult(
        passed=True,
        status="PASSED",
        commit_sha=commit_sha,
        reason=f"Verified required GitHub CI checks passed for commit {commit_sha[:8]}.",
        check_summary=summary,
    )


def verify_commit_ci_passed(
    repo_url: str,
    commit_sha: str,
    http_client: Optional[httpx.Client] = None,
) -> CIVerificationResult:
    """Queries GitHub REST API to verify required CI check runs succeeded for an exact commit."""
    clean_sha = validate_commit_sha(commit_sha)
    owner, repo = extract_github_owner_repo(repo_url)
    url = f"https://api.github.com/repos/{owner}/{repo}/commits/{clean_sha}/check-runs"

    token_val = settings.GITHUB_CI_READ_TOKEN
    scrub_list = [token_val] if token_val else []

    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.GITHUB_API_TIMEOUT_SEC)
    try:
        resp = client.get(url, params={"per_page": 100}, headers=_github_headers())
        if resp.status_code != 200:
            raise GitHubCIError(
                redact_secrets(
                    f"GitHub check-runs API returned HTTP {resp.status_code} for {owner}/{repo}@{clean_sha[:8]}.",
                    scrub_list,
                )
            )
        return evaluate_check_runs_payload(clean_sha, resp.json())
    except GitHubCIError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise GitHubCIError(
            redact_secrets(f"Failed to query GitHub CI status: {exc}", scrub_list)
        ) from exc
    finally:
        if close_client:
            client.close()


def find_latest_successful_branch_commit(
    repo_url: str,
    branch: str,
    http_client: Optional[httpx.Client] = None,
) -> tuple[Optional[str], CIVerificationResult]:
    """Looks up the latest push workflow run for the branch and verifies its check runs."""
    owner, repo = extract_github_owner_repo(repo_url)
    runs_url = f"https://api.github.com/repos/{owner}/{repo}/actions/runs"

    token_val = settings.GITHUB_CI_READ_TOKEN
    scrub_list = [token_val] if token_val else []

    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.GITHUB_API_TIMEOUT_SEC)
    try:
        resp = client.get(
            runs_url,
            params={"branch": branch, "event": "push", "per_page": 5},
            headers=_github_headers(),
        )
        if resp.status_code != 200:
            raise GitHubCIError(
                redact_secrets(
                    f"GitHub actions runs API returned HTTP {resp.status_code} for {owner}/{repo}.",
                    scrub_list,
                )
            )
        payload = resp.json()
        runs = payload.get("workflow_runs") or []
        matching = [r for r in runs if isinstance(r, dict) and r.get("head_branch") == branch]
        if not matching:
            return None, CIVerificationResult(
                passed=False,
                status="NOT_FOUND",
                commit_sha="",
                reason=f"No push CI workflow runs found for {owner}/{repo} branch '{branch}'.",
                check_summary={},
            )

        latest = matching[0]
        raw_sha = str(latest.get("head_sha") or "")
        try:
            clean_sha = validate_commit_sha(raw_sha)
        except ValueError:
            return None, CIVerificationResult(
                passed=False,
                status="FAILED",
                commit_sha="",
                reason="Latest workflow run returned invalid commit SHA.",
                check_summary={},
            )

        conclusion = str(latest.get("conclusion") or "").lower()
        status = str(latest.get("status") or "").lower()
        if status != "completed":
            return clean_sha, CIVerificationResult(
                passed=False,
                status="PENDING",
                commit_sha=clean_sha,
                reason=f"Latest CI workflow run for {clean_sha[:8]} is '{status}'.",
                check_summary={},
            )
        if conclusion != "success":
            return clean_sha, CIVerificationResult(
                passed=False,
                status="FAILED",
                commit_sha=clean_sha,
                reason=f"Latest CI workflow run for {clean_sha[:8]} concluded with '{conclusion}'.",
                check_summary={},
            )

        verified = verify_commit_ci_passed(repo_url, clean_sha, http_client=client)
        return clean_sha, verified
    except GitHubCIError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise GitHubCIError(
            redact_secrets(f"Failed to query GitHub Actions runs: {exc}", scrub_list)
        ) from exc
    finally:
        if close_client:
            client.close()
