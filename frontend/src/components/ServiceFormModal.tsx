import { useEffect, useState, type FC, type FormEvent } from 'react'
import { useAuth } from '../context/AuthContext'
import { createServiceApi, updateServiceApi } from '../api/services'
import { EnvVarItem, Project, Service } from '../types'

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
  const [envVars, setEnvVars] = useState<EnvVarItem[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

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
      setEnvVars([])
    }
  }, [isOpen, editingService, defaultProjectId, projects])

  if (!isOpen) return null

  const applyPreset = (preset: 'user' | 'product' | 'custom') => {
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

    const parsedInternal = Number(internalPort)
    const parsedTarget = Number(targetPort)
    const parsedReplicas = Number(replicas)
    const cleanedEnv = envVars
      .filter((item) => item.key.trim().length > 0)
      .map((item) => ({
        key: item.key.trim(),
        value: item.value,
        is_secret: item.is_secret,
      }))

    setSubmitting(true)
    setError(null)

    try {
      if (isEditMode && editingService) {
        await updateServiceApi(token, editingService.id, {
          description: description.trim() || null,
          git_provider: gitProvider,
          git_repo_url: gitRepoUrl.trim(),
          git_branch: gitBranch.trim(),
          dockerfile_path: dockerfilePath.trim(),
          internal_port: parsedInternal,
          target_port: parsedTarget,
          health_path: healthPath.trim(),
          replicas: parsedReplicas,
          env_vars: cleanedEnv,
        })
      } else {
        await createServiceApi(token, projectId, {
          name: name.trim().toLowerCase(),
          description: description.trim() || null,
          git_provider: gitProvider,
          git_repo_url: gitRepoUrl.trim(),
          git_branch: gitBranch.trim(),
          dockerfile_path: dockerfilePath.trim(),
          internal_port: parsedInternal,
          target_port: parsedTarget,
          health_path: healthPath.trim(),
          replicas: parsedReplicas,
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
          <div style={{ display: 'flex', gap: '0.5rem', marginBottom: '1rem', flexWrap: 'wrap' }}>
            <span style={{ fontSize: '0.75rem', color: '#9ca3af', alignSelf: 'center' }}>Presets:</span>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
              onClick={() => applyPreset('user')}
            >
              User Service
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
              onClick={() => applyPreset('product')}
            >
              Product Service
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              style={{ padding: '0.25rem 0.6rem', fontSize: '0.75rem' }}
              onClick={() => applyPreset('custom')}
            >
              Custom
            </button>
          </div>
        )}

        {error && (
          <div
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

        <form onSubmit={handleSubmit}>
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
                {envVars.map((env, idx) => (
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
                      disabled={submitting}
                      onChange={(e) => updateEnvRow(idx, { key: e.target.value })}
                    />
                    <input
                      type={env.is_secret ? 'password' : 'text'}
                      className="form-input"
                      placeholder={env.is_secret ? 'Secret value (******** preserves existing)' : 'Value'}
                      value={env.value}
                      disabled={submitting}
                      onChange={(e) => updateEnvRow(idx, { value: e.target.value })}
                    />
                    <label
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: '0.3rem',
                        fontSize: '0.75rem',
                        color: '#9ca3af',
                        cursor: 'pointer',
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={env.is_secret}
                        disabled={submitting}
                        onChange={(e) => updateEnvRow(idx, { is_secret: e.target.checked })}
                      />
                      Secret
                    </label>
                    <button
                      type="button"
                      className="btn btn-danger"
                      style={{ padding: '0.35rem 0.55rem', fontSize: '0.75rem' }}
                      onClick={() => removeEnvRow(idx)}
                      disabled={submitting}
                      title="Remove variable"
                    >
                      ✕
                    </button>
                  </div>
                ))}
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
