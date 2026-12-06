export interface User {
  id: number
  username: string
  email: string
  role: 'admin' | 'developer'
  created_at: string
}

export interface EnvVarItem {
  key: string
  value: string
  is_secret: boolean
}

export interface Project {
  id: number
  owner_id: number
  owner_username?: string | null
  name: string
  description?: string | null
  namespace: string
  service_count: number
  created_at: string
  updated_at: string
}

export interface ProjectDetail extends Project {
  services: Service[]
}

export interface Service {
  id: number
  project_id: number
  project_name?: string | null
  project_namespace?: string | null
  name: string
  description?: string | null
  git_provider: string
  git_repo_url: string
  git_branch: string
  dockerfile_path: string
  internal_port: number
  target_port: number
  health_path: string
  replicas: number
  env_vars: EnvVarItem[]
  database_mode?: DatabaseMode
  db_storage_size?: string
  db_name?: string | null
  db_status?: string | null
  db_last_error?: string | null
  db_provisioned_at?: string | null
  current_image?: string | null
  last_healthy_img?: string | null
  deployed_commit_sha?: string | null
  auto_deploy_enabled: boolean
  auto_deploy_mode?: AutoDeployMode
  poll_interval_sec?: number
  ci_required: boolean
  webhook_configured: boolean
  last_ci_status?: string | null
  last_ci_commit_sha?: string | null
  last_ci_checked_at?: string | null
  latest_remote_commit_sha?: string | null
  last_poll_at?: string | null
  last_poll_status?: string | null
  last_poll_error?: string | null
  auto_rollback_enabled?: boolean
  last_failed_commit_sha?: string | null
  last_failed_at?: string | null
  created_at: string
  updated_at: string
}

export type DeploymentStatus =
  | 'QUEUED'
  | 'CLONING'
  | 'BUILDING'
  | 'LOADING_IMAGE'
  | 'DEPLOYING'
  | 'VERIFYING'
  | 'SUCCESS'
  | 'BUILD_FAILED'
  | 'DEPLOY_FAILED'
  | 'HEALTH_CHECK_FAILED'

export type AutoDeployMode = 'webhook' | 'ci_polling' | 'both'

export type DatabaseMode = 'none' | 'external' | 'managed_postgres'

export type DeploymentTrigger = 'MANUAL' | 'ROLLBACK' | 'AUTO_ROLLBACK' | 'WEBHOOK' | 'CI_POLL'

export interface Deployment {
  id: number
  service_id: number
  triggered_by_user_id?: number | null
  commit_sha?: string | null
  commit_message?: string | null
  image_tag?: string | null
  previous_image_tag?: string | null
  trigger_type: DeploymentTrigger
  status: DeploymentStatus
  current_stage: string
  log_file_path?: string | null
  error_summary?: string | null
  rollback_of_deployment_id?: number | null
  has_rollback_snapshot?: boolean
  started_at: string
  finished_at?: string | null
  duration_sec?: number | null
  created_at: string
  service_name?: string | null
  project_name?: string | null
  project_namespace?: string | null
}

export interface DeploymentLogResponse {
  deployment_id: number
  status: DeploymentStatus
  current_stage: string
  log_content: string
  truncated: boolean
}

export interface PodStatus {
  name: string
  phase: string
  ready: boolean
  restart_count: number
  node_name?: string | null
  pod_ip?: string | null
  created_at?: string | null
  image?: string | null
}

export interface ServiceRuntime {
  service_id: number
  namespace: string
  cluster_reachable: boolean
  deployed: boolean
  runtime_status: 'RUNNING' | 'DEGRADED' | 'NOT_DEPLOYED' | 'CLUSTER_UNREACHABLE' | 'OWNERSHIP_MISMATCH' | string
  desired_replicas: number
  ready_replicas: number
  available_replicas: number
  updated_replicas: number
  running_image?: string | null
  pods: PodStatus[]
  error?: string | null
}

export interface ServicePodLogs {
  service_id: number
  namespace: string
  pod_name: string
  tail_lines: number
  log_content: string
}

export interface ServiceRestartResponse {
  status: string
  service_id: number
  namespace: string
  deployment: string
}

export interface ClusterHealth {
  cluster_name: string
  connected: boolean
  kubernetes_version?: string | null
  node_name?: string | null
  node_ready: boolean
  error?: string | null
}

export interface WebhookConfig {
  service_id: number
  service_name: string
  git_repo_url: string
  git_branch: string
  auto_deploy_enabled: boolean
  auto_deploy_mode?: AutoDeployMode
  poll_interval_sec?: number
  effective_poll_interval_sec?: number | null
  ci_required: boolean
  auto_rollback_enabled?: boolean
  auto_rollback_ready?: boolean
  webhook_configured: boolean
  webhook_endpoint: string
  latest_remote_commit_sha?: string | null
  last_ci_status?: string | null
  last_ci_commit_sha?: string | null
  last_ci_checked_at?: string | null
  deployed_commit_sha?: string | null
  last_failed_commit_sha?: string | null
  last_poll_at?: string | null
  last_poll_status?: string | null
  last_poll_error?: string | null
  ci_polling_active?: boolean
}

export interface WebhookSecretGenerateResponse {
  service_id: number
  webhook_endpoint: string
  webhook_secret: string
  note: string
}

export interface WebhookDelivery {
  id: number
  service_id?: number | null
  delivery_id: string
  event_type: string
  repository_full_name?: string | null
  git_ref?: string | null
  commit_sha?: string | null
  ci_status?: string | null
  signature_valid: boolean
  outcome: string
  detail?: string | null
  deployment_id?: number | null
  received_at: string
}

export interface CISyncResponse {
  service_id: number
  branch: string
  commit_sha?: string | null
  ci_status: string
  queued: boolean
  deployment_id?: number | null
  detail: string
}

export interface ServiceTelemetryItem {
  service_id: number
  service_name: string
  namespace: string
  cpu_millicores?: number | null
  memory_mib?: number | null
  ready_replicas?: number | null
  desired_replicas?: number | null
  pod_restarts: number
  running_pods: number
  app_metrics_up?: boolean | null
  request_rate_rps?: number | null
  error_rate_5xx_pct?: number | null
  p95_latency_ms?: number | null
}

export interface MonitoringPodMetricItem {
  name: string
  namespace: string
  cpu_millicores?: number | null
  memory_mib?: number | null
  restarts: number
  ready: boolean
}

export interface MonitoringAlertItem {
  name: string
  severity: string
  state: string
  namespace?: string | null
  pod?: string | null
  summary: string
}

export interface MonitoringOverview {
  prometheus_connected: boolean
  prometheus_url: string
  grafana_url: string
  grafana_dashboard_url: string
  targets_up: number
  targets_total: number
  services: ServiceTelemetryItem[]
  monitoring_pods: MonitoringPodMetricItem[]
  alerts: MonitoringAlertItem[]
  checked_at: string
  error?: string | null
}
