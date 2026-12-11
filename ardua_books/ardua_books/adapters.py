import logging
from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from django.contrib import messages
from django.shortcuts import redirect
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)
User = get_user_model()


class NoSignupAccountAdapter(DefaultAccountAdapter):
    """
    Closes self-service registration for local (email/password) accounts.

    The full allauth URLconf is mounted in ardua_books/urls.py because the
    Google SSO flow needs it, and that also exposes /accounts/signup/.
    allauth's default adapter returns True from is_open_for_signup(), so
    without this the signup form is live. Accounts are created by an
    administrator instead.

    This covers the local signup form only; the Google SSO path is restricted
    separately by RestrictToExistingUserAdapter below.
    """

    def is_open_for_signup(self, request):
        return False


class RestrictToExistingUserAdapter(DefaultSocialAccountAdapter):
    """
    Adapter that prevents new user signups from Google SSO.
    Only allows login if the Google email matches an existing User.
    """

    def pre_social_login(self, request, sociallogin):
        """
        Invoked just after a user successfully authenticates via a social
        provider, but before the login is actually processed.
        """
        # If the user is already logged in, no need to do anything
        if request.user.is_authenticated:
            return

        # If it's a new social account, we check for an existing user matching the email
        if not sociallogin.is_existing:
            email = sociallogin.account.extra_data.get('email', '').lower()

            if not email:
                # Provide a user-friendly error message if no email is provided
                messages.error(request, 'No email address provided by Google.')
                raise ImmediateHttpResponse(redirect('login'))

            try:
                # Check if user with this email exists
                user = User.objects.get(email__iexact=email)
                
                # Link the social account to the existing user
                sociallogin.connect(request, user)
                
            except User.DoesNotExist:
                # Reject login if no existing user matches
                logger.warning(f"Rejected SSO login from unknown email: {email}")
                messages.error(request, 'Your email address is not authorized to access this system. Please contact an administrator.')
                raise ImmediateHttpResponse(redirect('login'))
