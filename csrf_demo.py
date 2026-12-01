import argparse
import hashlib
import hmac
import html
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import secrets
import threading
import urllib.parse
import uuid

DEMO_SECRET = secrets.token_bytes(32)
AUTH_COOKIE_NAME = "SkillHub.CsrfDemo.Auth"
CSRF_COOKIE_NAME = "SkillHub.CsrfDemo.Antiforgery"
CSRF_FIELD_NAME = "__RequestVerificationToken"
CSRF_HEADER_NAME = "X-CSRF-Token"


class DemoRegistrations:
    def __init__(self):
        self._counts = {}
        self._lock = threading.Lock()

    def count(self, user_id: str) -> int:
        with self._lock:
            return self._counts.get(user_id, 0)

    def register(self, user_id: str) -> int:
        with self._lock:
            new_value = self._counts.get(user_id, 0) + 1
            self._counts[user_id] = new_value
            return new_value


def sign_value(value: str) -> str:
    sig = hmac.new(DEMO_SECRET, value.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{value}.{sig}"


def verify_signed_value(signed: str | None) -> str | None:
    if not signed or "." not in signed:
        return None
    value, sig = signed.rsplit(".", 1)
    expected = hmac.new(DEMO_SECRET, value.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return value


def build_csrf_token(cookie_secret: str, user_id: str) -> str:
    payload = f"{cookie_secret}:{user_id}".encode("utf-8")
    return hmac.new(DEMO_SECRET, payload, hashlib.sha256).hexdigest()


def validate_csrf_token(cookie_secret: str | None, user_id: str, provided_token: str | None) -> bool:
    if not cookie_secret or not provided_token:
        return False
    expected = build_csrf_token(cookie_secret, user_id)
    return hmac.compare_digest(provided_token, expected)


registrations = DemoRegistrations()


class CsrfDemoHandler(BaseHTTPRequestHandler):
    def _get_cookies(self) -> dict[str, str]:
        cookie_header = self.headers.get("Cookie")
        if not cookie_header:
            return {}
        jar = SimpleCookie()
        jar.load(cookie_header)
        return {k: v.value for k, v in jar.items()}

    def _get_authenticated_user(self) -> str | None:
        cookies = self._get_cookies()
        return verify_signed_value(cookies.get(AUTH_COOKIE_NAME))

    def _read_form_data(self) -> dict[str, str]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        parsed = urllib.parse.parse_qs(raw)
        return {k: v[0] for k, v in parsed.items() if v}

    def _send_text(self, status_code: int, text: str, content_type: str = "text/plain; charset=utf-8", cookies=None):
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        if cookies:
            for item in cookies:
                self.send_header("Set-Cookie", item)
        self.end_headers()
        self.wfile.write(text.encode("utf-8"))

    def do_GET(self):
        if self.path in ("/safe/register", "/unsafe/register", "/login"):
            self._send_text(405, "Method Not Allowed")
            return
        if self.path != "/":
            self._send_text(404, "Not Found")
            return

        cookies = self._get_cookies()
        user_id = self._get_authenticated_user()
        csrf_cookie = cookies.get(CSRF_COOKIE_NAME)
        set_cookies = []
        if not csrf_cookie:
            csrf_cookie = secrets.token_urlsafe(24)
            set_cookies.append(f"{CSRF_COOKIE_NAME}={csrf_cookie}; Path=/; SameSite=Strict")

        token = build_csrf_token(csrf_cookie, user_id or "anonymous")
        hidden = f'<input type="hidden" name="{CSRF_FIELD_NAME}" value="{html.escape(token)}">'

        if user_id:
            body = (
                f'<p id="count">Реєстрацій у цьому сеансі: {registrations.count(user_id)}</p>'
                f'<form method="post" action="/safe/register">{hidden}<button>Зареєструватися безпечно</button></form>'
                '<p><a href="http://127.0.0.1:5191/">Відкрити сторонню сторінку</a></p>'
            )
        else:
            body = (
                f'<form method="post" action="/login">{hidden}<button>Увійти як навчальний учасник</button></form>'
            )

        page = (
            '<!doctype html><html lang="uk"><meta charset="utf-8"><title>SkillHub — CSRF</title>'
            '<body style="font:20px/1.6 system-ui;max-width:850px;margin:3rem auto">'
            "<h1>SkillHub: захист форм</h1>"
            "<p>Ізольована лабораторія. Вхід імітується; справжніх облікових записів та записів у БД немає.</p>"
            f"{body}</body></html>"
        )
        self._send_text(200, page, content_type="text/html; charset=utf-8", cookies=set_cookies)

    def do_POST(self):
        cookies = self._get_cookies()
        csrf_cookie = cookies.get(CSRF_COOKIE_NAME)
        form = self._read_form_data()
        provided_token = form.get(CSRF_FIELD_NAME) or self.headers.get(CSRF_HEADER_NAME)

        if self.path == "/login":
            if not validate_csrf_token(csrf_cookie, "anonymous", provided_token):
                self._send_text(400, "Invalid CSRF token.")
                return
            new_user_id = str(uuid.uuid4())
            auth_cookie = f"{AUTH_COOKIE_NAME}={sign_value(new_user_id)}; Path=/; HttpOnly; SameSite=Strict"
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", auth_cookie)
            self.end_headers()
            return

        if self.path == "/unsafe/register":
            user_id = self._get_authenticated_user()
            if not user_id:
                self._send_text(401, "Unauthorized")
                return
            count = registrations.register(user_id)
            self._send_text(200, f"Навчальну реєстрацію додано. Усього: {count}. Поверніться на головну сторінку лабораторії.")
            return

        if self.path == "/safe/register":
            user_id = self._get_authenticated_user()
            if not user_id:
                self._send_text(401, "Unauthorized")
                return
            if not validate_csrf_token(csrf_cookie, user_id, provided_token):
                self._send_text(400, "Invalid CSRF token.")
                return
            count = registrations.register(user_id)
            self._send_text(200, f"Навчальну реєстрацію додано. Усього: {count}. Поверніться на головну сторінку лабораторії.")
            return

        self._send_text(404, "Not Found")


class AttackerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        page = (
            '<!doctype html><html lang="uk"><meta charset="utf-8">'
            "<title>Підроблені форми</title>"
            '<body style="font:20px/1.6 system-ui;max-width:850px;margin:3rem auto">'
            "<h1>Стороння сторінка: «Отримати подарунок»</h1>"
            "<p>Спочатку увійдіть у локальну лабораторію на порту 5190.</p>"
            "<p>Обидві кнопки надсилають POST на сайт лабораторії без CSRF-токена.</p>"
            '<form method="post" action="http://127.0.0.1:5190/unsafe/register">'
            "<button>Подарунок: незахищений обробник</button></form>"
            '<form method="post" action="http://127.0.0.1:5190/safe/register">'
            "<button>Подарунок: захищений обробник</button></form>"
            "<p>Це різні origins одного site: SameSite=Strict не блокує ці форми.</p>"
            "</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode("utf-8"))


def main():
    env = os.getenv("ENVIRONMENT", "development").lower()
    if env != "development":
        raise RuntimeError("The intentionally vulnerable CSRF demo is for development only.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--attacker", action="store_true")
    args = parser.parse_args()
    if args.attacker:
        server = HTTPServer(("127.0.0.1", 5191), AttackerHandler)
        print("Attacker demo running on http://127.0.0.1:5191")
    else:
        server = HTTPServer(("127.0.0.1", 5190), CsrfDemoHandler)
        print("CSRF demo running on http://127.0.0.1:5190")
    server.serve_forever()


if __name__ == "__main__":
    main()
