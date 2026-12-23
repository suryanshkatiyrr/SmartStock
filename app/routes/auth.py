from urllib.parse import urlsplit

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import or_

from app.extensions import limiter
from app.forms import LoginForm, RegisterForm
from app.models import Organization, OrganizationMember, StoreSetting, User, db
from app.services import log_audit_event
from app.tenancy import _slugify, get_current_membership

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    form = LoginForm()
    if form.validate_on_submit():
        identifier = form.username.data.strip()
        user = User.query.filter(
            or_(User.username.ilike(identifier), User.email == identifier.lower())
        ).first()

        if user and user.check_password(form.password.data):
            if not user.is_active:
                log_audit_event(
                    action="auth.login.blocked_inactive",
                    entity_type="user",
                    user_id=user.id,
                    entity_id=user.id,
                    details=f"Inactive account login attempt ({user.username})",
                    commit=True,
                )
                flash("Your account has been deactivated. Contact support.", "danger")
                return render_template("auth/login.html", form=form)
            login_user(user, remember=form.remember_me.data)
            membership = get_current_membership()
            if membership:
                session["active_org_id"] = membership.organization_id
            log_audit_event(
                action="auth.login.success",
                entity_type="user",
                user_id=user.id,
                organization_id=membership.organization_id if membership else None,
                entity_id=user.id,
                details=f"User {user.username} signed in",
                commit=True,
            )
            next_page = request.args.get("next", "")
            parsed = urlsplit(next_page)
            if (
                next_page
                and not parsed.scheme
                and not parsed.netloc
                and next_page.startswith("/")
                and not next_page.startswith("//")
                and "\\" not in next_page
            ):
                return redirect(next_page)
            flash(f"Welcome back, {user.full_name}!", "success")
            return redirect(url_for("dashboard.index"))

        log_audit_event(
            action="auth.login.failure",
            entity_type="user",
            user_id=user.id if user else None,
            entity_id=user.id if user else None,
            details=f"Failed login attempt for identifier '{identifier[:64]}'",
            commit=True,
        )
        flash("Invalid username/email or password.", "danger")

    return render_template("auth/login.html", form=form)


@auth_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    form = RegisterForm()
    if form.validate_on_submit():
        username = form.username.data.strip()
        email = form.email.data.strip().lower()
        full_name = form.full_name.data.strip()
        shop_name = (form.business_name.data or "").strip() or f"{full_name}'s Store"

        if User.query.filter(User.username.ilike(username)).first():
            form.username.errors.append("This username is already taken.")
        elif User.query.filter_by(email=email).first():
            form.email.errors.append("An account with this email already exists.")
        else:
            user = User(
                full_name=full_name,
                username=username,
                email=email,
                role="owner",
                active=True,
            )
            user.set_password(form.password.data)
            db.session.add(user)
            db.session.flush()

            org = Organization(
                name=shop_name[:150],
                slug=_slugify(shop_name),
                owner_id=user.id,
                is_active=True,
            )
            db.session.add(org)
            db.session.flush()

            db.session.add(
                OrganizationMember(
                    organization_id=org.id,
                    user_id=user.id,
                    role="owner",
                    is_active=True,
                )
            )
            store_setting = StoreSetting(
                user_id=user.id,
                organization_id=org.id,
                business_name=shop_name,
                business_email=email,
            )
            db.session.add(store_setting)
            log_audit_event(
                action="auth.register",
                entity_type="user",
                user_id=user.id,
                organization_id=org.id,
                entity_id=user.id,
                details=f"Registered user {user.username} ({shop_name})",
            )
            db.session.commit()

            session["active_org_id"] = org.id
            login_user(user)
            flash("Shop account created successfully! Welcome to SmartStock.", "success")
            return redirect(url_for("dashboard.index"))

    return render_template("auth/register.html", form=form)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    uid = current_user.id
    uname = current_user.username
    org_id = session.pop("active_org_id", None)
    logout_user()
    log_audit_event(
        action="auth.logout",
        entity_type="user",
        user_id=uid,
        organization_id=org_id,
        entity_id=uid,
        details=f"User {uname} signed out",
        commit=True,
    )
    flash("You have been signed out securely.", "info")
    return redirect(url_for("auth.login"))
