# ====== Code Summary ======
# The self-introspection route — GET /auth/whoami reports the CALLING token's own access (its coarse
# capabilities + collection scope + usage profile) so a client, an MCP agent especially, can discover
# what it may do without probing endpoints and collecting 403s. It authenticates like every route but requires NO
# specific capability (even a search-only key must be able to ask "what am I"). A NULL-permissions or
# auth-disabled principal reports full, unscoped access.

# ====== Third-Party Library Imports ======
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError

# ====== Internal Project Imports ======
from ...context import CONTEXT
from ...libs.auth import CANONICAL_CAPABILITIES, AuthPrincipal, KeyProfiles
from ...libs.auth.permissions import KeyPermissions
from ...utils.error_handling import auto_handle_errors
from .models import WhoAmI

router = APIRouter(prefix="/auth", tags=["auth"])


async def authenticate(request: Request) -> AuthPrincipal:
    """Resolve the calling principal through the app's shared authenticator (wired at startup)."""
    return await CONTEXT.authenticator.authenticate(request)


@router.get("/whoami", response_model=WhoAmI)
@auto_handle_errors
async def whoami(principal: AuthPrincipal = Depends(authenticate)) -> WhoAmI:
    """
    Report the calling token's capabilities and collection scope — what it is allowed to do.

    Returns:
        WhoAmI: The resolved access (full/unscoped for a root or auth-off principal, else the key's
        parsed capabilities + collection scope).
    """
    # 1. Root / auth-off: full, unscoped access — every capability, every collection.
    if principal.is_full_access or principal.key is None:
        return WhoAmI(
            authenticated=True,
            root=True,
            capabilities=[capability.value for capability in CANONICAL_CAPABILITIES],
            collections=["*"],
        )
    # 2. A scoped key: report exactly the (normalized) capabilities + collections it was granted, and
    #    its profile — the stored label, else the preset its capability set matches. A malformed
    #    (corrupt/legacy) permissions blob must DEGRADE like the authz gate — a clean 403 "grants
    #    nothing", never a 500 from an unhandled ValidationError.
    try:
        permissions = KeyPermissions.model_validate(principal.key.permissions)
    except ValidationError:
        raise HTTPException(status_code=403, detail="API key has malformed permissions.")
    return WhoAmI(
        authenticated=True,
        root=False,
        capabilities=[capability.value for capability in permissions.capabilities],
        collections=list(permissions.collections),
        profile=permissions.profile or KeyProfiles.match(permissions.capabilities),
    )


__all__ = ["router"]
