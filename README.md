# CN2YT - Pipeline tự động thu thập video Trung Quốc và đăng lên YouTube

Hệ thống chạy nền (CLI/daemon/dashboard) tự động:

1. **Discovery** - tìm video mới trên Bilibili (từ khóa/space), kênh/feed cấu hình sẵn, hoặc nhận URL YouTube/Bilibili/Douyin trực tiếp.
2. **Download** - tải video + metadata bằng `yt-dlp` và chuỗi strategy Douyin (`yt-dlp cookie -> DouyinSolver -> avd`).
3. **Edit** - xử lý FFmpeg: scale/pad, fps, tăng tốc nhẹ, delogo, chuẩn hóa âm lượng.
4. **Subtitles** - OCR hardsub tiếng Trung, lọc nhiễu, dịch có bộ nhớ, che phụ đề gốc bằng mask mềm và burn phụ đề dịch.
5. **Dubbing** - lồng tiếng Việt bằng Edge TTS / OpenAI-compatible TTS, có re-align, duck/replace/demucs, cache và retry.
6. **Localize** - dịch tiêu đề/mô tả bằng TokenRouter/DeepSeek (fallback Google/none), sinh hashtag.
7. **Upload** - đăng YouTube Data API v3 (resumable, tự refresh OAuth token, dry-run mặc định).
8. **State DB** - SQLite chống tải/đăng trùng, retry exponential backoff, audit log.
9. **Dashboard** - giao diện localhost để xem video, tìm kiếm/lọc, dán input thông minh, thêm/chạy job và rerun mask.

---

## Cảnh báo pháp lý (đọc trước khi dùng)

- Việc tải và đăng lại video của người khác **có thể vi phạm bản quyền** và **Điều khoản dịch vụ** của nền tảng nguồn.
- YouTube có **Reused Content Policy**: reup không biến đổi đáng kể có thể bị từ chối kiếm tiền hoặc gỡ kênh. Các thao tác speed/scale/delogo/mask **không đảm bảo** miễn nhiễm.
- Chỉ sử dụng với nội dung bạn sở hữu, có giấy phép cho phép tái sử dụng (ví dụ Creative Commons), hoặc đã được tác giả cho phép.
- Mặc định hệ thống **chặn** mọi video chưa xác minh giấy phép (`legal.require_license: true`). Muốn xử lý, thêm license/tác giả vào allowlist hoặc chạy `approve` sau khi bạn đã tự xác minh quyền.
- Với nguồn **YouTube trực tiếp**, giấy phép được kiểm tra từ metadata **trước khi tải**; video không rõ license sẽ dừng ở `blocked_license`, không tải và không đăng.
- Không cố bypass DRM, paid content, age gate, private video, giới hạn vùng hoặc copyright protection. Hệ thống phân loại và dừng, không retry vô hạn.
- Dùng cookie Douyin/Xiaohongshu/YouTube có thể vi phạm ToS của nền tảng. Bạn tự chịu trách nhiệm; không commit/chia sẻ cookie.

---

## Kiến trúc

```
Discovery -> Downloader -> Editor (FFmpeg) -> Subtitles (OCR/mask/translate/burn)
          -> Dubbing (TTS) -> Watermark (logo/text + visual QA) -> License Gate -> Uploader (YouTube)
                    |                 |
                    +---- State DB (SQLite, chống trùng, audit) ----+
```

- `cn2yt/discovery/` - Bilibili REST API (tự ký WBI), yt-dlp search, channel watcher, feed URL.
- `cn2yt/downloader.py`, `cn2yt/douyin.py`, `cn2yt/ytdlp.py` - tải video, metadata, thumbnail, phụ đề; chuỗi strategy Douyin.
- `cn2yt/editor.py` - dựng filter graph FFmpeg có thể test độc lập.
- `cn2yt/subtitles.py` - OCR hardsub, lọc nhiễu, mask mềm, dịch có memory, burn ASS, verify sau burn.
- `cn2yt/rerun.py` - pipeline rerun phụ đề an toàn cho video đã có trong final.
- `cn2yt/dubbing.py`, `cn2yt/gender_detection.py` - TTS, re-align, xử lý audio.
- `cn2yt/watermark.py` - burn logo/text watermark bằng FFmpeg, QA khung hình và kiểm tra audio/duration.
- `cn2yt/localizer.py` - dịch + hashtag + giới hạn ký tự YouTube.
- `cn2yt/link_parser.py` - parse input thông minh (URL/ID/bảng/log).
- `cn2yt/license_gate.py` - kiểm tra license/uploader trước khi đăng.
- `cn2yt/uploader.py` - OAuth, resumable upload, dry-run manifest.
- `cn2yt/orchestrator.py` - state machine của pipeline.
- `cn2yt/state.py` - SQLite schema, backoff, audit.
- `cn2yt/dashboard.py`, `cn2yt/dashboard_ui.py` - FastAPI + UI localhost.
- `cn2yt/cli.py` - entrypoint CLI.

Luồng trạng thái: `discovered -> downloaded -> edited -> ready -> uploaded`
(có `failed` với `next_retry_at`, `blocked_license`, `blocked_douyin_all_strategies_failed`, `skipped`, `processing`).

---

## Yêu cầu

- Python **3.10+** (khuyến nghị 3.11)
- **FFmpeg + ffprobe** trong PATH (hoặc cấu hình `editor.ffmpeg_path`)
- `yt-dlp` (cài qua requirements hoặc binary)
- Google Cloud project đã bật **YouTube Data API v3** + OAuth Desktop Client (`client_secret.json`)
- Tùy chọn: RapidOCR/PaddleOCR cho hardsub, `edge-tts` cho lồng tiếng, `demucs` cho tách nhạc.

Dự án đã kèm `.venv` minh họa; máy khác cài lại theo hướng dẫn dưới.

---

## Cài đặt nhanh (Windows PowerShell)

```powershell
cd C:\Users\dinht\Desktop\TOOL
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# Tạo config/config.yaml + .env + thư mục dữ liệu
.\.venv\Scripts\python.exe -m cn2yt init

# Kiểm tra môi trường
.\.venv\Scripts\python.exe -m cn2yt doctor

# Chạy thử 1 lần (dry_run=true: không gọi YouTube API)
.\.venv\Scripts\python.exe -m cn2yt run --once
```

Linux/macOS: dùng `python3 -m venv .venv`, `source .venv/bin/activate`, tương tự.

---

## Chạy nhanh bằng START.bat

Yêu cầu: đã tạo `.venv` + cài `requirements.txt` và đã có `config/config.yaml` (chạy `python -m cn2yt init` nếu chưa có). Double-click `START.bat` ở thư mục gốc hoặc dùng 4 cách sau:

