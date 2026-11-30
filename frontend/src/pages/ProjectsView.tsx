import type { FC } from 'react'
import { EmptyState } from '../components/EmptyState'

interface ProjectsViewProps {
  onOpenNewProject: () => void
}

export const ProjectsView: FC<ProjectsViewProps> = ({ onOpenNewProject }) => {
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Projects &amp; Namespaces
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Workspaces mapped to dedicated Kubernetes namespaces for microservice isolation.
          </p>
        </div>

        <button type="button" className="btn btn-primary" onClick={onOpenNewProject}>
          + New Project
        </button>
      </div>

      <div className="card">
        <EmptyState
          icon="📁"
          title="No projects created yet"
          description="Create your first project to provision an isolated Kubernetes namespace (e.g. proj-ecommerce) and register microservices."
          actionLabel="+ Create Project"
          onAction={onOpenNewProject}
        />
      </div>
    </div>
  )
}
