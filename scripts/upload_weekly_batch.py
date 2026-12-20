"""ByteShift Media — Automated Weekly YouTube Shorts Scheduler.

Pulls the latest `manifest.json` and MP4 files from the `ByteShift-Queue`
Google Drive folder and schedules them on YouTube using the Data API v3.

Quota math:
- Each YouTube `videos.insert` call costs 1,600 quota units.
- Default daily quota is 10,000 units.
- Capping at 5 uploads per run (8,000 units) splits a 7-video batch cleanly:
    * Sunday 07:30 IST -> uploads Mon-Fri (5 videos)
    * Monday 07:30 IST -> uploads Sat-Sun (2 videos)
"""

from __future__ import annotations

import io
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/youtube.upload",
]

REPO_ROOT = Path(__file__).resolve().parent.parent
STATE_PATH = REPO_ROOT / "data" / "uploaded_state.json"
TMP_DIR = Path("/tmp/byteshift_batch")
RETRIABLE_STATUS_CODES = {500, 502, 503, 504}
MAX_RETRIES = 5


def load_local_env() -> None:
    """Load key=value pairs from .env if present (for local runs)."""
    env_path = REPO_ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def get_credentials() -> Credentials:
    return Credentials(
        token=None,
        refresh_token=require_env("GOOGLE_REFRESH_TOKEN"),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=require_env("YT_CLIENT_ID"),
        client_secret=require_env("YT_CLIENT_SECRET"),
        scopes=SCOPES,
    )


def load_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"schema_version": 1, "uploaded": {}}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def list_drive_folder_files(drive: Any, folder_id: str) -> dict[str, dict[str, Any]]:
    """Return latest file metadata keyed by filename inside folder_id."""
    files_by_name: dict[str, dict[str, Any]] = {}
    page_token = None
    while True:
        response = (
            drive.files()
            .list(
                q=f"'{folder_id}' in parents and trashed = false",
                orderBy="modifiedTime desc",
                fields="nextPageToken, files(id, name, mimeType, modifiedTime, size)",
                pageSize=100,
                pageToken=page_token,
            )
            .execute()
        )
        for item in response.get("files", []):
            # Because results are sorted newest-first, keep the newest copy of any duplicate filename.
            files_by_name.setdefault(item["name"], item)
        page_token = response.get("nextPageToken")
        if not page_token:
            break
    return files_by_name


