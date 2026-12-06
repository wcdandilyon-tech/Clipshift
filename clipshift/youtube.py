"""YouTube sign-in (OAuth 2.0) and resumable uploads through the YouTube Data API v3.

YouTube has no separate "Shorts" upload endpoint: a vertical video of up to three minutes
is published as a Short automatically. Adding #Shorts to the title or description helps.
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Settings

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
PRIVACY = ("private", "unlisted", "public")
RETRY_STATUS = {500, 502, 503, 504}
MAX_RETRIES = 8

# Google may return scopes in a different order / with previously granted ones.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


class YouTubeError(RuntimeError):
    pass


class NotConnected(YouTubeError):
    pass


_pending_lock = threading.Lock()
_pending_auth: dict[str, tuple[str | None, float]] = {}  # state -> (PKCE code_verifier, created)


# --------------------------------------------------------------------------- client secrets


def client_secrets_present(settings: Settings) -> bool:
    return settings.client_secrets_file.is_file()


def validate_client_secrets(raw: bytes) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise YouTubeError("That file is not valid JSON.") from exc
    section = data.get("installed") or data.get("web") if isinstance(data, dict) else None
    if not section or not section.get("client_id") or not section.get("client_secret"):
        raise YouTubeError(
            "This doesn't look like an OAuth client file. In Google Cloud Console create an "
            "OAuth client ID (type: Desktop app) and download its JSON."
        )
    return data


def save_client_secrets(settings: Settings, raw: bytes) -> None:
    validate_client_secrets(raw)
    path = settings.client_secrets_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    try:
        path.chmod(0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------- OAuth


def _flow(settings: Settings, redirect_uri: str, state: str | None = None):
    from google_auth_oauthlib.flow import Flow

    if not client_secrets_present(settings):
        raise YouTubeError("Add your Google OAuth client file first (see README › YouTube setup).")
    return Flow.from_client_secrets_file(
        str(settings.client_secrets_file), scopes=SCOPES, redirect_uri=redirect_uri, state=state
    )


def start_auth(settings: Settings, redirect_uri: str) -> str:
    """Return the Google consent-screen URL to send the browser to."""
    flow = _flow(settings, redirect_uri)
    url, state = flow.authorization_url(prompt="consent", include_granted_scopes="true")
    with _pending_lock:
        cutoff = time.time() - 900
        for key in [k for k, (_, created) in _pending_auth.items() if created < cutoff]:
            del _pending_auth[key]
        _pending_auth[state] = (flow.code_verifier, time.time())
    return url


def finish_auth(settings: Settings, redirect_uri: str, state: str, code: str) -> None:
    with _pending_lock:
        pending = _pending_auth.pop(state, None)
    if pending is None:
        raise YouTubeError("Sign-in session expired or was not started here. Click Connect YouTube again.")
    flow = _flow(settings, redirect_uri, state=state)
    flow.code_verifier = pending[0]
    try:
        flow.fetch_token(code=code)
    except Exception as exc:  # oauthlib raises many types
        raise YouTubeError(f"Google sign-in failed: {exc}") from exc
    _save_credentials(settings, flow.credentials)


def _save_credentials(settings: Settings, credentials) -> None:
    path = settings.token_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(credentials.to_json(), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_credentials(settings: Settings):
    """Stored credentials, refreshed if needed, or None when not connected."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not settings.token_file.is_file():
        return None
    try:
        credentials = Credentials.from_authorized_user_file(str(settings.token_file), SCOPES)
    except (ValueError, OSError):
        return None
    if not credentials.valid:
        if not credentials.refresh_token:
            return None
        try:
            credentials.refresh(Request())
        except RefreshError:
            return None
        _save_credentials(settings, credentials)
    return credentials


def disconnect(settings: Settings) -> None:
    credentials = None
    try:
        credentials = load_credentials(settings)
    except Exception:
        pass
    if credentials is not None:
        try:
            import requests

            requests.post(
                "https://oauth2.googleapis.com/revoke",
                params={"token": credentials.token},
                headers={"content-type": "application/x-www-form-urlencoded"},
                timeout=10,
            )
        except Exception:
            pass
    settings.token_file.unlink(missing_ok=True)


def _service(credentials):
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=credentials, cache_discovery=False)


_channel_cache: dict[str, Any] = {}


def channel_info(settings: Settings) -> dict[str, Any] | None:
    credentials = load_credentials(settings)
    if credentials is None:
        return None
    key = credentials.token or ""
    if _channel_cache.get("key") == key:
        return _channel_cache["value"]
    try:
        response = _service(credentials).channels().list(part="snippet", mine=True).execute()
    except Exception as exc:
        return {"title": "Connected", "id": None, "thumbnail": None, "error": str(exc)}
    items = response.get("items") or []
    if not items:
        value = {"title": "Connected (no channel on this account)", "id": None, "thumbnail": None}
    else:
        snippet = items[0]["snippet"]
        value = {
            "title": snippet.get("title"),
            "id": items[0]["id"],
            "thumbnail": (snippet.get("thumbnails", {}).get("default") or {}).get("url"),
        }
    _channel_cache.update(key=key, value=value)
    return value


