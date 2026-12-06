import { useCallback, useEffect, useMemo, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listProjectsApi } from '../api/projects'
import { deleteServiceApi, getServiceDetailApi, listServicesApi } from '../api/services'
import {
  deployServiceApi,
  getServicePodLogsApi,
  getServiceRuntimeApi,
  listServiceDeploymentsApi,
  restartServiceApi,
  rollbackServiceApi,
  scaleServiceApi,
} from '../api/deployments'
import { DeploymentMonitorPanel } from '../components/DeploymentMonitorPanel'
import { ServiceCiCdPanel } from '../components/ServiceCiCdPanel'
import { EmptyState } from '../components/EmptyState'
import { CompactCodeCell } from '../components/CompactCodeCell'
import { Deployment, Project, Service, ServicePodLogs, ServiceRuntime } from '../types'
import {
  deriveServiceAutomationState,
  formatTimestamp,
  getAutoDeployModeLabel,
  getCiStatusBadge,
  getDeploymentBadgeClass,
  getTriggerBadgeClass,
  getValidRollbackTargets,
  isActiveDeploymentStatus,
} from '../utils/deploymentStatus'

interface ServicesViewProps {
  refreshKey: number
  onOpenRegisterService: (projectId?: number) => void
  onEditService: (service: Service) => void
  onOpenAuthModal: () => void
  onDataChanged: () => void
}

function getRuntimeBadge(runtime?: ServiceRuntime | null): { cls: string; label: string } {
  if (!runtime) return { cls: 'badge badge-info', label: 'Checking K8s...' }
  if (!runtime.cluster_reachable || runtime.runtime_status === 'CLUSTER_UNREACHABLE') {
    return { cls: 'badge badge-danger', label: 'Cluster Unreachable' }
  }
  if (runtime.runtime_status === 'RUNNING') {
    return {
      cls: 'badge badge-healthy',
      label: `Running (${runtime.ready_replicas}/${runtime.desired_replicas} Ready)`,
    }
  }
  if (runtime.runtime_status === 'DEGRADED') {
    return {
      cls: 'badge badge-warning',
      label: `Degraded (${runtime.ready_replicas}/${runtime.desired_replicas} Ready)`,
    }
  }
  if (runtime.runtime_status === 'OWNERSHIP_MISMATCH') {
    return { cls: 'badge badge-danger', label: 'Ownership Mismatch' }
  }
  return { cls: 'badge badge-info', label: 'Not Deployed' }
}