def download_drive_file(drive: Any, file_id: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = drive.files().get_media(fileId=file_id)
    with io.FileIO(dest, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = downloader.next_chunk()


def normalize_publish_at(raw_iso: str) -> str:
    """Ensure publishAt is valid RFC3339 UTC and at least 15 minutes in the future."""
    parsed = datetime.fromisoformat(raw_iso.replace("Z", "+00:00")).astimezone(timezone.utc)
    min_future = datetime.now(timezone.utc) + timedelta(minutes=15)
    if parsed < min_future:
        print(
            f"  [warn] Requested publish_at_utc ({raw_iso}) is in the past; "
            f"shifting to {min_future.strftime('%Y-%m-%dT%H:%M:%SZ')}."
        )
        parsed = min_future
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def upload_video_with_retry(youtube: Any, local_path: Path, body: dict[str, Any]) -> dict[str, Any]:
    media = MediaFileUpload(
        str(local_path),
        chunksize=8 * 1024 * 1024,
        resumable=True,
        mimetype="video/mp4",
    )
    request = youtube.videos().insert(
        part="snippet,status",
        body=body,
        media_body=media,
    )

    response = None
    retry = 0
    while response is None:
        try:
            _, response = request.next_chunk()
        except HttpError as err:
            if err.resp.status in RETRIABLE_STATUS_CODES and retry < MAX_RETRIES:
                retry += 1
                sleep_s = 2**retry
                print(f"  [retry {retry}/{MAX_RETRIES}] HTTP {err.resp.status}; retrying in {sleep_s}s...")
                time.sleep(sleep_s)
            else:
                raise
    return response


def write_step_summary(rows: list[dict[str, str]], dry_run: bool) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    mode = "DRY RUN" if dry_run else "LIVE"
    lines = [
        f"## ByteShift Weekly YouTube Scheduler ({mode})",
        "",
        "| Day / File | Status | Publish (UTC) | Link |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for r in rows:
        lines.append(f"| `{r['filename']}` | {r['status']} | `{r['publish_at_utc']}` | {r['link']} |")
    lines.append("")
    with open(summary_file, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    load_local_env()

    folder_id = require_env("GDRIVE_QUEUE_FOLDER_ID")
    dry_run = os.environ.get("DRY_RUN", "false").lower() in {"1", "true", "yes"}
    max_uploads = int(os.environ.get("MAX_UPLOADS_PER_RUN", "5"))

    print(f"Starting ByteShift scheduler (dry_run={dry_run}, max_uploads={max_uploads})")

    creds = get_credentials()
    drive = build("drive", "v3", credentials=creds)
    youtube = build("youtube", "v3", credentials=creds)

    drive_files = list_drive_folder_files(drive, folder_id)
    if "manifest.json" not in drive_files:
        print("No manifest.json found in ByteShift-Queue folder. Nothing to schedule.")
        return 0

    TMP_DIR.mkdir(parents=True, exist_ok=True)
    manifest_local = TMP_DIR / "manifest.json"
    download_drive_file(drive, drive_files["manifest.json"]["id"], manifest_local)
    manifest = json.loads(manifest_local.read_text(encoding="utf-8"))

    week_id = manifest.get("week_id", "unknown-week")
    videos = manifest.get("videos", [])
    print(f"Loaded manifest for {week_id} ({len(videos)} videos listed).")

    state = load_state()
    uploaded_map = state.setdefault("uploaded", {})
    uploaded_this_run = 0
    summary_rows: list[dict[str, str]] = []

    for item in videos:
        filename = item["filename"]
        state_key = f"{week_id}:{filename}"

        if state_key in uploaded_map:
            prev = uploaded_map[state_key]
            print(f"[skip] Already uploaded {filename} -> {prev.get('video_id')}")
            summary_rows.append(
                {
                    "filename": filename,
                    "status": "Already scheduled",
                    "publish_at_utc": prev.get("publish_at_utc", "-"),
                    "link": f"https://youtu.be/{prev.get('video_id', '')}",
                }
            )
            continue

        if uploaded_this_run >= max_uploads:
            print(f"[defer] Reached max_uploads={max_uploads}; remaining videos will upload on next run.")
            summary_rows.append(
                {
                    "filename": filename,
                    "status": "Deferred to next run (quota cap)",
                    "publish_at_utc": item.get("publish_at_utc", "-"),
                    "link": "-",
                }
            )
            continue

        if filename not in drive_files:
            print(f"[warn] File missing in Drive folder: {filename}")
            summary_rows.append(
                {
                    "filename": filename,
                    "status": "Missing in Drive",
                    "publish_at_utc": item.get("publish_at_utc", "-"),
                    "link": "-",
                }
            )
            continue

        publish_at_utc = normalize_publish_at(item["publish_at_utc"])
        title = item["title"].strip()[:100]
        description = item["description"].strip()
        tags = [t.strip().lstrip("#") for t in item.get("tags", []) if t.strip()]

        if dry_run:
            print(f"[dry-run] Would upload {filename} | '{title}' | publishAt={publish_at_utc}")
            summary_rows.append(
                {
                    "filename": filename,
                    "status": "Validated (dry run)",
                    "publish_at_utc": publish_at_utc,
                    "link": "-",
                }
            )
            uploaded_this_run += 1
            continue

        local_video = TMP_DIR / filename
        print(f"[download] Fetching {filename} from Google Drive...")
        download_drive_file(drive, drive_files[filename]["id"], local_video)

        body = {
            "snippet": {
                "title": title,
                "description": description,
                "tags": tags,
                "categoryId": str(item.get("category_id", "27")),  # 27 = Education
            },
            "status": {
                "privacyStatus": "private",
                "publishAt": publish_at_utc,
                "selfDeclaredMadeForKids": False,
            },
        }

        print(f"[upload] Scheduling {filename} for {publish_at_utc}...")
        response = upload_video_with_retry(youtube, local_video, body)
        video_id = response["id"]
        print(f"[ok] Scheduled https://youtu.be/{video_id}")

        uploaded_map[state_key] = {
            "video_id": video_id,
            "title": title,
            "publish_at_utc": publish_at_utc,
            "uploaded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
        }
        save_state(state)
        uploaded_this_run += 1

        try:
            local_video.unlink(missing_ok=True)
        except OSError:
            pass

        summary_rows.append(
            {
                "filename": filename,
                "status": "Scheduled",
                "publish_at_utc": publish_at_utc,
                "link": f"https://youtu.be/{video_id}",
            }
        )

    write_step_summary(summary_rows, dry_run)
    print(f"Done. Processed {uploaded_this_run} video(s) this run.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
