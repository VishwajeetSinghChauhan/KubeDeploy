import re
from collections.abc import Callable

from app.config import settings

# MVP allows trusted GitHub HTTPS repositories only.
# Future providers (e.g., gitlab, bitbucket) can register validators in GIT_PROVIDER_VALIDATORS.
GITHUB_HTTPS_PATTERN = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$"
)
GIT_BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.-]{0,99}$")
DOCKERFILE_PATH_PATTERN = re.compile(r"^(?:\./)?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*$")


def validate_github_https_url(repo_url: str) -> str:
    """Validates a GitHub HTTPS repository URL and rejects local/SSH/traversal schemes."""
    cleaned = repo_url.strip()
    if ".." in cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("Repository URL must not contain whitespace or '..' segments.")

    match = GITHUB_HTTPS_PATTERN.match(cleaned)
    if not match:
        raise ValueError(
            "Invalid GitHub repository URL. Expected format: https://github.com/<owner>/<repo>"
        )

    owner, repo = match.group(1), match.group(2)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError("Invalid repository owner or name segment.")

    return cleaned


def extract_github_owner_repo(repo_url: str) -> tuple[str, str]:
    """Extracts case-preserved (owner, repo) from a validated GitHub HTTPS URL."""
    cleaned = validate_github_https_url(repo_url)
    match = GITHUB_HTTPS_PATTERN.match(cleaned)
    assert match is not None
    return match.group(1), match.group(2)


def canonicalize_github_repo_key(repo_url: str) -> str:
    """Returns canonical lowercase 'owner/repo' key for strict GitHub repository identity matching."""
    owner, repo = extract_github_owner_repo(repo_url)
    return f"{owner.lower()}/{repo.lower()}"


def get_allowed_github_repo_keys() -> set[str]:
    """Parses ALLOWED_GIT_REPOSITORIES into canonical lowercase 'owner/repo' identifiers."""
    allowed: set[str] = set()
    for raw in (settings.ALLOWED_GIT_REPOSITORIES or "").split(","):
        cleaned = raw.strip()
        if not cleaned:
            continue
        if cleaned.startswith("https://github.com/"):
            allowed.add(canonicalize_github_repo_key(cleaned))
        else:
            allowed.add(cleaned.removesuffix(".git").lower())
    return allowed


def enforce_approved_git_repository(provider: str, repo_url: str) -> tuple[str, str]:
    """Validates repository URL and enforces configured/production repository allowlist."""
    normalized_provider, normalized_url = validate_git_repository(provider, repo_url)
    repo_key = canonicalize_github_repo_key(normalized_url)
    allowed_keys = get_allowed_github_repo_keys()

    if allowed_keys:
        if repo_key not in allowed_keys:
            raise ValueError(
                f"Repository '{repo_key}' is not on the approved ALLOWED_GIT_REPOSITORIES allowlist."
            )
    elif settings.is_production:
        raise ValueError(
            "Repository deployments in production require an explicit ALLOWED_GIT_REPOSITORIES allowlist."
        )
    return normalized_provider, normalized_url


GIT_PROVIDER_VALIDATORS: dict[str, Callable[[str], str]] = {
    "github": validate_github_https_url,
}


def validate_git_repository(provider: str, repo_url: str) -> tuple[str, str]:
    """Dispatches repository URL validation to the configured provider validator."""
    normalized_provider = provider.strip().lower()
    validator = GIT_PROVIDER_VALIDATORS.get(normalized_provider)
    if validator is None:
        supported = ", ".join(sorted(GIT_PROVIDER_VALIDATORS.keys()))
        raise ValueError(
            f"Unsupported git provider '{provider}'. Currently supported in this MVP: {supported}."
        )
    normalized_url = validator(repo_url)
    return normalized_provider, normalized_url


def validate_git_branch(branch: str) -> str:
    """Validates a safe Git branch name without shell metacharacters or '..' sequences."""
    cleaned = branch.strip()
    if (
        not GIT_BRANCH_PATTERN.match(cleaned)
        or ".." in cleaned
        or "//" in cleaned
        or cleaned.endswith("/")
        or cleaned.endswith(".lock")
    ):
        raise ValueError(
            "Invalid Git branch name. Use alphanumeric characters, '/', '_', '.', or '-'."
        )
    return cleaned


def validate_dockerfile_path(path: str) -> str:
    """Validates a relative Dockerfile path without directory traversal or absolute roots."""
    cleaned = path.strip()
    if (
        not cleaned
        or cleaned.startswith(("/", "\\"))
        or ":" in cleaned
        or "\\" in cleaned
        or ".." in cleaned.split("/")
        or not DOCKERFILE_PATH_PATTERN.match(cleaned)
    ):
        raise ValueError(
            "Invalid Dockerfile path. Must be a safe relative POSIX path (e.g., './Dockerfile' or 'services/api/Dockerfile')."
        )
    return cleaned