1. **Menu tương tác**: double-click `START.bat` (không tham số) rồi chọn:
   - `[1]` Mở Dashboard: nếu port 8765 chưa `LISTENING` sẽ khởi động `cn2yt-dashboard` ở cửa sổ minimized, chờ tối đa 20 giây rồi mở trình duyệt tới `http://127.0.0.1:8765`. Nếu dashboard đã chạy thì không khởi động trùng. Dán link trực tiếp vào ô **Thêm video** trên giao diện.
   - `[2]` Nhập/dán nhiều dòng link/ID trong terminal, mỗi dòng một link; nhập dòng trống để kết thúc.
   - `[3]` Nhập đường dẫn file `.txt` (có thể kéo-thả file vào cửa sổ).
   - `[4]` Thoát.
2. **Kéo-thả link hoặc ID vào `START.bat`** (hoặc chạy `START.bat "https://www.douyin.com/jingxuan?modal_id=..."`): link/ID được ghi an toàn UTF-8 vào file tạm trong `%TEMP%` (không dùng `echo` nên không vỡ chuỗi có `&`, `?`, `=`), sau đó chạy dry-run, hiển thị cảnh báo Reused Content và hỏi `Approve va chay full pipeline? (y/N)`.
3. **Kéo-thả file `.txt` vào `START.bat`** (hoặc `START.bat "urls.txt"`): hỗ trợ đường dẫn có dấu cách; file phải tồn tại và không phải thư mục.
4. **Dán nhiều dòng vào menu `[2]`**: nhập từng dòng link/ID, kết thúc bằng dòng trống; script ghi file tạm bằng Python (UTF-8), sau đó chạy dry-run và hỏi approve.

Luồng batch của `START.bat`:

- **BƯỚC 1/3**: `batch --source douyin --urls-file <src> --dry-run` (mô phỏng, không tải/không upload). Nếu Python trả mã lỗi khác 0, script in thông báo, vẫn giữ output để xem và **không tự động approve**.
- **BƯỚC 2/3**: cảnh báo YouTube Reused Content và hỏi `y/N`; nhập `N` (hoặc Enter) sẽ kết thúc an toàn.
- **BƯỚC 3/3**: chỉ khi nhập `y/Y`, chạy `batch-approve --yes` rồi `batch` full pipeline; sau đó in `HOAN THANH` kèm `data\final\douyin\` và URL dashboard.
- File tạm `%TEMP%\cn2yt_start_*.txt` luôn được xóa khi kết thúc. Script không hardcode API key, không đọc/in nội dung `.env` hay cookie.
- Mã thoát khi truyền tham số: thiếu `.venv` → `1`, thiếu `config\config.yaml` hoặc tham số không phải file/link/ID hợp lệ → `2`, dry-run/approve/pipeline lỗi → `1`, thành công hoặc người dùng nhập `N` → `0`.

Biến môi trường tùy chọn `PORT` (mặc định `8765`) đồng bộ cả dashboard và `DASH_URL`:

```powershell
$env:PORT = "8766"
.\START.bat
```

### Tạo shortcut Desktop

```powershell
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path ([Environment]::GetFolderPath("Desktop")) "CN2YT.lnk"))
$lnk.TargetPath = "C:\Users\dinht\Desktop\TOOL\START.bat"
$lnk.WorkingDirectory = "C:\Users\dinht\Desktop\TOOL"
$lnk.IconLocation = "C:\Windows\System32\shell32.dll,137"
$lnk.Save()
```

### Tắt dashboard

- Đóng cửa sổ minimized có tiêu đề `cn2yt-dashboard`, hoặc tìm PID đang listen port rồi dừng:

```powershell
netstat -ano | findstr ":8765 " | findstr LISTENING
taskkill /PID <PID> /T /F
```

### Troubleshooting START.bat

| Hiện tượng | Cách xử lý |
|---|---|
| Port 8765 bị chiếm / dashboard không sẵn sàng sau 20 giây | Đóng tiến trình đang giữ port, hoặc đặt `PORT=8766` (hoặc port trống khác) trước khi chạy `START.bat` |
| Thiếu `.venv` (mã thoát 1) | Tạo venv và cài `requirements.txt` theo mục Cài đặt nhanh |
| Thiếu `config\config.yaml` (mã thoát 2) | Chạy `.\.venv\Scripts\python.exe -m cn2yt init` |
| Python báo lỗi khi chạy | Chạy `.\.venv\Scripts\python.exe -m cn2yt doctor`, sau đó chạy trực tiếp lệnh `batch --dry-run` để xem traceback |
| Kéo-thả file báo không tìm thấy | Kiểm tra đường dẫn còn tồn tại; không kéo thả thư mục; nhập `N` khi được hỏi approve để thoát an toàn |
| Dry-run lỗi | Đọc output phía trên; script không tự approve. Sửa lỗi rồi chạy lại |
| Cửa sổ đóng quá nhanh | Chạy từ PowerShell/cmd để xem đầy đủ output; script có `pause` trước khi thoát |

Kiểm tra nhanh `START.bat` (không cần approve thật, không đụng `.env`/`secrets/`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test_start_bat.ps1
```

---

## Cấu hình chính (`config/config.yaml`)

File mẫu đầy đủ: `config/config.example.yaml`. Các mục chính:

- `app`: workdir, library_dir, log_level, max_videos_per_run, cleanup_after_upload, keep_source.
- `discovery`: keywords, channels, feed_file, min_views, max_age_days, cookies theo platform, sources.
- `downloader` / `douyin`: format, cookies, retries, timeout, cách tải Douyin.
- `editor`: pad/crop/none, 1920x1080, fps, speed, loudnorm, delogo, crf/preset, max_duration_seconds.
- `subtitles`: OCR, mask, burn, verify (chi tiết bên dưới).
- `dubbing`: provider, voice_map, audio_mode, phrase_merge, retry/cache TTS.
- `watermark`: logo/text, vị trí, opacity, scale, safe margin, khung thời gian, CRF/preset.
- `localize` / `youtube`: provider dịch, tokenrouter, OAuth, upload, dry_run, daily_upload_limit.
- `legal`: require_license, allowlist license/uploader.
- `cleanup`: chính sách xóa file trung gian, giữ final, keep_debug_files, numbered_final, retention_days.
- `scheduler`: interval/cron.
- `dashboard`: host/port/refresh_seconds.

Biến môi trường trong `.env` hỗ trợ cú pháp `${TEN_BIEN}` / `${TEN_BIEN:-mặc_định}`. Không commit `.env`, `secrets/`, `config/config.yaml` hay cookie.

### Cấu hình subtitles đầy đủ

