"""Firebase email/password via REST and Google sign-in via the Web SDK.

No passwords, Firebase refresh tokens or Firebase ID tokens are persisted.
The project Web API key is distinct from the Gemini API key.
"""
import json
import os
import re
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ACTIONS = {"signUp", "signInWithPassword", "sendOobCode"}


def api_key():
    return os.getenv("FIREBASE_API_KEY", "").strip()


def project_id():
    return os.getenv("FIREBASE_PROJECT_ID", "").strip()


def enabled():
    return bool(api_key() and re.fullmatch(r"[a-z][a-z0-9-]{3,62}[a-z0-9]", project_id()))


def email_enabled():
    return enabled() and os.getenv("FIREBASE_EMAIL_SIGNIN", "true").lower().strip() in ("1", "true", "yes")


def google_enabled():
    return enabled() and os.getenv("FIREBASE_GOOGLE_SIGNIN", "false").lower().strip() in ("1", "true", "yes") and bool(
        re.fullmatch(r"1:[0-9]+:web:[A-Za-z0-9]+", os.getenv("FIREBASE_APP_ID", "").strip())
    )


def browser_config():
    """Only the Firebase public Web configuration, never OAuth or Gemini secrets."""
    if not google_enabled():
        return None
    return {"apiKey": api_key(), "projectId": project_id(),
            "authDomain": project_id() + ".firebaseapp.com",
            "appId": os.getenv("FIREBASE_APP_ID", "").strip()}


class AuthError(Exception):
    """Sanitized Firebase failure; never includes credentials or raw provider text."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def call(action, payload):
    if not enabled():
        raise AuthError("NOT_CONFIGURED")
    if action not in ACTIONS:
        raise ValueError("Unsupported Firebase action")
    req = Request(
        "https://identitytoolkit.googleapis.com/v1/accounts:" + action
        + "?" + urlencode({"key": api_key()}),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=15) as reply:
            data = json.loads(reply.read(1024 * 1024))
        if not isinstance(data, dict):
            raise AuthError("SERVICE_UNAVAILABLE")
        return data
    except HTTPError as exc:
        try:
            message = json.loads(exc.read(32768)).get("error", {}).get("message", "")
            code = str(message).split(" : ")[0].split(":")[0].strip()
            if not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
                code = "SERVICE_UNAVAILABLE"
        except Exception:
            code = "SERVICE_UNAVAILABLE"
        raise AuthError(code) from None
    except (URLError, OSError, ValueError):
        raise AuthError("SERVICE_UNAVAILABLE") from None


def password_request(action, email, password):
    return call(action, {"email": email, "password": password, "returnSecureToken": True})


def send_verification(token):
    if not isinstance(token, str) or not token:
        raise AuthError("SERVICE_UNAVAILABLE")
    call("sendOobCode", {"requestType": "VERIFY_EMAIL", "idToken": token})


def send_reset(email):
    try:
        call("sendOobCode", {"requestType": "PASSWORD_RESET", "email": email})
    except AuthError as exc:
        # Avoid revealing whether an email is registered.
        if exc.code not in {"EMAIL_NOT_FOUND", "USER_NOT_FOUND", "USER_DISABLED"}:
            raise


def decode_token(token):
    from google.oauth2 import id_token
    from google.auth.transport.requests import Request as GoogleRequest
    return id_token.verify_firebase_token(token, GoogleRequest(), audience=project_id())


def verify_identity(token, expected_provider="password"):
    """Require a signed, project-bound Firebase ID token with a verified email."""
    try:
        if not isinstance(token, str) or not 0 < len(token) <= 24000:
            raise ValueError("Missing or invalid token")
        claims = decode_token(token)
        project = project_id()
        if (claims.get("iss") != "https://securetoken.google.com/" + project
                or claims.get("aud") != project
                or not isinstance(claims.get("sub"), str) or not claims["sub"]
                or not isinstance(claims.get("email"), str) or not claims["email"]
                or claims.get("firebase", {}).get("sign_in_provider") != expected_provider):
            raise ValueError("Untrusted Firebase claims")
        return {
            "sub": claims["sub"],
            "email": claims["email"].strip().lower(),
            "name": str(claims.get("name") or claims["email"])[:160],
            "verified": claims.get("email_verified") is True,
        }
    except Exception:
        raise AuthError("TOKEN_VERIFICATION_FAILED") from None


# Small local-demo abuse guard. Firebase enforces its own quotas as well.
# This is not a distributed production rate limiter.
_attempts = {}
_lock = threading.Lock()


def rate_allowed(client, action):
    now = time.monotonic()
    group = "signin" if action in ("login", "google") else "email"
    limit = 30 if group == "signin" else 10
    with _lock:
        for k, values in list(_attempts.items()):
            values[:] = [t for t in values if now - t < 60]
            if not values:
                del _attempts[k]
        key = (client, group)
        if key not in _attempts and len(_attempts) >= 4096:
            return False
        window = _attempts.setdefault(key, [])
        if len(window) >= limit:
            return False
        window.append(now)
        return True
