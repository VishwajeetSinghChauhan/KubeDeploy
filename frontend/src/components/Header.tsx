import type { FC } from 'react'
import type { NavTab } from './Sidebar'
import { useAuth } from '../context/AuthContext'
import { ClusterHealth } from '../types'

interface HeaderProps {
  currentTab: NavTab
  backendHealthy: boolean | null
  clusterHealth: ClusterHealth | null
  clusterName: string
  onOpenAuthModal: () => void
}

const tabLabels: Record<NavTab, string> = {
  dashboard: 'Overview',
  projects: 'Projects & Workspaces',
  services: 'Registered Microservices',
  deployments: 'Deployment History',
  monitoring: 'Cluster Telemetry',
  settings: 'Platform Settings',
}

export const Header: FC<HeaderProps> = ({
  currentTab,
  backendHealthy,
  clusterHealth,
  clusterName,
  onOpenAuthModal,
}) => {
  const { user, isAuthenticated, logout } = useAuth()

  const getInitials = (name: string) => {
    return name.slice(0, 2).toUpperCase()
  }

  return (
    <header className="top-header">
      <div className="breadcrumbs">
        <span>Platform</span>
        <span>/</span>
        <span className="current">{tabLabels[currentTab]}</span>
      </div>

      <div className="header-status-area">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8rem', color: '#9ca3af' }}>
          <span>K8s Cluster:</span>
          {clusterHealth === null ? (
            <span
              className="badge badge-info"
              title={isAuthenticated ? 'Probing Kubernetes API...' : 'Sign in to check live cluster status'}
            >
              {clusterName} ({isAuthenticated ? 'Probing' : 'Auth Req.'})
            </span>
          ) : clusterHealth.connected && clusterHealth.node_ready ? (
            <span
              className="badge badge-healthy"
              title={`${clusterHealth.node_name || clusterHealth.cluster_name} (${clusterHealth.kubernetes_version || 'K8s'})`}
            >
              <span className="badge-dot" />
              {clusterHealth.cluster_name} Ready
            </span>
          ) : clusterHealth.connected ? (
            <span className="badge badge-warning" title={clusterHealth.error || 'Node NotReady'}>
              <span className="badge-dot" />
              {clusterHealth.cluster_name} Degraded
            </span>
          ) : (
            <span className="badge badge-danger" title={clusterHealth.error || 'Cluster unreachable'}>
              <span className="badge-dot" />
              {clusterHealth.cluster_name} Offline
            </span>
          )}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8rem', color: '#9ca3af' }}>
          <span>Backend HTTP:</span>
          {backendHealthy === null ? (
            <span className="badge badge-info">Probing...</span>
          ) : backendHealthy ? (
            <span
              className="badge badge-healthy"
              title={`Connected to backend control plane via ${typeof window !== 'undefined' ? window.location.origin : '/api'}`}
            >
              Online
            </span>
          ) : (
            <span className="badge badge-danger">Unreachable</span>
          )}
        </div>

        <div style={{ height: '20px', width: '1px', backgroundColor: '#374151' }} />

        {isAuthenticated && user ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem' }}>
            <div
              style={{
                width: '28px',
                height: '28px',
                borderRadius: '50%',
                backgroundColor: user.role === 'admin' ? '#1e3a8a' : '#374151',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: '0.75rem',
                fontWeight: 600,
                color: user.role === 'admin' ? '#93c5fd' : '#f9fafb',
              }}
              title={user.email}
            >
              {getInitials(user.username)}
            </div>
            <div style={{ display: 'flex', flexDirection: 'column' }}>
              <span style={{ fontSize: '0.8125rem', fontWeight: 600, color: '#e5e7eb' }}>
                {user.username}
              </span>
              <span
                style={{
                  fontSize: '0.65rem',
                  textTransform: 'uppercase',
                  fontWeight: 600,
                  color: user.role === 'admin' ? '#60a5fa' : '#9ca3af',
                }}
              >
                {user.role}
              </span>
            </div>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={logout}
              style={{ fontSize: '0.72rem', padding: '0.25rem 0.5rem', marginLeft: '0.25rem' }}
              title="Sign out of platform"
            >
              Logout
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="btn btn-primary"
            onClick={onOpenAuthModal}
            style={{ fontSize: '0.8rem', padding: '0.35rem 0.75rem' }}
          >
            Sign In / Register
          </button>
        )}
      </div>
    </header>
  )
}
