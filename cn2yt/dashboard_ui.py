from __future__ import annotations

from pathlib import Path

from .runtime_paths import resource_path

_ASSETS_DIR = resource_path("cn2yt", "dashboard_assets")
if not _ASSETS_DIR.is_dir():
    _ASSETS_DIR = Path(__file__).with_name("dashboard_assets")


def _read_asset(name: str) -> str:
    return (_ASSETS_DIR / name).read_text(encoding="utf-8")


def render_page(refresh_seconds: int = 5) -> str:
    refresh_ms = max(1000, int(refresh_seconds) * 1000)
    html = _read_asset("index.html")
    css = "\n".join(
        [
            _read_asset("style.css"),
            _read_asset("components.css"),
        ]
    )
    js = "\n".join(
        [
            _read_asset("app.js"),
            _read_asset("app_actions.js"),
        ]
    )
    js = js.replace("__REFRESH_MS__", str(refresh_ms))
    html = html.replace("<!--__STYLE__-->", f"<style>\n{css}\n</style>")
    html = html.replace(
        "<!--__SCRIPTS__-->",
        f"<script>\n{js}\n</script>",
    )
    return html
