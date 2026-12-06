"""Background work: download → transcribe → find highlights, render, upload."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import downloader, highlights, media, render, transcript, youtube
from .config import Settings
from .store import CLIP_BUSY, RENDER_FIELDS, NotFound, ProjectStore

log = logging.getLogger("clipshift.jobs")

CAPTION_EXTS = (".json3", ".vtt", ".srt")


def render_signature(clip: dict[str, Any]) -> str:
    payload = json.dumps({k: clip.get(k) for k in RENDER_FIELDS}, sort_keys=True)
    return hashlib.sha1(payload.encode()).hexdigest()[:12]


def has_fresh_render(store: ProjectStore, pid: str, clip: dict[str, Any]) -> bool:
    return (
        bool(clip.get("output"))
        and clip.get("rendered_sig") == render_signature(clip)
        and store.clip_file(pid, clip["id"]).is_file()
    )


def throttled(fn: Callable[[float], None], interval: float = 0.5) -> Callable[[float], None]:
    last = [0.0]

    def wrapper(value: float) -> None:
        now = time.monotonic()
        if value >= 1.0 or now - last[0] >= interval:
            last[0] = now
            fn(value)

    return wrapper


class JobRunner:
    def __init__(self, store: ProjectStore, settings: Settings, sync: bool = False):
        self.store = store
        self.settings = settings
        self.sync = sync  # run inline (tests)
        self._ingest_pool = ThreadPoolExecutor(2, thread_name_prefix="ingest")
        self._render_pool = ThreadPoolExecutor(1, thread_name_prefix="render")
        self._upload_pool = ThreadPoolExecutor(1, thread_name_prefix="upload")
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ submit
    def _submit(self, pool: ThreadPoolExecutor, fn: Callable, *args: Any) -> None:
        if self.sync:
            self._guard(fn, *args)
        else:
            pool.submit(self._guard, fn, *args)

    @staticmethod
    def _guard(fn: Callable, *args: Any) -> None:
        try:
            fn(*args)
        except NotFound:
            log.info("Project or clip was deleted while a job was running")
        except Exception:
            log.exception("Background job crashed")

    def ingest(self, pid: str) -> None:
        self.store.update(pid, status="queued", error=None, progress=0.0, message="Waiting to start…")
        self._submit(self._ingest_pool, self._ingest_job, pid)

    def analyze(self, pid: str) -> None:
        self.store.update(pid, status="analyzing", error=None, progress=0.0, message="Finding highlights…")
        self._submit(self._ingest_pool, self._analyze_job, pid, [])

    def render(self, pid: str, cid: str, then_upload: bool = False) -> None:
        self.store.update_clip(pid, cid, status="queued", error=None, progress=0.0)
        self._submit(self._render_pool, self._render_job, pid, cid, then_upload)

    def upload(self, pid: str, cid: str) -> None:
        clip = self.store.get_clip(pid, cid)
        if has_fresh_render(self.store, pid, clip):
            self.store.update_clip(pid, cid, status="queued", error=None, progress=0.0)
            self._submit(self._upload_pool, self._upload_job, pid, cid)
        else:
            self.render(pid, cid, then_upload=True)

    # ------------------------------------------------------------------ ingest
    def _set(self, pid: str, **fields: Any) -> None:
        self.store.update(pid, **fields)

    def _ingest_job(self, pid: str) -> None:
        project = self.store.get(pid)
        pdir = self.store.project_dir(pid)
        warnings: list[str] = []
        segments: list[dict] = []
        transcript_source = None
        try:
            media.require_ffmpeg()
            if project["source"]["type"] == "url":
                self._set(pid, status="downloading", progress=0.0, message="Starting download…")
                last = [0.0]

                def on_download(fraction: float, message: str) -> None:
                    now = time.monotonic()
                    if fraction >= 1.0 or now - last[0] > 0.5:
                        last[0] = now
                        self._set(pid, progress=fraction, message=message)

                result = downloader.download(project["source"]["url"], pdir, self.settings, on_download)
                path = result["path"]
                segments = result["segments"]
                transcript_source = result["captions_source"]
                warnings += result["warnings"]
                self._set(pid, title=result["title"], source_description=result["description"][:5000])
            else:
                path = pdir / project["source_file"]

            self._set(pid, status="analyzing", progress=0.0, message="Reading video…")
            info = media.probe(path)
            self._set(
                pid,
                source_file=path.name,
                duration=info["duration"],
                width=info["width"],
                height=info["height"],
                has_audio=info["has_audio"],
            )

            if not segments:
                for ext in CAPTION_EXTS:
                    sidecar = pdir / f"captions{ext}"
                    if sidecar.is_file():
                        segments = transcript.parse_caption_file(sidecar)
                        transcript_source = "uploaded captions"
                        break

            if not segments and info["has_audio"] and transcript.whisper_available():
                self._set(pid, status="transcribing", progress=0.0, message="Transcribing speech (Whisper)…")
                segments = transcript.transcribe_with_whisper(
                    path,
                    self.settings.whisper_model,
                    throttled(lambda f: self._set(pid, progress=f, message=f"Transcribing speech… {f:.0%}"), 1.0),
                )
                transcript_source = "whisper"

            if segments:
                transcript.save(self.store.transcript_file(pid), segments, transcript_source or "")
            elif info["has_audio"]:
                warnings.append(
                    "No captions found, so clips have no burned-in subtitles. "
                    "Install faster-whisper (pip install faster-whisper) to transcribe locally."
                )
            self._set(pid, has_transcript=bool(segments), transcript_source=transcript_source)
            self._analyze_job(pid, warnings)
        except NotFound:
            raise
        except Exception as exc:
            log.exception("Ingest failed for %s", pid)
            self._set(pid, status="error", error=str(exc), message="")

    # ------------------------------------------------------------------ analyze
    def _analyze_job(self, pid: str, warnings: list[str]) -> None:
        try:
            project = self.store.get(pid)
            path = self.store.source_file(pid)
            if path is None or not path.is_file():
                raise RuntimeError("The source video is missing. Delete this project and start again.")
            segments = transcript.load(self.store.transcript_file(pid))
            self._set(pid, status="analyzing", progress=0.0, message="Finding highlights…")
            found, method, extra = highlights.find_highlights(
                self.settings, path, project, segments, on_message=lambda m: self._set(pid, message=m)
            )
            options = project["options"]
            with self.store.edit(pid) as proj:
                kept = [
                    c
                    for c in proj["clips"]
                    if c.get("manual") or c["status"] in CLIP_BUSY or c["status"] == "uploaded"
                ]
                for clip in proj["clips"]:
                    if clip not in kept:
                        self.store.clip_file(pid, clip["id"]).unlink(missing_ok=True)
                new_clips = [
                    self.store.make_clip(
                        h.start,
                        h.end,
                        title=h.title,
                        description=h.description,
                        hashtags=h.hashtags,
                        reason=h.reason,
                        score=h.score,
                        layout=options.get("layout", "crop"),
                        captions=bool(options.get("captions", True) and segments),
                    )
                    for h in found
                ]
                proj["clips"] = kept + new_clips
                proj.update(
                    status="ready",
                    progress=1.0,
                    message=f"Found {len(new_clips)} clip{'s' if len(new_clips) != 1 else ''}.",
                    analysis_method=method,
                    warnings=warnings + extra,
                    error=None,
                )
        except NotFound:
            raise
        except Exception as exc:
            log.exception("Analysis failed for %s", pid)
            self._set(pid, status="error", error=str(exc), message="")

    # ------------------------------------------------------------------ render
    def _render_job(self, pid: str, cid: str, then_upload: bool) -> None:
        try:
            self._render(pid, cid)
        except NotFound:
            raise
        except Exception as exc:
            log.exception("Render failed for %s/%s", pid, cid)
            self.store.update_clip(pid, cid, status="error", error=f"Render failed: {exc}")
            return
        if then_upload:
            self.store.update_clip(pid, cid, status="queued", progress=0.0)
            self._submit(self._upload_pool, self._upload_job, pid, cid)

    def _render(self, pid: str, cid: str) -> None:
        project = self.store.get(pid)
        clip = self.store.find_clip(project, cid)
        src = self.store.source_file(pid)
        if src is None or not src.is_file():
            raise RuntimeError("The source video is missing.")
        self.store.update_clip(pid, cid, status="rendering", progress=0.0, error=None)
        words = None
        if clip.get("captions"):
            segments = transcript.load(self.store.transcript_file(pid))
            words = transcript.words_between(segments, clip["start"], clip["end"]) or None
        out = self.store.clip_file(pid, cid)
        render.render_clip(
            self.settings,
            src,
            out,
            clip["start"],
            clip["end"],
            project["width"],
            project["height"],
            project.get("has_audio", True),
            clip.get("layout", "crop"),
            clip.get("crop_x", 0.5),
            words,
            throttled(lambda f: self.store.update_clip(pid, cid, progress=f)),
        )
        self.store.update_clip(
            pid,
            cid,
            status="rendered",
            progress=1.0,
            output=out.name,
            rendered_sig=render_signature(clip),
            rendered_at=time.time(),
        )

    # ------------------------------------------------------------------ upload
    def _upload_job(self, pid: str, cid: str) -> None:
        try:
            clip = self.store.get_clip(pid, cid)
            if not has_fresh_render(self.store, pid, clip):
                self._render(pid, cid)
                clip = self.store.get_clip(pid, cid)
            metadata = youtube.build_metadata(
                clip["title"],
                clip["description"],
                clip.get("hashtags") or [],
                clip.get("privacy", "private"),
                clip.get("publish_at"),
                clip.get("made_for_kids", False),
            )
            self.store.update_clip(pid, cid, status="uploading", progress=0.0, error=None)
            video_id = youtube.upload(
                self.settings,
                self.store.clip_file(pid, cid),
                metadata,
                throttled(lambda f: self.store.update_clip(pid, cid, progress=f)),
            )
            self.store.update_clip(
                pid,
                cid,
                status="uploaded",
                progress=1.0,
                youtube_id=video_id,
                youtube_url=f"https://www.youtube.com/shorts/{video_id}",
                uploaded_at=time.time(),
                uploaded_privacy=metadata["status"]["privacyStatus"],
            )
        except NotFound:
            raise
        except Exception as exc:
            log.exception("Upload failed for %s/%s", pid, cid)
            self.store.update_clip(pid, cid, status="error", error=f"Upload failed: {exc}")

    def shutdown(self) -> None:
        for pool in (self._ingest_pool, self._render_pool, self._upload_pool):
            pool.shutdown(wait=False, cancel_futures=True)


def save_upload(fileobj: Any, dest: Path, chunk: int = 4 * 1024 * 1024) -> int:
    size = 0
    with dest.open("wb") as out:
        while True:
            data = fileobj.read(chunk)
            if not data:
                break
            out.write(data)
            size += len(data)
    return size