```yaml
subtitles:
  enabled: true
  mode: "hardsub"                   # hardsub | softsub | both | auto
  ocr_engine: "rapidocr"            # rapidocr | paddleocr
  ocr_mode: "subtitle_only"         # subtitle_only | full_frame
  ocr_sample_fps: 3
  ocr_region: "bottom"              # tương thích cũ, ưu tiên subtitle_band_ratio
  ocr_bottom_ratio: 0.42
  subtitle_band_ratio: 0.42         # 0.35-0.42 chiều cao dưới content rect
  ocr_band_mode: "ratio"            # ratio | auto
  ocr_preprocess: "clahe"           # clahe | adaptive | none
  ocr_min_confidence: 0.7           # bỏ kết quả OCR dưới ngưỡng
  ocr_temporal_min_frames: 2        # text phải xuất hiện >= 2 frame mẫu
  ocr_max_line_height_ratio: 0.14   # bỏ box quá cao (biển hiệu/background)
  ocr_upscale_min_height_px: 20
  ocr_upscale_factor: 1.5
  ocr_debug: true                   # ghi ocr_debug.json để kiểm tra
  merge_gap_ms: 180
  phrase_merge_enabled: true
  phrase_merge_gap_ms: 400
  phrase_max_chars: 60
  phrase_merge_max_duration_ms: 3000
  target_language: "vi"
  mask_original: true
  mask_mode: "box_blur_feather"     # box_blur_feather | box_blur | color_match | inpaint | auto | box_black | none
  mask_box_height_ratio: 0.16       # fallback khi không có OCR bbox
  mask_box_bottom_margin_ratio: 0.02
  mask_opacity: 1.0
  mask_from_ocr_bbox: true
  mask_bbox_padding_px: 12
  mask_feather_px: 12               # gradient alpha ở mép (8-16px)
  mask_blur_sigma: 12.0
  mask_clamp_max_height_ratio: 0.4
  mask_color_match_opacity: 0.95
  mask_auto_variance_threshold: 240.0
  mask_inpaint_radius: 3            # chỉ dùng khi mask_mode=inpaint
  mask_use_content_rect_fallback: true
  subtitle_placement: "auto"        # auto | content_bottom | letterbox_bottom
  verify_after_burn: true
  verify_sample_frames: 4
  ass_font: "Arial"
  ass_font_size: 48
  ass_primary_color: "&H00FFFFFF"
  ass_outline_color: "&H00000000"
  ass_outline: 3
  ass_shadow: 0
  ass_margin_v: 40
```

### Cấu hình watermark thương hiệu

Watermark là **bước cuối của pipeline edit**, chạy sau hardsub và dubbing, trước khi upload/cleanup. Logo được burn trực tiếp vào video cuối nên có trong `data/final/.../edited.mp4` và `youtube_metadata.json` (trường `watermark`). Video Ready cũ **không bị reprocess tự động**; cấu hình mới chỉ áp dụng cho lần render tiếp theo.

```yaml
watermark:
  enabled: true
  type: "image"                 # image | svg | text
  image_path: "assets/watermark.png"
  position: "bottom_right"      # khuyến nghị top_right/top_left nếu phụ đề nằm dưới
  opacity: 0.75                 # 0..1
  scale: 0.12                   # tỷ lệ chiều rộng watermark so với frame, giữ aspect ratio
  margin_percent: 3             # safe-frame margin theo % cạnh ngắn
  start_seconds: 0
  end_seconds: null             # null = hiển thị toàn bộ video
  text: "cn2yt"                 # fallback khi thiếu logo hoặc SVG không rasterize được
  font_path: ""
  text_color: "#FFFFFF"
  crf: 18
  preset: "veryfast"
```

- `type: image` hỗ trợ PNG trong suốt, JPG, JPEG, WebP; `type: text` tự render chữ bằng Pillow (dùng `font_path` hoặc font hệ thống); `type: svg` cần `cairosvg` để rasterize an toàn.
- Nếu logo thiếu/hỏng hoặc SVG không hỗ trợ, engine dùng `text` fallback nếu `text` không rỗng; nếu tắt fallback (`text: ""`) thì video chuyển `failed` với reason `failed_watermark`.
- Chọn `top_right`/`top_left` nếu phụ đề nằm dưới để không che chữ; `scale` và `margin_percent` luôn được kẹp trong safe frame, giữ đúng tỷ lệ cho cả video ngang và dọc.
- Trước khi chuyển Ready, output được kiểm tra: giữ nguyên resolution/duration/audio stream, FFprobe hợp lệ, full decode thành công, và **visual QA** so sánh frame đầu/giữa/cuối giữa input/output (vùng watermark phải thay đổi rõ, ngoài vùng watermark gần như không đổi). QA fail => không ghi đè output, state `failed_watermark`.
- Dashboard có nút **Watermark** để bật/tắt, upload logo, chọn vị trí, opacity, scale, margin, thời gian hiển thị, text fallback và xem preview trực tiếp; lưu cấu hình sẽ chỉ ghi lại block `watermark:` trong `config/config.yaml`.

---

## 1. Input thông minh (`parse-input` / `/api/parse-input`)

Parser nhận cả một khối text lẫn lộn và trích ra danh sách video chuẩn hóa:

- URL Douyin đầy đủ: `/video/<id>`, `/note/<id>`, `jingxuan?modal_id=<id>`, `iesdouyin.com/share/video/<id>`.
- Link ngắn `v.douyin.com/<code>/`.
- Query `modal_id=...`.
- ID thuần 15-22 chữ số.
- Dòng bảng/log cách nhau bởi tab, dấu `|` hoặc CSV: ID được tìm trong field chứa ID (không bị nhầm số dài trong tiêu đề/metadata), field kế bên được lấy làm `title_hint`/`title`.
- Bỏ qua dòng trống, comment `# ...`, `// ...`, text rác; chuẩn hóa URL; dedupe theo `(platform, video_id)`; dòng không nhận diện được đưa vào `invalid` kèm cảnh báo, không crash.

```powershell
.\.venv\Scripts\python.exe -m cn2yt parse-input --text "https://www.douyin.com/jingxuan?modal_id=7686439532220255488"
.\.venv\Scripts\python.exe -m cn2yt parse-input --file urls.txt --platform douyin
```

Ví dụ dòng bảng được hỗ trợ:

```
7716634663485757689	士兵突击|...	0s	blocked_license
```

---

## 2. Kiến trúc OCR phụ đề & mask mềm

Pipeline hardsub (`cn2yt/subtitles.py`) xử lý theo thứ tự:

