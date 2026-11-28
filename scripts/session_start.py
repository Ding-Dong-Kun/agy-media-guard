#!/usr/bin/env python3
"""SessionStart hook for agy-media-guard.

Emits a concise 0-token inline confirmation banner (metadata.user_markdown only,
empty systemMessage) and initializes live_status.json + guard.jsonl.
"""

from __future__ import annotations

import time

from common import (
    MB,
    append_guard_log,
    cleanup_old_cache,
    load_config,
    read_hook_stdin,
    render_progress_bar,
    update_live_status,
    write_hook_stdout,
)


def main() -> None:
    t0 = time.perf_counter()
    payload = read_hook_stdin()
    cfg = load_config()
    cleanup_old_cache(cfg)

    conv_id = payload.get("conversationId") or ""
    model_name = payload.get("modelName") or ""
    yellow_mb = float(cfg.get("yellow_mb", 14.0))
    red_mb = float(cfg.get("red_mb", 20.0))
    red_bytes = int(red_mb * MB)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    update_live_status(
        conv_id=conv_id,
        conv_snapshot={
            "level": "green",
            "model": model_name,
            "raw_bytes": 0,
            "wire_bytes": 0,
            "text_bytes": 0,
            "yellow_mb": yellow_mb,
            "red_mb": red_mb,
            "media_count": 0,
            "top_items": [],
            "transcriptPath": payload.get("transcriptPath") or "",
            "last_event": "session_start",
        },
        stats_delta={"checks": 1},
    )
    append_guard_log(
        {
            "event": "session_start",
            "level": "green",
            "conversationId": conv_id,
            "model": model_name,
            "raw_mb": 0.0,
            "wire_mb": 0.0,
            "red_mb": red_mb,
            "elapsed_ms": elapsed_ms,
            "summary": f"新对话媒体护盾已就位（{yellow_mb:g} MB 黄灯 / {red_mb:g} MB 红灯）",
        },
        cfg,
    )

    if not cfg.get("show_session_start_banner", True):
        write_hook_stdout({})
        return

    bar = render_progress_bar(0, red_bytes)
    banner = (
        f"🛡️ **AGY 媒体防撑爆已就位** · `🟢 {bar} 0.00 / {red_mb:g} MB`"
        f"（{yellow_mb:g} MB 黄灯 · {red_mb:g} MB 红灯 · 可打开右侧 [媒体护盾](sidecar://agy-media-guard/panel/) 查看实时水位）"
    )
    write_hook_stdout({
        "injectSteps": [{
            "systemMessage": {
                "systemMessage": "",
                "metadata": {"user_markdown": banner},
            }
        }]
    })


if __name__ == "__main__":
    try:
        main()
    except Exception:
        write_hook_stdout({})
