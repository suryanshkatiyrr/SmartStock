import pytest

from app import create_app
from app.models import Category, Customer, Product, StoreSetting, User, db


@pytest.fixture()
def app():
    """Create an isolated testing Flask application with in-memory SQLite."""
    application = create_app("testing")
    with application.app_context():
        db.create_all()
        admin = User(
            username="testadmin",
            email="testadmin@smartstock.io",
            full_name="Test Admin",
            role="owner",
            active=True,
        )
        admin.set_password("secret123")
        db.session.add(admin)
        db.session.flush()

        db.session.add(
            StoreSetting(
                user_id=admin.id,
                business_name="SmartStock Test Store",
                business_email="testadmin@smartstock.io",
                currency_symbol="$",
            )
        )

        cat = Category(user_id=admin.id, name="Electronics", description="Test Electronics", color="#2563eb")
        db.session.add(cat)
        db.session.flush()

        p1 = Product(
            user_id=admin.id,
            sku="TST-001",
            name="Wireless Keyboard",
            category_id=cat.id,
            purchase_price=20.00,
            selling_price=45.00,
            quantity=10,
            min_stock_level=3,
        )
        p2 = Product(
            user_id=admin.id,
            sku="TST-002",
            name="USB-C Cable",
            category_id=cat.id,
            purchase_price=3.00,
            selling_price=12.00,
            quantity=2,
            min_stock_level=5,
        )
        db.session.add_all([p1, p2])

        cust = Customer(user_id=admin.id, name="Jane Doe", phone="555-0100", email="jane@example.com")
        db.session.add(cust)
        db.session.commit()

    yield application

    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def auth_client(client):
    """Test client authenticated as testadmin."""
    resp = client.post(
        "/login",
        data={"username": "testadmin", "password": "secret123"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    return client
