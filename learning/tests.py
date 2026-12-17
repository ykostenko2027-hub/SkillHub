from decimal import Decimal
import logging
import os
import time
import uuid
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APIClient
from SkillHub.config import AppOptions
from .background_jobs import (
    BackgroundJobStatus,
    BackgroundTaskQueue,
    InMemoryJobStatusStore,
    confirmation_sender,
    job_status_store,
)
from .exchange_rate import ExchangeRate, exchange_rate_client
from .models import (
    AppUser,
    Authority,
    Category,
    Course,
    Enrollment,
    RefreshToken,
    RoleAuthorities,
    UserRole,
    UserRoleAssignment,
)
from .repositories import UserRepository
from .services import AuthService
from .storage import LocalCoverImageStorage


def setUpModule():
    exchange_rate_client.cache.set("USD", ExchangeRate("USD", Decimal("40.00")), 3600)


def tearDownModule():
    exchange_rate_client.cache.clear()


class ConfigurationTests(TestCase):
    def test_environment_defaults(self):
        self.assertEqual(AppOptions.MAX_FILE_SIZE_BY_ENV["development"], 10)
        self.assertEqual(AppOptions.MAX_FILE_SIZE_BY_ENV["staging"], 7)
        self.assertEqual(AppOptions.MAX_FILE_SIZE_BY_ENV["production"], 5)

    def test_validation_fails_on_empty_secret_key(self):
        original = AppOptions.SECRET_KEY
        try:
            AppOptions.SECRET_KEY = ""
            with self.assertRaises(ImproperlyConfigured):
                AppOptions.validate()
        finally:
            AppOptions.SECRET_KEY = original

    def test_validation_fails_on_invalid_file_size(self):
        original = AppOptions.MAX_FILE_SIZE_MB
        try:
            AppOptions.MAX_FILE_SIZE_MB = 0
            with self.assertRaises(ImproperlyConfigured):
                AppOptions.validate()

            AppOptions.MAX_FILE_SIZE_MB = 11
            with self.assertRaises(ImproperlyConfigured):
                AppOptions.validate()
        finally:
            AppOptions.MAX_FILE_SIZE_MB = original

    def test_validation_fails_on_empty_jwt_secret(self):
        original = AppOptions.JWT_SECRET
        try:
            AppOptions.JWT_SECRET = ""
            with self.assertRaises(ImproperlyConfigured):
                AppOptions.validate()
        finally:
            AppOptions.JWT_SECRET = original

    def test_validation_fails_on_demo_key_in_production(self):
        orig_env = AppOptions.ENVIRONMENT
        orig_key = AppOptions.SECRET_KEY
        try:
            AppOptions.ENVIRONMENT = "production"
            AppOptions.SECRET_KEY = "insecure-demo-key"
            with self.assertRaises(ImproperlyConfigured):
                AppOptions.validate()
        finally:
            AppOptions.ENVIRONMENT = orig_env
            AppOptions.SECRET_KEY = orig_key


class ErrorHandlingAndApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        user_dto = AuthService.register("tester@example.com", "Password1", "Test", "User")
        UserRepository.grant_role(uuid.UUID(user_dto["id"]), UserRole.ORGANIZER)
        tokens = AuthService.login("tester@example.com", "Password1")
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens['accessToken']}")
        self.category = Category.objects.create(name="IT")
        self.course = Course.objects.create(
            title="Python",
            category=self.category,
            organizer_id=uuid.UUID(user_dto["id"]),
            price=100.0,
        )

    def tearDown(self):
        upload_dir = LocalCoverImageStorage.get_upload_dir()
        if os.path.exists(upload_dir):
            for file_name in os.listdir(upload_dir):
                file_path = os.path.join(upload_dir, file_name)
                try:
                    os.remove(file_path)
                except OSError:
                    pass

    def test_health_check(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"status": "ok"})

    def test_validation_error_returns_400(self):
        response = self.client.post(
            "/api/courses/",
            {"title": ""},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 400)
        self.assertEqual(response.data["title"], "Validation error")

    def test_not_found_returns_404(self):
        response = self.client.get("/api/courses/99999/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 404)
        self.assertEqual(response.data["title"], "Resource not found")
        self.assertIn("99999", response.data["detail"])

    def test_conflict_returns_409(self):
        self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {"student_name": "Ivan", "student_email": "ivan@test.com"},
            format="json",
        )
        response = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {"student_name": "Ivan", "student_email": "ivan@test.com"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 409)
        self.assertEqual(response.data["title"], "Resource conflict")

    def test_capacity_exceeded_returns_422(self):
        for i in range(10):
            Enrollment.objects.create(
                course=self.course,
                student_name=f"Student {i}",
                student_email=f"student{i}@test.com",
            )
        response = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {"student_name": "Extra", "student_email": "extra@test.com"},
            format="json",
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 422)
        self.assertEqual(response.data["title"], "Business rule violation")

    def test_unexpected_error_returns_500(self):
        from unittest.mock import patch
        with patch("learning.services.CourseService.get_courses", side_effect=Exception("DB failure")):
            response = self.client.get("/api/courses/")
            self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
            self.assertEqual(response["Content-Type"], "application/problem+json")
            self.assertEqual(response.data["status"], 500)
            self.assertEqual(response.data["title"], "An unexpected error occurred")
            self.assertEqual(response.data["detail"], "The server could not complete the request.")
            self.assertNotIn("DB failure", str(response.data["detail"]))

    def test_n_plus_one_prevention(self):
        for i in range(5):
            c = Course.objects.create(title=f"Course {i}", category=self.category)
            Enrollment.objects.create(course=c, student_name=f"S {i}", student_email=f"s{i}@test.com")
        with self.assertNumQueries(2):
            response = self.client.get("/api/courses/")
            self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_swagger_ui_available(self):
        response = self.client.get("/swagger/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_openapi_schema_available(self):
        response = self.client.get("/api/schema/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_swagger_json_available(self):
        response = self.client.get("/swagger/v1/swagger.json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_upload_cover_success(self):
        file_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        image = SimpleUploadedFile("cover.png", file_content, content_type="image/png")
        response = self.client.post(
            f"/api/courses/{self.course.id}/cover/",
            {"cover": image},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["cover_image_url"], f"/api/courses/{self.course.id}/cover/")
        self.course.refresh_from_db()
        self.assertIsNotNone(self.course.cover_image_path)
        self.assertTrue(self.course.cover_image_path.endswith(".png"))
        path = LocalCoverImageStorage.get_path(self.course.cover_image_path)
        self.assertTrue(os.path.exists(path))

    def test_get_cover_success(self):
        file_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        image = SimpleUploadedFile("cover.png", file_content, content_type="image/png")
        self.client.post(
            f"/api/courses/{self.course.id}/cover/",
            {"cover": image},
            format="multipart",
        )
        response = self.client.get(f"/api/courses/{self.course.id}/cover/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(b"".join(response.streaming_content), file_content)

    def test_upload_cover_invalid_type_returns_400(self):
        text_file = SimpleUploadedFile("notes.txt", b"plain text", content_type="text/plain")
        response = self.client.post(
            f"/api/courses/{self.course.id}/cover/",
            {"cover": text_file},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["title"], "Invalid cover image")
        self.course.refresh_from_db()
        self.assertIsNone(self.course.cover_image_path)

    def test_upload_cover_non_existent_course_returns_404(self):
        file_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        image = SimpleUploadedFile("cover.png", file_content, content_type="image/png")
        response = self.client.post(
            "/api/courses/99999/cover/",
            {"cover": image},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response["Content-Type"], "application/problem+json")

    def test_delete_cover_success(self):
        file_content = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        image = SimpleUploadedFile("cover.png", file_content, content_type="image/png")
        self.client.post(
            f"/api/courses/{self.course.id}/cover/",
            {"cover": image},
            format="multipart",
        )
        self.course.refresh_from_db()
        old_path = LocalCoverImageStorage.get_path(self.course.cover_image_path)
        self.assertTrue(os.path.exists(old_path))

        del_response = self.client.delete(f"/api/courses/{self.course.id}/cover/")
        self.assertEqual(del_response.status_code, status.HTTP_204_NO_CONTENT)
        self.course.refresh_from_db()
        self.assertIsNone(self.course.cover_image_path)
        self.assertFalse(os.path.exists(old_path))

        get_response = self.client.get(f"/api/courses/{self.course.id}/cover/")
        self.assertEqual(get_response.status_code, status.HTTP_404_NOT_FOUND)

    def test_replace_cover_deletes_previous_file(self):
        image1 = SimpleUploadedFile("cover1.png", b"\x89PNG\r\n\x1a\n1", content_type="image/png")
        self.client.post(f"/api/courses/{self.course.id}/cover/", {"cover": image1}, format="multipart")
        self.course.refresh_from_db()
        first_path = LocalCoverImageStorage.get_path(self.course.cover_image_path)
        self.assertTrue(os.path.exists(first_path))

        image2 = SimpleUploadedFile("cover2.jpg", b"\xff\xd8\xff2", content_type="image/jpeg")
        self.client.post(f"/api/courses/{self.course.id}/cover/", {"cover": image2}, format="multipart")
        self.course.refresh_from_db()
        second_path = LocalCoverImageStorage.get_path(self.course.cover_image_path)
        self.assertTrue(os.path.exists(second_path))
        self.assertFalse(os.path.exists(first_path))


class BackgroundJobsTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="DevOps")
        self.course = Course.objects.create(
            title="Kubernetes",
            category=self.category,
            price=200.0,
        )
        self.orig_delay = confirmation_sender.delay
        confirmation_sender.delay = 0
        self.bg_logger = logging.getLogger("learning.background_jobs")
        self.orig_disabled = self.bg_logger.disabled
        self.bg_logger.disabled = True

    def tearDown(self):
        self.bg_logger.disabled = self.orig_disabled
        confirmation_sender.delay = self.orig_delay
        job_status_store.clear()

    def test_task_queue_enqueue_dequeue(self):
        queue_instance = BackgroundTaskQueue()
        work_item = lambda token: None
        queue_instance.enqueue(work_item)
        dequeued = queue_instance.dequeue()
        self.assertIs(dequeued, work_item)

    def test_job_status_store_lifecycle(self):
        store = InMemoryJobStatusStore()
        job_id = store.create_job()
        self.assertEqual(store.get_status(job_id), BackgroundJobStatus.PENDING)
        store.set_status(job_id, BackgroundJobStatus.DONE)
        self.assertEqual(store.get_status(job_id), BackgroundJobStatus.DONE)
        random_id = uuid.uuid4()
        self.assertIsNone(store.get_status(random_id))

    def test_create_enrollment_enqueues_background_task_and_finishes_done(self):
        AuthService.register("oksana@example.com", "Password1", "Oksana", "Koval")
        tokens = AuthService.login("oksana@example.com", "Password1")
        response = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {tokens['accessToken']}",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("jobId", response.data)
        self.assertIn("registration", response.data)
        self.assertEqual(response.data["registration"]["student_name"], "Oksana")
        job_id = response.data["jobId"]

        final_status = None
        for _ in range(20):
            status_response = self.client.get(f"/jobs/{job_id}/")
            self.assertEqual(status_response.status_code, status.HTTP_200_OK)
            final_status = status_response.data["status"]
            if final_status == BackgroundJobStatus.DONE:
                break
            time.sleep(0.05)

        self.assertEqual(final_status, BackgroundJobStatus.DONE)

    def test_unknown_job_id_returns_404_problem_details(self):
        non_existent_id = "00000000-0000-0000-0000-000000000001"
        response = self.client.get(f"/jobs/{non_existent_id}/")
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 404)
        self.assertEqual(response.data["title"], "Resource not found")
        self.assertIn(non_existent_id, response.data["detail"])

    def test_failed_job_and_worker_resilience(self):
        AuthService.register("fail@example.com", "Password1", "Failing", "Student")
        fail_tokens = AuthService.login("fail@example.com", "Password1")
        response_failed = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {fail_tokens['accessToken']}",
        )
        self.assertEqual(response_failed.status_code, status.HTTP_201_CREATED)
        failed_job_id = response_failed.data["jobId"]

        final_status_failed = None
        for _ in range(20):
            res = self.client.get(f"/jobs/{failed_job_id}/")
            final_status_failed = res.data["status"]
            if final_status_failed == BackgroundJobStatus.FAILED:
                break
            time.sleep(0.05)
        self.assertEqual(final_status_failed, BackgroundJobStatus.FAILED)

        AuthService.register("success@example.com", "Password1", "Successful", "Student")
        ok_tokens = AuthService.login("success@example.com", "Password1")
        response_ok = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {ok_tokens['accessToken']}",
        )
        self.assertEqual(response_ok.status_code, status.HTTP_201_CREATED)
        ok_job_id = response_ok.data["jobId"]

        final_status_ok = None
        for _ in range(20):
            res = self.client.get(f"/jobs/{ok_job_id}/")
            final_status_ok = res.data["status"]
            if final_status_ok == BackgroundJobStatus.DONE:
                break
            time.sleep(0.05)
        self.assertEqual(final_status_ok, BackgroundJobStatus.DONE)

    def test_in_memory_job_lost_after_store_cleared(self):
        AuthService.register("memory@example.com", "Password1", "Memory", "Test")
        mem_tokens = AuthService.login("memory@example.com", "Password1")
        response = self.client.post(
            f"/api/courses/{self.course.id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {mem_tokens['accessToken']}",
        )
        job_id = response.data["jobId"]
        job_status_store.clear()
        res = self.client.get(f"/jobs/{job_id}/")
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(Enrollment.objects.filter(student_email="memory@example.com").exists())


class QueryOptimizationAndPaginationTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="Data")
        self.course = Course.objects.create(title="SQL Tuning", category=self.category, price=150.0)

    def test_course_composite_index_defined(self):
        index_names = [idx.name for idx in Course._meta.indexes]
        self.assertIn("ix_course_created_at_id", index_names)

    def test_page_size_over_100_returns_400(self):
        response = self.client.get("/api/courses/?page_size=101")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 400)


class AuthRegistrationAndLoginTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_register_success_normalizes_email_and_assigns_attendee_role(self):
        response = self.client.post(
            "/auth/register",
            {
                "email": "  Student14@Example.com  ",
                "password": "Password1",
                "firstName": "  Оксана ",
                "lastName": " Коваль  ",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["email"], "student14@example.com")
        self.assertEqual(response.data["firstName"], "Оксана")
        self.assertEqual(response.data["lastName"], "Коваль")
        self.assertEqual(response.data["displayName"], "Оксана Коваль")
        self.assertEqual(response.data["roles"], ["Attendee"])
        self.assertNotIn("password", response.data)
        self.assertNotIn("passwordHash", response.data)

        user = AppUser.objects.get(email="student14@example.com")
        self.assertTrue(user.password_hash.startswith("$2b$12$"))
        self.assertNotEqual(user.password_hash, "Password1")
        self.assertTrue(UserRoleAssignment.objects.filter(user=user, role="Attendee").exists())

    def test_register_with_custom_display_name(self):
        response = self.client.post(
            "/auth/register",
            {
                "email": "custom@example.com",
                "password": "Password1",
                "firstName": "Оксана",
                "lastName": "Коваль",
                "displayName": "  Oksana K.  ",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["displayName"], "Oksana K.")

    def test_register_duplicate_email_returns_409(self):
        payload = {
            "email": "student14@example.com",
            "password": "Password1",
            "firstName": "Оксана",
            "lastName": "Коваль",
        }
        self.client.post("/auth/register", payload, format="json")
        response = self.client.post(
            "/auth/register",
            {**payload, "email": "STUDENT14@EXAMPLE.COM"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response["Content-Type"], "application/problem+json")
        self.assertEqual(response.data["status"], 409)
        self.assertEqual(response.data["detail"], "An account with this email already exists.")

    def test_login_success_and_invalid_credentials_return_401(self):
        self.client.post(
            "/auth/register",
            {
                "email": "student14@example.com",
                "password": "Password1",
                "firstName": "Оксана",
                "lastName": "Коваль",
            },
            format="json",
        )
        ok_res = self.client.post(
            "/auth/login",
            {"email": "  STUDENT14@example.com ", "password": "Password1"},
            format="json",
        )
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_res["Cache-Control"], "no-store")
        self.assertIn("accessToken", ok_res.data)
        self.assertIn("refreshToken", ok_res.data)
        self.assertEqual(ok_res.data["expiresIn"], 900)
        self.assertNotIn("email", ok_res.data)

        wrong_pw = self.client.post(
            "/auth/login",
            {"email": "student14@example.com", "password": "Password2"},
            format="json",
        )
        self.assertEqual(wrong_pw.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(wrong_pw["Content-Type"], "application/problem+json")
        self.assertEqual(wrong_pw.data["title"], "Invalid credentials")
        self.assertEqual(wrong_pw.data["detail"], "Invalid email or password.")

        unknown_user = self.client.post(
            "/auth/login",
            {"email": "nobody@example.com", "password": "Password1"},
            format="json",
        )
        self.assertEqual(unknown_user.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(unknown_user.data["title"], wrong_pw.data["title"])
        self.assertEqual(unknown_user.data["detail"], wrong_pw.data["detail"])

    def test_invalid_passwords_and_whitespace_names_return_400(self):
        invalid_passwords = [
            "Pass1",
            "password1",
            "PASSWORD1",
            "PasswordOnly",
            "Пароль123",
            "Password 1",
            "Password1!",
        ]
        for pwd in invalid_passwords:
            res = self.client.post(
                "/auth/register",
                {
                    "email": "test@example.com",
                    "password": pwd,
                    "firstName": "Оксана",
                    "lastName": "Коваль",
                },
                format="json",
            )
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

        blank_name_res = self.client.post(
            "/auth/register",
            {
                "email": "test@example.com",
                "password": "Password1",
                "firstName": "   ",
                "lastName": "Коваль",
            },
            format="json",
        )
        self.assertEqual(blank_name_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_role_injection_in_register_is_ignored(self):
        response = self.client.post(
            "/auth/register",
            {
                "email": "hacker@example.com",
                "password": "Password1",
                "firstName": "Іван",
                "lastName": "Петренко",
                "roles": ["Admin"],
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["roles"], ["Attendee"])


class JwtAndRefreshTokenTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="Security")
        self.user_dto = AuthService.register("jwt@example.com", "DemoPassword15", "Олена", "Коваль")

    def _login(self):
        res = self.client.post(
            "/auth/login",
            {"email": "jwt@example.com", "password": "DemoPassword15"},
            format="json",
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        return res.data

    def test_auth_me_requires_valid_bearer_token(self):
        no_auth = self.client.get("/auth/me")
        self.assertEqual(no_auth.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(no_auth["WWW-Authenticate"], "Bearer")

        bad_auth = self.client.get("/auth/me", HTTP_AUTHORIZATION="Bearer not-a-token")
        self.assertEqual(bad_auth.status_code, status.HTTP_401_UNAUTHORIZED)

        tokens = self._login()
        ok = self.client.get("/auth/me", HTTP_AUTHORIZATION=f"Bearer {tokens['accessToken']}")
        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(ok.data["id"], self.user_dto["id"])
        self.assertEqual(ok.data["email"], "jwt@example.com")
        self.assertEqual(ok.data["roles"], ["Attendee"])

    def test_protected_course_create_and_enrollment_require_jwt(self):
        unauth_course = self.client.post(
            "/api/courses/",
            {"title": "JWT Course", "category": self.category.id, "price": "100.00"},
            format="json",
        )
        self.assertEqual(unauth_course.status_code, status.HTTP_401_UNAUTHORIZED)

        attendee_tokens = self._login()
        attendee_create = self.client.post(
            "/api/courses/",
            {"title": "JWT Course", "category": self.category.id, "price": "100.00"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {attendee_tokens['accessToken']}",
        )
        self.assertEqual(attendee_create.status_code, status.HTTP_403_FORBIDDEN)

        UserRepository.grant_role(uuid.UUID(self.user_dto["id"]), UserRole.ORGANIZER)
        tokens = self._login()
        auth_header = f"Bearer {tokens['accessToken']}"
        created = self.client.post(
            "/api/courses/",
            {"title": "JWT Course", "category": self.category.id, "price": "100.00"},
            format="json",
            HTTP_AUTHORIZATION=auth_header,
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED)
        course_id = created.data["id"]

        public_get = self.client.get(f"/api/courses/{course_id}/")
        self.assertEqual(public_get.status_code, status.HTTP_200_OK)

        unauth_enroll = self.client.post(
            f"/api/courses/{course_id}/enrollments/",
            {},
            format="json",
        )
        self.assertEqual(unauth_enroll.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_refresh_token_rotation_and_reuse_rejected(self):
        pair1 = self._login()
        self.assertEqual(RefreshToken.objects.count(), 1)
        stored = RefreshToken.objects.first()
        self.assertNotEqual(stored.token_hash, pair1["refreshToken"])
        self.assertEqual(len(stored.token_hash), 64)

        refresh_res = self.client.post(
            "/auth/refresh",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
        )
        self.assertEqual(refresh_res.status_code, status.HTTP_200_OK)
        self.assertEqual(refresh_res["Cache-Control"], "no-store")
        pair2 = refresh_res.data
        self.assertNotEqual(pair2["refreshToken"], pair1["refreshToken"])

        reuse_res = self.client.post(
            "/auth/refresh",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
        )
        self.assertEqual(reuse_res.status_code, status.HTTP_401_UNAUTHORIZED)

        me_res = self.client.get("/auth/me", HTTP_AUTHORIZATION=f"Bearer {pair2['accessToken']}")
        self.assertEqual(me_res.status_code, status.HTTP_200_OK)

    def test_logout_revokes_only_current_session_and_is_idempotent(self):
        pair1 = self._login()
        pair2 = self._login()

        unauth_logout = self.client.post(
            "/auth/logout",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
        )
        self.assertEqual(unauth_logout.status_code, status.HTTP_401_UNAUTHORIZED)

        logout1 = self.client.post(
            "/auth/logout",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {pair1['accessToken']}",
        )
        self.assertEqual(logout1.status_code, status.HTTP_204_NO_CONTENT)

        logout_again = self.client.post(
            "/auth/logout",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {pair1['accessToken']}",
        )
        self.assertEqual(logout_again.status_code, status.HTTP_204_NO_CONTENT)

        revoked_refresh = self.client.post(
            "/auth/refresh",
            {"refreshToken": pair1["refreshToken"]},
            format="json",
        )
        self.assertEqual(revoked_refresh.status_code, status.HTTP_401_UNAUTHORIZED)

        other_session_refresh = self.client.post(
            "/auth/refresh",
            {"refreshToken": pair2["refreshToken"]},
            format="json",
        )
        self.assertEqual(other_session_refresh.status_code, status.HTTP_200_OK)


class PermissionsAndOwnershipTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="Backend")

        self.admin_dto = AuthService.register("admin@example.com", "Password1", "Admin", "One")
        UserRepository.grant_role(uuid.UUID(self.admin_dto["id"]), UserRole.ADMIN)
        self.admin_tokens = AuthService.login("admin@example.com", "Password1")

        self.org1_dto = AuthService.register("org1@example.com", "Password1", "Олена", "Коваль")
        self.org2_dto = AuthService.register("org2@example.com", "Password1", "Андрій", "Мельник")
        self.att_dto = AuthService.register("att@example.com", "Password1", "Іван", "Студент")

    def test_role_authorities_mapping(self):
        self.assertEqual(len(RoleAuthorities.for_role(UserRole.ATTENDEE)), 2)
        self.assertEqual(len(RoleAuthorities.for_role(UserRole.ORGANIZER)), 4)
        self.assertEqual(len(RoleAuthorities.for_role(UserRole.ADMIN)), 11)
        self.assertEqual(RoleAuthorities.for_role("Unknown"), [])
        combined = RoleAuthorities.for_roles([UserRole.ATTENDEE, UserRole.ADMIN])
        self.assertEqual(len(combined), 11)

    def test_admin_manages_organizer_role_and_jwt_snapshot_behavior(self):
        att_tokens = AuthService.login("att@example.com", "Password1")
        forbidden_grant = self.client.put(
            f"/users/{self.org1_dto['id']}/roles/Organizer",
            HTTP_AUTHORIZATION=f"Bearer {att_tokens['accessToken']}",
        )
        self.assertEqual(forbidden_grant.status_code, status.HTTP_403_FORBIDDEN)

        bad_role = self.client.put(
            f"/users/{self.org1_dto['id']}/roles/Admin",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(bad_role.status_code, status.HTTP_400_BAD_REQUEST)

        old_org1_tokens = AuthService.login("org1@example.com", "Password1")

        grant_res = self.client.put(
            f"/users/{self.org1_dto['id']}/roles/Organizer",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(grant_res.status_code, status.HTTP_204_NO_CONTENT)

        grant_again = self.client.put(
            f"/users/{self.org1_dto['id']}/roles/Organizer",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(grant_again.status_code, status.HTTP_204_NO_CONTENT)

        old_me = self.client.get(
            "/auth/me",
            HTTP_AUTHORIZATION=f"Bearer {old_org1_tokens['accessToken']}",
        )
        self.assertNotIn(Authority.EVENTS_CREATE, old_me.data["authorities"])

        refreshed = self.client.post(
            "/auth/refresh",
            {"refreshToken": old_org1_tokens["refreshToken"]},
            format="json",
        )
        new_me = self.client.get(
            "/auth/me",
            HTTP_AUTHORIZATION=f"Bearer {refreshed.data['accessToken']}",
        )
        self.assertIn(Authority.EVENTS_CREATE, new_me.data["authorities"])
        self.assertIn(Authority.REGISTRATIONS_CREATE_OWN, new_me.data["authorities"])

        revoke_res = self.client.delete(
            f"/users/{self.org1_dto['id']}/roles/Organizer",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(revoke_res.status_code, status.HTTP_204_NO_CONTENT)

        after_revoke_refresh = self.client.post(
            "/auth/refresh",
            {"refreshToken": refreshed.data["refreshToken"]},
            format="json",
        )
        after_me = self.client.get(
            "/auth/me",
            HTTP_AUTHORIZATION=f"Bearer {after_revoke_refresh.data['accessToken']}",
        )
        self.assertNotIn(Authority.EVENTS_CREATE, after_me.data["authorities"])

    def test_ownership_checks_and_filtered_enrollment_reading(self):
        UserRepository.grant_role(uuid.UUID(self.org1_dto["id"]), UserRole.ORGANIZER)
        UserRepository.grant_role(uuid.UUID(self.org2_dto["id"]), UserRole.ORGANIZER)
        org1_tokens = AuthService.login("org1@example.com", "Password1")
        org2_tokens = AuthService.login("org2@example.com", "Password1")
        att_tokens = AuthService.login("att@example.com", "Password1")

        create_res = self.client.post(
            "/api/courses/",
            {"title": "Auth Workshop", "category": self.category.id, "price": "50.00"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {org1_tokens['accessToken']}",
        )
        self.assertEqual(create_res.status_code, status.HTTP_201_CREATED)
        course_id = create_res.data["id"]
        self.assertEqual(str(create_res.data["organizer_id"]), self.org1_dto["id"])

        own_update = self.client.put(
            f"/api/courses/{course_id}/",
            {"title": "Updated by Owner", "category": self.category.id, "price": "60.00"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {org1_tokens['accessToken']}",
        )
        self.assertEqual(own_update.status_code, status.HTTP_200_OK)

        other_update = self.client.put(
            f"/api/courses/{course_id}/",
            {"title": "Hacked by Org2", "category": self.category.id, "price": "0.00"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {org2_tokens['accessToken']}",
        )
        self.assertEqual(other_update.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Course.objects.get(id=course_id).title, "Updated by Owner")

        admin_update = self.client.put(
            f"/api/courses/{course_id}/",
            {"title": "Updated by Admin", "category": self.category.id, "price": "70.00"},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(admin_update.status_code, status.HTTP_200_OK)

        org_delete = self.client.delete(
            f"/api/courses/{course_id}/",
            HTTP_AUTHORIZATION=f"Bearer {org1_tokens['accessToken']}",
        )
        self.assertEqual(org_delete.status_code, status.HTTP_403_FORBIDDEN)

        self.client.post(
            f"/api/courses/{course_id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {att_tokens['accessToken']}",
        )
        self.client.post(
            f"/api/courses/{course_id}/enrollments/",
            {},
            format="json",
            HTTP_AUTHORIZATION=f"Bearer {org2_tokens['accessToken']}",
        )

        detail_res = self.client.get(f"/api/courses/{course_id}/")
        self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
        self.assertEqual(detail_res.data["registrationCount"], 2)
        self.assertNotIn("enrollments", detail_res.data)

        att_list = self.client.get(
            f"/api/courses/{course_id}/enrollments/",
            HTTP_AUTHORIZATION=f"Bearer {att_tokens['accessToken']}",
        )
        self.assertEqual(att_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(att_list.data), 1)
        self.assertEqual(att_list.data[0]["student_email"], "att@example.com")

        owner_list = self.client.get(
            f"/api/courses/{course_id}/enrollments/",
            HTTP_AUTHORIZATION=f"Bearer {org1_tokens['accessToken']}",
        )
        self.assertEqual(owner_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(owner_list.data), 2)

        admin_list = self.client.get(
            f"/api/courses/{course_id}/enrollments/",
            HTTP_AUTHORIZATION=f"Bearer {self.admin_tokens['accessToken']}",
        )
        self.assertEqual(admin_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(admin_list.data), 2)


class InjectionProtectionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="AppSec")
        self.other_category = Category.objects.create(name="Other")

    def test_unsafe_sql_demonstrates_predicate_bypass_only_in_test_db(self):
        from django.db import connection
        Course.objects.create(title="First meetup", category=self.category)
        Course.objects.create(title="Second meetup", category=self.other_category)
        payload = "' OR '1'='1"

        with connection.cursor() as cursor:
            cursor.execute(f"SELECT id FROM learning_course WHERE title = '{payload}'")
            unsafe_rows = cursor.fetchall()

        safe_rows = list(Course.objects.filter(title=payload))
        self.assertEqual(len(unsafe_rows), 2)
        self.assertEqual(len(safe_rows), 0)

    def test_parameterized_sql_and_search_treat_payload_as_plain_text(self):
        from django.db import connection
        payload = "' OR '1'='1"
        matching = Course.objects.create(title=payload, category=self.category)
        Course.objects.create(title="Unrelated meetup", category=self.other_category)
        Course.objects.create(title="O'Reilly Workshop", category=self.other_category)

        orm_rows = list(Course.objects.filter(title=payload))
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM learning_course WHERE title = %s", [payload])
            param_rows = cursor.fetchall()

        self.assertEqual(len(orm_rows), 1)
        self.assertEqual(orm_rows[0].id, matching.id)
        self.assertEqual(len(param_rows), 1)
        self.assertEqual(param_rows[0][0], matching.id)

        api_res = self.client.get("/api/courses/", {"search": payload})
        self.assertEqual(api_res.status_code, status.HTTP_200_OK)
        self.assertEqual(api_res.data["total_count"], 1)
        self.assertEqual(api_res.data["items"][0]["id"], matching.id)

        apostrophe_res = self.client.get("/api/courses/", {"search": "O'Reilly"})
        self.assertEqual(apostrophe_res.status_code, status.HTTP_200_OK)
        self.assertEqual(apostrophe_res.data["total_count"], 1)

    def test_xss_card_encodes_only_in_safe_mode_and_db_stores_raw_text(self):
        from xss_demo import render_card_html
        raw_desc = "<script>alert('XSS')</script> C# & .NET: 2 < 3"
        course = Course.objects.create(
            title="Security workshop",
            description=raw_desc,
            category=self.category,
        )

        json_res = self.client.get(f"/api/courses/{course.id}/")
        self.assertEqual(json_res.status_code, status.HTTP_200_OK)
        self.assertEqual(json_res.data["description"], raw_desc)

        unsafe_html = render_card_html(course.title, course.description, encode=False)
        safe_html = render_card_html(course.title, course.description, encode=True)
        self.assertIn("<script>alert('XSS')</script>", unsafe_html)
        self.assertNotIn("<script>alert('XSS')</script>", safe_html)
        self.assertIn("&lt;script&gt;", safe_html)
        self.assertIn("&amp;", safe_html)


class CsrfDemoTests(TestCase):
    def test_csrf_token_validation_and_counter(self):
        from csrf_demo import (
            DemoRegistrations,
            build_csrf_token,
            sign_value,
            validate_csrf_token,
            verify_signed_value,
        )
        cookie_secret = "demo-cookie-secret"
        user_id = str(uuid.uuid4())
        signed = sign_value(user_id)
        self.assertEqual(verify_signed_value(signed), user_id)
        self.assertIsNone(verify_signed_value(signed + "tampered"))

        anon_token = build_csrf_token(cookie_secret, "anonymous")
        user_token = build_csrf_token(cookie_secret, user_id)
        self.assertTrue(validate_csrf_token(cookie_secret, user_id, user_token))
        self.assertFalse(validate_csrf_token(cookie_secret, user_id, anon_token))
        self.assertFalse(validate_csrf_token(cookie_secret, user_id, None))
        self.assertFalse(validate_csrf_token(None, user_id, user_token))

        reg = DemoRegistrations()
        self.assertEqual(reg.count(user_id), 0)
        self.assertEqual(reg.register(user_id), 1)
        self.assertEqual(reg.count(user_id), 1)


class CorsHttpsAndSecurityHeadersTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_cors_allows_configured_origin_and_blocks_other_origin(self):
        orig_origins = AppOptions.CORS_ALLOWED_ORIGINS
        try:
            AppOptions.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]

            allowed = self.client.get("/api/courses/", HTTP_ORIGIN="http://localhost:3000")
            self.assertEqual(allowed.status_code, status.HTTP_200_OK)
            self.assertEqual(allowed["Access-Control-Allow-Origin"], "http://localhost:3000")

            disallowed = self.client.get("/api/courses/", HTTP_ORIGIN="http://localhost:3001")
            self.assertEqual(disallowed.status_code, status.HTTP_200_OK)
            self.assertNotIn("Access-Control-Allow-Origin", disallowed)
        finally:
            AppOptions.CORS_ALLOWED_ORIGINS = orig_origins

    def test_cors_preflight_options_with_and_without_allowed_origin(self):
        orig_origins = AppOptions.CORS_ALLOWED_ORIGINS
        try:
            AppOptions.CORS_ALLOWED_ORIGINS = ["http://localhost:3000"]

            preflight_ok = self.client.options(
                "/api/courses/",
                HTTP_ORIGIN="http://localhost:3000",
                HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
                HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-demo",
            )
            self.assertEqual(preflight_ok.status_code, status.HTTP_204_NO_CONTENT)
            self.assertEqual(preflight_ok["Access-Control-Allow-Origin"], "http://localhost:3000")
            self.assertIn("GET", preflight_ok["Access-Control-Allow-Methods"])
            self.assertIn("x-demo", preflight_ok["Access-Control-Allow-Headers"].lower())

            preflight_blocked = self.client.options(
                "/api/courses/",
                HTTP_ORIGIN="http://localhost:3001",
                HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
                HTTP_ACCESS_CONTROL_REQUEST_HEADERS="x-demo",
            )
            self.assertEqual(preflight_blocked.status_code, status.HTTP_204_NO_CONTENT)
            self.assertNotIn("Access-Control-Allow-Origin", preflight_blocked)
        finally:
            AppOptions.CORS_ALLOWED_ORIGINS = orig_origins

    def test_security_headers_present_on_200_and_404(self):
        ok_res = self.client.get("/health/")
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_res["X-Content-Type-Options"], "nosniff")
        self.assertEqual(ok_res["X-Frame-Options"], "DENY")
        self.assertEqual(ok_res["Referrer-Policy"], "strict-origin-when-cross-origin")

        missing_res = self.client.get("/missing/")
        self.assertEqual(missing_res.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(missing_res["X-Content-Type-Options"], "nosniff")
        self.assertEqual(missing_res["X-Frame-Options"], "DENY")
        self.assertEqual(missing_res["Referrer-Policy"], "strict-origin-when-cross-origin")

    def test_https_redirect_307_and_hsts_behavior(self):
        orig_enforce = AppOptions.ENFORCE_HTTPS
        orig_port = AppOptions.HTTPS_PORT
        orig_env = AppOptions.ENVIRONMENT
        try:
            AppOptions.ENFORCE_HTTPS = True
            AppOptions.HTTPS_PORT = 7195

            redirect_res = self.client.get("/health/?probe=1", HTTP_HOST="localhost:5230")
            self.assertEqual(redirect_res.status_code, 307)
            self.assertEqual(redirect_res["Location"], "https://localhost:7195/health/?probe=1")
            self.assertEqual(redirect_res["X-Content-Type-Options"], "nosniff")

            dev_https = self.client.get("/health/", secure=True, HTTP_HOST="localhost:7195")
            self.assertEqual(dev_https.status_code, status.HTTP_200_OK)
            self.assertNotIn("Strict-Transport-Security", dev_https)

            AppOptions.ENVIRONMENT = "production"
            prod_localhost = self.client.get("/health/", secure=True, HTTP_HOST="localhost")
            self.assertNotIn("Strict-Transport-Security", prod_localhost)

            prod_domain = self.client.get("/health/", secure=True, HTTP_HOST="skillhub.example.com")
            self.assertEqual(prod_domain.status_code, status.HTTP_200_OK)
            self.assertEqual(prod_domain["Strict-Transport-Security"], "max-age=2592000")
        finally:
            AppOptions.ENFORCE_HTTPS = orig_enforce
            AppOptions.HTTPS_PORT = orig_port
            AppOptions.ENVIRONMENT = orig_env


class GoogleOAuthTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.orig_enabled = AppOptions.GOOGLE_ENABLED
        self.orig_cid = AppOptions.GOOGLE_CLIENT_ID
        self.orig_csec = AppOptions.GOOGLE_CLIENT_SECRET
        AppOptions.GOOGLE_ENABLED = True
        AppOptions.GOOGLE_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
        AppOptions.GOOGLE_CLIENT_SECRET = "test-client-secret"

    def tearDown(self):
        AppOptions.GOOGLE_ENABLED = self.orig_enabled
        AppOptions.GOOGLE_CLIENT_ID = self.orig_cid
        AppOptions.GOOGLE_CLIENT_SECRET = self.orig_csec

    def test_google_config_validation_and_disabled_503(self):
        AppOptions.GOOGLE_CLIENT_SECRET = ""
        with self.assertRaises(ImproperlyConfigured):
            AppOptions.validate()
        AppOptions.GOOGLE_CLIENT_SECRET = "test-client-secret"

        AppOptions.GOOGLE_ENABLED = False
        res = self.client.get("/auth/google/login")
        self.assertEqual(res.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(res.data["title"], "Google sign-in is disabled")

    def test_google_login_flow_creates_user_preserves_hash_and_roles_on_repeat(self):
        from unittest.mock import patch
        import urllib.parse

        login_res = self.client.get("/auth/google/login")
        self.assertEqual(login_res.status_code, 302)
        parsed = urllib.parse.urlparse(login_res["Location"])
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(qs["code_challenge_method"][0], "S256")
        self.assertIn("code_challenge", qs)
        state = qs["state"][0]

        mock_profile = {
            "sub": "google-sub-1001",
            "email": "Olena.Google@Example.com",
            "email_verified": True,
            "given_name": "Олена",
            "family_name": "Коваль",
        }
        with patch("learning.google_oauth.exchange_code_and_fetch_profile", return_value=mock_profile):
            cb_res = self.client.get("/auth/google/callback", {"code": "auth-code-1", "state": state})

        self.assertEqual(cb_res.status_code, status.HTTP_200_OK)
        self.assertEqual(cb_res["Referrer-Policy"], "no-referrer")
        self.assertIn("accessToken", cb_res.data)
        self.assertIn("refreshToken", cb_res.data)

        user = AppUser.objects.get(google_id="google-sub-1001")
        self.assertEqual(user.email, "olena.google@example.com")
        self.assertTrue(user.password_hash.startswith("$2b$12$"))
        first_hash = user.password_hash

        me_res = self.client.get("/auth/me", HTTP_AUTHORIZATION=f"Bearer {cb_res.data['accessToken']}")
        self.assertEqual(me_res.status_code, status.HTTP_200_OK)
        self.assertEqual(me_res.data["id"], str(user.id))
        self.assertEqual(me_res.data["roles"], ["Attendee"])

        UserRepository.grant_role(user.id, UserRole.ORGANIZER)

        login_res2 = self.client.get("/auth/google/login")
        state2 = urllib.parse.parse_qs(urllib.parse.urlparse(login_res2["Location"]).query)["state"][0]
        with patch("learning.google_oauth.exchange_code_and_fetch_profile", return_value=mock_profile):
            cb_res2 = self.client.get("/auth/google/callback", {"code": "auth-code-2", "state": state2})

        self.assertEqual(cb_res2.status_code, status.HTTP_200_OK)
        user.refresh_from_db()
        self.assertEqual(user.password_hash, first_hash)
        self.assertEqual(AppUser.objects.filter(google_id="google-sub-1001").count(), 1)

        me_res2 = self.client.get("/auth/me", HTTP_AUTHORIZATION=f"Bearer {cb_res2.data['accessToken']}")
        self.assertIn("Organizer", me_res2.data["roles"])

    def test_google_callback_rejects_invalid_state_replay_and_email_conflict(self):
        from unittest.mock import patch
        import urllib.parse

        no_state = self.client.get("/auth/google/callback")
        self.assertEqual(no_state.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(no_state.data["title"], "Google sign-in failed")

        login_res = self.client.get("/auth/google/login")
        state = urllib.parse.parse_qs(urllib.parse.urlparse(login_res["Location"]).query)["state"][0]

        tampered = self.client.get("/auth/google/callback", {"code": "c1", "state": state + "x"})
        self.assertEqual(tampered.status_code, status.HTTP_400_BAD_REQUEST)

        unverified_profile = {
            "sub": "google-sub-unverified",
            "email": "unverified@example.com",
            "email_verified": False,
        }
        login_res_u = self.client.get("/auth/google/login")
        state_u = urllib.parse.parse_qs(urllib.parse.urlparse(login_res_u["Location"]).query)["state"][0]
        with patch("learning.google_oauth.exchange_code_and_fetch_profile", return_value=unverified_profile):
            unverified_res = self.client.get("/auth/google/callback", {"code": "c2", "state": state_u})
        self.assertEqual(unverified_res.status_code, status.HTTP_400_BAD_REQUEST)

        AuthService.register("existing@example.com", "Password1", "Local", "User")
        conflict_profile = {
            "sub": "google-sub-conflict",
            "email": "existing@example.com",
            "email_verified": True,
            "given_name": "Local",
            "family_name": "User",
        }
        login_res_c = self.client.get("/auth/google/login")
        state_c = urllib.parse.parse_qs(urllib.parse.urlparse(login_res_c["Location"]).query)["state"][0]
        with patch("learning.google_oauth.exchange_code_and_fetch_profile", return_value=conflict_profile):
            conflict_res = self.client.get("/auth/google/callback", {"code": "c3", "state": state_c})
        self.assertEqual(conflict_res.status_code, status.HTTP_409_CONFLICT)
        self.assertIsNone(AppUser.objects.get(email="existing@example.com").google_id)


class ExternalExchangeRateTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="Finance")
        self.course = Course.objects.create(
            title="Python Pro",
            category=self.category,
            price=Decimal("415.00"),
        )
        self.rate_logger = logging.getLogger("learning.exchange_rate")
        self.orig_disabled = self.rate_logger.disabled
        self.rate_logger.disabled = True

    def tearDown(self):
        self.rate_logger.disabled = self.orig_disabled
        exchange_rate_client.cache.set("USD", ExchangeRate("USD", Decimal("40.00")), 3600)

    def _start_stub_server(self, state):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        class StubHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                state["calls"] += 1
                if state["delay"] > 0:
                    time.sleep(state["delay"])
                try:
                    self.send_response(state["status"])
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(state["body"].encode("utf-8"))
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), StubHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server

    def test_nbu_client_caches_success_and_empty_result_but_not_transient_failures(self):
        from .exchange_rate import InMemoryExchangeCache, NbuExchangeRateClient

        state = {
            "calls": 0,
            "delay": 0,
            "status": 200,
            "body": '[{"r030":840,"txt":"Долар США","rate":41.5,"cc":"USD"}]',
        }
        server = self._start_stub_server(state)
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            client = NbuExchangeRateClient(
                base_url=base_url,
                timeout_seconds=0.3,
                cache=InMemoryExchangeCache(max_size=10),
            )

            first = client.get_rate(" usd ")
            second = client.get_rate("USD")
            self.assertEqual(first, ExchangeRate("USD", Decimal("41.5")))
            self.assertEqual(first, second)
            self.assertEqual(state["calls"], 1)

            state["status"] = 200
            state["body"] = "[]"
            missing1 = client.get_rate("XXX")
            missing2 = client.get_rate("xxx")
            self.assertIsNone(missing1)
            self.assertIsNone(missing2)
            self.assertEqual(state["calls"], 2)

            state["status"] = 429
            state["body"] = "Too Many Requests"
            self.assertIsNone(client.get_rate("EUR"))

            state["status"] = 200
            state["body"] = '[{"cc":"EUR","rate":44.2}]'
            recovered = client.get_rate("EUR")
            self.assertEqual(recovered, ExchangeRate("EUR", Decimal("44.2")))

            state["delay"] = 0.6
            self.assertIsNone(client.get_rate("GBP"))

            state["delay"] = 0
            state["body"] = '[{"cc":"GBP","rate":52.0}]'
            after_timeout = client.get_rate("GBP")
            self.assertEqual(after_timeout, ExchangeRate("GBP", Decimal("52.0")))
        finally:
            server.shutdown()
            server.server_close()

    def test_course_endpoints_return_price_usd_and_gracefully_degrade_to_null(self):
        from unittest.mock import patch

        with patch(
            "learning.services.exchange_rate_client.get_rate",
            return_value=ExchangeRate("USD", Decimal("41.50")),
        ):
            detail_res = self.client.get(f"/api/courses/{self.course.id}/")
            self.assertEqual(detail_res.status_code, status.HTTP_200_OK)
            self.assertEqual(detail_res.data["price"], "415.00")
            self.assertEqual(detail_res.data["price_usd"], "10.00")

            list_res = self.client.get("/api/courses/")
            self.assertEqual(list_res.status_code, status.HTTP_200_OK)
            self.assertEqual(list_res.data["items"][0]["price_usd"], "10.00")

        with patch("learning.services.exchange_rate_client.get_rate", return_value=None):
            degraded_res = self.client.get(f"/api/courses/{self.course.id}/")
            self.assertEqual(degraded_res.status_code, status.HTTP_200_OK)
            self.assertEqual(degraded_res.data["price"], "415.00")
            self.assertIsNone(degraded_res.data["price_usd"])


class InputProtectionAndAuditTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.category = Category.objects.create(name="Hardening")
        self.org_dto = AuthService.register("org_sec@example.com", "Password1", "Олена", "Коваль")
        UserRepository.grant_role(uuid.UUID(self.org_dto["id"]), UserRole.ORGANIZER)
        self.tokens = AuthService.login("org_sec@example.com", "Password1")
        self.auth = f"Bearer {self.tokens['accessToken']}"

    def test_mass_assignment_ignored_on_register_and_course_create(self):
        reg = self.client.post(
            "/auth/register",
            {
                "email": "overpost@example.com",
                "password": "DemoPassword23",
                "firstName": "Оксана",
                "lastName": "Коваль",
                "roles": ["Admin"],
                "authorities": ["UsersRolesManage"],
                "createdAt": "2001-01-01T00:00:00Z",
            },
            format="json",
        )
        self.assertEqual(reg.status_code, status.HTTP_201_CREATED)
        self.assertEqual(reg.data["roles"], ["Attendee"])
        user = AppUser.objects.get(email="overpost@example.com")
        self.assertGreater(user.created_at.year, 2020)

        foreign_id = str(uuid.uuid4())
        course_res = self.client.post(
            "/api/courses/",
            {
                "title": "  C# meetup  ",
                "description": "  Перший абзац\nДругий абзац  ",
                "price": "100.00",
                "price_usd": "0.01",
                "category": self.category.id,
                "organizer_id": foreign_id,
                "created_at": "2001-01-01T00:00:00Z",
            },
            format="json",
            HTTP_AUTHORIZATION=self.auth,
        )
        self.assertEqual(course_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(course_res.data["title"], "C# meetup")
        self.assertEqual(course_res.data["description"], "Перший абзац\nДругий абзац")
        self.assertEqual(str(course_res.data["organizer_id"]), self.org_dto["id"])
        self.assertEqual(course_res.data["price_usd"], "2.50")

    def test_control_characters_rejected_and_search_trimmed(self):
        bad_reg = self.client.post(
            "/auth/register",
            {
                "email": "ctrl@example.com",
                "password": "DemoPassword23",
                "firstName": "Окса\nна",
                "lastName": "Коваль",
            },
            format="json",
        )
        self.assertEqual(bad_reg.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(AppUser.objects.filter(email="ctrl@example.com").exists())

        bad_title = self.client.post(
            "/api/courses/",
            {"title": "Bad\nTitle", "category": self.category.id, "price": "10.00"},
            format="json",
            HTTP_AUTHORIZATION=self.auth,
        )
        self.assertEqual(bad_title.status_code, status.HTTP_400_BAD_REQUEST)

        bad_search = self.client.get("/api/courses/", {"search": "bad\nquery"})
        self.assertEqual(bad_search.status_code, status.HTTP_400_BAD_REQUEST)

        Course.objects.create(title="C# meetup", category=self.category)
        trimmed_search = self.client.get("/api/courses/", {"search": "  C#  "})
        self.assertEqual(trimmed_search.status_code, status.HTTP_200_OK)
        self.assertEqual(trimmed_search.data["total_count"], 1)

        space_password = self.client.post(
            "/auth/login",
            {"email": "org_sec@example.com", "password": "Password1 "},
            format="json",
        )
        self.assertEqual(space_password.status_code, status.HTTP_400_BAD_REQUEST)

    def test_request_body_over_1mb_returns_413_and_invalid_type_returns_clean_400(self):
        large_payload = '{"padding":"' + ("x" * (1024 * 1024)) + '"}'
        res_413 = self.client.post(
            "/auth/register",
            data=large_payload,
            content_type="application/json",
        )
        self.assertEqual(res_413.status_code, 413)
        self.assertEqual(res_413["Content-Type"], "application/problem+json")
        self.assertEqual(res_413.json()["title"], "Request body too large")

        bad_type = self.client.post(
            "/api/courses/",
            {"title": "Course", "category": "text-instead-of-number"},
            format="json",
            HTTP_AUTHORIZATION=self.auth,
        )
        self.assertEqual(bad_type.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertNotIn("Traceback", str(bad_type.data))

        bad_json = self.client.post(
            "/api/courses/",
            data="{broken-json",
            content_type="application/json",
            HTTP_AUTHORIZATION=self.auth,
        )
        self.assertEqual(bad_json.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_json.data["detail"], "Invalid JSON request body.")
