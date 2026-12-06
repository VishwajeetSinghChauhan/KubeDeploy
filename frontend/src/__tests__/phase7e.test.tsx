import { beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ServiceFormModal } from '../components/ServiceFormModal'
import { ServicesView } from '../pages/ServicesView'
import * as servicesApi from '../api/services'
import * as projectsApi from '../api/projects'
import * as deploymentsApi from '../api/deployments'
import * as webhooksApi from '../api/webhooks'
import type { Project, Service } from '../types'

vi.mock('../api/services')
vi.mock('../api/projects')
vi.mock('../api/deployments')
vi.mock('../api/webhooks')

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

const managedService: Service = {
  id: 21,
  project_id: 4,
  project_name: 'ecommerce-demo',
  project_namespace: 'proj-ecommerce-demo',
  name: 'ledger-api',
  description: 'Generic transactional service',
  git_provider: 'github',
  git_repo_url: 'https://github.com/example/ledger-api',
  git_branch: 'main',
  dockerfile_path: './Dockerfile',
  internal_port: 8000,
  target_port: 80,
  health_path: '/health',
  replicas: 1,
  database_mode: 'managed_postgres',
  db_storage_size: '1Gi',
  db_name: 'ledger_api_db',
  db_status: 'READY',
  db_last_error: null,
  db_provisioned_at: '2026-12-06T06:00:00Z',
  env_vars: [{ key: 'DATABASE_URL', value: '********', is_secret: true }],
  current_image: 'devops-local/ecommerce-demo-ledger-api:abc12345-d1',
  last_healthy_img: 'devops-local/ecommerce-demo-ledger-api:abc12345-d1',
  auto_deploy_enabled: false,
  auto_deploy_mode: 'ci_polling',
  poll_interval_sec: 120,
  ci_required: true,
  webhook_configured: false,
  auto_rollback_enabled: false,
  created_at: '2026-12-06T00:00:00Z',
  updated_at: '2026-12-06T06:00:00Z',
}

describe('Phase 7E-2 Generic Optional PostgreSQL Provisioning UI', () => {
  beforeEach(() => {
    cleanup()
    vi.clearAllMocks()
    vi.mocked(projectsApi.listProjectsApi).mockResolvedValue(mockProjects)
    vi.mocked(servicesApi.listServicesApi).mockResolvedValue([managedService])
    vi.mocked(servicesApi.getServiceDetailApi).mockResolvedValue(managedService)
    vi.mocked(deploymentsApi.getServiceRuntimeApi).mockResolvedValue({
      service_id: 21,
      namespace: 'proj-ecommerce-demo',
      cluster_reachable: true,
      deployed: true,
      runtime_status: 'RUNNING',
      desired_replicas: 1,
      ready_replicas: 1,
      available_replicas: 1,
      updated_replicas: 1,
      running_image: 'devops-local/ecommerce-demo-ledger-api:abc12345-d1',
      pods: [],
    })
    vi.mocked(deploymentsApi.listServiceDeploymentsApi).mockResolvedValue([])
    vi.mocked(webhooksApi.getServiceWebhookConfigApi).mockResolvedValue({
      service_id: 21,
      service_name: 'ledger-api',
      git_repo_url: 'https://github.com/example/ledger-api',
      git_branch: 'main',
      auto_deploy_enabled: false,
      auto_deploy_mode: 'ci_polling',
      poll_interval_sec: 120,
      effective_poll_interval_sec: 120,
      ci_required: true,
      auto_rollback_enabled: false,
      auto_rollback_ready: true,
      webhook_configured: false,
      webhook_endpoint: '/api/v1/webhooks/github/21',
      ci_polling_active: false,
    })
    vi.mocked(webhooksApi.listServiceWebhookDeliveriesApi).mockResolvedValue([])
  })

  it('allows selecting managed_postgres with storage size and blocks conflicting manual DATABASE_URL', async () => {
    vi.mocked(servicesApi.createServiceApi).mockResolvedValue(managedService)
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

    fireEvent.change(screen.getByLabelText(/Service Name/i), { target: { value: 'ledger-api' } })
    fireEvent.change(screen.getByLabelText(/Git Repository URL/i), {
      target: { value: 'https://github.com/example/ledger-api' },
    })

    const modeSelect = screen.getByLabelText(/PostgreSQL Database Mode/i) as HTMLSelectElement
    expect(modeSelect.value).toBe('none')

    fireEvent.change(modeSelect, { target: { value: 'managed_postgres' } })
    const storageSelect = screen.getByLabelText(/PVC Storage Size/i) as HTMLSelectElement
    expect(storageSelect.value).toBe('512Mi')
    fireEvent.change(storageSelect, { target: { value: '1Gi' } })

    // Manual DATABASE_URL in managed_postgres mode is rejected cleanly on client submit
    fireEvent.click(screen.getByRole('button', { name: '+ Add Variable' }))
    const envContainer = screen.getByText(/Environment Variables/i).closest('.form-group') as HTMLElement
    fireEvent.change(within(envContainer).getByPlaceholderText('KEY_NAME'), {
      target: { value: 'DATABASE_URL' },
    })
    fireEvent.change(within(envContainer).getByPlaceholderText('Value'), {
      target: { value: 'postgresql://manual:pw@host:5432/db' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Register Microservice' }))
    expect(screen.getByRole('alert')).toHaveTextContent(/DATABASE_URL is automatically provisioned/i)
    expect(servicesApi.createServiceApi).not.toHaveBeenCalled()

    // Removing conflicting DATABASE_URL allows managed_postgres registration cleanly
    fireEvent.click(within(envContainer).getByTitle('Remove variable'))
    fireEvent.click(screen.getByRole('button', { name: 'Register Microservice' }))
    await waitFor(() => {
      expect(servicesApi.createServiceApi).toHaveBeenCalledWith(
        'test-jwt-token',
        4,
        expect.objectContaining({
          name: 'ledger-api',
          database_mode: 'managed_postgres',
          db_storage_size: '1Gi',
          env_vars: [],
        })
      )
    })
  })

  it('locks mode and storage for provisioned databases and displays DB status and error diagnostics', async () => {
    render(
      <ServiceFormModal
        isOpen={true}
        onClose={vi.fn()}
        onSuccess={vi.fn()}
        projects={mockProjects}
        editingService={{
          ...managedService,
          db_last_error: 'Previous transient quota warning',
        }}
      />
    )

    expect(screen.getByLabelText(/PostgreSQL Database Mode/i)).toBeDisabled()
    expect(screen.getByLabelText(/PVC Storage Size/i)).toBeDisabled()
    expect(screen.getByTitle('Managed DATABASE_URL is protected')).toBeDisabled()
    expect(screen.getByText(/Previous transient quota warning/i)).toBeInTheDocument()

    cleanup()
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
      expect(screen.getByText('Managed DB (1Gi)')).toBeInTheDocument()
    })

    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }))
    await waitFor(() => {
      expect(screen.getByText('PostgreSQL Provisioning')).toBeInTheDocument()
      expect(screen.getByText('ledger_api_db')).toBeInTheDocument()
    })
  })
})
