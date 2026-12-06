import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ServiceCiCdPanel } from '../components/ServiceCiCdPanel'
import { DeploymentMonitorPanel } from '../components/DeploymentMonitorPanel'
import { DeploymentsView } from '../pages/DeploymentsView'
import { ServiceFormModal } from '../components/ServiceFormModal'
import { DashboardView } from '../pages/DashboardView'
import * as webhooksApi from '../api/webhooks'
import * as deploymentsApi from '../api/deployments'
import * as projectsApi from '../api/projects'
import * as servicesApi from '../api/services'
import type { Deployment, Project, Service, WebhookConfig } from '../types'
import { deriveServiceAutomationState, getValidRollbackTargets } from '../utils/deploymentStatus'

vi.mock('../api/webhooks')
vi.mock('../api/deployments')
vi.mock('../api/projects')
vi.mock('../api/services')

const mockAuthContextValue = {
  user: {
    id: 5,
    username: 'developer1',
    email: 'dev1@example.com',
    role: 'developer' as const,
    created_at: '2026-12-01T00:00:00Z',
  },
  token: 'test-jwt-token',
  loading: false,
  isAuthenticated: true,
  isAdmin: false,
  login: vi.fn(),
  register: vi.fn(),
  logout: vi.fn(),
}

vi.mock('../context/AuthContext', () => ({
  useAuth: () => mockAuthContextValue,
}))

const baseService: Service = {
  id: 5,
  project_id: 4,
  project_name: 'ecommerce-demo',
  project_namespace: 'proj-ecommerce-demo',
  name: 'user-service',
  description: 'Auth & user API',
  git_provider: 'github',
  git_repo_url: 'https://github.com/VishwajeetSinghChauhan/user-service-demo',
  git_branch: 'main',
  dockerfile_path: './Dockerfile',
  internal_port: 8000,
  target_port: 80,
  health_path: '/health',
  replicas: 1,
  env_vars: [],
  current_image: 'devops-local/ecommerce-demo-user-service:4f4bbd6d-d8',
  last_healthy_img: 'devops-local/ecommerce-demo-user-service:4f4bbd6d-d8',
  auto_deploy_enabled: false,
  auto_deploy_mode: 'ci_polling',
  poll_interval_sec: 120,
  ci_required: true,
  webhook_configured: false,
  auto_rollback_enabled: false,
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-06T00:00:00Z',
}

const baseConfig: WebhookConfig = {
  service_id: 5,
  service_name: 'user-service',
  git_repo_url: 'https://github.com/VishwajeetSinghChauhan/user-service-demo',
  git_branch: 'main',
  auto_deploy_enabled: false,
  auto_deploy_mode: 'ci_polling',
  poll_interval_sec: 120,
  effective_poll_interval_sec: 150,
  ci_required: true,
  auto_rollback_enabled: false,
  auto_rollback_ready: true,
  webhook_configured: false,
  webhook_endpoint: '/api/v1/webhooks/github/5',
  latest_remote_commit_sha: null,
  last_ci_status: 'PASSED',
  last_ci_commit_sha: '87f2306eaab1e5e755cbeef373c2f0d26db9bb23',
  last_ci_checked_at: '2026-12-03T04:14:33Z',
  deployed_commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
  last_failed_commit_sha: null,
  last_poll_at: null,
  last_poll_status: null,
  last_poll_error: null,
  ci_polling_active: false,
}

