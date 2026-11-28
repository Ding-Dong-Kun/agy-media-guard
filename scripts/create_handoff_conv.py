#!/usr/bin/env python3
"""Create a new AGY handoff conversation via local ConversationService RPC."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from common import force_utf8_stdio


def main() -> None:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description="Create a new AGY conversation seeded with a handoff file.")
    parser.add_argument("--handoff", required=True, help="Path to handoff markdown file")
    parser.add_argument("--title", default="接力对话（自动交接）", help="Title for the new conversation")
    parser.add_argument("--model", default="", help="Optional model alias or ID (e.g. pro, flash)")
    parser.add_argument("--note", default="", help="Extra instruction to append to the opening prompt")
    args = parser.parse_args()

    handoff_path = Path(args.handoff).resolve()
    if not handoff_path.is_file():
        print(json.dumps({"ok": False, "error": f"交接文件不存在: {handoff_path}"}, ensure_ascii=False))
        sys.exit(1)

    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if not addr or not csrf:
        print(json.dumps({
            "ok": False,
            "error": "当前环境变量缺少 ANTIGRAVITY_LS_ADDRESS 或 ANTIGRAVITY_CSRF_TOKEN，请改用复制接力口令手动新建对话。",
        }, ensure_ascii=False))
        sys.exit(1)

    prompt_text = (
        f"请先读取交接文档 `{handoff_path}`，完整接手上一个对话的任务背景、已完成改动和待办事项，"
        f"确认理解后简要复述当前进度并直接继续推进。"
        f"（涉及大图/视频时请优先压缩并派子代理查看，保持主对话清爽。）"
    )
    if args.note.strip():
        prompt_text += f"\n\n补充说明：{args.note.strip()}"

    body: dict[str, object] = {
        "title": args.title,
        "tags": ["handoff", "agy-media-guard"],
        "prompt": [{"text": prompt_text}],
    }
    project_id = os.environ.get("ANTIGRAVITY_PROJECT_ID", "").strip()
    if project_id:
        body["projectId"] = project_id
    if args.model.strip():
        body["model"] = args.model.strip()

    req = urllib.request.Request(
        f"http://{addr}/product.v1.ConversationService/CreateConversation",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        conv = data.get("conversation") or {}
        cid = conv.get("id") or conv.get("conversationId") or ""
        print(json.dumps({
            "ok": True,
            "conversationId": cid,
            "link": f"conversation://{cid}" if cid else "",
            "title": args.title,
            "handoff": str(handoff_path),
        }, ensure_ascii=False, indent=2))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
