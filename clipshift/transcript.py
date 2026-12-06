"""Transcripts: parse YouTube captions (json3 / WebVTT / SRT) or transcribe with faster-whisper.

Everything is normalised to a list of segments::

    {"start": 1.2, "end": 3.4, "text": "hello there",
     "words": [{"start": 1.2, "end": 1.6, "text": "hello"}, {"start": 1.6, "end": 3.4, "text": "there"}]}
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any, Callable, Iterable

Segment = dict[str, Any]
Word = dict[str, Any]

_TS = r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})"
_CUE_RE = re.compile(rf"^\s*{_TS}\s*-->\s*{_TS}")
_INLINE_TS_RE = re.compile(r"<(\d{1,2}:\d{2}:\d{2}[.,]\d{1,3}|\d{1,2}:\d{2}[.,]\d{1,3})>")
_TAG_RE = re.compile(r"<[^>]*>")
_WS_RE = re.compile(r"\s+")
_ANNOTATION_RE = re.compile(r"^[\[(].*[\])]$")  # [Music], (applause)


def _clean(text: str) -> str:
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub("", text))).strip()


def _ts_to_seconds(hours: str | None, minutes: str, seconds: str, millis: str) -> float:
    return int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds) + int(millis.ljust(3, "0")) / 1000


def _parse_clock(value: str) -> float:
    parts = re.split(r"[:.,]", value)
    if len(parts) == 4:
        return _ts_to_seconds(parts[0], parts[1], parts[2], parts[3])
    return _ts_to_seconds(None, parts[0], parts[1], parts[2])


def _spread_words(pieces: list[tuple[float, float, str]]) -> list[Word]:
    """Split timed text pieces into words, sharing each piece's time span by character length."""
    words: list[Word] = []
    for start, end, text in pieces:
        tokens = [t for t in _clean(text).split(" ") if t]
        if not tokens:
            continue
        span = max(end - start, 0.0)
        total = sum(len(t) for t in tokens) or 1
        cursor = start
        for token in tokens:
            length = span * len(token) / total
            words.append({"start": round(cursor, 3), "end": round(cursor + length, 3), "text": token})
            cursor += length
    return words


def _make_segment(start: float, end: float, words: list[Word], text: str | None = None) -> Segment | None:
    text = _clean(text if text is not None else " ".join(w["text"] for w in words))
    if not text:
        return None
    return {"start": round(start, 3), "end": round(max(end, start), 3), "text": text, "words": words}


def _clamp_overlaps(segments: list[Segment]) -> list[Segment]:
    segments.sort(key=lambda s: s["start"])
    for current, nxt in zip(segments, segments[1:]):
        if current["end"] > nxt["start"]:
            current["end"] = max(current["start"], nxt["start"])
            for word in current["words"]:
                word["end"] = min(word["end"], current["end"])
                word["start"] = min(word["start"], word["end"])
    return segments


# --------------------------------------------------------------------------- json3


def parse_json3(data: dict[str, Any] | str) -> list[Segment]:
    """Parse YouTube's json3 caption format (word timings when the captions are automatic)."""
    if isinstance(data, str):
        data = json.loads(data)
    raw: list[tuple[float, float, list[tuple[float, str]]]] = []
    for event in data.get("events", []):
        segs = event.get("segs")
        if not segs:
            continue
        start = event.get("tStartMs", 0) / 1000
        end = start + event.get("dDurationMs", 0) / 1000
        pieces = [
            (start + seg.get("tOffsetMs", 0) / 1000, seg.get("utf8", ""))
            for seg in segs
            if seg.get("utf8", "").strip()
        ]
        if pieces:
            raw.append((start, end, pieces))
    raw.sort(key=lambda r: r[0])

    segments: list[Segment] = []
    for index, (start, end, pieces) in enumerate(raw):
        if index + 1 < len(raw):
            end = min(end, max(raw[index + 1][0], start))
        timed = [
            (t, pieces[i + 1][0] if i + 1 < len(pieces) else end, text)
            for i, (t, text) in enumerate(pieces)
        ]
        segment = _make_segment(start, end, _spread_words(timed))
        if segment:
            segments.append(segment)
    return _clamp_overlaps(segments)


# --------------------------------------------------------------------------- vtt / srt


