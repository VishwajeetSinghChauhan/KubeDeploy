"""Bounded GitHub REST API client for branch HEAD resolution and Actions CI verification."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.config import settings
from app.core.git_providers import extract_github_owner_repo, validate_git_branch
from app.services.docker_service import redact_secrets
from app.services.git_service import validate_commit_sha

REQUIRED_CI_CHECKS: tuple[str, ...] = ("test", "docker-build")
IGNORED_REPORTER_CHECKS: frozenset[str] = frozenset({"trigger-kubedeploy"})
FAILURE_CONCLUSIONS: frozenset[str] = frozenset(
    {"failure", "timed_out", "cancelled", "action_required"}
)
TRANSIENT_HTTP_STATUSES: frozenset[int] = frozenset({502, 503, 504})


class GitHubCIError(RuntimeError):
    """Raised when querying GitHub Actions CI status fails or times out."""


class GitHubRateLimitError(GitHubCIError):
    """Raised when GitHub REST API quota is exhausted or Retry-After is enforced."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_sec: float = 60.0,
        rate_limit_remaining: Optional[int] = 0,
        reset_epoch: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.retry_after_sec = max(1.0, float(retry_after_sec))
        self.rate_limit_remaining = rate_limit_remaining
        self.reset_epoch = reset_epoch


@dataclass(frozen=True)
class CIVerificationResult:
    passed: bool
    status: str  # PASSED | FAILED | PENDING | NOT_FOUND
    commit_sha: str
    reason: str
    check_summary: dict[str, str]


@dataclass(frozen=True)
class BranchHeadInfo:
    branch: str
    commit_sha: str
    commit_message: Optional[str]
    not_modified: bool = False
    rate_limit_remaining: Optional[int] = None


@dataclass
class _CachedResponse:
    etag: str
    data: Any


class GitHubETagCache:
    """Thread-safe bounded LRU cache storing ETag validators and decoded responses."""

    def __init__(self, max_entries: int = 256) -> None:
        self._max_entries = max(16, int(max_entries))
        self._entries: OrderedDict[str, _CachedResponse] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[_CachedResponse]:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
            return entry

    def put(self, key: str, etag: Optional[str], data: Any) -> None:
        if not etag or not str(etag).strip():
            return
        with self._lock:
            self._entries[key] = _CachedResponse(etag=str(etag).strip(), data=data)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


github_etag_cache = GitHubETagCache()


def _normalize_check_matches(check_name: str, expected_job: str) -> bool:
    clean = (check_name or "").strip().lower()
    target = expected_job.strip().lower()
    return clean == target or clean.endswith(f"/ {target}") or clean.endswith(f"/{target}")


def _is_ignored_reporter(check_name: str) -> bool:
    return any(_normalize_check_matches(check_name, ignored) for ignored in IGNORED_REPORTER_CHECKS)


