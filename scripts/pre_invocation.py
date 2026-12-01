#!/usr/bin/env python3
"""PreInvocation hook for agy-media-guard (Traffic-light, Progress Bar & Red-alert breaker).

Strictly stdlib-only on hot path for millisecond latency (~45ms).
Writes live status snapshots and rolling JSONL logs for the Sidecar UI dashboard.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from common import (
    MB,
    PLUGIN_ROOT,
    append_guard_log,
    audit_conversation,
    cleanup_old_cache,
    file_fingerprint,
    fmt_mb,
    get_cache_dir,
    get_config_path,
    load_config,
    load_conv_state,
    read_hook_stdin,
    render_progress_bar,
    save_conv_state,
    to_file_uri,
    update_live_status,
    write_hook_stdout,
)
from handoff_gen import generate_handoff


def _is_safe_model(model_name: str, cfg: dict[str, Any]) -> bool:
    m = (model_name or "").lower()
    if not m:
        return False
    for kw in cfg.get("safe_escape_models") or []:
        if kw and str(kw).lower() in m:
            return True
    return False


def _has_force_keyword(last_user_input: str, cfg: dict[str, Any]) -> bool:
    kw = str(cfg.get("force_bypass_keyword") or "").strip()
    return bool(kw and last_user_input and kw in last_user_input)


def _top_items_list(audit: dict[str, Any], limit: int = 5) -> list[dict[str, Any]]:
    items = sorted(
        audit.get("media_items") or [],
        key=lambda x: x.get("wire_bytes", 0),
        reverse=True,
    )[:limit]
    return [
        {
            "name": it["name"],
            "path": it["path"],
            "kind": it["kind"],
            "source": it["source"],
            "raw_bytes": it["raw_bytes"],
            "wire_bytes": it["wire_bytes"],
        }
        for it in items
    ]


def _format_top_items(audit: dict[str, Any], limit: int = 3) -> str:
    items = _top_items_list(audit, limit=limit)
    if not items:
        return "（无媒体明细）"
    lines = []
    for it in items:
        src_cn = "用户上传" if "upload" in it["source"] else "模型读取"
        lines.append(
            f"- `{it['name']}`（{src_cn} / {it['kind']}）：原始 {fmt_mb(it['raw_bytes'])} → 传输 {fmt_mb(it['wire_bytes'])}"
        )
    return "\n".join(lines)


def _spawn_bg_compress(item: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Spawn a detached background process to compress an oversized freshly-uploaded file."""
    src_path = item["path"]
    fp = file_fingerprint(src_path)
    out_dir = get_cache_dir() / "bg" / fp
    out_dir.mkdir(parents=True, exist_ok=True)
    status_file = out_dir / "status.json"
    stem = Path(src_path).stem
    ext = ".jpg" if item["kind"] == "image" else (".mp4" if item["kind"] == "video" else ".m4a")
    expected_output = out_dir / f"{stem}_compressed{ext}"

    already_active = False
    if status_file.is_file():
        try:
            st = json.loads(status_file.read_text(encoding="utf-8"))
            if st.get("status") in ("running", "done"):
                already_active = True
                if st.get("output"):
                    expected_output = Path(st["output"])
        except Exception:
            pass

    if not already_active:
        status_file.write_text(
            json.dumps(
                {
                    "status": "queued",
                    "source": src_path,
                    "kind": item["kind"],
                    "expected_output": str(expected_output),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        media_prep = PLUGIN_ROOT / "scripts" / "media_prep.py"
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            str(media_prep),
            "bg-compress",
            "--input",
            src_path,
            "--kind",
            item["kind"],
            "--out-dir",
            str(out_dir),
            "--config",
            str(get_config_path()),
        ]
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(get_cache_dir())
        env["AGY_MEDIA_GUARD_CONFIG"] = str(get_config_path())
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
            "env": env,
        }
        if os.name == "nt":
            DETACHED_PROCESS = 0x00000008
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            CREATE_NO_WINDOW = 0x08000000
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        try:
            subprocess.Popen(cmd, **kwargs)
        except Exception as exc:
            status_file.write_text(
                json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False),
                encoding="utf-8",
            )

    return {
        "source_path": src_path,
        "raw_bytes": item["raw_bytes"],
        "kind": item["kind"],
        "out_dir": str(out_dir),
        "expected_output": str(expected_output),
        "status_file": str(status_file),
    }


