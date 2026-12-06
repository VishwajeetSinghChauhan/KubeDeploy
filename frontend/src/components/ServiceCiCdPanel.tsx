import { useCallback, useEffect, useMemo, useState, type FC, type FormEvent } from 'react'
import {
  generateServiceWebhookSecretApi,
  getServiceWebhookConfigApi,
  listServiceWebhookDeliveriesApi,
  revokeServiceWebhookSecretApi,
  syncServiceCiApi,
  updateServiceWebhookConfigApi,
} from '../api/webhooks'
import {
  AutoDeployMode,
  CISyncResponse,
  Deployment,
  Service,
  WebhookConfig,
  WebhookDelivery,
  WebhookSecretGenerateResponse,
} from '../types'
import { CompactCodeCell } from './CompactCodeCell'
import {
  deriveServiceAutomationState,
  formatTimestamp,
  getAutoDeployModeLabel,
  getCiStatusBadge,
  getDeliveryOutcomeBadge,
} from '../utils/deploymentStatus'

interface ServiceCiCdPanelProps {
  token: string
  service: Service
  hasActiveDeployment: boolean
  activeDeployment?: Deployment | null
  onDeploymentQueued: (deploymentId: number) => void
  onUpdated: () => void
}

type ConfirmAction = 'rotate_secret' | 'revoke_secret' | null

