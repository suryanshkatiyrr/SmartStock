import re
import uuid
from functools import wraps

from flask import abort, has_request_context, jsonify, request, session
from flask_login import current_user

from app.models import (
    AuditLog,
    Category,
    Customer,
    Organization,
    OrganizationMember,
    Product,
    Purchase,
    Sale,
    SaleReturn,
    StockMovement,
    StoreSetting,
    User,
    db,
)

VALID_ROLES = ("owner", "manager", "cashier", "accountant", "staff")

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "owner": {"*"},
    "manager": {
        "dashboard.view",
        "inventory.view",
        "inventory.write",
        "inventory.delete",
        "pos.sell",
        "invoices.view",
        "invoices.return",
        "customers.view",
        "customers.write",
        "customers.delete",
        "suppliers.view",
        "suppliers.write",
        "suppliers.delete",
        "purchases.view",
        "purchases.write",
        "purchases.return",
        "expenses.view",
        "expenses.write",
        "expenses.delete",
        "reports.view",
        "reports.export",
        "ai.view",
        "ai.review",
        "assistant.use",
    },
    "cashier": {
        "dashboard.view",
        "inventory.view",
        "pos.sell",
        "invoices.view",
        "invoices.return",
        "customers.view",
        "customers.write",
        "assistant.use",
    },
    "accountant": {
        "dashboard.view",
        "inventory.view",
        "invoices.view",
        "customers.view",
        "customers.write",
        "suppliers.view",
        "suppliers.write",
        "purchases.view",
        "expenses.view",
        "expenses.write",
        "reports.view",
        "reports.export",
        "ai.view",
        "assistant.use",
    },
    "staff": {
        "dashboard.view",
        "inventory.view",
        "inventory.write",
        "purchases.view",
        "purchases.write",
        "suppliers.view",
        "ai.view",
        "ai.review",
        "assistant.use",
    },
}

_BACKFILL_MODELS = (
    StoreSetting,
    Category,
    Product,
    Customer,
    Sale,
    Purchase,
    SaleReturn,
    StockMovement,
    AuditLog,
)


def _slugify(value: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (value or "store").lower()).strip("-") or "store"
    return f"{base[:48]}-{uuid.uuid4().hex[:8]}"


def backfill_user_rows_to_org(user_id: int, org_id: int) -> bool:
    """Attach any legacy user-scoped rows with NULL organization_id to org_id."""
    changed = False
    for model in _BACKFILL_MODELS:
        updated = (
            db.session.query(model)
            .filter(model.user_id == user_id, model.organization_id.is_(None))
            .update({model.organization_id: org_id}, synchronize_session="fetch")
        )
        if updated:
            changed = True
    if changed:
        db.session.flush()
    return changed


def ensure_user_organization(user_id: int) -> Organization:
    """
    Return the user's primary active Organization, creating and backfilling one if missing.
    Preserves compatibility for existing Phase 1 accounts and direct-DB test fixtures.
    """
    membership = (
        OrganizationMember.query.filter_by(user_id=user_id, is_active=True)
        .order_by(OrganizationMember.id.asc())
        .first()
    )
    if membership and membership.organization:
        if backfill_user_rows_to_org(user_id, membership.organization_id):
            db.session.commit()
        return membership.organization

    user = db.session.get(User, user_id)
    if not user:
        raise ValueError("User not found for organization resolution.")

    setting = StoreSetting.query.filter_by(user_id=user_id).first()
    org_name = (setting.business_name if setting else None) or f"{user.full_name}'s Store"
    org = Organization(name=org_name[:150], slug=_slugify(org_name), owner_id=user.id, is_active=True)
    db.session.add(org)
    db.session.flush()

    member_role = user.role if user.role in VALID_ROLES else "owner"
    membership = OrganizationMember(
        organization_id=org.id,
        user_id=user.id,
        role=member_role,
        is_active=True,
    )
    db.session.add(membership)
    backfill_user_rows_to_org(user.id, org.id)
    db.session.commit()
    return org


def get_current_membership() -> OrganizationMember | None:
    """Return the authenticated user's verified active OrganizationMember."""
    if not current_user.is_authenticated:
        return None

    selected_org_id = session.get("active_org_id") if has_request_context() else None
    membership = None
    if selected_org_id:
        membership = OrganizationMember.query.filter_by(
            user_id=current_user.id,
            organization_id=selected_org_id,
            is_active=True,
        ).first()

    if not membership:
        org = ensure_user_organization(current_user.id)
        membership = OrganizationMember.query.filter_by(
            user_id=current_user.id,
            organization_id=org.id,
            is_active=True,
        ).first()
        if membership and has_request_context():
            session["active_org_id"] = membership.organization_id

    if membership:
        if backfill_user_rows_to_org(current_user.id, membership.organization_id):
            db.session.commit()

    return membership


def get_current_org_id() -> int:
    membership = get_current_membership()
    if not membership:
        abort(403)
    return membership.organization_id


def get_current_org() -> Organization:
    membership = get_current_membership()
    if not membership or not membership.organization:
        abort(403)
    return membership.organization


def get_current_org_role() -> str:
    membership = get_current_membership()
    if not membership:
        return ""
    return membership.role


def has_permission(permission: str, role: str | None = None) -> bool:
    """Check whether the current (or supplied) organization role allows permission."""
    active_role = role if role is not None else get_current_org_role()
    perms = ROLE_PERMISSIONS.get(active_role, set())
    return "*" in perms or permission in perms


def require_permission(*permissions: str):
    """Enforce backend RBAC permissions for the active organization member."""

    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                abort(401)
            membership = get_current_membership()
            if not membership or not membership.is_active or not membership.organization.is_active:
                if request.is_json:
                    return jsonify({"success": False, "error": "Organization access denied."}), 403
                abort(403)
            if not any(has_permission(p, role=membership.role) for p in permissions):
                if request.is_json:
                    return (
                        jsonify(
                            {
                                "success": False,
                                "error": "You do not have permission to perform this action.",
                            }
                        ),
                        403,
                    )
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def get_org_owned_or_404(model, record_id: int, org_id: int | None = None):
    """Fetch a record by ID and strictly enforce organization ownership (403 on cross-org access)."""
    target_org_id = org_id or get_current_org_id()
    obj = db.get_or_404(model, record_id)
    obj_org_id = getattr(obj, "organization_id", None)
    if obj_org_id is None and current_user.is_authenticated and getattr(obj, "user_id", None) == current_user.id:
        obj.organization_id = target_org_id
        db.session.commit()
        obj_org_id = target_org_id
    if obj_org_id != target_org_id:
        abort(403)
    return obj
