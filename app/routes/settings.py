from flask import Blueprint, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from app.forms import ProfilePasswordForm, StoreSettingsForm
from app.models import User, db
from app.services import get_store_settings

settings_bp = Blueprint("settings", __name__, url_prefix="/settings")


@settings_bp.route("/")
@login_required
def index():
    store = get_store_settings(current_user.id)
    store_form = StoreSettingsForm(obj=store)
    account_form = ProfilePasswordForm(obj=current_user)
    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
    )


@settings_bp.route("/store", methods=["POST"])
@login_required
def update_store():
    store = get_store_settings(current_user.id)
    store_form = StoreSettingsForm()
    account_form = ProfilePasswordForm(obj=current_user)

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
        db.session.commit()
        flash("Store and invoice settings saved.", "success")
        return redirect(url_for("settings.index"))

    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
    )


@settings_bp.route("/account", methods=["POST"])
@login_required
def update_account():
    store = get_store_settings(current_user.id)
    store_form = StoreSettingsForm(obj=store)
    account_form = ProfilePasswordForm()

    if account_form.validate_on_submit():
        new_email = account_form.email.data.strip().lower()
        duplicate = User.query.filter(User.email == new_email, User.id != current_user.id).first()
        if duplicate:
            account_form.email.errors.append("This email is already in use by another account.")
        else:
            current_user.full_name = account_form.full_name.data.strip()
            current_user.email = new_email

            if account_form.new_password.data and account_form.new_password.data.strip():
                if not account_form.current_password.data or not current_user.check_password(
                    account_form.current_password.data
                ):
                    account_form.current_password.errors.append(
                        "Current password is incorrect."
                    )
                    return render_template(
                        "settings/index.html",
                        store=store,
                        store_form=store_form,
                        account_form=account_form,
                    )
                current_user.set_password(account_form.new_password.data)

            db.session.commit()
            flash("Account profile updated successfully.", "success")
            return redirect(url_for("settings.index"))

    return render_template(
        "settings/index.html",
        store=store,
        store_form=store_form,
        account_form=account_form,
    )
