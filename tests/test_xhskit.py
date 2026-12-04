"""Comprehensive unit and macOS Apple Vision integration tests for `xhskit`."""

from __future__ import annotations

import io
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from xhskit.cli import (
    execute_fetch,
    main,
    parse_stdin_fetch_inputs,
    run_doctor_checks,
    run_init_command,
)
from xhskit.config import DEFAULT_COLLECTION_NAME, load_config
from xhskit.fetcher import (
    XhsError,
    _format_publish_date,
    download_note_images,
    extract_note_id_from_url,
    extract_xhs_url,
    fetch_note_metadata,
    parse_note_html,
)
from xhskit.formatter import (
    build_slide_contents,
    classify_primary_content,
    extract_hashtags,
    normalize_hashtags_for_markdown,
    render_note_markdown,
    strip_hashtags_and_whitespace,
)
from xhskit.ocr import (
    collect_ocr_targets,
    locate_vision_ocr_swift_source,
    parse_vision_ocr_stdout,
    resolve_macos_sdk,
    run_vision_ocr,
)

WEBP_STUB = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16
PNG_STUB = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _make_mobile_html(
    *,
    note_id: str = "6b119664000000000401bf7e",
    title: str = "测试小红书长图卡片",
    desc: str = "#人工智能[话题]# #单细胞#",
    author: str = "科研测试号",
    time_ms: int = 1796360000000,
    note_type: str = "normal",
    images: list[str] | None = None,
    video: dict[str, object] | None = None,
) -> str:
    img_list = [
        {"urlDefault": u}
        for u in (
            images
            if images is not None
            else [
                "http://sns-webpic-qc.xhscdn.com/20261204/slide1!nd_dft_wlteh_webp_3",
                "//sns-webpic-qc.xhscdn.com/20261204/slide2!nd_dft_wlteh_webp_3",
            ]
        )
    ]
    note_data: dict[str, object] = {
        "noteId": note_id,
        "title": title,
        "desc": desc,
        "type": note_type,
        "time": time_ms,
        "user": {"nickName": author},
        "imageList": img_list,
    }
    if video is not None:
        note_data["video"] = video
    state = {"noteData": {"data": {"noteData": note_data}}}
    raw_json = json.dumps(state, ensure_ascii=False)
    # Inject a bare JS `undefined` field outside strings to verify safe JS->JSON sanitization
    raw_js = raw_json[:-1] + ', "extraUndefined": undefined}'
    return f"<html><head></head><body><script>window.__INITIAL_STATE__={raw_js}</script></body></html>"


def test_extract_xhs_url_domains_and_profile_paths() -> None:
    snippet = (
        "78 摇滚生物发布了一篇小红书笔记，快来看吧！ 😆 "
        "http://xhslink.com/a/AbCdEf1234，复制本条信息，打开【小红书】App查看精彩内容！"
    )
    assert extract_xhs_url(snippet) == "http://xhslink.com/a/AbCdEf1234"
    assert extract_xhs_url("分享短链 https://xhslink.cn/o/XyZ987！") == "https://xhslink.cn/o/XyZ987"
    assert (
        extract_xhs_url("Check https://www.rednote.com/explore/6b119664000000000401bf7e?xsec_token=T1。")
        == "https://www.rednote.com/explore/6b119664000000000401bf7e?xsec_token=T1"
    )

    full_url = (
        "https://www.xiaohongshu.com/discovery/item/6b119664000000000401bf7e"
        "?source=webshare&xsec_token=ABC_123-xyz=&xsec_source=pc_share。"
    )
    assert extract_xhs_url(full_url).endswith("xsec_source=pc_share")
    assert extract_note_id_from_url(full_url) == "6b119664000000000401bf7e"

    profile_note_url = (
        "https://www.xiaohongshu.com/user/profile/5f123456000000000100abcd/"
        "6b119664000000000401bf7e?xsec_token=TOK&xsec_source=pc_user"
    )
    assert extract_xhs_url(profile_note_url) == profile_note_url
    assert extract_note_id_from_url(profile_note_url) == "6b119664000000000401bf7e"
    # Bare author profile URL without a note_id segment must not mistake author_id for note_id
    assert extract_note_id_from_url("https://www.xiaohongshu.com/user/profile/5f123456000000000100abcd") == ""

    with pytest.raises(XhsError) as exc_info:
        extract_xhs_url("这是一段普通聊天，链接是 https://mp.weixin.qq.com/s/test")
    assert exc_info.value.error_code == "invalid_url"


