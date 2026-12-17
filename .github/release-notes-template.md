# CN2YT Windows Release

CN2YT is a local Windows application for working with authorized short-video sources: it helps download/import supported media, localize and translate subtitles, mask/burn subtitles, create AI dubbing, render a brand watermark, export video, and manage jobs through a localhost dashboard. It does not bypass DRM, private/paid content, or access controls, and does not guarantee unrestricted Douyin/Bilibili/YouTube downloading.

## Requirements

- Windows 10/11 x64.
- FFmpeg and ffprobe installed separately (for example `winget install Gyan.FFmpeg`) and available on `PATH`, next to `CN2YT.exe`, or in a `bin\` folder. FFmpeg is not bundled because build/licensing obligations vary.
- Internet access for online source downloads, translation providers (when configured), and Microsoft Edge TTS. Unavailable online TTS/services are reported as retryable pipeline errors rather than silently ignored.
- A modern browser for the local dashboard.

## Launch

1. Download `CN2YT-Windows-x64-Portable.zip` (or `CN2YT.exe` directly).
2. Extract the portable ZIP to a writable folder.
3. Double-click `CN2YT.exe`. A console window displays startup checks/logs, runtime data is initialized, the localhost dashboard starts at `http://127.0.0.1:8765` (loopback), and your browser opens automatically.
4. Use the dashboard to import an authorized video link, process it, preview outputs, inspect metadata, and manage jobs. Click **Dữ liệu** to open the data folder and **Tắt** to shut down safely (or close the console window).
5. Writable data is stored in `%LOCALAPPDATA%\CN2YT\` (config, assets, logs, state database, work/final outputs). No Python installation or original source directory is required.

## Watermark configuration

Use the **Watermark** button in the dashboard header to enable/disable watermarking, pick or upload a custom PNG/JPG/JPEG/WebP/SVG logo, or use text fallback. Adjust position, opacity, size, safe margin, and optional start/end times with live preview. Settings persist to `config\config.yaml` and apply to future renders; existing Ready videos are not reprocessed automatically. Rendering includes FFprobe/duration/audio checks, full decode, and visual QA; failures mark the video `failed_watermark` rather than Ready. The default transparent logo is included as `assets\watermark.png` and in the portable archive.

## Known limitations

- YouTube upload requires your own OAuth Desktop client credentials and authorization; the release defaults to dry-run and ships no credentials.
- Online TTS, translation providers, and source platforms depend on network availability, cookies, region/IP, and third-party services; failures are shown clearly and may require retry or configuration.
- Optional DouyinSolver/avd fallbacks and Demucs are not bundled; yt-dlp is the primary bundled downloader.
- SVG rendering requires optional `cairosvg`; otherwise use PNG/text fallback.
- FFmpeg is an external dependency and must be installed by the user.
- Only process content you have the right to use. Respect copyright, platform terms, and YouTube reuse policies.

## Verify downloads

Download `SHA256SUMS.txt` from this release and compare:

```powershell
Get-FileHash .\CN2YT.exe -Algorithm SHA256
Get-FileHash .\CN2YT-Windows-x64-Portable.zip -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

See `CN2YT-Quick-Start-Windows.md` in the release assets and `THIRD_PARTY_NOTICES.md` for third-party license notices. Release artifacts are built and smoke-tested by the `Windows Release Build` GitHub Actions workflow on `windows-latest`.
