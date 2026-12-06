import type {
  AutoDeployMode,
  Deployment,
  DeploymentStatus,
  DeploymentTrigger,
  Service,
  ServiceRuntime,
  WebhookConfig,
} from '../types'

export const DEPLOYMENT_PIPELINE_STAGES: readonly DeploymentStatus[] = [
  'QUEUED',
  'CLONING',
  'BUILDING',
  'LOADING_IMAGE',
  'DEPLOYING',
  'VERIFYING',
]

export const ACTIVE_DEPLOYMENT_STATUSES: ReadonlySet<DeploymentStatus> = new Set([
  'QUEUED',
  'CLONING',
  'BUILDING',
  'LOADING_IMAGE',
  'DEPLOYING',
  'VERIFYING',
])

export const TERMINAL_DEPLOYMENT_STATUSES: ReadonlySet<DeploymentStatus> = new Set([
  'SUCCESS',
  'BUILD_FAILED',
  'DEPLOY_FAILED',
  'HEALTH_CHECK_FAILED',
])

export const FAILED_DEPLOYMENT_STATUSES: ReadonlySet<DeploymentStatus> = new Set([
  'BUILD_FAILED',
  'DEPLOY_FAILED',
  'HEALTH_CHECK_FAILED',
])

export function isActiveDeploymentStatus(status: DeploymentStatus): boolean {
  return ACTIVE_DEPLOYMENT_STATUSES.has(status)
}

export function isTerminalDeploymentStatus(status: DeploymentStatus): boolean {
  return TERMINAL_DEPLOYMENT_STATUSES.has(status)
}

export function shouldContinuePollingDeployment(
  status: DeploymentStatus,
  consecutiveErrors = 0,
  maxErrors = 3
): boolean {
  return !isTerminalDeploymentStatus(status) && consecutiveErrors < maxErrors
}

export function getDeploymentBadgeClass(status: DeploymentStatus): string {
  if (status === 'SUCCESS') return 'badge badge-healthy'
  if (FAILED_DEPLOYMENT_STATUSES.has(status)) return 'badge badge-danger'
  if (status === 'QUEUED') return 'badge badge-info'
  return 'badge badge-warning'
}

export function formatStageLabel(stage: string): string {
  return stage.replace(/_/g, ' ')
}

export type StageStepState = 'done' | 'active' | 'failed' | 'pending'

export function computeStageStepStates(
  status: DeploymentStatus,
  currentStage: string
): { stage: DeploymentStatus; state: StageStepState }[] {
  const stageIdx = DEPLOYMENT_PIPELINE_STAGES.indexOf(currentStage as DeploymentStatus)
  const isSuccess = status === 'SUCCESS'
  const isFailed = FAILED_DEPLOYMENT_STATUSES.has(status)

  return DEPLOYMENT_PIPELINE_STAGES.map((stage, idx) => {
    if (isSuccess) {
      return { stage, state: 'done' }
    }
    if (isFailed) {
      if (stageIdx === -1) return { stage, state: 'pending' }
      if (idx < stageIdx) return { stage, state: 'done' }
      if (idx === stageIdx) return { stage, state: 'failed' }
      return { stage, state: 'pending' }
    }
    if (stageIdx === -1) return { stage, state: 'pending' }
    if (idx < stageIdx) return { stage, state: 'done' }
    if (idx === stageIdx) return { stage, state: 'active' }
    return { stage, state: 'pending' }
  })
}

export function getValidRollbackTargets(deployments: Deployment[]): Deployment[] {
  return deployments.filter(
    (dep) =>
      dep.status === 'SUCCESS' &&
      Boolean(dep.image_tag && dep.image_tag.trim().length > 0) &&
      dep.has_rollback_snapshot === true
  )
}

export type AutomationOperationalLabel =
  | 'Manual Only'
  | 'Automation Disabled'
  | 'Waiting for first check'
  | 'Up to Date'
  | 'CI Pending'
  | 'CI Failed'
  | 'Deployment Queued'
  | 'Deployment Running'
  | 'Blocked Failed Commit'
  | 'Rate Limited'
  | 'Network Error'

