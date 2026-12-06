"""Pick the best moments of a long video to turn into Shorts.

Two strategies:

* **Claude** (when the transcript is available and Anthropic credentials are set): Claude reads
  the timestamped transcript and proposes self-contained, hook-first clips with titles,
  descriptions and hashtags.
* **Audio heuristic** (always available): finds the loudest, most speech-dense stretches,
  then snaps them to sentence boundaries when a transcript exists.
"""

from __future__ import annotations

import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
from pydantic import BaseModel

from . import transcript
from .config import Settings

LOUDNESS_STEP = 0.5  # seconds per loudness sample


class HighlightError(RuntimeError):
    pass


@dataclass
class Highlight:
    start: float
    end: float
    title: str = ""
    description: str = ""
    hashtags: list[str] = field(default_factory=lambda: ["#shorts"])
    reason: str = ""
    score: float | None = None

    def as_clip_fields(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- helpers


def target_length(min_len: float, max_len: float) -> float:
    return float(min(max_len, max(min_len, (min_len + max_len) / 2)))


def normalize_hashtags(tags: list[str] | str, limit: int = 5) -> list[str]:
    if isinstance(tags, str):
        tags = re.split(r"[\s,]+", tags)
    result: list[str] = []
    for tag in tags:
        cleaned = re.sub(r"[^\w]", "", tag.strip().lstrip("#"), flags=re.UNICODE)
        if cleaned and f"#{cleaned}".lower() not in (t.lower() for t in result):
            result.append(f"#{cleaned}")
    if "#shorts" not in (t.lower() for t in result):
        result.insert(0, "#shorts")
    return result[:limit]


def snap_to_phrases(
    start: float,
    end: float,
    chunks: list[dict],
    min_len: float,
    max_len: float,
    duration: float,
) -> tuple[float, float]:
    """Move clip edges onto phrase boundaries so clips don't cut words in half."""
    start = max(0.0, start)
    end = min(duration, end)
    if chunks:
        starts = [c["start"] for c in chunks if start - 4 <= c["start"] <= start + 3]
        if starts:
            start = min(starts, key=lambda s: abs(s - start))
        ends = [
            c["end"]
            for c in chunks
            if min_len <= c["end"] - start <= max_len and end - 6 <= c["end"] <= end + 4
        ]
        if ends:
            end = min(ends, key=lambda e: abs(e - end))
    # Enforce limits after snapping.
    if end - start > max_len:
        end = start + max_len
    if end - start < min_len:
        end = min(duration, start + min_len)
        if end - start < min_len:
            start = max(0.0, end - min_len)
    return round(start, 2), round(end, 2)


def _title_from_text(text: str, fallback: str) -> str:
    words = text.split()
    if not words:
        return fallback
    title = " ".join(words[:9])
    title = title[0].upper() + title[1:]
    if len(words) > 9:
        title = title.rstrip(".,;:!?-–—") + "…"
    return title


def _fmt_time(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}" if seconds >= 3600 else f"{seconds // 60}:{seconds % 60:02d}"


def _overlaps(a: tuple[float, float], b: tuple[float, float], gap: float = 1.0) -> bool:
    return a[0] < b[1] + gap and b[0] < a[1] + gap


# --------------------------------------------------------------------------- heuristic


def heuristic_highlights(
    loudness: np.ndarray,
    duration: float,
    segments: list[dict],
    num_clips: int,
    min_len: float,
    max_len: float,
    step: float = LOUDNESS_STEP,
) -> list[Highlight]:
    length = target_length(min_len, max_len)
    chunks = transcript.phrase_chunks(segments) if segments else []

    if duration <= length + 1:
        end = min(duration, max_len)
        text = transcript.text_between(segments, 0, end)
        return [
            Highlight(0.0, round(end, 2), _title_from_text(text, "Highlight"), text[:300], reason="Whole video", score=1.0)
        ]

    bins = max(1, int(np.ceil(duration / step)))
    if loudness.size:
        if loudness.size < bins:  # audio shorter than the video: treat the rest as silence
            values = np.pad(loudness, (0, bins - loudness.size), constant_values=float(loudness.min()))
        else:
            values = loudness[:bins]
        spread = float(np.std(values)) or 1.0
        score = np.clip((values - float(np.median(values))) / spread, -3, 3)
    else:
        score = np.zeros(bins, dtype=np.float32)

    reason = "Loud, high-energy moment"
    if segments:
        density = np.zeros(bins, dtype=np.float32)
        for word in transcript.all_words(segments):
            idx = int(((word["start"] + word["end"]) / 2) // step)
            if 0 <= idx < bins:
                density[idx] += 1
        if density.any():
            dz = (density - density.mean()) / (density.std() or 1.0)
            score = score + 0.5 * np.clip(dz, -3, 3)
            reason = "Energetic stretch with dense speech"

    window = max(1, int(round(length / step)))
    if window >= bins:
        window = bins
    kernel = np.ones(window, dtype=np.float32) / window
    window_scores = np.convolve(score, kernel, mode="valid")  # index i = window starting at bin i
    starts = np.arange(window_scores.size) * step

    # Intros and outros rarely make good Shorts.
    if duration > 300:
        window_scores = window_scores - 0.6 * ((starts < duration * 0.03) | (starts + length > duration * 0.97))

    ranked = np.argsort(window_scores)[::-1]
    lo, hi = float(window_scores.min()), float(window_scores.max())
    chosen: list[Highlight] = []
    taken: list[tuple[float, float]] = []
    for idx in ranked:
        if len(chosen) >= num_clips:
            break
        start = float(starts[idx])
        clip_start, clip_end = snap_to_phrases(start, start + length, chunks, min_len, max_len, duration)
        if any(_overlaps((clip_start, clip_end), t) for t in taken):
            continue
        taken.append((clip_start, clip_end))
        text = transcript.text_between(segments, clip_start, clip_end) if segments else ""
        norm = (float(window_scores[idx]) - lo) / (hi - lo) if hi > lo else 1.0
        chosen.append(
            Highlight(
                start=clip_start,
                end=clip_end,
                title=_title_from_text(text, f"Highlight at {_fmt_time(clip_start)}"),
                description=text[:300],
                reason=reason,
                score=round(0.4 + 0.6 * norm, 2),
            )
        )
    return chosen


# --------------------------------------------------------------------------- Claude


class ClipIdea(BaseModel):
    start_seconds: float
    end_seconds: float
    title: str
    description: str
    hashtags: list[str]
    hook: str
    virality_score: int


class ClipPlan(BaseModel):
    clips: list[ClipIdea]


SYSTEM_PROMPT = """You are an expert short-form video editor who cuts long YouTube videos into YouTube Shorts.

A great Short is self-contained: a viewer who has never seen the source video understands it. \
It opens on a strong hook in the first two seconds (a surprising claim, a question, a punchline \
setup, a dramatic moment) and ends on a payoff, not mid-thought. Clips start at the beginning \
of a sentence and end at the end of one.

Titles are under 70 characters, curiosity-driven and accurate (no clickbait the clip does not \
deliver). Descriptions are one or two short sentences. Hashtags are relevant and specific; \
include #shorts."""


def claude_credentials_present() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return (Path.home() / ".config" / "anthropic").is_dir()


def build_prompt(
    title: str, description: str, duration: float, segments: list[dict], num_clips: int, min_len: float, max_len: float
) -> str:
    return f"""Pick the {num_clips} best moments in this video to publish as YouTube Shorts.

Video title: {title}
Video description: {description[:1500] or "(none)"}
Video length: {duration:.0f} seconds

Rules for every clip:
- Between {min_len:.0f} and {max_len:.0f} seconds long ({target_length(min_len, max_len):.0f} s is ideal).
- start_seconds and end_seconds come from the transcript timestamps; start where a phrase starts, end where a phrase ends.
- Clips must not overlap. Rank them best first; virality_score is 1-100.
- If the video has fewer than {num_clips} strong moments, return fewer clips.
- hook: one sentence on why this moment will stop the scroll.

Timestamped transcript, one phrase per line as [start-end] text, times in seconds:
{transcript.format_for_prompt(segments)}"""


def claude_highlights(
    settings: Settings,
    title: str,
    description: str,
    duration: float,
    segments: list[dict],
    num_clips: int,
    min_len: float,
    max_len: float,
    client: Any = None,
) -> list[Highlight]:
    import anthropic

    if not segments:
        raise HighlightError("No transcript, so Claude has nothing to read.")
    client = client or anthropic.Anthropic()
    try:
        response = client.beta.messages.parse(
            model=settings.claude_model,
            max_tokens=16000,
            # Server-side fallback: if the model declines, the API retries on a recommended model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={"effort": settings.claude_effort},
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": build_prompt(title, description, duration, segments, num_clips, min_len, max_len),
                }
            ],
            output_format=ClipPlan,
        )
    except anthropic.AuthenticationError as exc:
        raise HighlightError("Anthropic credentials were rejected. Check ANTHROPIC_API_KEY.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise HighlightError(f"Anthropic API permission denied: {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise HighlightError(f"Model {settings.claude_model!r} not found: {exc.message}") from exc
    except anthropic.RateLimitError as exc:
        raise HighlightError("Anthropic API rate limit reached. Try again in a minute.") from exc
    except anthropic.APIStatusError as exc:
        raise HighlightError(f"Anthropic API error ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise HighlightError("Could not reach the Anthropic API (network error).") from exc
    except TypeError as exc:  # raised by the SDK when no credentials can be resolved
        raise HighlightError(f"Anthropic credentials missing: {exc}") from exc

    if response.stop_reason == "refusal":
        raise HighlightError("Claude declined to analyse this transcript.")
    if response.stop_reason == "max_tokens":
        raise HighlightError("Claude's answer was cut off (max_tokens).")
    plan: ClipPlan | None = response.parsed_output
    if plan is None:
        raise HighlightError("Claude returned no clip plan.")
    return validate_ideas(plan.clips, segments, duration, num_clips, min_len, max_len)


def validate_ideas(
    ideas: list[ClipIdea], segments: list[dict], duration: float, num_clips: int, min_len: float, max_len: float
) -> list[Highlight]:
    """Clamp Claude's suggestions to the video and the length limits; drop overlaps."""
    chunks = transcript.phrase_chunks(segments)
    result: list[Highlight] = []
    taken: list[tuple[float, float]] = []
    for idea in sorted(ideas, key=lambda i: i.virality_score, reverse=True):
        if idea.end_seconds <= idea.start_seconds or idea.start_seconds >= duration:
            continue
        start, end = snap_to_phrases(idea.start_seconds, idea.end_seconds, chunks, min_len, max_len, duration)
        if end - start < 3 or any(_overlaps((start, end), t, gap=0.0) for t in taken):
            continue
        taken.append((start, end))
        result.append(
            Highlight(
                start=start,
                end=end,
                title=idea.title.strip()[:100],
                description=idea.description.strip(),
                hashtags=normalize_hashtags(idea.hashtags),
                reason=idea.hook.strip(),
                score=round(max(1, min(100, idea.virality_score)) / 100, 2),
            )
        )
        if len(result) >= num_clips:
            break
    if not result:
        raise HighlightError("Claude's suggestions didn't fit the video; falling back.")
    return result


# --------------------------------------------------------------------------- entry point


def find_highlights(
    settings: Settings,
    video_path: Path,
    project: dict[str, Any],
    segments: list[dict],
    on_message: Callable[[str], None] = lambda _m: None,
) -> tuple[list[Highlight], str, list[str]]:
    """Returns (highlights, method, warnings)."""
    options = project["options"]
    num_clips = int(options["num_clips"])
    min_len, max_len = float(options["min_len"]), float(options["max_len"])
    duration = float(project["duration"])
    warnings: list[str] = []

    if options.get("use_ai") and segments:
        on_message("Claude is reading the transcript to find the best moments…")
        try:
            clips = claude_highlights(
                settings,
                project.get("title", ""),
                project.get("source_description", ""),
                duration,
                segments,
                num_clips,
                min_len,
                max_len,
            )
            return clips, "claude", warnings
        except HighlightError as exc:
            warnings.append(f"AI highlight picking failed, used audio analysis instead: {exc}")
    elif options.get("use_ai"):
        warnings.append("No transcript was available, so clips were picked from the audio instead of by AI.")

    from . import media

    on_message("Analysing audio energy to find highlights…")
    loudness = media.audio_loudness(video_path) if project.get("has_audio", True) else np.array([])
    clips = heuristic_highlights(loudness, duration, segments, num_clips, min_len, max_len)
    return clips, "audio", warnings
