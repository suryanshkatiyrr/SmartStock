from app.routes.ai import ai_bp
from app.routes.assistant import assistant_bp
from app.routes.auth import auth_bp
from app.routes.categories import categories_bp
from app.routes.customers import customers_bp
from app.routes.dashboard import dashboard_bp
from app.routes.expenses import expenses_bp
from app.routes.inventory import inventory_bp
from app.routes.invoices import invoices_bp
from app.routes.products import products_bp
from app.routes.purchases import purchases_bp
from app.routes.pwa import pwa_bp
from app.routes.reports import reports_bp
from app.routes.sales import sales_bp
from app.routes.settings import settings_bp
from app.routes.suppliers import suppliers_bp

ALL_BLUEPRINTS = [
    auth_bp,
    dashboard_bp,
    products_bp,
    categories_bp,
    inventory_bp,
    purchases_bp,
    suppliers_bp,
    sales_bp,
    customers_bp,
    invoices_bp,
    expenses_bp,
    reports_bp,
    ai_bp,
    assistant_bp,
    settings_bp,
    pwa_bp,
]
