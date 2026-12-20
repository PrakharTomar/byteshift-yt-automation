"""Quick local pre-flight check for Drive queue access and YouTube channel auth."""

from __future__ import annotations

import sys

from googleapiclient.discovery import build
from upload_weekly_batch import get_credentials, list_drive_folder_files, load_local_env, require_env


def main() -> int:
    load_local_env()
    folder_id = require_env("GDRIVE_QUEUE_FOLDER_ID")
    creds = get_credentials()

    drive = build("drive", "v3", credentials=creds)
    files = list_drive_folder_files(drive, folder_id)
    print(f"[OK] Google Drive connected. Found {len(files)} file(s) in ByteShift-Queue:")
    for name in sorted(files):
        print(f"  - {name}")

    youtube = build("youtube", "v3", credentials=creds)
    ch = youtube.channels().list(part="snippet", mine=True).execute()
    items = ch.get("items", [])
    if items:
        title = items[0]["snippet"]["title"]
        print(f"[OK] YouTube authenticated for channel: {title}")
    else:
        print("[WARN] Authenticated, but no YouTube channel found on this Google account.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
