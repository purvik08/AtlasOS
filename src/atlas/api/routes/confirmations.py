"""On-screen high-risk confirmation and plugin consent routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from atlas.api.auth import require_admin_access, require_auth

router = APIRouter(prefix="/confirmations", tags=["confirmations"])


class ConsentDecisionRequest(BaseModel):
    reason: str = "Denied on screen"


def _get_runtime(request: Request) -> Any:
    runtime = getattr(request.app.state, "plugin_runtime", None) or getattr(
        request.app.state, "app_runtime", None
    )
    if runtime is None or not hasattr(runtime, "confirmations"):
        raise HTTPException(status_code=503, detail="Confirmation broker is not available")
    return runtime


@router.get("")
async def list_pending_confirmations(
    _auth: Any = Depends(require_auth),
    runtime: Any = Depends(_get_runtime),
) -> dict[str, Any]:
    """List pending high-risk AI confirmations and pending plugin permission prompts."""
    ai_pending = [c.to_dict() for c in runtime.confirmations.list_pending()]
    consent_pending = runtime.consent.list_pending()
    return {
        "confirmations": ai_pending,
        "plugin_consents": consent_pending,
        "count": len(ai_pending) + len(consent_pending),
    }


@router.post("/{confirmation_id}/approve")
async def approve_confirmation(
    confirmation_id: str,
    _admin: Any = Depends(require_admin_access),
    runtime: Any = Depends(_get_runtime),
) -> dict[str, Any]:
    """Approve a pending high-risk AI action (admin/kiosk only)."""
    try:
        decided = runtime.confirmations.approve(confirmation_id, actor="api_admin")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return decided.to_dict()


@router.post("/{confirmation_id}/deny")
async def deny_confirmation(
    confirmation_id: str,
    body: ConsentDecisionRequest | None = None,
    _admin: Any = Depends(require_admin_access),
    runtime: Any = Depends(_get_runtime),
) -> dict[str, Any]:
    """Deny a pending high-risk AI action (admin/kiosk only)."""
    try:
        decided = runtime.confirmations.deny(
            confirmation_id,
            actor="api_admin",
            reason=body.reason if body else "Denied on screen",
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return decided.to_dict()
