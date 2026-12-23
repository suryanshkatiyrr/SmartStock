from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user

from app.forms import ProfilePasswordForm, StoreSettingsForm, TeamMemberForm
from app.models import OrganizationMember, User, db
from app.services import get_store_settings, log_audit_event
from app.tenancy import VALID_ROLES, get_current_org_id, get_current_org_role, require_permission

settings_bp = Blueprint("settings", __name__, url_prefix="/settings")


def _team_members_for_org(org_id: int) -> list[OrganizationMember]:
    return (
        OrganizationMember.query.filter_by(organization_id=org_id)
        .join(User)
        .order_by(OrganizationMember.id.asc())
        .all()
    )


@settings_bp.route("/")
@login_required
def index():
    org_id = get_current_org_id()
    store = get_store_settings(current_user.id, org_id=org_id)
    store_form = StoreSettingsForm(obj=store)
    account_form = ProfilePasswordForm(obj=current_user)
    team_form = TeamMemberForm()
    team_members = _team_members_for_org(org_id) if get_current_org_role() == "owner" else []
    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
        team_form=team_form,
        team_members=team_members,
    )


@settings_bp.route("/store", methods=["POST"])
@login_required
@require_permission("settings.store")
def update_store():
    org_id = get_current_org_id()
    store = get_store_settings(current_user.id, org_id=org_id)
    store_form = StoreSettingsForm()
    account_form = ProfilePasswordForm(obj=current_user)
    team_form = TeamMemberForm()

    if store_form.validate_on_submit():
        store.business_name = store_form.business_name.data.strip()
        store.business_tagline = (store_form.business_tagline.data or "").strip()
        store.business_email = store_form.business_email.data.strip()
        store.business_phone = (store_form.business_phone.data or "").strip()
        store.business_address = (store_form.business_address.data or "").strip()
        store.tax_id = (store_form.tax_id.data or "").strip()
        store.currency_symbol = store_form.currency_symbol.data.strip()
        store.default_tax_rate = store_form.default_tax_rate.data
        store.default_min_stock = store_form.default_min_stock.data
        store.enable_low_stock_alerts = bool(store_form.enable_low_stock_alerts.data)
        store.enable_out_of_stock_alerts = bool(store_form.enable_out_of_stock_alerts.data)
        store.invoice_footer = (store_form.invoice_footer.data or "").strip()
        log_audit_event(
            action="settings.store.update",
            entity_type="store_setting",
            user_id=current_user.id,
            organization_id=org_id,
            entity_id=store.id,
            details=f"Updated store settings for {store.business_name}",
        )
        db.session.commit()
        flash("Store and invoice settings saved.", "success")
        return redirect(url_for("settings.index"))

    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
        team_form=team_form,
        team_members=_team_members_for_org(org_id),
    )


@settings_bp.route("/account", methods=["POST"])
@login_required
def update_account():
    org_id = get_current_org_id()
    store = get_store_settings(current_user.id, org_id=org_id)
    store_form = StoreSettingsForm(obj=store)
    account_form = ProfilePasswordForm()
    team_form = TeamMemberForm()
    team_members = _team_members_for_org(org_id) if get_current_org_role() == "owner" else []

    if account_form.validate_on_submit():
        new_email = account_form.email.data.strip().lower()
        duplicate = User.query.filter(User.email == new_email, User.id != current_user.id).first()
        if duplicate:
            account_form.email.errors.append("This email is already in use by another account.")
        else:
            current_user.full_name = account_form.full_name.data.strip()
            current_user.email = new_email

            password_changed = False
            if account_form.new_password.data and account_form.new_password.data.strip():
                if not account_form.current_password.data or not current_user.check_password(
                    account_form.current_password.data
                ):
                    account_form.current_password.errors.append("Current password is incorrect.")
                    return render_template(
                        "settings/index.html",
                        store=store,
                        store_form=store_form,
                        account_form=account_form,
                        team_form=team_form,
                        team_members=team_members,
                    )
                current_user.set_password(account_form.new_password.data)
                current_user.rotate_session_token()
                password_changed = True

            log_audit_event(
                action="settings.password.change" if password_changed else "settings.account.update",
                entity_type="user",
                user_id=current_user.id,
                organization_id=org_id,
                entity_id=current_user.id,
                details="Password changed and other sessions revoked"
                if password_changed
                else "Account profile updated",
            )
            db.session.commit()
            if password_changed:
                login_user(current_user)
            flash("Account profile updated successfully.", "success")
            return redirect(url_for("settings.index"))

    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
        team_form=team_form,
        team_members=team_members,
    )


