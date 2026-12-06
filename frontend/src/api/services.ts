import { DatabaseMode, EnvVarItem, Service } from '../types'

export interface CreateServicePayload {
  name: string
  description?: string | null
  git_provider: string
  git_repo_url: string
  git_branch: string
  dockerfile_path: string
  internal_port: number
  target_port: number
  health_path: string
  replicas: number
  database_mode?: DatabaseMode
  db_storage_size?: string
  env_vars: EnvVarItem[]
}

export interface UpdateServicePayload {
  description?: string | null
  git_provider?: string
  git_repo_url?: string
  git_branch?: string
  dockerfile_path?: string
  internal_port?: number
  target_port?: number
  health_path?: string
  replicas?: number
  database_mode?: DatabaseMode
  db_storage_size?: string
  env_vars?: EnvVarItem[]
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
    // Ignore parse failures
  }
  return `${fallback} (HTTP ${res.status})`
}

export async function listServicesApi(token: string, projectId?: number): Promise<Service[]> {
  const url = projectId ? `/api/v1/services?project_id=${projectId}` : '/api/v1/services'
  const res = await fetch(url, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to fetch microservices'))
  }
  return res.json()
}

export async function createServiceApi(
  token: string,
  projectId: number,
  payload: CreateServicePayload
): Promise<Service> {
  const res = await fetch(`/api/v1/projects/${projectId}/services`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to register microservice'))
  }
  return res.json()
}

export async function getServiceDetailApi(token: string, serviceId: number): Promise<Service> {
  const res = await fetch(`/api/v1/services/${serviceId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to load microservice details'))
  }
  return res.json()
}

export async function updateServiceApi(
  token: string,
  serviceId: number,
  payload: UpdateServicePayload
): Promise<Service> {
  const res = await fetch(`/api/v1/services/${serviceId}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to update microservice'))
  }
  return res.json()
}

export async function deleteServiceApi(token: string, serviceId: number): Promise<void> {
  const res = await fetch(`/api/v1/services/${serviceId}`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to delete microservice'))
  }
}
