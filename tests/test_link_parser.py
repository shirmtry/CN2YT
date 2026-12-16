from __future__ import annotations

import json
from pathlib import Path

from cn2yt.batch import parse_urls_file
from cn2yt.cli import main
from cn2yt.link_parser import parse_video_ids


def test_parse_full_douyin_jingxuan_modal_url() -> None:
    result = parse_video_ids(
        "https://www.douyin.com/jingxuan?modal_id=7686439532220255488"
    )
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["video_id"] == "7686439532220255488"
    assert entry["normalized_url"] == "https://www.douyin.com/video/7686439532220255488"
    assert entry["source"] == "url"
    assert result.invalid == []


def test_parse_direct_video_url() -> None:
    result = parse_video_ids("https://www.douyin.com/video/7716634663485757689")
    assert result.video_ids == ["7716634663485757689"]
    assert result.entries[0]["platform"] == "douyin"


def test_parse_short_url_keeps_short_link() -> None:
    result = parse_video_ids("https://v.douyin.com/abc123/")
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["video_id"] == "abc123"
    assert entry["normalized_url"].startswith("https://v.douyin.com/abc123")


def test_parse_modal_id_only() -> None:
    result = parse_video_ids("modal_id=7716634663485757689")
    assert len(result.entries) == 1
    assert result.entries[0]["video_id"] == "7716634663485757689"
    assert result.entries[0]["source"] == "modal_id"


def test_parse_raw_19_digit_id() -> None:
    result = parse_video_ids("7686439532220255488")
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["video_id"] == "7686439532220255488"
    assert entry["source"] == "raw_id"
    assert entry["normalized_url"] == "https://www.douyin.com/video/7686439532220255488"


def test_parse_tab_separated_log_row() -> None:
    line = "7686439532220255488\t士兵突击|test\t0s\tblocked_license\tnote"
    result = parse_video_ids(line)
    assert len(result.entries) == 1
    entry = result.entries[0]
    assert entry["video_id"] == "7686439532220255488"
    assert entry["source"] == "table_row"
    assert entry["title_hint"] == "士兵突击"


def test_parse_mixed_lines_comments_blank_garbage_and_dedupe() -> None:
    text = "\n".join(
        [
            "# comment",
            "",
            "https://www.douyin.com/jingxuan?modal_id=7686439532220255488",
            "https://www.douyin.com/video/7686439532220255488",
            "https://v.douyin.com/abc123/",
            "7716634663485757689\t士兵突击|abc\t0s\tblocked_license",
            "Video 7712684203371957567 la video hay",
            "rac rac khong co id",
            "https://v.douyin.com/abc123",
            "// another comment",
        ]
    )
    result = parse_video_ids(text)
    ids = result.video_ids
    # jingxuan modal + direct video cung ID -> dedupe; short link trung -> dedupe
    assert ids == [
        "7686439532220255488",
        "abc123",
        "7716634663485757689",
        "7712684203371957567",
    ]
    assert result.duplicates == 2
    assert len(result.invalid) == 1
    assert "rac rac" in result.invalid[0]["raw"]
    assert result.invalid[0]["line_number"] == 8


def test_parse_garbage_does_not_crash() -> None:
    result = parse_video_ids("!!! ??? \n https://example.com/no-id \n 12345")
    assert result.entries == []
    assert len(result.invalid) == 3


def test_parse_empty_text() -> None:
    result = parse_video_ids("")
    assert result.entries == []
    assert result.invalid == []
    assert result.duplicates == 0


def test_cli_parse_input_text_and_file(tmp_path: Path, capsys) -> None:
    code = main(
        [
            "parse-input",
            "--text",
            "7686439532220255488\t士兵突击\t0s\nrac",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["entries"][0]["video_id"] == "7686439532220255488"
    assert payload["invalid"][0]["raw"] == "rac"

    paste = tmp_path / "paste.txt"
    paste.write_text(
        "https://www.douyin.com/jingxuan?modal_id=7716634663485757689\n",
        encoding="utf-8",
    )
    code = main(["parse-input", "--file", str(paste)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["video_ids"] == ["7716634663485757689"]


def test_parse_table_row_ignores_long_numbers_in_metadata() -> None:
    line = "7716634663485757689\t士兵突击|2026121612345678901\t0s\tblocked\tid=7686439532220255488"
    result = parse_video_ids(line)
    assert result.video_ids == ["7716634663485757689"]
    assert result.entries[0]["source"] == "table_row"
    assert result.entries[0]["title_hint"] == "士兵突击"
    assert result.entries[0]["title"] == "士兵突击"


def test_parse_csv_row_and_missing_named_title() -> None:
    result = parse_video_ids(
        '7716634663485757689,"视频, hay",60s,ready\n'
        "id,title,status\n"
    )
    assert result.video_ids == ["7716634663485757689"]
    assert result.entries[0]["source"] == "table_row"
    assert result.entries[0]["title_hint"] == "视频"
    assert len(result.invalid) == 1


def test_parse_platform_mismatch_rejected_by_batch_parser(tmp_path: Path) -> None:
    import pytest

    from cn2yt.batch import BatchFileError

    path = tmp_path / "urls.txt"
    path.write_text(
        "https://www.douyin.com/video/7716634663485757689\n", encoding="utf-8"
    )
    with pytest.raises(BatchFileError):
        parse_urls_file(path, "youtube")


def test_batch_parse_urls_file_accepts_table_rows_and_dedupes(tmp_path: Path) -> None:
    path = tmp_path / "urls.txt"
    path.write_text(
        "# log table\n"
        "7686439532220255488\t士兵突击\t0s\tblocked_license\n"
        "https://www.douyin.com/jingxuan?modal_id=7686439532220255488\n"
        "https://v.douyin.com/abc123/\n",
        encoding="utf-8",
    )
    items, duplicates = parse_urls_file(path, "douyin")
    assert [item.video_id for item in items] == ["7686439532220255488", "abc123"]
    assert duplicates == 1
    assert all(item.source == "douyin" for item in items)
