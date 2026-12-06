import { useEffect, useState, type FC } from 'react'
import { StatCard } from '../components/StatCard'
import { EmptyState } from '../components/EmptyState'
import { CompactCodeCell } from '../components/CompactCodeCell'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import { listServicesApi } from '../api/services'
import { listDeploymentsApi } from '../api/deployments'
import { listServiceWebhookDeliveriesApi } from '../api/webhooks'
import { ClusterHealth, Deployment, Service, WebhookDelivery } from '../types'
import {
  deriveServiceAutomationState,
  FAILED_DEPLOYMENT_STATUSES,
  formatTimestamp,
  getAutoDeployModeLabel,
  getCiStatusBadge,
  getDeliveryOutcomeBadge,
  getDeploymentBadgeClass,
  getTriggerBadgeClass,
  isActiveDeploymentStatus,
} from '../utils/deploymentStatus'

interface DashboardViewProps {
  backendHealthy: boolean | null
  clusterHealth: ClusterHealth | null
  clusterName: string
  refreshKey: number
  onOpenNewProject: () => void
  onOpenAuthModal: () => void
  onNavigateTab: (tab: 'projects' | 'services' | 'deployments') => void
  onRefresh: () => void
}

export const DashboardView: FC<DashboardViewProps> = ({
  backendHealthy,
  clusterHealth,
  clusterName,
  refreshKey,
  onOpenNewProject,
  onOpenAuthModal,
  onNavigateTab,
  onRefresh,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [projectCount, setProjectCount] = useState<number>(0)
  const [services, setServices] = useState<Service[]>([])
  const [deployments, setDeployments] = useState<Deployment[]>([])
  const [deliveries, setDeliveries] = useState<WebhookDelivery[]>([])
  const [loadingStats, setLoadingStats] = useState<boolean>(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjectCount(0)
      setServices([])
      setDeployments([])
      setDeliveries([])
      setLoadingStats(false)
      setLoadError(null)
      return
    }

    let cancelled = false
    setLoadingStats(true)
    setLoadError(null)

    Promise.all([
      listProjectsApi(token),
      listServicesApi(token),
      listDeploymentsApi(token, { limit: 100 }),
    ])
      .then(async ([projects, svcList, deps]) => {
        if (cancelled) return
        setProjectCount(projects.length)
        setServices(svcList)
        setDeployments(deps)

        try {
          const perSvc = await Promise.all(
            svcList.map((svc) => listServiceWebhookDeliveriesApi(token, svc.id, 10, 0).catch(() => []))
          )
          if (!cancelled) {
            const merged = perSvc
              .flat()
              .sort((a, b) => new Date(b.received_at).getTime() - new Date(a.received_at).getTime())
            setDeliveries(merged)
          }
        } catch {
          if (!cancelled) setDeliveries([])
        }

        if (!cancelled) {
          setLoadingStats(false)
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setLoadError(err instanceof Error ? err.message : 'Failed to load dashboard metrics')
          setLoadingStats(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, refreshKey])

  const failedCount = deployments.filter((d) => FAILED_DEPLOYMENT_STATUSES.has(d.status)).length
  const successCount = deployments.filter((d) => d.status === 'SUCCESS').length
  const automatedDeployCount = deployments.filter(
    (d) => d.trigger_type === 'WEBHOOK' || d.trigger_type === 'CI_POLL'
  ).length
  const ciFailureCount = services.filter((s) => s.last_ci_status === 'FAILED').length
  const webhookFailureCount = deliveries.filter((d) =>
    ['REJECTED', 'CI_FAILED', 'CI_ERROR'].includes(d.outcome)
  ).length
  const recentDeployments = deployments.slice(0, 5)
  const recentDeliveries = deliveries.slice(0, 6)
  const serviceNameById = Object.fromEntries(services.map((s) => [s.id, s.name]))

  return (
    <div>
      {/* Top Action Bar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            System Overview
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live PostgreSQL deployment history, GitHub CI polling &amp; webhook automation, automatic rollback, and Kubernetes connectivity.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={isAuthenticated ? () => onNavigateTab('services') : onOpenAuthModal}
          >
            🚀 Deploy Service
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={isAuthenticated ? onOpenNewProject : onOpenAuthModal}
          >
            {isAuthenticated ? '+ New Project' : 'Sign In / Register'}
          </button>
        </div>
      </div>

      {loadError && (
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
          {loadError}
        </div>
      )}

      {/* 4 Live PostgreSQL Metric Cards */}
      <div className="metrics-grid">
        <StatCard
          title="Active Projects"
          value={projectCount}
          loading={loadingStats}
          caption={isAuthenticated ? 'Configured project workspaces' : 'Sign in to view your projects'}
          statusColor={projectCount > 0 ? 'healthy' : 'normal'}
        />
        <StatCard
          title="Registered Services"
          value={services.length}
          loading={loadingStats}
          caption={
            isAuthenticated
              ? `${services.filter((s) => s.auto_deploy_enabled).length} with Auto-Deploy ON`
              : 'Sign in to view registered services'
          }
          statusColor={services.length > 0 ? 'healthy' : 'normal'}
        />
        <StatCard
          title="Total Deployments"
          value={deployments.length}
          loading={loadingStats}
          caption={
            isAuthenticated
              ? `${successCount} verified • ${automatedDeployCount} automated`
              : 'Sign in to inspect rollout records'
          }
          statusColor={deployments.length > 0 ? 'healthy' : 'normal'}
        />
        <StatCard
          title="Historical Failures & Alerts"
          value={failedCount + ciFailureCount + webhookFailureCount}
          loading={loadingStats}
          caption={
            isAuthenticated
              ? `${failedCount} historical rollout • ${ciFailureCount} active CI • ${webhookFailureCount} historical delivery`
              : 'Sign in to inspect failure audit'
          }
          statusColor={failedCount + ciFailureCount + webhookFailureCount > 0 ? 'warning' : 'normal'}
        />
      </div>

      {/* Per-Service CI/CD Status Card */}
      {isAuthenticated && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Service CI/CD &amp; Automation Status</h2>
              <p className="card-subtitle">
                GitHub Actions CI checks vs automatic deployment configuration (CI Passed never implies K8s Running without rollout verification)
              </p>
            </div>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => onNavigateTab('services')}
              style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
            >
              Manage CI/CD →
            </button>
          </div>

          {loadingStats ? (
            <div style={{ padding: '1rem', color: '#9ca3af', fontSize: '0.85rem' }}>Loading service CI status...</div>
          ) : services.length === 0 ? (
            <EmptyState
              icon="⚙"
              title="No registered services"
              description="Register a service to configure GitHub Actions CI checks and webhook automation."
            />
          ) : (
            <div className="table-container">
              <table>
                <thead>
                  <tr>
                    <th>Service</th>
                    <th>Branch</th>
                    <th>Latest CI Status</th>
                    <th>Last Verified Commit</th>
                    <th>Automation</th>
                    <th>Webhook Secret</th>
                  </tr>
                </thead>
                <tbody>
                  {services.map((svc) => {
                    const ciBadge = getCiStatusBadge(svc.last_ci_status)
                    const activeDeployment =
                      deployments.find(
                        (dep) => dep.service_id === svc.id && isActiveDeploymentStatus(dep.status)
                      ) || null
                    const autoState = deriveServiceAutomationState(svc, activeDeployment)
                    const requiresWebhook =
                      svc.auto_deploy_mode === 'webhook' || svc.auto_deploy_mode === 'both'
                    return (
                      <tr key={svc.id}>
                        <td style={{ fontWeight: 600 }}>{svc.name}</td>
                        <td><code>{svc.git_branch}</code></td>
                        <td>
                          <span className={ciBadge.cls}>
                            <span className="badge-dot" />
                            {ciBadge.label}
                          </span>
                        </td>
                        <td>
                          <code>{svc.last_ci_commit_sha ? svc.last_ci_commit_sha.slice(0, 8) : '—'}</code>
                          {svc.last_ci_checked_at && (
                            <div style={{ fontSize: '0.7rem', color: '#9ca3af' }}>
                              {formatTimestamp(svc.last_ci_checked_at)}
                            </div>
                          )}
                        </td>
                        <td>
                          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.2rem', alignItems: 'flex-start' }}>
                            <span className={autoState.badgeClass}>{autoState.label}</span>
                            <span style={{ fontSize: '0.68rem', color: '#9ca3af' }}>
                              {getAutoDeployModeLabel(svc.auto_deploy_mode)}
                            </span>
                          </div>
                        </td>
                        <td>
                          {!requiresWebhook ? (
                            <span className="badge badge-info">Not Required (CI Polling)</span>
                          ) : svc.webhook_configured ? (
                            <span className="badge badge-healthy">Configured</span>
                          ) : (
                            <span className="badge badge-warning">Webhook Secret Required</span>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Recent Deployments Section */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Recent Deployments</h2>
            <p className="card-subtitle">
              Latest CI-polled, webhook-triggered, manual, and automatic/manual rollback rollouts persisted in PostgreSQL
            </p>
          </div>
          <div style={{ display: 'flex', gap: '0.5rem' }}>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onRefresh}
              style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
            >
              Refresh
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => onNavigateTab('deployments')}
              style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
            >
              View All History →
            </button>
          </div>
        </div>

        {!isAuthenticated ? (
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in to view your project deployment counters and recent rollout history."
            actionLabel="Sign In / Register"
            onAction={onOpenAuthModal}
          />
        ) : loadingStats ? (
          <div style={{ padding: '1.5rem', textAlign: 'center', color: '#9ca3af', fontSize: '0.85rem' }}>
            Loading recent deployments...
          </div>
        ) : recentDeployments.length === 0 ? (
          <EmptyState
            icon="🚀"
            title="No deployments recorded yet"
            description="Trigger a microservice deployment from the Services page to populate immutable rollout audit records."
            actionLabel="Manage Registered Services"
            onAction={() => onNavigateTab('services')}
          />
        ) : (
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Service</th>
                  <th>Status</th>
                  <th>Commit</th>
                  <th>Image Tag</th>
                  <th>Trigger</th>
                  <th>Duration</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {recentDeployments.map((dep) => (
                  <tr key={dep.id}>
                    <td style={{ fontWeight: 600 }}>#{dep.id}</td>
                    <td>
                      <div style={{ fontWeight: 600 }}>{dep.service_name || `Service #${dep.service_id}`}</div>
                      <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                        <code>{dep.project_namespace || '—'}</code>
                      </div>
                    </td>
                    <td>
                      <span className={getDeploymentBadgeClass(dep.status)}>
                        <span className="badge-dot" />
                        {dep.status}
                      </span>
                    </td>
                    <td><code>{dep.commit_sha ? dep.commit_sha.slice(0, 8) : '—'}</code></td>
                    <td>
                      <CompactCodeCell value={dep.image_tag} isImage={true} maxWidth="260px" copyLabel="image tag" />
                    </td>
                    <td>
                      <span className={getTriggerBadgeClass(dep.trigger_type)}>{dep.trigger_type}</span>
                    </td>
                    <td>
                      {dep.duration_sec !== null && dep.duration_sec !== undefined
                        ? `${dep.duration_sec}s`
                        : '—'}
                    </td>
                    <td style={{ fontSize: '0.75rem', color: '#9ca3af' }}>
                      {formatTimestamp(dep.started_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Historical Webhook & Manual CI Sync Activity */}
      {isAuthenticated && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">Historical Webhook &amp; Manual CI Sync Activity</h2>
              <p className="card-subtitle">
                Point-in-time delivery receipts from GitHub webhooks and manual CI sync checks (historical outcomes such as DISABLED reflect event-time policy, not necessarily current Auto-Deploy).
              </p>
            </div>
          </div>

          {recentDeliveries.length === 0 ? (
            <EmptyState
              icon="🔔"
              title="No webhook deliveries recorded yet"
              description="Background CI polling tracks branch HEAD automatically; manual CI sync checks or signed GitHub webhooks are also audited here."
            />
          ) : (
            <div className="table-container">
              <table>
                <thead>
                  <tr>
                    <th>Service</th>
                    <th>Delivery ID</th>
                    <th>Event (Historical)</th>
                    <th>Commit</th>
                    <th>CI At Event</th>
                    <th>Historical Outcome</th>
                    <th>Deployment</th>
                    <th>Received</th>
                  </tr>
                </thead>
                <tbody>
                  {recentDeliveries.map((del) => (
                    <tr key={del.id}>
                      <td style={{ fontWeight: 600 }}>
                        {del.service_id ? serviceNameById[del.service_id] || `Service #${del.service_id}` : '—'}
                      </td>
                      <td>
                        <CompactCodeCell value={del.delivery_id} maxWidth="175px" copyLabel="delivery ID" />
                      </td>
                      <td>{del.event_type}</td>
                      <td><code>{del.commit_sha ? del.commit_sha.slice(0, 8) : '—'}</code></td>
                      <td>{del.ci_status || '—'}</td>
                      <td>
                        <span
                          className={getDeliveryOutcomeBadge(del.outcome)}
                          title={
                            del.outcome === 'DISABLED'
                              ? 'Historical event outcome: Auto-Deploy was disabled when this delivery occurred.'
                              : del.detail || undefined
                          }
                        >
                          {del.outcome}
                        </span>
                      </td>
                      <td>{del.deployment_id ? `#${del.deployment_id}` : '—'}</td>
                      <td style={{ fontSize: '0.75rem', color: '#9ca3af' }}>
                        {formatTimestamp(del.received_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* Infrastructure & Controller Status Panel */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Infrastructure &amp; Control Plane Health</h2>
            <p className="card-subtitle">Backend HTTP API health reported independently from live Kubernetes cluster connectivity</p>
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '1rem' }}>
          <div style={{ padding: '1rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginBottom: '0.25rem', textTransform: 'uppercase' }}>
              Backend Control Plane (HTTP /health)
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.25rem' }}>
              {backendHealthy === null ? (
                <span className="badge badge-info">Probing /health...</span>
              ) : backendHealthy ? (
                <span className="badge badge-healthy"><span className="badge-dot" />HTTP API Online</span>
              ) : (
                <span className="badge badge-danger"><span className="badge-dot" />Service Unreachable</span>
              )}
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.5rem' }}>
              Origin: <code>{typeof window !== 'undefined' ? window.location.origin : '/api/v1'}</code> • PostgreSQL 16
            </div>
          </div>

          <div style={{ padding: '1rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginBottom: '0.25rem', textTransform: 'uppercase' }}>
              Target Kubernetes Cluster (/api/v1/cluster/health)
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.25rem' }}>
              {!isAuthenticated ? (
                <span className="badge badge-info">Sign in to probe cluster</span>
              ) : clusterHealth === null ? (
                <span className="badge badge-info">Probing Kubernetes API...</span>
              ) : clusterHealth.connected && clusterHealth.node_ready ? (
                <span className="badge badge-healthy">
                  <span className="badge-dot" />
                  Connected • Node Ready ({clusterHealth.kubernetes_version || 'K8s'})
                </span>
              ) : clusterHealth.connected ? (
                <span className="badge badge-warning">
                  <span className="badge-dot" />
                  Connected • Node NotReady
                </span>
              ) : (
                <span className="badge badge-danger">
                  <span className="badge-dot" />
                  Kubernetes Unreachable
                </span>
              )}
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.5rem' }}>
              Cluster: <code>{clusterHealth?.cluster_name || clusterName}</code>
              {clusterHealth?.node_name ? ` • Node: ${clusterHealth.node_name}` : ''}
              {clusterHealth?.error ? ` • ${clusterHealth.error}` : ''}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