1. **Content rect**: tự phát hiện vùng nội dung thực (bỏ black bars/letterbox) bằng `detect_content_rect`.
2. **Subtitle band**: mặc định lấy phần dưới theo `subtitle_band_ratio` của content rect (0.35-0.42); `ocr_band_mode: auto` tìm dải ổn định theo thời gian. `ocr_mode: full_frame` quét toàn bộ content rect.
3. **Sample + tiền xử lý**: lấy mẫu `ocr_sample_fps` (mặc định 3 fps), CLAHE/adaptive/none, upscale ảnh nhỏ; ảnh hưởng bởi offset crop được map chính xác về tọa độ video.
4. **Lọc kết quả OCR thô**:
   - Bỏ box ngoài content rect / subtitle band, box cao bất thường (`ocr_max_line_height_ratio`), watermark, text ít hơn 2 chữ Hán, confidence thấp.
   - Lưu lý do vào `rejected` và tổng hợp `ocr_rejected_reasons` trong `ocr_debug.json`.
5. **Temporal stability**: text/bbox phải xuất hiện ở ít nhất `ocr_temporal_min_frames` frame mẫu gần nhau; loại nhấp nháy đơn frame.
6. **Lọc scene text theo hình học**: gom entry thành dòng, tính median tâm ngang/tâm dọc/chiều cao; loại dòng lệch tâm (`scene_text_not_centered`), lệch vị trí dọc (`scene_text_position`) hoặc quá cao (`scene_text_too_tall`). Biển hiệu/banner nền ổn định không còn bị mask nhầm.
7. **Hardsub song ngữ**: dòng Latin (tiếng Anh...) bị OCR loại vì ít chữ Hán nhưng nằm sát trên/dưới, cùng trục ngang và ổn định theo thời gian với dòng Trung sẽ được gom vào bbox mask. Dòng chữ cảnh/background ở xa không bị gom.
8. **Gom segment**: frame gần giống gom thành cue có `start_ms/end_ms`; `merge_grammar_segments` gom câu theo `phrase_merge_gap_ms`, `phrase_max_chars` và giới hạn `phrase_merge_max_duration_ms` (mặc định 3000ms) để không tạo cue quá dài.
9. **Dịch có bộ nhớ**: `translate_segments_with_memory` tái dùng bản dịch cũ nếu text trùng chuẩn hóa hoặc tương đồng >= 0.95; chỉ gọi LLM cho câu mới/đổi. Kết quả ghi `translation_memory_reused`, provider `memory`/`... +memory`.
10. **Mask theo OCR bbox**: mỗi cue tạo mask từ `segment.bbox` + `mask_bbox_padding_px`, clamp trong content rect và giới hạn chiều cao; box được căn chẵn khi render để tránh lệch crop yuv420p. Nếu không có bbox hợp lệ, dùng fallback hình chữ nhật dưới.
11. **Burn phụ đề**: ASS UTF-8 tiếng Việt, `WrapStyle: 0`, margin trái/phải 60, `subtitle_placement` auto/content_bottom/letterbox_bottom; có thể burn lên vùng content hoặc letterbox.
12. **Verify sau burn**: OCR lại các frame mẫu trong vùng mask; nếu còn chữ Hán thì cảnh báo/fail tùy luồng. Mask box được crop chính xác theo tọa độ đã render.

### Các chế độ mask

| `mask_mode` | Cơ chế | Khi nào dùng |
|---|---|---|
| `box_blur_feather` (mặc định) | Làm mờ vùng mask bằng `gblur` + mask gradient alpha (PNG grayscale qua `alphamerge`) | Khuyến nghị: che mềm, không lộ vệt đen cứng |
| `box_blur` | Làm mờ cứng theo hình chữ nhật | Tương thích cũ |
| `color_match` | Tô màu trung bình vùng lân cận + feather | Nền đồng màu |
| `box_black` | `drawbox` đen đục | Tương thích cũ/debug, dễ lộ ô đen |
| `auto` | Chọn `color_match` hoặc `box_blur_feather` theo variance vùng mask | Nền ít chi tiết |
| `inpaint` | OpenCV inpaint từng frame | **Opt-in**, chậm hơn đáng kể; chỉ dùng khi thật cần |
| `none` | Không mask | Chỉ burn phụ đề, giữ hardsub gốc |

- Mask `box_blur_feather` dùng file PNG tạm trong hệ thống (`tempfile`) và tự dọn sau khi burn, không để rác trong thư mục final.
- `mask_aesthetic_warnings` cảnh báo khi mask vượt content rect, quá nhỏ so với feather hoặc mép cứng.
- `mask_max_height_ratio` được chấp nhận như alias cũ của `mask_clamp_max_height_ratio`.

### Artifact & debug phụ đề

Trong thư mục final/work của video:

- `ocr_debug.json`: content rect, subtitle band, cờ mode, từng frame `entries`/`rejected`/`latin_entries`/`bilingual_boxes`, `rejected_reasons`, segments.
- `segments.json`: text nguồn, bản dịch, confidence, bbox, line_bboxes, effective start/end.
- `subs.zh.srt`, `subs.vi.srt`, `subs.vi.ass`.
- `youtube_metadata.json` object `subtitles` + `mask_fix`: mask mode, OCR mode, memory_reused, verify, audio source, backup, expected text.
- `edited_old_mask.mp4`: backup bản cũ trước rerun (không bị ghi đè nếu đã tồn tại).
- `edited_zh.mp4`: bản sạch đã xác nhận không còn hardsub Trung.

---

## 3. Rerun phụ đề an toàn (`rerun-subtitles`)

Lệnh `rerun-subtitles` dùng để làm lại phụ đề/mask cho video đã có trong `data/final`:

```powershell
# Một video theo STT
.\.venv\Scripts\python.exe -X utf8 -m cn2yt rerun-subtitles --stt 8

# Nhiều STT / khoảng
.\.venv\Scripts\python.exe -X utf8 -m cn2yt rerun-subtitles --stt 5-11
.\.venv\Scripts\python.exe -X utf8 -m cn2yt rerun-subtitles --stt 5,6,7

# Theo video ID, có thể ép text bắt buộc
.\.venv\Scripts\python.exe -X utf8 -m cn2yt rerun-subtitles --video-id 7716634663485757689 --expected-text "还有烧烤呢我们买了"
```

Quy trình:

