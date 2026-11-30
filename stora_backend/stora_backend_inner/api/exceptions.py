import logging
from django.db import InterfaceError, OperationalError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


def stora_exception_handler(exc, context):
    """Return structured 503 JSON when the database is unreachable instead of an opaque 500."""
    response = exception_handler(exc, context)
    if response is not None:
        return response

    if isinstance(exc, (OperationalError, InterfaceError)):
        logger.error("Database connectivity error during API request: %s", exc, exc_info=True)
        return Response(
            {
                "error": "Database Unavailable",
                "detail": "The backend database is currently unavailable. Please verify your database connection or try again later.",
            },
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    return None
