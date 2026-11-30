export interface User {
  id: number
  username: string
  email: string
  role: 'admin' | 'developer'
  created_at: string
}

export interface Project {
  id: number
  name: string
  namespace: string
  created_at: string
}

export interface Service {
  id: number
  project_id: number
  name: string
  git_repo_url: string
  git_branch: string
  internal_port: number
  target_port: number
  health_path: string
  replicas: number
  active_image?: string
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
