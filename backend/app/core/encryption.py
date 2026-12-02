import re
from typing import Any
from cryptography.fernet import Fernet, InvalidToken
from app.config import settings

MASK_SENTINEL = "********"
CIPHERTEXT_PREFIX = "enc:v1:"

# Any environment variable key matching these tokens is automatically treated as secret.
SENSITIVE_KEY_PATTERN = re.compile(
    r"(SECRET|PASSWORD|PASSWD|TOKEN|KEY|CREDENTIAL|AUTH|PRIVATE|DSN)",
    re.IGNORECASE,
)


class EncryptionConfigError(RuntimeError):
    """Raised when ENV_ENCRYPTION_KEY is missing, placeholder, or invalid."""


class SecretDecryptionError(RuntimeError):
    """Raised when stored ciphertext cannot be authenticated or decrypted."""


class SecretPlaceholderError(ValueError):
    """Raised when a new secret is submitted with the mask sentinel."""


def is_sensitive_key(key: str) -> bool:
    """Returns True if an environment variable key name indicates sensitive data."""
    return bool(SENSITIVE_KEY_PATTERN.search(key))


def _get_fernet() -> Fernet:
    """Instantiates Fernet fail-closed using ENV_ENCRYPTION_KEY from local .env."""
    raw_key = settings.ENV_ENCRYPTION_KEY
    if not raw_key or not raw_key.strip() or "replace_with_" in raw_key:
        raise EncryptionConfigError(
            "ENV_ENCRYPTION_KEY is not configured. Secret operations cannot proceed."
        )
    try:
        return Fernet(raw_key.strip().encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise EncryptionConfigError(
            "ENV_ENCRYPTION_KEY is invalid; expected a 32-byte URL-safe base64 Fernet key."
        ) from exc


def encrypt_env_value(plain_value: str) -> str:
    """Encrypts a plaintext secret using Fernet authenticated encryption."""
    fernet = _get_fernet()
    token = fernet.encrypt(plain_value.encode("utf-8")).decode("ascii")
    return f"{CIPHERTEXT_PREFIX}{token}"


def decrypt_env_value(stored_ciphertext: str) -> str:
    """Authenticates and decrypts a stored Fernet ciphertext value."""
    if not stored_ciphertext.startswith(CIPHERTEXT_PREFIX):
        raise SecretDecryptionError("Stored secret is missing expected encryption prefix.")
    token = stored_ciphertext[len(CIPHERTEXT_PREFIX) :]
    fernet = _get_fernet()
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError(
            "Secret authentication or decryption failed."
        ) from exc


def prepare_env_vars_for_storage(
    items: list[dict[str, Any]],
    existing_stored: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Converts validated env var items into PostgreSQL JSONB storage format.

    - Sensitive keys (auto-detected by name or flagged is_secret=True) are ALWAYS
      encrypted with Fernet and stored with value=None.
    - During partial updates, submitting value='********' for an existing secret
      preserves the existing ciphertext verbatim without overwriting it.
    """
    existing = existing_stored or {}
    result: dict[str, dict[str, Any]] = {}

    for item in items:
        key = str(item["key"])
        value = str(item["value"])
        effective_secret = bool(item.get("is_secret", False)) or is_sensitive_key(key)

        if effective_secret:
            prev_entry = existing.get(key)
            if value == MASK_SENTINEL:
                if (
                    isinstance(prev_entry, dict)
                    and prev_entry.get("is_secret")
                    and isinstance(prev_entry.get("ciphertext"), str)
                    and prev_entry["ciphertext"].startswith(CIPHERTEXT_PREFIX)
                ):
                    result[key] = {
                        "is_secret": True,
                        "value": None,
                        "ciphertext": prev_entry["ciphertext"],
                    }
                    continue
                raise SecretPlaceholderError(
                    f"Secret variable '{key}' requires a real value instead of mask placeholder."
                )

            result[key] = {
                "is_secret": True,
                "value": None,
                "ciphertext": encrypt_env_value(value),
            }
        else:
            result[key] = {
                "is_secret": False,
                "value": value,
                "ciphertext": None,
            }

    return result


def mask_env_vars_for_response(stored: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Transforms stored JSONB env_vars into API-safe items with secrets masked."""
    if not stored:
        return []

    masked_items: list[dict[str, Any]] = []
    for key in sorted(stored.keys()):
        entry = stored[key]
        if not isinstance(entry, dict):
            continue
        is_secret = (
            bool(entry.get("is_secret", False))
            or is_sensitive_key(key)
            or bool(entry.get("ciphertext"))
        )
        if is_secret:
            masked_items.append({"key": key, "value": MASK_SENTINEL, "is_secret": True})
        else:
            masked_items.append(
                {
                    "key": key,
                    "value": str(entry.get("value") if entry.get("value") is not None else ""),
                    "is_secret": False,
                }
            )
    return masked_items


def decrypt_service_env_vars(stored: dict[str, Any] | None) -> dict[str, str]:
    """Internal-only helper for later Kubernetes deployment injection. Never expose via API."""
    if not stored:
        return {}

    resolved: dict[str, str] = {}
    for key, entry in stored.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("is_secret") or entry.get("ciphertext"):
            ciphertext = entry.get("ciphertext")
            if not isinstance(ciphertext, str):
                raise SecretDecryptionError(f"Secret '{key}' has no ciphertext payload.")
            resolved[key] = decrypt_env_value(ciphertext)
        else:
            resolved[key] = str(entry.get("value") if entry.get("value") is not None else "")
    return resolved