def _github_headers(etag: Optional[str] = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "KubeDeploy-ControlPlane/1.0",
    }
    token = (settings.GITHUB_CI_READ_TOKEN or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if etag:
        headers["If-None-Match"] = etag
    return headers


def has_github_read_token() -> bool:
    return bool((settings.GITHUB_CI_READ_TOKEN or "").strip())


def _scrub_list() -> list[str]:
    token_val = (settings.GITHUB_CI_READ_TOKEN or "").strip()
    return [token_val] if token_val else []


def _parse_rate_limit_headers(
    headers: httpx.Headers | dict[str, Any], now_epoch: Optional[float] = None
) -> tuple[Optional[int], Optional[int], float]:
    rem_raw = headers.get("x-ratelimit-remaining") or headers.get("X-RateLimit-Remaining")
    reset_raw = headers.get("x-ratelimit-reset") or headers.get("X-RateLimit-Reset")
    retry_raw = headers.get("retry-after") or headers.get("Retry-After")

    remaining: Optional[int] = None
    reset_epoch: Optional[int] = None
    try:
        if rem_raw is not None:
            remaining = int(str(rem_raw).strip())
    except ValueError:
        remaining = None
    try:
        if reset_raw is not None:
            reset_epoch = int(str(reset_raw).strip())
    except ValueError:
        reset_epoch = None

    now = now_epoch if now_epoch is not None else time.time()
    retry_after_sec = 60.0
    if retry_raw is not None:
        raw_str = str(retry_raw).strip()
        try:
            retry_after_sec = max(1.0, float(raw_str))
        except ValueError:
            try:
                dt = parsedate_to_datetime(raw_str)
                retry_after_sec = max(1.0, float(dt.timestamp() - now) + 2.0)
            except (TypeError, ValueError, OverflowError):
                pass
    elif reset_epoch is not None:
        retry_after_sec = max(1.0, min(7200.0, float(reset_epoch - now) + 2.0))

    return remaining, reset_epoch, retry_after_sec


def _request_github_get(
    client: httpx.Client,
    url: str,
    *,
    params: Optional[dict[str, Any]] = None,
    etag: Optional[str] = None,
    max_retries: int = 2,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> httpx.Response:
    """Executes bounded GET with ETag support, rate-limit handling, and exponential backoff."""
    scrub = _scrub_list()
    last_exc: Optional[Exception] = None

    for attempt in range(max_retries + 1):
        try:
            resp = client.get(url, params=params, headers=_github_headers(etag=etag))
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt < max_retries:
                sleep_fn(0.5 * (2**attempt))
                continue
            raise GitHubCIError(
                redact_secrets(f"Failed to query GitHub API: {exc}", scrub)
            ) from exc

        remaining, reset_epoch, retry_after_sec = _parse_rate_limit_headers(resp.headers)
        if resp.status_code in (403, 429) and (
            resp.status_code == 429
            or remaining == 0
            or "retry-after" in {k.lower() for k in resp.headers.keys()}
            or "rate limit" in (resp.text or "").lower()
        ):
            raise GitHubRateLimitError(
                redact_secrets(
                    f"GitHub API rate limit reached (HTTP {resp.status_code}); retry after {int(retry_after_sec)}s.",
                    scrub,
                ),
                retry_after_sec=retry_after_sec,
                rate_limit_remaining=remaining,
                reset_epoch=reset_epoch,
            )

        if resp.status_code in TRANSIENT_HTTP_STATUSES and attempt < max_retries:
            sleep_fn(0.5 * (2**attempt))
            continue

        return resp

    raise GitHubCIError(
        redact_secrets(f"Failed to query GitHub API after retries: {last_exc}", scrub)
    )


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


def fetch_branch_head_commit(
    repo_url: str,
    branch: str,
    http_client: Optional[httpx.Client] = None,
    etag_cache: Optional[GitHubETagCache] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> BranchHeadInfo:
    """Resolves the actual current HEAD SHA and commit message of the configured remote branch."""
    owner, repo = extract_github_owner_repo(repo_url)
    clean_branch = validate_git_branch(branch)
    url = f"https://api.github.com/repos/{owner}/{repo}/branches/{quote(clean_branch, safe='')}"
    cache_key = f"branch:{owner.lower()}/{repo.lower()}:{clean_branch}"
    cached = etag_cache.get(cache_key) if etag_cache is not None else None
    scrub = _scrub_list()

    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.GITHUB_API_TIMEOUT_SEC)
    try:
        resp = _request_github_get(
            client,
            url,
            etag=(cached.etag if cached is not None else None),
            sleep_fn=sleep_fn,
        )
        remaining, _reset, _retry = _parse_rate_limit_headers(resp.headers)
        if resp.status_code == 304 and cached is not None and isinstance(cached.data, BranchHeadInfo):
            return BranchHeadInfo(
                branch=cached.data.branch,
                commit_sha=cached.data.commit_sha,
                commit_message=cached.data.commit_message,
                not_modified=True,
                rate_limit_remaining=remaining,
            )
        if resp.status_code != 200:
            raise GitHubCIError(
                redact_secrets(
                    f"GitHub branch API returned HTTP {resp.status_code} for {owner}/{repo}@{clean_branch}.",
                    scrub,
                )
            )
        payload = resp.json()
        if not isinstance(payload, dict):
            raise GitHubCIError("Malformed GitHub branch API JSON response.")
        returned_name = payload.get("name")
        if returned_name is not None and str(returned_name) != clean_branch:
            raise GitHubCIError(
                f"GitHub branch mismatch: expected '{clean_branch}', got '{returned_name}'."
            )
        commit_obj = payload.get("commit") if isinstance(payload.get("commit"), dict) else {}
        clean_sha = validate_commit_sha(str(commit_obj.get("sha") or ""))
        inner_commit = commit_obj.get("commit") if isinstance(commit_obj.get("commit"), dict) else {}
        raw_msg = inner_commit.get("message")
        commit_msg = str(raw_msg).strip()[:500] if isinstance(raw_msg, str) and raw_msg.strip() else None

        info = BranchHeadInfo(
            branch=clean_branch,
            commit_sha=clean_sha,
            commit_message=commit_msg,
            not_modified=False,
            rate_limit_remaining=remaining,
        )
        if etag_cache is not None:
            etag_cache.put(cache_key, resp.headers.get("etag") or resp.headers.get("ETag"), info)
        return info
    except GitHubCIError:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise GitHubCIError(
            redact_secrets(f"Invalid GitHub branch payload for {owner}/{repo}: {exc}", scrub)
        ) from exc
    finally:
        if close_client:
            client.close()


def verify_commit_ci_passed(
    repo_url: str,
    commit_sha: str,
    http_client: Optional[httpx.Client] = None,
    etag_cache: Optional[GitHubETagCache] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> CIVerificationResult:
    """Queries GitHub REST API to verify required CI check runs succeeded for an exact commit."""
    clean_sha = validate_commit_sha(commit_sha)
    owner, repo = extract_github_owner_repo(repo_url)
    url = f"https://api.github.com/repos/{owner}/{repo}/commits/{clean_sha}/check-runs"
    cache_key = f"checks:{owner.lower()}/{repo.lower()}:{clean_sha}"
    cached = etag_cache.get(cache_key) if etag_cache is not None else None
    scrub = _scrub_list()

    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.GITHUB_API_TIMEOUT_SEC)
    try:
        resp = _request_github_get(
            client,
            url,
            params={"per_page": 100},
            etag=(cached.etag if cached is not None else None),
            sleep_fn=sleep_fn,
        )
        if resp.status_code == 304 and cached is not None and isinstance(cached.data, CIVerificationResult):
            return cached.data
        if resp.status_code != 200:
            raise GitHubCIError(
                redact_secrets(
                    f"GitHub check-runs API returned HTTP {resp.status_code} for {owner}/{repo}@{clean_sha[:8]}.",
                    scrub,
                )
            )
        result = evaluate_check_runs_payload(clean_sha, resp.json())
        if etag_cache is not None:
            etag_cache.put(cache_key, resp.headers.get("etag") or resp.headers.get("ETag"), result)
        return result
    except GitHubCIError:
        raise
    except ValueError as exc:
        raise GitHubCIError(
            redact_secrets(f"Failed to parse GitHub CI status: {exc}", scrub)
        ) from exc
    finally:
        if close_client:
            client.close()


def verify_branch_head_ci(
    repo_url: str,
    branch: str,
    http_client: Optional[httpx.Client] = None,
    etag_cache: Optional[GitHubETagCache] = github_etag_cache,
    skip_check_runs_for_shas: Optional[frozenset[str]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[BranchHeadInfo, Optional[CIVerificationResult]]:
    """Resolves remote branch HEAD SHA and verifies CI checks strictly for that HEAD commit.

    Never falls back to older commits if current branch HEAD is pending, failed, or missing checks.
    """
    close_client = http_client is None
    client = http_client or httpx.Client(timeout=settings.GITHUB_API_TIMEOUT_SEC)
    try:
        head_info = fetch_branch_head_commit(
            repo_url=repo_url,
            branch=branch,
            http_client=client,
            etag_cache=etag_cache,
            sleep_fn=sleep_fn,
        )
        if skip_check_runs_for_shas and head_info.commit_sha in skip_check_runs_for_shas:
            return head_info, None
        ci_res = verify_commit_ci_passed(
            repo_url=repo_url,
            commit_sha=head_info.commit_sha,
            http_client=client,
            etag_cache=etag_cache,
            sleep_fn=sleep_fn,
        )
        return head_info, ci_res
    finally:
        if close_client:
            client.close()


def find_latest_successful_branch_commit(
    repo_url: str,
    branch: str,
    http_client: Optional[httpx.Client] = None,
) -> tuple[Optional[str], CIVerificationResult]:
    """Resolves branch HEAD and verifies required CI checks strictly on that current HEAD commit."""
    head_info, ci_res = verify_branch_head_ci(
        repo_url=repo_url,
        branch=branch,
        http_client=http_client,
        etag_cache=None,
    )
    assert ci_res is not None
    return head_info.commit_sha, ci_res
