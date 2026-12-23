from app import create_app
from app.models import StoreSetting, User, db


def test_protected_routes_require_login(client):
    for path in ["/", "/dashboard", "/products/", "/inventory/", "/sales/new", "/reports/", "/settings/"]:
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]


def test_password_hashing_never_plaintext(app):
    with app.app_context():
        user = User.query.filter_by(username="testadmin").first()
        assert user is not None
        assert user.password_hash != "secret123"
        assert user.check_password("secret123") is True
        assert user.check_password("wrongpass") is False


def test_register_login_and_logout(client, app):
    resp = client.post(
        "/register",
        data={
            "full_name": "New Owner",
            "business_name": "Owner Mart",
            "username": "newowner",
            "email": "newowner@example.com",
            "password": "password123",
            "confirm_password": "password123",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Executive Dashboard" in resp.data
    assert b"Your SmartStock workspace is ready" in resp.data

    with app.app_context():
        created = User.query.filter_by(username="newowner").first()
        assert created is not None
        assert created.password_hash != "password123"
        setting = StoreSetting.query.filter_by(user_id=created.id).first()
        assert setting is not None
        assert setting.business_name == "Owner Mart"

    get_logout = client.get("/logout", follow_redirects=False)
    assert get_logout.status_code == 405

    logout_resp = client.post("/logout", follow_redirects=True)
    assert logout_resp.status_code == 200
    assert b"Sign in to your shop" in logout_resp.data

    dash_resp = client.get("/dashboard", follow_redirects=False)
    assert dash_resp.status_code == 302

    bad_login = client.post(
        "/login",
        data={"username": "newowner", "password": "wrongpassword"},
        follow_redirects=True,
    )
    assert b"Invalid username/email or password." in bad_login.data


def test_open_redirect_protection_on_login(client):
    for unsafe_next in ["//evil.com", "/\\evil.com", "https://evil.com"]:
        resp = client.post(
            f"/login?next={unsafe_next}",
            data={"username": "testadmin", "password": "secret123"},
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert resp.headers["Location"].endswith("/dashboard")
        client.post("/logout")


def test_csrf_protection_blocks_forged_post():
    csrf_app = create_app("testing")
    csrf_app.config["WTF_CSRF_ENABLED"] = True
    with csrf_app.app_context():
        db.create_all()
        client = csrf_app.test_client()
        resp = client.post("/login", data={"username": "admin", "password": "x"})
        assert resp.status_code in (302, 400)
        db.session.remove()
        db.drop_all()
