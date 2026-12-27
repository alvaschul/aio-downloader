# AIO Downloader

All-in-one video downloader powered by yt-dlp — YouTube, TikTok and 1,000+ other sites — with optional aria2 acceleration and a small web UI. Downloads are pushed to Google Drive when finished.

## Features
- **Cross-Platform**: Runs on Termux (Android) and Linux with the same codebase — platform differences live in one small layer (`aio_platform.py` + the shell scripts)
- **Extensible Extractor System**: Plugin-based architecture for site-specific extraction
- **Multi-Site Support**: Built-in extractors for YouTube, Instagram, TikTok, Twitch, Twitter/X, Streamrizz, Kpopping, Pinterest and fallback for 1000+ other sites
- **Photo Gallery Support**: Downloads image galleries (kpopping albums, Pinterest image pins), not just video
- **Format Presets**: `best`, `1080p`, `720p`, `480p`, `audio` (MP3) in the CLI and web UI — raw yt-dlp format selectors still work too
- **Robust Downloads**: Resume (`--continue`), retries and parallel fragments on every yt-dlp download; optional aria2 acceleration
- **Google Drive Auto-Upload**: Finished downloads are pushed to a Drive folder (images AND videos, multi-file batches) with post-upload size verification; local copies are deleted only after a confirmed upload. **Which account and which folder is a per-machine setting** (web UI, API, or CLI) — each install signs in with its own Google account; no credentials ship with the repo
- **CLI wrapper (vidget)**: Command-line interface for quick downloads
- **Flask web UI**: Enqueue downloads and upload cookies.txt via browser
- **aria2 RPC integration**: Optional aria2 acceleration using aria2p
- **Cookie Support**: Per-site authentication for protected content, plus a configured default cookies file (see below)
- **Smart Format Selection**: Site-specific format defaults and auto-selection
- **Live Stream Support**: Download live streams from supported platforms
- **Playlist Support**: Batch download playlists with an item cap (`--playlist-cap N`); one bad item doesn't kill the batch, and a download archive makes re-runs skip completed items
- **Parallel Downloads**: A worker pool runs several downloads at once (`max_parallel` setting, default 2, up to 4); cancelling one job kills only that job's process — the others keep going
- **Per-Site Quality Rules**: Set a default format per site in settings (e.g. YouTube → `720p`, TikTok → `best`); it applies whenever you don't pick a format for a download
- **Site Detection**: Automatic extractor detection with `/api/detect` endpoint
- **Extractor API**: Query `/api/extractors` to see all supported sites
- **Already-Downloaded Memory**: Every confirmed Drive upload is recorded in a local ledger (`download-ledger.sqlite3` in the state dir). Re-grabbing a share/playlist/URL skips files already in Drive ("N skipped — already in Drive"); picker rows are marked **IN DRIVE**; a Force switch re-downloads anyway. Historical jobs are backfilled on startup
- **Share + Playlist Pickers**: Detect on a cinestreamxzsh share link or a YouTube playlist lists folders/videos with thumbnails — check exactly what to download. Catalog shares can build a background filename index (gentle, resumable) for search across all folders
- **Installable PWA + Share Target**: Add AIO to the home screen; Android Share → AIO Downloader pre-fills the link from TikTok/Instagram/Chrome
- **Job-Done Notifications**: Browser notifications (while the app is open/backgrounded) and an optional webhook URL that receives a JSON POST on finish/failure
- **Queue Controls**: Pause/resume (queued or running), reorder queued jobs, bulk-retry failed, clear completed
- **Drive Folder Picker**: Choose the destination folder per download from your Drive's folder list (or create one); the pick is remembered as the default

## Platforms

| | Termux (Android) | Linux (Debian/Ubuntu) |
|---|---|---|
| Package manager | `pkg` | `apt` (via sudo when needed) |
| System packages | python, ffmpeg, aria2, git, clang, make | python3 + venv, ffmpeg, aria2, git, nodejs |
| Python deps | system pip | virtualenv at `.venv/` in the tools dir |
| Download dir (aria2) | `~/storage/shared/Download` (after `termux-setup-storage`) | `~/Downloads` if it exists, else `<tools dir>/downloads` |
| Tools dir | `~/aio-downloader` | the checkout directory (any location) |

Both platforms honor the same overrides: `AIO_DOWNLOADER_DIR` (tools dir) and `VIDEO_OUTPUT_DIR` (download/output dir).

