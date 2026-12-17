# CN2YT — Quick Start (Windows x64)

CN2YT is a local Windows application for working with authorized short-video sources: it downloads/imports supported media, localizes and translates subtitles, burns/masks subtitles, creates AI dubbing, renders a brand watermark, exports video, and provides a localhost dashboard. It does **not** bypass DRM, private content, paid content, or access controls, and it does not guarantee unrestricted downloading from Douyin/Bilibili/YouTube.

## 1. Requirements

- Windows 10 or Windows 11 (64-bit).
- **FFmpeg and ffprobe** available in one of these places:
  - on `PATH`, or
  - next to `CN2YT.exe`, or
  - in a `bin\` subfolder next to `CN2YT.exe`.
  Install with PowerShell:

  ```powershell
  winget install Gyan.FFmpeg
  ```

  Then close and reopen your terminal/application so `ffmpeg` and `ffprobe` are found. You can also download FFmpeg from <https://ffmpeg.org/download.html>.
- Internet access for online download sources, translation providers (if enabled) and Microsoft Edge TTS. Edge TTS/service outages are reported by the pipeline as retryable failures; processing can continue with the remaining stages when configured.
- A modern browser (Edge, Chrome, Firefox) for the local dashboard.

Python is **not** required to run the portable Windows release. FFmpeg is not bundled in the release archive because its build/licensing varies; CN2YT checks for it at startup and shows installation instructions when missing.

## 2. Run CN2YT.exe

1. Extract `CN2YT-Windows-x64-Portable.zip` to a writable folder, or place `CN2YT.exe` anywhere you like.
2. Double-click **`CN2YT.exe`**.
3. A console window shows startup logs and dependency checks.
4. CN2YT creates its writable data folder and starts the dashboard at `http://127.0.0.1:8765` (loopback only). Your browser opens automatically.
5. Use the dashboard to add/import an authorized video link, process it, preview outputs, inspect metadata, and configure the watermark.
6. To stop safely, click **Tắt** in the dashboard header or close the console window. Configuration and state are saved in the data folder.

Optional command-line flags:

```powershell
CN2YT.exe --version
CN2YT.exe --check
CN2YT.exe --no-browser --port 8765
CN2YT.exe --data-dir "D:\CN2YT-Data"
CN2YT.exe --smoke-test --data-dir "$env:TEMP\cn2yt-smoke" --smoke-report "$env:TEMP\cn2yt-smoke.json"
```

The dashboard binds to `127.0.0.1` by default. Do not expose it to untrusted networks; only an explicit `--host` changes the bind address.

## 3. Data, logs, outputs and QA reports

By default, all writable data is stored under:

```text
%LOCALAPPDATA%\CN2YT\
├─ config\config.yaml          # Cấu hình (có thể chỉnh sửa)
├─ assets\watermark.png        # Logo watermark mặc định + logo đã upload
├─ .env                        # Biến môi trường cục bộ (API key nếu cần)
├─ data\
│  ├─ state.sqlite3            # Trạng thái job, chống trùng, audit
│  ├─ logs\pipeline.log        # Logs
│  ├─ work\                    # File tạm trong quá trình xử lý
│  ├─ library\                 # Video đã edit
│  ├─ final\                   # Output cuối + youtube_metadata.json (gồm QA watermark)
│  ├─ upload_manifests\
│  └─ batch_reports\
└─ secrets\                    # OAuth client_secret.json / cookies (tự thêm, không chia sẻ)
```

Use the **Dữ liệu** button in the dashboard header to open `%LOCALAPPDATA%\CN2YT`. Each video's detail modal shows final-folder files and metadata, including the `watermark` QA report. Use `--data-dir` or the `CN2YT_HOME` environment variable if you want data in another writable folder.

## 4. Configure watermark

1. Click **Watermark** in the dashboard header.
2. Enable/disable watermark for new renders.
3. Choose an existing logo, upload a custom PNG/JPG/JPEG/WebP/SVG logo, or select **Text fallback**.
4. Adjust position (`top_right` is recommended when subtitles are near the bottom), opacity, size, safe-frame margin, and optional start/end times. The live preview updates immediately.
5. Click **Lưu cấu hình**. The `watermark:` block in `config\config.yaml` is updated and used for future renders. Existing Ready videos are not reprocessed automatically.

Default `assets\watermark.png` is a transparent PNG logo bundled with the app. SVG rendering requires the optional `cairosvg` package; without it, CN2YT falls back to `text` if configured. Every rendered watermark is checked with FFprobe, full decode and frame-difference visual QA. If rendering/QA fails, the video is marked `failed_watermark` and is **not** marked Ready.

## 5. Optional integrations

- **Translation**: configure `localize` in `config\config.yaml` and put keys in `%LOCALAPPDATA%\CN2YT\.env` (for example `TOKENROUTER_API_KEY` / `OPENAI_API_KEY`). Translation keys are not bundled.
- **YouTube upload**: requires your own OAuth Desktop `client_secret.json` in `secrets\`, `token.json` via authorization, and `youtube.dry_run: false` only when you intend to publish. The release is configured for dry-run by default and does not ship credentials.
- **OCR**: RapidOCR models and ONNX Runtime are bundled for hard-subtitle OCR on supported Windows x64 systems.
- **Source downloads**: yt-dlp is bundled and used first; Douyin/Bilibili/YouTube access depends on platform availability, cookies, region/IP and yt-dlp support. Optional DouyinSolvers/avd are not bundled; use lawful cookies/authorized sources where needed.

## 6. Verify downloads

For each release asset, compare the SHA-256 checksum with `SHA256SUMS.txt` from the same GitHub Release:

```powershell
Get-FileHash .\CN2YT.exe -Algorithm SHA256
Get-FileHash .\CN2YT-Windows-x64-Portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

The hashes must match exactly. Only download release assets from:

<https://github.com/shirmtry/CN2YT/releases>

## 7. Legal and responsible use

Only download/process content you have the right to use (your own content, licensed content, or content whose license permits reuse). Respect platform terms and copyright. CN2YT does not grant rights to third-party videos, does not bypass DRM or access controls, and does not guarantee avoiding platform reuse policies.

## 8. Troubleshooting

| Symptom | Action |
|---|---|
| `Khong tim thay FFmpeg/ffprobe` | Install FFmpeg (`winget install Gyan.FFmpeg`) and reopen CN2YT, or place `ffmpeg.exe` and `ffprobe.exe` next to `CN2YT.exe` or in `bin\`. |
| Dashboard does not open | Open `http://127.0.0.1:8765` manually. If port 8765 is busy, CN2YT logs and uses a free localhost port; check the console window for the actual URL. |
| `failed_dubbing` / TTS timeout | Network/Edge TTS issue. Check internet, retry later, reduce concurrent jobs; config and cache are preserved. |
| Download blocked / requires login | Use an authorized source or valid cookies exported according to platform rules. CN2YT does not bypass DRM/private/paid content. |
| `failed_watermark` | Check logo is present and not fully transparent, adjust position/opacity/scale/time range in **Watermark**, then rerun. |
| Need logs | Open `%LOCALAPPDATA%\CN2YT\data\logs\pipeline.log` or click **Dữ liệu**. |
