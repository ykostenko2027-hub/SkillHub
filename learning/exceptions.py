from rest_framework.exceptions import ParseError
from rest_framework.views import exception_handler
from rest_framework.response import Response
from django.http import Http404


class NotFoundException(Exception):
    pass


class ConflictException(Exception):
    pass


class ValidationException(Exception):
    pass


class InvalidFileUploadException(Exception):
    pass


class InvalidCredentialsException(Exception):
    pass


class InvalidRefreshTokenException(Exception):
    pass


class ForbiddenException(Exception):
    pass


def rfc7807_exception_handler(exc, context):
    request = context.get("request")
    path = request.path if request else ""
    extra_headers = {}

    if isinstance(exc, (NotFoundException, Http404)):
        status_code = 404
        title = "Resource not found"
        detail = str(exc)
    elif isinstance(exc, ConflictException):
        status_code = 409
        title = "Resource conflict"
        detail = str(exc)
    elif isinstance(exc, ValidationException):
        status_code = 422
        title = "Business rule violation"
        detail = str(exc)
    elif isinstance(exc, InvalidFileUploadException):
        status_code = 400
        title = "Invalid cover image"
        detail = str(exc)
    elif isinstance(exc, InvalidCredentialsException):
        status_code = 401
        title = "Invalid credentials"
        detail = str(exc) or "Invalid email or password."
    elif isinstance(exc, InvalidRefreshTokenException):
        status_code = 401
        title = "Invalid refresh token"
        detail = str(exc) or "Invalid or expired refresh token."
    elif isinstance(exc, ForbiddenException):
        status_code = 403
        title = "Forbidden"
        detail = str(exc) or "You do not have permission for this resource."
    elif isinstance(exc, ParseError):
        status_code = 400
        title = "Validation error"
        detail = "Invalid JSON request body."
    else:
        response = exception_handler(exc, context)
        if response is not None:
            status_code = response.status_code
            if status_code == 400:
                title = "Validation error"
            elif status_code == 401:
                title = "Unauthorized"
            elif status_code == 403:
                title = "Forbidden"
            else:
                title = "Error"
            detail = response.data
            if "WWW-Authenticate" in response:
                extra_headers["WWW-Authenticate"] = response["WWW-Authenticate"]
        else:
            status_code = 500
            title = "An unexpected error occurred"
            detail = "The server could not complete the request."

    return Response(
        {
            "title": title,
            "status": status_code,
            "detail": detail,
            "instance": path,
        },
        status=status_code,
        content_type="application/problem+json",
        headers=extra_headers,
    )
