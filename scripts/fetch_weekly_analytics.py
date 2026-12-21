"""ByteShift Media — Automated Weekly YouTube Analytics Sync.

Fetches channel totals (last 7d & 28d) and per-video performance from the
YouTube Analytics API v2 + YouTube Data API v3, then writes/updates
`weekly_analytics.json` directly inside the `ByteShift-Queue` Drive folder
so Gemini's Sunday 6:00 AM IST batch can optimize hooks, pacing, and themes.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]

REPO_ROOT = Path(__file__).resolve().parent.parent
TMP_REPORT = Path("/tmp/weekly_analytics.json")


def load_local_env() -> None:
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


def query_channel_summary(yt_analytics: Any, start_date: str, end_date: str) -> dict[str, Any]:
    metrics = (
        "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
        "likes,comments,shares,subscribersGained,subscribersLost"
    )
    resp = (
        yt_analytics.reports()
        .query(
            ids="channel==MINE",
            startDate=start_date,
            endDate=end_date,
            metrics=metrics,
        )
        .execute()
    )
    headers = [h["name"] for h in resp.get("columnHeaders", [])]
    rows = resp.get("rows", [])
    if not rows:
        return {"start_date": start_date, "end_date": end_date, "metrics": {}}
    return {
        "start_date": start_date,
        "end_date": end_date,
        "metrics": dict(zip(headers, rows[0])),
    }


def query_video_breakdown(yt_analytics: Any, youtube: Any, start_date: str, end_date: str) -> list[dict[str, Any]]:
    metrics = (
        "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
        "likes,comments,shares,subscribersGained"
    )
    resp = (
        yt_analytics.reports()
        .query(
            ids="channel==MINE",
            startDate=start_date,
            endDate=end_date,
            dimensions="video",
            metrics=metrics,
            sort="-views",
            maxResults=50,
        )
        .execute()
    )
    headers = [h["name"] for h in resp.get("columnHeaders", [])]
    rows = resp.get("rows", [])
    if not rows:
        return []

    raw_videos = [dict(zip(headers, r)) for r in rows]
    video_ids = [v["video"] for v in raw_videos if v.get("video")]

    meta_by_id: dict[str, dict[str, Any]] = {}
    for i in range(0, len(video_ids), 50):
        batch = video_ids[i : i + 50]
        v_resp = (
            youtube.videos()
            .list(part="snippet,contentDetails,status", id=",".join(batch))
            .execute()
        )
        for item in v_resp.get("items", []):
            meta_by_id[item["id"]] = {
                "title": item.get("snippet", {}).get("title", ""),
                "published_at": item.get("snippet", {}).get("publishedAt", ""),
                "duration": item.get("contentDetails", {}).get("duration", ""),
                "privacy_status": item.get("status", {}).get("privacyStatus", ""),
            }

    enriched: list[dict[str, Any]] = []
    for row in raw_videos:
        vid = row.pop("video")
        meta = meta_by_id.get(vid, {})
        views = row.get("views", 0) or 0
        likes = row.get("likes", 0) or 0
        enriched.append(
            {
                "video_id": vid,
                "title": meta.get("title", ""),
                "published_at": meta.get("published_at", ""),
                "duration": meta.get("duration", ""),
                "privacy_status": meta.get("privacy_status", ""),
                "like_rate_pct": round((likes / views) * 100, 2) if views > 0 else 0.0,
                **row,
            }
        )
    return enriched


def upsert_drive_json(drive: Any, folder_id: str, filename: str, local_path: Path) -> str:
    existing = (
        drive.files()
        .list(
            q=f"'{folder_id}' in parents and name = '{filename}' and trashed = false",
            fields="files(id, name)",
            pageSize=5,
        )
        .execute()
        .get("files", [])
    )
    media = MediaFileUpload(str(local_path), mimetype="application/json", resumable=False)
    if existing:
        file_id = existing[0]["id"]
        drive.files().update(fileId=file_id, media_body=media).execute()
        return file_id
    created = (
        drive.files()
        .create(
            body={"name": filename, "parents": [folder_id]},
            media_body=media,
            fields="id",
        )
        .execute()
    )
    return created["id"]


def write_step_summary(report: dict[str, Any]) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    m7 = report["last_7_days"]["metrics"]
    lines = [
        "## ByteShift Weekly Analytics Sync",
        "",
        f"**Channel:** {report['channel_title']}  ",
        f"**Window (7d):** `{report['last_7_days']['start_date']}` to `{report['last_7_days']['end_date']}`",
        "",
        f"- **Views (7d):** {m7.get('views', 0)}",
        f"- **Avg % Viewed (7d):** {m7.get('averageViewPercentage', 0)}%",
        f"- **Avg Duration (7d):** {m7.get('averageViewDuration', 0)}s",
        f"- **Likes / Comments / Shares (7d):** {m7.get('likes', 0)} / {m7.get('comments', 0)} / {m7.get('shares', 0)}",
        f"- **Subscribers Gained / Lost (7d):** +{m7.get('subscribersGained', 0)} / -{m7.get('subscribersLost', 0)}",
        "",
        "### Top Videos (Last 28 Days)",
        "",
        "| Title | Views | Avg % Viewed | Likes | Comments | Shares | Subs+ |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for v in report["videos_last_28_days"][:15]:
        title = (v["title"] or v["video_id"]).replace("|", "-")
        lines.append(
            f"| {title} | {v.get('views', 0)} | {v.get('averageViewPercentage', 0)}% | "
            f"{v.get('likes', 0)} | {v.get('comments', 0)} | {v.get('shares', 0)} | {v.get('subscribersGained', 0)} |"
        )
    lines.append("")
    with open(summary_file, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main() -> int:
    load_local_env()
    folder_id = require_env("GDRIVE_QUEUE_FOLDER_ID")
    creds = get_credentials()

    drive = build("drive", "v3", credentials=creds)
    youtube = build("youtube", "v3", credentials=creds)
    yt_analytics = build("youtubeAnalytics", "v2", credentials=creds)

    ch_resp = youtube.channels().list(part="snippet,statistics", mine=True).execute()
    ch_item = ch_resp.get("items", [{}])[0]
    channel_title = ch_item.get("snippet", {}).get("title", "ByteShift Media")
    channel_stats = ch_item.get("statistics", {})

    today = date.today()
    end_date = today.isoformat()
    start_7d = (today - timedelta(days=7)).isoformat()
    start_28d = (today - timedelta(days=28)).isoformat()

    print(f"Fetching analytics for {channel_title} ({start_7d} -> {end_date})...")
    report = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "channel_title": channel_title,
        "channel_lifetime_statistics": channel_stats,
        "last_7_days": query_channel_summary(yt_analytics, start_7d, end_date),
        "last_28_days": query_channel_summary(yt_analytics, start_28d, end_date),
        "videos_last_28_days": query_video_breakdown(yt_analytics, youtube, start_28d, end_date),
    }

    TMP_REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    file_id = upsert_drive_json(drive, folder_id, "weekly_analytics.json", TMP_REPORT)
    print(f"[ok] Synced weekly_analytics.json to ByteShift-Queue (file_id={file_id}).")

    write_step_summary(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
