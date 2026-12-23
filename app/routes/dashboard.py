from flask import Blueprint, render_template
from flask_login import current_user, login_required

from app.services import get_dashboard_metrics
from app.tenancy import get_current_org_id, require_permission

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@dashboard_bp.route("/dashboard")
@login_required
@require_permission("dashboard.view")
def index():
    org_id = get_current_org_id()
    metrics = get_dashboard_metrics(current_user.id, org_id=org_id)
    return render_template("dashboard/index.html", metrics=metrics)
