from types import SimpleNamespace

import numpy as np
import pytest

from clipshift import highlights, transcript
from clipshift.config import Settings
from clipshift.highlights import ClipIdea, ClipPlan, HighlightError

SRT = (
    "00:00:10.000 --> 00:00:14.000\nThis is the setup of the joke.\n\n"
    "00:00:14.000 --> 00:00:30.000\nAnd here is the long middle part that keeps going and going.\n\n"
    "00:00:30.000 --> 00:00:41.000\nAnd that is the punchline!\n\n"
    "00:01:30.000 --> 00:01:50.000\nA completely different story starts here.\n"
)


def test_heuristic_prefers_loud_section():
    step = highlights.LOUDNESS_STEP
    duration = 600.0
    loudness = np.full(int(duration / step), -40.0, dtype=np.float32)
    loudness[int(300 / step) : int(340 / step)] = -10.0  # loud stretch at 5:00-5:40
    loudness[int(100 / step) : int(130 / step)] = -18.0  # second-best stretch
    clips = highlights.heuristic_highlights(loudness, duration, [], num_clips=2, min_len=20, max_len=40)
    assert len(clips) == 2
    best, second = clips
    assert 295 <= best.start <= 310 and best.end - best.start == pytest.approx(30, abs=0.01)
    assert 90 <= second.start <= 130
    assert best.score >= second.score
    assert best.end <= duration


def test_heuristic_short_video_returns_whole_clip():
    clips = highlights.heuristic_highlights(np.zeros(30), 15.0, [], 3, 20, 60)
    assert len(clips) == 1
    assert (clips[0].start, clips[0].end) == (0.0, 15.0)


def test_heuristic_without_audio_still_returns_non_overlapping_clips():
    clips = highlights.heuristic_highlights(np.array([]), 300.0, [], 4, 20, 40)
    assert len(clips) == 4
    spans = sorted((c.start, c.end) for c in clips)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_snap_to_phrases_moves_edges_to_sentence_boundaries():
    chunks = transcript.phrase_chunks(transcript.parse_vtt(SRT))
    start, end = highlights.snap_to_phrases(11.2, 39.0, chunks, 20, 60, 200)
    assert start == 10.0
    assert end == 41.0


def test_snap_enforces_length_limits():
    assert highlights.snap_to_phrases(5, 200, [], 20, 60, 300) == (5, 65)
    assert highlights.snap_to_phrases(290, 295, [], 20, 60, 300) == (280, 300)


def test_normalize_hashtags():
    assert highlights.normalize_hashtags(["comedy", "#Funny Stuff", "#comedy"]) == ["#shorts", "#comedy", "#FunnyStuff"]
    assert highlights.normalize_hashtags("#a, b c") == ["#shorts", "#a", "#b", "#c"]


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def fake_client(plan, stop_reason="end_turn"):
    messages = FakeMessages(SimpleNamespace(stop_reason=stop_reason, parsed_output=plan))
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


def idea(start, end, score, title="T"):
    return ClipIdea(
        start_seconds=start, end_seconds=end, title=title, description="d",
        hashtags=["funny"], hook="great hook", virality_score=score,
    )


def test_claude_highlights_validates_and_ranks():
    segments = transcript.parse_vtt(SRT)
    plan = ClipPlan(
        clips=[
            idea(90, 110, 70, "Story"),
            idea(10.4, 40.6, 95, "Joke"),
            idea(12, 30, 80, "Overlaps the joke"),
            idea(500, 520, 99, "Past the end"),
        ]
    )
    client, messages = fake_client(plan)
    settings = Settings(data_dir=None)  # type: ignore[arg-type]
    result = highlights.claude_highlights(settings, "Title", "Desc", 200, segments, 3, 15, 60, client=client)

    assert [h.title for h in result] == ["Joke", "Story"]
    assert (result[0].start, result[0].end) == (10.0, 41.0)
    assert result[0].score == 0.95
    assert result[0].hashtags == ["#shorts", "#funny"]
    assert result[0].reason == "great hook"

    call = messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_format"] is ClipPlan
    assert call["fallbacks"] == "default"
    assert call["thinking"] == {"type": "adaptive"}
    assert "[10.0-14.0] This is the setup of the joke." in call["messages"][0]["content"]


def test_claude_refusal_raises():
    client, _ = fake_client(None, stop_reason="refusal")
    with pytest.raises(HighlightError):
        highlights.claude_highlights(
            Settings(data_dir=None), "t", "", 100, transcript.parse_vtt(SRT), 3, 15, 60, client=client  # type: ignore[arg-type]
        )


def test_find_highlights_falls_back_to_audio(monkeypatch):
    def boom(*args, **kwargs):
        raise HighlightError("no credentials")

    monkeypatch.setattr(highlights, "claude_highlights", boom)
    from clipshift import media

    monkeypatch.setattr(media, "audio_loudness", lambda path: np.zeros(400, dtype=np.float32))
    project = {
        "options": {"num_clips": 2, "min_len": 20, "max_len": 40, "use_ai": True},
        "duration": 200.0,
        "title": "t",
        "has_audio": True,
    }
    clips, method, warnings = highlights.find_highlights(
        Settings(data_dir=None), None, project, transcript.parse_vtt(SRT)  # type: ignore[arg-type]
    )
    assert method == "audio"
    assert len(clips) == 2
    assert "no credentials" in warnings[0]


def test_heuristic_pads_short_audio_with_silence():
    step = highlights.LOUDNESS_STEP
    loudness = np.full(int(100 / step), -40.0, dtype=np.float32)
    loudness[:20] = -5.0  # loud only in the first 10 s; audio stops at 100 s of a 300 s video
    clips = highlights.heuristic_highlights(loudness, 300.0, [], 1, 20, 30)
    assert clips[0].start < 10
