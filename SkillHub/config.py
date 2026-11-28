import os
from django.core.exceptions import ImproperlyConfigured


class AppOptions:
    ENVIRONMENT = os.getenv("ENVIRONMENT", "development").lower()
    DEBUG = os.getenv("DEBUG", "True" if ENVIRONMENT == "development" else "False").lower() in ("true", "1")
    SECRET_KEY = os.getenv("SECRET_KEY", "django-stage-1-secret-key-demo")

    JWT_SECRET = os.getenv("JWT_SECRET", "skillhub-jwt-secret-key-at-least-32-bytes-long-2026")
    JWT_ISSUER = os.getenv("JWT_ISSUER", "skillhub")
    JWT_EXPIRY_MINUTES = int(os.getenv("JWT_EXPIRY_MINUTES", "15"))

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
        if cls.MAX_FILE_SIZE_MB <= 0 or cls.MAX_FILE_SIZE_MB > 100:
            raise ImproperlyConfigured("FILE_STORAGE_MAX_SIZE_MB must be between 1 and 100.")
