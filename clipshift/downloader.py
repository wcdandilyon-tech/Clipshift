"""Download a YouTube video (and its captions) with yt-dlp."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable

from . import transcript
from .config import Settings

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


class DownloadError(RuntimeError):
    pass


def _friendly_error(message: str) -> str:
    message = re.sub(r";?\s*please report this issue.*", "", message, flags=re.I | re.S).strip()
    lowered = message.lower()
    if "unable to connect to proxy" in lowered or "failed to resolve" in lowered or "timed out" in lowered:
        return f"{message}\n\nCould not reach YouTube. Check your internet connection (or proxy/firewall)."
    if "sign in to confirm" in lowered or "not a bot" in lowered or "cookies" in lowered:
        return (
            f"{message}\n\nYouTube asked for a signed-in session. Set CLIPSHIFT_COOKIES_FROM_BROWSER=chrome "
            "(or firefox, edge, safari…) in .env so yt-dlp can use your browser's YouTube login, then retry."
        )
    if "private video" in lowered or "members-only" in lowered:
        return f"{message}\n\nThe video is private or members-only; sign-in cookies are needed (see README)."
    if "http error 403" in lowered or "unable to extract" in lowered or "nsig" in lowered:
        return f"{message}\n\nYouTube changed something on its side. Update yt-dlp: pip install -U yt-dlp"
    return message


def download(
    url: str,
    dest_dir: Path,
    settings: Settings,
    on_progress: Callable[[float, str], None] | None = None,
) -> dict[str, Any]:
    """Download ``url`` into ``dest_dir/source.<ext>`` and try to fetch its captions.

    Returns ``{"path", "title", "description", "segments", "captions_source", "warnings"}``.
    """
    import yt_dlp

    dest_dir.mkdir(parents=True, exist_ok=True)
    height = settings.max_download_height
    warnings: list[str] = []

    def progress_hook(d: dict[str, Any]) -> None:
        if not on_progress:
            return
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            fraction = min(done / total, 1.0) if total else 0.0
            kind = "audio" if (d.get("info_dict") or {}).get("vcodec") == "none" else "video"
            on_progress(fraction, f"Downloading {kind}… {fraction:.0%}")
        elif d.get("status") == "finished":
            on_progress(1.0, "Download finished, preparing file…")

    options: dict[str, Any] = {
        "format": (
            f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
            f"bv*[height<={height}]+ba/b[height<={height}]/bv*+ba/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": {"default": str(dest_dir / "source.%(ext)s")},
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "progress_hooks": [progress_hook],
        "overwrites": True,
    }
    if settings.cookies_from_browser:
        options["cookiesfrombrowser"] = (settings.cookies_from_browser,)
    if settings.cookies_file:
        options["cookiefile"] = settings.cookies_file

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            if info is None:
                raise DownloadError("yt-dlp returned no information for this link.")
            if info.get("_type") == "playlist":
                raise DownloadError("That link is a playlist or channel. Paste a link to a single video.")
            if info.get("is_live"):
                raise DownloadError("Live streams can't be clipped until they have finished.")
            path = _downloaded_path(info, dest_dir)

            segments: list[dict] = []
            captions_source = None
            try:
                segments, captions_source = _fetch_captions(ydl, info)
            except Exception as exc:  # captions are best effort
                warnings.append(f"Could not download YouTube captions: {exc}")
    except yt_dlp.utils.DownloadError as exc:
        raise DownloadError(_friendly_error(str(exc).removeprefix("ERROR: "))) from exc

    return {
        "path": path,
        "title": info.get("title") or url,
        "description": info.get("description") or "",
        "segments": segments,
        "captions_source": captions_source,
        "warnings": warnings,
    }


def _downloaded_path(info: dict[str, Any], dest_dir: Path) -> Path:
    for item in info.get("requested_downloads") or []:
        filepath = item.get("filepath")
        if filepath and Path(filepath).is_file():
            return Path(filepath)
    candidates = [p for p in dest_dir.glob("source.*") if p.suffix.lower() in VIDEO_EXTS]
    if not candidates:
        raise DownloadError("Download finished but the video file was not found.")
    return max(candidates, key=lambda p: p.stat().st_size)


def _pick_track(tracks: dict[str, list[dict]], preferred: list[str]) -> list[dict] | None:
    for key in preferred:
        if key in tracks and tracks[key]:
            return tracks[key]
    return None


def _fetch_captions(ydl: Any, info: dict[str, Any]) -> tuple[list[dict], str | None]:
    """Prefer creator-uploaded subtitles in the video's language, then YouTube's automatic captions."""
    language = (info.get("language") or "").split("-")[0].lower()
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}

    original_auto = [k for k in auto if k.endswith("-orig")]
    manual_keys = (
        ([language] if language else [])
        + [k for k in manual if language and k.startswith(language + "-")]
        + ["en", "en-US", "en-GB"]
        + [k for k in manual if k.startswith("en")]
    )
    auto_keys = (
        ([f"{language}-orig", language] if language else [])
        + original_auto
        + ["en-orig", "en"]
    )

    for label, tracks, keys in (("subtitles", manual, manual_keys), ("auto-captions", auto, auto_keys)):
        formats = _pick_track(tracks, keys)
        if not formats:
            continue
        by_ext = {f.get("ext"): f for f in formats if f.get("url")}
        fmt = by_ext.get("json3") or by_ext.get("vtt") or by_ext.get("srt")
        if not fmt:
            continue
        raw = ydl.urlopen(fmt["url"]).read().decode("utf-8", errors="replace")
        segments = transcript.parse_json3(raw) if fmt.get("ext") == "json3" else transcript.parse_vtt(raw)
        if segments:
            return segments, f"youtube {label}"
    return [], None
