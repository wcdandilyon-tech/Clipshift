"""Runtime settings, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, never overrides variables already set."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_list(name: str, default: str) -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


@dataclass
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_hosts: list[str] = field(default_factory=lambda: ["localhost", "127.0.0.1"])

    # Claude (optional, for AI highlight picking)
    claude_model: str = "claude-opus-5-5"
    claude_effort: str = "high"

    # yt-dlp
    cookies_from_browser: str | None = None
    cookies_file: str | None = None
    max_download_height: int = 1080

    # Transcription fallback (optional faster-whisper)
    whisper_model: str = "small"

    # Rendering
    x264_preset: str = "veryfast"
    caption_font: str = "Arial"

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def client_secrets_file(self) -> Path:
        override = os.environ.get("CLIPSHIFT_CLIENT_SECRETS")
        return Path(override) if override else self.data_dir / "client_secret.json"

    @property
    def token_file(self) -> Path:
        return self.data_dir / "youtube_token.json"

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv(Path.cwd() / ".env")
        data_dir = Path(os.environ.get("CLIPSHIFT_DATA_DIR", Path.cwd() / "data")).expanduser().resolve()
        return cls(
            data_dir=data_dir,
            host=os.environ.get("CLIPSHIFT_HOST", "127.0.0.1"),
            port=int(os.environ.get("CLIPSHIFT_PORT", "8000")),
            allowed_hosts=_env_list("CLIPSHIFT_ALLOWED_HOSTS", "localhost,127.0.0.1"),
            claude_model=os.environ.get("CLIPSHIFT_CLAUDE_MODEL", "claude-opus-5-5"),
            claude_effort=os.environ.get("CLIPSHIFT_CLAUDE_EFFORT", "high"),
            cookies_from_browser=os.environ.get("CLIPSHIFT_COOKIES_FROM_BROWSER") or None,
            cookies_file=os.environ.get("CLIPSHIFT_COOKIES_FILE") or None,
            max_download_height=int(os.environ.get("CLIPSHIFT_MAX_HEIGHT", "1080")),
            whisper_model=os.environ.get("CLIPSHIFT_WHISPER_MODEL", "small"),
            x264_preset=os.environ.get("CLIPSHIFT_X264_PRESET", "veryfast"),
            caption_font=os.environ.get("CLIPSHIFT_CAPTION_FONT", "Arial"),
        )

    def ensure_dirs(self) -> None:
        self.projects_dir.mkdir(parents=True, exist_ok=True)


settings = Settings.from_env()
