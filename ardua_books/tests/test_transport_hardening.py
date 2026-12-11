"""
Transport hardening (backlog: `check --deploy` cookie/HSTS items), fitted to
the two ways production is reached: HTTPS through the sideshowbob proxy for
books.ardua.com, and plain HTTP to gunicorn on books.ardua.lan:8000 from the
LAN. See ardua_books/middleware.py and the settings comments.
"""

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model

User = get_user_model()
PASSWORD = "a-sufficiently-long-passphrase"
PROXIED = {"HTTP_X_FORWARDED_PROTO": "https", "HTTP_X_FORWARDED_FOR": "203.0.113.7"}


@pytest.fixture
def member(db):
    return User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)


def login(client, **extra):
    return client.post("/accounts/login/", {"username": "member@example.com", "password": PASSWORD}, **extra)


def test_no_django_level_ssl_redirect():
    """The proxy redirects port 80; a Django redirect would break the LAN path."""
    assert settings.SECURE_SSL_REDIRECT is False


@pytest.mark.django_db
def test_lan_http_login_works_and_cookies_are_not_secure(client, member):
    response = login(client)
    assert response.status_code == 302
    assert response.cookies[settings.SESSION_COOKIE_NAME]["secure"] == ""
    # The session cookie comes back over plain HTTP: the user stays logged in.
    assert client.get("/").status_code == 200
    assert client.session.get("_auth_user_id") == str(member.pk)


@pytest.mark.django_db
def test_https_login_marks_session_and_csrf_cookies_secure(client, member):
    page = client.get("/accounts/login/", **PROXIED)
    assert page.cookies[settings.CSRF_COOKIE_NAME]["secure"] is True
    response = login(client, **PROXIED)
    assert response.status_code == 302
    assert response.cookies[settings.SESSION_COOKIE_NAME]["secure"] is True


@pytest.mark.django_db
def test_hsts_only_on_secure_requests(client):
    secure = client.get("/accounts/login/", **PROXIED)
    assert secure["Strict-Transport-Security"] == f"max-age={settings.SECURE_HSTS_SECONDS}"
    assert "includeSubDomains" not in secure["Strict-Transport-Security"]
    plain = client.get("/accounts/login/")
    assert "Strict-Transport-Security" not in plain


def test_hsts_is_on_but_modest():
    assert 0 < settings.SECURE_HSTS_SECONDS <= 31536000
    assert settings.SECURE_HSTS_INCLUDE_SUBDOMAINS is False
    assert settings.SECURE_HSTS_PRELOAD is False


@pytest.mark.django_db
def test_allauth_sees_the_real_client_behind_the_proxy(rf):
    from allauth.account.adapter import get_adapter

    proxied = rf.get("/", REMOTE_ADDR="192.168.128.19", **PROXIED)
    assert get_adapter().get_client_ip(proxied) == "203.0.113.7"
    direct = rf.get("/", REMOTE_ADDR="192.168.128.50")
    assert get_adapter().get_client_ip(direct) == "192.168.128.50"
