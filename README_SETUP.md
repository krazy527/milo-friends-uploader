# Milo & Friends — Free GitHub Actions Auto-Uploader Setup

## 1. Google Cloud Setup (Free)
1. Go to https://console.cloud.google.com/ and create a new project (e.g., `Milo-Friends-Uploader`).
2. Enable **Google Drive API** and **YouTube Data API v3**.
3. Go to **APIs & Services -> OAuth consent screen**, choose **External**, add your Gmail as a **Test user**, and save.
4. Go to **Credentials -> Create Credentials -> OAuth client ID** -> choose **Desktop app**, then download the JSON file and rename it to `client_secrets.json`.

## 2. Generate Your Refresh Token (Run Once)
On your PC/laptop (or Google Colab):
```bash
pip install -r requirements.txt
python milo_youtube_auto_uploader.py --auth-local client_secrets.json
```
Sign in with your YouTube/Drive Google account and copy the 3 printed values:
- `GOOGLE_CLIENT_ID`
- `GOOGLE_CLIENT_SECRET`
- `GOOGLE_REFRESH_TOKEN`

## 3. Host Free on GitHub Actions
1. Create a **Public** GitHub repository (public repos get unlimited free Actions minutes and reliable `cron` triggers; secrets stay encrypted and hidden).
2. Upload all files from this ZIP (keeping `.github/workflows/auto_upload.yml` in place).
3. Go to **Settings -> Secrets and variables -> Actions -> New repository secret** and add:
   - `GOOGLE_CLIENT_ID`
   - `GOOGLE_CLIENT_SECRET`
   - `GOOGLE_REFRESH_TOKEN`
4. Open the **Actions** tab and click **Run workflow** once to test!

## Notes
- Uploads are automatically marked `Made for Kids` (`selfDeclaredMadeForKids: true`).
- Videos are added to your matching Series Playlist (`Bedtime with Milo`, `Count & Hop with Pip`, or `Ask Ollie Why?`).
- Uploaded episodes are tracked in `_yt_uploaded_log.json` inside your Drive folder so nothing gets uploaded twice.
- To upload as `private` or `unlisted` first instead of `public`, change `YT_PRIVACY_STATUS` in `.github/workflows/auto_upload.yml`.
