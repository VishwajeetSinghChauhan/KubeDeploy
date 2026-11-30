import { useState, type FC } from 'react'

interface CreateProjectModalProps {
  isOpen: boolean
  onClose: () => void
}

export const CreateProjectModal: FC<CreateProjectModalProps> = ({ isOpen, onClose }) => {
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')

  if (!isOpen) return null

  const namespacePreview = name.trim()
    ? `proj-${name.toLowerCase().replace(/[^a-z0-9-]/g, '')}`
    : 'proj-...'

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-content" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">Create New Project</h2>
          <button
            type="button"
            onClick={onClose}
            style={{
              background: 'transparent',
              border: 'none',
              color: '#9ca3af',
              fontSize: '1.25rem',
              cursor: 'pointer'
            }}
          >
            ×
          </button>
        </div>

        <form onSubmit={(e) => e.preventDefault()}>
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
              onChange={(e) => setName(e.target.value)}
            />
            <div className="form-hint">
              Target Kubernetes Namespace: <code>{namespacePreview}</code>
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
              onChange={(e) => setDescription(e.target.value)}
            />
          </div>

          <div
            style={{
              padding: '0.75rem',
              backgroundColor: 'rgba(30, 58, 138, 0.25)',
              border: '1px solid rgba(59, 130, 246, 0.3)',
              borderRadius: '6px',
              fontSize: '0.75rem',
              color: '#93c5fd',
              marginBottom: '1rem'
            }}
          >
            ℹ️ Backend project persistence &amp; automated namespace provisioning API will be activated in Day 2.
          </div>

          <div className="modal-actions">
            <button type="button" className="btn btn-secondary" onClick={onClose}>
              Cancel
            </button>
            <button
              type="submit"
              className="btn btn-primary"
              disabled
              title="Backend Project Creation API scheduled for Day 2 implementation"
            >
              Create Project (Day 2 API)
            </button>
          </div>
        </form>
      </div>
    </div>
  )
}
