import { useEffect, useState, type FC, type FormEvent } from 'react'
import { useAuth } from '../context/AuthContext'
import { createServiceApi, updateServiceApi } from '../api/services'
import { DatabaseMode, EnvVarItem, Project, Service } from '../types'

interface ServiceFormModalProps {
  isOpen: boolean
  onClose: () => void
  onSuccess: () => void
  projects: Project[]
  defaultProjectId?: number | null
  editingService?: Service | null
}

export const ServiceFormModal: FC<ServiceFormModalProps> = ({
  isOpen,
  onClose,
  onSuccess,
  projects,
  defaultProjectId = null,
  editingService = null,
}) => {
  const { token, isAuthenticated } = useAuth()
  const isEditMode = Boolean(editingService)

  const [projectId, setProjectId] = useState<number>(0)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [gitProvider, setGitProvider] = useState('github')
  const [gitRepoUrl, setGitRepoUrl] = useState('')
  const [gitBranch, setGitBranch] = useState('main')
  const [dockerfilePath, setDockerfilePath] = useState('./Dockerfile')
  const [internalPort, setInternalPort] = useState('8000')
  const [targetPort, setTargetPort] = useState('80')
  const [healthPath, setHealthPath] = useState('/health')
  const [replicas, setReplicas] = useState('1')
  const [databaseMode, setDatabaseMode] = useState<DatabaseMode>('none')
  const [dbStorageSize, setDbStorageSize] = useState('512Mi')
  const [envVars, setEnvVars] = useState<EnvVarItem[]>([])
  const [selectedPreset, setSelectedPreset] = useState<'user' | 'product' | 'custom'>('custom')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isManagedDbProvisioned = Boolean(
    isEditMode &&
      editingService?.database_mode === 'managed_postgres' &&
      (editingService?.db_provisioned_at ||
        editingService?.db_status === 'READY' ||
        editingService?.db_status === 'PROVISIONING' ||
        editingService?.env_vars?.some((item) => item.key === 'DATABASE_URL'))
  )

  useEffect(() => {
    if (!isOpen) return
    setError(null)

    if (editingService) {
      setProjectId(editingService.project_id)
      setName(editingService.name)
      setDescription(editingService.description || '')
      setGitProvider(editingService.git_provider || 'github')
      setGitRepoUrl(editingService.git_repo_url)
      setGitBranch(editingService.git_branch)
      setDockerfilePath(editingService.dockerfile_path)
      setInternalPort(String(editingService.internal_port))
      setTargetPort(String(editingService.target_port))
      setHealthPath(editingService.health_path)
      setReplicas(String(editingService.replicas))
      setDatabaseMode(editingService.database_mode || 'external')
      setDbStorageSize(editingService.db_storage_size || '512Mi')
      setEnvVars(editingService.env_vars ? editingService.env_vars.map((e) => ({ ...e })) : [])
    } else {
      const initialProjId =
        defaultProjectId && projects.some((p) => p.id === defaultProjectId)
          ? defaultProjectId
          : projects[0]?.id || 0
      setProjectId(initialProjId)
      setName('')
      setDescription('')
      setGitProvider('github')
      setGitRepoUrl('')
      setGitBranch('main')
      setDockerfilePath('./Dockerfile')
      setInternalPort('8000')
      setTargetPort('80')
      setHealthPath('/health')
      setReplicas('1')
      setDatabaseMode('none')
      setDbStorageSize('512Mi')
      setEnvVars([])
    }
  }, [isOpen, editingService, defaultProjectId, projects])

  if (!isOpen) return null

  const applyPreset = (preset: 'user' | 'product' | 'custom') => {
    setSelectedPreset(preset)
    setError(null)
    if (preset === 'user') {
      setName('user-service')
      setDescription('FastAPI authentication, registration, and profile microservice')
      setInternalPort('8000')
      setTargetPort('80')
      setHealthPath('/health')
      setDockerfilePath('./Dockerfile')
    } else if (preset === 'product') {
      setName('product-service')
      setDescription('FastAPI product catalog CRUD microservice')
      setInternalPort('8000')
      setTargetPort('80')
      setHealthPath('/health')
      setDockerfilePath('./Dockerfile')
    } else {
      setName('')
      setDescription('')
      setInternalPort('8000')
      setTargetPort('80')
      setHealthPath('/health')
      setDockerfilePath('./Dockerfile')
    }
  }

  const addEnvRow = () => {
    setEnvVars((prev) => [...prev, { key: '', value: '', is_secret: false }])
  }

  const updateEnvRow = (index: number, patch: Partial<EnvVarItem>) => {
    setEnvVars((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, ...patch } : item))
    )
  }

  const removeEnvRow = (index: number) => {
    setEnvVars((prev) => prev.filter((_, idx) => idx !== index))
  }

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!token || !isAuthenticated) {
      setError('Please sign in to register or edit microservices.')
      return
    }
    if (!isEditMode && !projectId) {
      setError('Please select a parent project first.')
      return
    }

    const cleanName = name.trim().toLowerCase()
    const cleanRepo = gitRepoUrl.trim()
    const cleanBranch = gitBranch.trim()
    const cleanDockerfile = dockerfilePath.trim()
    const cleanHealth = healthPath.trim()
    const parsedInternal = Number(internalPort)
    const parsedTarget = Number(targetPort)
    const parsedReplicas = Number(replicas)

    if (!isEditMode && !/^[a-z0-9](?:[a-z0-9-]{0,48}[a-z0-9])?$/.test(cleanName)) {
      setError('Service name must be 1–50 lowercase alphanumeric characters or hyphens, starting and ending with alphanumeric.')
      return
    }
    if (!/^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+(?:\.git)?\/?$/.test(cleanRepo)) {
      setError('Git repository URL must be a valid HTTPS GitHub repository (https://github.com/owner/repo).')
      return
    }
    if (!cleanBranch || cleanBranch.includes('..') || /\s/.test(cleanBranch) || cleanBranch.startsWith('-')) {
      setError('Git branch cannot be empty, contain spaces, contain "..", or start with "-".')
      return
    }
    if (!cleanDockerfile || cleanDockerfile.includes('..') || cleanDockerfile.startsWith('/') || cleanDockerfile.includes('\\')) {
      setError('Dockerfile path must be a relative path inside the repository (e.g. ./Dockerfile) without "..".')
      return
    }
    if (!Number.isInteger(parsedInternal) || parsedInternal < 1 || parsedInternal > 65535) {
      setError('Container port must be an integer between 1 and 65535.')
      return
    }
    if (!Number.isInteger(parsedTarget) || parsedTarget < 1 || parsedTarget > 65535) {
      setError('Service port must be an integer between 1 and 65535.')
      return
    }
    if (!/^\/[A-Za-z0-9/_-]*$/.test(cleanHealth)) {
      setError('Health endpoint must start with "/" and contain only alphanumeric, "/", "_", or "-" characters.')
      return
    }
    if (!Number.isInteger(parsedReplicas) || parsedReplicas < 1 || parsedReplicas > 3) {
      setError('Replicas must be between 1 and 3 for local kind cluster safety.')
      return
    }

    const cleanedEnv = envVars
      .filter((item) => item.key.trim().length > 0)
      .map((item) => ({
        key: item.key.trim(),
        value: item.value,
        is_secret: item.is_secret,
      }))

    if (
      databaseMode === 'managed_postgres' &&
      cleanedEnv.some((item) => item.key === 'DATABASE_URL' && item.value !== '********')
    ) {
      setError(
        'DATABASE_URL is automatically provisioned and encrypted in Managed PostgreSQL mode. Remove manual DATABASE_URL or select Existing External Database.'
      )
      return
    }

    setSubmitting(true)
    setError(null)

    try {
      if (isEditMode && editingService) {
        await updateServiceApi(token, editingService.id, {
          description: description.trim() || null,
          git_provider: gitProvider,
          git_repo_url: cleanRepo,
          git_branch: cleanBranch,
          dockerfile_path: cleanDockerfile,
          internal_port: parsedInternal,
          target_port: parsedTarget,
          health_path: cleanHealth,
          replicas: parsedReplicas,
          ...(isManagedDbProvisioned
            ? {}
            : {
                database_mode: databaseMode,
                ...(databaseMode === 'managed_postgres' ? { db_storage_size: dbStorageSize } : {}),
              }),
          env_vars: cleanedEnv,
        })
      } else {
        await createServiceApi(token, projectId, {
          name: cleanName,
          description: description.trim() || null,
          git_provider: gitProvider,
          git_repo_url: cleanRepo,
          git_branch: cleanBranch,
          dockerfile_path: cleanDockerfile,
          internal_port: parsedInternal,
          target_port: parsedTarget,
          health_path: cleanHealth,
          replicas: parsedReplicas,
          database_mode: databaseMode,
          ...(databaseMode === 'managed_postgres' ? { db_storage_size: dbStorageSize } : {}),
          env_vars: cleanedEnv,
        })
      }
      onSuccess()
      onClose()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save microservice')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal-content"
        style={{ maxWidth: '640px', maxHeight: '90vh', overflowY: 'auto' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2 className="modal-title">
            {isEditMode ? `Edit Microservice: ${editingService?.name}` : 'Register Microservice'}
          </h2>
          <button
            type="button"
            onClick={onClose}
            style={{
              background: 'transparent',
              border: 'none',
              color: '#9ca3af',
              fontSize: '1.25rem',
              cursor: 'pointer',
            }}
          >
            ×
          </button>
        </div>

        {!isEditMode && (
          <div style={{ marginBottom: '1rem' }}>
            <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
              <span style={{ fontSize: '0.75rem', color: '#9ca3af', alignSelf: 'center' }}>Presets:</span>
              <button
                type="button"
                className={selectedPreset === 'user' ? 'btn btn-primary' : 'btn btn-secondary'}
                style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
                onClick={() => applyPreset('user')}
              >
                User Service
              </button>
              <button
                type="button"
                className={selectedPreset === 'product' ? 'btn btn-primary' : 'btn btn-secondary'}
                style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
                onClick={() => applyPreset('product')}
              >
                Product Service
              </button>
              <button
                type="button"
                className={selectedPreset === 'custom' ? 'btn btn-primary' : 'btn btn-secondary'}
                style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
                onClick={() => applyPreset('custom')}
              >
                Custom
              </button>
            </div>
            <p style={{ fontSize: '0.72rem', color: '#9ca3af', marginTop: '0.4rem' }}>
              Register any independent trusted GitHub repository exposing a Dockerfile and HTTP health check endpoint, then use one-click Deploy on the Services page.
            </p>
          </div>
        )}

        {error && (
          <div
            role="alert"
            style={{
              padding: '0.625rem 0.875rem',
              backgroundColor: 'rgba(239, 68, 68, 0.15)',
              border: '1px solid rgba(239, 68, 68, 0.3)',
              borderRadius: '6px',
              color: '#f87171',
              fontSize: '0.8125rem',
              marginBottom: '1rem',
            }}
          >
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} noValidate>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.875rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor="svc-project">
                Project Workspace
              </label>
              <select
                id="svc-project"
                className="form-input"
                value={projectId}
                disabled={isEditMode || submitting}
                onChange={(e) => setProjectId(Number(e.target.value))}
              >
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} ({p.namespace})
                  </option>
                ))}
              </select>
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-name">
                Service Name (DNS Slug)
              </label>
              <input
                id="svc-name"
                type="text"
                className="form-input"
                placeholder="e.g. user-service"
                value={name}
                disabled={isEditMode || submitting}
                onChange={(e) => setName(e.target.value)}
                required={!isEditMode}
              />
            </div>
          </div>

          <div className="form-group">
            <label className="form-label" htmlFor="svc-desc">
              Description (Optional)
            </label>
            <input
              id="svc-desc"
              type="text"
              className="form-input"
              placeholder="FastAPI microservice handling..."
              value={description}
              disabled={submitting}
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '150px 1fr', gap: '0.875rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor="svc-provider">
                Git Provider
              </label>
              <select
                id="svc-provider"
                className="form-input"
                value={gitProvider}
                disabled={submitting}
                onChange={(e) => setGitProvider(e.target.value)}
              >
                <option value="github">GitHub HTTPS</option>
              </select>
              <div className="form-hint">MVP: GitHub only</div>
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-repo">
                Git Repository URL
              </label>
              <input
                id="svc-repo"
                type="url"
                className="form-input"
                placeholder="https://github.com/owner/microservice-repo"
                value={gitRepoUrl}
                disabled={submitting}
                onChange={(e) => setGitRepoUrl(e.target.value)}
                required
              />
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0.875rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor="svc-branch">
                Branch
              </label>
              <input
                id="svc-branch"
                type="text"
                className="form-input"
                value={gitBranch}
                disabled={submitting}
                onChange={(e) => setGitBranch(e.target.value)}
                required
              />
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-dockerfile">
                Dockerfile Path
              </label>
              <input
                id="svc-dockerfile"
                type="text"
                className="form-input"
                value={dockerfilePath}
                disabled={submitting}
                onChange={(e) => setDockerfilePath(e.target.value)}
                required
              />
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr 1fr', gap: '0.75rem' }}>
            <div className="form-group">
              <label className="form-label" htmlFor="svc-iport">
                App Port
              </label>
              <input
                id="svc-iport"
                type="number"
                min={1}
                max={65535}
                className="form-input"
                value={internalPort}
                disabled={submitting}
                onChange={(e) => setInternalPort(e.target.value)}
                required
              />
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-tport">
                Service Port
              </label>
              <input
                id="svc-tport"
                type="number"
                min={1}
                max={65535}
                className="form-input"
                value={targetPort}
                disabled={submitting}
                onChange={(e) => setTargetPort(e.target.value)}
                required
              />
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-health">
                Health Path
              </label>
              <input
                id="svc-health"
                type="text"
                className="form-input"
                value={healthPath}
                disabled={submitting}
                onChange={(e) => setHealthPath(e.target.value)}
                required
              />
            </div>

            <div className="form-group">
              <label className="form-label" htmlFor="svc-replicas">
                Replicas (1–3)
              </label>
              <input
                id="svc-replicas"
                type="number"
                min={1}
                max={3}
                className="form-input"
                value={replicas}
                disabled={submitting}
                onChange={(e) => setReplicas(e.target.value)}
                required
              />
            </div>
          </div>

          {/* Database Provisioning Section */}
          <div
            className="form-group"
            style={{
              padding: '0.85rem',
              borderRadius: '6px',
              backgroundColor: 'rgba(17, 24, 39, 0.65)',
              border: '1px solid #374151',
              marginBottom: '1rem',
            }}
          >
            <div style={{ display: 'grid', gridTemplateColumns: databaseMode === 'managed_postgres' ? '2fr 1fr' : '1fr', gap: '0.75rem' }}>
              <div>
                <label className="form-label" htmlFor="svc-db-mode">
                  PostgreSQL Database Mode
                </label>
                <select
                  id="svc-db-mode"
                  className="form-input"
                  value={databaseMode}
                  disabled={submitting || isManagedDbProvisioned}
                  onChange={(e) => setDatabaseMode(e.target.value as DatabaseMode)}
                >
                  <option value="none">No database required</option>
                  <option value="external">Existing external database</option>
                  <option value="managed_postgres">Automatically provision dedicated PostgreSQL</option>
                </select>
              </div>

              {databaseMode === 'managed_postgres' && (
                <div>
                  <label className="form-label" htmlFor="svc-db-storage">
                    PVC Storage Size
                  </label>
                  <select
                    id="svc-db-storage"
                    className="form-input"
                    value={dbStorageSize}
                    disabled={submitting || isManagedDbProvisioned}
                    onChange={(e) => setDbStorageSize(e.target.value)}
                  >
                    <option value="256Mi">256Mi</option>
                    <option value="512Mi">512Mi (Default)</option>
                    <option value="1Gi">1Gi</option>
                    <option value="2Gi">2Gi</option>
                  </select>
                </div>
              )}
            </div>

            {databaseMode === 'managed_postgres' && (
              <div style={{ fontSize: '0.74rem', color: '#9ca3af', marginTop: '0.5rem', lineHeight: 1.45 }}>
                {isManagedDbProvisioned ? (
                  <>
                    Dedicated PostgreSQL (<code>{editingService?.db_name || 'managed'}</code>, status{' '}
                    <strong>{editingService?.db_status || 'READY'}</strong>) is provisioned; mode and PVC storage are locked to preserve data.
                  </>
                ) : (
                  <>
                    KubeDeploy will automatically provision a dedicated <code>postgres:16-alpine</code> Deployment, ClusterIP Service, PVC, and encrypted <code>DATABASE_URL</code> secret during deployment. Do not add a manual <code>DATABASE_URL</code> variable below.
                  </>
                )}
              </div>
            )}

            {databaseMode === 'external' && (
              <div style={{ fontSize: '0.74rem', color: '#9ca3af', marginTop: '0.5rem' }}>
                Supply connection credentials (such as a secret <code>DATABASE_URL</code>) in Environment Variables below.
              </div>
            )}

            {isEditMode && editingService?.db_last_error && (
              <div
                style={{
                  marginTop: '0.5rem',
                  padding: '0.45rem 0.6rem',
                  borderRadius: '4px',
                  backgroundColor: 'rgba(239, 68, 68, 0.12)',
                  border: '1px solid rgba(239, 68, 68, 0.35)',
                  color: '#fca5a5',
                  fontSize: '0.74rem',
                }}
              >
                Last DB provisioning error: {editingService.db_last_error}
              </div>
            )}
          </div>

          {/* Environment Variables Section */}
          <div className="form-group">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.5rem' }}>
              <label className="form-label" style={{ marginBottom: 0 }}>
                Environment Variables (Fernet Encrypted Secrets)
              </label>
              <button
                type="button"
                className="btn btn-secondary"
                style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
                onClick={addEnvRow}
                disabled={submitting}
              >
                + Add Variable
              </button>
            </div>

            {envVars.length === 0 ? (
              <div style={{ fontSize: '0.75rem', color: '#6b7280', padding: '0.5rem 0' }}>
                No environment variables configured. Sensitive keys (e.g. SECRET, TOKEN, PASSWORD) are automatically encrypted at rest.
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
                {envVars.map((env, idx) => {
                  const isLockedManagedDbUrl = isManagedDbProvisioned && env.key === 'DATABASE_URL'
                  return (
                  <div
                    key={idx}
                    style={{
                      display: 'grid',
                      gridTemplateColumns: '1fr 1fr auto auto',
                      gap: '0.5rem',
                      alignItems: 'center',
                    }}
                  >
                    <input
                      type="text"
                      className="form-input"
                      placeholder="KEY_NAME"
                      value={env.key}
                      disabled={submitting || isLockedManagedDbUrl}
                      onChange={(e) => updateEnvRow(idx, { key: e.target.value })}
                    />
                    <input
                      type={env.is_secret ? 'password' : 'text'}
                      className="form-input"
                      placeholder={env.is_secret ? 'Secret value (******** preserves existing)' : 'Value'}
                      value={env.value}
                      disabled={submitting || isLockedManagedDbUrl}
                      onChange={(e) => updateEnvRow(idx, { value: e.target.value })}
                    />
                    <label
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '0.3rem',
                        fontSize: '0.75rem',
                        color: '#9ca3af',
                        cursor: isLockedManagedDbUrl ? 'not-allowed' : 'pointer',
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={env.is_secret}
                        disabled={submitting || isLockedManagedDbUrl}
                        onChange={(e) => updateEnvRow(idx, { is_secret: e.target.checked })}
                      />
                      Secret
                    </label>
                    <button
                      type="button"
                      className="btn btn-danger"
                      style={{ padding: '0.35rem 0.55rem', fontSize: '0.75rem' }}
                      onClick={() => removeEnvRow(idx)}
                      disabled={submitting || isLockedManagedDbUrl}
                      title={
                        isLockedManagedDbUrl
                          ? 'Managed DATABASE_URL is protected'
                          : 'Remove variable'
                      }
                    >
                      ✕
                    </button>
                  </div>
                  )
                })}
              </div>
            )}
          </div>

          <div className="modal-actions">
            <button type="button" className="btn btn-secondary" onClick={onClose} disabled={submitting}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={submitting || !isAuthenticated}
            >
              {submitting
                ? 'Saving...'
                : isEditMode
                  ? 'Save Service Changes'
                  : 'Register Microservice'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
