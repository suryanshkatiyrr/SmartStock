from flask import Blueprint, render_template
from flask_login import current_user, login_required

from app.services import get_dashboard_metrics

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@dashboard_bp.route("/dashboard")
@login_required
def index():
    metrics = get_dashboard_metrics(current_user.id)
    return render_template("dashboard/index.html", metrics=metrics)
