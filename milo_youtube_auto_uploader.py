"""
Milo & Friends — Automated Google Drive -> YouTube Uploader
Runs headless on GitHub Actions (free tier) or any local machine.
Uses separate Drive and YouTube OAuth tokens + spaced random publishAt windows in IST.
"""

import io
import json
import os
import random
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

# === YOUR MILO & FRIENDS DRIVE CONFIGURATION ===
MASTER_FOLDER_ID = os.environ.get("DRIVE_MASTER_FOLDER_ID", "19YieoEkaMEdhkFeaYk_uxgmJYPd2GG5-")
COMPILATIONS_FOLDER_ID = os.environ.get("DRIVE_COMPILATIONS_FOLDER_ID", "1nPKVhg0RqyhCBZyVqAuV0ACjZcToda0E")
COLORING_FOLDER_URL = "https://drive.google.com/drive/folders/1iEta3HJBcEXRJ7yDqg_JTgZSQPFbAppA"
SKIP_FOLDERS = {"Character_Sheets", "Coloring_Pages", "Compilations"}

PRIVACY_STATUS = os.environ.get("YT_PRIVACY_STATUS", "public")  # public | unlisted | private
# Random publish window in IST (HH:MM-HH:MM). Leave empty "" to publish immediately.
PUBLISH_WINDOW_IST = os.environ.get("YT_PUBLISH_WINDOW_IST", "19:30-20:30")
SHORTS_DELAY_DAYS = int(os.environ.get("YT_SHORTS_DELAY_DAYS", "1"))  # +1 day after main video
MADE_FOR_KIDS = True
CATEGORY_ID = "1"  # 1 = Film & Animation

IST = timezone(timedelta(hours=5, minutes=30))

DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
YT_SCOPES = [
    "https://www.googleapis.com/auth/youtube",
]

LOG_FILENAME = "_yt_uploaded_log.json"
DOWNLOAD_DIR = Path("/tmp/milo_downloads")
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)


