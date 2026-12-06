from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field
from app.config import settings
from app.models.deployment import DeploymentStatus, DeploymentTrigger


class DeploymentTriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RollbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_deployment_id: Optional[int] = Field(default=None, ge=1)


class ScaleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    replicas: int = Field(..., ge=settings.MIN_REPLICAS, le=settings.MAX_REPLICAS)


class DeploymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    service_id: int
    triggered_by_user_id: Optional[int] = None
    commit_sha: Optional[str] = None
    commit_message: Optional[str] = None
    image_tag: Optional[str] = None
    previous_image_tag: Optional[str] = None
    trigger_type: DeploymentTrigger
    status: DeploymentStatus
    current_stage: str
    log_file_path: Optional[str] = None
    error_summary: Optional[str] = None
    rollback_of_deployment_id: Optional[int] = None
    has_rollback_snapshot: bool = False
    started_at: datetime
    finished_at: Optional[datetime] = None
    duration_sec: Optional[int] = None
    created_at: datetime


class DeploymentDetailResponse(DeploymentResponse):
    service_name: Optional[str] = None
    project_name: Optional[str] = None
    project_namespace: Optional[str] = None


class DeploymentLogResponse(BaseModel):
    deployment_id: int
    status: DeploymentStatus
    current_stage: str
    log_content: str
    truncated: bool = False


class PodStatusResponse(BaseModel):
    name: str
    phase: str
    ready: bool
    restart_count: int
    node_name: Optional[str] = None
    pod_ip: Optional[str] = None
    created_at: Optional[datetime] = None
    image: Optional[str] = None


class ServiceRuntimeResponse(BaseModel):
    service_id: int
    namespace: str
    cluster_reachable: bool
    deployed: bool
    runtime_status: str
    desired_replicas: int = 0
    ready_replicas: int = 0
    available_replicas: int = 0
    updated_replicas: int = 0
    running_image: Optional[str] = None
    pods: list[PodStatusResponse] = Field(default_factory=list)
    error: Optional[str] = None


class ClusterHealthResponse(BaseModel):
    cluster_name: str
    connected: bool
    kubernetes_version: Optional[str] = None
    node_name: Optional[str] = None
    node_ready: bool = False
    error: Optional[str] = None


class ServicePodLogsResponse(BaseModel):
    service_id: int
    namespace: str
    pod_name: str
    tail_lines: int
    log_content: str


class ServiceRestartResponse(BaseModel):
    status: str
    service_id: int
    namespace: str
    deployment: str
