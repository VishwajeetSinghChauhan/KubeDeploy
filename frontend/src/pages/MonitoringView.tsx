import { useEffect, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listServicesApi } from '../api/services'
import { getServiceRuntimeApi } from '../api/deployments'
import { EmptyState } from '../components/EmptyState'
import { ClusterHealth, Service, ServiceRuntime } from '../types'

interface MonitoringViewProps {
  clusterHealth: ClusterHealth | null
  clusterName: string
  refreshKey: number
  onOpenAuthModal: () => void
  onRefresh: () => void
}

export const MonitoringView: FC<MonitoringViewProps> = ({
  clusterHealth,
  clusterName,
  refreshKey,
  onOpenAuthModal,
  onRefresh,
}) => {
  const { token, isAuthenticated } = useAuth()
  const [services, setServices] = useState<Service[]>([])
  const [runtimes, setRuntimes] = useState<Record<number, ServiceRuntime>>({})
  const [loading, setLoading] = useState<boolean>(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setServices([])
      setRuntimes({})
      return
    }
    let cancelled = false
    setLoading(true)
    setError(null)
    listServicesApi(token)
      .then(async (svcs) => {
        if (cancelled) return
        setServices(svcs)
        const pairs = await Promise.all(
          svcs.map(async (svc) => {
            try {
              const rt = await getServiceRuntimeApi(token, svc.id)
              return [svc.id, rt] as const
            } catch {
              return [svc.id, undefined] as const
            }
          })
        )
        if (!cancelled) {
          const map: Record<number, ServiceRuntime> = {}
          for (const [id, rt] of pairs) {
            if (rt) map[id] = rt
          }
          setRuntimes(map)
          setLoading(false)
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : 'Failed to inspect service telemetry')
          setLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, refreshKey])

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Cluster Runtime &amp; Telemetry
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live Kubernetes pod readiness across your services. Time-series Prometheus &amp; Grafana metrics arrive in Day 7.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.5rem' }}>
          <button type="button" className="btn btn-secondary" onClick={onRefresh}>
            Refresh Live State
          </button>
          <button
            type="button"
            className="btn btn-secondary"
            disabled
            title="Prometheus & Grafana deployment scheduled for Day 7"
          >
            Open Grafana (Day 7)
          </button>
        </div>
      </div>

      {!isAuthenticated ? (
        <div className="card">
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in to inspect live Kubernetes node status and microservice pod readiness."
            actionLabel="Sign In / Register"
            onAction={onOpenAuthModal}
          />
        </div>
      ) : (
        <>
          {error && (
            <div style={{ padding: '0.75rem', color: '#f87171', marginBottom: '1rem' }}>
              {error}
            </div>
          )}

          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Kubernetes Cluster &amp; Pod Readiness</h2>
                <p className="card-subtitle">
                  Cluster <code>{clusterHealth?.cluster_name || clusterName}</code> •{' '}
                  {clusterHealth?.connected
                    ? `API Connected (${clusterHealth.kubernetes_version || 'K8s'})`
                    : 'API Unreachable'}
                </p>
              </div>
            </div>

            {loading ? (
              <div style={{ padding: '1.5rem', color: '#9ca3af', fontSize: '0.85rem' }}>
                Querying live Kubernetes runtime across services...
              </div>
            ) : services.length === 0 ? (
              <EmptyState
                icon="📊"
                title="No registered services to inspect"
                description="Register and deploy a microservice to observe its live pod readiness and restart counts."
              />
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Service</th>
                      <th>Namespace</th>
                      <th>Runtime Status</th>
                      <th>Ready Replicas</th>
                      <th>Total Pod Restarts</th>
                      <th>Running Image</th>
                    </tr>
                  </thead>
                  <tbody>
                    {services.map((svc) => {
                      const rt = runtimes[svc.id]
                      const restarts = (rt?.pods || []).reduce((acc, p) => acc + p.restart_count, 0)
                      return (
                        <tr key={svc.id}>
                          <td style={{ fontWeight: 600 }}>{svc.name}</td>
                          <td><code>{svc.project_namespace || '—'}</code></td>
                          <td>
                            {rt?.runtime_status === 'RUNNING' ? (
                              <span className="badge badge-healthy">RUNNING</span>
                            ) : rt?.runtime_status === 'DEGRADED' ? (
                              <span className="badge badge-warning">DEGRADED</span>
                            ) : rt?.runtime_status === 'CLUSTER_UNREACHABLE' ? (
                              <span className="badge badge-danger">UNREACHABLE</span>
                            ) : (
                              <span className="badge badge-info">{rt?.runtime_status || 'NOT DEPLOYED'}</span>
                            )}
                          </td>
                          <td>{rt ? `${rt.ready_replicas} / ${rt.desired_replicas}` : '—'}</td>
                          <td>{restarts}</td>
                          <td style={{ maxWidth: '250px', wordBreak: 'break-all' }}>
                            <code>{rt?.running_image || 'None'}</code>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <EmptyState
              icon="📊"
              title="Prometheus & Grafana Telemetry Scheduled for Day 7"
              description="Time-series CPU/memory charts and Alertmanager rules will be deployed in Day 7 after core platform verification."
            />
          </div>
        </>
      )}
    </div>
  )
}