def test_shortlink_resolution_and_initial_state_parsing_preserves_literal_undefined() -> None:
    html = _make_mobile_html(
        desc="Value is undefined in JS, not null! #前端[话题]#",
    )

    def fake_http_get(url: str, timeout: float, ua: str) -> tuple[int, str, str]:
        assert url == "http://xhslink.com/a/xyz987"
        resolved = (
            "https://www.xiaohongshu.com/discovery/item/6b119664000000000401bf7e"
            "?xsec_token=VALID_TOKEN_123&xsec_source=app_share"
        )
        return 200, resolved, html

    meta = fetch_note_metadata("分享 http://xhslink.com/a/xyz987，速看", http_get=fake_http_get)
    assert meta.note_id == "6b119664000000000401bf7e"
    assert meta.title == "测试小红书长图卡片"
    assert meta.author == "科研测试号"
    assert meta.note_type == "normal"
    assert meta.video_url is None
    assert "undefined in JS" in meta.desc
    assert meta.canonical_url == "https://www.xiaohongshu.com/discovery/item/6b119664000000000401bf7e"
    assert len(meta.image_urls) == 2
    assert all(u.startswith("https://") for u in meta.image_urls)


def test_desktop_note_detail_map_fallback_parsing() -> None:
    nid = "6afa61a6000000002501fd1f"
    desktop_state = {
        "note": {
            "noteDetailMap": {
                nid: {
                    "note": {
                        "noteId": nid,
                        "title": "桌面端结构解析测试",
                        "desc": "桌面端正文内容",
                        "time": 1794800000000,
                        "user": {"nickname": "桌面作者"},
                        "imageList": [{"infoList": [{"imageScene": "WB_DFT", "url": "//ci.xiaohongshu.com/1.webp"}]}],
                    }
                }
            }
        }
    }
    html = f"<script>window.__INITIAL_STATE__ = {json.dumps(desktop_state)};</script>"
    meta = parse_note_html(
        html,
        input_url=f"https://www.xiaohongshu.com/explore/{nid}?xsec_token=tok1",
    )
    assert meta.note_id == nid
    assert meta.author == "桌面作者"
    assert meta.image_urls == ["https://ci.xiaohongshu.com/1.webp"]


def test_expired_xsec_token_and_captcha_return_clean_structured_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Missing/expired xsec_token -> empty noteData / unavailable message -> token_expired
    expired_html = (
        "<html><body><div>当前笔记暂时无法浏览</div>"
        '<script>window.__INITIAL_STATE__={"noteData":{"data":{"noteData":{}}}}</script></body></html>'
    )
    with pytest.raises(XhsError) as exp_err:
        parse_note_html(
            expired_html,
            input_url="https://www.xiaohongshu.com/explore/6b119664000000000401bf7e?xsec_token=OLD",
            resolved_url="https://www.xiaohongshu.com/404?error_code=300031",
        )
    assert exp_err.value.error_code == "token_expired"

    # Expired profile-note URL redirected back to bare profile page -> token_expired
    with pytest.raises(XhsError) as prof_err:
        parse_note_html(
            "<html><body>profile</body></html>",
            input_url="https://www.xiaohongshu.com/user/profile/5f123456000000000100abcd/6b119664000000000401bf7e?xsec_token=OLD",
            resolved_url="https://www.xiaohongshu.com/user/profile/5f123456000000000100abcd",
        )
    assert prof_err.value.error_code == "token_expired"

    # 2. Anti-bot / CAPTCHA challenge -> challenge_blocked (never bypassed!)
    captcha_html = "<html><body>访问频繁，请完成滑动验证</body></html>"
    with pytest.raises(XhsError) as cap_err:
        parse_note_html(
            captcha_html,
            input_url="https://www.xiaohongshu.com/explore/6b119664000000000401bf7e?xsec_token=TOK",
            resolved_url="https://www.xiaohongshu.com/website-login/captcha?verifyUuid=123",
            status_code=461,
        )
    assert cap_err.value.error_code == "challenge_blocked"

    # 3. Verify CLI `xhskit fetch --json` returns non-zero exit code + structured JSON error
    def mock_fail_fetch(*args: object, **kwargs: object) -> object:
        raise cap_err.value

    monkeypatch.setattr("xhskit.cli.execute_fetch", mock_fail_fetch)
    cfg_file = tmp_path / "config.toml"
    rc = main(["--config", str(cfg_file), "fetch", "https://xhslink.com/a/blocked", "--json"])
    assert rc == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False
    assert out["error_code"] == "challenge_blocked"


