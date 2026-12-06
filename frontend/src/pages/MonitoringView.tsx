import { useEffect, useState, type FC } from 'react'
import { useAuth } from '../context/AuthContext'
import { listServicesApi } from '../api/services'
import { getServiceRuntimeApi } from '../api/deployments'
import { getMonitoringOverviewApi } from '../api/monitoring'
import { EmptyState } from '../components/EmptyState'
import { CompactCodeCell } from '../components/CompactCodeCell'
import { ClusterHealth, MonitoringOverview, Service, ServiceRuntime } from '../types'
import {
  formatCpuMillicores,
  formatErrorRatePct,
  formatLatencyMs,
  formatMemoryMib,
  formatRequestRate,
  formatTimestamp,
  getAlertStateBadgeClass,
  getScrapeTargetBadge,
} from '../utils/deploymentStatus'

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
  const [overview, setOverview] = useState<MonitoringOverview | null>(null)
  const [loading, setLoading] = useState<boolean>(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setServices([])
      setRuntimes({})
      setOverview(null)
      return
    }
    let cancelled = false
    setLoading(true)
    setError(null)
    Promise.all([
      listServicesApi(token),
      getMonitoringOverviewApi(token).catch(() => null),
    ])
      .then(async ([svcs, monOverview]) => {
        if (cancelled) return
        setServices(svcs)
        setOverview(monOverview)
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

  const telemetryByServiceId = new Map(
    (overview?.services || []).map((item) => [item.service_id, item])
  )
  const firingCount = (overview?.alerts || []).filter(
    (a) => a.state.toLowerCase() === 'firing'
  ).length
  const grafanaHref = overview?.grafana_dashboard_url || overview?.grafana_url || 'http://127.0.0.1:3000'

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.75rem', flexWrap: 'wrap', gap: '0.75rem' }}>
        <div>
          <h1 style={{ fontSize: '1.5rem', fontWeight: 700, color: '#f9fafb', letterSpacing: '-0.02em' }}>
            Cluster Runtime &amp; Telemetry
          </h1>
          <p style={{ fontSize: '0.8125rem', color: '#9ca3af', marginTop: '0.2rem' }}>
            Live Kubernetes pod readiness paired with bounded Prometheus &amp; kube-state-metrics telemetry.
          </p>
        </div>

        <div style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <button type="button" className="btn btn-secondary" onClick={onRefresh}>
            Refresh Telemetry
          </button>
          <a
            href={grafanaHref}
            target="_blank"
            rel="noopener noreferrer"
            className="btn btn-primary"
            title="Opens Grafana dashboard configured by backend GRAFANA_URL (use port-forward in local cluster mode)"
          >
            Open Grafana
          </a>
        </div>
      </div>

      {!isAuthenticated ? (
        <div className="card">
          <EmptyState
            icon="🔒"
            title="Authentication Required"
            description="Sign in to inspect live Kubernetes node status, Prometheus metrics, and active alerts."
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

          {overview && !overview.prometheus_connected && overview.error && (
            <div
              className="card"
              style={{
                borderColor: '#b45309',
                backgroundColor: 'rgba(180, 83, 9, 0.12)',
                marginBottom: '1rem',
              }}
            >
              <div style={{ fontSize: '0.85rem', color: '#fcd34d', fontWeight: 600 }}>
                Prometheus Port-Forward / Endpoint Offline
              </div>
              <div style={{ fontSize: '0.8rem', color: '#e5e7eb', marginTop: '0.25rem' }}>
                {overview.error}
              </div>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af', marginTop: '0.35rem' }}>
                Cluster port-forward: <code>kubectl -n monitoring port-forward svc/prometheus 9090:9090</code>
              </div>
            </div>
          )}

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
              gap: '1rem',
              marginBottom: '1.25rem',
            }}
          >
            <div className="card" style={{ marginBottom: 0 }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Prometheus Connection</div>
              <div style={{ marginTop: '0.4rem' }}>
                <span className={overview?.prometheus_connected ? 'badge badge-healthy' : 'badge badge-warning'}>
                  {overview?.prometheus_connected ? 'CONNECTED' : 'OFFLINE'}
                </span>
              </div>
              <div style={{ fontSize: '0.72rem', color: '#6b7280', marginTop: '0.45rem' }}>
                Checked: {formatTimestamp(overview?.checked_at)}
              </div>
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Scrape Targets UP</div>
              <div style={{ fontSize: '1.35rem', fontWeight: 700, color: '#f9fafb', marginTop: '0.25rem' }}>
                {overview?.prometheus_connected ? `${overview.targets_up} / ${overview.targets_total}` : '—'}
              </div>
              <div style={{ fontSize: '0.72rem', color: '#6b7280', marginTop: '0.25rem' }}>
                Allowlisted PromQL read-only
              </div>
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Firing Workload Alerts</div>
              <div style={{ fontSize: '1.35rem', fontWeight: 700, color: firingCount > 0 ? '#f87171' : '#34d399', marginTop: '0.25rem' }}>
                {overview?.prometheus_connected ? firingCount : '—'}
              </div>
              <div style={{ fontSize: '0.72rem', color: '#6b7280', marginTop: '0.25rem' }}>
                Rules evaluated via Prometheus
              </div>
            </div>

            <div className="card" style={{ marginBottom: 0 }}>
              <div style={{ fontSize: '0.75rem', color: '#9ca3af' }}>Cluster Control Plane</div>
              <div style={{ fontSize: '0.95rem', fontWeight: 600, color: '#f9fafb', marginTop: '0.35rem' }}>
                {clusterHealth?.cluster_name || clusterName}
              </div>
              <div style={{ fontSize: '0.72rem', color: '#6b7280', marginTop: '0.25rem' }}>
                {clusterHealth?.connected
                  ? `API Connected (${clusterHealth.kubernetes_version || 'K8s'})`
                  : 'API Unreachable'}
              </div>
            </div>
          </div>

          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Microservice Runtime &amp; Resource Telemetry</h2>
                <p className="card-subtitle">
                  Kubernetes API readiness combined with Prometheus CPU, memory, and restart counters
                </p>
              </div>
            </div>

            {loading ? (
              <div style={{ padding: '1.5rem', color: '#9ca3af', fontSize: '0.85rem' }}>
                Querying live Kubernetes runtime and Prometheus metrics...
              </div>
            ) : services.length === 0 ? (
              <EmptyState
                icon="📊"
                title="No registered services to inspect"
                description="Register and deploy a microservice to observe its live pod readiness, CPU/memory usage, and restarts."
              />
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Service</th>
                      <th>Namespace</th>
                      <th>Runtime Status</th>
                      <th>Replicas</th>
                      <th>CPU</th>
                      <th>Memory</th>
                      <th>Restarts</th>
                      <th>App Scrape</th>
                      <th>Req Rate</th>
                      <th>5xx Error %</th>
                      <th>p95 Latency</th>
                      <th>Running Image</th>
                    </tr>
                  </thead>
                  <tbody>
                    {services.map((svc) => {
                      const rt = runtimes[svc.id]
                      const tel = telemetryByServiceId.get(svc.id)
                      const restarts =
                        tel && overview?.prometheus_connected
                          ? tel.pod_restarts
                          : (rt?.pods || []).reduce((acc, p) => acc + p.restart_count, 0)
                      const readyRep = rt ? rt.ready_replicas : tel?.ready_replicas
                      const desiredRep = rt ? rt.desired_replicas : tel?.desired_replicas
                      const scrapeBadge = getScrapeTargetBadge(tel?.app_metrics_up)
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
                          <td>
                            {readyRep !== null && readyRep !== undefined && desiredRep !== null && desiredRep !== undefined
                              ? `${readyRep} / ${desiredRep}`
                              : '—'}
                          </td>
                          <td>{formatCpuMillicores(tel?.cpu_millicores)}</td>
                          <td>{formatMemoryMib(tel?.memory_mib)}</td>
                          <td>{restarts}</td>
                          <td>
                            <span className={scrapeBadge.cls}>{scrapeBadge.label}</span>
                          </td>
                          <td>{formatRequestRate(tel?.request_rate_rps)}</td>
                          <td>{formatErrorRatePct(tel?.error_rate_5xx_pct)}</td>
                          <td>{formatLatencyMs(tel?.p95_latency_ms)}</td>
                          <td>
                            <CompactCodeCell
                              value={rt?.running_image}
                              emptyText="None"
                              isImage={true}
                              maxWidth="270px"
                              copyLabel="running image"
                            />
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
            <div className="card-header">
              <div>
                <h2 className="card-title">Monitoring Stack Footprint (<code>monitoring</code> namespace)</h2>
                <p className="card-subtitle">
                  Live Prometheus, kube-state-metrics, and Grafana container usage within ResourceQuota
                </p>
              </div>
            </div>
            {!overview?.prometheus_connected ? (
              <div style={{ color: '#9ca3af', fontSize: '0.82rem' }}>
                Monitoring pod CPU and memory counters appear here when Prometheus is reachable.
              </div>
            ) : (overview.monitoring_pods || []).length === 0 ? (
              <div style={{ color: '#9ca3af', fontSize: '0.82rem' }}>
                No monitoring pods reported yet.
              </div>
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Pod</th>
                      <th>Ready</th>
                      <th>CPU</th>
                      <th>Working Set Memory</th>
                      <th>Restarts</th>
                    </tr>
                  </thead>
                  <tbody>
                    {overview.monitoring_pods.map((pod) => (
                      <tr key={pod.name}>
                        <td><code>{pod.name}</code></td>
                        <td>
                          <span className={pod.ready ? 'badge badge-healthy' : 'badge badge-warning'}>
                            {pod.ready ? 'READY' : 'NOT READY'}
                          </span>
                        </td>
                        <td>{formatCpuMillicores(pod.cpu_millicores)}</td>
                        <td>{formatMemoryMib(pod.memory_mib)}</td>
                        <td>{pod.restarts}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          <div className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">Prometheus Alert Rules Status</h2>
                <p className="card-subtitle">
                  Evaluated workload rules (PodNotReady, HighPodRestarts, ControlPlaneDown)
                </p>
              </div>
            </div>
            {!overview?.prometheus_connected ? (
              <div style={{ color: '#9ca3af', fontSize: '0.82rem' }}>
                Connect Prometheus port-forward (<code>127.0.0.1:9090</code>) to view active alert states.
              </div>
            ) : overview.alerts.length === 0 ? (
              <div style={{ color: '#34d399', fontSize: '0.85rem', fontWeight: 500 }}>
                All alert rules healthy — zero firing or pending alerts.
              </div>
            ) : (
              <div className="table-container">
                <table>
                  <thead>
                    <tr>
                      <th>Alert</th>
                      <th>Severity</th>
                      <th>State</th>
                      <th>Namespace / Pod</th>
                      <th>Summary</th>
                    </tr>
                  </thead>
                  <tbody>
                    {overview.alerts.map((alert, idx) => (
                      <tr key={`${alert.name}-${idx}`}>
                        <td style={{ fontWeight: 600 }}>{alert.name}</td>
                        <td><code>{alert.severity}</code></td>
                        <td>
                          <span className={getAlertStateBadgeClass(alert.state)}>
                            {alert.state.toUpperCase()}
                          </span>
                        </td>
                        <td>
                          <code>{alert.namespace || '—'}{alert.pod ? `/${alert.pod}` : ''}</code>
                        </td>
                        <td>{alert.summary}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  )
}
