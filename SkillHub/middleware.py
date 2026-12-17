import json
from django.http import HttpResponse
from .config import AppOptions


class TransportSecurityAndCorsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def _apply_security_headers(self, request, response):
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        if "Referrer-Policy" not in response:
            response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        host_only = request.get_host().split(":")[0].lower()
        if (
            AppOptions.ENVIRONMENT != "development"
            and request.is_secure()
            and host_only not in ("localhost", "127.0.0.1")
        ):
            response["Strict-Transport-Security"] = f"max-age={AppOptions.HSTS_MAX_AGE_SECONDS}"
        return response

    def _apply_cors_headers(self, request, response, is_preflight=False):
        origin = request.headers.get("Origin")
        if origin and origin in AppOptions.CORS_ALLOWED_ORIGINS:
            response["Access-Control-Allow-Origin"] = origin
            response["Vary"] = "Origin"
            if is_preflight:
                response["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
                req_headers = request.headers.get("Access-Control-Request-Headers", "")
                response["Access-Control-Allow-Headers"] = req_headers if req_headers else "*"
            else:
                response["Access-Control-Expose-Headers"] = "Location"
        return response

    def _check_request_size(self, request):
        is_upload = request.path.rstrip("/").endswith("/cover")
        limit = AppOptions.MAX_UPLOAD_REQUEST_BODY_BYTES if is_upload else AppOptions.MAX_REQUEST_BODY_BYTES

        raw_length = request.META.get("CONTENT_LENGTH")
        content_length = None
        if raw_length:
            try:
                content_length = int(raw_length)
            except (TypeError, ValueError):
                content_length = None

        exceeded = content_length is not None and content_length > limit
        if not exceeded and request.method in ("POST", "PUT", "PATCH"):
            try:
                if len(request.body) > limit:
                    exceeded = True
            except Exception:
                exceeded = True

        if not exceeded:
            return None

        if is_upload:
            status_code = 400
            title = "Invalid cover image"
            detail = "The multipart upload exceeds the allowed request size."
        else:
            status_code = 413
            title = "Request body too large"
            detail = "The request body exceeds the allowed size."

        payload = json.dumps({
            "title": title,
            "status": status_code,
            "detail": detail,
            "instance": request.path,
        })
        res = HttpResponse(payload, status=status_code, content_type="application/problem+json")
        self._apply_cors_headers(request, res, is_preflight=False)
        return self._apply_security_headers(request, res)

    def __call__(self, request):
        if AppOptions.ENFORCE_HTTPS and not request.is_secure():
            host_only = request.get_host().split(":")[0]
            port_part = "" if AppOptions.HTTPS_PORT == 443 else f":{AppOptions.HTTPS_PORT}"
            target_url = f"https://{host_only}{port_part}{request.get_full_path()}"
            redirect_res = HttpResponse(status=307)
            redirect_res["Location"] = target_url
            return self._apply_security_headers(request, redirect_res)

        if request.method == "OPTIONS" and "Origin" in request.headers:
            preflight_res = HttpResponse(status=204)
            self._apply_cors_headers(request, preflight_res, is_preflight=True)
            return self._apply_security_headers(request, preflight_res)

        size_error = self._check_request_size(request)
        if size_error is not None:
            return size_error

        response = self.get_response(request)
        self._apply_cors_headers(request, response, is_preflight=False)
        return self._apply_security_headers(request, response)
