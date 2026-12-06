import { useState, type FC } from 'react'
import { formatCompactImageRef } from '../utils/deploymentStatus'

interface CompactCodeCellProps {
  value?: string | null
  emptyText?: string
  isImage?: boolean
  maxWidth?: string
  copyLabel?: string
}

export const CompactCodeCell: FC<CompactCodeCellProps> = ({
  value,
  emptyText = '—',
  isImage = false,
  maxWidth = '260px',
  copyLabel = 'value',
}) => {
  const [copied, setCopied] = useState(false)

  if (!value || !value.trim()) {
    return <span>{emptyText}</span>
  }

  const fullValue = value.trim()
  const displayValue = isImage ? formatCompactImageRef(fullValue) : fullValue

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(fullValue)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      // Clipboard may be restricted in non-HTTPS contexts; full value stays visible in title tooltip.
    }
  }

  return (
    <div className="compact-code-row" style={{ maxWidth }}>
      <code className="compact-code-text" title={fullValue}>
        {displayValue}
      </code>
      <button
        type="button"
        className="copy-mini-btn"
        onClick={handleCopy}
        title={`Copy full ${copyLabel}: ${fullValue}`}
        aria-label={`Copy full ${copyLabel}`}
      >
        {copied ? '✓' : 'Copy'}
      </button>
    </div>
  )
}
