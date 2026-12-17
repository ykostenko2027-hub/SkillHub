import uuid
from django.db import connection, reset_queries
from django.http import FileResponse, HttpResponse
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import filters, status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from SkillHub.config import AppOptions

from .background_jobs import job_status_store
from .exceptions import InvalidCredentialsException, NotFoundException
from .google_oauth import (
    CORRELATION_COOKIE_NAME,
    CORRELATION_MAX_AGE_SECONDS,
    GoogleOAuthError,
    complete_google_callback,
    start_google_login,
)
from .models import Authority, Category, Course, Enrollment, UserRole
from .pagination import CoursePagination
from .serializers import (
    CategorySerializer,
    CourseCoverUploadSerializer,
    CourseDetailSerializer,
    CourseListSerializer,
    CreateRegistrationResponseSerializer,
    CurrentUserDtoSerializer,
    EnrollmentSerializer,
    JobStatusSerializer,
    LoginSerializer,
    RefreshTokenRequestSerializer,
    RegisterSerializer,
    TokenResponseSerializer,
    UserDtoSerializer,
    has_unsupported_control_characters,
)
from .services import (
    AuthService,
    CourseService,
    CurrentActor,
    EnrollmentService,
    UserRoleService,
)


@extend_schema(responses={200: None})
@api_view(["GET"])
@permission_classes([AllowAny])
def health_check(request):
    return Response({"status": "ok"})


class CategoryViewSet(viewsets.ModelViewSet):
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]


