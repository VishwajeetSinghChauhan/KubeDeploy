import type { Deployment, DeploymentStatus, DeploymentTrigger, ServiceRuntime } from '../types'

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
    (dep) => dep.status === 'SUCCESS' && Boolean(dep.image_tag && dep.image_tag.trim().length > 0)
  )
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
  if (trigger === 'WEBHOOK') return 'badge badge-healthy'
  if (trigger === 'ROLLBACK') return 'badge badge-warning'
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