1. **License gate**: chỉ chạy khi state row không bị `blocked*` và có `license_override` hoặc status `ready`/`uploaded`.
2. **Nguồn sạch**: tải raw gốc bằng Downloader -> Editor tạo bản sạch `edited_zh.mp4`. Nếu tải lỗi, chỉ dùng `edited_zh.mp4` đã tồn tại nếu OCR xác nhận không còn hardsub; **không bao giờ** dùng `edited.mp4` cũ, `edited_old_mask.mp4`, `edited_mask_bug.mp4` làm nguồn sạch.
3. **Backup**: nếu chưa có `edited_old_mask.mp4` thì copy `edited.mp4` sang; các lần sau giữ nguyên backup gốc.
4. **OCR + debug**: chạy pipeline OCR/mask mới, ghi `ocr_debug.json`; với STT 8 bắt buộc tìm thấy câu `还有烧烤呢我们买了`.
5. **Dịch**: dùng memory từ `segments.json` cũ; chỉ gọi API cho câu mới.
6. **Mask + burn + verify**: mask mềm theo bbox, burn ASS, OCR lại frame mẫu; nếu còn chữ Trung thì fail và giữ nguyên output cũ.
7. **Audio**: nếu timeline cũ và mới khớp (width/height/fps/frames/duration) thì mux lại audio lồng tiếng cũ (`reused_old_dub`); nếu lệch timeline thì dubbing lại.
8. **Commit atomic**: chỉ sau khi verify OK mới thay `edited.mp4`, cập nhật `segments.json`, SRT/ASS, `ocr_debug.json`, `youtube_metadata.json`, State DB (`meta["subtitles"]`, `mask_fix`) và tạo lại thumbnail.

### Trạng thái rerun thực tế (STT 5-11)

| STT | Video ID | Kết quả | Segments | Mask | Verify | Ghi chú |
|---|---|---|---:|---|---|---|
| 5 | 7699409515608128138 | OK | 20 | box_blur_feather | OK 12 frame | Đã kiểm tra frame, không còn mask nhầm biển hiệu |
| 6 | 7718790749773752314 | OK | 25 | box_blur_feather | OK | Memory reuse 13, frame đã kiểm tra |
| 7 | 7717469849546542387 | OK | 23 | box_blur_feather | OK | Memory reuse 5, frame đã kiểm tra |
| 8 | 7716634663485757689 | OK | 8 | box_blur_feather | OK 8 frame | Có câu bắt buộc `还有烧烤呢我们买了`; memory reuse 8 |
| 9 | 7719377273777818595 | OK | 23 | box_blur_feather | OK 12 frame | Hardsub song ngữ Trung+Anh: mask che cả 2 dòng, memory reuse 23 |
| 10 | 7709797136350852251 | OK | 22 | box_blur_feather | OK | Biển hiệu nền không bị mask; frame đã kiểm tra |
| 11 | 7712684203371957567 | BLOCKED | 48 (cũ) | box_black (cũ) | — | Không tải được raw: DPAPI cookie + `datacenter_ip_walled`; output cũ và backup được giữ nguyên |

Với STT 11, cần cookie Douyin hợp lệ (export `cookies.txt`, đặt `douyin.cookies_file` hoặc `DOUYIN_COOKIES`) rồi chạy lại lệnh rerun; pipeline không bypass anti-bot/IP wall.

---

## 4. CLI

```powershell
.\.venv\Scripts\python.exe -m cn2yt --help
```

Nhóm lệnh chính:

- `init [--force]`: tạo `config/config.yaml` từ file mẫu.
- `parse-input (--text ... | --file ...) [--platform douyin]`: parse URL/ID/bảng thành JSON.
- `rerun-subtitles (--stt 5-11 | --video-id ...) [--work-root ...] [--expected-text ...]`.
- `run [--once|--daemon] [--limit N] [--no-discover] [--url URL] [--source ...] [--dry-run|--live]`.
- `batch --urls-file FILE [--skip-failed] [--continue-on-error|--stop-on-error] [--dry-run|--live]`.
- `batch-approve (--urls-file FILE | --video-ids ...) [--yes]`: approve license hàng loạt sau khi tự xác minh.
- `cleanup [--source ...] [--video-id ...] [--dry-run] [--retention-days N] [--batch-report FILE]`.
- `crawl --user URL | --collection URL [--json]`: liệt kê video Douyin, không chạy pipeline.
- `subtitle-extract --video FILE [--json]`.
- `subtitle-translate --video FILE [--target vi]`.
- `subtitle-burn --video-in FILE --video-out FILE [--srt ...] [--translated-srt ...] [--target vi]`.
- `dub-test --text ... --out ... [--voice ...] [--auto-gender --audio ...]`, `gender-test --audio ...`, `dub-video --video-in ... --segments ... --out ...`.
- `discover [--json] [--store] [--limit N]`.
- `retry [--limit N]`, `status [--json] [--recent N]`, `list [--status ...] [--limit N] [--json]`.
- `approve KEY`, `reset KEY [--status discovered]`.
- `probe PATH [--json]` (URL http(s) hoặc file media).
- `auth` (OAuth YouTube), `doctor` (kiểm tra môi trường), `dashboard [--port N] [--no-browser]`, `version`.

Ví dụ debug phụ đề thủ công:

```powershell
$env:PYTHONUTF8 = "1"
.\.venv\Scripts\python.exe -X utf8 -m cn2yt subtitle-extract --video "data/final/douyin/<id>/edited_zh.mp4"
.\.venv\Scripts\python.exe -X utf8 -m cn2yt subtitle-translate --video "data/final/douyin/<id>/edited_zh.mp4" --target vi
.\.venv\Scripts\python.exe -X utf8 -m cn2yt subtitle-burn --video-in "data/final/douyin/<id>/edited_zh.mp4" --video-out "data/final/douyin/<id>/edited_vi.mp4" --target vi
```

---

## 5. Dashboard localhost

```powershell
.\.venv\Scripts\python.exe -m cn2yt dashboard                 # http://127.0.0.1:8765
.\.venv\Scripts\python.exe -m cn2yt dashboard --port 9000 --no-browser
```

Giao diện gồm:

- Toolbar lọc trạng thái: **Tất cả, Ready, Partial, Blocked, Failed, Processing**.
- Tìm kiếm theo tiêu đề, video ID, STT, provider dịch, voice, gender, mask mode, OCR mode, URL...
- Sắp xếp: STT, mới cập nhật, tiêu đề A-Z, thời lượng.
- Grid card hiển thị thumbnail, STT/ID, trạng thái, thời lượng, provider/voice/mask; mở modal xem video và chi tiết metadata.
- Modal **Thêm video**: dán text/URL/ID/dòng bảng; bấm **Phân tích** để xem trước entries, cảnh báo trùng, dòng invalid; chọn **Thêm và chạy** hoặc **Thêm không chạy**.
- Nút mở thư mục final trên máy và rerun mask cho video.
- Nút **Watermark**: cấu hình logo/text, vị trí, opacity, kích thước, margin, khung thời gian và preview trước khi render video mới.

### API chính

