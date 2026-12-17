import uuid
from django.db import models


class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Course(models.Model):
    title = models.CharField(max_length=200, db_index=True)
    description = models.TextField(blank=True, default="")
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name="courses")
    organizer = models.ForeignKey(
        "AppUser",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="organized_courses",
    )
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0.00)
    cover_image_path = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["created_at", "id"], name="ix_course_created_at_id"),
        ]

    def __str__(self):
        return self.title


class Enrollment(models.Model):
    STATUS_CHOICES = [
        ("Pending", "Pending"),
        ("Confirmed", "Confirmed"),
        ("Cancelled", "Cancelled"),
    ]

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="enrollments")
    user = models.ForeignKey(
        "AppUser",
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="enrollments",
    )
    student_name = models.CharField(max_length=100)
    student_email = models.EmailField(max_length=320)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="Pending")
    enrolled_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-enrolled_at", "id"]

    def __str__(self):
        return f"{self.student_name} -> {self.course.title}"


class UserRole:
    ATTENDEE = "Attendee"
    ORGANIZER = "Organizer"
    ADMIN = "Admin"

    CHOICES = [
        (ATTENDEE, ATTENDEE),
        (ORGANIZER, ORGANIZER),
        (ADMIN, ADMIN),
    ]


class Authority:
    REGISTRATIONS_CREATE_OWN = "RegistrationsCreateOwn"
    REGISTRATIONS_READ_OWN = "RegistrationsReadOwn"
    EVENTS_CREATE = "EventsCreate"
    EVENTS_UPDATE_OWN = "EventsUpdateOwn"
    EVENTS_COVER_OWN = "EventsCoverOwn"
    REGISTRATIONS_READ_EVENT = "RegistrationsReadEvent"
    EVENTS_UPDATE_ANY = "EventsUpdateAny"
    EVENTS_COVER_ANY = "EventsCoverAny"
    EVENTS_DELETE_ANY = "EventsDeleteAny"
    REGISTRATIONS_READ_ANY = "RegistrationsReadAny"
    USERS_ROLES_MANAGE = "UsersRolesManage"


class RoleAuthorities:
    @staticmethod
    def for_role(role):
        if role == UserRole.ATTENDEE:
            return [
                Authority.REGISTRATIONS_CREATE_OWN,
                Authority.REGISTRATIONS_READ_OWN,
            ]
        if role == UserRole.ORGANIZER:
            return [
                Authority.EVENTS_CREATE,
                Authority.EVENTS_UPDATE_OWN,
                Authority.EVENTS_COVER_OWN,
                Authority.REGISTRATIONS_READ_EVENT,
            ]
        if role == UserRole.ADMIN:
            return [
                Authority.REGISTRATIONS_CREATE_OWN,
                Authority.REGISTRATIONS_READ_OWN,
                Authority.EVENTS_CREATE,
                Authority.EVENTS_UPDATE_OWN,
                Authority.EVENTS_COVER_OWN,
                Authority.REGISTRATIONS_READ_EVENT,
                Authority.EVENTS_UPDATE_ANY,
                Authority.EVENTS_COVER_ANY,
                Authority.EVENTS_DELETE_ANY,
                Authority.REGISTRATIONS_READ_ANY,
                Authority.USERS_ROLES_MANAGE,
            ]
        return []

    @staticmethod
    def for_roles(roles):
        result = []
        for role in roles:
            for auth in RoleAuthorities.for_role(role):
                if auth not in result:
                    result.append(auth)
        return result


class AppUser(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(max_length=320, unique=True)
    google_id = models.CharField(max_length=255, null=True, blank=True, unique=True)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    display_name = models.CharField(max_length=80, null=True, blank=True)
    password_hash = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "Users"

    def __str__(self):
        return self.email


class UserRoleAssignment(models.Model):
    user = models.ForeignKey(AppUser, on_delete=models.CASCADE, related_name="roles")
    role = models.CharField(max_length=20, choices=UserRole.CHOICES)

    class Meta:
        db_table = "UserRoles"
        constraints = [
            models.UniqueConstraint(fields=["user", "role"], name="pk_user_roles"),
        ]

    def __str__(self):
        return f"{self.user.email}: {self.role}"


class RefreshToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(AppUser, on_delete=models.CASCADE, related_name="refresh_tokens")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    is_revoked = models.BooleanField(default=False)

    class Meta:
        db_table = "RefreshTokens"

    def __str__(self):
        return f"{self.user.email} ({self.id})"
