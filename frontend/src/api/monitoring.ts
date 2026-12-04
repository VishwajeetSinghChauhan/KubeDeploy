import { MonitoringOverview } from '../types'
import { requestJson } from './deployments'

export function getMonitoringOverviewApi(token: string): Promise<MonitoringOverview> {
  return requestJson<MonitoringOverview>('/api/v1/monitoring/overview', token)
}
