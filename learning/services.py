import base64
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import secrets
import uuid
import bcrypt
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken
from SkillHub.config import AppOptions
from .background_jobs import (
    BackgroundJobStatus,
    background_task_queue,
    confirmation_sender,
    job_status_store,
)
from .exceptions import (
    ConflictException,
    ForbiddenException,
    InvalidCredentialsException,
    InvalidRefreshTokenException,
    NotFoundException,
    ValidationException,
)
from .exchange_rate import exchange_rate_client
from .models import Authority, RoleAuthorities, UserRole
from .repositories import (
    CourseRepository,
    EnrollmentRepository,
    RefreshTokenRepository,
    UserRepository,
)
from .storage import LocalCoverImageStorage

BCRYPT_WORK_FACTOR = 12
DUMMY_PASSWORD_HASH = bcrypt.hashpw(
    b"DummyPassword1",
    bcrypt.gensalt(rounds=BCRYPT_WORK_FACTOR),
)


class CurrentActor:
    def __init__(self, user_id: uuid.UUID, authorities: list[str]):
        self.user_id = user_id
        self.authorities = list(authorities)

    def has(self, authority: str) -> bool:
        return authority in self.authorities

    def require(self, *authorities: str) -> None:
        if not any(self.has(a) for a in authorities):
            raise ForbiddenException("The required authority is missing.")

    def require_owner_or_any(self, owner_id, own_authority: str, any_authority: str) -> None:
        is_owner = owner_id is not None and str(owner_id) == str(self.user_id)
        if not self.has(any_authority) and not (self.has(own_authority) and is_owner):
            raise ForbiddenException("You do not have permission for this resource.")

    @staticmethod
    def from_request(request) -> "CurrentActor":
        token = getattr(request, "auth", None)
        if not token:
            raise InvalidCredentialsException("Authentication token is required.")
        raw_sub = token.get("sub")
        try:
            user_id = uuid.UUID(str(raw_sub))
        except (ValueError, TypeError):
            raise InvalidCredentialsException("Invalid token subject.")
        if user_id == uuid.UUID(int=0):
            raise InvalidCredentialsException("Invalid token subject.")
        raw_authorities = token.get("authority", [])
        if isinstance(raw_authorities, str):
            raw_authorities = [raw_authorities]
        return CurrentActor(user_id=user_id, authorities=list(raw_authorities))