def parse_vtt(text: str) -> list[Segment]:
    """Parse WebVTT or SRT, including YouTube's rolling auto-caption VTT with inline word timings."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n")
    # Group lines into cues: a timing line starts a cue, an empty line ends it.
    cues: list[tuple[float, float, list[str]]] = []
    current: tuple[float, float, list[str]] | None = None
    for index, line in enumerate(lines):
        match = _CUE_RE.match(line)
        if match:
            current = (_ts_to_seconds(*match.groups()[:4]), _ts_to_seconds(*match.groups()[4:]), [])
            cues.append(current)
        elif line == "":
            # YouTube's auto-caption cues open with a blank-ish line; only end a cue that has text.
            if current is not None and current[2]:
                current = None
        elif current is not None and line.strip():
            next_is_cue = index + 1 < len(lines) and _CUE_RE.match(lines[index + 1])
            if not (line.strip().isdigit() and next_is_cue):  # SRT counter of the next cue
                current[2].append(line)

    segments: list[Segment] = []
    last_line = ""
    for start, end, body in cues:
        if not body:
            continue

        timed_lines = [line for line in body if _INLINE_TS_RE.search(line)]
        if timed_lines:
            line = timed_lines[-1]
            parts = _INLINE_TS_RE.split(line)
            # parts: [text, ts, text, ts, text, ...]
            stamps = [start] + [_parse_clock(p) for p in parts[1::2]]
            texts = parts[0::2]
            pieces = [
                (stamps[i], stamps[i + 1] if i + 1 < len(stamps) else end, texts[i])
                for i in range(len(texts))
            ]
            segment = _make_segment(start, end, _spread_words(pieces))
            if segment:
                segments.append(segment)
                last_line = segment["text"]
            continue

        if end - start < 0.05:  # YouTube's 10 ms "hold" cues just repeat the previous line
            continue
        cleaned = [_clean(line) for line in body]
        cleaned = [line for line in cleaned if line]
        if cleaned and cleaned[0] == last_line:
            cleaned = cleaned[1:]  # rolling captions repeat the previous line on top
        if not cleaned:
            continue
        joined = " ".join(cleaned)
        segment = _make_segment(start, end, _spread_words([(start, end, joined)]), joined)
        if segment:
            segments.append(segment)
            last_line = cleaned[-1]
    return _clamp_overlaps(segments)


def parse_caption_file(path: Path) -> list[Segment]:
    content = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.lower() in (".json", ".json3") or content.lstrip().startswith("{"):
        return parse_json3(content)
    return parse_vtt(content)


# --------------------------------------------------------------------------- whisper


def whisper_available() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:
        return False
    return True


def transcribe_with_whisper(
    path: Path, model_size: str = "small", on_progress: Callable[[float], None] | None = None
) -> list[Segment]:
    """Transcribe locally with faster-whisper (optional dependency)."""
    from faster_whisper import WhisperModel

    model = WhisperModel(model_size, device="auto", compute_type="int8")
    segments_iter, info = model.transcribe(str(path), word_timestamps=True, vad_filter=True)
    total = getattr(info, "duration", None) or 0
    segments: list[Segment] = []
    for seg in segments_iter:
        words = [
            {"start": round(w.start, 3), "end": round(w.end, 3), "text": w.word.strip()}
            for w in (seg.words or [])
            if w.word.strip()
        ]
        if not words:
            words = _spread_words([(seg.start, seg.end, seg.text)])
        segment = _make_segment(seg.start, seg.end, words, seg.text)
        if segment:
            segments.append(segment)
        if on_progress and total:
            on_progress(min(1.0, seg.end / total))
    return _clamp_overlaps(segments)


# --------------------------------------------------------------------------- queries


def all_words(segments: Iterable[Segment]) -> list[Word]:
    return [word for segment in segments for word in segment["words"]]


def words_between(segments: list[Segment], start: float, end: float, relative: bool = True) -> list[Word]:
    """Spoken words inside [start, end), optionally re-timed relative to ``start``.

    Non-speech annotations such as "[Music]" are dropped.
    """
    result: list[Word] = []
    for word in all_words(segments):
        mid = (word["start"] + word["end"]) / 2
        if mid < start or mid >= end or _ANNOTATION_RE.match(word["text"]):
            continue
        offset = start if relative else 0.0
        result.append(
            {
                "start": round(max(word["start"], start) - offset, 3),
                "end": round(min(word["end"], end) - offset, 3),
                "text": word["text"],
            }
        )
    return result


def text_between(segments: list[Segment], start: float, end: float) -> str:
    return " ".join(w["text"] for w in words_between(segments, start, end, relative=False))


def phrase_chunks(segments: list[Segment], max_seconds: float = 7.0) -> list[Segment]:
    """Regroup words into phrases that end at punctuation or after ``max_seconds``.

    These are what the highlight finder sees and snaps clip boundaries to.
    """
    words = all_words(segments)
    chunks: list[Segment] = []
    current: list[Word] = []
    for index, word in enumerate(words):
        current.append(word)
        nxt = words[index + 1] if index + 1 < len(words) else None
        sentence_end = word["text"][-1:] in ".?!"
        long_pause = nxt is not None and nxt["start"] - word["end"] > 0.8
        too_long = word["end"] - current[0]["start"] >= max_seconds
        if nxt is None or sentence_end or long_pause or too_long:
            chunk = _make_segment(current[0]["start"], current[-1]["end"], current)
            if chunk:
                chunks.append(chunk)
            current = []
    return chunks


def format_for_prompt(segments: list[Segment]) -> str:
    return "\n".join(
        f"[{chunk['start']:.1f}-{chunk['end']:.1f}] {chunk['text']}" for chunk in phrase_chunks(segments)
    )


def save(path: Path, segments: list[Segment], source: str) -> None:
    path.write_text(json.dumps({"source": source, "segments": segments}), encoding="utf-8")


def load(path: Path) -> list[Segment]:
    if not path.is_file():
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("segments", [])
    except (OSError, json.JSONDecodeError):
        return []
