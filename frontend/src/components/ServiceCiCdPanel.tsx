import { useCallback, useEffect, useState, type FC } from 'react'
import {
  generateServiceWebhookSecretApi,
  getServiceWebhookConfigApi,
  listServiceWebhookDeliveriesApi,
  revokeServiceWebhookSecretApi,
  syncServiceCiApi,
  updateServiceWebhookConfigApi,
} from '../api/webhooks'
import {
  CISyncResponse,
  Service,
  WebhookConfig,
  WebhookDelivery,
  WebhookSecretGenerateResponse,
} from '../types'
import {
  formatTimestamp,
  getCiStatusBadge,
  getDeliveryOutcomeBadge,
} from '../utils/deploymentStatus'

interface ServiceCiCdPanelProps {
  token: string
  service: Service
  hasActiveDeployment: boolean
  onDeploymentQueued: (deploymentId: number) => void
  onUpdated: () => void
}

type ConfirmAction = 'enable_auto' | 'disable_auto' | 'rotate_secret' | 'revoke_secret' | null

export const ServiceCiCdPanel: FC<ServiceCiCdPanelProps> = ({
  token,
  service,
  hasActiveDeployment,
  onDeploymentQueued,
  onUpdated,
}) => {
  const [config, setConfig] = useState<WebhookConfig | null>(null)
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [oneTimeSecret, setOneTimeSecret] = useState<WebhookSecretGenerateResponse | null>(null)
  const [copiedField, setCopiedField] = useState<string | null>(null)
  const [confirmAction, setConfirmAction] = useState<ConfirmAction>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [lastSyncResult, setLastSyncResult] = useState<CISyncResponse | null>(null)

  // Clear one-time plaintext secret whenever inspected service changes or unmounts.
  useEffect(() => {
    setOneTimeSecret(null)
    setConfirmAction(null)
    setLastSyncResult(null)
    setNotice(null)
    setError(null)
    setCopiedField(null)
    return () => {
      setOneTimeSecret(null)
    }
  }, [service.id])

  const loadCiCdState = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [cfg, deliv] = await Promise.all([
        getServiceWebhookConfigApi(token, service.id),
        listServiceWebhookDeliveriesApi(token, service.id, 15, 0),
      ])
      setConfig(cfg)
      setDeliveries(deliv)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load CI/CD configuration')
    } finally {
      setLoading(false)
    }
  }, [token, service.id])

  useEffect(() => {
    loadCiCdState()
  }, [loadCiCdState])

  const handleCopyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedField(label)
      setTimeout(() => setCopiedField(null), 2500)
    } catch {
      setError('Clipboard access unavailable; copy the value manually before dismissing.')
    }
  }

  const handleGenerateOrRotateSecret = async () => {
    setBusyAction('secret')
    setError(null)
    setNotice(null)
    try {
      const resp = await generateServiceWebhookSecretApi(token, service.id)
      setOneTimeSecret(resp)
      setConfirmAction(null)
      setNotice(
        'Generated new webhook secret. Copy it into GitHub repo secrets immediately — it cannot be retrieved later.'
      )
      await loadCiCdState()
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to generate webhook secret')
    } finally {
      setBusyAction(null)
    }
  }

  const handleRevokeSecret = async () => {
    setBusyAction('revoke')
    setError(null)
    setNotice(null)
    try {
      const updated = await revokeServiceWebhookSecretApi(token, service.id)
      setOneTimeSecret(null)
      setConfig(updated)
      setConfirmAction(null)
      setNotice('Webhook secret revoked and automatic deployment disabled.')
      await loadCiCdState()
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to revoke webhook secret')
    } finally {
      setBusyAction(null)
    }
  }

  const handleToggleAutoDeploy = async (enable: boolean) => {
    setBusyAction('toggle')
    setError(null)
    setNotice(null)
    try {
      const updated = await updateServiceWebhookConfigApi(token, service.id, {
        auto_deploy_enabled: enable,
      })
      setConfig(updated)
      setConfirmAction(null)
      setNotice(
        enable
          ? `Automatic deployment enabled for '${service.name}' on branch '${service.git_branch}'.`
          : `Automatic deployment disabled for '${service.name}'. Manual Deploy, Scale, Restart, and Rollback remain available.`
      )
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to update automatic deployment setting')
    } finally {
      setBusyAction(null)
    }
  }

  const handleToggleCiRequired = async () => {
    if (!config) return
    setBusyAction('ci_req')
    setError(null)
    setNotice(null)
    try {
      const updated = await updateServiceWebhookConfigApi(token, service.id, {
        ci_required: !config.ci_required,
      })
      setConfig(updated)
      setNotice(
        updated.ci_required
          ? 'Required GitHub CI check enforcement enabled.'
          : 'GitHub CI check requirement disabled for incoming webhooks.'
      )
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to update CI requirement')
    } finally {
      setBusyAction(null)
    }
  }

  const handleCiSync = async () => {
    setBusyAction('sync')
    setError(null)
    setNotice(null)
    try {
      const result = await syncServiceCiApi(token, service.id)
      setLastSyncResult(result)
      await loadCiCdState()
      onUpdated()
      if (result.queued && result.deployment_id) {
        setNotice(
          `CI passed for ${result.commit_sha?.slice(0, 8)} and queued Deployment #${result.deployment_id}.`
        )
        onDeploymentQueued(result.deployment_id)
      } else {
        setNotice(result.detail)
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to execute CI Sync')
    } finally {
      setBusyAction(null)
    }
  }

  const ciBadge = getCiStatusBadge(config?.last_ci_status ?? service.last_ci_status)
  const latestDelivery = deliveries[0] || null

  return (
    <div
      style={{
        marginBottom: '1.25rem',
        padding: '1rem',
        backgroundColor: '#111827',
        borderRadius: '6px',
        border: '1px solid #374151',
      }}
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.85rem', flexWrap: 'wrap', gap: '0.5rem' }}>
        <div>
          <h3 style={{ fontSize: '0.9rem', fontWeight: 700, color: '#f9fafb' }}>
            GitHub CI/CD &amp; Webhook Automation
          </h3>
          <p style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.15rem' }}>
            Tracking <code>{config?.git_repo_url || service.git_repo_url}</code> (branch{' '}
            <code>{config?.git_branch || service.git_branch}</code>) •{' '}
            <strong style={{ color: '#d1d5db' }}>CI SUCCESS does not equal Deployment SUCCESS</strong> until Kubernetes pod readiness passes.
          </p>
        </div>
        <button
          type="button"
          className="btn btn-secondary"
          style={{ fontSize: '0.74rem', padding: '0.3rem 0.65rem' }}
          disabled={loading}
          onClick={loadCiCdState}
        >
          {loading ? 'Loading...' : 'Refresh CI/CD'}
        </button>
      </div>

      {error && (
        <div
          style={{
            padding: '0.65rem 0.85rem',
            backgroundColor: 'rgba(239, 68, 68, 0.14)',
            border: '1px solid rgba(239, 68, 68, 0.35)',
            borderRadius: '6px',
            color: '#fca5a5',
            fontSize: '0.8rem',
            marginBottom: '0.75rem',
          }}
        >
          {error}
        </div>
      )}

      {notice && (
        <div
          style={{
            padding: '0.65rem 0.85rem',
            backgroundColor: 'rgba(16, 185, 129, 0.12)',
            border: '1px solid rgba(16, 185, 129, 0.3)',
            borderRadius: '6px',
            color: '#6ee7b7',
            fontSize: '0.8rem',
            marginBottom: '0.75rem',
          }}
        >
          {notice}
        </div>
      )}

      {/* One-time Webhook Secret Display (Temporary in-memory state only) */}
      {oneTimeSecret && (
        <div
          style={{
            padding: '0.85rem',
            backgroundColor: 'rgba(120, 53, 15, 0.3)',
            border: '1px solid #f59e0b',
            borderRadius: '6px',
            marginBottom: '0.85rem',
          }}
        >
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
            <strong style={{ color: '#fcd34d', fontSize: '0.84rem' }}>
              Copy Webhook Secret Now (Shown Once Only)
            </strong>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.72rem', padding: '0.2rem 0.5rem' }}
              onClick={() => setOneTimeSecret(null)}
            >
              Dismiss Secret
            </button>
          </div>
          <p style={{ fontSize: '0.75rem', color: '#fde68a', marginTop: '0.3rem' }}>
            {oneTimeSecret.note} Never stored in browser storage or returned on subsequent reads.
          </p>
          <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', marginTop: '0.5rem', flexWrap: 'wrap' }}>
            <code
              style={{
                padding: '0.35rem 0.6rem',
                backgroundColor: '#030712',
                border: '1px solid #4b5563',
                borderRadius: '4px',
                fontSize: '0.76rem',
                color: '#f9fafb',
                wordBreak: 'break-all',
              }}
            >
              {oneTimeSecret.webhook_secret}
            </code>
            <button
              type="button"
              className="btn btn-primary"
              style={{ fontSize: '0.72rem', padding: '0.3rem 0.6rem' }}
              onClick={() => handleCopyText('secret', oneTimeSecret.webhook_secret)}
            >
              {copiedField === 'secret' ? 'Copied!' : 'Copy Secret'}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.72rem', padding: '0.3rem 0.6rem' }}
              onClick={() => handleCopyText('endpoint', oneTimeSecret.webhook_endpoint)}
            >
              {copiedField === 'endpoint' ? 'Copied Path!' : 'Copy Endpoint Path'}
            </button>
          </div>
        </div>
      )}

      {/* Confirmation Dialog Bar */}
      {confirmAction && (
        <div
          style={{
            padding: '0.75rem',
            backgroundColor: 'rgba(30, 58, 138, 0.25)',
            border: '1px solid #3b82f6',
            borderRadius: '6px',
            marginBottom: '0.85rem',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: '0.75rem',
            flexWrap: 'wrap',
          }}
        >
          <div style={{ fontSize: '0.8rem', color: '#e5e7eb' }}>
            {confirmAction === 'enable_auto' &&
              `Confirm enabling automatic CD deployments on passing CI for '${service.name}' (${service.git_branch})?`}
            {confirmAction === 'disable_auto' &&
              `Confirm disabling automatic CD deployments for '${service.name}'? Manual Deploy, Scale, Restart, and Rollback remain active.`}
            {confirmAction === 'rotate_secret' &&
              `Rotating the webhook secret immediately invalidates the existing GitHub secret for '${service.name}'. Proceed?`}
            {confirmAction === 'revoke_secret' &&
              `Revoking the webhook secret disables automatic webhook deployments for '${service.name}'. Proceed?`}
          </div>
          <div style={{ display: 'flex', gap: '0.45rem' }}>
            <button
              type="button"
              className={confirmAction === 'revoke_secret' ? 'btn btn-danger' : 'btn btn-primary'}
              style={{ fontSize: '0.74rem', padding: '0.3rem 0.65rem' }}
              disabled={busyAction !== null}
              onClick={() => {
                if (confirmAction === 'enable_auto') handleToggleAutoDeploy(true)
                else if (confirmAction === 'disable_auto') handleToggleAutoDeploy(false)
                else if (confirmAction === 'rotate_secret') handleGenerateOrRotateSecret()
                else if (confirmAction === 'revoke_secret') handleRevokeSecret()
              }}
            >
              {busyAction ? 'Applying...' : 'Confirm'}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.74rem', padding: '0.3rem 0.65rem' }}
              disabled={busyAction !== null}
              onClick={() => setConfirmAction(null)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {/* Status Summary Cards */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
          gap: '0.75rem',
          marginBottom: '0.9rem',
        }}
      >
        <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Latest GitHub CI Status</div>
          <div style={{ marginTop: '0.25rem', display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
            <span className={ciBadge.cls}>
              <span className="badge-dot" />
              {ciBadge.label}
            </span>
          </div>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.3rem' }}>
            SHA: <code>{config?.last_ci_commit_sha ? config.last_ci_commit_sha.slice(0, 8) : '—'}</code> •{' '}
            {formatTimestamp(config?.last_ci_checked_at)}
          </div>
        </div>

        <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Auto-Deployment &amp; CI Gate</div>
          <div style={{ marginTop: '0.25rem', display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
            <span className={config?.auto_deploy_enabled ? 'badge badge-healthy' : 'badge badge-info'}>
              {config?.auto_deploy_enabled ? 'Auto-Deploy ON' : 'Manual Only'}
            </span>
            <span className="badge badge-info">
              Checks: test, docker-build {config?.ci_required === false ? '(Optional)' : '(Required)'}
            </span>
          </div>
          <div style={{ fontSize: '0.68rem', color: '#6b7280', marginTop: '0.3rem' }}>
            Manual Deploy remains active regardless of toggle.
          </div>
        </div>

        <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Webhook Secret &amp; Endpoint</div>
          <div style={{ marginTop: '0.25rem' }}>
            <span className={config?.webhook_configured ? 'badge badge-healthy' : 'badge badge-warning'}>
              {config?.webhook_configured ? 'Secret Configured (Fernet)' : 'Not Configured'}
            </span>
          </div>
          <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.3rem', wordBreak: 'break-all' }}>
            <code>{config?.webhook_endpoint || `/api/v1/webhooks/github/${service.id}`}</code>
          </div>
        </div>

        <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Latest Webhook Delivery</div>
          <div style={{ marginTop: '0.25rem' }}>
            {latestDelivery ? (
              <span className={getDeliveryOutcomeBadge(latestDelivery.outcome)}>
                {latestDelivery.outcome}
              </span>
            ) : (
              <span className="badge badge-info">No Deliveries Yet</span>
            )}
          </div>
          <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.3rem' }}>
            {latestDelivery
              ? `${latestDelivery.event_type} • ${formatTimestamp(latestDelivery.received_at)}`
              : 'Use CI Sync while running locally.'}
          </div>
        </div>
      </div>

      {/* Action Controls */}
      <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap', marginBottom: '0.9rem' }}>
        <button
          type="button"
          className="btn btn-primary"
          style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
          disabled={busyAction !== null || hasActiveDeployment}
          onClick={handleCiSync}
          title="Query GitHub Actions REST API for configured branch & trigger CD if CI passed and Auto-Deploy is enabled"
        >
          {busyAction === 'sync' ? 'Checking GitHub CI...' : 'Check CI & Sync Deploy'}
        </button>

        <button
          type="button"
          className="btn btn-secondary"
          style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
          disabled={busyAction !== null || !config}
          onClick={() =>
            setConfirmAction(config?.auto_deploy_enabled ? 'disable_auto' : 'enable_auto')
          }
        >
          {config?.auto_deploy_enabled ? 'Disable Auto-Deploy' : 'Enable Auto-Deploy'}
        </button>

        <button
          type="button"
          className="btn btn-secondary"
          style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
          disabled={busyAction !== null || !config}
          onClick={handleToggleCiRequired}
        >
          {config?.ci_required ? 'CI Gate: Required' : 'CI Gate: Bypassed'}
        </button>

        <button
          type="button"
          className="btn btn-secondary"
          style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
          disabled={busyAction !== null}
          onClick={() => {
            if (config?.webhook_configured) {
              setConfirmAction('rotate_secret')
            } else {
              handleGenerateOrRotateSecret()
            }
          }}
        >
          {config?.webhook_configured ? 'Rotate Webhook Secret' : 'Generate Webhook Secret'}
        </button>

        {config?.webhook_configured && (
          <button
            type="button"
            className="btn btn-danger"
            style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
            disabled={busyAction !== null}
            onClick={() => setConfirmAction('revoke_secret')}
          >
            Revoke Secret
          </button>
        )}
      </div>

      {lastSyncResult && (
        <div
          style={{
            padding: '0.6rem 0.8rem',
            backgroundColor: '#1f2937',
            borderRadius: '6px',
            border: '1px solid #374151',
            fontSize: '0.78rem',
            color: '#d1d5db',
            marginBottom: '0.9rem',
          }}
        >
          <strong>Last CI Sync Result:</strong> CI=<code>{lastSyncResult.ci_status}</code> •{' '}
          Commit=<code>{lastSyncResult.commit_sha ? lastSyncResult.commit_sha.slice(0, 8) : 'none'}</code> •{' '}
          Queued=<code>{String(lastSyncResult.queued)}</code>
          {lastSyncResult.deployment_id ? ` (Deployment #${lastSyncResult.deployment_id})` : ''} —{' '}
          {lastSyncResult.detail}
        </div>
      )}

      {/* Webhook Delivery & CI Sync Audit History */}
      <div>
        <h4 style={{ fontSize: '0.76rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.45rem', textTransform: 'uppercase' }}>
          Webhook &amp; CI Sync Delivery History ({deliveries.length})
        </h4>
        {deliveries.length === 0 ? (
          <div style={{ fontSize: '0.78rem', color: '#6b7280' }}>
            No webhook deliveries or CI Sync events recorded for this service yet.
          </div>
        ) : (
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  <th>Delivery ID</th>
                  <th>Event</th>
                  <th>Repo / Ref</th>
                  <th>Commit</th>
                  <th>CI Status</th>
                  <th>Outcome</th>
                  <th>Deployment</th>
                  <th>Received</th>
                  <th>Diagnostic</th>
                </tr>
              </thead>
              <tbody>
                {deliveries.map((del) => (
                  <tr key={del.id}>
                    <td style={{ maxWidth: '170px', wordBreak: 'break-all' }}>
                      <code>{del.delivery_id}</code>
                    </td>
                    <td>{del.event_type}</td>
                    <td style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                      <div>{del.repository_full_name || '—'}</div>
                      <div><code>{del.git_ref || '—'}</code></div>
                    </td>
                    <td><code>{del.commit_sha ? del.commit_sha.slice(0, 8) : '—'}</code></td>
                    <td>
                      <span className={getCiStatusBadge(del.ci_status).cls}>
                        {del.ci_status || '—'}
                      </span>
                    </td>
                    <td>
                      <span className={getDeliveryOutcomeBadge(del.outcome)}>{del.outcome}</span>
                    </td>
                    <td>
                      {del.deployment_id ? <strong>#{del.deployment_id}</strong> : 'No'}
                    </td>
                    <td style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                      {formatTimestamp(del.received_at)}
                    </td>
                    <td style={{ fontSize: '0.72rem', color: '#9ca3af', maxWidth: '220px' }}>
                      {del.detail || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
