import type { FC } from 'react'
import { EmptyState } from '../components/EmptyState'

export const DeploymentsView: FC = () => {
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Deployment Audit Trail
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Immutable historical log of all automated GitHub push and authenticated manual rollouts.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-secondary"
          disabled
          title="Manual deploy trigger scheduled for Day 4 implementation"
        >
          🚀 Deploy Latest Commit (Day 4)
        </button>
      </div>

      <div className="card">
        <EmptyState
          icon="📜"
          title="No deployment history available"
          description="Every build execution, image tag, commit SHA, trigger type, duration, and log reference will be recorded here immutably starting in Day 4."
        />
      </div>
    </div>
  )
}
