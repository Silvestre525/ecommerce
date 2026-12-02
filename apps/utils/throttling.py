import unicodedata
from collections.abc import Mapping

from django.utils.crypto import salted_hmac
from rest_framework.throttling import SimpleRateThrottle


class AuthIPThrottle(SimpleRateThrottle):
    default_rate = None

    def get_rate(self):
        return self.THROTTLE_RATES.get(self.scope, self.default_rate)

    def get_cache_key(self, request, view):
        # Do not trust arbitrary X-Forwarded-For values from unauthenticated clients.
        ident = request.META.get("REMOTE_ADDR", "unknown")
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginIPThrottle(AuthIPThrottle):
    scope = "login"
    default_rate = "10/min"


class RegisterIPThrottle(AuthIPThrottle):
    scope = "register"
    default_rate = "5/hour"


class PasswordResetIPThrottle(AuthIPThrottle):
    scope = "password_reset"
    default_rate = "5/hour"


class PasswordResetAccountThrottle(AuthIPThrottle):
    scope = "password_reset_account"
    default_rate = "3/hour"

    def get_cache_key(self, request, view):
        if not isinstance(request.data, Mapping):
            return None
        email = request.data.get("email", "")
        if not isinstance(email, str) or not email.strip():
            return None
        try:
            ident = salted_hmac("password-reset-account", email.strip().lower()).hexdigest()
        except UnicodeError:
            return None
        return self.cache_format % {"scope": self.scope, "ident": ident}


class PasswordResetConfirmThrottle(AuthIPThrottle):
    scope = "password_reset_confirm"
    default_rate = "10/hour"


class EmailVerificationThrottle(AuthIPThrottle):
    scope = "email_verification"
    default_rate = "5/hour"

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": str(request.user.pk)}


class EmailVerificationConfirmThrottle(AuthIPThrottle):
    scope = "email_verification_confirm"
    default_rate = "10/hour"


class LoginAccountThrottle(AuthIPThrottle):
    scope = "login_account"
    default_rate = "10/hour"

    def get_cache_key(self, request, view):
        if not isinstance(request.data, Mapping):
            return None
        username = request.data.get("username", "")
        if not isinstance(username, str) or not username.strip():
            return None
        try:
            normalized = unicodedata.normalize("NFKC", username.strip()).casefold()
            ident = salted_hmac("login-account-throttle", normalized).hexdigest()
        except UnicodeError:
            return None
        return self.cache_format % {"scope": self.scope, "ident": ident}
