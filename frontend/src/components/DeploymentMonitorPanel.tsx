import { useCallback, useEffect, useRef, useState, type FC } from 'react'
import { getDeploymentDetailApi, getDeploymentLogsApi } from '../api/deployments'
import { Deployment, DeploymentLogResponse } from '../types'
import {
  computeStageStepStates,
  FAILED_DEPLOYMENT_STATUSES,
  formatStageLabel,
  formatTimestamp,
  getDeploymentBadgeClass,
  getTriggerBadgeClass,
  isTerminalDeploymentStatus,
  shouldContinuePollingDeployment,
} from '../utils/deploymentStatus'

interface DeploymentMonitorPanelProps {
  token: string
  deploymentId: number
  initialDeployment?: Deployment | null
  relatedRecoveries?: Deployment[]
  onSelectDeployment?: (deploymentId: number) => void
  onTerminalState?: (deployment: Deployment) => void
  onClose?: () => void
}

const POLL_INTERVAL_MS = 2500
const MAX_POLL_DURATION_MS = 10 * 60 * 1000
const MAX_CONSECUTIVE_ERRORS = 3

export const DeploymentMonitorPanel: FC<DeploymentMonitorPanelProps> = ({
  token,
  deploymentId,
  initialDeployment = null,
  relatedRecoveries = [],
  onSelectDeployment,
  onTerminalState,
  onClose,
}) => {
  const [deployment, setDeployment] = useState<Deployment | null>(initialDeployment)
  const [logs, setLogs] = useState<DeploymentLogResponse | null>(null)
  const [loading, setLoading] = useState<boolean>(!initialDeployment)
  const [pollError, setPollError] = useState<string | null>(null)
  const [timedOut, setTimedOut] = useState<boolean>(false)
  const terminalNotifiedRef = useRef<number | null>(null)
  const consecutiveErrorsRef = useRef<number>(0)
  const startedPollingAtRef = useRef<number>(Date.now())

  useEffect(() => {
    setDeployment(initialDeployment)
    setLogs(null)
    setPollError(null)
    setTimedOut(false)
    consecutiveErrorsRef.current = 0
    startedPollingAtRef.current = Date.now()
    terminalNotifiedRef.current =
      initialDeployment && isTerminalDeploymentStatus(initialDeployment.status)
        ? initialDeployment.id
        : null
  }, [deploymentId, initialDeployment])

  const fetchSnapshot = useCallback(async (): Promise<Deployment | null> => {
    try {
      const [detail, logData] = await Promise.all([
        getDeploymentDetailApi(token, deploymentId),
        getDeploymentLogsApi(token, deploymentId),
      ])
      consecutiveErrorsRef.current = 0
      setPollError(null)
      setDeployment(detail)
      setLogs(logData)
      setLoading(false)

      if (isTerminalDeploymentStatus(detail.status) && terminalNotifiedRef.current !== detail.id) {
        terminalNotifiedRef.current = detail.id
        onTerminalState?.(detail)
      }
      return detail
    } catch (err: unknown) {
      consecutiveErrorsRef.current += 1
      setLoading(false)
      setPollError(err instanceof Error ? err.message : 'Failed to load deployment status or logs')
      return null
    }
  }, [token, deploymentId, onTerminalState])

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | null = null

    const pollCycle = async () => {
      if (cancelled) return
      const latest = await fetchSnapshot()
      if (cancelled) return

      if (Date.now() - startedPollingAtRef.current >= MAX_POLL_DURATION_MS) {
        setTimedOut(true)
        return
      }

      const currentStatus = latest?.status ?? deployment?.status ?? 'QUEUED'
      if (
        shouldContinuePollingDeployment(
          currentStatus,
          consecutiveErrorsRef.current,
          MAX_CONSECUTIVE_ERRORS
        )
      ) {
        timer = setTimeout(pollCycle, POLL_INTERVAL_MS)
      }
    }

    pollCycle()

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
    }
  }, [fetchSnapshot])

  const steps = deployment
    ? computeStageStepStates(deployment.status, deployment.current_stage)
    : computeStageStepStates('QUEUED', 'QUEUED')

  const isPollingActive =
    deployment !== null &&
    !isTerminalDeploymentStatus(deployment.status) &&
    !timedOut &&
    consecutiveErrorsRef.current < MAX_CONSECUTIVE_ERRORS

  return (
    <div className="card" style={{ borderColor: '#3b82f6' }}>
      <div className="card-header">
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem', flexWrap: 'wrap' }}>
            <h2 className="card-title">Deployment #{deploymentId}</h2>
            {deployment && (
              <span className={getDeploymentBadgeClass(deployment.status)}>
                <span className="badge-dot" />
                {deployment.status}
              </span>
            )}
            {deployment && (
              <span className={getTriggerBadgeClass(deployment.trigger_type)}>{deployment.trigger_type}</span>
            )}
            {deployment?.rollback_of_deployment_id && (
              <span
                className={
                  deployment.status === 'SUCCESS'
                    ? 'badge badge-healthy'
                    : FAILED_DEPLOYMENT_STATUSES.has(deployment.status)
                      ? 'badge badge-danger'
                      : 'badge badge-warning'
                }
              >
                {deployment.status === 'SUCCESS'
                  ? `Recovery Succeeded (#${deployment.rollback_of_deployment_id})`
                  : FAILED_DEPLOYMENT_STATUSES.has(deployment.status)
                    ? `Recovery Failed (#${deployment.rollback_of_deployment_id})`
                    : `Recovering #${deployment.rollback_of_deployment_id}`}
              </span>
            )}
            {deployment?.status === 'SUCCESS' && (
              <span className={deployment.has_rollback_snapshot ? 'badge badge-healthy' : 'badge badge-info'}>
                {deployment.has_rollback_snapshot ? 'Rollback Snapshot Verified' : 'Legacy (No Snapshot)'}
              </span>
            )}
            {isPollingActive && (
              <span style={{ fontSize: '0.75rem', color: '#60a5fa' }}>
                Live polling every 2.5s...
              </span>
            )}
          </div>
          {deployment && (
            <p className="card-subtitle">
              {deployment.service_name || `Service #${deployment.service_id}`}
              {deployment.project_namespace ? ` (${deployment.project_namespace})` : ''} • Stage:{' '}
              <code>{deployment.current_stage}</code> • Started: {formatTimestamp(deployment.started_at)}
            </p>
          )}
        </div>

        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <button
            type="button"
            className="btn btn-secondary"
            style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
            onClick={() => {
              consecutiveErrorsRef.current = 0
              setTimedOut(false)
              fetchSnapshot()
            }}
          >
            Refresh
          </button>
          {onClose && (
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
              onClick={onClose}
            >
              Close
            </button>
          )}
        </div>
      </div>

      {/* Pipeline Progression Summary */}
      {deployment && (
        <div style={{ fontSize: '0.73rem', color: '#9ca3af', marginBottom: '0.6rem' }}>
          Pipeline:{' '}
          <code>
            QUEUED → CLONING → BUILDING → LOADING_IMAGE → DEPLOYING → VERIFYING → {deployment.status}
          </code>
        </div>
      )}

      {/* Stage Stepper */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))',
          gap: '0.5rem',
          marginBottom: '1rem',
        }}
      >
        {steps.map((item) => {
          const border =
            item.state === 'done'
              ? '#059669'
              : item.state === 'active'
                ? '#3b82f6'
                : item.state === 'failed'
                  ? '#ef4444'
                  : '#374151'
          const bg =
            item.state === 'done'
              ? 'rgba(16, 185, 129, 0.12)'
              : item.state === 'active'
                ? 'rgba(59, 130, 246, 0.15)'
                : item.state === 'failed'
                  ? 'rgba(239, 68, 68, 0.15)'
                  : '#111827'
          const color =
            item.state === 'done'
              ? '#34d399'
              : item.state === 'active'
                ? '#60a5fa'
                : item.state === 'failed'
                  ? '#f87171'
                  : '#6b7280'
          return (
            <div
              key={item.stage}
              style={{
                padding: '0.55rem 0.75rem',
                borderRadius: '6px',
                border: `1px solid ${border}`,
                backgroundColor: bg,
              }}
            >
              <div style={{ fontSize: '0.72rem', fontWeight: 700, color }}>{formatStageLabel(item.stage)}</div>
              <div style={{ fontSize: '0.68rem', color: '#9ca3af', textTransform: 'uppercase' }}>
                {item.state}
              </div>
            </div>
          )
        })}
      </div>

      {deployment && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <div style={{ padding: '0.65rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Source Commit SHA</div>
            <div style={{ fontSize: '0.8rem', marginTop: '0.2rem' }}>
              <code>{deployment.commit_sha ? deployment.commit_sha.slice(0, 12) : 'Pending...'}</code>
            </div>
            {deployment.commit_message && (
              <div style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                {deployment.commit_message}
              </div>
            )}
          </div>
          <div style={{ padding: '0.65rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Image Tag</div>
            <div style={{ fontSize: '0.78rem', marginTop: '0.2rem', wordBreak: 'break-all' }}>
              <code>{deployment.image_tag || 'Pending build...'}</code>
            </div>
          </div>
          <div style={{ padding: '0.65rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Duration &amp; Completion</div>
            <div style={{ fontSize: '0.8rem', marginTop: '0.2rem' }}>
              {deployment.duration_sec !== null && deployment.duration_sec !== undefined
                ? `${deployment.duration_sec}s`
                : 'Running...'}
            </div>
            <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.15rem' }}>
              Finished: {formatTimestamp(deployment.finished_at)}
            </div>
          </div>
        </div>
      )}

      {deployment?.rollback_of_deployment_id && (
        <div
          style={{
            padding: '0.7rem 0.9rem',
            backgroundColor:
              deployment.status === 'SUCCESS'
                ? 'rgba(16, 185, 129, 0.12)'
                : FAILED_DEPLOYMENT_STATUSES.has(deployment.status)
                  ? 'rgba(239, 68, 68, 0.14)'
                  : 'rgba(245, 158, 11, 0.14)',
            border:
              deployment.status === 'SUCCESS'
                ? '1px solid rgba(16, 185, 129, 0.35)'
                : FAILED_DEPLOYMENT_STATUSES.has(deployment.status)
                  ? '1px solid rgba(239, 68, 68, 0.35)'
                  : '1px solid rgba(245, 158, 11, 0.35)',
            borderRadius: '6px',
            fontSize: '0.8rem',
            color: '#e5e7eb',
            marginBottom: '0.9rem',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '0.6rem',
            flexWrap: 'wrap',
          }}
        >
          <div>
            <strong>
              {deployment.trigger_type === 'AUTO_ROLLBACK' ? 'Automatic Recovery Deployment' : 'Manual Rollback Deployment'}:
            </strong>{' '}
            Triggered for failed Deployment <strong>#{deployment.rollback_of_deployment_id}</strong> —{' '}
            {deployment.status === 'SUCCESS'
              ? 'Recovery succeeded and verified Kubernetes pod readiness.'
              : FAILED_DEPLOYMENT_STATUSES.has(deployment.status)
                ? `Recovery failed (${deployment.status}).`
                : `Recovery in progress (${deployment.current_stage}).`}
          </div>
          {onSelectDeployment && (
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.72rem', padding: '0.25rem 0.6rem' }}
              onClick={() => onSelectDeployment(deployment.rollback_of_deployment_id!)}
            >
              Inspect Failed #{deployment.rollback_of_deployment_id}
            </button>
          )}
        </div>
      )}

      {relatedRecoveries.length > 0 && (
        <div
          style={{
            padding: '0.7rem 0.9rem',
            backgroundColor: 'rgba(59, 130, 246, 0.12)',
            border: '1px solid rgba(59, 130, 246, 0.35)',
            borderRadius: '6px',
            fontSize: '0.78rem',
            color: '#e5e7eb',
            marginBottom: '0.9rem',
            display: 'flex',
            flexDirection: 'column',
            gap: '0.4rem',
          }}
        >
          <div style={{ fontWeight: 600, color: '#93c5fd' }}>
            Linked Recovery Deployments ({relatedRecoveries.length})
          </div>
          {relatedRecoveries.map((rec) => (
            <div
              key={rec.id}
              style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}
            >
              <span>
                Deployment <strong>#{rec.id}</strong> (<code>{rec.trigger_type}</code>) —{' '}
                {rec.status === 'SUCCESS'
                  ? 'Recovery Succeeded'
                  : FAILED_DEPLOYMENT_STATUSES.has(rec.status)
                    ? `Recovery Failed (${rec.status})`
                    : `In Progress (${rec.status})`}
              </span>
              {onSelectDeployment && (
                <button
                  type="button"
                  className="btn btn-secondary"
                  style={{ fontSize: '0.72rem', padding: '0.22rem 0.55rem' }}
                  onClick={() => onSelectDeployment(rec.id)}
                >
                  Inspect Recovery #{rec.id}
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {deployment?.error_summary && (
        <div
          style={{
            padding: '0.75rem 1rem',
            backgroundColor: 'rgba(239, 68, 68, 0.14)',
            border: '1px solid rgba(239, 68, 68, 0.35)',
            borderRadius: '6px',
            color: '#fca5a5',
            fontSize: '0.82rem',
            marginBottom: '1rem',
          }}
        >
          <strong>Failure Summary:</strong> {deployment.error_summary}
        </div>
      )}

      {pollError && (
        <div
          style={{
            padding: '0.65rem 0.9rem',
            backgroundColor: 'rgba(251, 191, 36, 0.12)',
            border: '1px solid rgba(251, 191, 36, 0.3)',
            borderRadius: '6px',
            color: '#fcd34d',
            fontSize: '0.8rem',
            marginBottom: '0.85rem',
          }}
        >
          Polling error: {pollError}
        </div>
      )}

      {timedOut && (
        <div
          style={{
            padding: '0.65rem 0.9rem',
            backgroundColor: 'rgba(251, 191, 36, 0.12)',
            border: '1px solid rgba(251, 191, 36, 0.3)',
            borderRadius: '6px',
            color: '#fcd34d',
            fontSize: '0.8rem',
            marginBottom: '0.85rem',
          }}
        >
          Live polling paused after reaching client timeout. Click Refresh to check current status.
        </div>
      )}

      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.4rem' }}>
          <h3 style={{ fontSize: '0.78rem', fontWeight: 600, color: '#9ca3af', textTransform: 'uppercase' }}>
            Build &amp; Rollout Logs (Secrets Redacted)
          </h3>
          {logs?.truncated && (
            <span className="badge badge-warning">Bounded Tail Shown</span>
          )}
        </div>
        {loading ? (
          <div style={{ padding: '1rem', color: '#9ca3af', fontSize: '0.82rem' }}>
            Loading deployment logs...
          </div>
        ) : (
          <pre
            style={{
              backgroundColor: '#030712',
              border: '1px solid #374151',
              borderRadius: '6px',
              padding: '0.85rem',
              color: '#d1d5db',
              fontSize: '0.76rem',
              lineHeight: 1.45,
              maxHeight: '280px',
              overflowY: 'auto',
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-word',
            }}
          >
            {logs?.log_content ? logs.log_content : 'No build or rollout log lines recorded yet.'}
          </pre>
        )}
      </div>
    </div>
  )
}
