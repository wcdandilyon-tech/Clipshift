import pytest

from clipshift import transcript

AUTO_JSON3 = {
    "events": [
        {"tStartMs": 0, "dDurationMs": 5000, "id": 1},
        {
            "tStartMs": 160, "dDurationMs": 4000, "wWinId": 1,
            "segs": [{"utf8": "hey"}, {"utf8": " guys", "tOffsetMs": 320}, {"utf8": " welcome", "tOffsetMs": 480}],
        },
        {"tStartMs": 2070, "dDurationMs": 2090, "wWinId": 1, "aAppend": 1, "segs": [{"utf8": "\n"}]},
        {
            "tStartMs": 2080, "dDurationMs": 3000, "wWinId": 1,
            "segs": [{"utf8": "to"}, {"utf8": " my", "tOffsetMs": 160}, {"utf8": " channel.", "tOffsetMs": 320}],
        },
        {"tStartMs": 6000, "dDurationMs": 1000, "segs": [{"utf8": "[Music]"}]},
    ]
}

YOUTUBE_VTT = """WEBVTT
Kind: captions
Language: en

00:00:00.160 --> 00:00:02.070 align:start position:0%

hey<00:00:00.480><c> guys</c><00:00:00.640><c> welcome</c>

00:00:02.070 --> 00:00:02.080 align:start position:0%
hey guys welcome


00:00:02.080 --> 00:00:04.160 align:start position:0%
hey guys welcome
to<00:00:02.240><c> my</c><00:00:02.399><c> channel</c>
"""


def test_parse_json3_word_timings():
    segments = transcript.parse_json3(AUTO_JSON3)
    assert [s["text"] for s in segments] == ["hey guys welcome", "to my channel.", "[Music]"]
    first = segments[0]
    assert first["start"] == 0.16
    assert first["end"] == 2.08  # clamped to the next event
    assert [w["text"] for w in first["words"]] == ["hey", "guys", "welcome"]
    assert first["words"][1]["start"] == 0.48


@pytest.mark.parametrize("filler", ["", " "])
def test_parse_youtube_rolling_vtt_dedupes_lines(filler):
    vtt = YOUTUBE_VTT.replace("position:0%\n\n", f"position:0%\n{filler}\n")
    segments = transcript.parse_vtt(vtt)
    assert [s["text"] for s in segments] == ["hey guys welcome", "to my channel"]
    assert segments[1]["words"][2] == {"start": 2.399, "end": 4.16, "text": "channel"}


def test_parse_srt():
    srt = "1\n00:00:01,000 --> 00:00:03,500\nHello world,\nthis is a test.\n\n2\n00:00:04,000 --> 00:00:06,000\n<i>Second</i> line!\n"
    segments = transcript.parse_vtt(srt)
    assert [s["text"] for s in segments] == ["Hello world, this is a test.", "Second line!"]
    assert segments[0]["words"][0]["start"] == 1.0
    assert segments[0]["words"][-1]["end"] == 3.5


def test_words_between_is_relative_and_skips_annotations():
    segments = transcript.parse_json3(AUTO_JSON3)
    words = transcript.words_between(segments, 2.0, 10.0)
    assert [w["text"] for w in words] == ["to", "my", "channel."]
    assert words[0]["start"] == 0.08
    assert transcript.text_between(segments, 0, 2.1) == "hey guys welcome"


def test_phrase_chunks_split_on_sentence_end():
    segments = transcript.parse_vtt(
        "00:00:00.000 --> 00:00:04.000\nFirst sentence here. Second one starts\n\n"
        "00:00:04.000 --> 00:00:06.000\nand ends here.\n"
    )
    chunks = transcript.phrase_chunks(segments)
    assert [c["text"] for c in chunks] == ["First sentence here.", "Second one starts and ends here."]
    assert "[0.0-" in transcript.format_for_prompt(segments)


def test_save_and_load(tmp_path):
    segments = transcript.parse_json3(AUTO_JSON3)
    path = tmp_path / "t.json"
    transcript.save(path, segments, "test")
    assert transcript.load(path) == segments
    assert transcript.load(tmp_path / "missing.json") == []
