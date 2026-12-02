import type { Deployment, DeploymentStatus } from '../types'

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
