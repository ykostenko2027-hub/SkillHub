import os
from django.core.exceptions import ImproperlyConfigured


class AppOptions:
    ENVIRONMENT = os.getenv("ENVIRONMENT", "development").lower()
    DEBUG = os.getenv("DEBUG", "True" if ENVIRONMENT == "development" else "False").lower() in ("true", "1")
    SECRET_KEY = os.getenv("SECRET_KEY", "")

    JWT_SECRET = os.getenv("JWT_SECRET", "")
    JWT_ISSUER = os.getenv("JWT_ISSUER", "skillhub")
    JWT_EXPIRY_MINUTES = int(os.getenv("JWT_EXPIRY_MINUTES", "15"))

    GOOGLE_ENABLED = os.getenv("GOOGLE_ENABLED", "False").lower() in ("true", "1")
    GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()

    EXCHANGE_API_BASE_URL = os.getenv("EXCHANGE_API_BASE_URL", "https://bank.gov.ua").rstrip("/")
    EXCHANGE_API_TIMEOUT_SECONDS = int(os.getenv("EXCHANGE_API_TIMEOUT_SECONDS", "5"))
    EXCHANGE_CACHE_MINUTES = int(os.getenv("EXCHANGE_CACHE_MINUTES", "60"))
    EXCHANGE_NEGATIVE_CACHE_MINUTES = int(os.getenv("EXCHANGE_NEGATIVE_CACHE_MINUTES", "10"))
    EXCHANGE_CACHE_SIZE = int(os.getenv("EXCHANGE_CACHE_SIZE", "100"))

    _default_cors = "http://localhost:3000" if ENVIRONMENT == "development" else ""
    CORS_ALLOWED_ORIGINS = [
        origin.strip()
        for origin in os.getenv("CORS_ALLOWED_ORIGINS", _default_cors).split(",")
        if origin.strip()
    ]
    ENFORCE_HTTPS = os.getenv("ENFORCE_HTTPS", "False").lower() in ("true", "1")
    HTTPS_PORT = int(os.getenv("HTTPS_PORT", "7195"))
    HSTS_MAX_AGE_SECONDS = 30 * 24 * 60 * 60

    MAX_REQUEST_BODY_BYTES = 1024 * 1024
    MAX_UPLOAD_REQUEST_BODY_BYTES = 11 * 1024 * 1024

    MAX_FILE_SIZE_BY_ENV = {
        "development": 10,
        "staging": 7,
        "production": 5,
    }
    DEFAULT_MAX_MB = MAX_FILE_SIZE_BY_ENV.get(ENVIRONMENT, 5)
    MAX_FILE_SIZE_MB = int(os.getenv("FILE_STORAGE_MAX_SIZE_MB", str(DEFAULT_MAX_MB)))

    OPENAPI_TITLE = os.getenv("OPENAPI_TITLE", "SkillHub API")
    OPENAPI_VERSION = os.getenv("OPENAPI_VERSION", "v1")
    OPENAPI_DESCRIPTION = os.getenv("OPENAPI_DESCRIPTION", "Платформа онлайн-навчання")

    @classmethod
    def validate(cls):
        if not cls.SECRET_KEY:
            raise ImproperlyConfigured("SECRET_KEY is required.")
        if cls.ENVIRONMENT == "production" and "demo" in cls.SECRET_KEY:
            raise ImproperlyConfigured("Insecure demo SECRET_KEY is not allowed in production.")
        if not cls.JWT_SECRET or len(cls.JWT_SECRET.encode("utf-8")) < 32:
            raise ImproperlyConfigured("JWT_SECRET must contain at least 32 UTF-8 bytes.")
        if not cls.JWT_ISSUER or not cls.JWT_ISSUER.strip():
            raise ImproperlyConfigured("JWT_ISSUER is required.")
        if cls.JWT_EXPIRY_MINUTES <= 0 or cls.JWT_EXPIRY_MINUTES > 60:
            raise ImproperlyConfigured("JWT_EXPIRY_MINUTES must be between 1 and 60.")
        if cls.GOOGLE_ENABLED and (not cls.GOOGLE_CLIENT_ID or not cls.GOOGLE_CLIENT_SECRET):
            raise ImproperlyConfigured(
                "GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET are required when GOOGLE_ENABLED is true."
            )
        if not cls.EXCHANGE_API_BASE_URL.startswith("https://"):
            raise ImproperlyConfigured("EXCHANGE_API_BASE_URL must be an absolute HTTPS URL.")
        if cls.EXCHANGE_API_TIMEOUT_SECONDS <= 0 or cls.EXCHANGE_API_TIMEOUT_SECONDS > 60:
            raise ImproperlyConfigured("EXCHANGE_API_TIMEOUT_SECONDS must be between 1 and 60.")
        if cls.EXCHANGE_CACHE_MINUTES <= 0 or cls.EXCHANGE_NEGATIVE_CACHE_MINUTES <= 0 or cls.EXCHANGE_CACHE_SIZE <= 0:
            raise ImproperlyConfigured("EXCHANGE cache settings must be positive integers.")
        if cls.MAX_FILE_SIZE_MB <= 0 or cls.MAX_FILE_SIZE_MB > 10:
            raise ImproperlyConfigured("FILE_STORAGE_MAX_SIZE_MB must be between 1 and 10.")