def main() -> None:
    t0 = time.perf_counter()
    payload = read_hook_stdin()
    cfg = load_config()
    cleanup_old_cache(cfg)

    audit = audit_conversation(payload, cfg)
    wire_bytes = audit["wire_media_bytes"]
    raw_bytes = audit["raw_media_bytes"]
    text_bytes = audit["text_bytes"]

    yellow_mb = float(cfg.get("yellow_mb", 14.0))
    red_mb = float(cfg.get("red_mb", 20.0))
    yellow_bytes = int(yellow_mb * MB)
    red_bytes = int(red_mb * MB)
    rewarn_delta_bytes = int(float(cfg.get("yellow_rewarn_delta_mb", 2.0)) * MB)
    text_warn_bytes = int(float(cfg.get("text_warn_mb", 6.0)) * MB)
    progress_step_mb = float(cfg.get("progress_step_mb", 3.0))

    conv_id = payload.get("conversationId") or ""
    model_name = payload.get("modelName") or ""
    last_user_input = payload.get("lastUserInput") or ""
    cp_marker = str(audit.get("last_checkpoint_pos", -1))

    state = load_conv_state(conv_id)
    if state.get("cp_marker") != cp_marker:
        state = {"cp_marker": cp_marker}

    base_snapshot: dict[str, Any] = {
        "model": model_name,
        "raw_bytes": raw_bytes,
        "wire_bytes": wire_bytes,
        "text_bytes": text_bytes,
        "yellow_mb": yellow_mb,
        "red_mb": red_mb,
        "media_count": len(audit.get("media_items") or []),
        "top_items": _top_items_list(audit, limit=5),
        "checkpoint_pos": audit.get("last_checkpoint_pos", -1),
        "transcriptPath": payload.get("transcriptPath") or "",
    }

    def record_telemetry(level: str, event: str, summary: str, extra_snap: dict[str, Any] | None = None, stats_delta: dict[str, int] | None = None) -> None:
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        snap = dict(base_snapshot)
        snap["level"] = level
        snap["last_event"] = event
        snap["last_summary"] = summary
        snap["last_elapsed_ms"] = elapsed_ms
        if extra_snap:
            snap.update(extra_snap)
        delta = {"checks": 1}
        if stats_delta:
            for k, v in stats_delta.items():
                delta[k] = delta.get(k, 0) + v
        update_live_status(conv_id=conv_id, conv_snapshot=snap, stats_delta=delta)
        append_guard_log(
            {
                "event": event,
                "level": level,
                "conversationId": conv_id,
                "model": model_name,
                "raw_mb": round(raw_bytes / MB, 2),
                "wire_mb": round(wire_bytes / MB, 2),
                "red_mb": red_mb,
                "elapsed_ms": elapsed_ms,
                "summary": summary,
            },
            cfg,
        )

    bar = render_progress_bar(wire_bytes, red_bytes)

    # 🔴 RED LIGHT: >= 20 MB wire payload
    if wire_bytes >= red_bytes:
        # Escape Hatch 1: Safe model (Argon / Flash)
        if _is_safe_model(model_name, cfg):
            record_telemetry(
                "red",
                "safe_model_bypass",
                f"超红线（传输 {fmt_mb(wire_bytes)}），安全模型 {model_name} 自动放行",
            )
            if state.get("last_safe_bypass_wire") != wire_bytes:
                state["last_safe_bypass_wire"] = wire_bytes
                save_conv_state(conv_id, state)
                user_md = (
                    f"> 🟠 **AGY 媒体防撑爆 · 安全模型已放行** · `{bar}`\n"
                    f"> 当前媒体载荷已达 **传输 {fmt_mb(wire_bytes)}**（原始 {fmt_mb(raw_bytes)}，红线 {red_mb:g} MB），"
                    f"因当前模型为 `{model_name}`（安全逃生模型），已放行供你收尾或压缩清理。"
                )
                write_hook_stdout({
                    "injectSteps": [{
                        "systemMessage": {
                            "systemMessage": (
                                f"[agy-media-guard] 当前会话媒体已超红线（传输 {fmt_mb(wire_bytes)} / 原始 {fmt_mb(raw_bytes)}），"
                                "已通过安全逃生模型放行。请尽快协助用户总结收尾、压缩历史或交接开新对话，不要再读取新媒体。"
                            ),
                            "metadata": {"user_markdown": user_md},
                        }
                    }]
                })
                return
            write_hook_stdout({})
            return

        # Escape Hatch 2: Manual force bypass keyword
        if _has_force_keyword(last_user_input, cfg):
            force_kw = cfg.get("force_bypass_keyword", "[强制放行]")
            record_telemetry(
                "red",
                "force_bypass",
                f"超红线（传输 {fmt_mb(wire_bytes)}），用户使用 {force_kw} 临时放行",
            )
            if state.get("last_force_input") != last_user_input:
                state["last_force_input"] = last_user_input
                save_conv_state(conv_id, state)
                user_md = (
                    f"> ⚠️ **AGY 媒体防撑爆 · 已凭暗号 `{force_kw}` 临时放行本轮** · `{bar}`\n"
                    f"> 当前媒体载荷：**传输 {fmt_mb(wire_bytes)}**（原始 {fmt_mb(raw_bytes)}，红线 {red_mb:g} MB）。"
                    f"下一条不带暗号的消息将重新拦截。"
                )
                write_hook_stdout({
                    "injectSteps": [{
                        "systemMessage": {
                            "systemMessage": (
                                f"[agy-media-guard] 用户已使用暗号强制放行本轮（当前传输载荷 {fmt_mb(wire_bytes)}）。"
                                "请简洁收尾，切勿读取任何额外媒体文件。"
                            ),
                            "metadata": {"user_markdown": user_md},
                        }
                    }]
                })
                return
            write_hook_stdout({})
            return

        # Hard Red-Light Breaker: deduplicate rapid retry storms (same conv + wire within 15s)
        now_ts = time.time()
        last_red_path = Path(str(state.get("last_red_handoff_path") or "")) if state.get("last_red_handoff_path") else None
        is_rapid_retry = (
            int(state.get("last_red_wire", -1)) == wire_bytes
            and (now_ts - float(state.get("last_red_ts", 0.0))) < 15.0
            and last_red_path is not None
            and last_red_path.is_file()
            and bool(state.get("last_red_relay_prompt"))
        )

        bg_jobs: list[dict[str, Any]] = []
        if is_rapid_retry:
            handoff_path = last_red_path
            relay_prompt = str(state["last_red_relay_prompt"])
            bg_jobs = state.get("last_red_bg_jobs") or []
        else:
            if cfg.get("background_compress_on_red_upload", True):
                for up_item in audit.get("oversized_recent_uploads") or []:
                    bg_jobs.append(_spawn_bg_compress(up_item, cfg))

            handoff_path, relay_prompt = generate_handoff(
                payload=payload,
                audit=audit,
                reason=f"媒体传输载荷 {fmt_mb(wire_bytes)} 超过红灯上限 {red_mb:g} MB",
                bg_jobs=bg_jobs,
            )
            state["last_red_wire"] = wire_bytes
            state["last_red_ts"] = now_ts
            state["last_red_handoff_path"] = str(handoff_path)
            state["last_red_relay_prompt"] = relay_prompt
            state["last_red_bg_jobs"] = bg_jobs
            save_conv_state(conv_id, state)

            record_telemetry(
                "red",
                "red_stop",
                f"红灯叫停：传输 {fmt_mb(wire_bytes)} / {red_mb:g} MB，已秒出交接卡 {handoff_path.name}",
                extra_snap={
                    "latest_handoff_path": str(handoff_path),
                    "latest_relay_prompt": relay_prompt,
                    "bg_jobs": bg_jobs,
                },
                stats_delta={"red_stops": 1},
            )

        bg_block = ""
        if bg_jobs:
            bg_lines = ["\n📦 **刚拖入的大文件已启动后台悄悄压缩（界面不卡顿）**："]
            for job in bg_jobs:
                bg_lines.append(
                    f"- 原文件 `{Path(job['source_path']).name}`（{fmt_mb(job['raw_bytes'])}）→ 约几秒后生成于：\n"
                    f"  `{job['expected_output']}`\n"
                    f"  （进度见 `{job['status_file']}`；以后大视频请直接放本地文件夹、发路径给 AI 压小再看，别直接拖聊天框）"
                )
            bg_block = "\n".join(bg_lines) + "\n"

        safe_models_str = " / ".join(cfg.get("safe_escape_models") or ["argon", "flash"])
        force_kw = cfg.get("force_bypass_keyword", "[强制放行]")
        top_str = _format_top_items(audit, limit=3)

        red_msg = (
            f"🔴 【AGY 媒体防噎死熔断 · 红灯叫停】 `{bar}`\n"
            f"本对话自上次压缩以来累计媒体载荷已达 **传输 {fmt_mb(wire_bytes)}**（原始 {fmt_mb(raw_bytes)}），"
            f"触发 **{red_mb:g} MB 红灯熔断线**！已毫秒级叫停本次调用，防止模型活活噎死在 Working。\n\n"
            f"📊 **体积占比最高的条目**：\n{top_str}\n"
            f"{bg_block}\n"
            f"📋 **已零模型秒出交接卡（进度零丢失）**：\n"
            f"- 交接卡路径：[{handoff_path.name}]({to_file_uri(handoff_path)})\n"
            f"- **闭眼无缝传承（复制下面这句发给新对话即可）**：\n"
            f"`{relay_prompt}`\n\n"
            f"🚪 **三条逃生通道**：\n"
            f"1. **推荐（最稳）**：点新建对话粘贴上面那句口令，或在右侧 [媒体护盾](sidecar://agy-media-guard/panel/) 点「一键新建接力对话」；\n"
            f"2. **安全模型收尾**：切换模型到 `{safe_models_str}` 后再发消息，红灯自动解锁；\n"
            f"3. **自担风险强冲一次**：在消息里加上 `{force_kw}` 可临时放行本轮。"
        )
        write_hook_stdout({
            "injectSteps": [{"errorMessage": {"userMessage": red_msg}}],
            "terminationBehavior": "terminate",
        })
        return

    # 🟡 YELLOW LIGHT: 14 MB <= wire < 20 MB
    if wire_bytes >= yellow_bytes:
        last_warned = int(state.get("last_yellow_wire", 0))
        should_warn = last_warned == 0 or (wire_bytes - last_warned >= rewarn_delta_bytes)
        record_telemetry(
            "yellow",
            "yellow_warn" if should_warn else "yellow_check",
            f"黄灯预警：传输 {fmt_mb(wire_bytes)} / {red_mb:g} MB（原始 {fmt_mb(raw_bytes)}）",
            stats_delta={"yellow_alerts": 1} if should_warn else None,
        )
        if should_warn:
            state["last_yellow_wire"] = wire_bytes
            save_conv_state(conv_id, state)
            remain = max(0, red_bytes - wire_bytes)
            top_str = _format_top_items(audit, limit=3)
            user_md = (
                f"> 🟡 **AGY 媒体载荷黄灯预警** · `{bar} {fmt_mb(wire_bytes)} / {red_mb:g} MB`\n"
                f"> 原始媒体累计 `{fmt_mb(raw_bytes)}`（按编码折算 `{fmt_mb(wire_bytes)}`），距红灯叫停仅剩约 **{fmt_mb(remain)}**。\n"
                f">\n"
                f"> **当前占用最大**：\n"
                + "\n".join(f"> {line}" for line in top_str.splitlines())
                + "\n>\n"
                f"> 💡 建议现在直接说一句 **「帮我交接开新对话」** 无缝传承进度，或让 AI 改用子代理看后续图片/视频。"
            )
            sys_msg = (
                f"[agy-media-guard 黄灯预警] 本对话媒体载荷已达传输 {fmt_mb(wire_bytes)}（原始 {fmt_mb(raw_bytes)}），"
                f"距 {red_mb:g} MB 红灯叫停仅剩 {fmt_mb(remain)}。"
                "接下来的图片/视频务必先压缩并优先派子代理（subagent）读取只带回文字结论，避免把主对话冲爆；"
                "若任务还将持续，请主动提醒用户可随时说「帮我交接开新对话」。"
            )
            write_hook_stdout({
                "injectSteps": [{
                    "systemMessage": {
                        "systemMessage": sys_msg,
                        "metadata": {"user_markdown": user_md},
                    }
                }]
            })
            return
        write_hook_stdout({})
        return

    # 🟢 GREEN: check milestone progress bar (every progress_step_mb, 0-token user_markdown)
    wire_mb_val = wire_bytes / MB
    if progress_step_mb > 0 and wire_mb_val >= progress_step_mb:
        cur_bucket = int(wire_mb_val // progress_step_mb)
        last_bucket = int(state.get("last_progress_bucket", 0))
        if cur_bucket > last_bucket:
            state["last_progress_bucket"] = cur_bucket
            save_conv_state(conv_id, state)
            to_yellow = max(0.0, yellow_mb - wire_mb_val)
            record_telemetry(
                "green",
                "green_progress",
                f"绿灯水位上升：传输 {fmt_mb(wire_bytes)} / {red_mb:g} MB（原始 {fmt_mb(raw_bytes)}）",
            )
            progress_md = (
                f"🛡️ **媒体护盾** · `🟢 {bar} {fmt_mb(wire_bytes)} / {red_mb:g} MB`"
                f"（原始 {fmt_mb(raw_bytes)} · 距 {yellow_mb:g} MB 黄灯还剩 {to_yellow:.2f} MB）"
            )
            write_hook_stdout({
                "injectSteps": [{
                    "systemMessage": {
                        "systemMessage": "",
                        "metadata": {"user_markdown": progress_md},
                    }
                }]
            })
            return

    record_telemetry(
        "green",
        "green_check",
        f"绿灯放行：传输 {fmt_mb(wire_bytes)} / {red_mb:g} MB（原始 {fmt_mb(raw_bytes)}）",
    )

    # Secondary pure-text bloat notice
    if text_bytes >= text_warn_bytes and not state.get("text_warned"):
        state["text_warned"] = True
        save_conv_state(conv_id, state)
        user_md = (
            f"> ℹ️ **AGY 上下文轻度提醒**：自上次压缩点以来本对话纯文本累计已达 `{fmt_mb(text_bytes)}`（媒体 {fmt_mb(wire_bytes)}）。"
            f"如感觉变慢，可随时执行 `/compact` 或说「帮我交接开新对话」。"
        )
        write_hook_stdout({
            "injectSteps": [{
                "systemMessage": {
                    "systemMessage": f"[agy-media-guard] 纯文本上下文累计已达 {fmt_mb(text_bytes)}，注意保持输出精简。",
                    "metadata": {"user_markdown": user_md},
                }
            }]
        })
        return

    write_hook_stdout({})


if __name__ == "__main__":
    try:
        main()
    except Exception:
        write_hook_stdout({})
