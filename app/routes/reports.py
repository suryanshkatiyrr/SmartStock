import io
from datetime import datetime

from flask import Blueprint, Response, render_template, request, send_file
from flask_login import current_user, login_required

from app.services import (
    export_report_csv,
    export_report_excel,
    get_sales_report_data,
    get_store_settings,
)
from app.tenancy import get_current_org_id, require_permission

reports_bp = Blueprint("reports", __name__, url_prefix="/reports")


def _parse_report_params():
    period = request.args.get("period", "monthly").strip().lower()
    if period not in {"daily", "weekly", "monthly", "all", "custom"}:
        period = "monthly"

    start_str = request.args.get("start_date", "").strip()
    end_str = request.args.get("end_date", "").strip()
    start_dt = None
    end_dt = None
    if period == "custom":
        if start_str and end_str:
            try:
                start_dt = datetime.strptime(start_str, "%Y-%m-%d")
                end_dt = datetime.strptime(end_str, "%Y-%m-%d")
                if start_dt > end_dt:
                    start_dt, end_dt = end_dt, start_dt
            except ValueError:
                period = "monthly"
        else:
            period = "monthly"

    return period, start_dt, end_dt, start_str, end_str


@reports_bp.route("/")
@login_required
@require_permission("reports.view")
def index():
    org_id = get_current_org_id()
    period, start_dt, end_dt, start_str, end_str = _parse_report_params()
    report = get_sales_report_data(
        user_id=current_user.id,
        org_id=org_id,
        period=period,
        start_date=start_dt,
        end_date=end_dt,
    )
    return render_template(
        "reports/index.html",
        report=report,
        start_date=start_str,
        end_date=end_str,
    )


@reports_bp.route("/export/csv")
@login_required
@require_permission("reports.export")
def export_csv():
    org_id = get_current_org_id()
    period, start_dt, end_dt, _, _ = _parse_report_params()
    report = get_sales_report_data(
        user_id=current_user.id,
        org_id=org_id,
        period=period,
        start_date=start_dt,
        end_date=end_dt,
    )
    settings = get_store_settings(current_user.id, org_id=org_id)
    csv_text = export_report_csv(report, currency=settings.currency_symbol)
    filename = f"smartstock_{period}_report.csv"
    return Response(
        csv_text,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@reports_bp.route("/export/excel")
@login_required
@require_permission("reports.export")
def export_excel():
    org_id = get_current_org_id()
    period, start_dt, end_dt, _, _ = _parse_report_params()
    report = get_sales_report_data(
        user_id=current_user.id,
        org_id=org_id,
        period=period,
        start_date=start_dt,
        end_date=end_dt,
    )
    xlsx_bytes = export_report_excel(report)
    filename = f"smartstock_{period}_report.xlsx"
    return send_file(
        io.BytesIO(xlsx_bytes),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=filename,
    )