def compute_random_publish_at(window_str: str, days_offset: int = 0) -> str | None:
    """Return an ISO-8601 UTC publishAt string for a random minute in the IST window."""
    if not window_str or "-" not in window_str or PRIVACY_STATUS != "public":
        return None
    start_s, end_s = [p.strip() for p in window_str.split("-", 1)]
    sh, sm = map(int, start_s.split(":"))
    eh, em = map(int, end_s.split(":"))

    now_ist = datetime.now(IST)
    main_start = now_ist.replace(hour=19, minute=30, second=0, microsecond=0)
    main_end = now_ist.replace(hour=20, minute=30, second=0, microsecond=0)
    base_day_shift = 1 if (now_ist + timedelta(minutes=5) >= main_end) else 0

    target_date = now_ist + timedelta(days=base_day_shift + days_offset)
    start_dt = target_date.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_dt = target_date.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)

    if now_ist + timedelta(minutes=5) > start_dt:
        start_dt = now_ist + timedelta(minutes=5)
    if start_dt >= end_dt:
        start_dt += timedelta(days=1)
        end_dt += timedelta(days=1)

    total_mins = max(1, int((end_dt - start_dt).total_seconds() // 60))
    chosen_ist = start_dt + timedelta(minutes=random.randint(0, total_mins))
    chosen_utc = chosen_ist.astimezone(timezone.utc)
    print(f"  Scheduled random publish time: {chosen_ist.strftime('%Y-%m-%d %I:%M %p IST')}")
    return chosen_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def get_credentials(refresh_token_env: str, scopes: list[str]) -> Credentials:
    """Build OAuth credentials from environment variables (for GitHub Actions)."""
    client_id = os.environ.get("GOOGLE_CLIENT_ID")
    client_secret = os.environ.get("GOOGLE_CLIENT_SECRET")
    refresh_token = os.environ.get(refresh_token_env)

    if not all([client_id, client_secret, refresh_token]):
        raise RuntimeError(
            f"Missing GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, or {refresh_token_env} environment variables."
        )

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=client_id,
        client_secret=client_secret,
        scopes=scopes,
    )
    creds.refresh(Request())
    return creds


def generate_refresh_token_interactive(client_secrets_path: str = "client_secrets.json") -> None:
    """Run once locally to obtain separate Drive and YouTube refresh tokens."""
    print("\n--- Step 1/2: Login to authorize Google Drive ---")
    drive_flow = InstalledAppFlow.from_client_secrets_file(client_secrets_path, DRIVE_SCOPES)
    drive_creds = drive_flow.run_local_server(port=0, access_type="offline", prompt="consent")

    print("\n--- Step 2/2: Login to authorize YouTube ---")
    yt_flow = InstalledAppFlow.from_client_secrets_file(client_secrets_path, YT_SCOPES)
    yt_creds = yt_flow.run_local_server(port=0, access_type="offline", prompt="consent")

    print("\n=== COPY THESE 4 SECRETS TO GITHUB REPOSITORY SECRETS ===")
    print(f"GOOGLE_CLIENT_ID           = {drive_creds.client_id}")
    print(f"GOOGLE_CLIENT_SECRET       = {drive_creds.client_secret}")
    print(f"GOOGLE_DRIVE_REFRESH_TOKEN = {drive_creds.refresh_token}")
    print(f"GOOGLE_YT_REFRESH_TOKEN    = {yt_creds.refresh_token}")


def list_drive_children(drive, folder_id: str) -> list[dict]:
    items = []
    page_token = None
    while True:
        res = (
            drive.files()
            .list(
                q=f"'{folder_id}' in parents and trashed = false",
                fields="nextPageToken, files(id, name, mimeType, createdTime)",
                pageSize=100,
                pageToken=page_token,
            )
            .execute()
        )
        items.extend(res.get("files", []))
        page_token = res.get("nextPageToken")
        if not page_token:
            break
    return items


def download_drive_file(drive, file_id: str, dest_path: Path, mime_type: str) -> Path:
    if mime_type == "application/vnd.google-apps.document":
        request = drive.files().export_media(fileId=file_id, mimeType="text/plain")
    else:
        request = drive.files().get_media(fileId=file_id)

    with io.FileIO(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
    return dest_path


def load_upload_log(drive) -> tuple[dict, str | None]:
    children = list_drive_children(drive, MASTER_FOLDER_ID)
    for item in children:
        if item["name"] == LOG_FILENAME:
            local_log = DOWNLOAD_DIR / LOG_FILENAME
            download_drive_file(drive, item["id"], local_log, item["mimeType"])
            try:
                return json.loads(local_log.read_text(encoding="utf-8")), item["id"]
            except Exception:
                return {"uploaded_folders": {}, "uploaded_compilations": {}}, item["id"]
    return {"uploaded_folders": {}, "uploaded_compilations": {}}, None


def save_upload_log(drive, log_data: dict, log_file_id: str | None) -> None:
    local_log = DOWNLOAD_DIR / LOG_FILENAME
    local_log.write_text(json.dumps(log_data, indent=2), encoding="utf-8")
    media = MediaFileUpload(str(local_log), mimetype="application/json", resumable=False)
    if log_file_id:
        drive.files().update(fileId=log_file_id, media_body=media).execute()
    else:
        drive.files().create(
            body={"name": LOG_FILENAME, "parents": [MASTER_FOLDER_ID]},
            media_body=media,
            fields="id",
        ).execute()


def parse_seo_text(text: str) -> dict:
    """Parse EpXX_YouTube_SEO text into Main Video and Shorts metadata."""
    main_section = text
    shorts_sections = []
    if "=== SHORT" in text:
        parts = re.split(r"===\s*SHORT\s*\d+.*?===", text)
        main_section = parts[0]
        shorts_sections = parts[1:]

    def extract_field(block: str, label: str, default: str = "") -> str:
        m = re.search(rf"^{label}\s*:\s*(.+)$", block, flags=re.MULTILINE | re.IGNORECASE)
        return m.group(1).strip() if m else default

    series = extract_field(main_section, "Series Playlist", "Bedtime with Milo")
    title = extract_field(main_section, "Title", "Milo & Friends Episode")[:100]
    tags_raw = extract_field(main_section, "Tags", "Milo and Friends, kids story, 2D cartoon")
    tags = [t.strip() for t in tags_raw.split(",") if t.strip()][:25]

    desc_match = re.search(
        r"Description\s*:\s*\n(.*?)(?=\n(?:Tags|===|$))",
        main_section,
        flags=re.DOTALL | re.IGNORECASE,
    )
    description = desc_match.group(1).strip() if desc_match else "Join Milo & Friends for a cozy 2D story!"
    if COLORING_FOLDER_URL not in description:
        description += f"\n\nFree Printable Coloring Pages: {COLORING_FOLDER_URL}"

    shorts_meta = []
    for idx, sb in enumerate(shorts_sections, start=1):
        stitle = extract_field(sb, "Title", f"{title[:70]} #shorts")[:100]
        if "#shorts" not in stitle.lower():
            stitle = f"{stitle[:90]} #shorts"
        shorts_meta.append({"index": idx, "title": stitle})

    return {
        "series": series,
        "title": title,
        "description": description[:4900],
        "tags": tags,
        "shorts": shorts_meta,
    }


def get_or_create_playlist(youtube, playlist_title: str) -> str:
    res = youtube.playlists().list(part="snippet", mine=True, maxResults=50).execute()
    for pl in res.get("items", []):
        if pl["snippet"]["title"].strip().lower() == playlist_title.strip().lower():
            return pl["id"]

    created = (
        youtube.playlists()
        .insert(
            part="snippet,status",
            body={
                "snippet": {
                    "title": playlist_title,
                    "description": f"Official {playlist_title} playlist on Milo & Friends.",
                },
                "status": {"privacyStatus": "public"},
            },
        )
        .execute()
    )
    return created["id"]


def upload_video_to_youtube(
    youtube,
    video_path: Path,
    title: str,
    description: str,
    tags: list[str],
    publish_at: str | None = None,
) -> str:
    status_obj = {
        "privacyStatus": "private" if publish_at else PRIVACY_STATUS,
        "selfDeclaredMadeForKids": MADE_FOR_KIDS,
    }
    if publish_at:
        status_obj["publishAt"] = publish_at

    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": tags,
            "categoryId": CATEGORY_ID,
            "defaultLanguage": "en",
            "defaultAudioLanguage": "en",
        },
        "status": status_obj,
        "paidProductPlacementDetails": {
            "hasPaidProductPlacement": False,
        },
    }

    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)
    request = youtube.videos().insert(
        part="snippet,status,paidProductPlacementDetails",
        body=body,
        media_body=media,
    )

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            print(f"  Upload progress: {int(status.progress() * 100)}%")

    video_id = response["id"]
    print(f"  Uploaded video ID: {video_id} (https://youtu.be/{video_id})")
    return video_id


