import type { FC } from 'react'
import type { NavTab } from './Sidebar'

interface HeaderProps {
  currentTab: NavTab
  backendHealthy: boolean | null
}

const tabLabels: Record<NavTab, string> = {
  dashboard: 'Overview',
  projects: 'Projects & Workspaces',
  services: 'Registered Microservices',
  deployments: 'Deployment History',
  monitoring: 'Cluster Telemetry',
  settings: 'Platform Settings',
}

export const Header: FC<HeaderProps> = ({ currentTab, backendHealthy }) => {
  return (
    <header className="top-header">
      <div className="breadcrumbs">
        <span>Platform</span>
        <span>/</span>
        <span className="current">{tabLabels[currentTab]}</span>
      </div>

      <div className="header-status-area">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8rem', color: '#9ca3af' }}>
          <span>Target Cluster:</span>
          <span className="badge badge-info" title="Configured kind cluster devops-platform">
            devops-platform
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', fontSize: '0.8rem', color: '#9ca3af' }}>
          <span>Backend HTTP:</span>
          {backendHealthy === null ? (
            <span className="badge badge-info">Probing...</span>
          ) : backendHealthy ? (
            <span className="badge badge-healthy">Online (127.0.0.1:8000)</span>
          ) : (
            <span className="badge badge-danger">Unreachable</span>
          )}
        </div>

        <div style={{ height: '20px', width: '1px', backgroundColor: '#374151' }} />

        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
          <div
            style={{
              width: '28px',
              height: '28px',
              borderRadius: '50%',
              backgroundColor: '#374151',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: '0.75rem',
              fontWeight: 600,
              color: '#f9fafb'
            }}
          >
            AD
          </div>
          <span style={{ fontSize: '0.8125rem', fontWeight: 500, color: '#e5e7eb' }}>Admin</span>
        </div>
      </div>
    </header>
  )
}
