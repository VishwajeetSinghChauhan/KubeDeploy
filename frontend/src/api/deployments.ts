import {
  ClusterHealth,
  Deployment,
  DeploymentLogResponse,
  DeploymentStatus,
  PodStatus,
  Service,
  ServicePodLogs,
  ServiceRestartResponse,
  ServiceRuntime,
} from '../types'

export class ApiHttpError extends Error {
  status: number

  constructor(message: string, status: number) {
    super(message)
    this.name = 'ApiHttpError'
    this.status = status
  }
}

async function parseErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json()
    if (typeof body.detail === 'string') {
      return body.detail
    }
    if (Array.isArray(body.detail) && body.detail.length > 0) {
      return body.detail
        .map((err: { loc?: unknown[]; msg?: string }) => {
          const field = Array.isArray(err.loc) ? String(err.loc[err.loc.length - 1]) : 'field'
          return `${field}: ${err.msg || 'invalid value'}`
        })
        .join('; ')
    }
  } catch {
    // Ignore parse failures and fall back to status text
  }
  return `${fallback} (HTTP ${res.status})`
}

export async function requestJson<T>(url: string, token: string, init?: RequestInit, fallback = 'Request failed'): Promise<T> {
  const headers: Record<string, string> = {
    Authorization: `Bearer ${token}`,
    ...(init?.headers as Record<string, string> | undefined),
  }
  const res = await fetch(url, { ...init, headers })
  if (!res.ok) {
    throw new ApiHttpError(await parseErrorMessage(res, fallback), res.status)
  }
  return res.json()
}

export async function getClusterHealthApi(token: string): Promise<ClusterHealth> {
  return requestJson<ClusterHealth>('/api/v1/cluster/health', token, undefined, 'Failed to probe Kubernetes cluster')
}

export async function deployServiceApi(token: string, serviceId: number): Promise<Deployment> {
  return requestJson<Deployment>(
    `/api/v1/services/${serviceId}/deploy`,
    token,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    },
    'Failed to trigger service deployment'
  )
}

export async function deployProjectApi(token: string, projectId: number): Promise<Deployment[]> {
  return requestJson<Deployment[]>(
    `/api/v1/projects/${projectId}/deploy`,
    token,
    { method: 'POST' },
    'Failed to trigger project deployment'
  )
}

export async function rollbackServiceApi(
  token: string,
  serviceId: number,
  targetDeploymentId?: number
): Promise<Deployment> {
  const payload = targetDeploymentId !== undefined ? { target_deployment_id: targetDeploymentId } : {}
  return requestJson<Deployment>(
    `/api/v1/services/${serviceId}/rollback`,
    token,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    'Failed to trigger service rollback'
  )
}

export async function scaleServiceApi(token: string, serviceId: number, replicas: number): Promise<Service> {
  return requestJson<Service>(
    `/api/v1/services/${serviceId}/scale`,
    token,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ replicas }),
    },
    'Failed to scale service'
  )
}

export async function restartServiceApi(token: string, serviceId: number): Promise<ServiceRestartResponse> {
  return requestJson<ServiceRestartResponse>(
    `/api/v1/services/${serviceId}/restart`,
    token,
    { method: 'POST' },
    'Failed to restart service'
  )
}

export interface ListDeploymentsParams {
  projectId?: number
  serviceId?: number
  status?: DeploymentStatus
  limit?: number
  offset?: number
}

export async function listDeploymentsApi(
  token: string,
  params?: ListDeploymentsParams
): Promise<Deployment[]> {
  const search = new URLSearchParams()
  if (params?.projectId) search.set('project_id', String(params.projectId))
  if (params?.serviceId) search.set('service_id', String(params.serviceId))
  if (params?.status) search.set('status', params.status)
  if (params?.limit) search.set('limit', String(params.limit))
  if (params?.offset) search.set('offset', String(params.offset))
  const qs = search.toString()
  return requestJson<Deployment[]>(
    qs ? `/api/v1/deployments?${qs}` : '/api/v1/deployments',
    token,
    undefined,
    'Failed to fetch deployment history'
  )
}

export async function listServiceDeploymentsApi(
  token: string,
  serviceId: number,
  limit = 20
): Promise<Deployment[]> {
  return requestJson<Deployment[]>(
    `/api/v1/services/${serviceId}/deployments?limit=${limit}`,
    token,
    undefined,
    'Failed to fetch service deployments'
  )
}

export async function getDeploymentDetailApi(token: string, deploymentId: number): Promise<Deployment> {
  return requestJson<Deployment>(
    `/api/v1/deployments/${deploymentId}`,
    token,
    undefined,
    'Failed to fetch deployment details'
  )
}

export async function getDeploymentLogsApi(token: string, deploymentId: number): Promise<DeploymentLogResponse> {
  return requestJson<DeploymentLogResponse>(
    `/api/v1/deployments/${deploymentId}/logs`,
    token,
    undefined,
    'Failed to fetch deployment logs'
  )
}

export async function getServiceRuntimeApi(token: string, serviceId: number): Promise<ServiceRuntime> {
  return requestJson<ServiceRuntime>(
    `/api/v1/services/${serviceId}/runtime`,
    token,
    undefined,
    'Failed to inspect service runtime'
  )
}

export async function getServicePodsApi(token: string, serviceId: number): Promise<PodStatus[]> {
  return requestJson<PodStatus[]>(
    `/api/v1/services/${serviceId}/pods`,
    token,
    undefined,
    'Failed to list service pods'
  )
}

export async function getServicePodLogsApi(
  token: string,
  serviceId: number,
  podName?: string,
  tailLines = 200
): Promise<ServicePodLogs> {
  const search = new URLSearchParams()
  search.set('tail_lines', String(tailLines))
  if (podName) search.set('pod_name', podName)
  return requestJson<ServicePodLogs>(
    `/api/v1/services/${serviceId}/logs?${search.toString()}`,
    token,
    undefined,
    'Failed to fetch pod logs'
  )
}