def set_thumbnail(youtube, video_id: str, thumb_path: Path) -> None:
    try:
        youtube.thumbnails().set(
            videoId=video_id,
            media_body=MediaFileUpload(str(thumb_path)),
        ).execute()
        print(f"  Custom thumbnail set for {video_id}")
    except HttpError as err:
        print(f"  Warning: Could not set thumbnail (verify channel phone number in YouTube Studio): {err}")


def process_episodes(drive, youtube, log_data: dict) -> bool:
    changed = False
    folders = [
        f
        for f in list_drive_children(drive, MASTER_FOLDER_ID)
        if f["mimeType"] == "application/vnd.google-apps.folder"
        and f["name"] not in SKIP_FOLDERS
    ]
    folders.sort(key=lambda x: x["name"])

    for folder in folders:
        fname = folder["name"]
        if fname in log_data["uploaded_folders"]:
            continue

        print(f"\nProcessing episode folder: {fname}")
        files = list_drive_children(drive, folder["id"])

        seo_file = next((f for f in files if "youtube_seo" in f["name"].lower()), None)
        thumb_file = next(
            (f for f in files if "thumbnail" in f["name"].lower() and f["name"].lower().endswith((".png", ".jpg", ".jpeg"))),
            None,
        )
        shorts_files = sorted(
            [f for f in files if "short_" in f["name"].lower() and f["name"].lower().endswith(".mp4")],
            key=lambda x: x["name"],
        )

        mp4_candidates = [
            f for f in files if f["name"].lower().endswith(".mp4") and "short_" not in f["name"].lower()
        ]
        main_video_file = None
        for pattern in ("v2_1080p", "v2_720p", "_full", "_720p", ".mp4"):
            main_video_file = next((f for f in mp4_candidates if pattern in f["name"].lower()), None)
            if main_video_file:
                break

        if not main_video_file:
            print(f"  Skipping {fname}: No main MP4 found yet.")
            continue

        seo_meta = {
            "series": "Bedtime with Milo",
            "title": fname,
            "description": f"New episode from Milo & Friends!\n\nFree Printable Coloring Pages: {COLORING_FOLDER_URL}",
            "tags": ["Milo and Friends", "kids story", "2D kids animation"],
            "shorts": [],
        }
        if seo_file:
            seo_path = download_drive_file(drive, seo_file["id"], DOWNLOAD_DIR / f"{fname}_seo.txt", seo_file["mimeType"])
            seo_meta = parse_seo_text(seo_path.read_text(encoding="utf-8"))

        publish_at = compute_random_publish_at(PUBLISH_WINDOW_IST, days_offset=0)
        main_local = download_drive_file(drive, main_video_file["id"], DOWNLOAD_DIR / main_video_file["name"], main_video_file["mimeType"])
        main_video_id = upload_video_to_youtube(
            youtube,
            main_local,
            seo_meta["title"],
            seo_meta["description"],
            seo_meta["tags"],
            publish_at=publish_at,
        )

        if thumb_file:
            thumb_local = download_drive_file(drive, thumb_file["id"], DOWNLOAD_DIR / thumb_file["name"], thumb_file["mimeType"])
            set_thumbnail(youtube, main_video_id, thumb_local)

        try:
            pl_id = get_or_create_playlist(youtube, seo_meta["series"])
            youtube.playlistItems().insert(
                part="snippet",
                body={
                    "snippet": {
                        "playlistId": pl_id,
                        "resourceId": {"kind": "youtube#video", "videoId": main_video_id},
                    }
                },
            ).execute()
            print(f"  Added to playlist: {seo_meta['series']}")
        except HttpError as err:
            print(f"  Warning: Could not add to playlist: {err}")

        short_ids = []
        for idx, sf in enumerate(shorts_files):
            sm = seo_meta["shorts"][idx] if idx < len(seo_meta["shorts"]) else {"title": f"{seo_meta['title'][:70]} #shorts"}
            short_local = download_drive_file(drive, sf["id"], DOWNLOAD_DIR / sf["name"], sf["mimeType"])
            short_desc = (
                f"Watch the full story here: https://youtu.be/{main_video_id}\n\n"
                f"Free Coloring Pages: {COLORING_FOLDER_URL}\n#shorts #kidsstory #miloandfriends"
            )
            if idx == 0:
                short_window, short_offset = "12:00-13:00", SHORTS_DELAY_DAYS
            elif idx == 1:
                short_window, short_offset = PUBLISH_WINDOW_IST, SHORTS_DELAY_DAYS
            else:
                short_window, short_offset = "12:00-13:00", SHORTS_DELAY_DAYS + 1
            short_publish_at = compute_random_publish_at(short_window, days_offset=short_offset)
            sid = upload_video_to_youtube(
                youtube,
                short_local,
                sm["title"],
                short_desc,
                seo_meta["tags"] + ["shorts"],
                publish_at=short_publish_at,
            )
            short_ids.append(sid)

        log_data["uploaded_folders"][fname] = {
            "main_video_id": main_video_id,
            "short_ids": short_ids,
        }
        changed = True
    return changed