# --------------------------------------------------------------------------- upload


def _strip_angle(text: str) -> str:
    return text.replace("<", "").replace(">", "")


def build_metadata(
    title: str,
    description: str,
    hashtags: list[str],
    privacy: str = "private",
    publish_at: str | None = None,
    made_for_kids: bool = False,
    category_id: str = "22",
) -> dict[str, Any]:
    """The ``videos.insert`` request body, cleaned up to pass YouTube's validation."""
    if privacy not in PRIVACY:
        raise YouTubeError(f"Privacy must be one of {', '.join(PRIVACY)}.")
    tags = [t.lstrip("#") for t in hashtags if t.strip("#")]
    clean_title = re.sub(r"\s+", " ", _strip_angle(title)).strip() or "New Short"
    if "#shorts" not in clean_title.lower() and len(clean_title) <= 91:
        clean_title = f"{clean_title} #Shorts"
    clean_title = clean_title[:100]

    body_text = _strip_angle(description).strip()
    tag_line = " ".join(f"#{t}" for t in tags if f"#{t}".lower() not in body_text.lower())
    full_description = f"{body_text}\n\n{tag_line}".strip() if tag_line else body_text
    full_description = full_description.encode("utf-8")[:5000].decode("utf-8", errors="ignore")

    # The tags field allows 500 characters in total.
    api_tags: list[str] = []
    for tag in tags:
        if sum(len(t) + 1 for t in api_tags) + len(tag) > 480:
            break
        api_tags.append(_strip_angle(tag))

    status: dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids)}
    if publish_at:
        status["privacyStatus"] = "private"  # scheduled videos must be private until they go live
        status["publishAt"] = normalize_publish_at(publish_at)
    return {
        "snippet": {
            "title": clean_title,
            "description": full_description,
            "tags": api_tags,
            "categoryId": category_id,
        },
        "status": status,
    }


def normalize_publish_at(value: str) -> str:
    """Accept ISO strings (with or without timezone) and return RFC 3339 UTC, rejecting past times."""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise YouTubeError(f"Invalid schedule time: {value!r}") from exc
    if when.tzinfo is None:
        when = when.astimezone()  # treat as local time of this machine
    when = when.astimezone(timezone.utc)
    if when <= datetime.now(timezone.utc):
        raise YouTubeError("The scheduled publish time is in the past.")
    return when.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _error_message(exc: Exception) -> str:
    content = getattr(exc, "content", b"")
    try:
        data = json.loads(content.decode("utf-8") if isinstance(content, bytes) else content)
        error = data.get("error", {})
        reason = (error.get("errors") or [{}])[0].get("reason", "")
        message = error.get("message") or str(exc)
    except Exception:
        reason, message = "", str(exc)
    hints = {
        "quotaExceeded": "Your Google Cloud project's daily YouTube API quota is used up; it resets at midnight Pacific time.",
        "uploadLimitExceeded": "This channel hit YouTube's upload limit. Try again later.",
        "youtubeSignupRequired": "This Google account has no YouTube channel yet. Create one at youtube.com first.",
        "forbidden": "The connected account isn't allowed to upload. Reconnect YouTube.",
    }
    return f"{message} {hints.get(reason, '')}".strip()


def upload(
    settings: Settings,
    path: Path,
    metadata: dict[str, Any],
    on_progress: Callable[[float], None] | None = None,
    notify_subscribers: bool = True,
) -> str:
    """Upload ``path`` with a resumable upload; returns the new video id."""
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    credentials = load_credentials(settings)
    if credentials is None:
        raise NotConnected("YouTube is not connected. Click “Connect YouTube” first.")

    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = _service(credentials).videos().insert(
        part="snippet,status", body=metadata, media_body=media, notifySubscribers=notify_subscribers
    )
    response = None
    retries = 0
    while response is None:
        try:
            status, response = request.next_chunk()
            if status and on_progress:
                on_progress(status.progress())
        except HttpError as exc:
            if exc.resp.status in RETRY_STATUS and retries < MAX_RETRIES:
                retries += 1
                time.sleep(min(60, 2**retries) + random.random())
                continue
            if exc.resp.status == 401:
                raise NotConnected("YouTube sign-in expired. Reconnect YouTube.") from exc
            raise YouTubeError(_error_message(exc)) from exc
        except (ConnectionError, TimeoutError, OSError) as exc:
            if retries < MAX_RETRIES:
                retries += 1
                time.sleep(min(60, 2**retries) + random.random())
                continue
            raise YouTubeError(f"Network error while uploading: {exc}") from exc
    if "id" not in response:
        raise YouTubeError(f"Unexpected response from YouTube: {response}")
    if on_progress:
        on_progress(1.0)
    return response["id"]
