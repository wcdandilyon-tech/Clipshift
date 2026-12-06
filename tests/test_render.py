from clipshift import media, render
from conftest import needs_ffmpeg


def test_crop_filter_for_landscape_source():
    left = render.video_filter(1920, 1080, "crop", 0.0)
    right = render.video_filter(1920, 1080, "crop", 1.0)
    assert left.startswith("[0:v]crop=606:1080:0:0,scale=1080:1920")
    assert "crop=606:1080:1314:0" in right
    assert left.endswith("format=yuv420p[v]")


def test_crop_filter_for_portrait_source_keeps_width():
    graph = render.video_filter(1080, 1920, "crop", 0.3)
    assert graph.startswith("[0:v]crop=1080:1920:0:0")


def test_blur_filter_and_captions():
    graph = render.video_filter(1280, 720, "blur", 0.5, "abc.ass")
    assert "boxblur" in graph and "overlay" in graph
    assert graph.endswith(",ass=abc.ass,format=yuv420p[v]")


def test_caption_chunks():
    words = [
        {"start": 0.0, "end": 0.3, "text": "one"},
        {"start": 0.3, "end": 0.6, "text": "two,"},
        {"start": 0.6, "end": 0.9, "text": "three"},
        {"start": 0.9, "end": 1.2, "text": "four"},
        {"start": 1.2, "end": 1.5, "text": "five"},
        {"start": 1.5, "end": 1.8, "text": "six"},
        {"start": 3.0, "end": 3.3, "text": "later"},
    ]
    chunks = [[w["text"] for w in c] for c in render.caption_chunks(words)]
    assert chunks == [["one", "two,"], ["three", "four", "five"], ["six"], ["later"]]


def test_build_ass_highlights_active_word_and_escapes():
    words = [
        {"start": 0.5, "end": 1.0, "text": "hello"},
        {"start": 1.0, "end": 1.5, "text": "{world}"},
    ]
    ass = render.build_ass(words, duration=5.0)
    dialogues = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert len(dialogues) == 2
    assert dialogues[0].startswith("Dialogue: 0,0:00:00.50,0:00:01.00,Caption")
    assert "{\\c&H00FFFF&}HELLO{\\c&HFFFFFF&} (WORLD)" in dialogues[0]
    assert dialogues[1].endswith("HELLO {\\c&H00FFFF&}(WORLD){\\c&HFFFFFF&}")
    assert "0:00:01.85" in dialogues[1]  # last word lingers 0.35 s
    assert "PlayResX: 1080" in ass


@needs_ffmpeg
def test_render_clip_produces_vertical_video(sample_video, tmp_path, settings):
    words = [{"start": 0.2, "end": 0.8, "text": "Testing"}, {"start": 0.8, "end": 1.5, "text": "captions!"}]
    progress = []
    out = render.render_clip(
        settings, sample_video, tmp_path / "clip.mp4", 18.0, 21.0, 1280, 720, True,
        "crop", 0.25, words, progress.append,
    )
    info = media.probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)
    assert abs(info["duration"] - 3.0) < 0.2
    assert info["has_audio"]
    assert progress[-1] == 1.0
    assert not list(tmp_path.glob("*.ass")) and not list(tmp_path.glob("*.part.mp4"))


@needs_ffmpeg
def test_render_blur_without_audio(sample_video, tmp_path, settings):
    out = render.render_clip(settings, sample_video, tmp_path / "b.mp4", 1, 3, 1280, 720, False, "blur", 0.5)
    info = media.probe(out)
    assert (info["width"], info["height"], info["has_audio"]) == (1080, 1920, False)


@needs_ffmpeg
def test_probe_and_loudness(sample_video):
    info = media.probe(sample_video)
    assert (info["width"], info["height"]) == (1280, 720)
    assert abs(info["duration"] - 30) < 0.2
    loud = media.audio_loudness(sample_video)
    assert loud.size >= 59
    assert loud[40:46].mean() > loud[0:20].mean() + 20  # 20-23 s is loud
