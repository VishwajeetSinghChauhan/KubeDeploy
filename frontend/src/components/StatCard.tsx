import type { FC } from 'react'

interface StatCardProps {
  title: string
  value: number | string
  caption?: string
  statusColor?: 'normal' | 'healthy' | 'warning' | 'danger'
  loading?: boolean
}

export const StatCard: FC<StatCardProps> = ({
  title,
  value,
  caption,
  statusColor = 'normal',
  loading = false,
}) => {
  const getBadgeStyle = () => {
    switch (statusColor) {
      case 'healthy':
        return 'badge-healthy'
      case 'warning':
        return 'badge-warning'
      case 'danger':
        return 'badge-danger'
      default:
        return 'badge-info'
    }
  }

  return (
    <div className="stat-card">
      <div className="stat-header">
        <span className="stat-title">{title}</span>
        {statusColor !== 'normal' && (
          <span className={`badge ${getBadgeStyle()}`}>
            <span className="badge-dot" />
            Live
          </span>
        )}
      </div>

      <div className="stat-value">
        {loading ? <span style={{ color: '#6b7280' }}>—</span> : value}
      </div>

      {caption && <div className="stat-caption">{caption}</div>}
    </div>
  )
}
