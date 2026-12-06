import { useCallback, useEffect, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import {
  deployProjectApi,
  listDeploymentsApi,
  rollbackServiceApi,
} from '../api/deployments'
import { DeploymentMonitorPanel } from '../components/DeploymentMonitorPanel'
import { EmptyState } from '../components/EmptyState'
import { CompactCodeCell } from '../components/CompactCodeCell'
import { Deployment, DeploymentStatus, DeploymentTrigger, Project } from '../types'
import {
  FAILED_DEPLOYMENT_STATUSES,
  formatTimestamp,
  getDeploymentBadgeClass,
  getTriggerBadgeClass,
} from '../utils/deploymentStatus'

interface DeploymentsViewProps {
  refreshKey: number
  onOpenAuthModal: () => void
  onDataChanged: () => void
}

const STATUS_OPTIONS: readonly DeploymentStatus[] = [
  'QUEUED',
  'CLONING',
  'BUILDING',
  'LOADING_IMAGE',
  'DEPLOYING',
  'VERIFYING',
  'SUCCESS',
  'BUILD_FAILED',
  'DEPLOY_FAILED',
  'HEALTH_CHECK_FAILED',
]

export const DeploymentsView: FC<DeploymentsViewProps> = ({
  refreshKey,
  onOpenAuthModal,
  onDataChanged,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [projects, setProjects] = useState<Project[]>([])
  const [deployments, setDeployments] = useState<Deployment[]>([])
  const [selectedProjectId, setSelectedProjectId] = useState<string>('all')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const [triggerFilter, setTriggerFilter] = useState<string>('all')
  const [loading, setLoading] = useState<boolean>(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [selectedDeploymentId, setSelectedDeploymentId] = useState<number | null>(null)
  const [batchDeploying, setBatchDeploying] = useState<boolean>(false)
  const [confirmRollbackDep, setConfirmRollbackDep] = useState<Deployment | null>(null)
  const [rollingBackId, setRollingBackId] = useState<number | null>(null)

  const loadHistory = useCallback(async () => {
    if (!isAuthenticated || !token) {
      setProjects([])
      setDeployments([])
      return
    }
    setLoading(true)
    setError(null)
    try {
      const [projList, depList] = await Promise.all([
        listProjectsApi(token),
        listDeploymentsApi(token, {
          projectId: selectedProjectId === 'all' ? undefined : Number(selectedProjectId),
          status: statusFilter === 'all' ? undefined : (statusFilter as DeploymentStatus),
          limit: 50,
        }),
      ])
      setProjects(projList)
      setDeployments(depList)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load deployment history')
    } finally {
      setLoading(false)
    }
  }, [isAuthenticated, token, selectedProjectId, statusFilter])

  useEffect(() => {
    loadHistory()
  }, [loadHistory, refreshKey])

  const handleBatchDeployProject = async () => {
    if (!token || selectedProjectId === 'all') return
    setBatchDeploying(true)
    setError(null)
    setNotice(null)
    try {
      const created = await deployProjectApi(token, Number(selectedProjectId))
      setNotice(
        `Queued ${created.length} deployment(s): ${created.map((d) => `#${d.id}`).join(', ')}.`
      )
      if (created.length > 0) {
        setSelectedDeploymentId(created[0].id)
      }
      await loadHistory()
      onDataChanged()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to queue project deployment')
    } finally {
      setBatchDeploying(false)
    }
  }

  const handleConfirmRollback = async (target: Deployment) => {
    if (!token) return
    setRollingBackId(target.id)
    setError(null)
    setNotice(null)
    try {
      const rb = await rollbackServiceApi(token, target.service_id, target.id)
      setConfirmRollbackDep(null)
      setSelectedDeploymentId(rb.id)
      setNotice(
        `Rollback deployment #${rb.id} queued for '${target.service_name || `Service #${target.service_id}`}' using target #${target.id}.`
      )
      await loadHistory()
      onDataChanged()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to trigger rollback')
    } finally {
      setRollingBackId(null)
    }
  }

  const selectedInitialDep =
    selectedDeploymentId !== null
      ? deployments.find((d) => d.id === selectedDeploymentId) || null
      : null

  const recoveriesByTargetId = deployments.reduce<Record<number, Deployment[]>>((acc, item) => {
    if (item.rollback_of_deployment_id) {
      const list = acc[item.rollback_of_deployment_id] || []
      list.push(item)
      acc[item.rollback_of_deployment_id] = list
    }
    return acc
  }, {})

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Deployment History &amp; Audit Log
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Immutable PostgreSQL-backed rollout history, source commit SHAs, build logs, and verified rollback controls.
          </p>
        </div>

        {isAuthenticated && (
          <div style={{ display: 'flex', gap: '0.65rem', alignItems: 'center', flexWrap: 'wrap' }}>
            <select
              aria-label="Filter deployments by project"
              className="form-input"
              style={{ width: 'auto', minWidth: '165px' }}
              value={selectedProjectId}
              onChange={(e) => setSelectedProjectId(e.target.value)}
            >
              <option value="all">All Projects</option>
              {projects.map((p) => (
                <option key={p.id} value={String(p.id)}>
                  {p.name}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter deployments by status"
              className="form-input"
              style={{ width: 'auto', minWidth: '170px' }}
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="all">All Statuses</option>
              {STATUS_OPTIONS.map((st) => (
                <option key={st} value={st}>
                  {st}
                </option>
              ))}
            </select>

            <select
              aria-label="Filter deployments by trigger"
              className="form-input"
              style={{ width: 'auto', minWidth: '150px' }}
              value={triggerFilter}
              onChange={(e) => setTriggerFilter(e.target.value)}
            >
              <option value="all">All Triggers</option>
              <option value="MANUAL">MANUAL</option>
              <option value="WEBHOOK">WEBHOOK</option>
              <option value="CI_POLL">CI_POLL</option>
              <option value="ROLLBACK">ROLLBACK</option>
              <option value="AUTO_ROLLBACK">AUTO_ROLLBACK</option>
            </select>

            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => loadHistory()}
            >
              Refresh
            </button>

            <button
              type="button"
              className="btn btn-primary"
              disabled={selectedProjectId === 'all' || batchDeploying}
              title={
                selectedProjectId === 'all'
                  ? 'Select a specific project to deploy all its services'
                  : undefined
              }
              onClick={handleBatchDeployProject}
            >
              {batchDeploying ? 'Queueing Project...' : 'Deploy Project'}
            </button>
          </div>
        )}
      </div>

      {!isAuthenticated ? (
        <div className="card">
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in with your Developer or Admin account to inspect deployment history, build logs, and rollback controls."
            actionLabel="Sign In / Register"
            onAction={onOpenAuthModal}
          />
        </div>
      ) : (
        <>
          {error && (
            <div
              style={{
                padding: '0.75rem 1rem',
                backgroundColor: 'rgba(239, 68, 68, 0.15)',
                border: '1px solid rgba(239, 68, 68, 0.3)',
                borderRadius: '6px',
                color: '#f87171',
                fontSize: '0.85rem',
                marginBottom: '1rem',
              }}
            >
              {error}
            </div>
          )}

          {notice && (
            <div
              style={{
                padding: '0.75rem 1rem',
                backgroundColor: 'rgba(16, 185, 129, 0.14)',
                border: '1px solid rgba(16, 185, 129, 0.3)',
                borderRadius: '6px',
                color: '#34d399',
                fontSize: '0.85rem',
                marginBottom: '1rem',
              }}
            >
              {notice}
            </div>
          )}

          {confirmRollbackDep && (
            <div
              className="card"
              style={{ borderColor: '#f59e0b', backgroundColor: 'rgba(120, 53, 15, 0.25)' }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '1rem', flexWrap: 'wrap' }}>
                <div>
                  <div style={{ fontWeight: 600, color: '#fcd34d', fontSize: '0.92rem' }}>
                    Confirm Rollback for {confirmRollbackDep.service_name || `Service #${confirmRollbackDep.service_id}`}
                  </div>
                  <div style={{ fontSize: '0.8rem', color: '#e5e7eb', marginTop: '0.2rem' }}>
                    Roll back to deployment <strong>#{confirmRollbackDep.id}</strong> (image{' '}
                    <code>{confirmRollbackDep.image_tag}</code>). Rollout readiness will be verified in{' '}
                    <code>{confirmRollbackDep.project_namespace || 'target namespace'}</code> before marking SUCCESS.
                  </div>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <button
                    type="button"
                    className="btn btn-danger"
                    disabled={rollingBackId === confirmRollbackDep.id}
                    onClick={() => handleConfirmRollback(confirmRollbackDep)}
                  >
                    {rollingBackId === confirmRollbackDep.id ? 'Starting Rollback...' : 'Confirm Rollback'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled={rollingBackId === confirmRollbackDep.id}
                    onClick={() => setConfirmRollbackDep(null)}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            </div>
          )}

          <div className="card">
            {loading ? (
              <div style={{ padding: '2rem', textAlign: 'center', color: '#9ca3af', fontSize: '0.875rem' }}>
                Loading deployment history...
              </div>
            ) : deployments.length === 0 ? (
              <EmptyState
                icon="📜"
                title="No matching deployments found"
                description="Trigger a service deployment from the Services tab or select a project above to start deploying microservices."
              />
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Project / Service</th>
                      <th>Commit SHA</th>
                      <th>Image Tag</th>
                      <th>Trigger</th>
                      <th>Status</th>
                      <th>Duration</th>
                      <th>Timestamps</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {deployments
                      .filter(
                        (dep) =>
                          triggerFilter === 'all' ||
                          dep.trigger_type === (triggerFilter as DeploymentTrigger)
                      )
                      .map((dep) => {
                      const canRollback =
                        dep.status === 'SUCCESS' &&
                        Boolean(dep.image_tag && dep.image_tag.trim()) &&
                        dep.has_rollback_snapshot === true
                      const linkedRecoveries = recoveriesByTargetId[dep.id] || []
                      return (
                        <tr key={dep.id}>
                          <td style={{ fontWeight: 600 }}>#{dep.id}</td>
                          <td>
                            <div style={{ fontWeight: 600 }}>{dep.service_name || `Service #${dep.service_id}`}</div>
                            <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                              {dep.project_name || 'Project'} • <code>{dep.project_namespace || '—'}</code>
                            </div>
                          </td>
                          <td>
                            <code title={dep.commit_sha || undefined}>
                              {dep.commit_sha ? dep.commit_sha.slice(0, 8) : '—'}
                            </code>
                            {dep.commit_message && (
                              <div
                                style={{
                                  fontSize: '0.7rem',
                                  color: '#9ca3af',
                                  maxWidth: '190px',
                                  overflow: 'hidden',
                                  textOverflow: 'ellipsis',
                                  whiteSpace: 'nowrap',
                                }}
                                title={dep.commit_message}
                              >
                                {dep.commit_message}
                              </div>
                            )}
                          </td>
                          <td>
                            <CompactCodeCell value={dep.image_tag} isImage={true} maxWidth="270px" copyLabel="image tag" />
                          </td>
                          <td>
                            <span className={getTriggerBadgeClass(dep.trigger_type)}>{dep.trigger_type}</span>
                            {dep.rollback_of_deployment_id && (
                              <div style={{ marginTop: '0.2rem' }}>
                                <button
                                  type="button"
                                  className="btn btn-secondary"
                                  style={{ padding: '0.15rem 0.4rem', fontSize: '0.68rem' }}
                                  onClick={() => setSelectedDeploymentId(dep.rollback_of_deployment_id!)}
                                >
                                  Recovery for #{dep.rollback_of_deployment_id}
                                </button>
                              </div>
                            )}
                          </td>
                          <td>
                            <span className={getDeploymentBadgeClass(dep.status)}>
                              <span className="badge-dot" />
                              {dep.status}
                            </span>
                            <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                              Stage: <code>{dep.current_stage}</code>
                            </div>
                            {dep.rollback_of_deployment_id && (
                              <div
                                style={{
                                  fontSize: '0.68rem',
                                  color:
                                    dep.status === 'SUCCESS'
                                      ? '#34d399'
                                      : FAILED_DEPLOYMENT_STATUSES.has(dep.status)
                                        ? '#fca5a5'
                                        : '#fcd34d',
                                  marginTop: '0.15rem',
                                }}
                              >
                                {dep.status === 'SUCCESS'
                                  ? 'Recovery Succeeded'
                                  : FAILED_DEPLOYMENT_STATUSES.has(dep.status)
                                    ? `Recovery Failed (${dep.status})`
                                    : 'Recovery Running'}
                              </div>
                            )}
                            {linkedRecoveries.map((rec) => (
                              <div key={rec.id} style={{ marginTop: '0.2rem' }}>
                                <button
                                  type="button"
                                  className="btn btn-secondary"
                                  style={{ padding: '0.15rem 0.4rem', fontSize: '0.68rem' }}
                                  onClick={() => setSelectedDeploymentId(rec.id)}
                                >
                                  {rec.status === 'SUCCESS'
                                    ? `Recovered by #${rec.id} (SUCCESS)`
                                    : `Recovery #${rec.id} (${rec.status})`}
                                </button>
                              </div>
                            ))}
                          </td>
                          <td>
                            {dep.duration_sec !== null && dep.duration_sec !== undefined
                              ? `${dep.duration_sec}s`
                              : '—'}
                          </td>
                          <td style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                            <div>Start: {formatTimestamp(dep.started_at)}</div>
                            <div>End: {formatTimestamp(dep.finished_at)}</div>
                          </td>
                          <td>
                            <div className="table-actions">
                              <button
                                type="button"
                                className="btn btn-secondary"
                                style={{ padding: '0.28rem 0.58rem', fontSize: '0.74rem' }}
                                onClick={() => setSelectedDeploymentId(dep.id)}
                              >
                                {selectedDeploymentId === dep.id ? 'Viewing' : 'Logs / Details'}
                              </button>
                              {canRollback ? (
                                <button
                                  type="button"
                                  className="btn btn-secondary"
                                  style={{ padding: '0.28rem 0.58rem', fontSize: '0.74rem' }}
                                  onClick={() => setConfirmRollbackDep(dep)}
                                >
                                  Rollback
                                </button>
                              ) : dep.status === 'SUCCESS' ? (
                                <span
                                  style={{ fontSize: '0.7rem', color: '#6b7280', alignSelf: 'center' }}
                                  title="No post-migration v2 release snapshot exists for this legacy deployment."
                                >
                                  No Snapshot
                                </span>
                              ) : null}
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {selectedDeploymentId !== null && token && (
            <DeploymentMonitorPanel
              token={token}
              deploymentId={selectedDeploymentId}
              initialDeployment={selectedInitialDep}
              relatedRecoveries={recoveriesByTargetId[selectedDeploymentId] || []}
              onSelectDeployment={(depId) => setSelectedDeploymentId(depId)}
              onTerminalState={() => {
                loadHistory()
                onDataChanged()
              }}
              onClose={() => setSelectedDeploymentId(null)}
            />
          )}
        </>
      )}
    </div>
  )
}
