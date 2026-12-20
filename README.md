# ByteShift Media — Automated Weekly YouTube Shorts Scheduler

Zero-touch weekly pipeline connecting Gemini's Sunday 6:00 AM IST batch generator to YouTube via Google Drive and GitHub Actions.

## How the weekly loop works
1. **Sunday ~6:00 AM IST (Gemini):** Generates 7 reviewed MP4 Shorts + `manifest.json` and uploads them directly into your Google Drive folder **`ByteShift-Queue`**.
2. **Sunday 7:30 AM IST (GitHub Actions):** Pulls `manifest.json` + MP4s from Drive and schedules **Monday–Friday** (5 videos = 8,000 YouTube API quota units, safely under the 10,000/day free limit).
3. **Monday 7:30 AM IST (GitHub Actions):** Automatically schedules the remaining **Saturday–Sunday** (2 videos = 3,200 quota units).
4. **Idempotent state tracking:** Every scheduled video is logged in `data/uploaded_state.json` so re-runs never double-upload.

## One-time setup (~5 minutes)

### Step 1 — Push this folder to a new private GitHub repo
```bash
git init
git add .
git commit -m "Initial ByteShift YouTube automation setup"
git branch -M main
git remote add origin https://github.com/<your-username>/byteshift-yt-automation.git
git push -u origin main
```

### Step 2 — Enable APIs in Google Cloud Console
1. Open [Google Cloud Console](https://console.cloud.google.com/) (you can reuse your existing YouTube project).
2. Enable **Google Drive API** and **YouTube Data API v3**.
3. Under **APIs & Services -> Credentials**, create (or reuse) an **OAuth 2.0 Client ID (Desktop app)** and download the JSON as `client_secret.json` into this folder.
4. Make sure your Google account is listed under **OAuth consent screen -> Test users** (or publish the app so refresh tokens never expire after 7 days).

### Step 3 — Generate your refresh token (one command)
```bash
pip install -r requirements.txt
python scripts/generate_refresh_token.py
```
Approve Google Drive (read-only) + YouTube (upload) in the browser window. The script prints all 4 secret values.

### Step 4 — Add 4 GitHub Repository Secrets
Go to **GitHub -> Settings -> Secrets and variables -> Actions -> New repository secret** and add:
- `GDRIVE_QUEUE_FOLDER_ID` = `11hp0lKAwJ_pbDccGamhNywNXvzTV5e0J` (already created as **`ByteShift-Queue`** in your Drive)
- `YT_CLIENT_ID` (from Step 3)
- `YT_CLIENT_SECRET` (from Step 3)
- `GOOGLE_REFRESH_TOKEN` (from Step 3)

### Optional — Test safely with Dry Run
Go to **GitHub -> Actions -> ByteShift Weekly YouTube Scheduler -> Run workflow** and toggle **`dry_run: true`** to confirm Drive & YouTube auth without consuming upload quota.