def test_primary_content_slides_threshold_long_card_and_obsidian_hashtags() -> None:
    raw_caption = (
        "  简短引子，参考 https://example.com/docs#install 详见长图！  "
        "#大模型[话题]##AI Agent[话题]# #单细胞# #AIAgent #大模型[话题]#  \n"
    )
    stripped = strip_hashtags_and_whitespace(raw_caption)
    assert stripped == "简短引子，参考https://example.com/docs#install详见长图！"
    assert len(stripped) < 80

    tags = extract_hashtags(raw_caption)
    assert tags == ["大模型", "AI Agent", "单细胞", "AIAgent"]

    norm_body = normalize_hashtags_for_markdown(raw_caption)
    assert "[话题]#" not in norm_body
    assert "#大模型 #AI_Agent #单细胞 #AIAgent #大模型" in norm_body
    assert "https://example.com/docs#install" in norm_body

    # < 80 caption chars + >= 120 OCR chars => primary_content == "slides"
    assert classify_primary_content(raw_caption, 120) == "slides"
    # < 80 caption chars + < 120 OCR chars => primary_content == "text"
    assert classify_primary_content(raw_caption, 95) == "text"
    # >= 80 caption chars + >= 120 OCR chars => primary_content == "text"
    long_caption = "这是一段超过八十个字的详细笔记正文内容。" * 6 + " #标签[话题]#"
    assert len(strip_hashtags_and_whitespace(long_caption)) >= 80
    assert classify_primary_content(long_caption, 500) == "text"

    note = parse_note_html(
        _make_mobile_html(desc=raw_caption),
        input_url="https://www.xiaohongshu.com/explore/6b119664000000000401bf7e?xsec_token=T",
    )
    long_slide_ocr = "这是一张包含超过八十个有效汉字的小红书长文知识卡片内容，用于测试长文卡片自动标记逻辑是否准确触发。" * 3
    short_slide_ocr = "封面短标题"
    slides = build_slide_contents(
        [
            "./_assets/6b119664000000000401bf7e/slide_01.webp",
            "./_assets/6b119664000000000401bf7e/slide_02.webp",
        ],
        [long_slide_ocr, short_slide_ocr],
    )
    assert slides[0].is_long_card is True
    assert slides[1].is_long_card is False

    rendered = render_note_markdown(note, slides, fetched_at="2026-12-04T14:20:00+08:00")
    assert rendered.primary_content == "slides"
    assert rendered.tags == ["大模型", "AI Agent", "单细胞", "AIAgent"]
    assert 'note_type: "normal"' in rendered.markdown
    assert 'tags: ["大模型", "AI Agent", "单细胞", "AIAgent"]' in rendered.markdown
    assert 'primary_content: "slides"' in rendered.markdown
    assert 'source: "xiaohongshu"' in rendered.markdown
    assert 'note_id: "6b119664000000000401bf7e"' in rendered.markdown
    assert "> 提示：核心长文位于下方「配图与长图文字逐页提取」区。" in rendered.markdown
    assert "## 1. 笔记配文正文" in rendered.markdown
    assert "[话题]#" not in rendered.markdown
    assert "#大模型 #AI_Agent #单细胞 #AIAgent" in rendered.markdown
    assert "## 2. 配图与长图文字逐页提取" in rendered.markdown
    assert "### 图 1/2（长文卡片）" in rendered.markdown
    assert "### 图 2/2\n" in rendered.markdown
    assert "carousel" not in rendered.markdown


def test_video_note_parsing_stream_url_and_markdown_rendering(tmp_path: Path) -> None:
    stream_url = "https://sns-video-bd.xhscdn.com/stream/110/258/demo_master.mp4"
    html = _make_mobile_html(
        note_id="6c229664000000000401aaaa",
        title="实验室自动化流程演示",
        desc="仪器实拍演示 #实验室自动化[话题]#",
        note_type="video",
        images=["https://ci.xiaohongshu.com/cover1.webp"],
        video={
            "media": {
                "stream": {
                    "h264": [{"masterUrl": stream_url}],
                }
            }
        },
    )

    def fake_http_get(url: str, timeout: float, ua: str) -> tuple[int, str, str]:
        return 200, "https://www.xiaohongshu.com/discovery/item/6c229664000000000401aaaa?xsec_token=OK", html

    downloaded_urls: list[str] = []

    def fake_img_get(url: str, timeout: float, ua: str) -> tuple[bytes, str]:
        downloaded_urls.append(url)
        return WEBP_STUB, "image/webp"

    cfg = load_config(home=tmp_path / "home", env={}, archive_dir=tmp_path / "archive_mock")
    res = execute_fetch(
        "https://xhslink.com/a/videodemo",
        cfg=cfg,
        save=True,
        no_ocr=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
    )

    assert res["ok"] is True
    assert res["note_type"] == "video"
    assert res["video_url"] == stream_url
    assert res["tags"] == ["实验室自动化"]
    # Only the cover image was downloaded; video stream is NEVER downloaded
    assert downloaded_urls == ["https://ci.xiaohongshu.com/cover1.webp"]
    md = res["markdown"]
    assert 'note_type: "video"' in md
    assert "类型：视频笔记（已归档封面与配文，视频未下载" in md
    assert "配图：1 张" not in md
    assert "## 2. 视频封面与文字提取" in md
    assert "### 视频封面" in md
    assert "![视频封面](./_assets/6c229664000000000401aaaa/slide_01.webp)" in md


