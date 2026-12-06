import { requestJson } from './deployments'
import {
  AutoDeployMode,
  CISyncResponse,
  WebhookConfig,
  WebhookDelivery,
  WebhookSecretGenerateResponse,
} from '../types'

export interface UpdateWebhookConfigPayload {
  auto_deploy_enabled?: boolean
  ci_required?: boolean
  auto_deploy_mode?: AutoDeployMode
  poll_interval_sec?: number
  auto_rollback_enabled?: boolean
}

export async function getServiceWebhookConfigApi(
  token: string,
  serviceId: number
): Promise<WebhookConfig> {
  return requestJson<WebhookConfig>(
    `/api/v1/services/${serviceId}/webhook`,
    token,
    undefined,
    'Failed to load webhook CI/CD configuration'
  )
}

export async function updateServiceWebhookConfigApi(
  token: string,
  serviceId: number,
  payload: UpdateWebhookConfigPayload
): Promise<WebhookConfig> {
  return requestJson<WebhookConfig>(
    `/api/v1/services/${serviceId}/webhook`,
    token,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    'Failed to update webhook CI/CD configuration'
  )
}

export async function generateServiceWebhookSecretApi(
  token: string,
  serviceId: number
): Promise<WebhookSecretGenerateResponse> {
  return requestJson<WebhookSecretGenerateResponse>(
    `/api/v1/services/${serviceId}/webhook/secret`,
    token,
    { method: 'POST' },
    'Failed to generate webhook secret'
  )
}

export async function revokeServiceWebhookSecretApi(
  token: string,
  serviceId: number
): Promise<WebhookConfig> {
  return requestJson<WebhookConfig>(
    `/api/v1/services/${serviceId}/webhook/secret`,
    token,
    { method: 'DELETE' },
    'Failed to revoke webhook secret'
  )
}

export async function listServiceWebhookDeliveriesApi(
  token: string,
  serviceId: number,
  limit = 25,
  offset = 0
): Promise<WebhookDelivery[]> {
  return requestJson<WebhookDelivery[]>(
    `/api/v1/services/${serviceId}/webhook/deliveries?limit=${limit}&offset=${offset}`,
    token,
    undefined,
    'Failed to fetch webhook delivery history'
  )
}

export async function syncServiceCiApi(
  token: string,
  serviceId: number
): Promise<CISyncResponse> {
  return requestJson<CISyncResponse>(
    `/api/v1/services/${serviceId}/webhook/sync-ci`,
    token,
    { method: 'POST' },
    'Failed to synchronize GitHub CI status'
  )
}
