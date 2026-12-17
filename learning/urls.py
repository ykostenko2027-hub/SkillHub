from django.urls import include, path, re_path
from rest_framework.routers import DefaultRouter
from .views import (
    CategoryViewSet,
    CourseViewSet,
    auth_google_callback,
    auth_google_login,
    auth_login,
    auth_logout,
    auth_me,
    auth_refresh,
    auth_register,
    job_status,
    manage_user_role,
)

router = DefaultRouter()
router.register(r"categories", CategoryViewSet)
router.register(r"courses", CourseViewSet, basename="course")

urlpatterns = [
    re_path(r"^auth/register/?$", auth_register, name="api-auth-register"),
    re_path(r"^auth/login/?$", auth_login, name="api-auth-login"),
    re_path(r"^auth/google/login/?$", auth_google_login, name="api-auth-google-login"),
    re_path(r"^auth/google/callback/?$", auth_google_callback, name="api-auth-google-callback"),
    re_path(r"^auth/me/?$", auth_me, name="api-auth-me"),
    re_path(r"^auth/refresh/?$", auth_refresh, name="api-auth-refresh"),
    re_path(r"^auth/logout/?$", auth_logout, name="api-auth-logout"),
    re_path(r"^users/(?P<user_id>[^/]+)/roles/(?P<role>[^/]+)/?$", manage_user_role, name="api-manage-user-role"),
    re_path(r"^jobs/(?P<job_id>[^/]+)/?$", job_status, name="api-job-status"),
    path("", include(router.urls)),
]
