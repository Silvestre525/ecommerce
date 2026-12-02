import logging

from django_redis.exceptions import ConnectionInterrupted
from redis.exceptions import RedisError
from rest_framework.exceptions import APIException
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


class ServiceUnavailable(APIException):
    status_code = 503
    default_detail = "Service temporarily unavailable."
    default_code = "service_unavailable"


def exception_handler(exc, context):
    if isinstance(exc, (RedisError, ConnectionInterrupted, ConnectionError, TimeoutError)):
        # No exception text, request context or traceback: these can contain secrets/PII.
        logger.error("Dependency unavailable error_type=%s", type(exc).__name__)
        response = drf_exception_handler(ServiceUnavailable(), context)
        if response is not None:
            response["Retry-After"] = "5"
            response["Cache-Control"] = "no-store"
        return response
    return drf_exception_handler(exc, context)