class CourseViewSet(viewsets.ModelViewSet):
    pagination_class = CoursePagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_fields = ["category"]
    search_fields = ["title", "description"]
    ordering_fields = ["created_at", "title", "price"]
    ordering = ["created_at", "id"]

    def get_permissions(self):
        if self.action in ("create", "update", "partial_update", "destroy", "enrollments"):
            return [IsAuthenticated()]
        if self.action == "cover" and self.request.method in ("POST", "DELETE"):
            return [IsAuthenticated()]
        return [AllowAny()]

    def get_queryset(self):
        return CourseService.get_courses()

    def filter_queryset(self, queryset):
        raw_search = self.request.query_params.get("search")
        if raw_search is not None:
            if len(raw_search) > 200:
                raise ValidationError({"search": ["Search query must not exceed 200 characters."]})
            if has_unsupported_control_characters(raw_search, allow_line_breaks=False):
                raise ValidationError({"search": ["The search field contains unsupported control characters."]})
            trimmed = raw_search.strip()
            if trimmed != raw_search:
                mutable = self.request.query_params.copy()
                mutable["search"] = trimmed
                self.request._request.GET = mutable
        return super().filter_queryset(queryset)

    def get_object(self):
        return CourseService.get_course_or_404(self.kwargs["pk"])

    def get_serializer_class(self):
        if self.action == "list":
            return CourseListSerializer
        return CourseDetailSerializer

    def create(self, request, *args, **kwargs):
        actor = CurrentActor.from_request(request)
        actor.require(Authority.EVENTS_CREATE)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        CourseService.create_course(serializer, actor)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    def update(self, request, *args, **kwargs):
        actor = CurrentActor.from_request(request)
        actor.require(Authority.EVENTS_UPDATE_OWN, Authority.EVENTS_UPDATE_ANY)
        partial = kwargs.pop("partial", False)
        serializer = self.get_serializer(data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        instance = self.get_object()
        CourseService.check_update_access(instance, actor)
        serializer = self.get_serializer(instance, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        CourseService.update_course(instance, serializer, actor)
        return Response(serializer.data)

    def destroy(self, request, *args, **kwargs):
        actor = CurrentActor.from_request(request)
        actor.require(Authority.EVENTS_DELETE_ANY)
        instance = self.get_object()
        CourseService.delete_course(instance, actor)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(
        methods=["POST"],
        request=None,
        responses={201: CreateRegistrationResponseSerializer, 400: None, 401: None, 403: None, 404: None, 409: None, 422: None},
    )
    @extend_schema(
        methods=["GET"],
        responses={200: EnrollmentSerializer(many=True), 401: None, 403: None, 404: None},
    )
    @action(detail=True, methods=["get", "post"])
    def enrollments(self, request, pk=None):
        actor = CurrentActor.from_request(request)
        if request.method == "POST":
            enrollment, job_id = EnrollmentService.register_student(
                course_id=pk,
                actor=actor,
            )
            return Response(
                {
                    "registration": EnrollmentSerializer(enrollment).data,
                    "jobId": str(job_id),
                },
                status=status.HTTP_201_CREATED,
            )

        enrollments = EnrollmentService.get_course_enrollments(pk, actor)
        return Response(EnrollmentSerializer(enrollments, many=True).data)

    @extend_schema(
        methods=["POST"],
        request=CourseCoverUploadSerializer,
        responses={200: CourseDetailSerializer, 400: None, 401: None, 403: None, 404: None},
    )
    @extend_schema(
        methods=["GET"],
        responses={200: None, 404: None},
    )
    @extend_schema(
        methods=["DELETE"],
        responses={204: None, 401: None, 403: None, 404: None},
    )
    @action(detail=True, methods=["get", "post", "delete"], url_path="cover")
    def cover(self, request, pk=None):
        if request.method == "POST":
            actor = CurrentActor.from_request(request)
            cover_file = request.FILES.get("cover")
            course = CourseService.upload_cover(pk, cover_file, actor)
            return Response(CourseDetailSerializer(course).data, status=status.HTTP_200_OK)
        if request.method == "DELETE":
            actor = CurrentActor.from_request(request)
            CourseService.delete_cover(pk, actor)
            return Response(status=status.HTTP_204_NO_CONTENT)
        path, content_type = CourseService.get_cover(pk)
        return FileResponse(open(path, "rb"), content_type=content_type)

    @extend_schema(responses={200: None})
    @action(detail=False, methods=["get"], url_path="n1-demo")
    def n1_demo(self, request):
        old_debug = connection.force_debug_cursor
        connection.force_debug_cursor = True
        try:
            reset_queries()
            courses = list(Course.objects.all())
            for c in courses:
                _ = Enrollment.objects.filter(course=c).count()
            unoptimized_queries = len(connection.queries)

            reset_queries()
            _ = list(CourseService.get_courses())
            optimized_queries = len(connection.queries)

            return Response({
                "n_plus_one_naive_queries": unoptimized_queries,
                "optimized_queries": optimized_queries,
                "fixed": optimized_queries < unoptimized_queries or len(courses) <= 1,
            })
        finally:
            connection.force_debug_cursor = old_debug


@extend_schema(responses={200: JobStatusSerializer, 404: None})
@api_view(["GET"])
@permission_classes([AllowAny])
def job_status(request, job_id):
    try:
        parsed_id = uuid.UUID(str(job_id))
    except (ValueError, AttributeError):
        raise NotFoundException(f"Background job with id '{job_id}' does not exist.")

    current_status = job_status_store.get_status(parsed_id)
    if current_status is None:
        raise NotFoundException(f"Background job with id '{job_id}' does not exist.")

    return Response({
        "jobId": str(parsed_id),
        "status": current_status.lower(),
    })


@extend_schema(
    request=RegisterSerializer,
    responses={201: UserDtoSerializer, 400: None, 409: None},
)
@api_view(["POST"])
@permission_classes([AllowAny])
def auth_register(request):
    serializer = RegisterSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    user_dto = AuthService.register(
        email=serializer.validated_data["email"],
        password=serializer.validated_data["password"],
        first_name=serializer.validated_data["first_name"],
        last_name=serializer.validated_data["last_name"],
        display_name=serializer.validated_data["display_name"],
    )
    return Response(user_dto, status=status.HTTP_201_CREATED)


@extend_schema(
    request=LoginSerializer,
    responses={200: TokenResponseSerializer, 400: None, 401: None},
)
@api_view(["POST"])
@permission_classes([AllowAny])
def auth_login(request):
    serializer = LoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    token_data = AuthService.login(
        email=serializer.validated_data["email"],
        password=serializer.validated_data["password"],
    )
    response = Response(token_data, status=status.HTTP_200_OK)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


@extend_schema(
    responses={200: CurrentUserDtoSerializer, 401: None},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def auth_me(request):
    token = request.auth
    roles = token.get("role", [])
    if isinstance(roles, str):
        roles = [roles]
    authorities = token.get("authority", [])
    if isinstance(authorities, str):
        authorities = [authorities]
    return Response(
        {
            "id": str(token.get("sub", "")),
            "email": str(token.get("email", "")),
            "roles": list(roles),
            "authorities": list(authorities),
        },
        status=status.HTTP_200_OK,
    )


@extend_schema(
    request=RefreshTokenRequestSerializer,
    responses={200: TokenResponseSerializer, 400: None, 401: None},
)
@api_view(["POST"])
@permission_classes([AllowAny])
def auth_refresh(request):
    serializer = RefreshTokenRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    token_data = AuthService.refresh(serializer.validated_data["refreshToken"])
    response = Response(token_data, status=status.HTTP_200_OK)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


@extend_schema(
    request=RefreshTokenRequestSerializer,
    responses={204: None, 400: None, 401: None},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def auth_logout(request):
    serializer = RefreshTokenRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    raw_sub = request.auth.get("sub") if request.auth else None
    try:
        user_id = uuid.UUID(str(raw_sub))
    except (ValueError, TypeError):
        raise InvalidCredentialsException("Invalid token subject.")
    AuthService.logout(user_id=user_id, raw_refresh_token=serializer.validated_data["refreshToken"])
    return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(
    request=None,
    responses={204: None, 400: None, 401: None, 403: None, 404: None},
)
@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated])
def manage_user_role(request, user_id, role):
    actor = CurrentActor.from_request(request)
    actor.require(Authority.USERS_ROLES_MANAGE)
    try:
        parsed_user_id = uuid.UUID(str(user_id))
    except (ValueError, TypeError):
        raise NotFoundException("The user does not exist.")
    if role != UserRole.ORGANIZER:
        return Response(
            {
                "title": "Only Organizer membership can be managed through this API.",
                "status": 400,
                "detail": "Only Organizer membership can be managed through this API.",
                "instance": request.path,
            },
            status=status.HTTP_400_BAD_REQUEST,
            content_type="application/problem+json",
        )
    UserRoleService.set_organizer(
        user_id=parsed_user_id,
        granted=(request.method == "PUT"),
        actor=actor,
    )
    return Response(status=status.HTTP_204_NO_CONTENT)


def _google_disabled_response(request):
    res = Response(
        {
            "title": "Google sign-in is disabled",
            "status": 503,
            "detail": "Google sign-in is disabled.",
            "instance": request.path,
        },
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
        content_type="application/problem+json",
    )
    res["Cache-Control"] = "no-store"
    return res


@extend_schema(
    responses={302: None, 503: None},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def auth_google_login(request):
    if not AppOptions.GOOGLE_ENABLED:
        return _google_disabled_response(request)
    auth_url, signed_cookie = start_google_login(request)
    response = HttpResponse(status=302)
    response["Location"] = auth_url
    response["Cache-Control"] = "no-store"
    response.set_cookie(
        CORRELATION_COOKIE_NAME,
        signed_cookie,
        max_age=CORRELATION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="Lax",
        secure=request.is_secure(),
        path="/",
    )
    return response


@extend_schema(
    responses={200: TokenResponseSerializer, 400: None, 409: None, 503: None},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def auth_google_callback(request):
    if not AppOptions.GOOGLE_ENABLED:
        return _google_disabled_response(request)
    try:
        profile = complete_google_callback(request)
    except GoogleOAuthError:
        err_res = Response(
            {
                "title": "Google sign-in failed",
                "status": 400,
                "detail": (
                    "Restart Google sign-in in the same browser. Permission may have been denied, "
                    "the request expired, or Google is unavailable."
                ),
                "instance": request.path,
            },
            status=status.HTTP_400_BAD_REQUEST,
            content_type="application/problem+json",
        )
        err_res["Cache-Control"] = "no-store"
        err_res["Pragma"] = "no-cache"
        err_res["Referrer-Policy"] = "no-referrer"
        err_res.delete_cookie(CORRELATION_COOKIE_NAME, path="/")
        return err_res

    tokens = AuthService.google_login(
        google_id=profile["google_id"],
        email=profile["email"],
        first_name=profile["first_name"],
        last_name=profile["last_name"],
    )
    response = Response(tokens, status=status.HTTP_200_OK)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    response["Referrer-Policy"] = "no-referrer"
    response.delete_cookie(CORRELATION_COOKIE_NAME, path="/")
    return response
