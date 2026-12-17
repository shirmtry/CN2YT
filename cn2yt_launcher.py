from __future__ import annotations

import sys


def _run_ytdlp_subprocess() -> int | None:
    argv = sys.argv[1:]
    if len(argv) >= 2 and argv[0] == "-m" and argv[1] == "yt_dlp":
        from yt_dlp import main as yt_dlp_main

        result = yt_dlp_main(argv[2:])
        return int(result or 0)
    return None


if __name__ == "__main__":
    frozen_rc = _run_ytdlp_subprocess()
    if frozen_rc is not None:
        raise SystemExit(frozen_rc)
    from cn2yt.launcher import main

    raise SystemExit(main())
