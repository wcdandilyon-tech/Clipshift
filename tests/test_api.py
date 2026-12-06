import pytest
from fastapi.testclient import TestClient

from clipshift import youtube
from clipshift.server import create_app
from conftest import needs_ffmpeg

HEADERS = {"X-Clipshift": "1"}


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings, sync_jobs=True)) as c:
        yield c


def create_from_file(client, sample_video, sample_srt=None, **form):
    files = {"file": ("My Podcast Episode.mp4", sample_video.read_bytes(), "video/mp4")}
    if sample_srt is not None:
        files["captions_file"] = ("captions.srt", sample_srt.read_bytes(), "text/plain")
    data = {"num_clips": "2", "min_len": "5", "max_len": "8", "use_ai": "false", **form}
    response = client.post("/api/projects", files=files, data=data, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def test_mutations_require_app_header(client):
    response = client.post("/api/projects", data={"url": "https://youtu.be/abc"})
    assert response.status_code == 403


def test_unknown_host_rejected(client):
    assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 400


def test_status(client):
    data = client.get("/api/status").json()
    assert data["youtube"] == {"client_secrets": False, "connected": False, "channel": None}
    assert "configured" in data["claude"]


def test_index_served(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Clipshift" in response.text


def test_rejects_non_youtube_links_and_bad_lengths(client):
    bad = client.post("/api/projects", data={"url": "https://example.com/video"}, headers=HEADERS)
    assert bad.status_code == 400
    lengths = client.post(
        "/api/projects", data={"url": "https://youtu.be/abc", "min_len": "90", "max_len": "30"}, headers=HEADERS
    )
    assert lengths.status_code == 400


@needs_ffmpeg
def test_full_flow_upload_render_publish(client, sample_video, sample_srt, monkeypatch):
    project = create_from_file(client, sample_video, sample_srt)
    pid = project["id"]
    assert project["status"] == "ready", project
    assert project["title"] == "My Podcast Episode"
    assert project["has_transcript"] and project["transcript_source"] == "uploaded captions"
    assert project["analysis_method"] == "audio"
    assert (project["width"], project["height"]) == (1280, 720)
    clips = project["clips"]
    assert len(clips) == 2
    best = clips[0]
    assert 15 <= best["start"] <= 24, "the loud section (18-24 s) should rank first"
    assert best["captions"] is True

    # Source video supports range requests so the browser can seek.
    ranged = client.get(f"/media/{pid}/source", headers={"Range": "bytes=0-99"})
    assert ranged.status_code == 206 and len(ranged.content) == 100
    assert client.get(best["thumb_url"]).headers["content-type"] == "image/jpeg"

    # Edit the clip.
    cid = best["id"]
    edited = client.patch(
        f"/api/projects/{pid}/clips/{cid}",
        json={"title": "The big moment", "start": 18.0, "end": 24.5, "hashtags": "#wow funny", "layout": "blur"},
        headers=HEADERS,
    ).json()
    clip = next(c for c in edited["clips"] if c["id"] == cid)
    assert (clip["start"], clip["end"], clip["layout"]) == (18.0, 24.5, "blur")
    assert clip["hashtags"] == ["#shorts", "#wow", "#funny"]

    # Render.
    rendered = client.post(f"/api/projects/{pid}/clips/{cid}/render", headers=HEADERS).json()
    clip = next(c for c in rendered["clips"] if c["id"] == cid)
    assert clip["status"] == "rendered" and clip["has_output"], clip
    video = client.get(clip["output_url"])
    assert video.status_code == 200 and video.headers["content-type"] == "video/mp4"
    download = client.get(f"/media/{pid}/clips/{cid}.mp4?download=1")
    assert 'filename="The_big_moment.mp4"' in download.headers["content-disposition"]

    # Changing the framing invalidates the render.
    changed = client.patch(f"/api/projects/{pid}/clips/{cid}", json={"crop_x": 0.2}, headers=HEADERS).json()
    clip = next(c for c in changed["clips"] if c["id"] == cid)
    assert clip["status"] == "draft" and not clip["has_output"]

    # Upload (YouTube mocked): re-renders first, then uploads.
    uploads = []
    monkeypatch.setattr(youtube, "client_secrets_present", lambda s: True)
    monkeypatch.setattr(youtube, "load_credentials", lambda s: object())

    def fake_upload(settings, path, metadata, on_progress=None, notify_subscribers=True):
        uploads.append((path, metadata))
        on_progress(1.0)
        return "abc123XYZ"

    monkeypatch.setattr(youtube, "upload", fake_upload)
    done = client.post(f"/api/projects/{pid}/clips/{cid}/upload", headers=HEADERS).json()
    clip = next(c for c in done["clips"] if c["id"] == cid)
    assert clip["status"] == "uploaded", clip
    assert clip["youtube_url"] == "https://www.youtube.com/shorts/abc123XYZ"
    path, metadata = uploads[0]
    assert path.is_file()
    assert metadata["snippet"]["title"] == "The big moment #Shorts"
    assert metadata["status"]["privacyStatus"] == "private"

    # Re-analysis keeps uploaded clips.
    again = client.post(
        f"/api/projects/{pid}/analyze",
        json={"num_clips": 1, "min_len": 5, "max_len": 8, "use_ai": False},
        headers=HEADERS,
    ).json()
    assert cid in [c["id"] for c in again["clips"]]

    listing = client.get("/api/projects").json()
    assert listing[0]["uploaded_count"] == 1

    assert client.delete(f"/api/projects/{pid}", headers=HEADERS).status_code == 200
    assert client.get(f"/api/projects/{pid}").status_code == 404


@needs_ffmpeg
def test_manual_clip_and_validation(client, sample_video):
    project = create_from_file(client, sample_video)
    pid = project["id"]
    assert not project["has_transcript"]
    assert any("faster-whisper" in w for w in project["warnings"]) or project["transcript_source"] == "whisper"

    added = client.post(f"/api/projects/{pid}/clips", json={"start": 2, "end": 12}, headers=HEADERS)
    assert added.status_code == 201
    clip = added.json()["clips"][-1]
    assert clip["manual"] and (clip["start"], clip["end"]) == (2.0, 12.0)

    too_long = client.patch(f"/api/projects/{pid}/clips/{clip['id']}", json={"end": 45}, headers=HEADERS)
    assert too_long.status_code == 400
    backwards = client.patch(f"/api/projects/{pid}/clips/{clip['id']}", json={"start": 11, "end": 10}, headers=HEADERS)
    assert backwards.status_code == 400

    not_connected = client.post(f"/api/projects/{pid}/clips/{clip['id']}/upload", headers=HEADERS)
    assert not_connected.status_code == 409

    gone = client.delete(f"/api/projects/{pid}/clips/{clip['id']}", headers=HEADERS)
    assert clip["id"] not in [c["id"] for c in gone.json()["clips"]]


def test_client_secret_upload(client, settings):
    bad = client.post(
        "/api/youtube/client-secret", files={"file": ("x.json", b"{}", "application/json")}, headers=HEADERS
    )
    assert bad.status_code == 400
    good = client.post(
        "/api/youtube/client-secret",
        files={"file": ("x.json", b'{"installed": {"client_id": "a", "client_secret": "b"}}', "application/json")},
        headers=HEADERS,
    )
    assert good.status_code == 200
    assert settings.client_secrets_file.is_file()
    assert client.get("/api/status").json()["youtube"]["client_secrets"] is True