| Method | Route | Chức năng |
|---|---|---|
| GET | `/` | Trang dashboard |
| GET | `/api/videos?status=&q=&sort=` | Danh sách video đã lọc/sắp xếp; `status` thuộc `all/ready/partial/blocked/failed/processing/blocked_failed/skipped`, `sort` thuộc `stt/stt_desc/time/title/duration`, `q` tối đa 200 ký tự. Mỗi video có `reason_code`, `reason_message`, `action_hint`, `can_approve`, `can_retry_download` |
| GET | `/api/stats` | Thống kê nhanh (`total/ready/partial/processing/blocked_failed/skipped`...) + trạng thái cấu hình cookie Douyin (không lộ nội dung) |
| GET | `/api/videos/{video_id}` | Chi tiết 1 video |
| GET | `/media/{video_id}/edited.mp4` | Stream video final |
| GET | `/media/{video_id}/thumbnail.jpg` | Thumbnail (tự tạo/tự động placeholder) |
| POST | `/api/parse-input` | Parse text/URL/ID, trả `entries` kèm trạng thái dự kiến (`expected_action`, `expected_label`, `needs_approval`...), `invalid`, `duplicates`, `warnings`, `stt_preview` |
| POST | `/api/enqueue` | Thêm video vào hàng đợi; `run=true` chạy nền, `run=false` chỉ thêm State DB, `retry=true` reset video lỗi tải để thử lại. Video `blocked_license` không tự chạy mà trả `needs_approval=true` |
| POST | `/api/videos/{video_id}/approve` | Body `{confirm:true, note?, run_after?}`; chỉ hợp lệ với `blocked_license`, reset state + `license_override=1`; `run_after=true` enqueue chạy lại và trả `run_id` |
| POST | `/api/videos/{video_id}/retry` | Body `{force?:true}`; chỉ hợp lệ với blocked/failed do tải (không phải license), reset state và enqueue chạy lại |
| POST | `/api/run` | Chạy pipeline cho `url`/`text`/`video_ids`/`urls`/`urls_file`; JSON phải là object, `urls` phải là mảng |
| POST | `/api/videos/{video_id}/rerun-mask?reextract=` | Rerun mask bằng segments cũ hoặc OCR lại; thiếu video gốc sạch trả 400; có khóa chống chạy đồng thời (409) |
| POST | `/api/videos/{video_id}/open-folder` | Mở thư mục final (Windows/macOS/Linux) |
| GET | `/api/watermark` | Cấu hình watermark hiện tại + danh sách logo trong `assets/` |
| POST | `/api/watermark/settings` | Cập nhật block `watermark:` trong file config (giữ nguyên các section khác) và áp dụng cho lần render mới |
| POST | `/api/watermark/upload` | Upload logo base64 (`png/jpg/jpeg/webp/svg`, tối đa 3MB) vào `assets/watermark_<hash>.<ext>` |
| GET | `/api/watermark/asset/{filename}` | Trả asset watermark (chỉ file ảnh trong `assets/`, có CSP sandbox) |
| GET | `/api/status/{run_id}` | Tiến độ job nền (`status`, `progress`, `items`, `detail`) |

Dashboard bind `127.0.0.1` mặc định, **không có auth** - chỉ dùng local, không public ra Internet. Giới hạn paste `MAX_PASTE_CHARS=200000`; API trả 400 cho filter/sort/JSON không hợp lệ và 409 cho xung đột trùng/đang chạy.

---

## 6. Batch, cleanup, dubbing và các module khác

### Batch & cleanup

```powershell
# urls.txt: mỗi dòng một URL/ID hoặc dòng bảng
.\.venv\Scripts\python.exe -m cn2yt batch --urls-file urls.txt
.\.venv\Scripts\python.exe -m cn2yt batch --urls-file urls.txt --stop-on-error
.\.venv\Scripts\python.exe -m cn2yt batch-approve --urls-file urls.txt --yes
.\.venv\Scripts\python.exe -m cn2yt cleanup --dry-run
.\.venv\Scripts\python.exe -m cn2yt cleanup --retention-days 7
```

- Batch lưu report trong `data/batch_reports/`, resume được, bỏ qua video đã uploaded/blocked.
- Cleanup chỉ xóa file trung gian theo policy; không xóa `state.sqlite3`, audit log, upload manifests; `keep_debug_files: true` giữ `segments.json`, `dubbing_report.json`, `subs.*` trong final.
- Final mới đặt tên `data/final/<platform>/<STT>__<id>/` khi `numbered_final: true`, mapping ở `data/final/index.json`.

### Dubbing

- `edge`: giọng nam `vi-VN-NamMinhNeural`, nữ `vi-VN-HoaiMyNeural`, tự tăng rate nhẹ cho câu dài.
- Auto gender: `gender_detection.py` dùng `inaSpeechSegmenter` nếu có, fallback pitch.
- Re-align segment, phrase merge, tăng tốc <= 1.15, cho tràn có giới hạn, fade cắt, loudnorm/compressor.
- `audio_mode`: `duck` (audio gốc nhỏ + highpass/lowpass), `replace`, `demucs` (tách vocal, fallback duck nếu thiếu).
- Retry Edge TTS có backoff, voice fallback, cache TTS theo hash; lỗi từng phrase -> status `partial`, chạy lại dùng cache.
- RVC/XTTS là skeleton cấu hình, chưa inference thật; thiếu engine sẽ fallback rõ ràng.

### Douyin downloader

Thứ tự: `yt-dlp` (cookie browser/file) -> `DouyinSolver` -> `avd`. Nếu tất cả fail, state `blocked_douyin_all_strategies_failed`.

```powershell
.\.venv\Scripts\python.exe -m pip install -U yt-dlp DouyinSolver agent-video-downloader
```

- Cookie Chrome/Edge có thể gặp DPAPI/App-Bound Encryption: export `cookies.txt` (Netscape) và trỏ `douyin.cookies_file` hoặc `DOUYIN_COOKIES`.
- Không scrape HTML, không bypass anti-bot/DRM/paid/private. Nếu không tải được, dùng cookie hợp lệ hoặc tải thủ công nội dung bạn có quyền rồi đưa vào `feed_file`.

### YouTube OAuth & upload

- Tải OAuth Desktop JSON về `secrets/client_secret.json`, chạy `python -m cn2yt auth`.
- Mặc định `youtube.dry_run: true`; URL mode luôn dry-run trừ khi có cả `--live` và `youtube.dry_run=false`.
- Hỗ trợ cookies file, PO token provider, phân loại lỗi BOT_CHECK/login/private/age/DRM/quota và dừng an toàn.

### Lập lịch tự động

```powershell
.\.venv\Scripts\python.exe -m cn2yt run --daemon
```

- `scheduler.mode: interval` hoặc `cron` (cần `croniter`).
- Windows Task Scheduler: chạy `scripts/run_once.ps1` với **Start in** = thư mục project.
- cron Linux/macOS: `.venv/bin/python -m cn2yt run --once`.

