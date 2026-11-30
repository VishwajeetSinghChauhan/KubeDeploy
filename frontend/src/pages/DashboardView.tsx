import type { FC } from 'react'
import { StatCard } from '../components/StatCard'
import { EmptyState } from '../components/EmptyState'

interface DashboardViewProps {
  backendHealthy: boolean | null
  clusterName: string
  onOpenNewProject: () => void
  onNavigateTab: (tab: 'projects' | 'services' | 'deployments') => void
}

export const DashboardView: FC<DashboardViewProps> = ({
  backendHealthy,
  clusterName,
  onOpenNewProject,
  onNavigateTab,
}) => {
  return (
    <div>
      {/* Top Action Bar */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            System Overview
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live status of your microservice workloads, deployment pipelines, and cluster infrastructure.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.75rem' }}>
          <button
            type="button"
            className="btn btn-secondary"
            disabled
            title="Deploy pipeline engine connects in Day 3"
          >
            🚀 Quick Deploy (Day 3)
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={onOpenNewProject}
          >
            + New Project
          </button>
        </div>
      </div>

      {/* 4 Metric Cards: Zero-data honest numbers */}
      <div className="metrics-grid">
        <StatCard
          title="Active Projects"
          value={0}
          caption="Isolated Kubernetes workspaces"
          statusColor="normal"
        />
        <StatCard
          title="Running Services"
          value={0}
          caption="Healthy microservice pods"
          statusColor="normal"
        />
        <StatCard
          title="Total Deployments"
          value={0}
          caption="Audit records in database"
          statusColor="normal"
        />
        <StatCard
          title="Failed Deployments"
          value={0}
          caption="Zero rollout errors detected"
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
            description="Deployment audit records will populate automatically when you deploy services via GitHub push webhooks or manual triggers."
            actionLabel="Register a Service (Day 2)"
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
              Host: <code>http://127.0.0.1:8000</code> • SQLite WAL Mode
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
              Node: kind 0.33.0 • Direct K8s API readiness probe enabled in Day 3
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
