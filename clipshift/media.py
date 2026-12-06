"""ffmpeg / ffprobe helpers."""

from __future__ import annotations

import functools
import json
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

ProgressCallback = Callable[[float], None]


class MediaError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        raise MediaError(
            f"{' and '.join(missing)} not found on PATH. Install FFmpeg (https://ffmpeg.org/download.html)."
        )


@functools.lru_cache(maxsize=None)
def ffmpeg_has_filter(name: str) -> bool:
    if shutil.which("ffmpeg") is None:
        return False
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return re.search(rf"^\s*\S+\s+{re.escape(name)}\s", out, re.MULTILINE) is not None


def probe(path: Path) -> dict:
    """Return duration, display width/height (rotation applied), fps and whether there is audio."""
    require_ffmpeg()
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise MediaError(f"Could not read video file: {result.stderr.strip() or 'unknown error'}")
    info = json.loads(result.stdout or "{}")
    streams = info.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video" and not _is_cover_art(s)), None)
    if video is None:
        raise MediaError("The file has no video stream.")
    width, height = int(video["width"]), int(video["height"])
    if abs(_rotation(video)) in (90, 270):
        width, height = height, width
    duration = _float(info.get("format", {}).get("duration")) or _float(video.get("duration"))
    if not duration:
        raise MediaError("Could not determine the video duration.")
    return {
        "duration": duration,
        "width": width,
        "height": height,
        "fps": _fps(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
    }


def _is_cover_art(stream: dict) -> bool:
    return bool(stream.get("disposition", {}).get("attached_pic"))


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"]))
            except (TypeError, ValueError):
                pass
    try:
        return int(stream.get("tags", {}).get("rotate", 0))
    except (TypeError, ValueError):
        return 0


def _float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _fps(rate: str | None) -> float:
    if not rate or rate == "0/0":
        return 30.0
    if "/" in rate:
        num, den = rate.split("/", 1)
        try:
            return float(num) / float(den) if float(den) else 30.0
        except ValueError:
            return 30.0
    return _float(rate) or 30.0


def run_ffmpeg(
    args: Sequence[str],
    duration: float | None = None,
    on_progress: ProgressCallback | None = None,
    cwd: Path | None = None,
) -> None:
    """Run ffmpeg with machine-readable progress, raising MediaError with stderr on failure."""
    require_ffmpeg()
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-progress", "pipe:1", "-nostats", *args]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(cwd) if cwd else None,
    )
    stderr_lines: list[str] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line)
            if len(stderr_lines) > 200:
                del stderr_lines[:100]

    drainer = threading.Thread(target=_drain_stderr, daemon=True)
    drainer.start()
    assert proc.stdout is not None
    for line in proc.stdout:
        key, _, value = line.strip().partition("=")
        if key == "out_time_us" and duration and on_progress:
            try:
                on_progress(min(1.0, max(0.0, int(value) / 1_000_000 / duration)))
            except ValueError:
                pass
    proc.wait()
    drainer.join(timeout=5)
    if proc.returncode != 0:
        tail = "".join(stderr_lines[-15:]).strip()
        raise MediaError(f"ffmpeg failed (exit {proc.returncode}): {tail}")
    if on_progress:
        on_progress(1.0)


def audio_loudness(path: Path, rate: int = 8000, chunk_seconds: float = 0.5) -> np.ndarray:
    """Loudness in dBFS for every ``chunk_seconds`` of audio (empty array if there is no audio)."""
    require_ffmpeg()
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-i", str(path),
        "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert proc.stdout is not None
    chunk_samples = int(rate * chunk_seconds)
    chunk_bytes = chunk_samples * 2
    values: list[float] = []
    buffer = b""
    while True:
        data = proc.stdout.read(chunk_bytes * 64)
        if not data:
            break
        buffer += data
        usable = len(buffer) - (len(buffer) % chunk_bytes)
        if usable:
            samples = np.frombuffer(buffer[:usable], dtype="<i2").astype(np.float32) / 32768.0
            rms = np.sqrt(np.mean(samples.reshape(-1, chunk_samples) ** 2, axis=1))
            values.extend((20 * np.log10(np.maximum(rms, 1e-5))).tolist())
            buffer = buffer[usable:]
    proc.wait()
    if len(buffer) >= 2:
        samples = np.frombuffer(buffer[: len(buffer) - len(buffer) % 2], dtype="<i2").astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(samples**2)))
        values.append(20 * np.log10(max(rms, 1e-5)))
    return np.asarray(values, dtype=np.float32)


def extract_frame(src: Path, dest: Path, at: float, height: int = 360) -> None:
    """Grab one JPEG frame at ``at`` seconds."""
    require_ffmpeg()
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y",
            "-ss", f"{max(0.0, at):.3f}", "-i", str(src),
            "-frames:v", "1", "-vf", f"scale=-2:{height}", "-q:v", "4", str(dest),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not dest.exists():
        raise MediaError(f"Could not extract frame: {result.stderr.strip()}")
