"""Defense-in-depth redaction, including formatted exception messages.

Do not log request bodies, credentials or payment data in application code.
"""

import logging
import re


class RedactingFormatter(logging.Formatter):
    credential_url = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@:]*:[^\s/@]+@", re.I)
    authorization = re.compile(r"\b(Bearer|Token|Basic)\s+[^\s,;\"']+", re.I)
    sensitive_value = re.compile(
        r"([\"']?(?:password|passwd|secret(?:_key)?|access_token|refresh_token|token|"
        r"authorization|cookie|api[_-]?key)[\"']?\s*[:=]\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;&}]+)",
        re.I,
    )

    def __init__(self, *args, secrets=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.secrets = sorted({str(value) for value in secrets if value}, key=len, reverse=True)

    def format(self, record):
        message = super().format(record)
        for secret in self.secrets:
            message = message.replace(secret, "[REDACTED]")
        message = self.credential_url.sub(r"\1[REDACTED]@", message)
        message = self.authorization.sub(r"\1 [REDACTED]", message)
        return self.sensitive_value.sub(r"\1[REDACTED]", message)