def process_compilations(drive, youtube, log_data: dict) -> bool:
    changed = False
    files = list_drive_children(drive, COMPILATIONS_FOLDER_ID)
    mp4s = [f for f in files if f["name"].lower().endswith(".mp4")]
    for cf in mp4s:
        if cf["name"] in log_data["uploaded_compilations"]:
            continue
        print(f"\nProcessing compilation: {cf['name']}")
        local_cf = download_drive_file(drive, cf["id"], DOWNLOAD_DIR / cf["name"], cf["mimeType"])
        title = cf["name"].replace(".mp4", "").replace("_", " ")[:100]
        desc = (
            f"Enjoy this cozy Milo & Friends story compilation for kids (ages 2-6)!\n\n"
            f"Free Printable Coloring Pages: {COLORING_FOLDER_URL}"
        )
        publish_at = compute_random_publish_at(PUBLISH_WINDOW_IST, days_offset=0)
        vid = upload_video_to_youtube(
            youtube,
            local_cf,
            title,
            desc,
            ["Milo and Friends", "kids compilation", "bedtime stories for kids"],
            publish_at=publish_at,
        )
        log_data["uploaded_compilations"][cf["name"]] = vid
        changed = True
    return changed


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "--auth-local":
        secrets = sys.argv[2] if len(sys.argv) > 2 else "client_secrets.json"
        generate_refresh_token_interactive(secrets)
        return

    drive_creds = get_credentials("GOOGLE_DRIVE_REFRESH_TOKEN", DRIVE_SCOPES)
    yt_creds = get_credentials("GOOGLE_YT_REFRESH_TOKEN", YT_SCOPES)
    drive = build("drive", "v3", credentials=drive_creds)
    youtube = build("youtube", "v3", credentials=yt_creds)

    log_data, log_file_id = load_upload_log(drive)
    changed_ep = process_episodes(drive, youtube, log_data)
    changed_comp = process_compilations(drive, youtube, log_data)

    if changed_ep or changed_comp:
        save_upload_log(drive, log_data, log_file_id)
        print("\nUpdated _yt_uploaded_log.json in Google Drive.")
    else:
        print("\nNo new episodes or compilations to upload.")


if __name__ == "__main__":
    main()
