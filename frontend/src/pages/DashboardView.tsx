import { useEffect, useState, type FC } from 'react'
import { StatCard } from '../components/StatCard'
import { EmptyState } from '../components/EmptyState'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import { listServicesApi } from '../api/services'
import { listDeploymentsApi } from '../api/deployments'
import { ClusterHealth, Deployment } from '../types'
import {
  FAILED_DEPLOYMENT_STATUSES,
  formatTimestamp,
  getDeploymentBadgeClass,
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
  const [serviceCount, setServiceCount] = useState<number>(0)
  const [deployments, setDeployments] = useState<Deployment[]>([])
  const [loadingStats, setLoadingStats] = useState<boolean>(false)
  const [loadError, setLoadError] = useState<string | null>(null)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjectCount(0)
      setServiceCount(0)
      setDeployments([])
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
      .then(([projects, services, deps]) => {
        if (!cancelled) {
          setProjectCount(projects.length)
          setServiceCount(services.length)
          setDeployments(deps)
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
  const recentDeployments = deployments.slice(0, 5)

  return (
    <div>
      {/* Top Action Bar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            System Overview
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live PostgreSQL deployment history, project workspaces, microservice registry, and Kubernetes connectivity.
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
          value={serviceCount}
          loading={loadingStats}
          caption={isAuthenticated ? 'Configured in microservice registry' : 'Sign in to view registered services'}
          statusColor={serviceCount > 0 ? 'healthy' : 'normal'}
        />
        <StatCard
          title="Total Deployments"
          value={deployments.length}
          loading={loadingStats}
          caption={isAuthenticated ? `${successCount} verified successful` : 'Sign in to inspect rollout records'}
          statusColor={deployments.length > 0 ? 'healthy' : 'normal'}
        />
        <StatCard
          title="Failed Deployments"
          value={failedCount}
          loading={loadingStats}
          caption={isAuthenticated ? 'BUILD / DEPLOY / HEALTH failures preserved' : 'Sign in to inspect failure audit'}
          statusColor={failedCount > 0 ? 'warning' : 'normal'}
        />
      </div>

      {/* Recent Deployments Section */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Recent Deployments</h2>
            <p className="card-subtitle">Latest rollout executions persisted in PostgreSQL</p>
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
                    <td style={{ maxWidth: '220px', wordBreak: 'break-all' }}>
                      <code>{dep.image_tag || '—'}</code>
                    </td>
                    <td>{dep.trigger_type}</td>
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
              Host: <code>http://127.0.0.1:8000</code> • PostgreSQL 16 (Docker)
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
