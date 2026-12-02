import re

from rest_framework.authentication import TokenAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from .token_policy import INVALID_TOKEN, auth_token_expired, get_auth_token_ttl


class BearerTokenAuthentication(TokenAuthentication):
    """DRF tokens with either Token or Bearer, without logging credentials."""

    keyword = "Token"
    allow_raw_token = False

    def authenticate_credentials(self, key):
        ttl = get_auth_token_ttl()
        user, token = super().authenticate_credentials(key)
        if auth_token_expired(token, ttl=ttl):
            # Only login rotates tokens, under the user lock. Requests never delete them.
            raise AuthenticationFailed(INVALID_TOKEN)
        return user, token

    def authenticate(self, request):
        try:
            header = get_authorization_header(request).decode("ascii")
        except UnicodeError:
            raise AuthenticationFailed("Invalid token header. Contains invalid characters.")

        parts = header.split()
        if not parts:
            return None
        if parts[0].lower() in ("token", "bearer"):
            if len(parts) == 1:
                raise AuthenticationFailed("Invalid token header. No credentials provided.")
            if len(parts) != 2:
                raise AuthenticationFailed(
                    "Invalid token header. Token string should not contain spaces."
                )
            key = parts[1]
            if not re.fullmatch(r"[0-9a-f]{40}", key):
                raise AuthenticationFailed("Invalid token.")
            return self.authenticate_credentials(key)

        # Legacy raw credentials are accepted only in the exact DRF token format.
        if self.allow_raw_token and len(parts) == 1 and re.fullmatch(r"[0-9a-f]{40}", header):
            return self.authenticate_credentials(header)
        return None


class FlexibleTokenAuthentication(BearerTokenAuthentication):
    """Compatibility alias that additionally accepts exact, raw DRF token keys."""

    allow_raw_token = True
