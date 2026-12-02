import type { FC } from 'react'
import { ClusterHealth } from '../types'

export type NavTab = 'dashboard' | 'projects' | 'services' | 'deployments' | 'monitoring' | 'settings'

interface SidebarProps {
  currentTab: NavTab
  onSelectTab: (tab: NavTab) => void
  backendHealthy: boolean | null
  clusterHealth: ClusterHealth | null
  clusterName: string
}

export const Sidebar: FC<SidebarProps> = ({
  currentTab,
  onSelectTab,
  backendHealthy,
  clusterHealth,
  clusterName,
}) => {
  const navItems: { id: NavTab; label: string; icon: string }[] = [
    { id: 'dashboard', label: 'Dashboard', icon: '⊞' },
    { id: 'projects', label: 'Projects', icon: '📁' },
    { id: 'services', label: 'Services', icon: '⚙' },
    { id: 'deployments', label: 'Deployments', icon: '🚀' },
    { id: 'monitoring', label: 'Monitoring', icon: '📊' },
    { id: 'settings', label: 'Settings', icon: '🔧' },
  ]

  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="brand-icon">K</div>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
            <span className="brand-title">KubeDeploy</span>
            <span className="brand-badge">SaaS</span>
          </div>
          <div style={{ fontSize: '0.7rem', color: '#64748b' }}>Microservices Engine</div>
        </div>
      </div>

      <nav className="sidebar-nav">
        {navItems.map((item) => (
          <button
            key={item.id}
            className={`nav-item ${currentTab === item.id ? 'active' : ''}`}
            onClick={() => onSelectTab(item.id)}
          >
            <span style={{ fontSize: '1rem', width: '20px', textAlign: 'center' }}>{item.icon}</span>
            <span>{item.label}</span>
          </button>
        ))}
      </nav>

      <div className="sidebar-footer">
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.4rem' }}>
          <span>API Controller</span>
          {backendHealthy === null ? (
            <span className="badge badge-info"><span className="badge-dot" />Checking</span>
          ) : backendHealthy ? (
            <span className="badge badge-healthy"><span className="badge-dot" />Online</span>
          ) : (
            <span className="badge badge-danger"><span className="badge-dot" />Offline</span>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '0.35rem' }}>
          <span>K8s Cluster</span>
          {clusterHealth === null ? (
            <span className="badge badge-info">Unchecked</span>
          ) : clusterHealth.connected && clusterHealth.node_ready ? (
            <span className="badge badge-healthy"><span className="badge-dot" />Ready</span>
          ) : clusterHealth.connected ? (
            <span className="badge badge-warning"><span className="badge-dot" />NotReady</span>
          ) : (
            <span className="badge badge-danger"><span className="badge-dot" />Unreachable</span>
          )}
        </div>
        <div style={{ fontSize: '0.68rem', color: '#64748b' }}>
          Target: {clusterHealth?.cluster_name || clusterName}
        </div>
      </div>
    </aside>
  )
}
