import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
import urllib.request
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from SkillHub.config import AppOptions

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CORRELATION_COOKIE_NAME = "SkillHub.Google.Correlation"
CORRELATION_MAX_AGE_SECONDS = 600
_consumed_states = set()


class GoogleOAuthError(Exception):
    pass


def _sign_correlation(raw_payload: str) -> str:
    key = AppOptions.SECRET_KEY.encode("utf-8")
    sig = hmac.new(key, raw_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    encoded = base64.urlsafe_b64encode(raw_payload.encode("utf-8")).decode("ascii")
    return f"{encoded}.{sig}"


def _verify_correlation(cookie_value: str | None) -> dict | None:
    if not cookie_value or "." not in cookie_value:
        return None
    encoded, sig = cookie_value.rsplit(".", 1)
    try:
        raw_payload = base64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8")
    except Exception:
        return None
    key = AppOptions.SECRET_KEY.encode("utf-8")
    expected_sig = hmac.new(key, raw_payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    try:
        data = json.loads(raw_payload)
    except Exception:
        return None
    if int(time.time()) - int(data.get("iat", 0)) > CORRELATION_MAX_AGE_SECONDS:
        return None
    return data


def build_callback_uri(request) -> str:
    scheme = "https" if request.is_secure() else "http"
    return f"{scheme}://{request.get_host()}/auth/google/callback"


def start_google_login(request) -> tuple[str, str]:
    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    challenge_digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(challenge_digest).rstrip(b"=").decode("ascii")
    redirect_uri = build_callback_uri(request)

    cookie_payload = json.dumps({
        "state": state,
        "verifier": code_verifier,
        "redirect_uri": redirect_uri,
        "iat": int(time.time()),
    })
    signed_cookie = _sign_correlation(cookie_payload)

    params = urllib.parse.urlencode({
        "client_id": AppOptions.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid profile email",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })
    return f"{GOOGLE_AUTH_URL}?{params}", signed_cookie


def exchange_code_and_fetch_profile(code: str, code_verifier: str, redirect_uri: str) -> dict:
    token_body = urllib.parse.urlencode({
        "code": code,
        "client_id": AppOptions.GOOGLE_CLIENT_ID,
        "client_secret": AppOptions.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": code_verifier,
    }).encode("utf-8")

    token_req = urllib.request.Request(
        GOOGLE_TOKEN_URL,
        data=token_body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_req, timeout=15) as resp:
            token_data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise GoogleOAuthError("Failed to exchange authorization code.") from exc

    access_token = token_data.get("access_token")
    if not access_token:
        raise GoogleOAuthError("Missing Google access token.")

    userinfo_req = urllib.request.Request(
        GOOGLE_USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(userinfo_req, timeout=15) as resp:
            profile = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise GoogleOAuthError("Failed to fetch Google userinfo.") from exc

    return profile


def complete_google_callback(request) -> dict:
    if request.query_params.get("error"):
        raise GoogleOAuthError("Google denied access.")
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    if not code or not state:
        raise GoogleOAuthError("Missing code or state.")

    cookie_val = request.COOKIES.get(CORRELATION_COOKIE_NAME)
    correlation = _verify_correlation(cookie_val)
    if not correlation or not hmac.compare_digest(str(correlation.get("state", "")), str(state)):
        raise GoogleOAuthError("Invalid correlation state.")
    if state in _consumed_states:
        raise GoogleOAuthError("State already used.")
    _consumed_states.add(state)

    profile = exchange_code_and_fetch_profile(
        code=code,
        code_verifier=correlation["verifier"],
        redirect_uri=correlation["redirect_uri"],
    )

    google_id = str(profile.get("sub") or "").strip()
    email = str(profile.get("email") or "").strip()
    email_verified = profile.get("email_verified")

    if not google_id or len(google_id) > 255 or not email or len(email) > 320 or email_verified is not True:
        raise GoogleOAuthError("Google profile is incomplete or unverified.")
    try:
        validate_email(email)
    except ValidationError as exc:
        raise GoogleOAuthError("Google email is invalid.") from exc

    return {
        "google_id": google_id,
        "email": email,
        "first_name": str(profile.get("given_name") or ""),
        "last_name": str(profile.get("family_name") or ""),
    }
