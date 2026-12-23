from urllib.parse import urlsplit

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import or_

from app.forms import LoginForm, RegisterForm
from app.models import StoreSetting, User, db

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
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
                flash("Your account has been deactivated. Contact support.", "danger")
                return render_template("auth/login.html", form=form)
            login_user(user, remember=form.remember_me.data)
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

        flash("Invalid username/email or password.", "danger")

    return render_template("auth/login.html", form=form)


@auth_bp.route("/register", methods=["GET", "POST"])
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

            store_setting = StoreSetting(
                user_id=user.id,
                business_name=shop_name,
                business_email=email,
            )
            db.session.add(store_setting)
            db.session.commit()

            login_user(user)
            flash("Shop account created successfully! Welcome to SmartStock.", "success")
            return redirect(url_for("dashboard.index"))

    return render_template("auth/register.html", form=form)


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user()
    flash("You have been signed out securely.", "info")
    return redirect(url_for("auth.login"))
