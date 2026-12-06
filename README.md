# Clipshift

Turn a long YouTube video into vertical **YouTube Shorts** and upload them to your channel, all from one local web app.

![Clipshift: source video with the 9:16 crop frame, and a rendered Short with captions](docs/screenshot.png)

1. **Add a video.** Paste a YouTube link or upload a video file.
2. **Get clip suggestions.** Claude reads the transcript and picks self-contained, hook-first moments with titles, descriptions and hashtags. Without Claude, Clipshift picks the loudest, most speech-dense stretches instead.
3. **Review and tweak.** Trim start/end against the source player, drag the 9:16 frame left/right, choose *Fill* (crop) or *Fit* (blurred background), toggle burned-in captions, and edit the text.
4. **Render and upload.** Each clip is rendered as a 1080×1920 H.264 MP4 with word-by-word captions and uploaded through the official YouTube Data API: private, unlisted, public or scheduled.

> Only clip videos you own or have permission to reuse. Downloading from YouTube is subject to YouTube's Terms of Service.

## Requirements

- Python 3.10+
- [FFmpeg](https://ffmpeg.org/download.html) on your `PATH` (`brew install ffmpeg`, `sudo apt install ffmpeg`, `winget install ffmpeg`)
- For uploading: a Google account with a YouTube channel and a (free) Google Cloud project (setup below)
- Optional: Anthropic API access for AI clip picking
- Optional: `faster-whisper` to transcribe videos that have no captions

## Install and run

```bash
git clone <this repo> && cd Clipshift
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .                                       # or: pip install -r requirements.txt
clipshift                                              # or: python -m clipshift
```

Open **http://localhost:8000**. Projects, rendered clips and your YouTube sign-in are stored in `./data/`.

## Connect YouTube (one-time, ~5 minutes)

Uploads use Google's YouTube Data API v3, which needs an OAuth client from your own Google Cloud project:

1. Create a project at [console.cloud.google.com](https://console.cloud.google.com/projectcreate).
2. Enable the **[YouTube Data API v3](https://console.cloud.google.com/apis/library/youtube.googleapis.com)**.
3. Open **Google Auth Platform**. Under *Branding* and *Audience*, configure the consent screen as **External** and add your own Google account under **Test users**.
4. Under **Clients**, create an OAuth client of type **Desktop app** and download the JSON.
5. In Clipshift click **Connect YouTube**, upload that JSON, and approve access in the Google window.

(You can also save the file as `data/client_secret.json` yourself. If you use a *Web application* client instead of *Desktop app*, add `http://localhost:8000/` as an authorized redirect URI.)

Things to know about the YouTube API:

- **No separate Shorts API.** YouTube publishes a vertical video of up to 3 minutes as a Short automatically. Clipshift renders 9:16 and adds `#Shorts` to the title.
- **Unverified projects.** Videos uploaded through a Cloud project that hasn't passed Google's API audit may be locked to *private*. For your own channel that's usually fine: open YouTube Studio and publish them by hand, or [request an audit](https://support.google.com/youtube/contact/yt_api_form).
- **Quota.** The default daily quota covers only a handful of uploads per day (each upload costs far more quota units than a read). It resets at midnight Pacific time.
- **Scheduling.** Set *Schedule* on a clip to publish later. Scheduled videos are uploaded as private and go public at that time.

## AI clip picking with Claude (optional)

Clipshift asks Claude (`claude-opus-5-5` by default) to read the timestamped transcript and return the best moments as structured JSON. Provide credentials one of two ways:

- **Sign in** with the Anthropic CLI: `ant auth login` (install with `brew install anthropics/tap/ant` on macOS; for other platforms see the [CLI quickstart](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)), or
- **API key:** put `ANTHROPIC_API_KEY=...` in a `.env` file next to where you run Clipshift (see `.env.example`).

AI picking needs a transcript. If Claude isn't configured, or a request fails, Clipshift falls back to audio analysis and shows a note in the project. Requests opt in to server-side model fallback (`fallbacks: "default"`), so if the model declines a transcript, the API retries on a recommended fallback model.

## Transcripts and captions

Captions (for both AI picking and burned-in subtitles) come from, in order:

1. The YouTube video's own subtitles, then YouTube's automatic captions (fetched by yt-dlp)
2. A `.srt` / `.vtt` file you upload next to a video file
3. Local transcription with [faster-whisper](https://github.com/SYSTRAN/faster-whisper), if installed: `pip install -e ".[whisper]"`

## Configuration

Set these in the environment or in a `.env` file:

| Variable | Default | Purpose |
|---|---|---|
| `CLIPSHIFT_DATA_DIR` | `./data` | Where projects, clips and tokens are stored |
| `CLIPSHIFT_PORT` / `CLIPSHIFT_HOST` | `8000` / `127.0.0.1` | Server address |
| `CLIPSHIFT_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Host names the server answers to (add your LAN IP if you expose it) |
| `CLIPSHIFT_COOKIES_FROM_BROWSER` | — | e.g. `chrome`, `firefox`: lets yt-dlp use your browser's YouTube login when YouTube asks "confirm you're not a bot" |
| `CLIPSHIFT_COOKIES_FILE` | — | Path to a Netscape cookies.txt, alternative to the above |
| `CLIPSHIFT_MAX_HEIGHT` | `1080` | Maximum download resolution |
| `CLIPSHIFT_CLAUDE_MODEL` | `claude-opus-5-5` | Model used for clip picking |
| `CLIPSHIFT_CLAUDE_EFFORT` | `high` | `low` / `medium` / `high` / `xhigh` / `max` |
| `CLIPSHIFT_WHISPER_MODEL` | `small` | faster-whisper model size |
| `CLIPSHIFT_X264_PRESET` | `veryfast` | Encoder speed/quality trade-off |
| `CLIPSHIFT_CAPTION_FONT` | `Arial` | Font for burned-in captions |
| `CLIPSHIFT_CLIENT_SECRETS` | `data/client_secret.json` | Google OAuth client file |

## Troubleshooting

- **"Sign in to confirm you're not a bot"**: set `CLIPSHIFT_COOKIES_FROM_BROWSER=chrome` (or your browser) and retry.
- **Download errors after a YouTube change**: `pip install -U yt-dlp`.
- **No captions on clips**: the video had no captions. Upload an `.srt`, or install faster-whisper and click *Retry*.
- **`quotaExceeded`**: wait for the daily quota reset or request more quota in Google Cloud.

## Security

Clipshift has no login. It listens on `127.0.0.1` only and rejects requests for other host names, and its API requires a custom header so other websites can't trigger actions. Your Google token is stored in `data/youtube_token.json`. Keep `data/` private and don't expose the server to the internet.

## How it works

```
clipshift/
  server.py      FastAPI app: JSON API, media streaming, OAuth callback
  jobs.py        background workers: download → transcript → highlights, render, upload
  downloader.py  yt-dlp download + caption fetching
  transcript.py  json3 / WebVTT / SRT parsing, optional faster-whisper
  highlights.py  Claude clip picking + audio-energy fallback
  render.py      ffmpeg 9:16 crop / blur layouts + ASS word-highlight captions
  youtube.py     OAuth (PKCE) + resumable uploads with retries
  store.py       JSON project store
  static/        single-page UI (plain HTML/CSS/JS)
```

## Development

```bash
pip install -e ".[dev]"
pytest
```

The tests generate synthetic videos with FFmpeg, render real clips, and mock the YouTube and Anthropic APIs.
