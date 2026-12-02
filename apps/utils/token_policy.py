from datetime import timedelta

from django.conf import settings
from django.utils import timezone
from rest_framework.exceptions import AuthenticationFailed


INVALID_TOKEN = "Invalid token."


def get_auth_token_ttl():
    seconds = getattr(settings, "AUTH_TOKEN_TTL_SECONDS", 86400)
    if type(seconds) is not int or seconds < 60:
        raise AuthenticationFailed(INVALID_TOKEN)
    try:
        ttl = timedelta(seconds=seconds)
        timezone.now() + ttl
    except (OverflowError, ValueError):
        raise AuthenticationFailed(INVALID_TOKEN) from None
    return ttl


def auth_token_expired(token, *, ttl=None):
    if ttl is None:
        ttl = get_auth_token_ttl()
    try:
        return token.created + ttl <= timezone.now()
    except (OverflowError, TypeError, ValueError):
        raise AuthenticationFailed(INVALID_TOKEN) from None