function getDatabaseBadge(svc: Service): { cls: string; label: string } {
  const mode = svc.database_mode || 'none'
  const dbStatus = svc.db_status || ''
  if (mode === 'managed_postgres') {
    if (dbStatus === 'READY') {
      return { cls: 'badge badge-healthy', label: `Managed DB (${svc.db_storage_size || '512Mi'})` }
    }
    if (dbStatus === 'FAILED') {
      return { cls: 'badge badge-danger', label: 'Managed DB Failed' }
    }
    if (dbStatus === 'PROVISIONING') {
      return { cls: 'badge badge-info', label: 'DB Provisioning' }
    }
    return { cls: 'badge badge-warning', label: `Managed DB (${svc.db_storage_size || '512Mi'} Pending)` }
  }
  if (mode === 'external') {
    return { cls: 'badge badge-info', label: 'External DB' }
  }
  return { cls: 'badge', label: 'No DB' }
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
  const [runtimesByService, setRuntimesByService] = useState<Record<number, ServiceRuntime>>({})
  const [selectedProjectId, setSelectedProjectId] = useState<string>('all')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [selectedService, setSelectedService] = useState<Service | null>(null)
  const [serviceDeployments, setServiceDeployments] = useState<Deployment[]>([])
  const [activeDeploymentId, setActiveDeploymentId] = useState<number | null>(null)
  const [deployingServiceId, setDeployingServiceId] = useState<number | null>(null)

  const [scaleReplicas, setScaleReplicas] = useState<number>(1)
  const [scaling, setScaling] = useState<boolean>(false)
  const [restarting, setRestarting] = useState<boolean>(false)

  const [selectedRollbackId, setSelectedRollbackId] = useState<string>('')
  const [confirmRollback, setConfirmRollback] = useState<boolean>(false)
  const [rollingBack, setRollingBack] = useState<boolean>(false)
  const [copiedAccessField, setCopiedAccessField] = useState<string | null>(null)

  const handleCopyAccessText = async (field: string, value: string) => {
    try {
      await navigator.clipboard.writeText(value)
      setCopiedAccessField(field)
      setTimeout(() => setCopiedAccessField(null), 2000)
    } catch {
      setError('Clipboard access unavailable; copy the command manually.')
    }
  }

  const [podLogs, setPodLogs] = useState<ServicePodLogs | null>(null)
  const [loadingPodLogs, setLoadingPodLogs] = useState<boolean>(false)
  const [podLogsError, setPodLogsError] = useState<string | null>(null)

  const [confirmDeleteId, setConfirmDeleteId] = useState<number | null>(null)
  const [deletingId, setDeletingId] = useState<number | null>(null)

  const loadRuntimes = useCallback(async (authToken: string, svcList: Service[]) => {
    if (svcList.length === 0) {
      setRuntimesByService({})
      return
    }
    const entries = await Promise.all(
      svcList.map(async (svc) => {
        try {
          const rt = await getServiceRuntimeApi(authToken, svc.id)
          return [svc.id, rt] as const
        } catch (err: unknown) {
          return [
            svc.id,
            {
              service_id: svc.id,
              namespace: svc.project_namespace || '',
              cluster_reachable: false,
              deployed: false,
              runtime_status: 'CLUSTER_UNREACHABLE',
              desired_replicas: 0,
              ready_replicas: 0,
              available_replicas: 0,
              updated_replicas: 0,
              pods: [],
              error: err instanceof Error ? err.message : 'Runtime query failed',
            } satisfies ServiceRuntime,
          ] as const
        }
      })
    )
    setRuntimesByService(Object.fromEntries(entries))
  }, [])

  const refreshSelectedServiceContext = useCallback(
    async (authToken: string, serviceId: number) => {
      try {
        const [detail, deps, runtime] = await Promise.all([
          getServiceDetailApi(authToken, serviceId),
          listServiceDeploymentsApi(authToken, serviceId, 15),
          getServiceRuntimeApi(authToken, serviceId),
        ])
        setSelectedService(detail)
        setScaleReplicas(detail.replicas)
        setServiceDeployments(deps)
        setRuntimesByService((prev) => ({ ...prev, [serviceId]: runtime }))
        const validRb = getValidRollbackTargets(deps)
        setSelectedRollbackId(validRb.length > 0 ? String(validRb[0].id) : '')
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : 'Failed to inspect service runtime')
      }
    },
    []
  )

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjects([])
      setServices([])
      setRuntimesByService({})
      setSelectedService(null)
      setServiceDeployments([])
      setActiveDeploymentId(null)
      setPodLogs(null)
      setError(null)
      return
    }

    let cancelled = false
    setLoading(true)
    setError(null)

    const filterProjId = selectedProjectId === 'all' ? undefined : Number(selectedProjectId)

    Promise.all([listProjectsApi(token), listServicesApi(token, filterProjId)])
      .then(([projData, svcData]) => {
        if (cancelled) return
        setProjects(projData)
        setServices(svcData)
        if (selectedService) {
          const updated = svcData.find((s) => s.id === selectedService.id) || null
          setSelectedService(updated)
          if (updated) {
            setScaleReplicas(updated.replicas)
          }
        }
        setLoading(false)
        loadRuntimes(token, svcData)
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
  }, [isAuthenticated, token, selectedProjectId, refreshKey, loadRuntimes])

  const handleInspectService = async (serviceId: number) => {
    if (!token) return
    setError(null)
    setNotice(null)
    setPodLogs(null)
    setPodLogsError(null)
    setConfirmRollback(false)
    await refreshSelectedServiceContext(token, serviceId)
  }

  const handleDeployService = async (svc: Service) => {
    if (!token) return
    setDeployingServiceId(svc.id)
    setError(null)
    setNotice(null)
    try {
      const dep = await deployServiceApi(token, svc.id)
      setActiveDeploymentId(dep.id)
      setNotice(`Deployment #${dep.id} queued for '${svc.name}' (status: ${dep.status}).`)
      await refreshSelectedServiceContext(token, svc.id)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to trigger deployment')
    } finally {
      setDeployingServiceId(null)
    }
  }

  const handleScaleService = async () => {
    if (!token || !selectedService) return
    setScaling(true)
    setError(null)
    setNotice(null)
    try {
      const updated = await scaleServiceApi(token, selectedService.id, scaleReplicas)
      setNotice(`Scaled '${selectedService.name}' to ${updated.replicas} ready replica(s).`)
      await refreshSelectedServiceContext(token, selectedService.id)
      onDataChanged()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to scale service')
    } finally {
      setScaling(false)
    }
  }

  const handleRestartService = async () => {
    if (!token || !selectedService) return
    setRestarting(true)
    setError(null)
    setNotice(null)
    try {
      const res = await restartServiceApi(token, selectedService.id)
      setNotice(`Rolling restart triggered for '${res.deployment}' in namespace '${res.namespace}'.`)
      await refreshSelectedServiceContext(token, selectedService.id)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to restart service')
    } finally {
      setRestarting(false)
    }
  }

  const handleTriggerRollback = async () => {
    if (!token || !selectedService || !selectedRollbackId) return
    setRollingBack(true)
    setError(null)
    setNotice(null)
    try {
      const dep = await rollbackServiceApi(token, selectedService.id, Number(selectedRollbackId))
      setConfirmRollback(false)
      setActiveDeploymentId(dep.id)
      setNotice(`Rollback deployment #${dep.id} queued (target: #${selectedRollbackId}).`)
      await refreshSelectedServiceContext(token, selectedService.id)
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to trigger rollback')
    } finally {
      setRollingBack(false)
    }
  }

  const handleFetchPodLogs = async (podName?: string) => {
    if (!token || !selectedService) return
    setLoadingPodLogs(true)
    setPodLogsError(null)
    try {
      const logsResp = await getServicePodLogsApi(token, selectedService.id, podName, 200)
      setPodLogs(logsResp)
    } catch (err: unknown) {
      setPodLogsError(err instanceof Error ? err.message : 'Failed to load pod logs')
    } finally {
      setLoadingPodLogs(false)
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

  const selectedRuntime = selectedService ? runtimesByService[selectedService.id] : undefined
  const selectedHasActiveDeployment = useMemo(
    () => serviceDeployments.some((d) => isActiveDeploymentStatus(d.status)),
    [serviceDeployments]
  )
  const rollbackTargets = useMemo(
    () => getValidRollbackTargets(serviceDeployments),
    [serviceDeployments]
  )

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Microservices Registry &amp; Runtime
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Deploy registered GitHub services into Kubernetes, inspect live pods, scale replicas, restart, and roll back releases.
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
            description="Sign in with your Developer or Admin account to deploy and manage microservices."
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

          {notice && (
            <div
              style={{
                padding: '0.75rem 1rem',
                backgroundColor: 'rgba(16, 185, 129, 0.14)',
                border: '1px solid rgba(16, 185, 129, 0.3)',
                borderRadius: '6px',
                color: '#34d399',
                fontSize: '0.85rem',
                marginBottom: '1rem',
              }}
            >
              {notice}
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
                      <th>CI / Auto-Deploy</th>
                      <th>Kubernetes Runtime</th>
                      <th>Ports &amp; Health</th>
                      <th>Target Replicas</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {services.map((svc) => {
                      const rt = runtimesByService[svc.id]
                      const badge = getRuntimeBadge(rt)
                      const ciBadge = getCiStatusBadge(svc.last_ci_status)
                      const activeDepForSvc =
                        selectedService?.id === svc.id
                          ? serviceDeployments.find((d) => isActiveDeploymentStatus(d.status)) || null
                          : null
                      const autoState = deriveServiceAutomationState(svc, activeDepForSvc)
                      return (
                        <tr key={svc.id}>
                          <td>
                            <div style={{ fontWeight: 600 }}>{svc.name}</div>
                            {svc.description && (
                              <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                                {svc.description}
                              </div>
                            )}
                            <div style={{ fontSize: '0.72rem', color: '#6b7280', marginTop: '0.15rem' }}>
                              branch <code>{svc.git_branch}</code>
                            </div>
                            <div style={{ marginTop: '0.25rem' }}>
                              <span className={getDatabaseBadge(svc).cls}>
                                {getDatabaseBadge(svc).label}
                              </span>
                            </div>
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
                            <div style={{ display: 'flex', gap: '0.35rem', flexWrap: 'wrap' }}>
                              <span className={ciBadge.cls}>{ciBadge.label}</span>
                              <span className={autoState.badgeClass}>{autoState.label}</span>
                            </div>
                            <div style={{ fontSize: '0.7rem', color: '#9ca3af', marginTop: '0.2rem' }}>
                              Mode: {getAutoDeployModeLabel(svc.auto_deploy_mode)} • CI SHA:{' '}
                              <code>{svc.last_ci_commit_sha ? svc.last_ci_commit_sha.slice(0, 8) : '—'}</code>
                            </div>
                          </td>
                          <td>
                            <span className={badge.cls}>
                              <span className="badge-dot" />
                              {badge.label}
                            </span>
                            {rt?.running_image && (
                              <div style={{ marginTop: '0.25rem' }}>
                                <CompactCodeCell
                                  value={rt.running_image}
                                  isImage={true}
                                  maxWidth="240px"
                                  copyLabel="running image"
                                />
                              </div>
                            )}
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
                            <div className="table-actions">
                              <button
                                type="button"
                                className="btn btn-primary"
                                style={{ padding: '0.3rem 0.6rem', fontSize: '0.75rem' }}
                                disabled={deployingServiceId === svc.id}
                                onClick={() => handleDeployService(svc)}
                              >
                                {deployingServiceId === svc.id ? 'Queueing...' : 'Deploy'}
                              </button>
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
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {activeDeploymentId !== null && token && (
            <DeploymentMonitorPanel
              token={token}
              deploymentId={activeDeploymentId}
              onSelectDeployment={(depId) => setActiveDeploymentId(depId)}
              onTerminalState={(dep) => {
                refreshSelectedServiceContext(token, dep.service_id)
                onDataChanged()
              }}
              onClose={() => setActiveDeploymentId(null)}
            />
          )}

          {selectedService && (
            <div className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">
                    Service Runtime &amp; Contract: {selectedService.name}
                  </h2>
                  <p className="card-subtitle">
                    {selectedService.project_name} (<code>{selectedService.project_namespace}</code>) •{' '}
                    Dockerfile: <code>{selectedService.dockerfile_path}</code>
                  </p>
                </div>
                <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={deployingServiceId === selectedService.id || selectedHasActiveDeployment}
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                    onClick={() => handleDeployService(selectedService)}
                  >
                    {deployingServiceId === selectedService.id ? 'Queueing...' : 'Deploy Latest Commit'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-secondary"
                    style={{ fontSize: '0.75rem', padding: '0.35rem 0.75rem' }}
                    onClick={() => token && refreshSelectedServiceContext(token, selectedService.id)}
                  >
                    Refresh Runtime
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

              {/* Runtime Overview Grid */}
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: '0.875rem', marginBottom: '1.25rem' }}>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Live Kubernetes Status</div>
                  <div style={{ marginTop: '0.3rem' }}>
                    <span className={getRuntimeBadge(selectedRuntime).cls}>
                      <span className="badge-dot" />
                      {getRuntimeBadge(selectedRuntime).label}
                    </span>
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Running Image (Cluster)</div>
                  <div style={{ fontSize: '0.78rem', fontWeight: 600, marginTop: '0.25rem', wordBreak: 'break-all' }}>
                    <code>{selectedRuntime?.running_image || 'None'}</code>
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Last Known-Good Image (DB)</div>
                  <div style={{ fontSize: '0.78rem', fontWeight: 600, marginTop: '0.25rem', wordBreak: 'break-all' }}>
                    <code>{selectedService.last_healthy_img || 'None'}</code>
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>Ports &amp; Health Probe</div>
                  <div style={{ fontWeight: 600, marginTop: '0.25rem' }}>
                    {selectedService.internal_port} → {selectedService.target_port} (<code>{selectedService.health_path}</code>)
                  </div>
                </div>
                <div style={{ padding: '0.75rem', backgroundColor: '#111827', borderRadius: '6px', border: '1px solid #374151' }}>
                  <div style={{ fontSize: '0.72rem', color: '#9ca3af' }}>PostgreSQL Provisioning</div>
                  <div style={{ marginTop: '0.3rem', display: 'flex', gap: '0.4rem', flexWrap: 'wrap', alignItems: 'center' }}>
                    <span className={getDatabaseBadge(selectedService).cls}>
                      {getDatabaseBadge(selectedService).label}
                    </span>
                    {selectedService.db_name && (
                      <code style={{ fontSize: '0.75rem' }}>{selectedService.db_name}</code>
                    )}
                  </div>
                  {selectedService.db_last_error && (
                    <div style={{ fontSize: '0.72rem', color: '#fca5a5', marginTop: '0.35rem', wordBreak: 'break-word' }}>
                      {selectedService.db_last_error}
                    </div>
                  )}
                </div>
              </div>

              {/* Application Access (Internal Cluster Address & Localhost Port-Forward) */}
              {(() => {
                const accessNamespace = selectedService.project_namespace || 'default'
                const internalAddress = `${selectedService.name}.${accessNamespace}.svc.cluster.local:${selectedService.target_port}`
                const localPort =
                  selectedService.target_port >= 1024 &&
                  ![5173, 5432, 8000].includes(selectedService.target_port)
                    ? selectedService.target_port
                    : 8080
                const portForwardCmd = `kubectl -n ${accessNamespace} port-forward svc/${selectedService.name} ${localPort}:${selectedService.target_port} --address 127.0.0.1`
                const localBaseUrl = `http://127.0.0.1:${localPort}`
                const localHealthUrl = `${localBaseUrl}${selectedService.health_path}`
                return (
                  <div
                    style={{
                      marginBottom: '1.25rem',
                      padding: '0.9rem',
                      backgroundColor: '#111827',
                      borderRadius: '6px',
                      border: '1px solid #374151',
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        flexWrap: 'wrap',
                        gap: '0.5rem',
                        marginBottom: '0.65rem',
                      }}
                    >
                      <h3 style={{ fontSize: '0.82rem', fontWeight: 700, color: '#f9fafb', textTransform: 'uppercase' }}>
                        Application Access
                      </h3>
                      <span className={selectedRuntime?.deployed ? 'badge badge-healthy' : 'badge badge-info'}>
                        {selectedRuntime?.deployed ? 'ClusterIP Service Ready' : 'Requires Deployment'}
                      </span>
                    </div>

                    <div
                      style={{
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))',
                        gap: '0.75rem',
                        marginBottom: '0.75rem',
                        fontSize: '0.78rem',
                      }}
                    >
                      <div>
                        <div style={{ color: '#9ca3af', fontSize: '0.7rem' }}>Kubernetes Service &amp; Namespace</div>
                        <div style={{ marginTop: '0.2rem', color: '#f9fafb' }}>
                          <code>{selectedService.name}</code> in <code>{accessNamespace}</code>
                        </div>
                      </div>
                      <div>
                        <div style={{ color: '#9ca3af', fontSize: '0.7rem' }}>Ports &amp; Health Endpoint</div>
                        <div style={{ marginTop: '0.2rem', color: '#f9fafb' }}>
                          Service <code>{selectedService.target_port}</code> → Container{' '}
                          <code>{selectedService.internal_port}</code> • <code>{selectedService.health_path}</code>
                        </div>
                      </div>
                      <div>
                        <div style={{ color: '#9ca3af', fontSize: '0.7rem' }}>Internal Kubernetes Address</div>
                        <div style={{ marginTop: '0.2rem', display: 'flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap' }}>
                          <code style={{ wordBreak: 'break-all' }}>{internalAddress}</code>
                          <button
                            type="button"
                            className="copy-mini-btn"
                            onClick={() => handleCopyAccessText('internal_addr', internalAddress)}
                          >
                            {copiedAccessField === 'internal_addr' ? '✓' : 'Copy'}
                          </button>
                        </div>
                      </div>
                    </div>

                    <div
                      style={{
                        padding: '0.65rem 0.75rem',
                        backgroundColor: '#0f172a',
                        border: '1px solid #374151',
                        borderRadius: '6px',
                      }}
                    >
                      <div style={{ fontSize: '0.72rem', color: '#9ca3af', marginBottom: '0.35rem' }}>
                        Localhost-Only Port Forward Command
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                        <code
                          style={{
                            flex: 1,
                            minWidth: '220px',
                            padding: '0.35rem 0.55rem',
                            backgroundColor: '#030712',
                            border: '1px solid #374151',
                            borderRadius: '4px',
                            fontSize: '0.75rem',
                            color: '#e5e7eb',
                            wordBreak: 'break-all',
                          }}
                        >
                          {portForwardCmd}
                        </code>
                        <button
                          type="button"
                          className="btn btn-secondary"
                          style={{ fontSize: '0.72rem', padding: '0.3rem 0.65rem' }}
                          onClick={() => handleCopyAccessText('port_forward', portForwardCmd)}
                        >
                          {copiedAccessField === 'port_forward' ? 'Copied Command!' : 'Copy Command'}
                        </button>
                      </div>
                      <div style={{ fontSize: '0.73rem', color: '#d1d5db', marginTop: '0.45rem' }}>
                        1. Run the command above in a local terminal with cluster access.{' '}
                        2. Open <code>{localBaseUrl}</code> or probe health at <code>{localHealthUrl}</code>.
                      </div>
                      {selectedRuntime?.deployed && (
                        <div style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.25rem' }}>
                          API Docs (only if Swagger/OpenAPI is enabled by the application):{' '}
                          <code>{`${localBaseUrl}/docs`}</code>
                        </div>
                      )}
                      <div style={{ fontSize: '0.7rem', color: '#fbbf24', marginTop: '0.3rem' }}>
                        Note: {localBaseUrl} works only while the kubectl port-forward session remains active.
                      </div>
                    </div>
                  </div>
                )
              })()}

              {/* Runtime Controls: Scale, Restart, Rollback */}
              <div
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(260px, 1fr))',
                  gap: '1rem',
                  marginBottom: '1.25rem',
                  padding: '0.9rem',
                  backgroundColor: '#111827',
                  borderRadius: '6px',
                  border: '1px solid #374151',
                }}
              >
                <div>
                  <div style={{ fontSize: '0.75rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.4rem' }}>
                    Scale Replicas (1–3) &amp; Restart
                  </div>
                  <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                    <select
                      aria-label="Select replica count"
                      className="form-input"
                      style={{ width: '90px' }}
                      value={scaleReplicas}
                      disabled={!selectedRuntime?.deployed || scaling || selectedHasActiveDeployment}
                      onChange={(e) => setScaleReplicas(Number(e.target.value))}
                    >
                      <option value={1}>1 pod</option>
                      <option value={2}>2 pods</option>
                      <option value={3}>3 pods</option>
                    </select>
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
                      disabled={!selectedRuntime?.deployed || scaling || selectedHasActiveDeployment}
                      onClick={handleScaleService}
                    >
                      {scaling ? 'Scaling...' : 'Apply Scale'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-secondary"
                      style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
                      disabled={!selectedRuntime?.deployed || restarting || selectedHasActiveDeployment}
                      onClick={handleRestartService}
                    >
                      {restarting ? 'Restarting...' : 'Rolling Restart'}
                    </button>
                  </div>
                </div>

                <div>
                  <div style={{ fontSize: '0.75rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.4rem' }}>
                    Explicit Rollback (Verified Release Snapshots Only)
                  </div>
                  {rollbackTargets.length === 0 ? (
                    <div style={{ fontSize: '0.78rem', color: '#6b7280' }}>
                      No verified release snapshot available for rollback yet.
                    </div>
                  ) : (
                    <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', flexWrap: 'wrap' }}>
                      <select
                        aria-label="Select rollback target deployment"
                        className="form-input"
                        style={{ flex: 1, minWidth: '180px' }}
                        value={selectedRollbackId}
                        disabled={rollingBack || selectedHasActiveDeployment}
                        onChange={(e) => {
                          setSelectedRollbackId(e.target.value)
                          setConfirmRollback(false)
                        }}
                      >
                        {rollbackTargets.map((dep) => (
                          <option key={dep.id} value={String(dep.id)}>
                            #{dep.id} • {dep.image_tag} ({formatTimestamp(dep.finished_at || dep.started_at)})
                          </option>
                        ))}
                      </select>

                      {confirmRollback ? (
                        <>
                          <button
                            type="button"
                            className="btn btn-danger"
                            style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
                            disabled={rollingBack}
                            onClick={handleTriggerRollback}
                          >
                            {rollingBack ? 'Rolling Back...' : 'Confirm Rollback'}
                          </button>
                          <button
                            type="button"
                            className="btn btn-secondary"
                            style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
                            disabled={rollingBack}
                            onClick={() => setConfirmRollback(false)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn btn-secondary"
                          style={{ fontSize: '0.75rem', padding: '0.35rem 0.7rem' }}
                          disabled={!selectedRollbackId || selectedHasActiveDeployment}
                          onClick={() => setConfirmRollback(true)}
                        >
                          Rollback...
                        </button>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {/* GitHub CI/CD & Webhook Automation Panel */}
              {token && (
                <ServiceCiCdPanel
                  token={token}
                  service={selectedService}
                  hasActiveDeployment={selectedHasActiveDeployment}
                  activeDeployment={serviceDeployments.find((d) => isActiveDeploymentStatus(d.status)) || null}
                  onDeploymentQueued={(depId) => {
                    setActiveDeploymentId(depId)
                    refreshSelectedServiceContext(token, selectedService.id)
                    onDataChanged()
                  }}
                  onUpdated={() => {
                    refreshSelectedServiceContext(token, selectedService.id)
                    onDataChanged()
                  }}
                />
              )}

              {/* Live Kubernetes Pods Table */}
              <h3 style={{ fontSize: '0.82rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.5rem', textTransform: 'uppercase' }}>
                Live Kubernetes Pods ({selectedRuntime?.pods.length ?? 0})
              </h3>
              {!selectedRuntime?.pods || selectedRuntime.pods.length === 0 ? (
                <div style={{ fontSize: '0.8125rem', color: '#6b7280', marginBottom: '1.25rem' }}>
                  {selectedRuntime?.cluster_reachable === false
                    ? `Cluster unreachable: ${selectedRuntime.error || 'Cannot query pods.'}`
                    : 'No Kubernetes pods currently running for this service.'}
                </div>
              ) : (
                <div className="table-container" style={{ marginBottom: '1.25rem' }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Pod Name</th>
                        <th>Phase</th>
                        <th>Ready</th>
                        <th>Restarts</th>
                        <th>Image</th>
                        <th>Node / IP</th>
                        <th>Logs</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedRuntime.pods.map((pod) => (
                        <tr key={pod.name}>
                          <td><code>{pod.name}</code></td>
                          <td>{pod.phase}</td>
                          <td>
                            {pod.ready ? (
                              <span className="badge badge-healthy">Ready</span>
                            ) : (
                              <span className="badge badge-warning">Not Ready</span>
                            )}
                          </td>
                          <td>{pod.restart_count}</td>
                          <td>
                            <CompactCodeCell
                              value={pod.image || selectedRuntime.running_image}
                              isImage={true}
                              maxWidth="240px"
                              copyLabel="pod image"
                            />
                          </td>
                          <td style={{ fontSize: '0.75rem', color: '#9ca3af' }}>
                            <div>{pod.node_name || '—'}</div>
                            <div>{pod.pod_ip || '—'}</div>
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-secondary"
                              style={{ padding: '0.25rem 0.55rem', fontSize: '0.72rem' }}
                              disabled={loadingPodLogs}
                              onClick={() => handleFetchPodLogs(pod.name)}
                            >
                              {loadingPodLogs ? 'Loading...' : 'View Pod Logs'}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {(podLogs || podLogsError) && (
                <div style={{ marginBottom: '1.25rem' }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.4rem' }}>
                    <h3 style={{ fontSize: '0.8rem', fontWeight: 600, color: '#9ca3af', textTransform: 'uppercase' }}>
                      Pod Runtime Logs {podLogs ? `(${podLogs.pod_name}, last ${podLogs.tail_lines} lines)` : ''}
                    </h3>
                    {podLogs && (
                      <button
                        type="button"
                        className="btn btn-secondary"
                        style={{ padding: '0.2rem 0.55rem', fontSize: '0.72rem' }}
                        onClick={() => handleFetchPodLogs(podLogs.pod_name)}
                      >
                        Refresh Pod Logs
                      </button>
                    )}
                  </div>
                  {podLogsError ? (
                    <div style={{ color: '#f87171', fontSize: '0.8rem' }}>{podLogsError}</div>
                  ) : (
                    <pre
                      style={{
                        backgroundColor: '#030712',
                        border: '1px solid #374151',
                        borderRadius: '6px',
                        padding: '0.85rem',
                        color: '#d1d5db',
                        fontSize: '0.75rem',
                        lineHeight: 1.45,
                        maxHeight: '240px',
                        overflowY: 'auto',
                        whiteSpace: 'pre-wrap',
                        wordBreak: 'break-word',
                      }}
                    >
                      {podLogs?.log_content || 'Pod log buffer is empty.'}
                    </pre>
                  )}
                </div>
              )}

              {/* Recent Service Deployments */}
              {serviceDeployments.length > 0 && (
                <div style={{ marginBottom: '1.25rem' }}>
                  <h3 style={{ fontSize: '0.82rem', fontWeight: 600, color: '#9ca3af', marginBottom: '0.5rem', textTransform: 'uppercase' }}>
                    Recent Rollout History ({serviceDeployments.length})
                  </h3>
                  <div className="table-container">
                    <table>
                      <thead>
                        <tr>
                          <th>ID</th>
                          <th>Trigger</th>
                          <th>Status</th>
                          <th>Commit</th>
                          <th>Image</th>
                          <th>Started</th>
                          <th>Logs</th>
                        </tr>
                      </thead>
                      <tbody>
                        {serviceDeployments.slice(0, 5).map((dep) => (
                          <tr key={dep.id}>
                            <td>#{dep.id}</td>
                            <td>
                              <span className={getTriggerBadgeClass(dep.trigger_type)}>{dep.trigger_type}</span>
                              {dep.rollback_of_deployment_id && (
                                <div style={{ fontSize: '0.68rem', color: '#9ca3af', marginTop: '0.15rem' }}>
                                  Recovery for #{dep.rollback_of_deployment_id}
                                </div>
                              )}
                            </td>
                            <td>
                              <span className={getDeploymentBadgeClass(dep.status)}>
                                <span className="badge-dot" />
                                {dep.status}
                              </span>
                            </td>
                            <td><code>{dep.commit_sha ? dep.commit_sha.slice(0, 8) : '—'}</code></td>
                            <td>
                              <CompactCodeCell
                                value={dep.image_tag}
                                isImage={true}
                                maxWidth="240px"
                                copyLabel="image tag"
                              />
                            </td>
                            <td style={{ fontSize: '0.75rem', color: '#9ca3af' }}>
                              {formatTimestamp(dep.started_at)}
                            </td>
                            <td>
                              <button
                                type="button"
                                className="btn btn-secondary"
                                style={{ padding: '0.25rem 0.55rem', fontSize: '0.72rem' }}
                                onClick={() => setActiveDeploymentId(dep.id)}
                              >
                                Inspect
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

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
