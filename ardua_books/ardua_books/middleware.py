"""
Cookie hardening that fits how production is reached.

Production has two ways in:

- https://books.ardua.com -- nginx on sideshowbob terminates TLS and proxies
  to gunicorn on books:8000, sending X-Forwarded-Proto (SECURE_PROXY_SSL_HEADER
  trusts it, so request.is_secure() is True);
- http://books.ardua.lan:8000 -- plain HTTP straight to gunicorn from the LAN
  (accepted risk; see tasks/backlog.md, "serve HTTPS directly on :8000").

Django's SESSION_COOKIE_SECURE / CSRF_COOKIE_SECURE are all-or-nothing: set,
a browser on the plain-HTTP LAN path never sends the cookies back (Chrome will
not even store them), so nobody could stay logged in there. This middleware
marks a cookie Secure only on a response that goes out over HTTPS. Cookies are
scoped to the host that set them, so every cookie of books.ardua.com is set
over HTTPS and is therefore Secure: it is never sent over a plain-HTTP request
to that name (the one port 80 still receives before redirecting) -- which is
what the two settings protect against. Once the LAN path is HTTPS too, replace
this with the two settings.
"""


class SecureCookiesOverHttpsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.is_secure():
            for morsel in response.cookies.values():
                morsel["secure"] = True
        return response


class LockedPeriodMiddleware:
    """
    A write refused because the books are closed (accounting.period_lock)
    becomes an error message and a redirect back to the page the request
    came from, not a 500. The refusal happens before anything is written for
    the record concerned, and the services wrap their writes in transactions,
    so nothing of the refused change is kept.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from django.contrib import messages
        from django.shortcuts import redirect
        from django.utils.http import url_has_allowed_host_and_scheme

        from accounting.period_lock import LockedPeriodError

        if not isinstance(exception, LockedPeriodError):
            return None
        messages.error(request, str(exception))
        back = request.META.get("HTTP_REFERER", "")
        if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
            back = "/"
        return redirect(back)
