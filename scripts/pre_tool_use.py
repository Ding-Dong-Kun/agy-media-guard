#!/usr/bin/env python3
"""PreToolUse hook for agy-media-guard (Gatekeeper for read_file / view_file).

- Hot path uses stdlib only (~45ms).
- Oversized images (> max_image_mb) lazy-import Pillow, compress to cached JPEG,
  and transparently rewrite the Path argument via `overwrite`.
- Oversized videos/audio/PDFs are hard-denied (`deny`) with actionable commands
  to scripts/media_prep.py and subagent viewing instructions.
- Projected-budget guard prevents ANY media read from pushing the conversation
  over the 20 MB red threshold.
- Logs all interceptions and savings to guard.jsonl + live_status.json.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from common import (
    MB,
    PLUGIN_ROOT,
    append_guard_log,
    audit_conversation,
    classify_media_ext,
    cleanup_old_cache,
    extract_tool_path,
    file_fingerprint,
    fmt_mb,
    get_cache_dir,
    is_in_cache,
    load_config,
    read_hook_stdin,
    safe_file_size,
    single_file_limit_bytes,
    update_live_status,
    write_hook_stdout,
)


def _has_raw_image_keyword(last_user_input: str, cfg: dict[str, Any]) -> bool:
    kw = str(cfg.get("raw_image_keyword") or "").strip()
    return bool(kw and last_user_input and kw in last_user_input)


def _compress_image_cached(src_path: str, cfg: dict[str, Any]) -> tuple[Path | None, str]:
    """Lazy-import Pillow and compress image into deterministic cache path."""
    fp = file_fingerprint(src_path)
    out_dir = get_cache_dir() / "images"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(src_path).stem[:40]
    out_path = out_dir / f"{fp}_{stem}.jpg"
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path, ""

    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None, "Pillow 未安装，无法自动压缩大图"

    max_dim = max(320, int(cfg.get("image_max_dimension", 1920)))
    quality = max(40, min(95, int(cfg.get("image_jpeg_quality", 82))))

    try:
        with Image.open(src_path) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                if im.mode == "P":
                    im = im.convert("RGBA")
                bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")

            w, h = im.size
            if max(w, h) > max_dim:
                im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

            tmp = out_dir / f"{fp}_{os.getpid()}.tmp.jpg"
            im.save(tmp, format="JPEG", quality=quality, optimize=True, progressive=True)
            os.replace(tmp, out_path)
        return out_path, ""
    except Exception as exc:
        return None, f"Pillow 压缩失败：{exc}"


def main() -> None:
    t0 = time.perf_counter()
    payload = read_hook_stdin()
    cfg = load_config()
    cleanup_old_cache(cfg)

    tc = payload.get("toolCall") or {}
    tname = (tc.get("name") or "").lower()
    if tname not in ("read_file", "view_file"):
        write_hook_stdout({"decision": "allow"})
        return

    args = tc.get("args") or {}
    arg_key, fpath = extract_tool_path(args)
    if not arg_key or not fpath or not os.path.isfile(fpath):
        write_hook_stdout({"decision": "allow"})
        return

    raw_sz = safe_file_size(fpath)
    if raw_sz <= 0:
        write_hook_stdout({"decision": "allow"})
        return

    conv_id = payload.get("conversationId") or ""
    model_name = payload.get("modelName") or ""
    red_mb = float(cfg.get("red_mb", 20.0))

    def log_tool_event(event: str, level: str, summary: str, wire_bytes: int = 0, stats_delta: dict[str, int] | None = None) -> None:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        append_guard_log(
            {
                "event": event,
                "level": level,
                "conversationId": conv_id,
                "model": model_name,
                "raw_mb": round(raw_sz / MB, 2),
                "wire_mb": round(wire_bytes / MB, 2),
                "red_mb": red_mb,
                "elapsed_ms": elapsed_ms,
                "summary": summary,
                "file": Path(fpath).name,
            },
            cfg,
        )
        if stats_delta:
            update_live_status(conv_id=conv_id, conv_snapshot=None, stats_delta=stats_delta)

    already_cached = is_in_cache(fpath)
    kind = classify_media_ext(fpath)

    # Non-media huge text/binary guard when read without line range
    if not kind:
        max_full_text = int(float(cfg.get("max_full_text_read_mb", 5.0)) * MB)
        has_range = any(
            args.get(k) is not None
            for k in ("StartLine", "EndLine", "start_line", "end_line", "ByteOffset")
        )
        if raw_sz > max_full_text and not has_range:
            log_tool_event("text_denied", "yellow", f"拦截全量读取超大非媒体文件 {Path(fpath).name}（{fmt_mb(raw_sz)}）")
            write_hook_stdout({
                "decision": "deny",
                "reason": (
                    f"[agy-media-guard] 拒绝直接全量读取超大非媒体文件 `{Path(fpath).name}`（{fmt_mb(raw_sz)} > "
                    f"{cfg.get('max_full_text_read_mb', 5.0)} MB）。请先搜索定位，或传入 StartLine / EndLine 分段读取。"
                ),
            })
            return
        write_hook_stdout({"decision": "allow"})
        return

    factor = float(cfg.get("base64_overhead_factor", 1.3333))
    red_bytes = int(red_mb * MB)
    media_prep = str(PLUGIN_ROOT / "scripts" / "media_prep.py")

    audit = audit_conversation(payload, cfg)
    current_wire = audit["wire_media_bytes"]
    last_user_input = payload.get("lastUserInput") or ""

    # 1. Oversized VIDEO / AUDIO -> Hard deny + PyAV prep instructions
    if kind in ("video", "audio") and not already_cached:
        limit_b = single_file_limit_bytes(kind, cfg)
        if raw_sz > limit_b:
            limit_mb = cfg.get("max_video_mb", 3.0) if kind == "video" else cfg.get("max_audio_mb", 3.0)
            kind_cn = "视频" if kind == "video" else "音频"
            log_tool_event(
                f"{kind}_denied",
                "red",
                f"门前硬拦截大{kind_cn} {Path(fpath).name}（{fmt_mb(raw_sz)} > {limit_mb:g} MB）",
                wire_bytes=current_wire,
                stats_delta={"videos_blocked": 1},
            )
            if kind == "video":
                cmds = (
                    f'1) 先看信息：`python -X utf8 "{media_prep}" inspect "{fpath}"`\n'
                    f'2) 压小单文件：`python -X utf8 "{media_prep}" compress-video "{fpath}"`\n'
                    f'3) 长视频切成多段分批看（推荐）：`python -X utf8 "{media_prep}" slice-video "{fpath}" --segments 4`\n'
                    f'4) 或抽关键帧看静态图：`python -X utf8 "{media_prep}" extract-frames "{fpath}" --count 8`'
                )
            else:
                cmds = f'1) 先压小/分段：`python -X utf8 "{media_prep}" compress-audio "{fpath}"`'
            write_hook_stdout({
                "decision": "deny",
                "reason": (
                    f"[agy-media-guard 门前硬拦截] 禁止直接一口闷读取超大{kind_cn} `{Path(fpath).name}`"
                    f"（{fmt_mb(raw_sz)}，单文件上限 {limit_mb:g} MB）！\n"
                    f"请先运行插件内置工具压小或切片后再读取（优先派子代理 subagent 读取切片并只带回文字结论，避免污染主对话）：\n"
                    f"{cmds}"
                ),
            })
            return

    # 2. Oversized PDF -> Hard deny + text extraction guidance
    if kind == "pdf" and not already_cached:
        limit_b = single_file_limit_bytes("pdf", cfg)
        if raw_sz > limit_b:
            log_tool_event(
                "pdf_denied",
                "yellow",
                f"门前拦截超大 PDF {Path(fpath).name}（{fmt_mb(raw_sz)}）",
                wire_bytes=current_wire,
            )
            write_hook_stdout({
                "decision": "deny",
                "reason": (
                    f"[agy-media-guard 门前硬拦截] 禁止直接读取超大 PDF `{Path(fpath).name}`"
                    f"（{fmt_mb(raw_sz)}，上限 {cfg.get('max_pdf_mb', 5.0):g} MB）。"
                    f"请先用 `markitdown` 或 Python 脚本提取文本/拆页后再按需查看。"
                ),
            })
            return

    # 3. Oversized IMAGE -> Transparent auto-compress & overwrite (unless [原图])
    if kind == "image" and not already_cached:
        limit_b = single_file_limit_bytes("image", cfg)
        if raw_sz > limit_b:
            if _has_raw_image_keyword(last_user_input, cfg):
                log_tool_event(
                    "image_raw_bypass",
                    "green",
                    f"凭 {cfg.get('raw_image_keyword', '[原图]')} 放行原图 {Path(fpath).name}（{fmt_mb(raw_sz)}）",
                    wire_bytes=current_wire,
                )
            else:
                comp_path, err = _compress_image_cached(fpath, cfg)
                if comp_path and comp_path.is_file():
                    comp_sz = comp_path.stat().st_size
                    if comp_sz < raw_sz:
                        projected_wire = current_wire + int(round(comp_sz * factor))
                        if projected_wire >= red_bytes:
                            log_tool_event(
                                "budget_denied",
                                "red",
                                f"预算熔断：压缩后 {Path(fpath).name} 仍将超 {red_mb:g} MB（预计 {fmt_mb(projected_wire)}）",
                                wire_bytes=projected_wire,
                            )
                            write_hook_stdout({
                                "decision": "deny",
                                "reason": (
                                    f"[agy-media-guard 预算熔断拦截] 即使将 `{Path(fpath).name}` 压缩至 {fmt_mb(comp_sz)}，"
                                    f"读取后对话累计传输载荷也将达 {fmt_mb(projected_wire)}（超过 {red_mb:g} MB 红灯线）。"
                                    f"请改派独立子代理（subagent）读取压缩图 `{comp_path}` 并只带回文字结论，或先交接开新对话！"
                                ),
                            })
                            return
                        saved = max(0, raw_sz - comp_sz)
                        log_tool_event(
                            "image_compressed",
                            "green",
                            f"无感压图 {Path(fpath).name}：{fmt_mb(raw_sz)} → {fmt_mb(comp_sz)}（省下 {fmt_mb(saved)}）",
                            wire_bytes=projected_wire,
                            stats_delta={"images_compressed": 1, "bytes_saved": saved},
                        )
                        write_hook_stdout({
                            "decision": "allow",
                            "overwrite": {arg_key: str(comp_path)},
                            "reason": (
                                f"[agy-media-guard] 大图 `{Path(fpath).name}`（{fmt_mb(raw_sz)}）已毫秒级无感压缩为 "
                                f"{fmt_mb(comp_sz)} JPEG 并自动替换路径。若需查看极小字细节，请用 "
                                f'`python -X utf8 "{media_prep}" crop-image "{fpath}" --box x1,y1,x2,y2` 局部原画裁剪，'
                                f"或让用户消息带 `{cfg.get('raw_image_keyword', '[原图]')}`。"
                            ),
                        })
                        return
                else:
                    if raw_sz > 5 * MB:
                        log_tool_event("image_denied", "red", f"超大图片 {Path(fpath).name} 无法压缩已拒绝", wire_bytes=current_wire)
                        write_hook_stdout({
                            "decision": "deny",
                            "reason": (
                                f"[agy-media-guard] 超大图片 `{Path(fpath).name}`（{fmt_mb(raw_sz)}）无法自动压缩（{err}），"
                                f"已拒绝直接读取以防撑爆对话。请先手动压缩或缩放后再读。"
                            ),
                        })
                        return

    # 4. Projected cumulative 20 MB red-budget guard for ALL media reads
    projected_wire = current_wire + int(round(raw_sz * factor))
    if projected_wire >= red_bytes:
        log_tool_event(
            "budget_denied",
            "red",
            f"门前预算拦截 {Path(fpath).name}：读入将达 {fmt_mb(projected_wire)} ≥ {red_mb:g} MB",
            wire_bytes=projected_wire,
            stats_delta={"videos_blocked": 1 if kind == "video" else 0},
        )
        write_hook_stdout({
            "decision": "deny",
            "reason": (
                f"[agy-media-guard 门前预算拦截] 读取 `{Path(fpath).name}`（原始 {fmt_mb(raw_sz)} / "
                f"折算传输 {fmt_mb(int(round(raw_sz * factor)))}）会使当前对话累计传输载荷达到 "
                f"{fmt_mb(projected_wire)}，冲破 {red_mb:g} MB 红灯线！\n"
                f"请改用以下两种安全方式之一：\n"
                f"1) 派独立子代理（invoke_subagent）去读取该文件，只把纯文字结论带回主对话（主对话 0 媒体增长）；\n"
                f"2) 先执行交接开新对话（handoff）后再读取。"
            ),
        })
        return

    write_hook_stdout({"decision": "allow"})


if __name__ == "__main__":
    try:
        main()
    except Exception:
        write_hook_stdout({"decision": "allow"})