@settings_bp.route("/revoke-sessions", methods=["POST"])
@login_required
def revoke_sessions():
    """Rotate auth_token_version so all other active sessions/cookies are invalidated."""
    org_id = get_current_org_id()
    current_user.rotate_session_token()
    log_audit_event(
        action="auth.sessions.revoke",
        entity_type="user",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=current_user.id,
        details=f"All other sessions revoked for {current_user.username}",
    )
    db.session.commit()
    login_user(current_user)
    flash("All other active sessions have been signed out.", "info")
    return redirect(url_for("settings.index"))


@settings_bp.route("/team/add", methods=["POST"])
@login_required
@require_permission("settings.team")
def add_team_member():
    org_id = get_current_org_id()
    store = get_store_settings(current_user.id, org_id=org_id)
    store_form = StoreSettingsForm(obj=store)
    account_form = ProfilePasswordForm(obj=current_user)
    team_form = TeamMemberForm()

    if team_form.validate_on_submit():
        username = team_form.username.data.strip()
        email = team_form.email.data.strip().lower()
        role = team_form.role.data.strip()
        if role not in {"manager", "cashier", "accountant", "staff"}:
            flash("Invalid staff role selected.", "danger")
            return redirect(url_for("settings.index"))

        if User.query.filter(User.username.ilike(username)).first():
            team_form.username.errors.append("Username already exists.")
        elif User.query.filter_by(email=email).first():
            team_form.email.errors.append("Email address is already registered.")
        else:
            staff_user = User(
                full_name=team_form.full_name.data.strip(),
                username=username,
                email=email,
                role=role,
                active=True,
            )
            staff_user.set_password(team_form.password.data)
            db.session.add(staff_user)
            db.session.flush()

            member = OrganizationMember(
                organization_id=org_id,
                user_id=staff_user.id,
                role=role,
                is_active=True,
            )
            db.session.add(member)
            log_audit_event(
                action="team.member.add",
                entity_type="organization_member",
                user_id=current_user.id,
                organization_id=org_id,
                entity_id=staff_user.id,
                details=f"Added {staff_user.username} as {role}",
            )
            db.session.commit()
            flash(f"Team member '{staff_user.full_name}' added with role '{role}'.", "success")
            return redirect(url_for("settings.index"))

    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
        team_form=team_form,
        team_members=_team_members_for_org(org_id),
    )


@settings_bp.route("/team/<int:member_id>/role", methods=["POST"])
@login_required
@require_permission("settings.team")
def update_member_role(member_id: int):
    org_id = get_current_org_id()
    member = OrganizationMember.query.filter_by(id=member_id, organization_id=org_id).first()
    if not member:
        abort(403)
    if member.user_id == current_user.id:
        flash("You cannot change your own owner role.", "warning")
        return redirect(url_for("settings.index"))

    new_role = (request.form.get("role") or "").strip()
    if new_role not in VALID_ROLES or new_role == "owner":
        flash("Invalid team role specified.", "danger")
        return redirect(url_for("settings.index"))

    member.role = new_role
    member.user.role = new_role
    log_audit_event(
        action="team.member.role",
        entity_type="organization_member",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=member.id,
        details=f"Changed {member.user.username} role to {new_role}",
    )
    db.session.commit()
    flash(f"Updated role for {member.user.full_name} to {new_role}.", "success")
    return redirect(url_for("settings.index"))


@settings_bp.route("/team/<int:member_id>/toggle", methods=["POST"])
@login_required
@require_permission("settings.team")
def toggle_member_status(member_id: int):
    org_id = get_current_org_id()
    member = OrganizationMember.query.filter_by(id=member_id, organization_id=org_id).first()
    if not member:
        abort(403)
    if member.user_id == current_user.id:
        flash("You cannot deactivate your own owner account.", "warning")
        return redirect(url_for("settings.index"))

    member.is_active = not member.is_active
    member.user.active = member.is_active
    if not member.is_active:
        member.user.rotate_session_token()
    log_audit_event(
        action="team.member.toggle",
        entity_type="organization_member",
        user_id=current_user.id,
        organization_id=org_id,
        entity_id=member.id,
        details=f"Set {member.user.username} active={member.is_active}",
    )
    db.session.commit()
    status_label = "activated" if member.is_active else "deactivated"
    flash(f"Team member {member.user.full_name} {status_label}.", "info")
    return redirect(url_for("settings.index"))
