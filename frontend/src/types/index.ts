export interface User {
  id: number
  username: string
  email: string
  role: 'admin' | 'developer'
  created_at: string
}

export interface EnvVarItem {
  key: string
  value: string
  is_secret: boolean
}

export interface Project {
  id: number
  owner_id: number
  owner_username?: string | null
  name: string
  description?: string | null
  namespace: string
  service_count: number
  created_at: string
  updated_at: string
}

export interface ProjectDetail extends Project {
  services: Service[]
}

export interface Service {
  id: number
  project_id: number
  project_name?: string | null
  project_namespace?: string | null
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
  env_vars: EnvVarItem[]
  current_image?: string | null
  last_healthy_img?: string | null
  created_at: string
  updated_at: string
}

export interface Deployment {
  id: number
  service_id: number
  commit_sha: string
  commit_message?: string
  image_tag: string
  trigger_type: 'MANUAL_COMMIT' | 'GITHUB_PUSH' | 'REDEPLOY_PREVIOUS'
  status: 'QUEUED' | 'BUILDING' | 'LOADING' | 'DEPLOYING' | 'HEALTHY' | 'FAILED'
  start_time: string
  end_time?: string
  duration_sec?: number
  error_message?: string
}
