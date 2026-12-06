import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  computeStageStepStates,
  deriveServiceAutomationState,
  formatCompactImageRef,
  formatCpuMillicores,
  formatErrorRatePct,
  formatLatencyMs,
  formatMemoryMib,
  formatRequestRate,
  getAlertStateBadgeClass,
  getCiStatusBadge,
  getDeliveryOutcomeBadge,
  getScrapeTargetBadge,
  getTriggerBadgeClass,
  getValidRollbackTargets,
  isServiceDeployedAndHealthy,
  isTerminalDeploymentStatus,
  shouldContinuePollingDeployment,
} from '../src/utils/deploymentStatus.ts'

test('polling stops immediately on terminal deployment states and repeated errors', () => {
  for (const active of ['QUEUED', 'CLONING', 'BUILDING', 'LOADING_IMAGE', 'DEPLOYING', 'VERIFYING']) {
    assert.equal(isTerminalDeploymentStatus(active), false)
    assert.equal(shouldContinuePollingDeployment(active, 0), true)
    assert.equal(shouldContinuePollingDeployment(active, 2), true)
    assert.equal(shouldContinuePollingDeployment(active, 3), false)
  }

  for (const terminal of ['SUCCESS', 'BUILD_FAILED', 'DEPLOY_FAILED', 'HEALTH_CHECK_FAILED']) {
    assert.equal(isTerminalDeploymentStatus(terminal), true)
    assert.equal(shouldContinuePollingDeployment(terminal, 0), false)
  }
})

test('stage progression marks failed stage and preserves prior completed steps', () => {
  const failedAtVerifying = computeStageStepStates('DEPLOY_FAILED', 'VERIFYING')
  assert.deepEqual(
    failedAtVerifying.map((s) => `${s.stage}:${s.state}`),
    [
      'QUEUED:done',
      'CLONING:done',
      'BUILDING:done',
      'LOADING_IMAGE:done',
      'DEPLOYING:done',
      'VERIFYING:failed',
    ]
  )

  const successAll = computeStageStepStates('SUCCESS', 'SUCCESS')
  assert.ok(successAll.every((s) => s.state === 'done'))
})

test('rollback filter allows only verified SUCCESS deployments with non-empty image tags and verified snapshots', () => {
  const sample = [
    { id: 1, service_id: 5, status: 'HEALTH_CHECK_FAILED', image_tag: 'img:1', current_stage: 'VERIFYING', trigger_type: 'MANUAL', has_rollback_snapshot: true, started_at: '2026-12-02T00:00:00Z', created_at: '2026-12-02T00:00:00Z' },
    { id: 2, service_id: 5, status: 'SUCCESS', image_tag: 'img:2', current_stage: 'SUCCESS', trigger_type: 'MANUAL', has_rollback_snapshot: true, started_at: '2026-12-02T00:05:00Z', created_at: '2026-12-02T00:05:00Z' },
    { id: 3, service_id: 5, status: 'DEPLOY_FAILED', image_tag: 'img:3', current_stage: 'DEPLOYING', trigger_type: 'MANUAL', has_rollback_snapshot: true, started_at: '2026-12-02T00:10:00Z', created_at: '2026-12-02T00:10:00Z' },
    { id: 4, service_id: 5, status: 'SUCCESS', image_tag: null, current_stage: 'SUCCESS', trigger_type: 'MANUAL', has_rollback_snapshot: true, started_at: '2026-12-02T00:15:00Z', created_at: '2026-12-02T00:15:00Z' },
    { id: 5, service_id: 5, status: 'SUCCESS', image_tag: 'img:5', current_stage: 'SUCCESS', trigger_type: 'MANUAL', has_rollback_snapshot: false, started_at: '2026-12-02T00:20:00Z', created_at: '2026-12-02T00:20:00Z' },
  ]
  const valid = getValidRollbackTargets(sample)
  assert.deepEqual(valid.map((d) => d.id), [2])
})

test('CI status, trigger badges, and strict K8s runtime distinction work cleanly', () => {
  assert.deepEqual(getCiStatusBadge('PASSED'), { cls: 'badge badge-healthy', label: 'CI Passed' })
  assert.deepEqual(getCiStatusBadge('FAILED'), { cls: 'badge badge-danger', label: 'CI Failed' })
  assert.deepEqual(getCiStatusBadge('PENDING'), { cls: 'badge badge-warning', label: 'CI Pending' })
  assert.deepEqual(getCiStatusBadge('NOT_FOUND'), { cls: 'badge badge-info', label: 'No CI Runs' })

  assert.equal(getTriggerBadgeClass('WEBHOOK'), 'badge badge-healthy')
  assert.equal(getTriggerBadgeClass('ROLLBACK'), 'badge badge-warning')
  assert.equal(getTriggerBadgeClass('MANUAL'), 'badge badge-info')

  assert.equal(getDeliveryOutcomeBadge('ACCEPTED'), 'badge badge-healthy')
  assert.equal(getDeliveryOutcomeBadge('CI_FAILED'), 'badge badge-warning')
  assert.equal(getDeliveryOutcomeBadge('REJECTED'), 'badge badge-danger')

  // CI Passed NEVER marks a service as deployed/healthy without real Kubernetes RUNNING state
  assert.equal(isServiceDeployedAndHealthy(null), false)
  assert.equal(
    isServiceDeployedAndHealthy({
      service_id: 5,
      namespace: 'proj-ecommerce-demo',
      cluster_reachable: true,
      deployed: false,
      runtime_status: 'NOT_DEPLOYED',
      desired_replicas: 0,
      ready_replicas: 0,
      available_replicas: 0,
      updated_replicas: 0,
      pods: [],
    }),
    false
  )
  assert.equal(
    isServiceDeployedAndHealthy({
      service_id: 5,
      namespace: 'proj-ecommerce-demo',
      cluster_reachable: true,
      deployed: true,
      runtime_status: 'RUNNING',
      desired_replicas: 1,
      ready_replicas: 1,
      available_replicas: 1,
      updated_replicas: 1,
      pods: [],
    }),
    true
  )
})