class CourseService:
    @staticmethod
    def get_courses():
        return CourseRepository.get_all()

    @staticmethod
    def get_course_or_404(pk):
        course = CourseRepository.get_by_id(pk)
        if not course:
            raise NotFoundException(f"Course with id '{pk}' does not exist.")
        return course

    @staticmethod
    def convert_price_to_usd(price) -> str | None:
        if price is None:
            return None
        rate_info = exchange_rate_client.get_rate("USD")
        if rate_info is None or rate_info.rate <= 0:
            return None
        converted = (Decimal(str(price)) / rate_info.rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return str(converted)

    @staticmethod
    def create_course(serializer, actor: CurrentActor):
        actor.require(Authority.EVENTS_CREATE)
        if UserRepository.get_by_id(actor.user_id) is None:
            raise NotFoundException("The authenticated account no longer exists.")
        title = serializer.validated_data["title"].strip()
        description = (serializer.validated_data.get("description") or "").strip()
        return serializer.save(
            organizer_id=actor.user_id,
            title=title,
            description=description,
        )

    @staticmethod
    def check_update_access(course, actor: CurrentActor):
        actor.require_owner_or_any(
            course.organizer_id,
            Authority.EVENTS_UPDATE_OWN,
            Authority.EVENTS_UPDATE_ANY,
        )

    @staticmethod
    def update_course(course, serializer, actor: CurrentActor):
        CourseService.check_update_access(course, actor)
        save_kwargs = {}
        if "title" in serializer.validated_data:
            save_kwargs["title"] = serializer.validated_data["title"].strip()
        if "description" in serializer.validated_data:
            save_kwargs["description"] = (serializer.validated_data.get("description") or "").strip()
        return serializer.save(**save_kwargs)

    @staticmethod
    def upload_cover(pk, file, actor: CurrentActor):
        actor.require(Authority.EVENTS_COVER_OWN, Authority.EVENTS_COVER_ANY)
        course = CourseService.get_course_or_404(pk)
        actor.require_owner_or_any(
            course.organizer_id,
            Authority.EVENTS_COVER_OWN,
            Authority.EVENTS_COVER_ANY,
        )
        previous_cover = course.cover_image_path
        new_cover = LocalCoverImageStorage.save(file)
        try:
            CourseRepository.update_cover(course, new_cover)
        except Exception:
            LocalCoverImageStorage.delete(new_cover)
            raise
        if previous_cover:
            LocalCoverImageStorage.delete(previous_cover)
        return course

    @staticmethod
    def get_cover(pk):
        course = CourseService.get_course_or_404(pk)
        if not course.cover_image_path:
            raise NotFoundException(f"Course with id '{pk}' does not have a cover image.")
        path = LocalCoverImageStorage.get_path(course.cover_image_path)
        if not path:
            raise NotFoundException(f"The cover image for course with id '{pk}' is unavailable.")
        content_type = "image/png" if path.endswith(".png") else "image/jpeg"
        return path, content_type

    @staticmethod
    def delete_cover(pk, actor: CurrentActor):
        actor.require(Authority.EVENTS_COVER_OWN, Authority.EVENTS_COVER_ANY)
        course = CourseService.get_course_or_404(pk)
        actor.require_owner_or_any(
            course.organizer_id,
            Authority.EVENTS_COVER_OWN,
            Authority.EVENTS_COVER_ANY,
        )
        if course.cover_image_path:
            LocalCoverImageStorage.delete(course.cover_image_path)
            CourseRepository.update_cover(course, None)

    @staticmethod
    def delete_course(course, actor: CurrentActor):
        actor.require(Authority.EVENTS_DELETE_ANY)
        if course.cover_image_path:
            LocalCoverImageStorage.delete(course.cover_image_path)
        CourseRepository.delete(course)


class EnrollmentService:
    @staticmethod
    def get_course_enrollments(course_id, actor: CurrentActor):
        actor.require(
            Authority.REGISTRATIONS_READ_OWN,
            Authority.REGISTRATIONS_READ_EVENT,
            Authority.REGISTRATIONS_READ_ANY,
        )
        course = CourseService.get_course_or_404(course_id)
        is_owner = course.organizer_id is not None and str(course.organizer_id) == str(actor.user_id)
        can_read_event = actor.has(Authority.REGISTRATIONS_READ_ANY) or (
            actor.has(Authority.REGISTRATIONS_READ_EVENT) and is_owner
        )
        if not can_read_event and not actor.has(Authority.REGISTRATIONS_READ_OWN):
            raise ForbiddenException("You cannot read registrations for this event.")
        return EnrollmentRepository.get_for_course(
            course_id,
            user_id=None if can_read_event else actor.user_id,
        )

    @staticmethod
    def register_student(course_id, actor: CurrentActor):
        actor.require(Authority.REGISTRATIONS_CREATE_OWN)
        user = UserRepository.get_by_id(actor.user_id)
        if user is None:
            raise NotFoundException("The authenticated account no longer exists.")
        course = CourseService.get_course_or_404(course_id)
        if EnrollmentRepository.exists(course_id, actor.user_id):
            raise ConflictException(f"Attendee '{user.email}' is already registered for event '{course_id}'.")
        if EnrollmentRepository.count(course_id) >= 10:
            raise ValidationException("The course is at full capacity.")
        enrollment = EnrollmentRepository.create(
            course=course,
            user_id=user.id,
            student_name=user.first_name,
            student_email=user.email,
        )
        job_id = job_status_store.create_job()
        status_store = job_status_store
        sender = confirmation_sender
        email = user.email
        background_task_queue.enqueue(
            lambda stopping_event: EnrollmentService.process_confirmation_job(
                job_id,
                email,
                status_store,
                sender,
                stopping_event,
            )
        )
        return enrollment, job_id

    @staticmethod
    def process_confirmation_job(job_id, attendee_email, status_store, sender, stopping_event):
        status_store.set_status(job_id, BackgroundJobStatus.PROCESSING)
        try:
            if stopping_event and stopping_event.is_set():
                status_store.set_status(job_id, BackgroundJobStatus.CANCELLED)
                return
            sender.send(attendee_email)
            status_store.set_status(job_id, BackgroundJobStatus.DONE)
        except Exception:
            status_store.set_status(job_id, BackgroundJobStatus.FAILED)
            raise


class JwtTokenService:
    @staticmethod
    def generate_access_token(user, roles=None):
        if roles is None:
            roles = list(dict.fromkeys(r.role for r in user.roles.all()))
        authorities = RoleAuthorities.for_roles(roles)
        token = AccessToken()
        token["sub"] = str(user.id)
        token["email"] = user.email
        token["role"] = roles
        token["authority"] = authorities
        token["nbf"] = token["iat"]
        return str(token), AppOptions.JWT_EXPIRY_MINUTES * 60


class AuthService:
    @staticmethod
    def _hash_refresh_token(raw_token):
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    @staticmethod
    def _create_refresh_token_data():
        raw_token = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        token_hash = AuthService._hash_refresh_token(raw_token)
        expires_at = timezone.now() + timedelta(days=30)
        return raw_token, token_hash, expires_at

    @staticmethod
    def register(email, password, first_name, last_name, display_name=None):
        normalized_email = email.strip().lower()
        if UserRepository.get_by_email(normalized_email) is not None:
            raise ConflictException("An account with this email already exists.")

        password_hash = bcrypt.hashpw(
            password.encode("utf-8"),
            bcrypt.gensalt(rounds=BCRYPT_WORK_FACTOR),
        ).decode("utf-8")

        user = UserRepository.create_user(
            email=normalized_email,
            first_name=first_name,
            last_name=last_name,
            display_name=display_name,
            password_hash=password_hash,
            role=UserRole.ATTENDEE,
        )
        return AuthService.to_dto(user, roles=[UserRole.ATTENDEE])

    @staticmethod
    def issue_tokens(user):
        raw_refresh, token_hash, expires_at = AuthService._create_refresh_token_data()
        access_token, expires_in = JwtTokenService.generate_access_token(user)
        RefreshTokenRepository.create(token_hash=token_hash, user=user, expires_at=expires_at)
        return {
            "accessToken": access_token,
            "refreshToken": raw_refresh,
            "expiresIn": expires_in,
        }

    @staticmethod
    def login(email, password):
        normalized_email = email.strip().lower()
        user = UserRepository.get_by_email(normalized_email)
        target_hash = user.password_hash.encode("utf-8") if user is not None else DUMMY_PASSWORD_HASH
        password_matches = bcrypt.checkpw(password.encode("utf-8"), target_hash)

        if user is None or not password_matches:
            raise InvalidCredentialsException("Invalid email or password.")

        return AuthService.issue_tokens(user)

    @staticmethod
    def google_login(google_id, email, first_name, last_name):
        user = UserRepository.get_by_google_id(google_id)
        if user is None:
            normalized_email = email.strip().lower()
            if UserRepository.get_by_email(normalized_email) is not None:
                raise ConflictException(
                    "An account with this email already exists. Sign in using its original method. "
                    "Automatic Google account linking is not supported."
                )
            random_password = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
            password_hash = bcrypt.hashpw(
                random_password.encode("utf-8"),
                bcrypt.gensalt(rounds=BCRYPT_WORK_FACTOR),
            ).decode("utf-8")
            safe_first = (first_name or "")[:100]
            safe_last = (last_name or "")[:100]
            user = UserRepository.create_user(
                email=normalized_email,
                first_name=safe_first,
                last_name=safe_last,
                display_name=None,
                password_hash=password_hash,
                role=UserRole.ATTENDEE,
                google_id=google_id,
            )
            user = UserRepository.get_by_google_id(google_id)
        return AuthService.issue_tokens(user)

    @staticmethod
    def refresh(raw_refresh_token):
        token_hash = AuthService._hash_refresh_token(raw_refresh_token)
        stored = RefreshTokenRepository.get_by_hash(token_hash)
        if stored is None or stored.is_revoked or stored.expires_at <= timezone.now():
            raise InvalidRefreshTokenException("Invalid or expired refresh token.")

        new_raw_refresh, new_hash, new_expires_at = AuthService._create_refresh_token_data()
        access_token, expires_in = JwtTokenService.generate_access_token(stored.user)
        RefreshTokenRepository.rotate(stored, new_hash, new_expires_at)
        return {
            "accessToken": access_token,
            "refreshToken": new_raw_refresh,
            "expiresIn": expires_in,
        }

    @staticmethod
    def logout(user_id, raw_refresh_token):
        token_hash = AuthService._hash_refresh_token(raw_refresh_token)
        RefreshTokenRepository.revoke(token_hash=token_hash, user_id=user_id)

    @staticmethod
    def to_dto(user, roles=None):
        if roles is None:
            roles = [r.role for r in user.roles.all()]
        display_name = user.display_name if user.display_name else f"{user.first_name} {user.last_name}"
        return {
            "id": str(user.id),
            "email": user.email,
            "firstName": user.first_name,
            "lastName": user.last_name,
            "displayName": display_name,
            "roles": roles,
        }


class UserRoleService:
    @staticmethod
    def set_organizer(user_id, granted: bool, actor: CurrentActor):
        actor.require(Authority.USERS_ROLES_MANAGE)
        if UserRepository.get_by_id(user_id) is None:
            raise NotFoundException("The user does not exist.")
        UserRepository.set_organizer(user_id, granted)
