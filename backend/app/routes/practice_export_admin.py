# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Who may export the practice: its owner or one of its admins."""

from fastapi import Depends, Request

from ..api_errors import ForbiddenError
from ..auth.service import (
    TenantContext,
    get_current_user,
    get_tenant_context,
    require_admin_hardware_key,
)
from ..models import User
from .users import _is_practice_admin


def require_practice_export_admin(
    request: Request,
    user: User = Depends(get_current_user),
    ctx: TenantContext = Depends(get_tenant_context),
) -> User:
    """FastAPI dependency: the caller, if they own their practice or are its admin.

    A platform admin also needs the hardware-key session
    ``require_admin_hardware_key`` asks of them.
    """
    # Read at call time, so a test that patches app.db.get_db_session reaches it.
    from ..db import get_db_session
    from ..db.platform_models import PracticeRow

    practice = get_db_session().get(PracticeRow, ctx.practice_id) if ctx.practice_id else None
    if practice is None or not _is_practice_admin(practice, user):
        raise ForbiddenError(
            "Only the practice owner or a practice admin can export the practice",
            code="NOT_PRACTICE_ADMIN",
        )
    if user.is_admin:
        require_admin_hardware_key(request, user)
    return user
