import { useEffect, useState, type FC } from 'react'
import { StatCard } from '../components/StatCard'
import { EmptyState } from '../components/EmptyState'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import { listServicesApi } from '../api/services'

interface DashboardViewProps {
  backendHealthy: boolean | null
  clusterName: string
  refreshKey: number
  onOpenNewProject: () => void
  onOpenAuthModal: () => void
  onNavigateTab: (tab: 'projects' | 'services' | 'deployments') => void
}

export const DashboardView: FC<DashboardViewProps> = ({
  backendHealthy,
  clusterName,
  refreshKey,
  onOpenNewProject,
  onOpenAuthModal,
  onNavigateTab,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [projectCount, setProjectCount] = useState<number>(0)
  const [serviceCount, setServiceCount] = useState<number>(0)
  const [loadingStats, setLoadingStats] = useState<boolean>(false)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjectCount(0)
      setServiceCount(0)
      setLoadingStats(false)
      return
    }

    let cancelled = false
    setLoadingStats(true)

    Promise.all([listProjectsApi(token), listServicesApi(token)])
      .then(([projects, services]) => {
        if (!cancelled) {
          setProjectCount(projects.length)
          setServiceCount(services.length)
          setLoadingStats(false)
        }
      })
      .catch(() => {
        if (!cancelled) {
          setLoadingStats(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, refreshKey])

  return (
    <div>
      {/* Top Action Bar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            System Overview
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live status of your project workspaces, microservice registry, and cluster infrastructure.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <button
            type="button"
            className="btn btn-secondary"
            disabled
            title="Automated deployment pipeline connects in Day 4"
          >
            🚀 Quick Deploy (Day 4)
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

      {/* 4 Honest Metric Cards */}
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
          value={0}
          caption="Deployment engine scheduled for Day 4"
          statusColor="normal"
        />
        <StatCard
          title="Failed Deployments"
          value={0}
          caption="Deployment engine scheduled for Day 4"
          statusColor="normal"
        />
      </div>

      {/* Recent Deployments Section */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Recent Deployments</h2>
            <p className="card-subtitle">Latest automated and manual rollout executions across all services</p>
          </div>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => onNavigateTab('deployments')}
            style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
          >
            View All History →
          </button>
        </div>

        <div className="table-container">
          <EmptyState
            icon="🚀"
            title="No deployments recorded yet"
            description="Deployment audit records will populate once the automated Docker build and Kubernetes rollout pipeline is enabled in Day 4."
            actionLabel="Manage Registered Services"
            onAction={() => onNavigateTab('services')}
          />
        </div>
      </div>

      {/* Infrastructure & Controller Status Panel */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Infrastructure &amp; Control Plane Health</h2>
            <p className="card-subtitle">Host runtime environment and local Kubernetes connection status</p>
          </div>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '1rem' }}>
          <div style={{ padding: '1rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginBottom: '0.25rem', textTransform: 'uppercase' }}>
              Backend Control Plane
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
              Target Kubernetes Cluster
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginTop: '0.25rem' }}>
              <span className="badge badge-info">
                Cluster: {clusterName || 'devops-platform'}
              </span>
            </div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.5rem' }}>
              Node: kind 0.33.0 • Direct K8s API readiness probe enabled in Day 4
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
