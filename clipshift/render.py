"""Render a vertical 1080x1920 Short from a time range of the source video."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from . import media
from .config import Settings

OUT_W, OUT_H = 1080, 1920
LAYOUTS = ("crop", "blur")


def _even(value: float) -> int:
    return max(2, int(value) // 2 * 2)


def video_filter(src_w: int, src_h: int, layout: str, crop_x: float, ass_name: str | None = None) -> str:
    """ffmpeg filter_complex that turns the source frame into a 9:16 frame labelled [v].

    * ``crop``: fill the frame with a 9:16 window of the source; ``crop_x`` (0..1) slides it left/right.
    * ``blur``: fit the whole source frame on top of a blurred, darkened copy of itself.
    """
    target = OUT_W / OUT_H
    crop_x = min(1.0, max(0.0, float(crop_x)))
    if layout == "crop":
        if src_w / src_h > target:
            cw, ch = _even(src_h * target), _even(src_h)
            x, y = int(round((src_w - cw) * crop_x)), 0
        else:
            cw, ch = _even(src_w), _even(min(src_h, src_w / target))
            x, y = 0, int(round((src_h - ch) / 2))
        graph = f"[0:v]crop={cw}:{ch}:{x}:{y},scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1"
    elif layout == "blur":
        graph = (
            "[0:v]split=2[bgsrc][fgsrc];"
            "[bgsrc]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            f"boxblur=10:2,scale={OUT_W}:{OUT_H},eq=brightness=-0.12[bg];"
            f"[fgsrc]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    else:
        raise ValueError(f"Unknown layout {layout!r}")
    if ass_name:
        graph += f",ass={ass_name}"
    return graph + ",format=yuv420p[v]"


# --------------------------------------------------------------------------- captions


def _ass_time(seconds: float) -> str:
    cs = int(round(max(0.0, seconds) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


def caption_chunks(words: list[dict], max_words: int = 3, max_chars: int = 18) -> list[list[dict]]:
    """Group words into short on-screen phrases (Shorts-style: 1-3 words at a time)."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        if current:
            joined = " ".join(w["text"] for w in current + [word])
            gap = word["start"] - current[-1]["end"]
            if len(current) >= max_words or len(joined) > max_chars or gap > 0.6:
                chunks.append(current)
                current = []
        current.append(word)
        if word["text"][-1:] in ".?!,;:":
            chunks.append(current)
            current = []
    if current:
        chunks.append(current)
    return chunks


def build_ass(words: list[dict], duration: float, font: str = "Arial", uppercase: bool = True) -> str:
    """ASS subtitles with the word being spoken highlighted in yellow."""
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUT_W}
PlayResY: {OUT_H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{font},84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,1,7,3,2,110,110,620,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines: list[str] = []
    chunks = caption_chunks(words)
    for index, chunk in enumerate(chunks):
        next_start = chunks[index + 1][0]["start"] if index + 1 < len(chunks) else duration
        chunk_end = min(max(chunk[-1]["end"] + 0.35, chunk[-1]["end"]), next_start, duration)
        texts = [_ass_escape(w["text"].upper() if uppercase else w["text"]) for w in chunk]
        for i, word in enumerate(chunk):
            start = chunk[0]["start"] if i == 0 else word["start"]
            end = chunk[i + 1]["start"] if i + 1 < len(chunk) else chunk_end
            if end - start < 0.01:
                continue
            styled = " ".join(
                f"{{\\c&H00FFFF&}}{t}{{\\c&HFFFFFF&}}" if j == i else t for j, t in enumerate(texts)
            )
            lines.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Caption,,0,0,0,,{styled}")
    return header + "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- render


def render_clip(
    settings: Settings,
    src: Path,
    out: Path,
    start: float,
    end: float,
    src_w: int,
    src_h: int,
    has_audio: bool,
    layout: str = "crop",
    crop_x: float = 0.5,
    caption_words: list[dict] | None = None,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    duration = end - start
    if duration <= 0:
        raise ValueError("Clip end must be after its start.")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4")

    ass_name = None
    if caption_words and media.ffmpeg_has_filter("ass"):
        ass_name = f"{out.stem}.ass"
        (out.parent / ass_name).write_text(build_ass(caption_words, duration, settings.caption_font), encoding="utf-8")

    args = [
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}",
        "-filter_complex", video_filter(src_w, src_h, layout, crop_x, ass_name),
        "-map", "[v]",
        "-c:v", "libx264", "-preset", settings.x264_preset, "-crf", "20", "-fpsmax", "60",
        "-movflags", "+faststart",
    ]
    if has_audio:
        fade_out = max(0.0, duration - 0.15)
        args += [
            "-map", "0:a:0",
            "-af", f"afade=t=in:st=0:d=0.05,afade=t=out:st={fade_out:.3f}:d=0.15",
            "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        ]
    args.append(str(tmp))

    try:
        media.run_ffmpeg(args, duration=duration, on_progress=on_progress, cwd=out.parent)
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
        if ass_name:
            (out.parent / ass_name).unlink(missing_ok=True)
    return out
