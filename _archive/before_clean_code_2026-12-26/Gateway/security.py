"""
Shared security helpers.

NOTE: an identical copy lives in Gateway/security.py (the Gateway is deployed
separately and cannot import from core_app). Keep both files in sync.
"""
import hmac
import os
import secrets
import time
from threading import Lock
from urllib.parse import urlparse

from flask import abort, request, session


# ─── Secrets ──────────────────────────────────────────────────────────────────

_INSECURE_DEFAULTS = {
    "essic-doc-numbering-secret-2026",
    "gateway_super_secret_key",
    "shared_sso_secret_key_12345_32bytes_long",
}


def require_secret(name: str) -> str:
    """Return a secret from the environment, or refuse to start without it."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"{name} environment variable is required and not set. "
            f"Generate one with: python3 -c \"import secrets; print(secrets.token_urlsafe(48))\""
        )
    if value in _INSECURE_DEFAULTS:
        raise RuntimeError(f"{name} is set to a publicly known default value. Generate a new one.")
    return value


# ─── Redirects ────────────────────────────────────────────────────────────────

def is_safe_redirect(target, allowed_prefixes=()):
    """
    True if `target` is a relative path on this site, or starts with one of
    `allowed_prefixes` (full base URLs such as "http://127.0.0.1:5001").
    """
    if not target or not isinstance(target, str):
        return False
    target = target.strip()
    if "\\" in target or any(ord(c) < 32 for c in target):
        return False
    parsed = urlparse(target)
    if not parsed.scheme and not parsed.netloc:
        return target.startswith("/") and not target.startswith("//")
    host_url = request.host_url.rstrip("/")
    for prefix in (host_url, *allowed_prefixes):
        prefix = prefix.rstrip("/")
        if target == prefix or target.startswith(prefix + "/") or target.startswith(prefix + "?"):
            return True
    return False


# ─── TOTP brute-force protection ──────────────────────────────────────────────

class LoginThrottle:
    """
    In-memory per-account lockout for TOTP verification.
    MAX_ATTEMPTS failures within WINDOW seconds locks the account for LOCKOUT
    seconds. Per-process only; good enough for a small deployment.
    """
    MAX_ATTEMPTS = 5
    WINDOW = 15 * 60
    LOCKOUT = 15 * 60

    def __init__(self):
        self._failures = {}
        self._locked_until = {}
        self._lock = Lock()

    def seconds_locked(self, key: str) -> int:
        with self._lock:
            until = self._locked_until.get(key, 0)
            remaining = int(until - time.time())
            return remaining if remaining > 0 else 0

    def record_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            recent = [t for t in self._failures.get(key, []) if now - t < self.WINDOW]
            recent.append(now)
            self._failures[key] = recent
            if len(recent) >= self.MAX_ATTEMPTS:
                self._locked_until[key] = now + self.LOCKOUT
                self._failures[key] = []

    def record_success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


# ─── CSRF protection ──────────────────────────────────────────────────────────

_CSRF_SESSION_KEY = "_csrf_token"
_CSRF_FIELD = "csrf_token"
_CSRF_HEADER = "X-CSRFToken"

# Injected into every HTML page: adds the token to every POST form (including
# ones submitted via form.submit()) and to same-origin fetch() calls.
_CSRF_SNIPPET = """<meta name="csrf-token" content="{token}">
<script>
(function () {{
  var TOKEN = "{token}";
  function addToken(form) {{
    if ((form.method || "").toLowerCase() !== "post") return;
    var input = form.querySelector('input[name="{field}"]');
    if (!input) {{
      input = document.createElement("input");
      input.type = "hidden";
      input.name = "{field}";
      form.appendChild(input);
    }}
    input.value = TOKEN;
  }}
  function scan(root) {{
    if (root.tagName === "FORM") addToken(root);
    if (root.querySelectorAll) root.querySelectorAll("form").forEach(addToken);
  }}
  document.addEventListener("DOMContentLoaded", function () {{
    scan(document);
    new MutationObserver(function (muts) {{
      muts.forEach(function (m) {{ m.addedNodes.forEach(function (n) {{ if (n.nodeType === 1) scan(n); }}); }});
    }}).observe(document.body, {{ childList: true, subtree: true }});
  }});
  document.addEventListener("submit", function (e) {{ addToken(e.target); }}, true);
  var nativeSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {{ addToken(this); return nativeSubmit.call(this); }};
  var nativeFetch = window.fetch;
  if (nativeFetch) {{
    window.fetch = function (input, init) {{
      init = init || {{}};
      var url = typeof input === "string" ? input : (input && input.url) || "";
      var sameOrigin = new URL(url, location.href).origin === location.origin;
      var method = (init.method || (input && input.method) || "GET").toUpperCase();
      if (sameOrigin && ["GET", "HEAD", "OPTIONS"].indexOf(method) === -1) {{
        var headers = new Headers(init.headers || (input && input.headers) || {{}});
        headers.set("{header}", TOKEN);
        init.headers = headers;
      }}
      return nativeFetch.call(this, input, init);
    }};
  }}
}})();
</script>
"""


def _get_csrf_token() -> str:
    token = session.get(_CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[_CSRF_SESSION_KEY] = token
    return token


def init_csrf(app, exempt_endpoints=()):
    """Require a CSRF token on every state-changing request."""
    exempt = set(exempt_endpoints)

    @app.before_request
    def _csrf_protect():
        if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
            return
        if request.endpoint in exempt:
            return
        expected = session.get(_CSRF_SESSION_KEY)
        sent = request.headers.get(_CSRF_HEADER) or request.form.get(_CSRF_FIELD)
        if not expected or not sent or not hmac.compare_digest(expected, sent):
            abort(400, description="Invalid or missing CSRF token. Reload the page and try again.")

    @app.context_processor
    def _csrf_context():
        return {"csrf_token": _get_csrf_token}

    @app.after_request
    def _csrf_inject(response):
        if (response.mimetype == "text/html" and response.status_code < 400
                and not response.direct_passthrough):
            body = response.get_data(as_text=True)
            idx = body.lower().find("</head>")
            if idx != -1:
                snippet = _CSRF_SNIPPET.format(
                    token=_get_csrf_token(), field=_CSRF_FIELD, header=_CSRF_HEADER)
                response.set_data(body[:idx] + snippet + body[idx:])
        return response
