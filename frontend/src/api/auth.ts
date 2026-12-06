import { User } from '../types'

export interface TokenResponse {
  access_token: string
  token_type: string
  user: User
}

export interface RegisterPayload {
  username: string
  email: string
  password: string
}

export interface LoginPayload {
  username: string
  password: string
}

const API_BASE = '/api/v1/auth'

export async function registerApi(payload: RegisterPayload): Promise<User> {
  const res = await fetch(`${API_BASE}/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

  if (!res.ok) {
    const errorData = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }))
    throw new Error(errorData.detail || 'Registration failed')
  }

  return res.json()
}

export async function loginApi(payload: LoginPayload): Promise<TokenResponse> {
  const res = await fetch(`${API_BASE}/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })

  if (!res.ok) {
    const errorData = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }))
    throw new Error(errorData.detail || 'Invalid username or password')
  }

  return res.json()
}

export async function getMeApi(token: string): Promise<User> {
  const res = await fetch(`${API_BASE}/me`, {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })

  if (!res.ok) {
    throw new Error(`Authentication expired or invalid: HTTP ${res.status}`)
  }

  return res.json()
}

export interface SystemInfoResponse {
  cluster_name: string
  environment: string
  database_engine: string
  storage_path?: string | null
  public_registration_enabled?: boolean
  restricted_hosting_active?: boolean
}

export async function getSystemInfoApi(token: string): Promise<SystemInfoResponse> {
  const res = await fetch('/api/v1/system/info', {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })

  if (!res.ok) {
    throw new Error(`Failed to fetch system metadata: HTTP ${res.status}`)
  }

  return res.json()
}

export async function listUsersApi(token: string): Promise<User[]> {
  const res = await fetch(`${API_BASE}/users`, {
    headers: {
      Authorization: `Bearer ${token}`,
    },
  })

  if (!res.ok) {
    const errorData = await res.json().catch(() => ({ detail: `HTTP ${res.status}` }))
    throw new Error(errorData.detail || 'Failed to retrieve registered users')
  }

  return res.json()
}
