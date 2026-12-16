"""Google OAuth with one desktop client and a stored refresh token (no extra Google libraries).

Scopes: `drive.file` (the app sees only the Sheet and folder it creates; Sheets API accepts this scope) and
`gmail.readonly`. Set the OAuth consent screen to "In production" so the refresh token doesn't expire after 7 days.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass

from jobpipe.config import Config, ConfigError, env
from jobpipe.net.safe_http import SafeHttp, WriteRule

SCOPES = ["https://www.googleapis.com/auth/drive.file", "https://www.googleapis.com/auth/gmail.readonly"]
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"

GOOGLE_WRITE_RULES = (
    WriteRule("POST", "oauth2.googleapis.com", r"^/token$"),
    WriteRule("POST", "sheets.googleapis.com", r"^/v4/spreadsheets"),
    WriteRule("PUT", "sheets.googleapis.com", r"^/v4/spreadsheets/"),
    WriteRule("POST", "www.googleapis.com", r"^/(upload/)?drive/v3/files"),
    WriteRule("PATCH", "www.googleapis.com", r"^/drive/v3/files/"),
)


class GoogleAuthError(Exception):
    pass


def google_http(cfg: Config) -> SafeHttp:
    return SafeHttp(cfg.http, "google", write_rules=GOOGLE_WRITE_RULES, check_robots=False, blocked_statuses=())


@dataclass
class GoogleCreds:
    client_id: str
    client_secret: str
    refresh_token: str
    http: SafeHttp
    _token: str | None = None
    _expires: float = 0.0

    @classmethod
    def from_env(cls, cfg: Config, http: SafeHttp | None = None) -> "GoogleCreds":
        try:
            return cls(env("GOOGLE_CLIENT_ID", True), env("GOOGLE_CLIENT_SECRET", True), env("GOOGLE_REFRESH_TOKEN", True),
                       http or google_http(cfg))  # type: ignore[arg-type]
        except ConfigError as e:
            raise GoogleAuthError(f"{e}. Run `jobpipe google-auth` first.") from e

    def token(self) -> str:
        if self._token and time.time() < self._expires - 60:
            return self._token
        resp = self.http.post(TOKEN_URL, data={"client_id": self.client_id, "client_secret": self.client_secret,
                                               "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
        if resp.status_code != 200:
            hint = " (refresh token expired or revoked: run `jobpipe google-auth` again)" if "invalid_grant" in resp.text else ""
            raise GoogleAuthError(f"token refresh failed: HTTP {resp.status_code}{hint}")
        data = resp.json()
        self._token = data["access_token"]
        self._expires = time.time() + int(data.get("expires_in", 3600))
        return self._token

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token()}"}

    def request(self, method: str, url: str, **kw):
        headers = {**kw.pop("headers", {}), **self.headers()}
        resp = self.http.request(method, url, headers=headers, **kw)
        if resp.status_code == 401:  # token raced expiry: refresh once
            self._token = None
            headers.update(self.headers())
            resp = self.http.request(method, url, headers=headers, **kw)
        if resp.status_code >= 400:
            raise GoogleAuthError(f"Google API {method} {urllib.parse.urlsplit(url).path} -> HTTP {resp.status_code}: {resp.text[:300]}")
        return resp


def run_consent_flow(client_id: str, client_secret: str, client: SafeHttp, open_browser: bool = True,
                     timeout: float = 300.0) -> str:
    """Local loopback OAuth with PKCE. Returns a refresh token."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    result: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
            if q.get("state") != state:  # favicon or a stray request
                self.send_response(404)
                self.end_headers()
                return
            if "code" in q:
                result["code"] = q["code"]
                msg = "jobpipe: Google access granted. You can close this tab."
            else:
                result["error"] = q.get("error", "no code")
                msg = "jobpipe: authorization failed. Check the terminal."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(msg.encode())

        def log_message(self, *args):  # keep the code out of logs
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1.0
    redirect = f"http://127.0.0.1:{server.server_port}/"
    params = {"client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
              "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge,
              "code_challenge_method": "S256"}
    url = AUTH_URL + "?" + urllib.parse.urlencode(params)
    print("\nOpen this URL in your browser and approve access:\n\n" + url + "\n")
    if open_browser:
        webbrowser.open(url)
    deadline = time.monotonic() + timeout
    try:
        while not result and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if "code" not in result:
        raise GoogleAuthError(f"no authorization code received ({result.get('error', 'timed out')})")
    resp = client.post(TOKEN_URL, data={"client_id": client_id, "client_secret": client_secret, "code": result["code"],
                                      "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect})
    if resp.status_code != 200:
        raise GoogleAuthError(f"code exchange failed: HTTP {resp.status_code}: {resp.text[:200]}")
    token = resp.json().get("refresh_token")
    if not token:
        raise GoogleAuthError("Google returned no refresh token; remove jobpipe's access at myaccount.google.com and retry")
    return token
