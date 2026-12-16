import socket
import threading
import urllib.parse
import urllib.request

from jobpipe.sinks import google_auth

_real_connect = socket.socket.connect  # captured before the no_network fixture patches it


class FakeClient:
    def __init__(self):
        self.posted: dict = {}

    def post(self, url, data):
        self.posted = data

        class Resp:
            status_code = 200

            @staticmethod
            def json():
                return {"refresh_token": "rt-123"}
        return Resp()


def test_consent_flow_ignores_stray_requests_and_returns_token(monkeypatch):
    def local_only(sock, addr):
        if addr[0] != "127.0.0.1":
            raise RuntimeError("network blocked in tests")
        return _real_connect(sock, addr)
    monkeypatch.setattr(socket.socket, "connect", local_only)

    def browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        assert q["scope"] == " ".join(google_auth.SCOPES) and q["code_challenge_method"] == "S256"

        def visit():
            for path in ("favicon.ico", "?" + urllib.parse.urlencode({"state": q["state"], "code": "abc"})):
                try:
                    urllib.request.urlopen(q["redirect_uri"] + path, timeout=5).read()
                except Exception:
                    pass
        threading.Thread(target=visit, daemon=True).start()
    monkeypatch.setattr(google_auth.webbrowser, "open", browser)

    client = FakeClient()
    token = google_auth.run_consent_flow("cid", "secret", client, timeout=10)  # type: ignore[arg-type]
    assert token == "rt-123"
    assert client.posted["code"] == "abc" and client.posted["grant_type"] == "authorization_code"