export const ServiceCiCdPanel: FC<ServiceCiCdPanelProps> = ({
  token,
  service,
  hasActiveDeployment,
  activeDeployment = null,
  onDeploymentQueued,
  onUpdated,
}) => {
  const [config, setConfig] = useState<WebhookConfig | null>(null)
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([])
  const [loading, setLoading] = useState<boolean>(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  // Explicit editable draft state (never auto-saved or silently mutated)
  const [draftAutoDeploy, setDraftAutoDeploy] = useState<boolean>(Boolean(service.auto_deploy_enabled))
  const [draftMode, setDraftMode] = useState<AutoDeployMode>(service.auto_deploy_mode || 'ci_polling')
  const [draftPollInterval, setDraftPollInterval] = useState<string>(String(service.poll_interval_sec ?? 120))
  const [draftCiRequired, setDraftCiRequired] = useState<boolean>(service.ci_required !== false)
  const [draftAutoRollback, setDraftAutoRollback] = useState<boolean>(Boolean(service.auto_rollback_enabled))
  const [hasUnsavedEdits, setHasUnsavedEdits] = useState<boolean>(false)

  const [oneTimeSecret, setOneTimeSecret] = useState<WebhookSecretGenerateResponse | null>(null)
  const [copiedField, setCopiedField] = useState<string | null>(null)
  const [confirmAction, setConfirmAction] = useState<ConfirmAction>(null)
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [lastSyncResult, setLastSyncResult] = useState<CISyncResponse | null>(null)

  const syncDraftFromConfig = useCallback((cfg: WebhookConfig) => {
    setDraftAutoDeploy(Boolean(cfg.auto_deploy_enabled))
    setDraftMode((cfg.auto_deploy_mode || 'ci_polling') as AutoDeployMode)
    setDraftPollInterval(String(cfg.poll_interval_sec ?? 120))
    setDraftCiRequired(cfg.ci_required !== false)
    setDraftAutoRollback(Boolean(cfg.auto_rollback_enabled))
    setHasUnsavedEdits(false)
  }, [])

  // Clear one-time plaintext secret whenever inspected service changes or unmounts.
  useEffect(() => {
    setOneTimeSecret(null)
    setConfirmAction(null)
    setLastSyncResult(null)
    setNotice(null)
    setError(null)
    setCopiedField(null)
    setDraftAutoDeploy(Boolean(service.auto_deploy_enabled))
    setDraftMode(service.auto_deploy_mode || 'ci_polling')
    setDraftPollInterval(String(service.poll_interval_sec ?? 120))
    setDraftCiRequired(service.ci_required !== false)
    setDraftAutoRollback(Boolean(service.auto_rollback_enabled))
    setHasUnsavedEdits(false)
    return () => {
      setOneTimeSecret(null)
    }
  }, [service.id])

  const loadCiCdState = useCallback(
    async (preserveDraft = false) => {
      setLoading(true)
      setError(null)
      try {
        const [cfg, deliv] = await Promise.all([
          getServiceWebhookConfigApi(token, service.id),
          listServiceWebhookDeliveriesApi(token, service.id, 15, 0),
        ])
        setConfig(cfg)
        setDeliveries(deliv)
        if (!preserveDraft) {
          syncDraftFromConfig(cfg)
        }
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : 'Failed to load CI/CD automation configuration')
      } finally {
        setLoading(false)
      }
    },
    [token, service.id, syncDraftFromConfig]
  )

  useEffect(() => {
    loadCiCdState(false)
  }, [loadCiCdState])

  const isDirty = useMemo(() => {
    if (!config) return hasUnsavedEdits
    const parsedPoll = Number(draftPollInterval)
    return (
      draftAutoDeploy !== Boolean(config.auto_deploy_enabled) ||
      draftMode !== ((config.auto_deploy_mode || 'ci_polling') as AutoDeployMode) ||
      parsedPoll !== (config.poll_interval_sec ?? 120) ||
      draftCiRequired !== Boolean(config.ci_required) ||
      draftAutoRollback !== Boolean(config.auto_rollback_enabled)
    )
  }, [config, draftAutoDeploy, draftMode, draftPollInterval, draftCiRequired, draftAutoRollback, hasUnsavedEdits])

  const handleCopyText = async (label: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedField(label)
      setTimeout(() => setCopiedField(null), 2500)
    } catch {
      setError('Clipboard access unavailable; copy the value manually before dismissing.')
    }
  }

  const handleSaveConfiguration = async (e: FormEvent) => {
    e.preventDefault()
    if (!config) return
    setError(null)
    setNotice(null)

    const parsedInterval = Number(draftPollInterval)
    if (!Number.isInteger(parsedInterval) || parsedInterval < 30 || parsedInterval > 3600) {
      setError('Polling interval must be a whole number between 30 and 3600 seconds.')
      return
    }
    if (draftAutoDeploy && !draftCiRequired) {
      setError('Mandatory GitHub CI verification cannot be disabled while Auto-Deploy is enabled.')
      return
    }

    setBusyAction('save_config')
    try {
      const updated = await updateServiceWebhookConfigApi(token, service.id, {
        auto_deploy_enabled: draftAutoDeploy,
        auto_deploy_mode: draftMode,
        poll_interval_sec: parsedInterval,
        ci_required: draftCiRequired,
        auto_rollback_enabled: draftAutoRollback,
      })
      setConfig(updated)
      syncDraftFromConfig(updated)
      setNotice(
        updated.auto_deploy_enabled
          ? `Saved automation configuration: Auto-Deploy ON (${getAutoDeployModeLabel(updated.auto_deploy_mode)}), Auto-Rollback ${updated.auto_rollback_enabled ? 'ON' : 'OFF'}.`
          : `Saved automation configuration: Manual Only (Auto-Deploy OFF), Auto-Rollback ${updated.auto_rollback_enabled ? 'ON' : 'OFF'}.`
      )
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save automation configuration')
    } finally {
      setBusyAction(null)
    }
  }

  const handleResetDraft = () => {
    if (!config) return
    syncDraftFromConfig(config)
    setError(null)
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
        'Generated new webhook secret without modifying your automation mode. Copy it into GitHub secrets immediately — it will not be shown again.'
      )
      await loadCiCdState(true)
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
      syncDraftFromConfig(updated)
      setConfirmAction(null)
      setNotice('Webhook secret revoked.')
      await loadCiCdState(false)
      onUpdated()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to revoke webhook secret')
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
      await loadCiCdState(hasUnsavedEdits)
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

  const effectiveSource = config || service
  const savedMode = (effectiveSource.auto_deploy_mode || 'ci_polling') as AutoDeployMode
  const provenance = deriveServiceAutomationState(effectiveSource, activeDeployment)
  const ciBadge = getCiStatusBadge(effectiveSource.last_ci_status)
  const latestDelivery = deliveries[0] || null
  const webhookActiveInDraft = draftMode === 'webhook' || draftMode === 'both'
  const pollingActiveInSaved = savedMode === 'ci_polling' || savedMode === 'both'

  const requestedInterval = effectiveSource.poll_interval_sec ?? 120
  const effectiveInterval = config?.effective_poll_interval_sec ?? (pollingActiveInSaved ? requestedInterval : null)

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
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: '0.85rem',
          flexWrap: 'wrap',
          gap: '0.5rem',
        }}
      >
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
            <h3 style={{ fontSize: '0.95rem', fontWeight: 700, color: '#f9fafb' }}>
              CI/CD Automation &amp; Auto-Rollback Controls
            </h3>
            <span className={provenance.badgeClass}>
              <span className="badge-dot" />
              {provenance.label}
            </span>
          </div>
          <p style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Tracking <code>{config?.git_repo_url || service.git_repo_url}</code> (branch{' '}
            <code>{config?.git_branch || service.git_branch}</code>) •{' '}
            <strong style={{ color: '#d1d5db' }}>{provenance.modeLabel}</strong> • {provenance.detail}
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
          <button
            type="button"
            className="btn btn-secondary"
            style={{ fontSize: '0.74rem', padding: '0.32rem 0.65rem' }}
            disabled={busyAction !== null || hasActiveDeployment}
            onClick={handleCiSync}
            title="Optional manual fallback: query GitHub Actions REST API for configured branch & trigger CD if Auto-Deploy is ON"
          >
            {busyAction === 'sync' ? 'Checking GitHub CI...' : 'Check CI & Sync Deploy'}
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            style={{ fontSize: '0.74rem', padding: '0.32rem 0.65rem' }}
            disabled={loading || busyAction !== null}
            onClick={() => loadCiCdState(false)}
          >
            {loading ? 'Loading...' : 'Refresh CI/CD'}
          </button>
        </div>
      </div>

      {error && (
        <div
          role="alert"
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
          role="status"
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

      {effectiveSource.last_poll_error && (
        <div
          role="alert"
          style={{
            padding: '0.65rem 0.85rem',
            backgroundColor: 'rgba(245, 158, 11, 0.14)',
            border: '1px solid rgba(245, 158, 11, 0.35)',
            borderRadius: '6px',
            color: '#fcd34d',
            fontSize: '0.78rem',
            marginBottom: '0.75rem',
            wordBreak: 'break-word',
          }}
        >
          <strong>Last Polling Diagnostic:</strong> {effectiveSource.last_poll_error}
        </div>
      )}

      {/* Stage 3: Commit Provenance & Polling Status Cards */}
      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(215px, 1fr))',
          gap: '0.75rem',
          marginBottom: '0.95rem',
        }}
      >
        <div style={{ padding: '0.7rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Commit Provenance</div>
          <div style={{ fontSize: '0.74rem', color: '#e5e7eb', marginTop: '0.3rem', display: 'flex', flexDirection: 'column', gap: '0.2rem' }}>
            <div>
              Latest GitHub:{' '}
              <code>{effectiveSource.latest_remote_commit_sha ? effectiveSource.latest_remote_commit_sha.slice(0, 8) : 'Not checked'}</code>
            </div>
            <div>
              Verified CI:{' '}
              <code>{effectiveSource.last_ci_commit_sha ? effectiveSource.last_ci_commit_sha.slice(0, 8) : 'None'}</code>{' '}
              {provenance.hasStaleCi && (
                <span className="badge badge-warning" style={{ fontSize: '0.65rem' }}>
                  Stale CI
                </span>
              )}
            </div>
            <div>
              Deployed:{' '}
              <code>{effectiveSource.deployed_commit_sha ? effectiveSource.deployed_commit_sha.slice(0, 8) : service.current_image ? 'Image present' : 'None'}</code>
            </div>
            {effectiveSource.last_failed_commit_sha && (
              <div style={{ color: '#fca5a5' }}>
                Failed Commit: <code>{effectiveSource.last_failed_commit_sha.slice(0, 8)}</code>
              </div>
            )}
          </div>
        </div>

        <div style={{ padding: '0.7rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>GitHub CI Verification</div>
          <div style={{ marginTop: '0.25rem', display: 'flex', alignItems: 'center', gap: '0.45rem', flexWrap: 'wrap' }}>
            <span className={ciBadge.cls}>
              <span className="badge-dot" />
              {ciBadge.label}
            </span>
            {provenance.isRemoteCiVerified && (
              <span className="badge badge-healthy" style={{ fontSize: '0.66rem' }}>
                Matches Remote HEAD
              </span>
            )}
            {provenance.hasStaleCi && (
              <span className="badge badge-warning" style={{ fontSize: '0.66rem' }}>
                For Older Commit
              </span>
            )}
          </div>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.35rem' }}>
            Checked: {formatTimestamp(effectiveSource.last_ci_checked_at)}
          </div>
        </div>

        <div style={{ padding: '0.7rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Polling Worker &amp; Cadence</div>
          <div style={{ marginTop: '0.25rem', display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
            <span className={config?.ci_polling_active ? 'badge badge-healthy' : 'badge badge-info'}>
              {config?.ci_polling_active
                ? 'Worker Active'
                : effectiveSource.auto_deploy_enabled && pollingActiveInSaved
                  ? 'Polling Enabled'
                  : savedMode === 'webhook'
                    ? 'Webhook Only'
                    : 'Polling Disabled'}
            </span>
            {effectiveSource.last_poll_status && (
              <span className="badge badge-info">{effectiveSource.last_poll_status}</span>
            )}
          </div>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.35rem' }}>
            {effectiveInterval !== null
              ? `Effective: ${effectiveInterval}s (Requested: ${requestedInterval}s)`
              : `Requested: ${requestedInterval}s (Polling inactive)`}
          </div>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.15rem' }}>
            Last Poll: {formatTimestamp(effectiveSource.last_poll_at)}
          </div>
        </div>

        <div style={{ padding: '0.7rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
          <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>Auto-Rollback &amp; Snapshot</div>
          <div style={{ marginTop: '0.25rem', display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
            <span className={effectiveSource.auto_rollback_enabled ? 'badge badge-healthy' : 'badge badge-info'}>
              {effectiveSource.auto_rollback_enabled ? 'Auto-Rollback ON' : 'Auto-Rollback OFF'}
            </span>
            <span className={config?.auto_rollback_ready ? 'badge badge-healthy' : 'badge badge-warning'}>
              {config?.auto_rollback_ready ? 'Snapshot Ready' : 'No Verified Snapshot'}
            </span>
          </div>
          <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.35rem' }}>
            {config?.auto_rollback_ready
              ? 'Verified v2 Kubernetes release snapshot available for recovery.'
              : 'Deploy once post-migration to capture a verified release snapshot.'}
          </div>
        </div>
      </div>

      {/* Stage 2: Service Automation Configuration Form */}
      <form
        onSubmit={handleSaveConfiguration}
        style={{
          padding: '0.9rem',
          backgroundColor: '#0f172a',
          borderRadius: '6px',
          border: '1px solid #374151',
          marginBottom: '0.95rem',
        }}
      >
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '0.75rem',
            flexWrap: 'wrap',
            gap: '0.5rem',
          }}
        >
          <div>
            <h4 style={{ fontSize: '0.82rem', fontWeight: 700, color: '#f9fafb' }}>
              Automation Policy Configuration
            </h4>
            <p style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.1rem' }}>
              Changes apply only when you click <strong>Save Configuration</strong>. Existing services remain Manual Only until saved.
            </p>
          </div>
          {isDirty && <span className="badge badge-warning">Unsaved Changes</span>}
        </div>

        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
            gap: '0.85rem',
            marginBottom: '0.85rem',
          }}
        >
          {/* 1. Auto-Deploy Toggle */}
          <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
            <label
              htmlFor={`auto-deploy-toggle-${service.id}`}
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', cursor: 'pointer' }}
            >
              <span style={{ fontSize: '0.78rem', fontWeight: 600, color: '#f9fafb' }}>
                Auto-Deploy Enabled
              </span>
              <input
                id={`auto-deploy-toggle-${service.id}`}
                type="checkbox"
                checked={draftAutoDeploy}
                disabled={busyAction !== null || loading}
                onChange={(e) => {
                  const checked = e.target.checked
                  setDraftAutoDeploy(checked)
                  if (checked && !draftCiRequired) {
                    setDraftCiRequired(true)
                  }
                  setHasUnsavedEdits(true)
                }}
              />
            </label>
            <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.3rem' }}>
              {draftAutoDeploy
                ? 'Automatically deploys new branch commits once GitHub Actions CI passes.'
                : 'Manual Only — automatic webhook/polling deployments are disabled.'}
            </div>
          </div>

          {/* 2. Explicit Mode Selection */}
          <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
            <label
              htmlFor={`auto-deploy-mode-${service.id}`}
              style={{ display: 'block', fontSize: '0.78rem', fontWeight: 600, color: '#f9fafb', marginBottom: '0.3rem' }}
            >
              Automation Mode
            </label>
            <select
              id={`auto-deploy-mode-${service.id}`}
              className="form-input"
              style={{ fontSize: '0.76rem', padding: '0.35rem 0.5rem' }}
              value={draftMode}
              disabled={busyAction !== null || loading}
              onChange={(e) => {
                setDraftMode(e.target.value as AutoDeployMode)
                setHasUnsavedEdits(true)
              }}
            >
              <option value="ci_polling">Automatic CI Polling (Recommended — no tunnel required)</option>
              <option value="webhook">GitHub Webhook</option>
              <option value="both">Both (CI Polling + Webhook)</option>
            </select>
            <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.25rem' }}>
              Mode switches only when saved explicitly.
            </div>
          </div>

          {/* 3. Polling Interval & 4. Effective Backend Interval */}
          <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151' }}>
            <label
              htmlFor={`poll-interval-${service.id}`}
              style={{ display: 'block', fontSize: '0.78rem', fontWeight: 600, color: '#f9fafb', marginBottom: '0.3rem' }}
            >
              Requested Polling Interval (sec)
            </label>
            <input
              id={`poll-interval-${service.id}`}
              type="number"
              min={30}
              max={3600}
              className="form-input"
              style={{ fontSize: '0.78rem', padding: '0.35rem 0.5rem' }}
              value={draftPollInterval}
              disabled={busyAction !== null || loading || draftMode === 'webhook'}
              onChange={(e) => {
                setDraftPollInterval(e.target.value)
                setHasUnsavedEdits(true)
              }}
            />
            <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.25rem' }}>
              {effectiveInterval !== null
                ? `Backend effective interval: ${effectiveInterval}s (30–3600s bounds).`
                : 'Interval unused in GitHub Webhook mode.'}
            </div>
          </div>

          {/* 5. Mandatory CI Gate & 6. Automatic Rollback */}
          <div style={{ padding: '0.65rem', backgroundColor: '#1f2937', borderRadius: '6px', border: '1px solid #374151', display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
            <label
              htmlFor={`ci-required-toggle-${service.id}`}
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', cursor: draftAutoDeploy ? 'not-allowed' : 'pointer' }}
            >
              <span style={{ fontSize: '0.76rem', fontWeight: 600, color: '#f9fafb' }}>
                Require Passing GitHub CI
              </span>
              <input
                id={`ci-required-toggle-${service.id}`}
                type="checkbox"
                checked={draftCiRequired}
                disabled={busyAction !== null || loading}
                onChange={(e) => {
                  setDraftCiRequired(e.target.checked)
                  setHasUnsavedEdits(true)
                }}
              />
            </label>
            <div style={{ fontSize: '0.68rem', color: draftAutoDeploy ? '#6ee7b7' : '#9ca3af' }}>
              {draftAutoDeploy
                ? 'Mandatory while Auto-Deploy is ON (test & docker-build must pass).'
                : 'Required before automatic deployment triggers.'}
            </div>

            <label
              htmlFor={`auto-rollback-toggle-${service.id}`}
              style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', cursor: 'pointer', paddingTop: '0.3rem', borderTop: '1px solid #374151' }}
            >
              <span style={{ fontSize: '0.76rem', fontWeight: 600, color: '#f9fafb' }}>
                Automatic Rollback ON/OFF
              </span>
              <input
                id={`auto-rollback-toggle-${service.id}`}
                type="checkbox"
                checked={draftAutoRollback}
                disabled={busyAction !== null || loading}
                onChange={(e) => {
                  setDraftAutoRollback(e.target.checked)
                  setHasUnsavedEdits(true)
                }}
              />
            </label>
          </div>
        </div>

        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <button
            type="submit"
            className="btn btn-primary"
            style={{ fontSize: '0.76rem', padding: '0.38rem 0.85rem' }}
            disabled={busyAction !== null || loading || !config}
          >
            {busyAction === 'save_config' ? 'Saving Configuration...' : 'Save Configuration'}
          </button>
          {isDirty && (
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.74rem', padding: '0.36rem 0.7rem' }}
              disabled={busyAction !== null}
              onClick={handleResetDraft}
            >
              Discard Edits
            </button>
          )}
        </div>
      </form>

      {/* Stage 4: Context-Aware Webhook Section */}
      <div
        style={{
          padding: '0.8rem',
          backgroundColor: '#1f2937',
          borderRadius: '6px',
          border: '1px solid #374151',
          marginBottom: '0.9rem',
        }}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <div>
            <div style={{ fontSize: '0.78rem', fontWeight: 700, color: '#f9fafb', display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
              <span>GitHub Webhook Credentials</span>
              {!webhookActiveInDraft ? (
                <span className="badge badge-info">Not Required (CI Polling)</span>
              ) : config?.webhook_configured ? (
                <span className="badge badge-healthy">Secret Configured (Fernet)</span>
              ) : (
                <span className="badge badge-warning">Webhook Secret Required</span>
              )}
            </div>
            <p style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.2rem' }}>
              {!webhookActiveInDraft
                ? 'A webhook secret and public tunnel are not required in Automatic CI Polling mode. You may optionally pre-generate a secret without switching modes.'
                : `Configure GitHub repository secret KUBEDEPLOY_WEBHOOK_SECRET and deliver HMAC-SHA256 webhooks to ${config?.webhook_endpoint || `/api/v1/webhooks/github/${service.id}`}.`}
            </p>
          </div>

          <div style={{ display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ fontSize: '0.73rem', padding: '0.3rem 0.65rem' }}
              disabled={busyAction !== null}
              onClick={() => {
                if (config?.webhook_configured) {
                  setConfirmAction('rotate_secret')
                } else {
                  handleGenerateOrRotateSecret()
                }
              }}
            >
              {busyAction === 'secret'
                ? 'Generating...'
                : config?.webhook_configured
                  ? 'Rotate Webhook Secret'
                  : 'Generate Webhook Secret'}
            </button>

            {config?.webhook_configured && (
              <button
                type="button"
                className="btn btn-danger"
                style={{ fontSize: '0.73rem', padding: '0.3rem 0.65rem' }}
                disabled={busyAction !== null}
                onClick={() => setConfirmAction('revoke_secret')}
              >
                Revoke Secret
              </button>
            )}
          </div>
        </div>

        {/* One-time Webhook Secret Display */}
        {oneTimeSecret && (
          <div
            style={{
              padding: '0.8rem',
              backgroundColor: 'rgba(120, 53, 15, 0.3)',
              border: '1px solid #f59e0b',
              borderRadius: '6px',
              marginTop: '0.75rem',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
              <strong style={{ color: '#fcd34d', fontSize: '0.82rem' }}>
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
            <p style={{ fontSize: '0.74rem', color: '#fde68a', marginTop: '0.25rem' }}>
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
              padding: '0.7rem',
              backgroundColor: 'rgba(30, 58, 138, 0.25)',
              border: '1px solid #3b82f6',
              borderRadius: '6px',
              marginTop: '0.75rem',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              gap: '0.75rem',
              flexWrap: 'wrap',
            }}
          >
            <div style={{ fontSize: '0.78rem', color: '#e5e7eb' }}>
              {confirmAction === 'rotate_secret' &&
                `Rotating the webhook secret immediately invalidates the existing GitHub secret for '${service.name}'. Proceed?`}
              {confirmAction === 'revoke_secret' &&
                `Revoking the webhook secret disables webhook ingestion for '${service.name}'. Proceed?`}
            </div>
            <div style={{ display: 'flex', gap: '0.45rem' }}>
              <button
                type="button"
                className={confirmAction === 'revoke_secret' ? 'btn btn-danger' : 'btn btn-primary'}
                style={{ fontSize: '0.73rem', padding: '0.28rem 0.6rem' }}
                disabled={busyAction !== null}
                onClick={() => {
                  if (confirmAction === 'rotate_secret') handleGenerateOrRotateSecret()
                  else if (confirmAction === 'revoke_secret') handleRevokeSecret()
                }}
              >
                {busyAction ? 'Applying...' : 'Confirm'}
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                style={{ fontSize: '0.73rem', padding: '0.28rem 0.6rem' }}
                disabled={busyAction !== null}
                onClick={() => setConfirmAction(null)}
              >
                Cancel
              </button>
            </div>
          </div>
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
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.45rem', flexWrap: 'wrap', gap: '0.4rem' }}>
          <h4 style={{ fontSize: '0.76rem', fontWeight: 600, color: '#9ca3af', textTransform: 'uppercase' }}>
            Historical Webhook &amp; Manual CI Sync Delivery History ({deliveries.length})
          </h4>
          {latestDelivery && (
            <span
              className={getDeliveryOutcomeBadge(latestDelivery.outcome)}
              title="Most recent historical webhook or manual CI sync receipt (not background polling)"
            >
              Last Receipt: {latestDelivery.outcome} ({latestDelivery.event_type})
            </span>
          )}
        </div>
        {deliveries.length === 0 ? (
          <div style={{ fontSize: '0.78rem', color: '#6b7280' }}>
            {!webhookActiveInDraft
              ? 'No webhook or manual CI sync deliveries recorded. Background CI polling status is tracked directly above.'
              : 'No webhook deliveries or CI Sync events recorded for this service yet.'}
          </div>
        ) : (
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  <th>Delivery ID</th>
                  <th>Event (Historical)</th>
                  <th>Repo / Ref</th>
                  <th>Commit</th>
                  <th>CI Status</th>
                  <th>Historical Outcome</th>
                  <th>Deployment</th>
                  <th>Received</th>
                  <th>Diagnostic</th>
                </tr>
              </thead>
              <tbody>
                {deliveries.map((del) => (
                  <tr key={del.id}>
                    <td>
                      <CompactCodeCell value={del.delivery_id} maxWidth="165px" copyLabel="delivery ID" />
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
                      <span
                        className={getDeliveryOutcomeBadge(del.outcome)}
                        title={
                          del.outcome === 'DISABLED'
                            ? 'Historical event outcome: Auto-Deploy was disabled when this receipt was logged.'
                            : del.detail || undefined
                        }
                      >
                        {del.outcome}
                      </span>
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
