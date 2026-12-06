import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { DashboardView } from '../pages/DashboardView'
import { DeploymentsView } from '../pages/DeploymentsView'
import { ServicesView } from '../pages/ServicesView'
import { SettingsView } from '../pages/SettingsView'
import * as authApi from '../api/auth'
import * as deploymentsApi from '../api/deployments'
import * as projectsApi from '../api/projects'
import * as servicesApi from '../api/services'
import * as webhooksApi from '../api/webhooks'
import type { Deployment, Project, Service, WebhookDelivery } from '../types'

vi.mock('../api/auth')
vi.mock('../api/deployments')
vi.mock('../api/projects')
vi.mock('../api/services')
vi.mock('../api/webhooks')

const mockAuthContextValue = {
  user: {
    id: 1,
    username: 'admin1',
    email: 'admin1@example.com',
    role: 'admin' as const,
    created_at: '2026-12-01T00:00:00Z',
  },
  token: 'test-jwt-token',
  loading: false,
  isAuthenticated: true,
  isAdmin: true,
  login: vi.fn(),
  register: vi.fn(),
  logout: vi.fn(),
}

vi.mock('../context/AuthContext', () => ({
  useAuth: () => mockAuthContextValue,
}))

const deployedSha = '8cb77a6d65be45329da23b934c3b9ede8b7ce683'
const fullImage = 'devops-local/ecommerce-demo-billing-api:8cb77a6d-d14'

const sampleProject: Project = {
  id: 4,
  owner_id: 1,
  name: 'ecommerce-demo',
  namespace: 'proj-ecommerce-demo',
  service_count: 1,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
}

const sampleService: Service = {
  id: 10,
  project_id: 4,
  project_name: 'ecommerce-demo',
  project_namespace: 'proj-ecommerce-demo',
  name: 'billing-api',
  description: 'Generic invoice microservice',
  git_provider: 'github',
  git_repo_url: 'https://github.com/example/billing-api',
  git_branch: 'main',
  dockerfile_path: './Dockerfile',
  internal_port: 8000,
  target_port: 80,
  health_path: '/health',
  replicas: 1,
  env_vars: [],
  current_image: fullImage,
  last_healthy_img: fullImage,
  deployed_commit_sha: deployedSha,
  auto_deploy_enabled: true,
  auto_deploy_mode: 'ci_polling',
  poll_interval_sec: 120,
  ci_required: true,
  webhook_configured: false,
  last_ci_status: 'PASSED',
  last_ci_commit_sha: deployedSha,
  last_ci_checked_at: '2026-12-06T12:00:59Z',
  latest_remote_commit_sha: deployedSha,
  last_poll_at: '2026-12-06T12:04:42Z',
  last_poll_status: 'SKIPPED_DEPLOYED',
  last_poll_error: null,
  auto_rollback_enabled: true,
  last_failed_commit_sha: null,
  last_failed_at: null,
  created_at: '2026-12-06T00:00:00Z',
  updated_at: '2026-12-06T12:04:42Z',
}

const sampleDeployments: Deployment[] = [
  {
    id: 14,
    service_id: 10,
    service_name: 'billing-api',
    project_name: 'ecommerce-demo',
    project_namespace: 'proj-ecommerce-demo',
    commit_sha: deployedSha,
    image_tag: fullImage,
    trigger_type: 'CI_POLL',
    status: 'SUCCESS',
    current_stage: 'SUCCESS',
    has_rollback_snapshot: true,
    started_at: '2026-12-06T12:02:41Z',
    finished_at: '2026-12-06T12:03:24Z',
    duration_sec: 42,
    created_at: '2026-12-06T12:02:41Z',
  },
  {
    id: 12,
    service_id: 10,
    service_name: 'billing-api',
    project_name: 'ecommerce-demo',
    project_namespace: 'proj-ecommerce-demo',
    commit_sha: '3625071f704ca1f42df39506405930db30c89ffc',
    image_tag: 'devops-local/ecommerce-demo-billing-api:3625071f-d12',
    trigger_type: 'MANUAL',
    status: 'HEALTH_CHECK_FAILED',
    current_stage: 'VERIFYING',
    has_rollback_snapshot: false,
    started_at: '2026-12-06T11:56:31Z',
    finished_at: '2026-12-06T11:57:30Z',
    duration_sec: 59,
    created_at: '2026-12-06T11:56:31Z',
  },
]

const historicalDisabledDelivery: WebhookDelivery = {
  id: 5,
  service_id: 10,
  delivery_id: 'ci-sync-1765001234',
  event_type: 'ci_sync',
  commit_sha: deployedSha,
  ci_status: 'PASSED',
  signature_valid: true,
  outcome: 'DISABLED',
  detail: 'Auto-Deploy was disabled when manual CI sync ran.',
  deployment_id: null,
  received_at: '2026-12-06T10:00:00Z',
}