## Quick Install

The easiest way to install is using git clone (same on Termux and Linux — the installer detects the platform):

```bash
# Clone the repository
git clone https://github.com/alvaschul/aio-downloader.git ~/aio-downloader
cd ~/aio-downloader

# Run the installer (handles all setup)
bash installer.sh
```

The installer will:
- ✅ Detect the platform (Termux vs Linux) and use the right package manager
- ✅ Install system dependencies (see the platform matrix above)
- ✅ Install Python requirements (Flask, yt-dlp, aria2p) — into a `.venv` on Linux
- ✅ Make scripts executable
- ✅ Add tools directory to PATH

**Termux only:** run `termux-setup-storage` once afterwards so downloads can land in the shared Download folder.

**Linux notes:**
- The installer uses `sudo` for apt only when a package is actually missing, and never for pip (everything Python goes into the checkout's `.venv`, which `vidget` picks up automatically).
- On a headless server, run everything from the checkout: `bash ~/aio-downloader/run.sh start` — state (jobs, cookies, downloads) stays inside the checkout unless you set `AIO_DOWNLOADER_DIR` / `VIDEO_OUTPUT_DIR`.
- Google Drive upload is optional and needs extra Python packages: `.venv/bin/pip install google-api-python-client google-auth-oauthlib` (see the Drive section below).

## Alternative Manual Install

If you prefer manual setup:

1. Download all files to `~/aio-downloader`
2. Make scripts executable:
   ```bash
   chmod +x ~/aio-downloader/{installer.sh,vidget,video_server.py,start_aria2.sh}
   ```
3. Run the installer:
   ```bash
   bash ~/aio-downloader/installer.sh
   ```

## One-Line Install

Copy and paste this single command to install everything:

```bash
git clone https://github.com/alvaschul/aio-downloader.git ~/aio-downloader && cd ~/aio-downloader && bash installer.sh
```

# After installation, verify everything works:

```bash
# Termux only: allow storage access (one-time)
termux-setup-storage

# Check installed extractors
python3 video_server.py --list-extractors

# Start everything with one command
bash ~/aio-downloader/run.sh start
```

(On Linux, use `.venv/bin/python video_server.py --list-extractors` if you run it directly — or just use `vidget`, which finds the venv itself.)

Then open http://localhost:9090 in your browser!

## Run with Docker (Linux servers)

For an always-on downloader on a Linux server, use the bundled image:

```bash
git clone https://github.com/alvaschul/aio-downloader.git
cd aio-downloader
docker compose up -d --build
```

Then open `http://<server>:9090`. The image is `python:3.12-slim` + ffmpeg, aria2 and nodejs (node powers yt-dlp's `--js-runtimes` bot-wall fix), with the app and its Python deps in a venv; the server runs on port **9090**.

**State and credentials live in the volume, never in the image.** `docker-compose.yml` mounts the named volume `aio-data` at `/data`, and *everything* per-machine — `settings.json`, Drive account tokens (`gdrive-accounts/`, `.runtime/`), cookies, `jobs.json`, and the downloads themselves — is written there. A `.dockerignore` guarantees those paths can never enter the build context, so the image contains **zero credentials** and rebuilding/upgrading it (`docker compose up -d --build` again) never touches your tokens. Add your Drive account from inside the running deployment, e.g.:

```bash
docker compose exec aio-downloader python gdrive_upload.py add-account work
```

(One-time OAuth on a headless server: forward the loopback port first — `ssh -N -L 8765:127.0.0.1:8765 user@server` — see *Adding a Drive account* below.)

Optional host-env passthrough is wired in the compose file: `AIO_MAX_PARALLEL`, `GDRIVE_FOLDER_ID`, `GDRIVE_RESUMABLE`. To keep downloads on the host instead of in the volume, uncomment the `./downloads:/data/downloads` bind mount.

## Usage

### Start aria2 (RPC) - Optional
```bash
~/aio-downloader/start_aria2.sh
```

### Web UI
Start the web server with one command:
```bash
bash ~/aio-downloader/run.sh start
```
Open http://localhost:9090 on the device or http://<device-ip>:9090 from a machine on the same network.

**Quick stop/restart:**
```bash
bash ~/aio-downloader/run.sh stop
bash ~/aio-downloader/run.sh restart
```

**Web UI Features:**
- 🎬 Real-time site detection when pasting URLs
- 📋 Live download queue with status tracking
- 🌐 Full list of supported extractors with capabilities
- 📥 Drag-and-drop cookies file upload
- 🔄 Automatic job refresh every 2 seconds
- ♻️ Retry failed downloads

### CLI Usage

**List all available extractors:**
```bash
python3 video_server.py --list-extractors
```

**Detect extractor for a URL:**
```bash
python3 video_server.py --detect "https://youtube.com/watch?v=..."
```

**Download a URL:**
```bash
vidget download "https://example.com/video"
```

**Download with a format preset:**
```bash
vidget download "https://youtube.com/watch?v=..." --format 720p
vidget download "https://youtube.com/watch?v=..." --format audio   # MP3 audio only
```
Presets: `best`, `1080p`, `720p`, `480p`, `audio`. Anything else is passed to yt-dlp as a raw format selector:
```bash
vidget download "https://youtube.com/watch?v=..." --format "bestvideo+bestaudio/best"
```

**Download a playlist (first 10 items, resilient to bad items):**
```bash
vidget download "https://youtube.com/playlist?list=..." --playlist-cap 10
```
With a cap set, a failing item no longer aborts the batch, and completed items are recorded in `download-archive.txt` in the tools dir — re-running the same command skips them. The web UI has the same option ("Playlist Limit") and shows "Item X of Y" progress on the job card.

**Use aria2 RPC for faster downloads:**
```bash
vidget download "https://example.com/video" --use-aria2
```

**Provide cookies for authenticated sites:**
```bash
vidget download "https://instagram.com/p/..." --cookies /path/to/cookies.txt
```

**Default cookies (no flag needed):** put a cookies.txt at `<tools dir>/cookies/cookies.txt`, or point `AIO_COOKIES_FILE=/path/to/cookies.txt` at one — every download then uses it unless a per-job file is given. This is also the fix for YouTube's "Sign in to confirm you're not a bot" wall: export cookies from a logged-in browser session, and make sure `node` is installed — when node is present the engine automatically passes `--js-runtimes node` to yt-dlp (the combination verified to clear the wall).

**Get job status:**
```bash
vidget status <JOB_ID>
```

## Supported Sites

### Built-in Extractors (Optimized)
- **YouTube** - Videos, playlists, shorts, live streams
- **Instagram** - Photo posts, carousels (all items, mixed photo/video), reels and videos via embed/page/GraphQL routes, saved as `<author>_<code>/01.jpg|mp4`; gated/private posts need a cookies.txt containing the `sessionid` cookie
- **TikTok** - Individual videos
- **Twitch** - Streams and VODs
- **Twitter/X** - Tweets with video
- **Streamrizz** - Embed-host videos via custom HLS resolver
- **Vidovr** - vidovr.com `/d/<id>` and `/e/<id>` embed-host resolver
- **Jwplyr** - jwplyr.com `/d/<id>` and `/e/<id>` embed-host resolver
- **Detikwatch** - detik.watch `/d/<id>` and `/e/<id>` embed-host resolver
- **Jvplayer** - jvplayer.org `/d/<id>` and `/e/<id>` embed-host resolver
- **Aceimg** - aceimg.com file shares (CDN direct files on cdn/cdn2.aceimg.com and `upload/?f=` viewer links; images and videos)
- **Kpopping** - Full-resolution K-pop photo albums (scrapes the site's Next.js data payload, preserves gallery order)
- **Pinterest** - Image pins and pin.it shortlinks (full-res `/originals/`; yt-dlp alone fails on image pins with "No video formats found"). Video pins fall back to yt-dlp

### Generic Fallback (1000+ sites via yt-dlp)
Including: Vimeo, Facebook, Dailymotion, Reddit, Bilibili, Niconico, Spotify, SoundCloud, and many more...

## Parallel Downloads & Per-Site Quality Rules

Both live in the same local `settings.json` as the Drive settings, and both are editable in the web UI's **Drive Settings** card (account, folder, parallel count, and site rules are saved together), via `GET`/`POST /api/settings`, or by editing `settings.json` directly.

### Parallel downloads

Downloads run on a small worker pool instead of one at a time:

```json
{"max_parallel": 2}
```

- `max_parallel` is clamped to **1–4** (default **2**). `$AIO_MAX_PARALLEL` overrides the setting.
- Raising the value takes effect immediately; lowering it takes effect as running jobs finish (no download is ever interrupted by a settings change).
- Cancellation stays strictly per job: each job's yt-dlp process is tracked by job id, so cancelling one download terminates only its own process — parallel jobs continue untouched. A playlist still counts as one job.
- The post-download Drive upload phase is serialized across jobs, and each output file is claimed by exactly one job, so parallel jobs sharing an output folder can't upload (or delete) each other's files.

### Per-site quality rules

`site_rules` maps a hostname to a format — a preset name (`best`, `1080p`, `720p`, `480p`, `audio`) or a raw yt-dlp format selector:

```json
{"site_rules": {"youtube.com": "720p", "youtu.be": "720p", "tiktok.com": "best"}}
```

- Matching is by host suffix on DNS labels: a `tiktok.com` rule covers `www.tiktok.com` and `vt.tiktok.com` (but not `nottiktok.com`); the longest matching rule wins. Keys are normalized — pasting a full URL or `www.` prefix works.
- Resolution order for every job (web UI, API, and CLI all share it): **a format you picked for that download** → **the site rule** → **the default (`best`)**. In the web UI, the Format dropdown's *Auto* option means "no explicit pick", so rules apply.
- Each job records why its format was chosen — `format_label`, e.g. `720p (site rule: youtube.com)`, `1080p (explicit)`, `best (default)` — shown on the job card and in `/api/jobs`.
- Saving rules through the API validates values: a preset name or a value that clearly looks like a raw selector is accepted; anything else (e.g. the typo `720`) is rejected with `400`.

## Google Drive Auto-Upload

**Your Drive token never leaves your machine and is never committed.** A fresh clone contains zero accounts and zero credentials — every install signs in with its *own* Google account, locally, and the token is stored only in the state/tools dir (covered by `.gitignore`: `.runtime/`, `gdrive-accounts/`, `settings.json`).

### Which account, which folder — Drive settings

Uploads resolve their destination from local settings (`settings.json` in the tools/state dir — the checkout by default, or `$AIO_DOWNLOADER_DIR`):

- **Account**: named token files in `gdrive-accounts/<name>.json` in the state dir. If exactly one account exists on the machine it is used automatically; with several, pick the active one. A token that already exists on the machine at the historical path (`.runtime/google_token.json`, or `$GOOGLE_TOKEN_PATH`) is offered as the account named `local` — it is just another local account, not a shipped default.
- **Folder**: the settings value is either a folder **name** (found in the active account's Drive, or created if missing) or a folder **ID** (validated against Drive before use — a bad ID is a clear error, not a silent upload elsewhere).

Change them in the web UI (**Drive Settings** card: account dropdown + default folder + Save), via the API (`GET`/`POST /api/settings`), or from the CLI:

```bash
vidget drive accounts                 # list accounts on this machine (* = active)
vidget drive add-account work         # sign in and save a new account (see below)
vidget drive set-account work         # choose the active account
vidget drive set-folder "AIO Downloads"   # default folder by name…
vidget drive set-folder 1AbC…xyz          # …or by folder ID
vidget drive settings                 # show effective settings
vidget drive upload --folder "Trips" --account work video.mp4   # one-off overrides
```

Per-download overrides win over settings: the web UI's "Drive Folder" field, the `gdrive_folder` field of `POST /api/download`, or `vidget download <url> --folder <name-or-id>`. Job cards show the effective destination (`☁️ Drive: account → folder`).

### Adding a Drive account (one-time, per machine)

1. Create a Google OAuth **Desktop-app** client in your own Google Cloud project and place its downloaded client-secret JSON at `.runtime/client_secret.json` in the state dir (mode 600), or point `GDRIVE_CLIENT_SECRET` at a private path.
2. Run `vidget drive add-account <name>` (or `python3 gdrive_upload.py add-account <name>`). It runs the standard Google consent flow on loopback port `8765` — on a headless host, forward it first: `ssh -N -L 8765:127.0.0.1:8765 user@host`, then open the printed URL in your browser and approve.
3. The token is saved to `gdrive-accounts/<name>.json` (mode 600) on that machine only. Pick it as active with `vidget drive set-account <name>` or in the web UI.

Manual alternative: if you already have an authorized-user token JSON from this same OAuth flow, copy it to `gdrive-accounts/<name>.json` yourself — it will show up in the account list.

### Environment variables (still honored)

```bash
GDRIVE_FOLDER_ID=your_drive_folder_id   # fallback destination (an ID) when no settings folder is set
GOOGLE_TOKEN_PATH=/path/to/oauth_token.json   # location of the "local" account token; default: .runtime/google_token.json under the tools dir
GDRIVE_CLIENT_SECRET=/path/to/client_secret.json  # default: .runtime/client_secret.json under the tools dir
GDRIVE_OAUTH_PORT=8765                         # loopback OAuth callback port for SSH forwarding
GDRIVE_MAX_FILE_SIZE_MB=5120                   # default: 5 GiB safety limit
GDRIVE_DELETE_LOCAL=false                      # retain local downloads unless explicitly enabled
GDRIVE_RESUMABLE=false                         # "1" = chunked resumable uploads (default off: simple uploads; resumable was seen to hang on one VPS — enable on hosts where it behaves)
```

Every upload is verified: after uploading, the size Drive reports is compared with the local file, and a mismatch is reported as an error (the local file is kept). The name-based idempotency check also compares sizes — a same-name Drive file with a different size is treated as a collision and reported, not silently linked.

After the one-time authorization, each successful download uploads automatically when a destination folder is configured (settings or `GDRIVE_FOLDER_ID`). Upload failures never delete local files. Files are limited to 5 GiB by default, matching Drive's simple-upload limit; lower the limit with `GDRIVE_MAX_FILE_SIZE_MB` if desired.

Every successful job is automatically uploaded to the configured Drive folder:

- **Videos and images** both upload — multi-file jobs (photo albums) upload every file oldest-first so gallery order is preserved
- The job record stores the result: single file → `gdrive: {id, name, link}`; batch → `gdrive: {count, link, items[]}`
- The local copy is deleted **only after a confirmed upload** (Drive becomes the persistent store). Failed uploads never delete anything and are surfaced as `gdrive_error` on the job

## Architecture

### Extractor Plugin System

The refactored engine uses an extensible extractor architecture:

```
aio_platform.py       - Termux/Linux detection + tools-dir resolution
drive_settings.py     - Local Drive settings: accounts + default folder (state dir only)
video_server.py       - Flask server, job queue, CLI (vidget target)
gdrive_upload.py      - Google Drive upload (verified, idempotent, account/folder aware)
extractors/
  __init__.py         - Package exports
  base.py             - BaseExtractor abstract class
  registry.py         - ExtractorRegistry for dynamic loading
  sites/
    __init__.py       - Auto-registers all built-in extractors
    youtube.py        - YouTube-specific extractor
    instagram.py      - Instagram-specific extractor
    tiktok.py         - TikTok-specific extractor
    twitch.py         - Twitch-specific extractor
    twitter.py        - Twitter/X-specific extractor
    streamrizz.py     - Streamrizz embed-host resolver (HLS)
    playmogo.py       - Playmogo/DoodStream (detects + reports unsupported)
    kpopping.py       - Kpopping photo-album extractor (RSC payload -> R2 images)
    pinterest_dl.py   - Pinterest image/video pin extractor
    generic.py        - Fallback for all other sites
```

### API Endpoints

#### GET `/api/extractors`
List all available extractors and supported domains.

**Response:**
```json
{
  "total_extractors": 10,
  "total_domains": 26,
  "extractors": {
    "youtube": {
      "name": "youtube",
      "domains": ["youtube.com", "youtu.be"],
      "requires_auth": false,
      "supports_playlists": true,
      "supports_live": true,
      "description": "YouTube video and playlist extractor"
    }
  },
  "supported_domains": ["instagram.com", "tiktok.com"]
}
```

#### POST `/api/detect`
Detect which extractor will handle a given URL.

**Request:**
```json
{"url": "https://youtube.com/watch?v=..."}
```

**Response:**
```json
{
  "extractor": "youtube",
  "requires_auth": false,
  "supports_playlists": true,
  "supports_live": true,
  "description": "YouTube video and playlist extractor",
  "default_format": "bestvideo+bestaudio/best"
}
```

#### POST `/api/download`
Enqueue a video download.

**Request (Form data):**
```
url: https://example.com/video
format: best            # preset (best|1080p|720p|480p|audio) or raw yt-dlp selector; omit/empty = site rule or default
playlist_cap: 10        # optional: max playlist items
gdrive_folder: Trips    # optional: Drive folder name or ID, overrides Drive settings
use_aria2: false
cookies_file: (optional file)
```

**Response:**
```json
{"job_id": "abc-123-def"}
```

#### GET `/api/settings`
Show this machine's Drive settings: the saved `drive_account` / `drive_folder`, the effective account, and the accounts present on disk (`name`, `email` when known, `active`). Token contents are never returned.

#### POST `/api/settings`
Update local settings (JSON or form): `drive_account` (must be an account present on this machine, or empty for auto), `drive_folder` (folder name or ID), `max_parallel` (worker-pool size, clamped 1–4), and/or `site_rules` (object mapping hostnames to presets or raw selectors). Invalid values return `400`.

#### GET `/api/jobs`
List all download jobs.

#### GET `/api/status/<job_id>`
Get status of a specific job.

#### POST `/api/retry/<job_id>`
Retry a failed download.

## Adding a New Site Extractor

1. Create a new file in `extractors/sites/mysite.py`:

```python
from extractors.base import BaseExtractor, ExtractorInfo

class MySiteExtractor(BaseExtractor):
    info = ExtractorInfo(
        name="mysite",
        domains=["mysite.com", "www.mysite.com"],
        requires_auth=False,
        supports_playlists=True,
        supports_live=False,
        description="Extractor for mysite"
    )
    
    def can_extract(self, url: str) -> bool:
        """Check if URL matches this site."""
        return self.validate_url(url)
    
    def extract_info(self, url: str, cookies_path=None, **kwargs):
        """Extract video info and return normalized data."""
        try:
            import yt_dlp
            ydl_opts = {
                "skip_download": True,
                "quiet": True,
                "no_warnings": True,
            }
            if cookies_path:
                ydl_opts["cookiefile"] = cookies_path
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
            
            return {
                "title": info.get("title", "Video"),
                "formats": self._normalize_formats(info.get("formats", [])),
            }
        except Exception as e:
            return {"error": str(e), "formats": []}
    
    def _normalize_formats(self, formats: list) -> list:
        """Normalize format info for consistency."""
        return [
            {
                "format_id": fmt.get("format_id", ""),
                "ext": fmt.get("ext", "mp4"),
                "height": fmt.get("height"),
            }
            for fmt in formats
        ]
    
    def get_default_format(self) -> str:
        """Return site-specific default format."""
        return "best"
```

2. Register it in `extractors/sites/__init__.py`:

```python
from .mysite import MySiteExtractor

ExtractorRegistry.register("mysite", MySiteExtractor)
```

3. Done! The extractor will be auto-loaded and automatically used for URLs matching `mysite.com`.

## How It Works

1. **URL Detection**: When a URL is submitted (web UI or CLI), `ExtractorRegistry.find_extractor()` determines the appropriate handler
2. **Site-Specific Extraction**: The selected extractor retrieves format info, metadata, and direct URLs
3. **Download Processing**: Extracted info is passed to yt-dlp or aria2 for actual download
4. **Job Tracking**: All downloads are queued and tracked with persistent storage (`jobs.json`)
5. **Real-time Updates**: Web UI polls `/api/jobs` every 2 seconds for live status

## Troubleshooting

### "No suitable extractor found"
The URL's site may not be supported. Try checking if yt-dlp supports it:
```bash
yt-dlp --dump-json "https://..." | head -50
```

### Instagram/Private content downloads fail
Age-restricted, private or region-gated posts need valid cookies exported from a logged-in browser — the file must contain the `sessionid` cookie for instagram.com:
```bash
vidget download "https://instagram.com/..." --cookies ~/.cookies.txt
```

### aria2 connection fails
Ensure aria2 is running with RPC enabled:
```bash
~/aio-downloader/start_aria2.sh
```

### Extractor detection not working
Check that the extractor system loaded:
```bash
python3 video_server.py --list-extractors
```

If no extractors show, verify the `extractors/` directory exists and contains the modules.

## Notes
- Some streams (DRM/protected) cannot be downloaded
- Live streams may require specific handling depending on the platform
- Private content usually requires cookies from an authenticated session
- aria2c must be running with RPC enabled for aria2 acceleration
- The web UI automatically refreshes jobs every 2 seconds

## Performance Tips

1. **Use aria2 acceleration** for large files (enable `--use-aria2`)
2. **Use cached cookies** instead of uploading each time
3. **Batch downloads** using playlists where supported
4. **Run on device** for best speeds (local network downloads to phone storage)

## License
MIT
