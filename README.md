# termux-video-tools

Lightweight Termux toolset to download videos from many websites using yt-dlp, with optional aria2 acceleration and a small web UI.

## Features
- **Extensible Extractor System**: Plugin-based architecture for site-specific extraction
- **Multi-Site Support**: Built-in extractors for YouTube, Instagram, TikTok, Twitch, Twitter/X, Streamrizz, Kpopping, Pinterest and fallback for 1000+ other sites
- **Photo Gallery Support**: Downloads image galleries (kpopping albums, Pinterest image pins), not just video
- **Google Drive Auto-Upload**: Finished downloads are pushed to a Drive folder (images AND videos, multi-file batches); local copies are deleted only after a confirmed upload
- **CLI wrapper (vidget)**: Command-line interface for quick downloads
- **Flask web UI**: Enqueue downloads and upload cookies.txt via browser
- **aria2 RPC integration**: Optional aria2 acceleration using aria2p
- **Cookie Support**: Per-site authentication for protected content
- **Smart Format Selection**: Site-specific format defaults and auto-selection
- **Live Stream Support**: Download live streams from supported platforms
- **Playlist Support**: Batch download playlists where supported
- **Site Detection**: Automatic extractor detection with `/api/detect` endpoint
- **Extractor API**: Query `/api/extractors` to see all supported sites

## Prerequisites
- Termux on Android
- Termux storage permission: run `termux-setup-storage` once

## Quick Install

The easiest way to install is using git clone:

```bash
# Clone the repository
git clone https://github.com/alvaschul/termux-video-tools.git ~/termux-video-tools
cd ~/termux-video-tools

# Run the installer (handles all setup)
bash installer.sh
```

The installer will:
- ✅ Update system packages
- ✅ Install dependencies (python, ffmpeg, aria2, git, build tools)
- ✅ Install Python requirements (Flask, yt-dlp, aria2p)
- ✅ Make scripts executable
- ✅ Add tools directory to PATH

## Alternative Manual Install

If you prefer manual setup:

1. Download all files to `~/termux-video-tools`
2. Make scripts executable:
   ```bash
   chmod +x ~/termux-video-tools/{installer.sh,vidget,video_server.py,start_aria2.sh}
   ```
3. Run the installer:
   ```bash
   bash ~/termux-video-tools/installer.sh
   ```

## One-Line Install

Copy and paste this single command to install everything:

```bash
git clone https://github.com/alvaschul/termux-video-tools.git ~/termux-video-tools && cd ~/termux-video-tools && bash installer.sh
```

# After installation, verify everything works:

```bash
# Allow storage access (one-time)
termux-setup-storage

# Check installed extractors
python3 video_server.py --list-extractors

# Start everything with one command
bash ~/termux-video-tools/run.sh start
```

Then open http://localhost:9090 in your browser!

## Usage

### Start aria2 (RPC) - Optional
```bash
~/termux-video-tools/start_aria2.sh
```

### Web UI
Start the web server with one command:
```bash
bash ~/termux-video-tools/run.sh start
```
Open http://localhost:9090 on the device or http://<device-ip>:9090 from a machine on the same network.

**Quick stop/restart:**
```bash
bash ~/termux-video-tools/run.sh stop
bash ~/termux-video-tools/run.sh restart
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

**Download with specific format:**
```bash
vidget download "https://youtube.com/watch?v=..." --format "bestvideo+bestaudio/best"
```

**Use aria2 RPC for faster downloads:**
```bash
vidget download "https://example.com/video" --use-aria2
```

**Provide cookies for authenticated sites:**
```bash
vidget download "https://instagram.com/p/..." --cookies /path/to/cookies.txt
```

**Get job status:**
```bash
vidget status <JOB_ID>
```

## Supported Sites

### Built-in Extractors (Optimized)
- **YouTube** - Videos, playlists, shorts, live streams
- **Instagram** - Videos, reels, posts (requires cookies)
- **TikTok** - Individual videos
- **Twitch** - Streams and VODs
- **Twitter/X** - Tweets with video
- **Streamrizz** - Embed-host videos via custom HLS resolver
- **Vidovr** - vidovr.com `/d/<id>` embed-host resolver
- **Jwplyr** - jwplyr.com `/d/<id>` embed-host resolver
- **Kpopping** - Full-resolution K-pop photo albums (scrapes the site's Next.js data payload, preserves gallery order)
- **Pinterest** - Image pins and pin.it shortlinks (full-res `/originals/`; yt-dlp alone fails on image pins with "No video formats found"). Video pins fall back to yt-dlp

### Generic Fallback (1000+ sites via yt-dlp)
Including: Vimeo, Facebook, Dailymotion, Reddit, Bilibili, Niconico, Spotify, SoundCloud, and many more...

## Google Drive Auto-Upload

Configure via environment variables (nothing private lives in the repo):

```bash
GDRIVE_FOLDER_ID=your_drive_folder_id   # destination folder (empty = auto-upload off)
GOOGLE_TOKEN_PATH=/path/to/oauth_token.json   # default: .runtime/google_token.json under the tools dir
GDRIVE_CLIENT_SECRET=/path/to/client_secret.json  # default: .runtime/client_secret.json under the tools dir
GDRIVE_OAUTH_PORT=8765                         # loopback OAuth callback port for SSH forwarding
GDRIVE_MAX_FILE_SIZE_MB=5120                   # default: 5 GiB safety limit
GDRIVE_DELETE_LOCAL=false                      # retain local downloads unless explicitly enabled
```

One-time headless OAuth setup:

1. Create a Google OAuth Desktop-app client and place its downloaded client-secret JSON at `.runtime/client_secret.json` (mode 600), or set `GDRIVE_CLIENT_SECRET` to a private path.
2. Set `GDRIVE_FOLDER_ID` to the destination folder ID and export the variables before starting `run_shared.sh`.
3. Forward the callback port from a trusted workstation: `ssh -N -L 8765:127.0.0.1:8765 user@vps`.
4. Trigger the first download. Open the printed Google authorization URL in a browser, approve access, and let the loopback callback complete. The token is then stored at `.runtime/google_token.json` (mode 600).

After that one-time authorization, each successful download uploads automatically when `GDRIVE_FOLDER_ID` is set. Upload failures never delete local files. Files are limited to 5 GiB by default, matching Drive's simple-upload limit; lower the limit with `GDRIVE_MAX_FILE_SIZE_MB` if desired.

Every successful job is automatically uploaded to the configured Drive folder:

- **Videos and images** both upload — multi-file jobs (photo albums) upload every file oldest-first so gallery order is preserved
- The job record stores the result: single file → `gdrive: {id, name, link}`; batch → `gdrive: {count, link, items[]}`
- The local copy is deleted **only after a confirmed upload** (Drive becomes the persistent store). Failed uploads never delete anything and are surfaced as `gdrive_error` on the job

## Architecture

### Extractor Plugin System

The refactored engine uses an extensible extractor architecture:

```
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
format: best
use_aria2: false
cookies_file: (optional file)
```

**Response:**
```json
{"job_id": "abc-123-def"}
```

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
Make sure to provide valid cookies exported from your browser:
```bash
vidget download "https://instagram.com/..." --cookies ~/.cookies.txt
```

### aria2 connection fails
Ensure aria2 is running with RPC enabled:
```bash
~/termux-video-tools/start_aria2.sh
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
