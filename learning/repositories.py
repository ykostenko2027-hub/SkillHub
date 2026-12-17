from django.db import IntegrityError, transaction
from django.db.models import Count
from .exceptions import ConflictException, InvalidRefreshTokenException
from .models import AppUser, Course, Enrollment, RefreshToken, UserRole, UserRoleAssignment


class CourseRepository:
    @staticmethod
    def get_all():
        return (
            Course.objects.select_related("category")
            .annotate(enrollment_count=Count("enrollments"))
            .order_by("created_at", "id")
        )

    @staticmethod
    def get_by_id(pk):
        return (
            Course.objects.select_related("category")
            .annotate(enrollment_count=Count("enrollments"))
            .filter(id=pk)
            .first()
        )

    @staticmethod
    def update_cover(course, file_name):
        course.cover_image_path = file_name
        course.save(update_fields=["cover_image_path"])
        return course

    @staticmethod
    def delete(course):
        course.delete()


class EnrollmentRepository:
    @staticmethod
    def get_for_course(course_id, user_id=None):
        queryset = Enrollment.objects.filter(course_id=course_id)
        if user_id is not None:
            queryset = queryset.filter(user_id=user_id)
        return queryset.order_by("enrolled_at", "id")

    @staticmethod
    def exists(course_id, user_id):
        return Enrollment.objects.filter(
            course_id=course_id,
            user_id=user_id,
        ).exists()

    @staticmethod
    def count(course_id):
        return Enrollment.objects.filter(course_id=course_id).count()

    @staticmethod
    def create(course, user_id, student_name, student_email):
        return Enrollment.objects.create(
            course=course,
            user_id=user_id,
            student_name=student_name.strip(),
            student_email=student_email.strip(),
        )


class UserRepository:
    @staticmethod
    def get_by_email(email):
        return (
            AppUser.objects.prefetch_related("roles")
            .filter(email=email)
            .first()
        )

    @staticmethod
    def get_by_id(user_id):
        return (
            AppUser.objects.prefetch_related("roles")
            .filter(id=user_id)
            .first()
        )

    @staticmethod
    def get_by_google_id(google_id):
        return (
            AppUser.objects.prefetch_related("roles")
            .filter(google_id=google_id)
            .first()
        )

    @staticmethod
    def create_user(email, first_name, last_name, display_name, password_hash, role, google_id=None):
        try:
            with transaction.atomic():
                user = AppUser.objects.create(
                    email=email,
                    google_id=google_id,
                    first_name=first_name,
                    last_name=last_name,
                    display_name=display_name,
                    password_hash=password_hash,
                )
                UserRoleAssignment.objects.create(user=user, role=role)
                return user
        except IntegrityError:
            raise ConflictException("An account with this email already exists.")

    @staticmethod
    def set_organizer(user_id, granted):
        if granted:
            UserRoleAssignment.objects.get_or_create(
                user_id=user_id,
                role=UserRole.ORGANIZER,
            )
        else:
            UserRoleAssignment.objects.filter(
                user_id=user_id,
                role=UserRole.ORGANIZER,
            ).delete()

    @staticmethod
    def grant_role(user_id, role):
        UserRoleAssignment.objects.get_or_create(
            user_id=user_id,
            role=role,
        )


class RefreshTokenRepository:
    @staticmethod
    def create(token_hash, user, expires_at):
        return RefreshToken.objects.create(
            token_hash=token_hash,
            user=user,
            expires_at=expires_at,
        )

    @staticmethod
    def get_by_hash(token_hash):
        return (
            RefreshToken.objects.select_related("user")
            .prefetch_related("user__roles")
            .filter(token_hash=token_hash)
            .first()
        )

    @staticmethod
    def rotate(old_token, new_token_hash, new_expires_at):
        with transaction.atomic():
            updated = RefreshToken.objects.filter(
                id=old_token.id,
                is_revoked=False,
            ).update(is_revoked=True)
            if updated == 0:
                raise InvalidRefreshTokenException("Invalid or expired refresh token.")
            return RefreshToken.objects.create(
                token_hash=new_token_hash,
                user=old_token.user,
                expires_at=new_expires_at,
            )

    @staticmethod
    def revoke(token_hash, user_id):
        RefreshToken.objects.filter(
            token_hash=token_hash,
            user_id=user_id,
            is_revoked=False,
        ).update(is_revoked=True)