---

## Chạy video dài & approve batch

- **Không còn giới hạn 60 giây**: `editor.max_duration_seconds: null` (hoặc `0`) xử lý full duration; `editor.speed: 1.0` giữ nguyên timeline gốc để sub/audio không lệch.
- **OCR tối ưu**: mặc định sample `ocr_sample_fps: 1` (1–2 fps), RapidOCR giới hạn cạnh dài 1280 + bỏ cls, cache `ocr_cache.json` theo kích thước/mtime video và cấu hình; cache fps cao hơn dùng lại được cho fps thấp hơn; log tiến độ mỗi 10%.
- **Dịch có resume**: cache `translation_cache.json` trong workdir theo target + text; log tiến độ từng batch; prompt cấm để lại chữ Hán trong bản dịch; hậu xử lý loại bỏ CJK còn sót.
- **Dubbing dài**: TTS cache theo video/segment/speaker/voice/text/rate; Edge TTS có delay giữa request, retry backoff, cooldown tránh hammer; `max_speedup 1.15`, `silence_pad_ms 40`, loudnorm + compressor; `tts_voice_fallback` bị vô hiệu để giữ 1 speaker = 1 voice.
- **Mix audio nhiều phrase**: <=20 phrase dùng một lệnh FFmpeg; >20 phrase chia batch 20 phrase, ghi filter graph vào file và dùng `-/filter_complex` (FFmpeg 9) rồi trộn batch cuối — không vượt giới hạn command line Windows 8191 ký tự.
- **Mask nhiều bbox**: <=30 box dùng filter graph file (`-/filter_complex`) với PNG temp; >30 box dùng OpenCV render mask mềm từng frame rồi pipe raw frame vào FFmpeg burn ASS.
- **Approve batch có xác nhận**:
  ```powershell
  .\.venv\Scripts\python.exe -m cn2yt batch-approve --source douyin --all-waiting --confirm-rights --yes
  .\.venv\Scripts\python.exe -m cn2yt batch-approve --source douyin --ids 7686439532220255488,7711391420342390054 --confirm-rights --yes
  ```
  CLI in cảnh báo pháp lý, yêu cầu `--confirm-rights` cho `--ids/--all-waiting`, ghi audit `license_approved` note `user requested completion; rights confirmed by user`. Dashboard có nút **Approve all waiting** + modal checkbox xác nhận, vẫn giữ Approve từng video; demo IDs bị loại khỏi approve-all.
- **Retry/resume**: stage lỗi (kể cả dubbing `partial` có phrase TTS lỗi) không được đánh dấu ready; chạy lại sẽ dùng OCR/translation/TTS cache và tiếp tục phrase còn thiếu. Khi còn phrase lỗi sau các vòng retry, báo rõ `failed_dubbing` và danh sách phrase trong `dubbing_report.json`.
- **Troubleshooting Edge TTS 1006**: giảm tốc độ request (`tts_request_delay_ms`), tăng `tts_cooldown_seconds`, tránh chạy nhiều video song song; kiểm tra mạng; không đổi voice giữa chừng.

## 7. Vận hành & xử lý lỗi

- **Chống trùng**: khóa `platform:video_id`; video `uploaded`/`blocked_*` không xử lý lại; dashboard chặn enqueue/rerun đồng thời bằng khóa trong tiến trình.
- **Retry**: lỗi tải/upload retry backoff 5 -> 15 -> 60 -> 240 -> 720 phút, tối đa 5 lần; sau đó `retry` thủ công.
- **BOT_CHECK**: fail-fast, state `blocked_bot_check`; không retry vô hạn.
- **Resume**: file đã tải/edit/dịch/TTS được dùng lại.
- **Audit**: bảng `audit` trong SQLite; dry-run ghi manifest `data/upload_manifests/`.
- **Không in secrets**: log/doctor chỉ kiểm tra đường dẫn/tồn tại, không in nội dung cookie/token.

### Lỗi thường gặp

| Hiện tượng | Cách xử lý |
|---|---|
| Bilibili HTTP 412 | Xuất `cookies.txt` khi đã đăng nhập, trỏ `discovery.cookies.bilibili` |
| YouTube BOT_CHECK | Cập nhật yt-dlp, đặt `youtube.cookies_file`, cấu hình PO token; state `blocked_bot_check` |
| YouTube login/private/age/DRM | Không bypass; xử lý theo state `blocked_*` tương ứng |
| `youtube.cookies_file` không tồn tại | Sửa đường dẫn hoặc bỏ trống; `doctor` kiểm tra mà không in nội dung |
| PO token server không kết nối | Chạy provider đúng port hoặc sửa `po_token_provider` |
| Douyin `datacenter_ip_walled` | IP/datacenter bị chặn; dùng cookie hợp lệ/`cookies.txt`, thử mạng khác; không bypass |
| Douyin `Failed to decrypt with DPAPI` | Đóng Chrome, export cookies; hoặc `douyin.cookies_file` / `DOUYIN_COOKIES` |
| Không tải được nguồn sạch khi rerun | Kiểm tra log; nếu vẫn lỗi, giữ nguyên output cũ, báo đúng video bị chặn |
| `TOKENROUTER_API_KEY` chưa đặt | Thêm vào `.env`; fallback Google/none, `localize-test` cảnh báo rõ |
| `client_secret.json` not found | Đặt đúng `youtube.client_secret_file`; tải OAuth Desktop JSON |
| `invalid_grant` / token hết hạn | Chạy lại `python -m cn2yt auth` |
| Upload 403 `quotaExceeded` | Hết quota ngày; giảm `daily_upload_limit`, chờ reset quota (midnight PT) |
| Video bị `blocked_license` | Xác minh quyền rồi `approve`, hoặc thêm license/tác giả vào allowlist |
| OCR nhầm biển hiệu/logo | Kiểm tra `ocr_debug.json` (`rejected_reasons`, `entries`), chỉnh `subtitle_band_ratio`, `ocr_min_confidence`, `ocr_temporal_min_frames`, `ocr_max_line_height_ratio` |
| OCR bỏ sót dòng phụ đề | Tăng `ocr_sample_fps`, giảm `ocr_min_confidence`, kiểm tra band (`auto`/`ratio`), xem frame mẫu |
| Mask còn chữ Trung | Tăng `mask_bbox_padding_px`, kiểm tra `mask_from_ocr_bbox`, xem `post_burn_check.remaining_cjk` |
| Mask quá to/che nền | Giảm padding/feather, dùng `box_blur_feather`, tránh `inpaint` nếu không cần |
| Verify sau burn fail | Rerun lại bằng `rerun-subtitles`/`rerun-mask?reextract=true`; output cũ được giữ nếu rerun fail |
| `failed_watermark` | Kiểm tra logo tồn tại/không trong suốt hoàn toàn, `text` fallback, `position`, `opacity`, `scale` và khung `start_seconds/end_seconds`; xem log QA và `youtube_metadata.json`; video không được chuyển Ready |
| Logo watermark quá nhỏ/che phụ đề | Tăng/giảm `scale`, đổi `position` sang `top_right`/`top_left`, tăng `margin_percent`; cấu hình chỉ áp dụng cho render mới |
| SVG watermark báo không hỗ trợ | Cài `cairosvg` hoặc dùng PNG trong suốt / text fallback |
| Dashboard trả 409 | Video đang có job khác hoặc đã tồn tại trong hàng đợi; chờ job xong hoặc bỏ `run` |
| Dashboard trả 400 | Kiểm tra `status/sort/q` hoặc JSON payload (`urls` phải là mảng) |
| FFmpeg lỗi filter | Chạy `probe`, kiểm tra `delogo` trong khung hình; thử `editor.mode: none` |
| Phụ đề lệch sau khi trim | `trim_start` không tự dịch timestamp phụ đề; tránh kết hợp hai tính năng |
| Tiếng Việt bị lỗi font/encoding console | Đặt `$env:PYTHONUTF8='1'` và chạy `python -X utf8` |

