from app.models import Category, Customer, Product, StoreSetting, User, db


def test_category_crud_and_delete_protection(auth_client, app):
    resp = auth_client.post(
        "/categories/",
        data={"name": "Office Supplies", "description": "Paper & pens", "color": "#10b981"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Office Supplies" in resp.data

    with app.app_context():
        new_cat = Category.query.filter_by(name="Office Supplies").first()
        existing_cat = Category.query.filter_by(name="Electronics").first()
        new_cat_id = new_cat.id
        existing_cat_id = existing_cat.id

    edit_resp = auth_client.post(
        f"/categories/{new_cat_id}/edit",
        data={"name": "Office Stationery", "description": "Updated", "color": "#0ea5e9"},
        follow_redirects=True,
    )
    assert b"Office Stationery" in edit_resp.data

    block_resp = auth_client.post(f"/categories/{existing_cat_id}/delete", follow_redirects=True)
    assert b"Cannot delete" in block_resp.data

    del_resp = auth_client.post(f"/categories/{new_cat_id}/delete", follow_redirects=True)
    assert del_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Category, new_cat_id) is None


def test_customer_crud_delete_protection_and_settings_update(auth_client, app):
    resp = auth_client.post(
        "/customers/create",
        data={
            "name": "Liam Carter",
            "phone": "555-8899",
            "email": "liam@example.com",
            "address": "100 Main St",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Liam Carter" in resp.data

    with app.app_context():
        cust = Customer.query.filter_by(name="Liam Carter").first()
        assert cust is not None
        cust_id = cust.id
        existing_cust = Customer.query.filter_by(name="Jane Doe").first()
        existing_cust_id = existing_cust.id
        prod_id = Product.query.filter_by(sku="TST-001").first().id

    detail_resp = auth_client.get(f"/customers/{cust_id}")
    assert detail_resp.status_code == 200

    edit_resp = auth_client.post(
        f"/customers/{cust_id}/edit",
        data={"name": "Liam Carter Jr.", "phone": "555-8800", "email": "liam@example.com", "address": "101 Main St"},
        follow_redirects=True,
    )
    assert b"Liam Carter Jr." in edit_resp.data

    del_resp = auth_client.post(f"/customers/{cust_id}/delete", follow_redirects=True)
    assert del_resp.status_code == 200
    with app.app_context():
        assert db.session.get(Customer, cust_id) is None

    # Customer with existing sale cannot be deleted
    auth_client.post(
        "/sales/new",
        json={"items": [{"product_id": prod_id, "quantity": 1}], "customer_id": existing_cust_id, "payment_method": "Cash"},
    )
    block_cust = auth_client.post(f"/customers/{existing_cust_id}/delete", follow_redirects=True)
    assert b"Cannot delete" in block_cust.data
    with app.app_context():
        assert db.session.get(Customer, existing_cust_id) is not None

    # Update store settings
    set_resp = auth_client.post(
        "/settings/store",
        data={
            "business_name": "Apex Market",
            "business_tagline": "Quality Goods",
            "business_email": "hello@apexmarket.com",
            "business_phone": "555-1234",
            "business_address": "500 Commerce Blvd",
            "tax_id": "TAX-777",
            "currency_symbol": "$",
            "default_tax_rate": "5.00",
            "default_min_stock": 8,
            "invoice_footer": "Thank you!",
        },
        follow_redirects=True,
    )
    assert set_resp.status_code == 200
    with app.app_context():
        s = StoreSetting.query.first()
        assert s.business_name == "Apex Market"
        assert float(s.default_tax_rate) == 5.0

    # Account password update verifies current password
    bad_pw = auth_client.post(
        "/settings/account",
        data={
            "full_name": "Test Admin",
            "email": "testadmin@smartstock.io",
            "current_password": "wrong",
            "new_password": "newpassword1",
            "confirm_new_password": "newpassword1",
        },
        follow_redirects=True,
    )
    assert b"Current password is incorrect" in bad_pw.data

    ok_pw = auth_client.post(
        "/settings/account",
        data={
            "full_name": "Test Admin Updated",
            "email": "testadmin@smartstock.io",
            "current_password": "secret123",
            "new_password": "newpassword1",
            "confirm_new_password": "newpassword1",
        },
        follow_redirects=True,
    )
    assert ok_pw.status_code == 200
    with app.app_context():
        u = User.query.filter_by(username="testadmin").first()
        assert u.full_name == "Test Admin Updated"
        assert u.check_password("newpassword1") is True
