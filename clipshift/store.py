"""Tiny JSON-file project store.

Each project lives in ``<data>/projects/<id>/`` with a ``project.json`` describing it,
the downloaded ``source.*`` video, an optional ``transcript.json`` and rendered clips.
All reads and writes go through one lock so the web server and the background
workers never see a half-written project.
"""

from __future__ import annotations

import copy
import json
import os
import secrets
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

# Project statuses that mean "a worker is busy with this right now".
PROJECT_BUSY = {"queued", "downloading", "transcribing", "analyzing"}
CLIP_BUSY = {"queued", "rendering", "uploading"}

DEFAULT_OPTIONS = {
    "num_clips": 5,
    "min_len": 20,
    "max_len": 60,
    "use_ai": True,
    "captions": True,
    "layout": "crop",
}

CLIP_DEFAULTS = {
    "title": "",
    "description": "",
    "hashtags": ["#shorts"],
    "reason": "",
    "score": None,
    "layout": "crop",
    "crop_x": 0.5,
    "captions": True,
    "status": "draft",
    "progress": 0.0,
    "error": None,
    "output": None,
    "privacy": "private",
    "publish_at": None,
    "made_for_kids": False,
    "youtube_id": None,
    "youtube_url": None,
    "uploaded_at": None,
}

# Changing any of these invalidates an already-rendered file.
RENDER_FIELDS = ("start", "end", "layout", "crop_x", "captions")


class NotFound(KeyError):
    pass


def new_id(nbytes: int = 5) -> str:
    return secrets.token_hex(nbytes)


def now() -> float:
    return time.time()


class ProjectStore:
    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.RLock()
        self._cache: dict[str, dict[str, Any]] = {}
        root.mkdir(parents=True, exist_ok=True)
        self._load_all()

    # ------------------------------------------------------------------ paths
    def project_dir(self, pid: str) -> Path:
        if not pid or not pid.isalnum():
            raise NotFound(pid)
        return self.root / pid

    def _project_file(self, pid: str) -> Path:
        return self.project_dir(pid) / "project.json"

    def transcript_file(self, pid: str) -> Path:
        return self.project_dir(pid) / "transcript.json"

    def clip_file(self, pid: str, cid: str) -> Path:
        if not cid.isalnum():
            raise NotFound(cid)
        return self.project_dir(pid) / "clips" / f"{cid}.mp4"

    def source_file(self, pid: str) -> Path | None:
        project = self.get(pid)
        name = project.get("source_file")
        return self.project_dir(pid) / name if name else None

    # ------------------------------------------------------------------ io
    def _load_all(self) -> None:
        for path in sorted(self.root.glob("*/project.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            self._cache[data["id"]] = data

    def _write(self, project: dict[str, Any]) -> None:
        path = self._project_file(project["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(project, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    # ------------------------------------------------------------------ api
    def create(self, source: dict[str, Any], options: dict[str, Any], title: str = "") -> dict[str, Any]:
        pid = new_id()
        project = {
            "id": pid,
            "created_at": now(),
            "updated_at": now(),
            "source": source,
            "source_file": None,
            "title": title or source.get("url") or source.get("filename") or "Untitled",
            "source_description": "",
            "duration": None,
            "width": None,
            "height": None,
            "has_audio": True,
            "status": "queued",
            "progress": 0.0,
            "message": "Waiting to start…",
            "warnings": [],
            "error": None,
            "has_transcript": False,
            "transcript_source": None,
            "analysis_method": None,
            "options": {**DEFAULT_OPTIONS, **options},
            "clips": [],
        }
        with self._lock:
            self.project_dir(pid).mkdir(parents=True, exist_ok=True)
            self._cache[pid] = project
            self._write(project)
        return copy.deepcopy(project)

    def get(self, pid: str) -> dict[str, Any]:
        with self._lock:
            if pid not in self._cache:
                raise NotFound(pid)
            return copy.deepcopy(self._cache[pid])

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [copy.deepcopy(p) for p in self._cache.values()]
        return sorted(items, key=lambda p: p["created_at"], reverse=True)

    @contextmanager
    def edit(self, pid: str) -> Iterator[dict[str, Any]]:
        """Mutate a project in place; it is saved when the block exits without error."""
        with self._lock:
            if pid not in self._cache:
                raise NotFound(pid)
            working = copy.deepcopy(self._cache[pid])
            yield working
            working["updated_at"] = now()
            self._cache[pid] = working
            self._write(working)

    def update(self, pid: str, **fields: Any) -> None:
        with self.edit(pid) as project:
            project.update(fields)

    def delete(self, pid: str) -> None:
        with self._lock:
            if pid not in self._cache:
                raise NotFound(pid)
            del self._cache[pid]
            shutil.rmtree(self.project_dir(pid), ignore_errors=True)

    # ------------------------------------------------------------------ clips
    @staticmethod
    def find_clip(project: dict[str, Any], cid: str) -> dict[str, Any]:
        for clip in project["clips"]:
            if clip["id"] == cid:
                return clip
        raise NotFound(cid)

    def get_clip(self, pid: str, cid: str) -> dict[str, Any]:
        return self.find_clip(self.get(pid), cid)

    @contextmanager
    def edit_clip(self, pid: str, cid: str) -> Iterator[dict[str, Any]]:
        with self.edit(pid) as project:
            yield self.find_clip(project, cid)

    def update_clip(self, pid: str, cid: str, **fields: Any) -> None:
        with self.edit_clip(pid, cid) as clip:
            clip.update(fields)

    @staticmethod
    def make_clip(start: float, end: float, **fields: Any) -> dict[str, Any]:
        clip = copy.deepcopy(CLIP_DEFAULTS)
        clip.update(fields)
        clip["id"] = new_id(4)
        clip["start"] = round(float(start), 2)
        clip["end"] = round(float(end), 2)
        return clip

    # ------------------------------------------------------------------ recovery
    def recover_interrupted(self) -> None:
        """Mark work that was in flight when the server stopped as failed, so it can be retried."""
        with self._lock:
            for pid in list(self._cache):
                with self.edit(pid) as project:
                    if project["status"] in PROJECT_BUSY:
                        project["status"] = "error"
                        project["error"] = "Interrupted because the server stopped. Use Retry."
                    for clip in project["clips"]:
                        if clip["status"] in CLIP_BUSY:
                            clip["status"] = "error"
                            clip["error"] = "Interrupted because the server stopped. Try again."
