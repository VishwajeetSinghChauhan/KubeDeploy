from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

from app.models.service import AutoDeployMode


class WebhookConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto_deploy_enabled: Optional[bool] = None
    ci_required: Optional[bool] = None
    auto_deploy_mode: Optional[AutoDeployMode] = None
    poll_interval_sec: Optional[int] = Field(default=None, ge=30, le=3600)
    auto_rollback_enabled: Optional[bool] = None


class WebhookConfigResponse(BaseModel):
    service_id: int
    service_name: str
    git_repo_url: str
    git_branch: str
    auto_deploy_enabled: bool
    auto_deploy_mode: str = AutoDeployMode.CI_POLLING.value
    poll_interval_sec: int = 120
    effective_poll_interval_sec: Optional[int] = None
    ci_required: bool
    auto_rollback_enabled: bool = False
    auto_rollback_ready: bool = False
    webhook_configured: bool
    webhook_endpoint: str
    latest_remote_commit_sha: Optional[str] = None
    last_ci_status: Optional[str] = None
    last_ci_commit_sha: Optional[str] = None
    last_ci_checked_at: Optional[datetime] = None
    deployed_commit_sha: Optional[str] = None
    last_failed_commit_sha: Optional[str] = None
    last_poll_at: Optional[datetime] = None
    last_poll_status: Optional[str] = None
    last_poll_error: Optional[str] = None
    ci_polling_active: bool = False


class WebhookSecretGenerateResponse(BaseModel):
    service_id: int
    webhook_endpoint: str
    webhook_secret: str = Field(..., description="One-time plaintext secret; stored Fernet-encrypted only.")
    note: str = (
        "Store this secret in GitHub repository secret KUBEDEPLOY_WEBHOOK_SECRET. "
        "It will not be shown again."
    )


class WebhookDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    service_id: Optional[int] = None
    delivery_id: str
    event_type: str
    repository_full_name: Optional[str] = None
    git_ref: Optional[str] = None
    commit_sha: Optional[str] = None
    ci_status: Optional[str] = None
    signature_valid: bool
    outcome: str
    detail: Optional[str] = None
    deployment_id: Optional[int] = None
    received_at: datetime


class WebhookIngestResponse(BaseModel):
    outcome: str
    delivery_id: str
    event_type: str
    service_id: Optional[int] = None
    commit_sha: Optional[str] = None
    ci_status: Optional[str] = None
    deployment_id: Optional[int] = None
    detail: str


class CISyncResponse(BaseModel):
    service_id: int
    branch: str
    commit_sha: Optional[str] = None
    ci_status: str
    queued: bool
    deployment_id: Optional[int] = None
    detail: str
