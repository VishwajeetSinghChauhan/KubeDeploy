from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.api.services import _get_service_with_access
from app.core.dependencies import get_current_user, require_trusted_deploy_user
from app.core.encryption import EncryptionConfigError
from app.database import get_db
from app.models.user import User
from app.models.webhook_delivery import WebhookDelivery
from app.schemas.webhook import (
    CISyncResponse,
    WebhookConfigResponse,
    WebhookConfigUpdate,
    WebhookDeliveryResponse,
    WebhookIngestResponse,
    WebhookSecretGenerateResponse,
)
from app.services import webhook_service

router = APIRouter(tags=["Webhooks & CI/CD"])


@router.post(
    "/webhooks/github/{service_id}",
    response_model=WebhookIngestResponse,
    summary="Receive Signed GitHub Push Webhook for Microservice",
)
async def receive_github_webhook(
    service_id: int,
    request: Request,
    response: Response,
    x_github_event: Optional[str] = Header(default=None),
    x_github_delivery: Optional[str] = Header(default=None),
    x_hub_signature_256: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> WebhookIngestResponse:
    """Authenticates X-Hub-Signature-256 over raw body, verifies CI, and triggers exact-SHA CD."""
    raw_body = await webhook_service.read_bounded_request_body(request)
    http_status, result = webhook_service.process_github_webhook(
        db=db,
        service_id=service_id,
        raw_body=raw_body,
        event_header=x_github_event,
        delivery_header=x_github_delivery,
        signature_header=x_hub_signature_256,
    )
    response.status_code = http_status
    return result


@router.get(
    "/services/{service_id}/webhook",
    response_model=WebhookConfigResponse,
    summary="Get Service Webhook & CI/CD Configuration",
)
def get_service_webhook_config(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> WebhookConfigResponse:
    """Returns sanitized webhook/CI automation status (never returns encrypted or plaintext secret)."""
    service = _get_service_with_access(db, service_id, current_user)
    return webhook_service.build_webhook_config_response(service, db=db)


@router.patch(
    "/services/{service_id}/webhook",
    response_model=WebhookConfigResponse,
    summary="Update CI/CD Automation Mode, Polling, Rollback, and Auto-Deploy Configuration",
)
def update_service_webhook_config(
    service_id: int,
    payload: WebhookConfigUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> WebhookConfigResponse:
    service = _get_service_with_access(db, service_id, current_user)
    next_auto = (
        payload.auto_deploy_enabled
        if payload.auto_deploy_enabled is not None
        else service.auto_deploy_enabled
    )
    next_ci_req = (
        payload.ci_required if payload.ci_required is not None else service.ci_required
    )
    if next_auto and not next_ci_req:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Mandatory GitHub CI verification cannot be disabled while automatic deployment is enabled.",
        )

    if payload.auto_deploy_enabled is not None:
        service.auto_deploy_enabled = payload.auto_deploy_enabled
    if payload.ci_required is not None:
        service.ci_required = payload.ci_required
    if payload.auto_deploy_mode is not None:
        service.auto_deploy_mode = payload.auto_deploy_mode.value
    if payload.poll_interval_sec is not None:
        service.poll_interval_sec = payload.poll_interval_sec
    if payload.auto_rollback_enabled is not None:
        service.auto_rollback_enabled = payload.auto_rollback_enabled
    db.commit()
    db.refresh(service)
    return webhook_service.build_webhook_config_response(service, db=db)


@router.post(
    "/services/{service_id}/webhook/secret",
    response_model=WebhookSecretGenerateResponse,
    summary="Generate or Rotate Per-Service Webhook Secret",
)
def generate_service_webhook_secret(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> WebhookSecretGenerateResponse:
    """Generates a strong per-service webhook secret, stores Fernet ciphertext, and returns plaintext once."""
    service = _get_service_with_access(db, service_id, current_user)
    try:
        plaintext_secret = webhook_service.generate_and_store_webhook_secret(db, service)
    except EncryptionConfigError as exc:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    return WebhookSecretGenerateResponse(
        service_id=service.id,
        webhook_endpoint=f"/api/v1/webhooks/github/{service.id}",
        webhook_secret=plaintext_secret,
    )


@router.delete(
    "/services/{service_id}/webhook/secret",
    response_model=WebhookConfigResponse,
    summary="Revoke Service Webhook Secret & Disable Auto-Deploy",
)
def revoke_service_webhook_secret(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> WebhookConfigResponse:
    service = _get_service_with_access(db, service_id, current_user)
    updated = webhook_service.revoke_webhook_secret(db, service)
    return webhook_service.build_webhook_config_response(updated, db=db)


@router.get(
    "/services/{service_id}/webhook/deliveries",
    response_model=list[WebhookDeliveryResponse],
    summary="List Recent Webhook Delivery & CI Sync Diagnostics",
)
def list_service_webhook_deliveries(
    service_id: int,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[WebhookDeliveryResponse]:
    service = _get_service_with_access(db, service_id, current_user)
    rows = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.service_id == service.id)
        .order_by(WebhookDelivery.received_at.desc(), WebhookDelivery.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return [WebhookDeliveryResponse.model_validate(r) for r in rows]


@router.post(
    "/services/{service_id}/webhook/sync-ci",
    response_model=CISyncResponse,
    summary="Verify Latest GitHub Actions CI & Trigger Qualifying CD (Tunnel-Free)",
)
def sync_service_ci(
    service_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_trusted_deploy_user),
) -> CISyncResponse:
    service = _get_service_with_access(db, service_id, current_user)
    return webhook_service.sync_service_ci_and_deploy(
        db=db,
        service=service,
        triggered_by_user_id=current_user.id,
    )
