import shutil
import subprocess
from pathlib import Path

import pytest

from clipshift.config import Settings

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")

SRT = """1
00:00:01,000 --> 00:00:04,000
Welcome back to the channel.

2
00:00:05,000 --> 00:00:09,000
Today we test something really loud.

3
00:00:18,000 --> 00:00:21,000
Here it comes, this is the big moment!

4
00:00:21,000 --> 00:00:24,500
Wow, that was incredible, right?

5
00:00:26,000 --> 00:00:29,000
Thanks for watching, see you next time.
"""


@pytest.fixture(scope="session")
def sample_video(tmp_path_factory) -> Path:
    """30 s 1280x720 test pattern; the tone is loud between 18 s and 24 s and quiet elsewhere."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("media") / "sample.mp4"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-v", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25:duration=30",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=30",
            "-filter_complex", "[1:a]volume='if(between(t,18,24),1.0,0.03)':eval=frame[a]",
            "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast",
            "-c:a", "aac", "-shortest", str(out),
        ],
        check=True,
    )
    return out


@pytest.fixture
def sample_srt(tmp_path) -> Path:
    path = tmp_path / "captions.srt"
    path.write_text(SRT, encoding="utf-8")
    return path


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        allowed_hosts=["testserver", "localhost", "127.0.0.1"],
        x264_preset="ultrafast",
    )
