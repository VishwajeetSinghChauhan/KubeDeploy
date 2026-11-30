import type { FC } from 'react'
import { EmptyState } from '../components/EmptyState'

export const ServicesView: FC = () => {
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Microservices Directory
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Registered microservices running within Kubernetes clusters with live pod health and replica management.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-primary"
          disabled
          title="Service registration API scheduled for Day 2 implementation"
        >
          + Register Service (Day 2)
        </button>
      </div>

      <div className="card">
        <EmptyState
          icon="⚙"
          title="No microservices registered"
          description="Register microservices (such as User Service or Product Service) from trusted Git repositories following the Dockerfile and /health contract."
        />
      </div>
    </div>
  )
}