---

## 8. Giới hạn đã biết

- Không có tìm kiếm từ khóa ổn định cho Douyin/Xiaohongshu/Kuaishou (dùng kênh/feed).
- Nguồn YouTube trực tiếp và Douyin phụ thuộc IP/yt-dlp/cookie/PO token; có thể bị chặn và sẽ dừng an toàn.
- Không hỗ trợ DRM, paid content, age gate, private video, livestream; không bypass.
- OCR phụ thuộc chất lượng hình/clip; chữ cách điệu, watermark động, phụ đề nhiều lớp có thể cần chỉnh cấu hình hoặc rerun.
- Mask dạng hình chữ nhật theo bbox nên có thể che một phần nền lân cận; `inpaint` tốn thời gian và không phải lúc nào cũng mượt.
- `delogo` cần tọa độ thủ công; không tự phát hiện watermark.
- Watermark thương hiệu là overlay logo/text tĩnh (không hỗ trợ SVG động/hoạt ảnh); SVG cần `cairosvg`; bước burn re-encode video bằng libx264 nên dung lượng có thể thay đổi; video Ready cũ không tự động được gắn watermark.
- Scale/pad/speed/delogo/mask không đảm bảo vượt qua Reused Content Policy.
- Dry-run mặc định: URL mode luôn dry-run trừ khi có cả `--live` và `youtube.dry_run=false`.
- STT 11 trong bộ test hiện bị chặn tải nguồn gốc (`datacenter_ip_walled` + DPAPI cookie), nên chưa thể rerun mask mềm.

---

## 9. Cấu trúc project

```
TOOL/
├─ cn2yt/                 # package chính
│  ├─ discovery/          # bilibili, youtube (probe/PO token), ytdlp_search, channels, feed
│  ├─ batch.py            # parse urls + batch report
│  ├─ cleanup.py          # cleanup policy, final metadata
│  ├─ crawl.py            # optional DouyinSolver/avd adapter
│  ├─ douyin.py           # DouyinSolver/avd/yt-dlp strategy chain
│  ├─ cli.py              # entrypoint CLI
│  ├─ orchestrator.py     # state machine + batch runner
│  ├─ editor.py           # FFmpeg filter builder + runner
│  ├─ subtitles.py        # OCR, lọc nhiễu, mask mềm, dịch, burn, verify
│  ├─ rerun.py            # pipeline rerun phụ đề an toàn
│  ├─ dubbing.py          # TTS + audio mixing
│  ├─ watermark.py        # burn logo/text watermark + visual QA
│  ├─ link_parser.py      # input thông minh
│  ├─ localizer.py        # dịch + hashtag
│  ├─ dashboard.py        # FastAPI API + media
│  ├─ dashboard_ui.py     # render HTML từ dashboard_assets
│  ├─ dashboard_assets/   # index.html, style.css, components.css, app.js, app_actions.js (offline, không CDN)
│  ├─ uploader.py         # YouTube OAuth + resumable upload
│  ├─ license_gate.py     # kiểm tra giấy phép
│  ├─ state.py            # SQLite state (audit, backoff)
│  └─ ...
├─ assets/
│  └─ watermark.png       # logo watermark mặc định (PNG trong suốt)
├─ config/
│  ├─ config.example.yaml
│  └─ config.yaml         # tạo bởi `init` (KHÔNG commit)
├─ data/                  # work/, final/, batch_reports/, crawl/, logs/, state.sqlite3 (KHÔNG commit)
├─ secrets/               # client_secret.json, cookies (KHÔNG commit)
├─ scripts/               # run_once.ps1, run_daemon.ps1, test_start_bat.ps1
├─ tests/                 # pytest
├─ START.bat              # menu nhanh: dashboard, dán link, kéo-thả link/file
├─ requirements*.txt
└─ README.md
```

---

## 10. Kiểm thử & kiểm tra

```powershell
# Toàn bộ unit/integration tests
.\.venv\Scripts\python.exe -m pytest -q

# Kiểm tra tĩnh
.\.venv\Scripts\python.exe -m pyflakes cn2yt tests

# Kiểm tra môi trường/cấu hình
.\.venv\Scripts\python.exe -m cn2yt doctor
```

Bộ test bao gồm: config/env interpolation, state/backoff/approve, FFmpeg filter plan, hashtag sanitize, license gate, discovery URL parsing, YouTube probe/error classification/BOT_CHECK/redaction, downloader fail-fast, CLI probe/run dry-run/live guard, batch parser/dedupe/resume/stop-on-error, cleanup policy/final metadata/dry-run/retention, TokenRouter request/rate-limit/retry/batch/fallback/truncate/redaction, Douyin strategy fallback/status, parser input thông minh (URL/modal_id/bảng CSV), OCR mask (bbox mapping, lọc scene text, hardsub song ngữ, temporal, feather màu/grayscale, cảnh báo thẩm mỹ, merge duration), dashboard API (enqueue trùng, khóa đồng thời, filter/sort/search, processing, watermark settings/upload/preview), rerun an toàn (license, memory dịch, timeline, giữ output khi thiếu text bắt buộc), watermark (PNG trong suốt, fallback text/SVG, disabled no-op, QA phát hiện overlay vô hình, giữ duration/resolution/audio, video ngang/dọc), và pipeline đầy đủ với thành phần giả.
