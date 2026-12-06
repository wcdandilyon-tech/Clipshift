"""FastAPI app: JSON API + the single-page web UI."""

from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, highlights, media, transcript, youtube
from .config import Settings, settings as default_settings
from .jobs import JobRunner, has_fresh_render, save_upload
from .store import CLIP_BUSY, PROJECT_BUSY, RENDER_FIELDS, NotFound, ProjectStore

log = logging.getLogger("clipshift")

STATIC_DIR = Path(__file__).parent / "static"
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
MEDIA_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
               ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"}
YOUTUBE_URL_RE = re.compile(r"^https?://([\w-]+\.)*(youtube\.com|youtu\.be|youtube-nocookie\.com)/", re.I)
MAX_SHORT_SECONDS = 180  # YouTube treats vertical videos up to 3 minutes as Shorts


class ClipPatch(BaseModel):
    start: float | None = Field(default=None, ge=0)
    end: float | None = Field(default=None, gt=0)
    title: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=5000)
    hashtags: list[str] | str | None = None
    layout: Literal["crop", "blur"] | None = None
    crop_x: float | None = Field(default=None, ge=0, le=1)
    captions: bool | None = None
    privacy: Literal["private", "unlisted", "public"] | None = None
    publish_at: str | None = None
    made_for_kids: bool | None = None


class NewClip(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)


class AnalyzeOptions(BaseModel):
    num_clips: int = Field(default=5, ge=1, le=20)
    min_len: float = Field(default=20, ge=5, le=180)
    max_len: float = Field(default=60, ge=5, le=180)
    use_ai: bool = True


