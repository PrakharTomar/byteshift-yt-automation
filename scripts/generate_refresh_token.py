"""One-time local OAuth helper for ByteShift Media GitHub Actions.

Includes scopes for:
- Google Drive (read queue + write weekly_analytics.json)
- YouTube Data API (upload & schedule Shorts + read video titles)
- YouTube Analytics API (pull weekly channel & per-video performance)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SECRET_FILE = REPO_ROOT / "client_secret.json"


def main() -> int:
    secret_path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SECRET_FILE
    if not secret_path.exists():
        print(f"Could not find {secret_path}.")
        print("Download your OAuth Desktop Client JSON from Google Cloud Console")
        print("and save it as client_secret.json in the repo root, then re-run.")
        return 1

    flow = InstalledAppFlow.from_client_secrets_file(str(secret_path), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")

    raw = json.loads(secret_path.read_text(encoding="utf-8"))
    cfg = raw.get("installed") or raw.get("web") or {}

    print("\n=== Copy these into GitHub -> Settings -> Secrets -> Actions ===\n")
    print(f"YT_CLIENT_ID           = {cfg.get('client_id', '')}")
    print(f"YT_CLIENT_SECRET       = {cfg.get('client_secret', '')}")
    print(f"GOOGLE_REFRESH_TOKEN   = {creds.refresh_token}")
    print(f"GDRIVE_QUEUE_FOLDER_ID = 11hp0lKAwJ_pbDccGamhNywNXvzTV5e0J")
    print("\n=================================================================\n")

    if not creds.refresh_token:
        print("WARNING: No refresh_token returned. Revoke app access at")
        print("https://myaccount.google.com/permissions and re-run this script.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
