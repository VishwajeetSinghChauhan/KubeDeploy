import { useEffect, useState, type FC, type FormEvent } from 'react'
import { useAuth } from '../context/AuthContext'
import { createProjectApi, updateProjectApi } from '../api/projects'
import { Project } from '../types'

interface CreateProjectModalProps {
  isOpen: boolean
  onClose: () => void
  onSuccess: () => void
  editingProject?: Project | null
}

const PROJECT_NAME_REGEX = /^[a-z0-9][a-z0-9-]{1,46}[a-z0-9]$/

export const CreateProjectModal: FC<CreateProjectModalProps> = ({
  isOpen,
  onClose,
  onSuccess,
  editingProject = null,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isEditMode = Boolean(editingProject)

  useEffect(() => {
    if (isOpen) {
      if (editingProject) {
        setName(editingProject.name)
        setDescription(editingProject.description || '')
      } else {
        setName('')
        setDescription('')
      }
      setError(null)
    }
  }, [isOpen, editingProject])

  if (!isOpen) return null

  const normalizedSlug = name.trim().toLowerCase()
  const isSlugValid = PROJECT_NAME_REGEX.test(normalizedSlug)
  const namespacePreview = editingProject
    ? editingProject.namespace
    : normalizedSlug
      ? `proj-${normalizedSlug}`
      : 'proj-...'

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault()
    if (!token || !isAuthenticated) {
      setError('Please sign in to create or modify projects.')
      return
    }

    if (!isEditMode && !isSlugValid) {
      setError(
        'Project identifier must be 3-48 lowercase alphanumeric or hyphen characters, starting and ending with a letter or digit.'
      )
      return
    }

    setSubmitting(true)
    setError(null)

    try {
      if (isEditMode && editingProject) {
        await updateProjectApi(token, editingProject.id, {
          description: description.trim() || null,
        })
      } else {
        await createProjectApi(token, {
          name: normalizedSlug,
          description: description.trim() || null,
        })
      }
      onSuccess()
      onClose()
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to save project')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">
            {isEditMode ? `Edit Project: ${editingProject?.name}` : 'Create New Project'}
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
          <div className="form-group">
            <label className="form-label" htmlFor="project-name">
              Project Identifier
            </label>
            <input
              id="project-name"
              type="text"
              className="form-input"
              placeholder="e.g. ecommerce-store"
              value={name}
              disabled={isEditMode || submitting}
              onChange={(e) => setName(e.target.value)}
              required={!isEditMode}
            />
            <div className="form-hint">
              {isEditMode ? 'Immutable ' : ''}Target Kubernetes Namespace:{' '}
              <code>{namespacePreview}</code>
              {!isEditMode && name.trim().length > 0 && !isSlugValid && (
                <span style={{ color: '#fbbf24', display: 'block', marginTop: '0.25rem' }}>
                  Must be 3-48 chars: lowercase letters, digits, and internal hyphens only.
                </span>
              )}
            </div>
          </div>

          <div className="form-group">
            <label className="form-label" htmlFor="project-desc">
              Description (Optional)
            </label>
            <textarea
              id="project-desc"
              className="form-input"
              rows={3}
              placeholder="Primary microservice workspace for catalog and customer services."
              value={description}
              disabled={submitting}
              onChange={(e) => setDescription(e.target.value)}
            />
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
                  ? 'Save Changes'
                  : 'Create Project'}
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
