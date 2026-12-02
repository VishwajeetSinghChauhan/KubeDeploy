import { useEffect, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import { deleteServiceApi, getServiceDetailApi, listServicesApi } from '../api/services'
import { EmptyState } from '../components/EmptyState'
import { Project, Service } from '../types'

interface ServicesViewProps {
  refreshKey: number
  onOpenRegisterService: (projectId?: number) => void
  onEditService: (service: Service) => void
  onOpenAuthModal: () => void
  onDataChanged: () => void
}

export const ServicesView: FC<ServicesViewProps> = ({
  refreshKey,
  onOpenRegisterService,
  onEditService,
  onOpenAuthModal,
  onDataChanged,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [projects, setProjects] = useState<Project[]>([])
  const [services, setServices] = useState<Service[]>([])
  const [selectedProjectId, setSelectedProjectId] = useState<string>('all')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedService, setSelectedService] = useState<Service | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null)
  const [deletingId, setDeletingId] = useState<number | null>(null)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjects([])
      setServices([])
      setSelectedService(null)
      setError(null)
      return
    }

    let cancelled = false
    setLoading(true)
    setError(null)

    const filterProjId = selectedProjectId === 'all' ? undefined : Number(selectedProjectId)

    Promise.all([listProjectsApi(token), listServicesApi(token, filterProjId)])
      .then(([projData, svcData]) => {
        if (!cancelled) {
          setProjects(projData)
          setServices(svcData)
          if (selectedService) {
            const updated = svcData.find((s) => s.id === selectedService.id) || null
            setSelectedService(updated)
          }
          setLoading(false)
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to load microservices')
          setLoading(false)
        }
      })

    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, selectedProjectId, refreshKey])

  const handleInspectService = async (serviceId: number) => {
    if (!token) return
    try {
      const detail = await getServiceDetailApi(token, serviceId)
      setSelectedService(detail)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to load service details')
    }
  }

  const handleDeleteService = async (serviceId: number) => {
    if (!token) return
    setDeletingId(serviceId)
    setError(null)
    try {
      await deleteServiceApi(token, serviceId)
      if (selectedService?.id === serviceId) {
        setSelectedService(null)
      }
      setConfirmDeleteId(null)
      onDataChanged()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to delete microservice')
    } finally {
      setDeletingId(null)
    }
  }

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Microservices Registry
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Registered GitHub microservice contracts, container ports, health endpoints, and encrypted environment variables.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center' }}>
          {isAuthenticated && projects.length > 0 && (
            <select
              aria-label="Filter by project"
              className="form-input"
              style={{ width: 'auto', minWidth: '180px' }}
              value={selectedProjectId}
              onChange={(e) => setSelectedProjectId(e.target.value)}
            >
              <option value="all">All Projects</option>
              {projects.map((p) => (
                <option key={p.id} value={String(p.id)}>
                  {p.name}
                </option>
              ))}
            </select>
          )}

          {isAuthenticated ? (
            <button
              type="button"
              className="btn btn-primary"
              disabled={projects.length === 0}
              title={projects.length === 0 ? 'Create a project first before registering a service' : undefined}
              onClick={() =>
                onOpenRegisterService(selectedProjectId === 'all' ? undefined : Number(selectedProjectId))
              }
            >
              + Register Service
            </button>
          ) : (
            <button type="button" className="btn btn-primary" onClick={onOpenAuthModal}>
              Sign In to Register Service
            </button>
          )}
        </div>
      </div>

      {!isAuthenticated ? (
        <div className="card">
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in with your Developer or Admin account to register and manage microservices."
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
                Loading registered microservices...
              </div>
            ) : projects.length === 0 ? (
              <EmptyState
                icon="📁"
                title="Create a project first"
                description="Microservices belong to a project namespace. Create a project on the Projects page before registering services."
              />
            ) : services.length === 0 ? (
              <EmptyState
                icon="⚙"
                title="No microservices registered"
                description="Register User Service, Product Service, or any custom microservice from a trusted GitHub repository following the Dockerfile and /health contract."
                actionLabel="+ Register Service"
                onAction={() =>
                  onOpenRegisterService(selectedProjectId === 'all' ? undefined : Number(selectedProjectId))
                }
              />
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Service</th>
                      <th>Project / Namespace</th>
                      <th>Repository &amp; Branch</th>
                      <th>Ports &amp; Health</th>
                      <th>Replicas</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {services.map((svc) => (
                      <tr key={svc.id}>
                        <td>
                          <div style={{ fontWeight: 600 }}>{svc.name}</div>
                          {svc.description && (
                            <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                              {svc.description}
                            </div>
                          )}
                        </td>
                        <td>
                          <div style={{ fontWeight: 500 }}>{svc.project_name || `Project #${svc.project_id}`}</div>
                          {svc.project_namespace && (
                            <span className="badge badge-info" style={{ marginTop: '0.2rem' }}>
                              {svc.project_namespace}
                            </span>
                          )}
                        </td>
                        <td>
                          <div style={{ fontSize: '0.78rem', color: '#d1d5db' }}>{svc.git_repo_url}</div>
                          <div style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                            {svc.git_provider} • branch <code>{svc.git_branch}</code>
                          </div>
                        </td>
                        <td>
                          <div>
                            {svc.internal_port} → {svc.target_port}
                          </div>
                          <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>
                            <code>{svc.health_path}</code>
                          </div>
                        </td>
                        <td>{svc.replicas}</td>
                        <td>
                          <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
                            <button
                              type="button"
                              className="btn btn-secondary"
                              style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                              onClick={() => handleInspectService(svc.id)}
                            >
                              Inspect
                            </button>
                            <button
                              type="button"
                              className="btn btn-secondary"
                              style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                              onClick={() => onEditService(svc)}
                            >
                              Edit
                            </button>
                            {confirmDeleteId === svc.id ? (
                              <>
                                <button
                                  type="button"
                                  className="btn btn-danger"
                                  style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                                  disabled={deletingId === svc.id}
                                  onClick={() => handleDeleteService(svc.id)}
                                >
                                  {deletingId === svc.id ? 'Deleting...' : 'Confirm'}
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-secondary"
                                  style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                                  disabled={deletingId === svc.id}
                                  onClick={() => setConfirmDeleteId(null)}
                                >
                                  Cancel
                                </button>
                              </>
                            ) : (
                              <button
                                type="button"
                                className="btn btn-danger"
                                style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                                onClick={() => setConfirmDeleteId(svc.id)}
                              >
                                Delete
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {selectedService && (
            <div className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">
                    Service Contract: {selectedService.name}
                  </h2>
                  <p className="card-subtitle">
                    {selectedService.project_name} (<code>{selectedService.project_namespace}</code>) •{' '}
                    Dockerfile: <code>{selectedService.dockerfile_path}</code>
                  </p>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem' }}>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    disabled
                    title="Docker build and kind deployment pipeline arrives in Day 4"
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                  >
                    Deploy to Cluster (Day 4)
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                    onClick={() => setSelectedService(null)}
                  >
                    Close
                  </button>
                </div>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '0.875rem', marginBottom: '1.25rem' }}>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Registry Status</div>
                  <div style={{ marginTop: '0.25rem' }}>
                    <span className="badge badge-info">Registered (Not Yet Deployed)</span>
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Container / Service Port</div>
                  <div style={{ fontWeight: 600, marginTop: '0.25rem' }}>
                    {selectedService.internal_port} / {selectedService.target_port}
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Readiness Endpoint</div>
                  <div style={{ fontWeight: 600, marginTop: '0.25rem' }}>
                    <code>{selectedService.health_path}</code>
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Target Replicas</div>
                  <div style={{ fontWeight: 600, marginTop: '0.25rem' }}>
                    {selectedService.replicas} (max 3)
                  </div>
                </div>
              </div>

              <h3 style={{ fontSize: '0.82rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.5rem', textTransform: 'uppercase' }}>
                Environment Variables ({selectedService.env_vars.length})
              </h3>

              {selectedService.env_vars.length === 0 ? (
                <div style={{ fontSize: '0.8125rem', color: '#6b7280' }}>
                  No environment variables configured.
                </div>
              ) : (
                <div className="table-container">
                  <table>
                    <thead>
                      <tr>
                        <th>Key</th>
                        <th>Value</th>
                        <th>Protection</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedService.env_vars.map((env) => (
                        <tr key={env.key}>
                          <td><code>{env.key}</code></td>
                          <td><code>{env.value}</code></td>
                          <td>
                            {env.is_secret ? (
                              <span className="badge badge-healthy">Encrypted (Fernet)</span>
                            ) : (
                              <span className="badge badge-info">Plain Config</span>
                            )}
                          </td>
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
