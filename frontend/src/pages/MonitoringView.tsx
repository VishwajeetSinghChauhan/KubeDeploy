import type { FC } from 'react'
import { EmptyState } from '../components/EmptyState'

export const MonitoringView: FC = () => {
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Cluster Telemetry &amp; Metrics
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Resource utilization, container CPU/memory telemetry, and Prometheus scrape metrics.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-secondary"
          disabled
          title="Prometheus & Grafana deployment scheduled for Day 7"
        >
          Open Grafana (Day 7)
        </button>
      </div>

      <div className="card">
        <EmptyState
          icon="📊"
          title="Telemetry Stack Scheduled for Day 7"
          description="Prometheus and Grafana cluster monitoring manifests will be deployed to the 'monitoring' namespace after the core deployment engine, custom microservices, and webhook automation are proven."
        />
      </div>
    </div>
  )
}