export interface AutomationProvenanceSummary {
  label: AutomationOperationalLabel
  badgeClass: string
  detail: string
  modeLabel: string
  isRemoteCiVerified: boolean
  isDeployedCiVerified: boolean
  hasStaleCi: boolean
}

export function getAutoDeployModeLabel(mode?: AutoDeployMode | string | null): string {
  if (mode === 'webhook') return 'GitHub Webhook'
  if (mode === 'both') return 'Both (CI Polling + Webhook)'
  return 'Automatic CI Polling (Tunnel-Free)'
}

export function deriveServiceAutomationState(
  source: Pick<
    WebhookConfig | Service,
    | 'auto_deploy_enabled'
    | 'auto_deploy_mode'
    | 'last_ci_status'
    | 'last_ci_commit_sha'
    | 'last_ci_checked_at'
    | 'latest_remote_commit_sha'
    | 'last_poll_at'
    | 'last_poll_status'
    | 'last_poll_error'
    | 'last_failed_commit_sha'
  > & { deployed_commit_sha?: string | null },
  activeDeployment?: Deployment | null
): AutomationProvenanceSummary {
  const mode = (source.auto_deploy_mode || 'ci_polling') as AutoDeployMode
  const modeLabel = getAutoDeployModeLabel(mode)
  const latestRemote = source.latest_remote_commit_sha || null
  const lastCiSha = source.last_ci_commit_sha || null
  const deployedSha = source.deployed_commit_sha || null
  const failedSha = source.last_failed_commit_sha || null
  const ciPassed = (source.last_ci_status || '').toUpperCase() === 'PASSED'

  const isRemoteCiVerified = Boolean(
    latestRemote && lastCiSha && latestRemote === lastCiSha && ciPassed
  )
  const isDeployedCiVerified = Boolean(
    deployedSha && lastCiSha && deployedSha === lastCiSha && ciPassed
  )
  const hasStaleCi = Boolean(
    lastCiSha &&
      ((latestRemote && latestRemote !== lastCiSha) ||
        (deployedSha && !latestRemote && deployedSha !== lastCiSha))
  )

  if (activeDeployment && isActiveDeploymentStatus(activeDeployment.status)) {
    if (activeDeployment.status === 'QUEUED') {
      return {
        label: 'Deployment Queued',
        badgeClass: 'badge badge-info',
        detail: `Deployment #${activeDeployment.id} (${activeDeployment.trigger_type}) is queued for execution.`,
        modeLabel,
        isRemoteCiVerified,
        isDeployedCiVerified,
        hasStaleCi,
      }
    }
    return {
      label: 'Deployment Running',
      badgeClass: 'badge badge-warning',
      detail: `Deployment #${activeDeployment.id} is actively running stage ${activeDeployment.current_stage}.`,
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  if (!source.auto_deploy_enabled) {
    if (source.last_poll_status === 'DISABLED') {
      return {
        label: 'Automation Disabled',
        badgeClass: 'badge badge-info',
        detail: 'Automatic deployment was disabled; manual Deploy and Rollback remain available.',
        modeLabel,
        isRemoteCiVerified,
        isDeployedCiVerified,
        hasStaleCi,
      }
    }
    return {
      label: 'Manual Only',
      badgeClass: 'badge badge-info',
      detail: 'Automation is off. Use Deploy to deploy manually or enable automation above.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  const pollStatus = (source.last_poll_status || '').toUpperCase()
  if (pollStatus === 'RATE_LIMITED' || pollStatus === 'RATE_LIMITED_BACKOFF') {
    return {
      label: 'Rate Limited',
      badgeClass: 'badge badge-warning',
      detail: source.last_poll_error || 'GitHub REST API rate limit reached; polling is backing off safely.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (pollStatus === 'ERROR') {
    return {
      label: 'Network Error',
      badgeClass: 'badge badge-danger',
      detail: source.last_poll_error || 'Failed to reach GitHub API during last poll; existing workloads preserved.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (pollStatus === 'DISABLED' || pollStatus === 'CI_REQUIRED_FALSE') {
    return {
      label: 'Automation Disabled',
      badgeClass: 'badge badge-warning',
      detail: source.last_poll_error || 'Automation paused until mandatory CI gate and toggle are active.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (
    pollStatus === 'SKIPPED_FAILED' ||
    (failedSha && ((latestRemote && failedSha === latestRemote) || (lastCiSha && failedSha === lastCiSha)))
  ) {
    return {
      label: 'Blocked Failed Commit',
      badgeClass: 'badge badge-danger',
      detail: `Commit ${failedSha?.slice(0, 8) || ''} failed a prior rollout and is blocked from automatic redeploy until a new passing commit or manual retry.`,
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (pollStatus === 'CI_FAILED' || (!hasStaleCi && (source.last_ci_status || '').toUpperCase() === 'FAILED')) {
    return {
      label: 'CI Failed',
      badgeClass: 'badge badge-danger',
      detail: 'Required GitHub Actions CI checks failed for the current remote commit; automatic deployment blocked.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (
    pollStatus === 'PENDING_CI' ||
    pollStatus === 'MISSING_CI' ||
    pollStatus === 'CI_NOT_PASSED' ||
    (!hasStaleCi && ['PENDING', 'NOT_FOUND'].includes((source.last_ci_status || '').toUpperCase()))
  ) {
    return {
      label: 'CI Pending',
      badgeClass: 'badge badge-warning',
      detail:
        pollStatus === 'MISSING_CI' || (source.last_ci_status || '').toUpperCase() === 'NOT_FOUND'
          ? 'Waiting for GitHub Actions CI check runs to report for the latest branch commit.'
          : 'GitHub Actions CI checks are still in progress for the latest branch commit.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (pollStatus === 'QUEUED' || pollStatus === 'SKIPPED_DUPLICATE') {
    return {
      label: 'Deployment Queued',
      badgeClass: 'badge badge-info',
      detail: 'CI polling queued a deployment for the latest verified commit.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }
  if (pollStatus === 'BLOCKED_ACTIVE') {
    return {
      label: 'Deployment Running',
      badgeClass: 'badge badge-warning',
      detail: 'An active deployment is currently running; polling will evaluate the branch once it completes.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  if (mode !== 'webhook' && !source.last_poll_at) {
    return {
      label: 'Waiting for first check',
      badgeClass: 'badge badge-info',
      detail: 'Polling is enabled and awaiting its first scheduled GitHub Actions check.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  if (
    latestRemote &&
    deployedSha &&
    latestRemote === deployedSha &&
    (mode === 'webhook' || Boolean(source.last_poll_at))
  ) {
    return {
      label: 'Up to Date',
      badgeClass: 'badge badge-healthy',
      detail: `Active healthy release matches current GitHub branch HEAD (${deployedSha.slice(0, 8)}).`,
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  if (pollStatus === 'SKIPPED_DEPLOYED' && deployedSha && (!latestRemote || latestRemote === deployedSha)) {
    return {
      label: 'Up to Date',
      badgeClass: 'badge badge-healthy',
      detail: `Active healthy release matches last verified poll (${deployedSha.slice(0, 8)}).`,
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  if (mode === 'webhook' && !source.last_ci_checked_at) {
    return {
      label: 'Waiting for first check',
      badgeClass: 'badge badge-info',
      detail: 'Webhook automation enabled; waiting for signed GitHub push event or manual CI sync.',
      modeLabel,
      isRemoteCiVerified,
      isDeployedCiVerified,
      hasStaleCi,
    }
  }

  return {
    label: 'Waiting for first check',
    badgeClass: 'badge badge-info',
    detail: 'Awaiting branch HEAD and commit verification alignment.',
    modeLabel,
    isRemoteCiVerified,
    isDeployedCiVerified,
    hasStaleCi,
  }
}

export function formatTimestamp(iso?: string | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return date.toLocaleString()
}

export function getCiStatusBadge(ciStatus?: string | null): { cls: string; label: string } {
  const norm = (ciStatus || '').toUpperCase()
  if (norm === 'PASSED' || norm === 'SUCCESS') {
    return { cls: 'badge badge-healthy', label: 'CI Passed' }
  }
  if (norm === 'FAILED' || norm === 'ERROR') {
    return { cls: 'badge badge-danger', label: 'CI Failed' }
  }
  if (norm === 'PENDING' || norm === 'IN_PROGRESS') {
    return { cls: 'badge badge-warning', label: 'CI Pending' }
  }
  if (norm === 'NOT_FOUND') {
    return { cls: 'badge badge-info', label: 'No CI Runs' }
  }
  return { cls: 'badge badge-info', label: 'CI Unchecked' }
}

export function getTriggerBadgeClass(trigger: DeploymentTrigger): string {
  if (trigger === 'WEBHOOK' || trigger === 'CI_POLL') return 'badge badge-healthy'
  if (trigger === 'ROLLBACK' || trigger === 'AUTO_ROLLBACK') return 'badge badge-warning'
  return 'badge badge-info'
}

export function getDeliveryOutcomeBadge(outcome: string): string {
  const norm = outcome.toUpperCase()
  if (norm === 'ACCEPTED') return 'badge badge-healthy'
  if (norm === 'CI_FAILED' || norm === 'CONFLICT') return 'badge badge-warning'
  if (norm === 'REJECTED' || norm === 'CI_ERROR') return 'badge badge-danger'
  return 'badge badge-info'
}

export function isServiceDeployedAndHealthy(runtime?: ServiceRuntime | null): boolean {
  return Boolean(runtime && runtime.deployed && runtime.runtime_status === 'RUNNING')
}

export function formatCpuMillicores(millicores?: number | null): string {
  if (millicores === null || millicores === undefined || Number.isNaN(millicores)) return '—'
  return `${millicores.toFixed(1)}m`
}

export function formatMemoryMib(mib?: number | null): string {
  if (mib === null || mib === undefined || Number.isNaN(mib)) return '—'
  return `${mib.toFixed(1)} MiB`
}

export function getAlertStateBadgeClass(state: string): string {
  const norm = state.toLowerCase()
  if (norm === 'firing') return 'badge badge-danger'
  if (norm === 'pending') return 'badge badge-warning'
  return 'badge badge-healthy'
}

export function formatRequestRate(rps?: number | null): string {
  if (rps === null || rps === undefined || Number.isNaN(rps)) return 'Unavailable'
  return `${rps.toFixed(2)} req/s`
}

export function formatErrorRatePct(pct?: number | null): string {
  if (pct === null || pct === undefined || Number.isNaN(pct)) return 'Unavailable'
  return `${pct.toFixed(2)}%`
}

export function formatLatencyMs(ms?: number | null): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return 'Unavailable'
  return `${ms.toFixed(1)} ms`
}

export function getScrapeTargetBadge(up?: boolean | null): { cls: string; label: string } {
  if (up === true) return { cls: 'badge badge-healthy', label: 'UP' }
  if (up === false) return { cls: 'badge badge-danger', label: 'DOWN' }
  return { cls: 'badge badge-info', label: 'NOT SCRAPED' }
}

/**
 * Formats long container image references for single-line table readability while preserving
 * the service image name and immutable commit/deployment tag (full reference kept in tooltips).
 */
export function formatCompactImageRef(image?: string | null): string {
  if (!image) return '—'
  const trimmed = image.trim()
  if (!trimmed) return '—'
  const slashIdx = trimmed.lastIndexOf('/')
  if (slashIdx === -1 || trimmed.length <= 34) {
    return trimmed
  }
  const tail = trimmed.slice(slashIdx + 1)
  return tail.length > 0 ? tail : trimmed
}
