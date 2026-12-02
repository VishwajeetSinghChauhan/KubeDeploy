import { Project, ProjectDetail } from '../types'

export interface CreateProjectPayload {
  name: string
  description?: string | null
}

export interface UpdateProjectPayload {
  description?: string | null
}

const API_BASE = '/api/v1/projects'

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
    // Ignore JSON parsing failure and fall back to status text
  }
  return `${fallback} (HTTP ${res.status})`
}

export async function listProjectsApi(token: string): Promise<Project[]> {
  const res = await fetch(API_BASE, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to fetch projects'))
  }
  return res.json()
}

export async function createProjectApi(token: string, payload: CreateProjectPayload): Promise<Project> {
  const res = await fetch(API_BASE, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to create project'))
  }
  return res.json()
}

export async function getProjectDetailApi(token: string, projectId: number): Promise<ProjectDetail> {
  const res = await fetch(`${API_BASE}/${projectId}`, {
    headers: { Authorization: `Bearer ${token}` },
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to load project details'))
  }
  return res.json()
}

export async function updateProjectApi(
  token: string,
  projectId: number,
  payload: UpdateProjectPayload
): Promise<Project> {
  const res = await fetch(`${API_BASE}/${projectId}`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify(payload),
  })
  if (!res.ok) {
    throw new Error(await parseErrorMessage(res, 'Failed to update project'))
  }
  return res.json()
}
