from drf_spectacular.extensions import OpenApiAuthenticationExtension
from rest_framework_simplejwt.authentication import JWTStatelessUserAuthentication


class AppUserJWTAuthentication(JWTStatelessUserAuthentication):
    def authenticate_header(self, request):
        return "Bearer"


class AppUserJWTAuthenticationScheme(OpenApiAuthenticationExtension):
    target_class = "learning.authentication.AppUserJWTAuthentication"
    name = "Bearer"

    def get_security_definition(self, auto_schema):
        return {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
