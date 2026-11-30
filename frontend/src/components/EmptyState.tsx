import type { FC } from 'react'

interface EmptyStateProps {
  icon?: string
  title: string
  description: string
  actionLabel?: string
  onAction?: () => void
  disabledAction?: boolean
  disabledTooltip?: string
}

export const EmptyState: FC<EmptyStateProps> = ({
  icon = '📋',
  title,
  description,
  actionLabel,
  onAction,
  disabledAction = false,
  disabledTooltip,
}) => {
  return (
    <div className="empty-state">
      <div className="empty-icon">{icon}</div>
      <h3 className="empty-title">{title}</h3>
      <p className="empty-description">{description}</p>
      {actionLabel && (
        <button
          type="button"
          className="btn btn-secondary"
          onClick={onAction}
          disabled={disabledAction}
          title={disabledTooltip}
        >
          {actionLabel}
        </button>
      )}
    </div>
  )
}