test('webhook UI never persists secrets to localStorage or sessionStorage', () => {
  const cicdPanelSource = readFileSync(
    new URL('../src/components/ServiceCiCdPanel.tsx', import.meta.url),
    'utf-8'
  )
  const webhookApiSource = readFileSync(
    new URL('../src/api/webhooks.ts', import.meta.url),
    'utf-8'
  )
  assert.equal(cicdPanelSource.includes('localStorage'), false)
  assert.equal(cicdPanelSource.includes('sessionStorage'), false)
  assert.equal(webhookApiSource.includes('localStorage'), false)
  assert.equal(webhookApiSource.includes('sessionStorage'), false)
})

test('monitoring telemetry formatters and alert badges handle missing and active values cleanly', () => {
  assert.equal(formatCpuMillicores(null), '—')
  assert.equal(formatCpuMillicores(undefined), '—')
  assert.equal(formatCpuMillicores(12.34), '12.3m')
  assert.equal(formatMemoryMib(null), '—')
  assert.equal(formatMemoryMib(128.46), '128.5 MiB')
  assert.equal(getAlertStateBadgeClass('firing'), 'badge badge-danger')
  assert.equal(getAlertStateBadgeClass('pending'), 'badge badge-warning')
  assert.equal(getAlertStateBadgeClass('inactive'), 'badge badge-healthy')

  // Distinguish genuine zero HTTP metrics from unavailable (null/undefined) metrics
  assert.equal(formatRequestRate(null), 'Unavailable')
  assert.equal(formatRequestRate(0), '0.00 req/s')
  assert.equal(formatRequestRate(4.256), '4.26 req/s')
  assert.equal(formatErrorRatePct(null), 'Unavailable')
  assert.equal(formatErrorRatePct(0), '0.00%')
  assert.equal(formatErrorRatePct(2.5), '2.50%')
  assert.equal(formatLatencyMs(null), 'Unavailable')
  assert.equal(formatLatencyMs(18.34), '18.3 ms')
  assert.deepEqual(getScrapeTargetBadge(true), { cls: 'badge badge-healthy', label: 'UP' })
  assert.deepEqual(getScrapeTargetBadge(false), { cls: 'badge badge-danger', label: 'DOWN' })
  assert.deepEqual(getScrapeTargetBadge(null), { cls: 'badge badge-info', label: 'NOT SCRAPED' })

  const monView = readFileSync(
    new URL('../src/pages/MonitoringView.tsx', import.meta.url),
    'utf-8'
  )
  assert.equal(monView.includes('Day 7'), false)
  assert.equal(monView.includes('getMonitoringOverviewApi'), true)
})

test('automation status handles SKIPPED_DEPLOYED cleanly without equating CI pass to live deployment', () => {
  const sha = '8cb77a6d65be45329da23b934c3b9ede8b7ce683'
  const basePolling = {
    auto_deploy_enabled: true,
    auto_deploy_mode: 'ci_polling' as const,
    last_ci_status: 'PASSED',
    last_ci_commit_sha: sha,
    last_ci_checked_at: '2026-12-06T12:00:59Z',
    latest_remote_commit_sha: sha,
    last_poll_at: '2026-12-06T12:04:42Z',
    last_poll_status: 'SKIPPED_DEPLOYED',
    last_poll_error: null,
    last_failed_commit_sha: null,
  }

  // With authoritative deployed_commit_sha -> Up to Date
  assert.equal(
    deriveServiceAutomationState({ ...basePolling, deployed_commit_sha: sha }).label,
    'Up to Date'
  )

  // Missing deployed_commit_sha must NEVER report Up to Date even if CI passed and SKIPPED_DEPLOYED was set
  assert.equal(
    deriveServiceAutomationState({ ...basePolling, deployed_commit_sha: null }).label,
    'Waiting for first check'
  )

  assert.equal(
    deriveServiceAutomationState({ ...basePolling, deployed_commit_sha: sha, last_poll_status: 'BLOCKED_ACTIVE' }).label,
    'Deployment Running'
  )
  assert.equal(
    deriveServiceAutomationState({ ...basePolling, deployed_commit_sha: sha, last_poll_status: 'RATE_LIMITED' }).label,
    'Rate Limited'
  )
  assert.equal(
    deriveServiceAutomationState({ ...basePolling, deployed_commit_sha: sha, last_poll_status: 'ERROR' }).label,
    'Network Error'
  )

  assert.equal(
    formatCompactImageRef('devops-local/ecommerce-demo-notification-service:8cb77a6d-d14'),
    'ecommerce-demo-notification-service:8cb77a6d-d14'
  )
  assert.equal(formatCompactImageRef(null), '—')
})
