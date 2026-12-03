import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  computeStageStepStates,
  getCiStatusBadge,
  getDeliveryOutcomeBadge,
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

test('rollback filter allows only verified SUCCESS deployments with non-empty image tags', () => {
  const sample = [
    { id: 1, service_id: 5, status: 'HEALTH_CHECK_FAILED', image_tag: 'img:1', current_stage: 'VERIFYING', trigger_type: 'MANUAL', started_at: '2026-12-02T00:00:00Z', created_at: '2026-12-02T00:00:00Z' },
    { id: 2, service_id: 5, status: 'SUCCESS', image_tag: 'img:2', current_stage: 'SUCCESS', trigger_type: 'MANUAL', started_at: '2026-12-02T00:05:00Z', created_at: '2026-12-02T00:05:00Z' },
    { id: 3, service_id: 5, status: 'DEPLOY_FAILED', image_tag: 'img:3', current_stage: 'DEPLOYING', trigger_type: 'MANUAL', started_at: '2026-12-02T00:10:00Z', created_at: '2026-12-02T00:10:00Z' },
    { id: 4, service_id: 5, status: 'SUCCESS', image_tag: null, current_stage: 'SUCCESS', trigger_type: 'MANUAL', started_at: '2026-12-02T00:15:00Z', created_at: '2026-12-02T00:15:00Z' },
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
