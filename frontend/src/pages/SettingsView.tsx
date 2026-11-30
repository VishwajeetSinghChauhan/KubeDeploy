import type { FC } from 'react'

export const SettingsView: FC = () => {
  return (
    <div>
      <div style={{ marginBottom: '1.75rem' }}>
        <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
          Platform Configuration
        </h1>
        <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
          Host execution parameters, cluster targeting, and local storage layout.
        </p>
      </div>

      <div className="card">
        <h2 className="card-title" style={{ marginBottom: '1rem' }}>Host Environment &amp; Storage</h2>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: '1rem' }}>
          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Target Kubernetes Cluster</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>devops-platform</div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>kind single-node local cluster</div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Docker Storage Path</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>G:\DockerData</div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>Docker Desktop WSL2 data root</div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Replica Safety Boundary</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>1 to 3 Replicas Max</div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>Enforced to protect host memory</div>
          </div>

          <div style={{ padding: '0.875rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
            <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Database Engine</div>
            <div style={{ fontSize: '0.9rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.25rem' }}>SQLite (WAL Mode)</div>
            <div style={{ fontSize: '0.75rem', color: '#6b7280', marginTop: '0.25rem' }}>Concurrent reads with serialized writes</div>
          </div>
        </div>
      </div>
    </div>
  )
}