describe('Phase 7H UI Consistency, Table Readability, Application Access & Config Readiness', () => {
  beforeEach(() => {
    cleanup()
    vi.clearAllMocks()
    vi.mocked(projectsApi.listProjectsApi).mockResolvedValue([sampleProject])
    vi.mocked(servicesApi.listServicesApi).mockResolvedValue([sampleService])
    vi.mocked(servicesApi.getServiceDetailApi).mockResolvedValue(sampleService)
    vi.mocked(deploymentsApi.listDeploymentsApi).mockResolvedValue(sampleDeployments)
    vi.mocked(deploymentsApi.listServiceDeploymentsApi).mockResolvedValue(sampleDeployments)
    vi.mocked(deploymentsApi.getServiceRuntimeApi).mockResolvedValue({
      service_id: 10,
      namespace: 'proj-ecommerce-demo',
      cluster_reachable: true,
      deployed: true,
      runtime_status: 'RUNNING',
      desired_replicas: 1,
      ready_replicas: 1,
      available_replicas: 1,
      updated_replicas: 1,
      running_image: fullImage,
      pods: [
        {
          name: 'billing-api-12345-abcde',
          phase: 'Running',
          ready: true,
          restart_count: 0,
          image: fullImage,
        },
      ],
    })
    vi.mocked(webhooksApi.listServiceWebhookDeliveriesApi).mockResolvedValue([
      historicalDisabledDelivery,
    ])
    vi.mocked(webhooksApi.getServiceWebhookConfigApi).mockResolvedValue({
      service_id: 10,
      service_name: 'billing-api',
      git_repo_url: 'https://github.com/example/billing-api',
      git_branch: 'main',
      auto_deploy_enabled: true,
      auto_deploy_mode: 'ci_polling',
      poll_interval_sec: 120,
      effective_poll_interval_sec: 120,
      ci_required: true,
      auto_rollback_enabled: true,
      auto_rollback_ready: true,
      webhook_configured: false,
      webhook_endpoint: '/api/v1/webhooks/github/10',
      latest_remote_commit_sha: deployedSha,
      last_ci_status: 'PASSED',
      last_ci_commit_sha: deployedSha,
      last_ci_checked_at: '2026-12-06T12:00:59Z',
      deployed_commit_sha: deployedSha,
      last_failed_commit_sha: null,
      last_poll_at: '2026-12-06T12:04:42Z',
      last_poll_status: 'SKIPPED_DEPLOYED',
      ci_polling_active: true,
    })
    vi.mocked(authApi.listUsersApi).mockResolvedValue([mockAuthContextValue.user])
  })

  it('shows Up to Date consistently on Dashboard and clarifies historical failures and DISABLED receipts', async () => {
    render(
      <DashboardView
        backendHealthy={true}
        clusterHealth={{ cluster_name: 'devops-platform', connected: true, node_ready: true }}
        clusterName="devops-platform"
        refreshKey={0}
        onOpenNewProject={vi.fn()}
        onOpenAuthModal={vi.fn()}
        onNavigateTab={vi.fn()}
        onRefresh={vi.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByText('Up to Date')).toBeInTheDocument()
    })
    expect(screen.queryByText('Waiting for first check')).not.toBeInTheDocument()
    expect(screen.getByText('Historical Failures & Alerts')).toBeInTheDocument()
    expect(screen.getByText(/1 historical rollout/i)).toBeInTheDocument()
    expect(screen.getByText('Historical Webhook & Manual CI Sync Activity')).toBeInTheDocument()
    expect(screen.getByText('DISABLED')).toBeInTheDocument()
    expect(screen.getByText('MANUAL')).toBeInTheDocument()
    expect(screen.getByText('ecommerce-demo-billing-api:8cb77a6d-d14')).toHaveAttribute(
      'title',
      fullImage
    )
  })

  it('renders compact image tags with full tooltips in DeploymentsView', async () => {
    render(
      <DeploymentsView
        refreshKey={0}
        onOpenAuthModal={vi.fn()}
        onDataChanged={vi.fn()}
      />
    )

    const table = await waitFor(() => screen.getByRole('table'))
    const compactCode = within(table).getByText('ecommerce-demo-billing-api:8cb77a6d-d14')
    expect(compactCode).toHaveAttribute('title', fullImage)
  })

  it('renders Application Access details in Service Inspect without hardcoding service names', async () => {
    render(
      <ServicesView
        refreshKey={0}
        onOpenRegisterService={vi.fn()}
        onEditService={vi.fn()}
        onOpenAuthModal={vi.fn()}
        onDataChanged={vi.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByText('Up to Date')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }))

    await waitFor(() => {
      expect(screen.getByText('Application Access')).toBeInTheDocument()
    })
    expect(screen.getByText('billing-api.proj-ecommerce-demo.svc.cluster.local:80')).toBeInTheDocument()
    expect(
      screen.getByText('kubectl -n proj-ecommerce-demo port-forward svc/billing-api 8080:80 --address 127.0.0.1')
    ).toBeInTheDocument()
    expect(screen.queryByText(/8080:8000/)).not.toBeInTheDocument()
    expect(screen.getByText(/works only while the kubectl port-forward session remains active/i)).toBeInTheDocument()
    expect(screen.getByText(/only if Swagger\/OpenAPI is enabled by the application/i)).toBeInTheDocument()
  })

  it('renders config-driven infrastructure details in SettingsView without hardcoded Windows paths', async () => {
    render(
      <SettingsView
        clusterHealth={{
          cluster_name: 'eks-prod-cluster',
          connected: true,
          node_ready: true,
          node_name: 'ip-10-0-1-15',
          kubernetes_version: 'v1.31.0',
        }}
        clusterName="eks-prod-cluster"
        environment="production"
        storagePath="/var/lib/kubedeploy/builds"
        databaseEngine="PostgreSQL 16 (rds.internal)"
      />
    )

    await waitFor(() => {
      expect(screen.getByText('eks-prod-cluster')).toBeInTheDocument()
    })
    expect(screen.getByText('/var/lib/kubedeploy/builds')).toBeInTheDocument()
    expect(screen.getByText('PostgreSQL 16 (rds.internal)')).toBeInTheDocument()
    expect(screen.queryByText(/DockerData/i)).not.toBeInTheDocument()
  })
})
