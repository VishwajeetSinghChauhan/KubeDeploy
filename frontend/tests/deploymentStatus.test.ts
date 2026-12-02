import test from 'node:test'
import assert from 'node:assert/strict'
import {
  computeStageStepStates,
  getValidRollbackTargets,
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
