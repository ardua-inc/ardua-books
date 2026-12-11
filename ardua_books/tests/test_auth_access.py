"""
Tests for the authentication surface exposed by mounting the full allauth
URLconf.

These guard configuration rather than application logic. Every failure mode
covered here is one that fails *silently* -- a wrong or unrecognised setting
name leaves the app running happily with the insecure default -- so the
assertions are behavioural (what does the endpoint actually do) rather than
assertions about settings values.
"""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

User = get_user_model()

SIGNUP_URL = "/accounts/signup/"


def test_signup_url_is_mounted():
    """
    Guards the rest of this module.

    If allauth's URLconf stops being mounted at /accounts/, the signup tests
    below would pass trivially against a 404 and stop proving anything. The
    original review of this endpoint checked /signup/ -- which 404s because
    allauth lives under /accounts/ -- and wrongly concluded signup was closed.
    """
    assert reverse("account_signup") == SIGNUP_URL


@pytest.mark.django_db
def test_signup_page_does_not_offer_a_registration_form(client):
    """The signup view must not render a usable registration form."""
    response = client.get(SIGNUP_URL)

    assert response.status_code == 200
    body = response.content.decode("utf-8", "ignore")
    assert 'type="password"' not in body, (
        "The signup page is rendering a password field, so self-service "
        "registration is open."
    )


@pytest.mark.django_db
def test_signup_post_does_not_create_a_user(client):
    """
    Posting registration data must not create an account.

    Asserting on the POST as well as the GET matters: hiding the form without
    closing the view would still leave the endpoint exploitable directly.

    The payload is built from the signup form's own field list rather than
    hardcoded. An earlier version of this test omitted `username` and so was
    rejected with "this field is required" -- it passed even with signup wide
    open, proving nothing. Deriving the fields keeps the test honest if the
    allauth upgrade changes them.
    """
    from allauth.account.forms import SignupForm

    password = "a-sufficiently-long-passphrase"
    payload = {
        "email": "intruder@example.com",
        "username": "intruder",
        "password1": password,
        "password2": password,
    }
    missing = set(SignupForm().fields) - set(payload)
    assert not missing, f"Signup form gained fields this test does not fill: {missing}"

    before = User.objects.count()
    client.post(SIGNUP_URL, payload)

    assert User.objects.count() == before
    assert not User.objects.filter(email__iexact="intruder@example.com").exists()


@pytest.mark.django_db
def test_authenticated_users_are_redirected_away_from_signup(client):
    """
    Documents why signup must only ever be assessed anonymously.

    allauth's SignupView inherits RedirectAuthenticatedUserMixin, whose
    dispatch() redirects logged-in users to LOGIN_REDIRECT_URL *before* the
    closed-signup check runs. So a logged-in browser gets 302 -> / whether
    registration is open or closed, which twice led to the wrong conclusion
    that the endpoint was inactive.

    This test asserts the redirect exists so the trap stays visible; the tests
    above deliberately use the anonymous client, which is the only view that
    reflects what an outsider can reach.
    """
    user = User.objects.create_user(
        username="staffer",
        email="staffer@example.com",
        password="a-sufficiently-long-passphrase",
    )
    client.force_login(user)

    response = client.get(SIGNUP_URL)

    assert response.status_code == 302
    assert response.headers["Location"] == "/"


def test_account_adapter_closes_signup():
    """The adapter is the mechanism; assert it directly as well."""
    from allauth.account.adapter import get_adapter

    assert get_adapter().is_open_for_signup(None) is False


def test_login_is_by_email_on_the_installed_allauth():
    """
    Login must be email-based. Reading the resolved app_settings value proves
    the setting took effect, instead of silently falling back to allauth's
    "username" default. (The pre-64.1 ACCOUNT_AUTHENTICATION_METHOD spelling
    was removed with the 65.x upgrade.)
    """
    from allauth.account import app_settings

    assert app_settings.LOGIN_METHODS == frozenset({"email"})
    assert set(app_settings.SIGNUP_FIELDS) >= {"email", "password1"}
    assert app_settings.SIGNUP_FIELDS["email"]["required"] is True


def test_allauth_is_65_or_later():
    import allauth

    assert int(allauth.__version__.split(".")[0]) >= 65


def test_system_check_reports_no_allauth_deprecations():
    """A deprecated or misspelt allauth setting shows up as a check warning."""
    from io import StringIO

    from django.core.management import call_command

    out, err = StringIO(), StringIO()
    call_command("check", stdout=out, stderr=err)
    text = out.getvalue() + err.getvalue()
    assert "deprecated" not in text, text
    assert "account.W" not in text, text


# --- smoke tests: every authentication page this app serves ------------------------

PASSWORD = "an-old-passphrase-1234"


@pytest.fixture
def member(db):
    return User.objects.create_user(username="member", email="member@example.com", password=PASSWORD)


@pytest.mark.django_db
@pytest.mark.parametrize("identifier", ["member@example.com", "MEMBER@example.com", "member"])
def test_login_page_accepts_email_or_username(client, member, identifier):
    """/accounts/login/ is Django's LoginView; allauth's backend takes the email
    (case-insensitively) and Django's ModelBackend the username."""
    response = client.post("/accounts/login/", {"username": identifier, "password": PASSWORD})
    assert response.status_code == 302
    assert client.session.get("_auth_user_id") == str(member.pk)


@pytest.mark.django_db
def test_login_page_rejects_a_wrong_password(client, member):
    response = client.post("/accounts/login/", {"username": "member@example.com", "password": "wrong"})
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_login_page_renders_with_google_button(client):
    response = client.get("/accounts/login/")
    assert response.status_code == 200
    assert reverse("google_login").encode() in response.content


@pytest.mark.django_db
def test_logout_is_a_post(client, member):
    client.force_login(member)
    response = client.post(reverse("logout"))
    assert response.status_code in (200, 302)
    assert "_auth_user_id" not in client.session


@pytest.mark.django_db
def test_django_password_change(client, member):
    client.force_login(member)
    response = client.post("/accounts/password_change/", {
        "old_password": PASSWORD,
        "new_password1": "a-new-passphrase-5678",
        "new_password2": "a-new-passphrase-5678",
    })
    assert response.status_code == 302
    member.refresh_from_db()
    assert member.check_password("a-new-passphrase-5678")


@pytest.mark.django_db
def test_allauth_password_change(client, member):
    client.force_login(member)
    response = client.post(reverse("account_change_password"), {
        "oldpassword": PASSWORD,
        "password1": "a-new-passphrase-5678",
        "password2": "a-new-passphrase-5678",
    })
    assert response.status_code == 302
    member.refresh_from_db()
    assert member.check_password("a-new-passphrase-5678")


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["account_reset_password", "account_login", "google_login"])
def test_allauth_pages_render(client, name):
    """allauth's own pages that stay reachable anonymously still render."""
    assert client.get(reverse(name)).status_code == 200


@pytest.mark.django_db
def test_google_login_starts_with_a_post(client, settings):
    """65.x requires a POST to start the OAuth flow (no login on GET); the POST
    redirects to Google with the configured client id and a state."""
    settings.SOCIALACCOUNT_PROVIDERS = {
        "google": {**settings.SOCIALACCOUNT_PROVIDERS["google"],
                   "APP": {"client_id": "test-client", "secret": "s", "key": ""}},
    }
    response = client.post(reverse("google_login"))
    assert response.status_code == 302
    assert response["Location"].startswith("https://accounts.google.com/")
    assert "client_id=test-client" in response["Location"]
    assert "state=" in response["Location"]
