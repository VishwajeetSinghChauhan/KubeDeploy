import { useEffect, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { getProjectDetailApi, listProjectsApi } from '../api/projects'
import { EmptyState } from '../components/EmptyState'
import { Project, ProjectDetail } from '../types'

interface ProjectsViewProps {
  refreshKey: number
  onOpenNewProject: () => void
  onEditProject: (project: Project) => void
  onOpenAuthModal: () => void
  onRegisterServiceInProject: (projectId: number) => void
}

export const ProjectsView: FC<ProjectsViewProps> = ({
  refreshKey,
  onOpenNewProject,
  onEditProject,
  onOpenAuthModal,
  onRegisterServiceInProject,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [projects, setProjects] = useState<Project[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedDetail, setSelectedDetail] = useState<ProjectDetail | null>(null)
  const [loadingDetail, setLoadingDetail] = useState(false)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjects([])
      setSelectedDetail(null)
      setError(null)
      return
    }

    let cancelled = false
    setLoading(true)
    setError(null)

    listProjectsApi(token)
      .then((data) => {
        if (!cancelled) {
          setProjects(data)
          setLoading(false)
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load projects')
          setLoading(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, refreshKey])

  const handleInspectProject = async (projectId: number) => {
    if (!token) return
    setLoadingDetail(true)
    try {
      const detail = await getProjectDetailApi(token, projectId)
      setSelectedDetail(detail)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load project details')
    } finally {
      setLoadingDetail(false)
    }
  }

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Projects &amp; Namespaces
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Workspaces mapped to immutable Kubernetes namespaces for microservice isolation.
          </p>
        </div>

        <button
          type="button"
          className="btn btn-primary"
          onClick={isAuthenticated ? onOpenNewProject : onOpenAuthModal}
        >
          {isAuthenticated ? '+ New Project' : 'Sign In to Create Project'}
        </button>
      </div>

      {!isAuthenticated ? (
        <div className="card">
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in with your Developer or Admin account to create and manage project workspaces."
            actionLabel="Sign In / Register"
            onAction={onOpenAuthModal}
          />
        </div>
      ) : (
        <>
          {error && (
            <div
              style={{
                padding: '0.75rem 1rem',
                backgroundColor: 'rgba(239, 68, 68, 0.15)',
                border: '1px solid rgba(239, 68, 68, 0.3)',
                borderRadius: '6px',
                color: '#f87171',
                fontSize: '0.85rem',
                marginBottom: '1rem',
              }}
            >
              {error}
            </div>
          )}

          <div className="card">
            {loading ? (
              <div style={{ padding: '2rem', textAlign: 'center', color: '#9ca3af', fontSize: '0.875rem' }}>
                Loading projects from PostgreSQL...
              </div>
            ) : projects.length === 0 ? (
              <EmptyState
                icon="📁"
                title="No projects created yet"
                description="Create your first project to assign an isolated Kubernetes namespace (e.g. proj-ecommerce) and register microservices."
                actionLabel="+ Create Project"
                onAction={onOpenNewProject}
              />
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Project Name</th>
                      <th>Kubernetes Namespace</th>
                      <th>Owner</th>
                      <th>Registered Services</th>
                      <th>Created</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {projects.map((project) => (
                      <tr key={project.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{project.name}</div>
                          {project.description && (
                            <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                              {project.description}
                            </div>
                          )}
                        </td>
                        <td>
                          <span className="badge badge-info">{project.namespace}</span>
                        </td>
                        <td style={{ color: '#9ca3af' }}>{project.owner_username || `User #${project.owner_id}`}</td>
                        <td>{project.service_count}</td>
                        <td style={{ color: '#9ca3af' }}>
                          {new Date(project.created_at).toLocaleDateString()}
                        </td>
                        <td>
                          <div style={{ display: 'flex', gap: '0.5rem' }}>
                            <button
                              type="button"
                              className="btn btn-secondary"
                              style={{ padding: '0.3rem 0.65rem', fontSize: '0.75rem' }}
                              onClick={() => handleInspectProject(project.id)}
                            >
                              Details
                            </button>
                            <button
                              type="button"
                              className="btn btn-secondary"
                              style={{ padding: '0.3rem 0.65rem', fontSize: '0.75rem' }}
                              onClick={() => onEditProject(project)}
                            >
                              Edit
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {loadingDetail && (
            <div className="card" style={{ color: '#9ca3af', fontSize: '0.85rem' }}>
              Loading project detail view...
            </div>
          )}

          {selectedDetail && !loadingDetail && (
            <div className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">
                    Project Detail: {selectedDetail.name}
                  </h2>
                  <p className="card-subtitle">
                    Namespace: <code>{selectedDetail.namespace}</code> • Owner:{' '}
                    {selectedDetail.owner_username || `User #${selectedDetail.owner_id}`}
                  </p>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                    onClick={() => onRegisterServiceInProject(selectedDetail.id)}
                  >
                    + Register Service
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                    onClick={() => setSelectedDetail(null)}
                  >
                    Close
                  </button>
                </div>
              </div>

              <p style={{ fontSize: '0.85rem', color: '#d1d5db', marginBottom: '1rem' }}>
                {selectedDetail.description || 'No project description provided.'}
              </p>

              <h3 style={{ fontSize: '0.85rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.75rem', textTransform: 'uppercase' }}>
                Attached Microservices ({selectedDetail.services.length})
              </h3>

              {selectedDetail.services.length === 0 ? (
                <div style={{ fontSize: '0.8125rem', color: '#6b7280' }}>
                  No microservices registered in this project yet.
                </div>
              ) : (
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        <th>Service</th>
                        <th>Repository</th>
                        <th>Branch</th>
                        <th>App / Target Port</th>
                        <th>Health Path</th>
                        <th>Replicas</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedDetail.services.map((svc) => (
                        <tr key={svc.id}>
                          <td style={{ fontWeight: 600 }}>{svc.name}</td>
                          <td style={{ color: '#9ca3af' }}>{svc.git_repo_url}</td>
                          <td><code>{svc.git_branch}</code></td>
                          <td>{svc.internal_port} / {svc.target_port}</td>
                          <td><code>{svc.health_path}</code></td>
                          <td>{svc.replicas}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}
