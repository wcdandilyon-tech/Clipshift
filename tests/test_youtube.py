import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from clipshift import youtube

CLIENT = {
    "installed": {
        "client_id": "123.apps.googleusercontent.com",
        "client_secret": "shh",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "redirect_uris": ["http://localhost"],
    }
}


def test_build_metadata_shorts_title_tags_and_cleanup():
    meta = youtube.build_metadata("My <great> clip", "Watch this", ["#shorts", "#funny"], "unlisted")
    snippet, status = meta["snippet"], meta["status"]
    assert snippet["title"] == "My great clip #Shorts"
    assert snippet["description"] == "Watch this\n\n#shorts #funny"
    assert snippet["tags"] == ["shorts", "funny"]
    assert status == {"privacyStatus": "unlisted", "selfDeclaredMadeForKids": False}


def test_build_metadata_long_title_is_truncated_and_existing_hashtags_kept():
    meta = youtube.build_metadata("x" * 150, "Already #shorts here", ["#shorts"])
    assert len(meta["snippet"]["title"]) == 100
    assert meta["snippet"]["description"] == "Already #shorts here"


def test_schedule_forces_private_and_utc():
    when = (datetime.now(timezone.utc) + timedelta(days=1)).replace(microsecond=0)
    meta = youtube.build_metadata("t", "", [], "public", when.isoformat())
    assert meta["status"]["privacyStatus"] == "private"
    assert meta["status"]["publishAt"] == when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def test_schedule_in_past_rejected():
    with pytest.raises(youtube.YouTubeError):
        youtube.normalize_publish_at("2020-01-01T00:00:00Z")


def test_validate_client_secrets():
    youtube.validate_client_secrets(json.dumps(CLIENT).encode())
    with pytest.raises(youtube.YouTubeError):
        youtube.validate_client_secrets(b'{"foo": 1}')
    with pytest.raises(youtube.YouTubeError):
        youtube.validate_client_secrets(b"not json")


def test_oauth_round_trip(settings, monkeypatch):
    youtube.save_client_secrets(settings, json.dumps(CLIENT).encode())
    redirect = "http://localhost:8000/"
    url = youtube.start_auth(settings, redirect)
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == [CLIENT["installed"]["client_id"]]
    assert query["redirect_uri"] == [redirect]
    assert query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"]
    assert "https://www.googleapis.com/auth/youtube.upload" in query["scope"][0]
    state = query["state"][0]

    seen = {}

    def fake_fetch_token(self, **kwargs):
        seen["code"] = kwargs.get("code")
        seen["verifier"] = self.code_verifier
        self.oauth2session.token = {
            "access_token": "ya29.token",
            "refresh_token": "1//refresh",
            "token_type": "Bearer",
            "expires_at": time.time() + 3600,
            "scope": youtube.SCOPES,
        }
        return self.oauth2session.token

    from google_auth_oauthlib.flow import Flow

    monkeypatch.setattr(Flow, "fetch_token", fake_fetch_token)
    with pytest.raises(youtube.YouTubeError):
        youtube.finish_auth(settings, redirect, "wrong-state", "code")
    youtube.finish_auth(settings, redirect, state, "the-code")
    assert seen["code"] == "the-code"
    assert seen["verifier"]  # PKCE verifier carried from start to finish
    credentials = youtube.load_credentials(settings)
    assert credentials is not None and credentials.refresh_token == "1//refresh"

    youtube.disconnect(settings)
    assert youtube.load_credentials(settings) is None


class FakeRequest:
    def __init__(self, fail_first: bool):
        self.calls = 0
        self.fail_first = fail_first

    def next_chunk(self):
        from googleapiclient.errors import HttpError

        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise HttpError(SimpleNamespace(status=503, reason="busy"), b"{}")
        if self.calls <= 2:
            return SimpleNamespace(progress=lambda: 0.5), None
        return None, {"id": "VIDEO123"}


def test_upload_retries_and_reports_progress(settings, tmp_path, monkeypatch):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00" * 1024)
    request = FakeRequest(fail_first=True)
    captured = {}

    def insert(**kwargs):
        captured.update(kwargs)
        return request

    service = SimpleNamespace(videos=lambda: SimpleNamespace(insert=insert))
    monkeypatch.setattr(youtube, "load_credentials", lambda s: object())
    monkeypatch.setattr(youtube, "_service", lambda creds: service)
    monkeypatch.setattr(youtube.time, "sleep", lambda s: None)
    progress = []
    meta = youtube.build_metadata("Title", "", ["#shorts"])
    assert youtube.upload(settings, clip, meta, progress.append) == "VIDEO123"
    assert captured["part"] == "snippet,status"
    assert captured["body"] == meta
    assert progress == [0.5, 1.0]


def test_upload_requires_connection(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(youtube, "load_credentials", lambda s: None)
    with pytest.raises(youtube.NotConnected):
        youtube.upload(settings, tmp_path / "x.mp4", {})


def test_quota_error_message():
    from googleapiclient.errors import HttpError

    body = json.dumps({"error": {"message": "quota", "errors": [{"reason": "quotaExceeded"}]}}).encode()
    message = youtube._error_message(HttpError(SimpleNamespace(status=403, reason="Forbidden"), body))
    assert "resets at midnight Pacific" in message