describe('Phase 7D Automation Controls, Commit Provenance, Deployment Lineage & Onboarding', () => {
  beforeEach(() => {
    cleanup()
    vi.clearAllMocks()
    vi.mocked(webhooksApi.listServiceWebhookDeliveriesApi).mockResolvedValue([])
  })

  it('distinguishes all automation states accurately and flags stale CI commits', () => {
    expect(deriveServiceAutomationState(baseConfig).label).toBe('Manual Only')

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: true,
        auto_deploy_mode: 'ci_polling',
        last_poll_at: null,
      }).label
    ).toBe('Waiting for first check')

    const upToDate = deriveServiceAutomationState({
      ...baseConfig,
      auto_deploy_enabled: true,
      auto_deploy_mode: 'ci_polling',
      latest_remote_commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
      last_ci_commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
      last_ci_status: 'PASSED',
      deployed_commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
      last_poll_at: '2026-12-06T05:00:00Z',
      last_poll_status: 'SKIPPED_DEPLOYED',
    })
    expect(upToDate.label).toBe('Up to Date')
    expect(upToDate.isRemoteCiVerified).toBe(true)
    expect(upToDate.hasStaleCi).toBe(false)

    // Stale CI commit must NOT mark new remote commit as verified!
    const staleCi = deriveServiceAutomationState({
      ...baseConfig,
      auto_deploy_enabled: true,
      latest_remote_commit_sha: '9999999999999999999999999999999999999999',
      last_ci_commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
      last_ci_status: 'PASSED',
      last_poll_at: '2026-12-06T05:01:00Z',
      last_poll_status: 'PENDING_CI',
    })
    expect(staleCi.label).toBe('CI Pending')
    expect(staleCi.isRemoteCiVerified).toBe(false)
    expect(staleCi.hasStaleCi).toBe(true)

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: true,
        last_poll_status: 'CI_FAILED',
      }).label
    ).toBe('CI Failed')

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: true,
        last_poll_status: 'RATE_LIMITED',
      }).label
    ).toBe('Rate Limited')

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: true,
        last_poll_status: 'ERROR',
      }).label
    ).toBe('Network Error')

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: true,
        latest_remote_commit_sha: 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef',
        last_failed_commit_sha: 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeef',
        last_poll_status: 'SKIPPED_FAILED',
      }).label
    ).toBe('Blocked Failed Commit')

    expect(
      deriveServiceAutomationState({
        ...baseConfig,
        auto_deploy_enabled: false,
        last_poll_status: 'DISABLED',
      }).label
    ).toBe('Automation Disabled')

    expect(
      deriveServiceAutomationState(baseConfig, {
        id: 12,
        service_id: 5,
        trigger_type: 'CI_POLL',
        status: 'QUEUED',
        current_stage: 'QUEUED',
        started_at: '2026-12-06T05:02:00Z',
        created_at: '2026-12-06T05:02:00Z',
      }).label
    ).toBe('Deployment Queued')

    expect(
      deriveServiceAutomationState(baseConfig, {
        id: 12,
        service_id: 5,
        trigger_type: 'CI_POLL',
        status: 'BUILDING',
        current_stage: 'BUILDING',
        started_at: '2026-12-06T05:02:00Z',
        created_at: '2026-12-06T05:02:00Z',
      }).label
    ).toBe('Deployment Running')
  })

  it('renders polling mode without webhook warnings, shows requested vs effective intervals, and saves config explicitly', async () => {
    vi.mocked(webhooksApi.getServiceWebhookConfigApi).mockResolvedValue({
      ...baseConfig,
      poll_interval_sec: 30,
      effective_poll_interval_sec: 160,
      latest_remote_commit_sha: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
      last_failed_commit_sha: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
    })
    vi.mocked(webhooksApi.updateServiceWebhookConfigApi).mockResolvedValue({
      ...baseConfig,
      auto_deploy_enabled: true,
      auto_deploy_mode: 'both',
      poll_interval_sec: 60,
      effective_poll_interval_sec: 160,
      auto_rollback_enabled: true,
    })

    const onUpdated = vi.fn()
    render(
      <ServiceCiCdPanel
        token="tok"
        service={baseService}
        hasActiveDeployment={false}
        onDeploymentQueued={vi.fn()}
        onUpdated={onUpdated}
      />
    )

    await waitFor(() => {
      expect(screen.getByText(/Effective: 160s \(Requested: 30s\)/i)).toBeInTheDocument()
    })

    // CI Polling mode does NOT show "Not Configured" warning
    expect(screen.getByText('Not Required (CI Polling)')).toBeInTheDocument()
    expect(screen.queryByText('Not Configured')).not.toBeInTheDocument()
    expect(screen.getByText('Manual Only')).toBeInTheDocument()
    expect(screen.getByText('Stale CI')).toBeInTheDocument()
    expect(screen.getByText(/Failed Commit:/i)).toBeInTheDocument()

    // Explicit mode change, auto-deploy, auto-rollback & interval save
    fireEvent.click(screen.getByLabelText(/Auto-Deploy Enabled/i))
    fireEvent.change(screen.getByLabelText(/Automation Mode/i), { target: { value: 'both' } })
    fireEvent.change(screen.getByLabelText(/Requested Polling Interval/i), { target: { value: '60' } })
    fireEvent.click(screen.getByLabelText(/Automatic Rollback ON\/OFF/i))

    fireEvent.click(screen.getByRole('button', { name: 'Save Configuration' }))

    await waitFor(() => {
      expect(webhooksApi.updateServiceWebhookConfigApi).toHaveBeenCalledWith('tok', 5, {
        auto_deploy_enabled: true,
        auto_deploy_mode: 'both',
        poll_interval_sec: 60,
        ci_required: true,
        auto_rollback_enabled: true,
      })
    })
    expect(screen.getByRole('status')).toHaveTextContent(/Saved automation configuration/i)
    expect(onUpdated).toHaveBeenCalled()
  })

  it('never alters automation mode when generating webhook secret and surfaces API save errors cleanly', async () => {
    vi.mocked(webhooksApi.getServiceWebhookConfigApi).mockResolvedValue({
      ...baseConfig,
      auto_deploy_enabled: true,
      auto_deploy_mode: 'ci_polling',
      last_poll_at: null,
    })
    vi.mocked(webhooksApi.generateServiceWebhookSecretApi).mockResolvedValue({
      service_id: 5,
      webhook_endpoint: '/api/v1/webhooks/github/5',
      webhook_secret: 'generated_one_time_secret_token_value',
      note: 'Store securely.',
    })
    vi.mocked(webhooksApi.updateServiceWebhookConfigApi).mockRejectedValue(
      new Error('Permission denied for tenant service')
    )

    render(
      <ServiceCiCdPanel
        token="tok"
        service={{ ...baseService, auto_deploy_enabled: true }}
        hasActiveDeployment={false}
        onDeploymentQueued={vi.fn()}
        onUpdated={vi.fn()}
      />
    )

    await waitFor(() => {
      expect(screen.getByText('Waiting for first check')).toBeInTheDocument()
    })

    // Generate secret -> mode stays ci_polling and one-time secret appears
    fireEvent.click(screen.getByRole('button', { name: 'Generate Webhook Secret' }))
    await waitFor(() => {
      expect(screen.getByText(/generated_one_time_secret_token_value/)).toBeInTheDocument()
    })
    expect((screen.getByLabelText(/Automation Mode/i) as HTMLSelectElement).value).toBe('ci_polling')

    // Save fails -> error banner displayed
    fireEvent.click(screen.getByLabelText(/Automatic Rollback ON\/OFF/i))
    fireEvent.click(screen.getByRole('button', { name: 'Save Configuration' }))
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Permission denied for tenant service')
    })
  })

  it('renders CI_POLL and AUTO_ROLLBACK lineage, preserves failed status, links recovery deployments, and gates rollback without snapshots', async () => {
    const failedDeploy: Deployment = {
      id: 10,
      service_id: 5,
      service_name: 'user-service',
      project_name: 'ecommerce-demo',
      project_namespace: 'proj-ecommerce-demo',
      commit_sha: 'badbadbad1111111111111111111111111111111',
      commit_message: 'broken health probe',
      image_tag: 'devops-local/ecommerce-demo-user-service:badbadba-d10',
      trigger_type: 'CI_POLL',
      status: 'HEALTH_CHECK_FAILED',
      current_stage: 'VERIFYING',
      has_rollback_snapshot: false,
      error_summary: 'Readiness probe failed',
      started_at: '2026-12-06T06:00:00Z',
      finished_at: '2026-12-06T06:01:00Z',
      duration_sec: 60,
      created_at: '2026-12-06T06:00:00Z',
    }
    const autoRollbackSuccess: Deployment = {
      id: 11,
      service_id: 5,
      service_name: 'user-service',
      project_name: 'ecommerce-demo',
      project_namespace: 'proj-ecommerce-demo',
      commit_sha: '4f4bbd6d4f2bd2cc87d4dafca13ccf9bd1752579',
      commit_message: 'Auto-rollback after failed deployment #10',
      image_tag: 'devops-local/ecommerce-demo-user-service:4f4bbd6d-d8',
      trigger_type: 'AUTO_ROLLBACK',
      status: 'SUCCESS',
      current_stage: 'SUCCESS',
      rollback_of_deployment_id: 10,
      has_rollback_snapshot: true,
      started_at: '2026-12-06T06:01:05Z',
      finished_at: '2026-12-06T06:01:35Z',
      duration_sec: 30,
      created_at: '2026-12-06T06:01:05Z',
    }
    const legacyDeploy: Deployment = {
      id: 7,
      service_id: 6,
      service_name: 'product-service',
      project_name: 'ecommerce-demo',
      project_namespace: 'proj-ecommerce-demo',
      commit_sha: '810a5440e6e2ee4bd4f70e17212b4a71b7ed83b9',
      image_tag: 'devops-local/ecommerce-demo-product-service:810a5440-d7',
      trigger_type: 'MANUAL',
      status: 'SUCCESS',
      current_stage: 'SUCCESS',
      has_rollback_snapshot: false,
      started_at: '2026-12-05T06:00:00Z',
      finished_at: '2026-12-05T06:01:00Z',
      duration_sec: 60,
      created_at: '2026-12-05T06:00:00Z',
    }

    expect(getValidRollbackTargets([failedDeploy, legacyDeploy]).length).toBe(0)
    expect(getValidRollbackTargets([autoRollbackSuccess, legacyDeploy]).map((d) => d.id)).toEqual([11])

    vi.mocked(projectsApi.listProjectsApi).mockResolvedValue([
      {
        id: 4,
        owner_id: 5,
        name: 'ecommerce-demo',
        namespace: 'proj-ecommerce-demo',
        service_count: 2,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ])
    vi.mocked(deploymentsApi.listDeploymentsApi).mockResolvedValue([
      autoRollbackSuccess,
      failedDeploy,
      legacyDeploy,
    ])
    vi.mocked(deploymentsApi.getDeploymentDetailApi).mockImplementation(async (_t, id) =>
      id === 10 ? failedDeploy : autoRollbackSuccess
    )
    vi.mocked(deploymentsApi.getDeploymentLogsApi).mockResolvedValue({
      deployment_id: 11,
      status: 'SUCCESS',
      current_stage: 'SUCCESS',
      log_content: 'Verified rollback rollout',
      truncated: false,
    })

    render(
      <DeploymentsView
        refreshKey={1}
        onOpenAuthModal={vi.fn()}
        onDataChanged={vi.fn()}
      />
    )

    const historyTable = await waitFor(() => screen.getByRole('table'))
    expect(within(historyTable).getByText('AUTO_ROLLBACK')).toBeInTheDocument()
    expect(within(historyTable).getByText('CI_POLL')).toBeInTheDocument()

    // Failed row preserves HEALTH_CHECK_FAILED and links to #11; #11 links back to #10
    expect(within(historyTable).getByText('HEALTH_CHECK_FAILED')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Recovered by #11 (SUCCESS)' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Recovery for #10' })).toBeInTheDocument()
    // Legacy #7 has No Snapshot instead of claiming Rollback is available
    expect(screen.getByText('No Snapshot')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Rollback' })).toHaveLength(1)

    // Clicking Recovery for #10 opens #10 detail monitor
    fireEvent.click(screen.getByRole('button', { name: 'Recovery for #10' }))
    await waitFor(() => {
      expect(screen.getByText('Deployment #10')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Inspect Recovery #11' })).toBeInTheDocument()
    })

    // Also render DashboardView to check automated count and CI polling badge
    vi.mocked(servicesApi.listServicesApi).mockResolvedValue([baseService])
    render(
      <DashboardView
        backendHealthy={true}
        clusterHealth={{ cluster_name: 'devops-platform', connected: true, node_ready: true }}
        clusterName="devops-platform"
        refreshKey={1}
        onOpenNewProject={vi.fn()}
        onOpenAuthModal={vi.fn()}
        onNavigateTab={vi.fn()}
        onRefresh={vi.fn()}
      />
    )
    await waitFor(() => {
      expect(screen.getByText('Not Required (CI Polling)')).toBeInTheDocument()
    })
  })

  it('renders pipeline progress and distinguishes recovery failure cleanly in DeploymentMonitorPanel', async () => {
    const failedRecovery: Deployment = {
      id: 15,
      service_id: 5,
      trigger_type: 'AUTO_ROLLBACK',
      status: 'DEPLOY_FAILED',
      current_stage: 'DEPLOYING',
      rollback_of_deployment_id: 14,
      error_summary: 'Kind image missing for previous release',
      started_at: '2026-12-06T06:05:00Z',
      created_at: '2026-12-06T06:05:00Z',
    }
    vi.mocked(deploymentsApi.getDeploymentDetailApi).mockResolvedValue(failedRecovery)
    vi.mocked(deploymentsApi.getDeploymentLogsApi).mockResolvedValue({
      deployment_id: 15,
      status: 'DEPLOY_FAILED',
      current_stage: 'DEPLOYING',
      log_content: 'ERROR [DEPLOY_FAILED]: Kind image missing',
      truncated: false,
    })

    render(<DeploymentMonitorPanel token="tok" deploymentId={15} initialDeployment={failedRecovery} />)
    await waitFor(() => {
      expect(
        screen.getByText(/QUEUED → CLONING → BUILDING → LOADING_IMAGE → DEPLOYING → VERIFYING → DEPLOY_FAILED/)
      ).toBeInTheDocument()
    })
    expect(screen.getByText('Recovery Failed (#14)')).toBeInTheDocument()
    expect(screen.getByText(/Kind image missing for previous release/)).toBeInTheDocument()
  })

  it('validates custom GitHub repository onboarding and preserves User & Product presets without hardcoding extra services', async () => {
    const mockProjects: Project[] = [
      {
        id: 4,
        owner_id: 5,
        name: 'ecommerce-demo',
        namespace: 'proj-ecommerce-demo',
        service_count: 2,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ]
    vi.mocked(servicesApi.createServiceApi).mockResolvedValue({
      ...baseService,
      id: 99,
      name: 'billing-worker',
      git_repo_url: 'https://github.com/example/billing-worker',
    })

    const onSuccess = vi.fn()
    const onClose = vi.fn()
    render(
      <ServiceFormModal
        isOpen={true}
        onClose={onClose}
        onSuccess={onSuccess}
        projects={mockProjects}
        defaultProjectId={4}
      />
    )

    // Preserves User Service and Product Service presets cleanly without hardcoded third service
    expect(screen.getByRole('button', { name: 'User Service' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Product Service' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Custom' })).toBeInTheDocument()
    expect(screen.queryByText(/notification-service/i)).not.toBeInTheDocument()

    // Invalid URL rejected with helpful validation error
    fireEvent.change(screen.getByLabelText(/Service Name/i), { target: { value: 'billing-worker' } })
    fireEvent.change(screen.getByLabelText(/Git Repository URL/i), { target: { value: 'http://gitlab.com/bad/repo' } })
    fireEvent.click(screen.getByRole('button', { name: 'Register Microservice' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/valid HTTPS GitHub repository/i)
    expect(servicesApi.createServiceApi).not.toHaveBeenCalled()

    // Valid generic custom GitHub service submits cleanly
    fireEvent.change(screen.getByLabelText(/Git Repository URL/i), {
      target: { value: 'https://github.com/example/billing-worker' },
    })
    fireEvent.change(screen.getByLabelText(/Branch/i), { target: { value: 'release' } })
    fireEvent.change(screen.getByLabelText(/Dockerfile Path/i), { target: { value: './docker/Dockerfile' } })
    fireEvent.change(screen.getByLabelText(/App Port/i), { target: { value: '8080' } })
    fireEvent.change(screen.getByLabelText(/Service Port/i), { target: { value: '80' } })
    fireEvent.change(screen.getByLabelText(/Health Path/i), { target: { value: '/healthz' } })
    fireEvent.change(screen.getByLabelText(/Replicas/i), { target: { value: '2' } })
    fireEvent.click(screen.getByRole('button', { name: '+ Add Variable' }))
    const envContainer = screen.getByText(/Environment Variables/i).closest('.form-group') as HTMLElement
    fireEvent.change(within(envContainer).getByPlaceholderText('KEY_NAME'), { target: { value: 'LOG_LEVEL' } })
    fireEvent.change(within(envContainer).getByPlaceholderText('Value'), { target: { value: 'info' } })

    fireEvent.click(screen.getByRole('button', { name: 'Register Microservice' }))
    await waitFor(() => {
      expect(servicesApi.createServiceApi).toHaveBeenCalledWith('test-jwt-token', 4, {
        name: 'billing-worker',
        description: null,
        git_provider: 'github',
        git_repo_url: 'https://github.com/example/billing-worker',
        git_branch: 'release',
        dockerfile_path: './docker/Dockerfile',
        internal_port: 8080,
        target_port: 80,
        health_path: '/healthz',
        replicas: 2,
        database_mode: 'none',
        env_vars: [{ key: 'LOG_LEVEL', value: 'info', is_secret: false }],
      })
    })
    expect(onSuccess).toHaveBeenCalled()
    expect(onClose).toHaveBeenCalled()
  })
})