def test_fixed_asia_shanghai_publish_date_independent_of_local_tz(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-11-20 18:00:00 UTC == 2026-11-21 02:00:00 Asia/Shanghai (UTC+8)
    ts_ms = 1795197600 * 1000
    monkeypatch.setenv("TZ", "UTC")
    assert _format_publish_date(ts_ms) == "2026-11-21"
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    assert _format_publish_date(ts_ms) == "2026-11-21"


def test_graceful_ocr_degradation_non_macos_and_missing_binary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    html = _make_mobile_html(
        note_id="6d339664000000000401bbbb",
        title="跨平台无OCR降级测试",
        desc="正文依然完整保存 #跨平台[话题]#",
        images=["https://ci.xiaohongshu.com/img1"],
    )

    def fake_http_get(url: str, timeout: float, ua: str) -> tuple[int, str, str]:
        return 200, "https://www.xiaohongshu.com/discovery/item/6d339664000000000401bbbb?xsec_token=OK", html

    def fake_img_get(url: str, timeout: float, ua: str) -> tuple[bytes, str]:
        return WEBP_STUB, "image/webp"

    # 1. Missing OCR binary on darwin: must NOT invoke swiftc, must save note + image cleanly
    cfg_missing = load_config(
        home=tmp_path / "home1",
        env={},
        archive_dir=tmp_path / "arch1",
        ocr_bin=tmp_path / "nonexistent-vision-ocr",
    )
    monkeypatch.setattr("xhskit.cli.sys.platform", "darwin")
    res_missing = execute_fetch(
        "http://xhslink.com/a/degrade1",
        cfg=cfg_missing,
        save=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
    )
    assert res_missing["ok"] is True
    assert res_missing["ocr"]["enabled"] is False
    assert res_missing["ocr"]["reason"] == "ocr_binary_missing"
    assert Path(res_missing["saved_path"]).is_file()
    assert (cfg_missing.collection_dir / "_assets" / "6d339664000000000401bbbb" / "slide_01.webp").is_file()

    # 2. Non-macOS (Linux): degrades cleanly with reason == "unsupported_platform"
    cfg_linux = load_config(
        home=tmp_path / "home2",
        env={},
        archive_dir=tmp_path / "arch2",
    )
    monkeypatch.setattr("xhskit.cli.sys.platform", "linux")
    res_linux = execute_fetch(
        "http://xhslink.com/a/degrade2",
        cfg=cfg_linux,
        save=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
    )
    assert res_linux["ok"] is True
    assert res_linux["ocr"]["enabled"] is False
    assert res_linux["ocr"]["reason"] == "unsupported_platform"
    assert Path(res_linux["saved_path"]).is_file()
    assert "未启用 OCR" in res_linux["markdown"]


def test_per_image_fault_tolerance_downloads_and_ocr_timeouts(tmp_path: Path) -> None:
    # 1. Partial image failure: slide 2 fails, slides 1 & 3 + note succeed with accurate OCR mapping
    html = _make_mobile_html(
        note_id="6e449664000000000401cccc",
        title="单图容错测试",
        desc="部分图片失败不影响全文归档",
        images=[
            "https://ci.xiaohongshu.com/s1",
            "https://ci.xiaohongshu.com/s2_broken",
            "https://ci.xiaohongshu.com/s3",
        ],
    )

    def fake_http_get(url: str, timeout: float, ua: str) -> tuple[int, str, str]:
        return 200, "https://www.xiaohongshu.com/discovery/item/6e449664000000000401cccc?xsec_token=OK", html

    def partial_img_get(url: str, timeout: float, ua: str) -> tuple[bytes, str]:
        if "broken" in url:
            raise TimeoutError("CDN read timed out")
        return WEBP_STUB, "image/webp"

    fake_ocr = tmp_path / "fake-ocr"
    fake_ocr.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ocr.chmod(0o755)

    def per_image_ocr_runner(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        target_path = cmd[-1]
        text = "第一页文字" if "slide_01" in target_path else "第三页文字"
        payload = {
            "ok": True,
            "version": "0.1.0",
            "results": [{"path": target_path, "ok": True, "text": text, "lines": [], "error": None}],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload, ensure_ascii=False), stderr="")

    cfg = load_config(
        home=tmp_path / "home",
        env={},
        archive_dir=tmp_path / "archive_partial",
        ocr_bin=fake_ocr,
    )
    res = execute_fetch(
        "http://xhslink.com/a/partial",
        cfg=cfg,
        save=True,
        http_get=fake_http_get,
        image_getter=partial_img_get,
        ocr_runner=per_image_ocr_runner,
    )
    assert res["ok"] is True
    assert res["failed_images"] == 1
    assert res["slides"][0]["download_ok"] is True
    assert res["slides"][0]["ocr_text"] == "第一页文字"
    assert res["slides"][1]["download_ok"] is False
    assert "CDN read timed out" in res["slides"][1]["download_error"]
    assert res["slides"][2]["download_ok"] is True
    assert res["slides"][2]["ocr_text"] == "第三页文字"

    # 2. Total image failure: note caption still saves, and ZERO orphaned `_assets/` directories remain!
    all_fail_dir = tmp_path / "archive_all_fail"
    cfg_fail = load_config(home=tmp_path / "home", env={}, archive_dir=all_fail_dir, ocr_bin=fake_ocr)

    def always_fail_img(url: str, timeout: float, ua: str) -> tuple[bytes, str]:
        raise OSError("HTTP 403 Forbidden")

    res_all_fail = execute_fetch(
        "http://xhslink.com/a/allfail",
        cfg=cfg_fail,
        save=True,
        http_get=fake_http_get,
        image_getter=always_fail_img,
        ocr_runner=per_image_ocr_runner,
    )
    assert res_all_fail["ok"] is True
    assert Path(res_all_fail["saved_path"]).is_file()
    assert not (cfg_fail.collection_dir / "_assets" / "6e449664000000000401cccc").exists()
    assert not (cfg_fail.collection_dir / "_assets").exists()

    # 3. Per-image OCR timeout isolation in `run_vision_ocr`
    p1 = tmp_path / "p1.webp"
    p2 = tmp_path / "p2_hang.webp"
    p3 = tmp_path / "p3.webp"
    for p in (p1, p2, p3):
        p.write_bytes(WEBP_STUB)

    recorded_timeouts: list[object] = []

    def timeout_on_p2_runner(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        recorded_timeouts.append(kwargs.get("timeout"))
        img = cmd[-1]
        if "p2_hang" in img:
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=12.5)
        payload = {
            "ok": True,
            "version": "0.1.0",
            "results": [{"path": img, "ok": True, "text": f"OK:{Path(img).stem}", "lines": [], "error": None}],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")

    ocr_items = run_vision_ocr([p1, p2, p3], ocr_bin=fake_ocr, per_image_timeout=12.5, runner=timeout_on_p2_runner)
    assert recorded_timeouts == [12.5, 12.5, 12.5]
    assert [x.ok for x in ocr_items] == [True, False, True]
    assert ocr_items[0].text == "OK:p1"
    assert "timed out after 12.5s" in (ocr_items[1].error or "")
    assert ocr_items[2].text == "OK:p3"


def test_four_layer_config_precedence_and_init_wxkit_sharing(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    # Layer 1: generic defaults
    c1 = load_config(home=fake_home, env={})
    assert c1.archive_dir == fake_home / ".local" / "share" / "xhskit"
    assert c1.collection_name == DEFAULT_COLLECTION_NAME
    assert c1.refresh_wxkit_index is False

    # Layer 2: config.toml overrides defaults
    cfg_path = fake_home / ".config" / "xhskit" / "config.toml"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(
        'archive_dir = "/tmp/toml_archive"\n'
        'collection_name = "自定义收藏"\n'
        "refresh_wxkit_index = true\n",
        encoding="utf-8",
    )
    c2 = load_config(home=fake_home, env={})
    assert c2.archive_dir == Path("/tmp/toml_archive")
    assert c2.collection_name == "自定义收藏"
    assert c2.refresh_wxkit_index is True

    # Layer 3: XHSKIT_* env overrides config.toml
    c3 = load_config(
        home=fake_home,
        env={
            "XHSKIT_ARCHIVE_DIR": "/tmp/env_archive",
            "XHSKIT_REFRESH_WXKIT_INDEX": "false",
        },
    )
    assert c3.archive_dir == Path("/tmp/env_archive")
    assert c3.refresh_wxkit_index is False

    # Layer 4: explicit CLI arg overrides env
    c4 = load_config(
        home=fake_home,
        env={"XHSKIT_ARCHIVE_DIR": "/tmp/env_archive"},
        archive_dir=tmp_path / "cli_archive",
    )
    assert c4.archive_dir == tmp_path / "cli_archive"

    # `xhskit init`: auto-detects `~/.config/wxkit/config.toml` `archive_dir` for unified search
    init_home = tmp_path / "init_home"
    shared_vault = tmp_path / "shared_vault"
    wx_cfg = init_home / ".config" / "wxkit" / "config.toml"
    wx_cfg.parent.mkdir(parents=True)
    wx_cfg.write_text(f'archive_dir = "{shared_vault}"\n', encoding="utf-8")

    init_res = run_init_command(home=init_home, env={})
    assert init_res["ok"] is True
    assert init_res["config_written"] is True
    assert init_res["mode"] == "0600"
    assert init_res["shared_with_wxkit"] is True
    assert init_res["refresh_wxkit_index"] is True
    assert Path(init_res["archive_dir"]) == shared_vault
    assert (shared_vault / "content" / DEFAULT_COLLECTION_NAME).is_dir()
    written_cfg = Path(init_res["config_path"])
    assert stat.S_IMODE(written_cfg.stat().st_mode) == 0o600

    # Re-running `init` without `--force` preserves existing config untouched
    init_again = run_init_command(home=init_home, env={})
    assert init_again["config_written"] is False

    # `--no-share-wxkit --force` switches cleanly to isolated `~/.local/share/xhskit`
    isolated = run_init_command(home=init_home, env={}, share_wxkit=False, force=True)
    assert isolated["shared_with_wxkit"] is False
    assert isolated["refresh_wxkit_index"] is False
    assert Path(isolated["archive_dir"]) == init_home / ".local" / "share" / "xhskit"


def test_save_flow_wxkit_alignment_and_mismatch_protection(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    archive_root = tmp_path / "archive_mock"

    # Seed matching wxkit config + fake wxkit binary so alignment succeeds hermetically on any OS
    wx_cfg = fake_home / ".config" / "wxkit" / "config.toml"
    wx_cfg.parent.mkdir(parents=True)
    wx_cfg.write_text(f'archive_dir = "{archive_root}"\n', encoding="utf-8")
    fake_wxkit_bin = fake_home / ".local" / "bin" / "wxkit"
    fake_wxkit_bin.parent.mkdir(parents=True)
    fake_wxkit_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_wxkit_bin.chmod(0o755)

    fake_ocr_bin = tmp_path / "fake-ocr"
    fake_ocr_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ocr_bin.chmod(0o755)

    cfg = load_config(
        home=fake_home,
        env={},
        archive_dir=archive_root,
        refresh_wxkit_index=True,
        ocr_bin=fake_ocr_bin,
    )

    # Pre-seed an unrelated note with the SAME date + title to prove it is NEVER overwritten
    coll_dir = cfg.collection_dir
    coll_dir.mkdir(parents=True)
    unrelated_md = coll_dir / "2026-11-21-测试小红书长图卡片.md"
    unrelated_md.write_text('---\nnote_id: "000011112222333344445555"\n---\n旧笔记不可覆盖\n', encoding="utf-8")

    html = _make_mobile_html(
        note_id="6b119664000000000401bf7e",
        title="测试小红书长图卡片",
        desc="#科研#",
        time_ms=1795230000000,  # 2026-11-21 in Asia/Shanghai
        images=["https://ci.xiaohongshu.com/img1", "https://ci.xiaohongshu.com/img2"],
    )

    def fake_http_get(url: str, timeout: float, ua: str) -> tuple[int, str, str]:
        return 200, "https://www.xiaohongshu.com/discovery/item/6b119664000000000401bf7e?xsec_token=OK", html

    def fake_img_get(url: str, timeout: float, ua: str) -> tuple[bytes, str]:
        if url.endswith("img1"):
            return WEBP_STUB, "image/webp"
        return PNG_STUB, "image/png"

    def fake_ocr_runner(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        img_path = cmd[-1]
        txt = (
            "第一张长图卡片提取文字内容，超过八十个汉字以验证长文卡片标签与核心长文在图片区的自动归类逻辑完全生效。" * 3
            if "slide_01" in img_path
            else "第二张简短总结图"
        )
        payload = {
            "ok": True,
            "version": "0.1.0",
            "results": [{"path": img_path, "ok": True, "text": txt, "lines": [], "error": None}],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(payload, ensure_ascii=False), stderr="")

    wxkit_calls: list[list[str]] = []

    def fake_index_runner(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        wxkit_calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout='{"ok": true}', stderr="")

    res = execute_fetch(
        "http://xhslink.com/a/testsave",
        cfg=cfg,
        save=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
        ocr_runner=fake_ocr_runner,
        index_runner=fake_index_runner,
    )

    assert res["ok"] is True
    assert res["already_existed"] is False
    assert res["primary_content"] == "slides"
    assert res["wxkit_index"]["ok"] is True
    assert wxkit_calls and wxkit_calls[0][1:] == ["index", "--json"]

    saved_path = Path(res["saved_path"])
    assert saved_path.is_file()
    assert unrelated_md.read_text(encoding="utf-8").endswith("旧笔记不可覆盖\n")
    assert saved_path.name.endswith("-6b119664.md")

    saved_md = saved_path.read_text(encoding="utf-8")
    assert "![图 1](./_assets/6b119664000000000401bf7e/slide_01.webp)" in saved_md
    assert "![图 2](./_assets/6b119664000000000401bf7e/slide_02.png)" in saved_md
    assert (coll_dir / "_assets" / "6b119664000000000401bf7e" / "slide_01.webp").is_file()
    assert (coll_dir / "_assets" / "6b119664000000000401bf7e" / "slide_02.png").is_file()

    # Re-running `--save` on the SAME note_id without `--overwrite` preserves human edits untouched
    saved_path.write_text(saved_md + "\n<!-- human_note -->\n", encoding="utf-8")
    res2 = execute_fetch(
        "http://xhslink.com/a/testsave",
        cfg=cfg,
        save=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
        ocr_runner=fake_ocr_runner,
        index_runner=fake_index_runner,
    )
    assert res2["already_existed"] is True
    assert "<!-- human_note -->" in saved_path.read_text(encoding="utf-8")

    # Now point wxkit config to a DIFFERENT directory -> doctor warns AND `fetch --save` reports archive_dir_mismatch!
    other_wx_archive = tmp_path / "different_wxkit_archive"
    wx_cfg.write_text(f'archive_dir = "{other_wx_archive}"\n', encoding="utf-8")

    doc_mismatch = run_doctor_checks(cfg, runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout='{"ok":true}', stderr=""))
    assert doc_mismatch["checks"]["wxkit"]["archive_dir_aligned"] is False
    assert doc_mismatch["checks"]["wxkit"]["ok"] is False
    assert any("does not match wxkit archive_dir" in w for w in doc_mismatch["warnings"])

    wxkit_calls.clear()
    res_mismatch = execute_fetch(
        "http://xhslink.com/a/testsave",
        cfg=cfg,
        save=True,
        overwrite=True,
        http_get=fake_http_get,
        image_getter=fake_img_get,
        ocr_runner=fake_ocr_runner,
        index_runner=fake_index_runner,
    )
    assert res_mismatch["wxkit_index"]["ok"] is False
    assert res_mismatch["wxkit_index"]["reason"] == "archive_dir_mismatch"
    assert wxkit_calls == []


def test_batch_fetch_multiple_urls_and_stdin_jsonl(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def stub_execute_fetch(url_or_text: str, **kwargs: object) -> dict[str, object]:
        if "bad" in url_or_text:
            raise XhsError("token_expired", "Expired token", url=url_or_text)
        slug = url_or_text.rsplit("/", 1)[-1]
        return {
            "ok": True,
            "note_id": slug,
            "title": f"Note {slug}",
            "markdown": f"# Note {slug}\n",
        }

    monkeypatch.setattr("xhskit.cli.execute_fetch", stub_execute_fetch)
    cfg_file = tmp_path / "config.toml"

    # 1. Single URL `--json` remains 100% pretty-printed JSON object (backward-compatible)
    rc_single = main(["--config", str(cfg_file), "fetch", "http://xhslink.com/a/one", "--json"])
    assert rc_single == 0
    raw_single = capsys.readouterr().out
    assert raw_single.startswith("{\n")
    assert json.loads(raw_single)["note_id"] == "one"

    # 2. Multiple URLs `--json`: polite delay + JSON Lines + continues past a failed item
    sleeps: list[float] = []
    rc_batch = main(
        [
            "--config",
            str(cfg_file),
            "fetch",
            "http://xhslink.com/a/one",
            "http://xhslink.com/a/bad",
            "http://xhslink.com/a/two",
            "--delay",
            "0.25",
            "--json",
        ],
        sleep_fn=sleeps.append,
    )
    assert rc_batch == 1
    assert sleeps == [0.25, 0.25]
    jsonl_lines = [json.loads(ln) for ln in capsys.readouterr().out.strip().splitlines()]
    assert len(jsonl_lines) == 3
    assert [item["ok"] for item in jsonl_lines] == [True, False, True]
    assert jsonl_lines[1]["error_code"] == "token_expired"
    assert jsonl_lines[2]["note_id"] == "two"

    # 3. Stdin `-` with multi-line share snippets and comments
    stdin_payload = (
        "# Saved links\n"
        "78 测试分享一 http://xhslink.com/a/s1\n"
        "复制本条信息，打开【小红书】App查看精彩内容！\n\n"
        "https://xhslink.cn/a/s2\n"
    )
    assert parse_stdin_fetch_inputs(stdin_payload) == [
        "http://xhslink.com/a/s1",
        "https://xhslink.cn/a/s2",
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_payload))
    rc_stdin = main(["--config", str(cfg_file), "fetch", "-", "--delay", "0", "--json"])
    assert rc_stdin == 0
    stdin_objs = [json.loads(ln) for ln in capsys.readouterr().out.strip().splitlines()]
    assert [o["note_id"] for o in stdin_objs] == ["s1", "s2"]


def test_wheel_swift_locator_sdk_fallback_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Verify Swift source exists in repo and test simulated wheel `_macos/VisionOCR/main.swift` layout
    real_swift = locate_vision_ocr_swift_source()
    assert real_swift.is_file()
    assert real_swift.name == "main.swift"

    fake_pkg_root = tmp_path / "pkg_sim"
    wheel_swift = fake_pkg_root / "xhskit" / "_macos" / "VisionOCR" / "main.swift"
    wheel_swift.parent.mkdir(parents=True)
    wheel_swift.write_text("// wheel swift stub\n", encoding="utf-8")
    fake_ocr_mod_file = fake_pkg_root / "xhskit" / "ocr.py"
    fake_ocr_mod_file.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setattr("xhskit.ocr.__file__", str(fake_ocr_mod_file))
    assert locate_vision_ocr_swift_source() == wheel_swift
    monkeypatch.undo()

    # 2. Verify `resolve_macos_sdk` prefers `xcrun` first and falls back to 15.x if default SDK fails typecheck
    sdk_broken_default = tmp_path / "MacOSX26.2.sdk"
    sdk_working_15 = tmp_path / "MacOSX15.5.sdk"
    sdk_broken_default.mkdir()
    sdk_working_15.mkdir()

    monkeypatch.setattr(
        "xhskit.ocr.candidate_macos_sdks",
        lambda **kwargs: [sdk_broken_default, sdk_working_15],
    )

    def fake_sdk_runner(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        sdk_arg = cmd[cmd.index("-sdk") + 1]
        if "26.2" in sdk_arg:
            return SimpleNamespace(returncode=1, stdout="", stderr="module error")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    chosen = resolve_macos_sdk(swiftc_bin="/usr/bin/swiftc", runner=fake_sdk_runner)
    assert chosen == sdk_working_15
    monkeypatch.undo()

    # 3. Parse Vision OCR stdout + test doctor across healthy / unbuilt / broken / non-macOS states
    p1 = tmp_path / "slide_01.webp"
    p1.write_bytes(WEBP_STUB)
    raw = json.dumps(
        {
            "ok": True,
            "version": "0.1.0",
            "results": [
                {
                    "path": str(p1),
                    "ok": True,
                    "text": "Hello 视觉识别",
                    "lines": [{"text": "Hello 视觉识别", "confidence": 0.98, "bbox": [0.1, 0.5, 0.8, 0.1]}],
                    "error": None,
                }
            ],
        },
        ensure_ascii=False,
    )
    parsed = parse_vision_ocr_stdout(raw, [p1])
    assert len(parsed) == 1
    assert parsed[0].text == "Hello 视觉识别"
    assert parsed[0].chars == len("Hello视觉识别")
    assert collect_ocr_targets(tmp_path) == [p1]

    fake_ocr_ok = tmp_path / "ok-ocr"
    fake_ocr_ok.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_ocr_ok.chmod(0o755)
    monkeypatch.setattr("xhskit.cli.sys.platform", "darwin")

    cfg_ok = load_config(home=tmp_path / "home", env={}, archive_dir=tmp_path / "arch", ocr_bin=fake_ocr_ok)
    rep_ok = run_doctor_checks(
        cfg_ok,
        runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout='{"ok": true, "version": "0.1.0"}', stderr=""),
    )
    assert rep_ok["ok"] is True
    assert rep_ok["checks"]["vision_ocr"]["ok"] is True

    # Missing OCR binary on macOS -> `doctor` stays `ok: True` with clear `built: False` + `setup-ocr` warning
    cfg_unbuilt = load_config(
        home=tmp_path / "home",
        env={},
        archive_dir=tmp_path / "arch",
        ocr_bin=tmp_path / "not-built-yet",
    )
    rep_unbuilt = run_doctor_checks(cfg_unbuilt, auto_build_ocr=False)
    assert rep_unbuilt["ok"] is True
    assert rep_unbuilt["checks"]["vision_ocr"]["built"] is False
    assert any("xhskit setup-ocr" in w for w in rep_unbuilt["warnings"])

    # Corrupted existing OCR binary (`--self-check` fails) -> `doctor` reports `ok: False`
    rep_broken = run_doctor_checks(
        cfg_ok,
        runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="corrupt binary"),
    )
    assert rep_broken["ok"] is False
    assert rep_broken["errors"]

    # Non-macOS (`linux`) -> `doctor` reports `ok: True` and `supported: False`
    monkeypatch.setattr("xhskit.cli.sys.platform", "linux")
    rep_linux = run_doctor_checks(cfg_unbuilt, auto_build_ocr=False)
    assert rep_linux["ok"] is True
    assert rep_linux["checks"]["vision_ocr"]["supported"] is False


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("swiftc") is None,
    reason="Requires macOS + Xcode Command Line Tools (swiftc)",
)
def test_real_apple_vision_ocr_bilingual_image_and_setup_ocr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Compile `xhs-vision-ocr` via `xhskit setup-ocr` and run real Vision OCR on a synthetic bilingual PNG."""
    built_ocr = tmp_path / "bin" / "xhs-vision-ocr"
    cfg_file = tmp_path / "config.toml"
    rc = main(["--config", str(cfg_file), "setup-ocr", "--out", str(built_ocr), "--json"])
    assert rc == 0
    setup_out = json.loads(capsys.readouterr().out)
    assert setup_out["ok"] is True
    assert built_ocr.is_file()

    img_path = tmp_path / "synthetic_slide.png"
    swift_render = tmp_path / "render_test_img.swift"
    swift_render.write_text(
        """
import AppKit
import Foundation

let outPath = CommandLine.arguments[1]
let width = 900
let height = 360
let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: width,
    pixelsHigh: height,
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .calibratedRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
)!
NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
NSColor.white.setFill()
NSBezierPath(rect: NSRect(x: 0, y: 0, width: width, height: height)).fill()

let paragraph = NSMutableParagraphStyle()
paragraph.lineSpacing = 14
let attrs: [NSAttributedString.Key: Any] = [
    .font: NSFont.systemFont(ofSize: 34, weight: .medium),
    .foregroundColor: NSColor.black,
    .paragraphStyle: paragraph,
]
let text = "小红书长图提取测试\\nApple Vision OCR 2026 Bilingual Check"
(text as NSString).draw(in: NSRect(x: 40, y: 60, width: width - 80, height: height - 100), withAttributes: attrs)
NSGraphicsContext.restoreGraphicsState()

let png = rep.representation(using: .png, properties: [:])!
try png.write(to: URL(fileURLWithPath: outPath))
""",
        encoding="utf-8",
    )
    sdk = resolve_macos_sdk()
    swift_bin = shutil.which("swift") or "/usr/bin/swift"
    cmd = [swift_bin, "-sdk", str(sdk), str(swift_render), str(img_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert img_path.is_file()

    results = run_vision_ocr([img_path], ocr_bin=built_ocr)
    assert len(results) == 1
    assert results[0].ok is True
    assert "小红书长图提取测试" in results[0].text
    assert "Apple Vision OCR 2026" in results[0].text