def create_app(settings: Settings | None = None, sync_jobs: bool = False) -> FastAPI:
    settings = settings or default_settings
    settings.ensure_dirs()
    store = ProjectStore(settings.projects_dir)
    store.recover_interrupted()
    jobs = JobRunner(store, settings, sync=sync_jobs)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        jobs.shutdown()

    app = FastAPI(title="Clipshift", version=__version__, docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
    app.state.store = store
    app.state.jobs = jobs
    app.state.settings = settings
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    @app.middleware("http")
    async def require_app_header(request: Request, call_next):
        # Blocks cross-site form posts: other websites can't add this header without a CORS preflight.
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
            if request.headers.get("x-clipshift") != "1":
                return JSONResponse({"detail": "Missing X-Clipshift header."}, status_code=403)
        return await call_next(request)

    # ------------------------------------------------------------------ helpers
    def get_project(pid: str) -> dict[str, Any]:
        try:
            return store.get(pid)
        except NotFound:
            raise HTTPException(404, "Project not found") from None

    def get_clip(pid: str, cid: str) -> tuple[dict[str, Any], dict[str, Any]]:
        project = get_project(pid)
        try:
            return project, store.find_clip(project, cid)
        except NotFound:
            raise HTTPException(404, "Clip not found") from None

    def serialize(project: dict[str, Any]) -> dict[str, Any]:
        data = dict(project)
        pid = project["id"]
        data["source_url"] = f"/media/{pid}/source" if project.get("source_file") else None
        clips = []
        for clip in project["clips"]:
            item = dict(clip)
            fresh = has_fresh_render(store, pid, clip)
            item["duration"] = round(clip["end"] - clip["start"], 2)
            item["has_output"] = fresh
            item["output_url"] = f"/media/{pid}/clips/{clip['id']}.mp4?v={clip.get('rendered_sig')}" if fresh else None
            item["thumb_url"] = f"/media/{pid}/thumbs/{clip['id']}.jpg?t={clip['start']}" if project.get("source_file") else None
            clips.append(item)
        data["clips"] = clips
        data["busy"] = project["status"] in PROJECT_BUSY or any(c["status"] in CLIP_BUSY for c in clips)
        return data

    def redirect_uri(request: Request) -> str:
        return str(request.base_url)

    # ------------------------------------------------------------------ pages
    @app.get("/", include_in_schema=False)
    def index(request: Request, code: str | None = None, state: str | None = None, error: str | None = None):
        if state and (code or error):  # Google OAuth redirect lands here
            if error:
                return RedirectResponse(f"/?youtube_error={quote(error)}")
            try:
                youtube.finish_auth(settings, redirect_uri(request), state, code or "")
            except youtube.YouTubeError as exc:
                return RedirectResponse(f"/?youtube_error={quote(str(exc))}")
            return RedirectResponse("/?youtube=connected")
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------ status & auth
    @app.get("/api/status")
    def status() -> dict[str, Any]:
        connected_channel = None
        try:
            connected_channel = youtube.channel_info(settings)
        except Exception as exc:  # never break the UI over this
            log.warning("Could not read YouTube channel: %s", exc)
        ffmpeg_ok = True
        try:
            media.require_ffmpeg()
        except media.MediaError:
            ffmpeg_ok = False
        return {
            "version": __version__,
            "ffmpeg": ffmpeg_ok,
            "burn_captions": media.ffmpeg_has_filter("ass"),
            "whisper": transcript.whisper_available(),
            "claude": {"configured": highlights.claude_credentials_present(), "model": settings.claude_model},
            "youtube": {
                "client_secrets": youtube.client_secrets_present(settings),
                "connected": connected_channel is not None,
                "channel": connected_channel,
            },
        }

    @app.get("/auth/youtube", include_in_schema=False)
    def auth_start(request: Request):
        try:
            return RedirectResponse(youtube.start_auth(settings, redirect_uri(request)))
        except youtube.YouTubeError as exc:
            return RedirectResponse(f"/?youtube_error={quote(str(exc))}")

    @app.post("/api/youtube/client-secret")
    def upload_client_secret(file: UploadFile = File(...)) -> dict[str, Any]:
        raw = file.file.read(256 * 1024)
        try:
            youtube.save_client_secrets(settings, raw)
        except youtube.YouTubeError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"ok": True}

    @app.post("/api/youtube/disconnect")
    def youtube_disconnect() -> dict[str, Any]:
        youtube.disconnect(settings)
        return {"ok": True}

    # ------------------------------------------------------------------ projects
    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        return [
            {
                "id": p["id"],
                "title": p["title"],
                "status": p["status"],
                "created_at": p["created_at"],
                "duration": p["duration"],
                "clip_count": len(p["clips"]),
                "uploaded_count": sum(1 for c in p["clips"] if c["status"] == "uploaded"),
                "thumb_url": f"/media/{p['id']}/poster.jpg" if p.get("source_file") else None,
            }
            for p in store.list()
        ]

    @app.post("/api/projects", status_code=201)
    def create_project(
        url: str = Form(""),
        file: UploadFile | None = File(None),
        captions_file: UploadFile | None = File(None),
        num_clips: int = Form(5),
        min_len: float = Form(20),
        max_len: float = Form(60),
        use_ai: bool = Form(True),
        captions: bool = Form(True),
        layout: Literal["crop", "blur"] = Form("crop"),
    ) -> dict[str, Any]:
        url = url.strip()
        has_file = file is not None and bool(file.filename)
        if bool(url) == has_file:
            raise HTTPException(400, "Provide either a YouTube link or a video file.")
        if url and not YOUTUBE_URL_RE.match(url):
            raise HTTPException(400, "That doesn't look like a YouTube link.")
        if not 1 <= num_clips <= 20:
            raise HTTPException(400, "Number of clips must be between 1 and 20.")
        if not 5 <= min_len <= max_len <= MAX_SHORT_SECONDS:
            raise HTTPException(400, f"Clip lengths must satisfy 5 ≤ min ≤ max ≤ {MAX_SHORT_SECONDS} seconds.")

        options = {
            "num_clips": num_clips, "min_len": min_len, "max_len": max_len,
            "use_ai": use_ai, "captions": captions, "layout": layout,
        }
        if url:
            project = store.create({"type": "url", "url": url}, options)
        else:
            assert file is not None
            ext = Path(file.filename or "").suffix.lower()
            if ext not in VIDEO_EXTS:
                raise HTTPException(400, f"Unsupported file type {ext or '(none)'}. Use one of: {', '.join(sorted(VIDEO_EXTS))}")
            title = Path(file.filename or "video").stem.replace("_", " ").strip() or "Uploaded video"
            project = store.create({"type": "upload", "filename": file.filename}, options, title=title)
            pdir = store.project_dir(project["id"])
            save_upload(file.file, pdir / f"source{ext}")
            store.update(project["id"], source_file=f"source{ext}")
            if captions_file is not None and captions_file.filename:
                cext = Path(captions_file.filename).suffix.lower()
                if cext == ".json":
                    cext = ".json3"
                if cext in (".vtt", ".srt", ".json3"):
                    save_upload(captions_file.file, pdir / f"captions{cext}")
        jobs.ingest(project["id"])
        return serialize(store.get(project["id"]))

    @app.get("/api/projects/{pid}")
    def read_project(pid: str) -> dict[str, Any]:
        return serialize(get_project(pid))

    @app.delete("/api/projects/{pid}")
    def delete_project(pid: str) -> dict[str, Any]:
        get_project(pid)
        store.delete(pid)
        return {"ok": True}

    @app.post("/api/projects/{pid}/retry")
    def retry_project(pid: str) -> dict[str, Any]:
        project = get_project(pid)
        if project["status"] in PROJECT_BUSY:
            raise HTTPException(409, "This project is already being processed.")
        jobs.ingest(pid)
        return serialize(store.get(pid))

    @app.post("/api/projects/{pid}/analyze")
    def analyze(pid: str, options: AnalyzeOptions) -> dict[str, Any]:
        project = get_project(pid)
        if project["status"] in PROJECT_BUSY:
            raise HTTPException(409, "This project is already being processed.")
        if not project.get("source_file"):
            raise HTTPException(409, "The video hasn't been downloaded yet. Use Retry.")
        if options.min_len > options.max_len:
            raise HTTPException(400, "Minimum length can't be longer than maximum length.")
        with store.edit(pid) as proj:
            proj["options"].update(options.model_dump())
        jobs.analyze(pid)
        return serialize(store.get(pid))

    @app.get("/api/projects/{pid}/transcript")
    def read_transcript(pid: str, start: float = 0, end: float | None = None) -> dict[str, Any]:
        get_project(pid)
        segments = transcript.load(store.transcript_file(pid))
        if end is not None:
            return {"text": transcript.text_between(segments, start, end)}
        return {"segments": [{k: s[k] for k in ("start", "end", "text")} for s in segments]}

    # ------------------------------------------------------------------ clips
    def check_range(project: dict[str, Any], start: float, end: float) -> None:
        duration = project.get("duration") or 0
        if end <= start + 1:
            raise HTTPException(400, "A clip must be at least 1 second long.")
        if duration and end > duration + 0.05:
            raise HTTPException(400, f"The clip ends after the video ({duration:.1f}s).")
        if end - start > MAX_SHORT_SECONDS:
            raise HTTPException(400, f"Shorts can be at most {MAX_SHORT_SECONDS} seconds long.")

    @app.post("/api/projects/{pid}/clips", status_code=201)
    def add_clip(pid: str, body: NewClip) -> dict[str, Any]:
        project = get_project(pid)
        if not project.get("duration"):
            raise HTTPException(409, "The video isn't ready yet.")
        end = min(body.end, project["duration"])
        check_range(project, body.start, end)
        segments = transcript.load(store.transcript_file(pid))
        text = transcript.text_between(segments, body.start, end) if segments else ""
        clip = store.make_clip(
            body.start,
            end,
            title=highlights._title_from_text(text, "New Short"),
            description=text[:300],
            manual=True,
            layout=project["options"].get("layout", "crop"),
            captions=bool(project["options"].get("captions", True) and segments),
            reason="Added by you",
        )
        with store.edit(pid) as proj:
            proj["clips"].append(clip)
        return serialize(store.get(pid))

    @app.patch("/api/projects/{pid}/clips/{cid}")
    def patch_clip(pid: str, cid: str, body: ClipPatch) -> dict[str, Any]:
        project, clip = get_clip(pid, cid)
        changes = body.model_dump(exclude_unset=True)
        if "hashtags" in changes:
            changes["hashtags"] = highlights.normalize_hashtags(changes["hashtags"] or [], limit=15)
        if changes.get("publish_at") == "":
            changes["publish_at"] = None
        if changes.get("publish_at"):
            try:
                youtube.normalize_publish_at(changes["publish_at"])
            except youtube.YouTubeError as exc:
                raise HTTPException(400, str(exc)) from None
        touches_render = any(k in changes and changes[k] != clip.get(k) for k in RENDER_FIELDS)
        if clip["status"] in CLIP_BUSY and (touches_render or clip["status"] == "uploading"):
            raise HTTPException(409, "Wait until this clip finishes rendering/uploading before changing it.")
        start = changes.get("start", clip["start"])
        end = changes.get("end", clip["end"])
        check_range(project, start, end)
        with store.edit_clip(pid, cid) as target:
            target.update(changes)
            target["start"], target["end"] = round(start, 2), round(end, 2)
            if touches_render and target["status"] in ("rendered", "error"):
                target["status"] = "uploaded" if target.get("youtube_id") else "draft"
                target["error"] = None
        if touches_render:
            store.clip_file(pid, cid).unlink(missing_ok=True)
        return serialize(store.get(pid))

    @app.delete("/api/projects/{pid}/clips/{cid}")
    def delete_clip(pid: str, cid: str) -> dict[str, Any]:
        _, clip = get_clip(pid, cid)
        if clip["status"] in CLIP_BUSY:
            raise HTTPException(409, "Wait until this clip finishes rendering/uploading.")
        with store.edit(pid) as proj:
            proj["clips"] = [c for c in proj["clips"] if c["id"] != cid]
        store.clip_file(pid, cid).unlink(missing_ok=True)
        return serialize(store.get(pid))

    @app.post("/api/projects/{pid}/clips/{cid}/render")
    def render_clip(pid: str, cid: str) -> dict[str, Any]:
        project, clip = get_clip(pid, cid)
        if clip["status"] in CLIP_BUSY:
            raise HTTPException(409, "This clip is already being processed.")
        if not project.get("source_file"):
            raise HTTPException(409, "The video isn't ready yet.")
        jobs.render(pid, cid)
        return serialize(store.get(pid))

    @app.post("/api/projects/{pid}/clips/{cid}/upload")
    def upload_clip(pid: str, cid: str) -> dict[str, Any]:
        project, clip = get_clip(pid, cid)
        if clip["status"] in CLIP_BUSY:
            raise HTTPException(409, "This clip is already being processed.")
        if not project.get("source_file"):
            raise HTTPException(409, "The video isn't ready yet.")
        if not youtube.client_secrets_present(settings) or youtube.load_credentials(settings) is None:
            raise HTTPException(409, "Connect your YouTube channel first (button at the top right).")
        if not clip.get("title", "").strip():
            raise HTTPException(400, "Give the clip a title before uploading.")
        if clip.get("publish_at"):
            try:
                youtube.normalize_publish_at(clip["publish_at"])
            except youtube.YouTubeError as exc:
                raise HTTPException(400, str(exc)) from None
        jobs.upload(pid, cid)
        return serialize(store.get(pid))

    # ------------------------------------------------------------------ media
    @app.get("/media/{pid}/source", include_in_schema=False)
    def media_source(pid: str):
        get_project(pid)
        path = store.source_file(pid)
        if path is None or not path.is_file():
            raise HTTPException(404, "Source video not available")
        return FileResponse(path, media_type=MEDIA_TYPES.get(path.suffix.lower(), "application/octet-stream"))

    @app.get("/media/{pid}/clips/{cid}.mp4", include_in_schema=False)
    def media_clip(pid: str, cid: str, download: bool = False):
        _, clip = get_clip(pid, cid)
        path = store.clip_file(pid, cid)
        if not path.is_file():
            raise HTTPException(404, "This clip hasn't been rendered yet")
        filename = None
        if download:
            slug = re.sub(r"[^\w\- ]", "", clip.get("title") or "short").strip().replace(" ", "_")[:60] or "short"
            filename = f"{slug}.mp4"
        return FileResponse(path, media_type="video/mp4", filename=filename)

    def cached_frame(pid: str, name: str, at: float) -> Path:
        src = store.source_file(pid)
        if src is None or not src.is_file():
            raise HTTPException(404, "Source video not available")
        thumbs = store.project_dir(pid) / "thumbs"
        thumbs.mkdir(exist_ok=True)
        dest = thumbs / name
        if not dest.is_file():
            try:
                media.extract_frame(src, dest, at)
            except media.MediaError as exc:
                raise HTTPException(500, str(exc)) from None
        return dest

    @app.get("/media/{pid}/thumbs/{cid}.jpg", include_in_schema=False)
    def media_thumb(pid: str, cid: str):
        project, clip = get_clip(pid, cid)
        at = min(clip["start"] + 1.0, (clip["start"] + clip["end"]) / 2)
        name = f"{cid}_{int(clip['start'] * 10)}.jpg"
        return FileResponse(cached_frame(pid, name, at), media_type="image/jpeg",
                            headers={"Cache-Control": "max-age=3600"})

    @app.get("/media/{pid}/poster.jpg", include_in_schema=False)
    def media_poster(pid: str):
        project = get_project(pid)
        at = min(10.0, (project.get("duration") or 0) * 0.1)
        return FileResponse(cached_frame(pid, "poster.jpg", at), media_type="image/jpeg",
                            headers={"Cache-Control": "max-age=3600"})

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    s = default_settings
    try:
        media.require_ffmpeg()
    except media.MediaError as exc:
        log.warning("%s", exc)
    if s.host not in ("127.0.0.1", "localhost"):
        log.warning("Clipshift has no login. Only expose it on a network you trust.")
    print(f"\n  Clipshift is running → http://localhost:{s.port}\n")
    uvicorn.run(create_app(s), host=s.host, port=s.port, log_level="warning")
