#!/usr/bin/env python3
"""Zero-LLM millisecond local handoff generator for agy-media-guard."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from common import (
    extract_tool_path,
    fmt_mb,
    get_cache_dir,
    to_file_uri,
)

USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)


def _clean_user_text(raw: str, max_len: int = 320) -> str:
    if not raw:
        return ""
    m = USER_REQ_RE.search(raw)
    text = m.group(1) if m else raw
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        return text[:max_len] + "…"
    return text


def _extract_touched_files(rows: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    modified: list[str] = []
    read_files: list[str] = []
    mod_seen: set[str] = set()
    read_seen: set[str] = set()

    for row in rows:
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        for tc in row.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            name = (tc.get("name") or "").lower()
            args = tc.get("args") or tc.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            if not isinstance(args, dict):
                continue

            if name in ("write_file", "edit_file"):
                _, p = extract_tool_path(args)
                if p and p.lower() not in mod_seen:
                    mod_seen.add(p.lower())
                    modified.append(p)
            elif "apply_edits" in name:
                for ed in args.get("edits") or []:
                    if isinstance(ed, dict) and ed.get("path"):
                        p = str(ed["path"])
                        if p.lower() not in mod_seen:
                            mod_seen.add(p.lower())
                            modified.append(p)
            elif name in ("read_file", "view_file"):
                _, p = extract_tool_path(args)
                if p and p.lower() not in read_seen:
                    read_seen.add(p.lower())
                    read_files.append(p)
    return modified[:25], read_files[:20]


def generate_handoff(
    payload: dict[str, Any],
    audit: dict[str, Any],
    reason: str = "媒体传输载荷达到 20 MB 红灯熔断线",
    bg_jobs: list[dict[str, Any]] | None = None,
) -> tuple[Path, str]:
    """Write a local zero-LLM handoff markdown file and return (path, copyable_prompt)."""
    conv_id = payload.get("conversationId") or "unknown"
    short_id = conv_id[:8]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = get_cache_dir() / "handoffs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"handoff_{short_id}_{ts}.md"

    all_rows: list[dict[str, Any]] = audit.get("transcript_rows") or []
    active_rows: list[dict[str, Any]] = audit.get("active_rows") or []

    # Extract user goals & recent user inputs
    user_msgs: list[str] = []
    for r in all_rows:
        if r.get("type") == "USER_INPUT":
            cleaned = _clean_user_text(r.get("content") or "", max_len=360)
            if cleaned:
                user_msgs.append(cleaned)

    last_user_input = _clean_user_text(payload.get("lastUserInput") or "", max_len=360)
    if last_user_input and (not user_msgs or user_msgs[-1] != last_user_input):
        user_msgs.append(last_user_input)

    initial_goal = user_msgs[0] if user_msgs else "（未能从记录中提取首轮目标）"
    recent_users = user_msgs[-5:]

    # Extract last checkpoint summary if present
    cp_summary = ""
    last_cp_pos = audit.get("last_checkpoint_pos", -1)
    if last_cp_pos >= 0 and last_cp_pos < len(all_rows):
        cp_text = all_rows[last_cp_pos].get("content") or ""
        if isinstance(cp_text, str) and cp_text.strip():
            cp_summary = cp_text.strip()[:1200]

    # Recent assistant tool actions / thinking snippet
    recent_actions: list[str] = []
    for r in reversed(active_rows):
        if r.get("type") == "PLANNER_RESPONSE":
            tcs = [tc.get("name") for tc in (r.get("tool_calls") or []) if isinstance(tc, dict) and tc.get("name")]
            if tcs:
                recent_actions.append(f"- 第 {r.get('step_index')} 步调用工具：`{', '.join(tcs[:6])}`")
            if len(recent_actions) >= 8:
                break
    recent_actions.reverse()

    modified_files, read_files = _extract_touched_files(active_rows or all_rows)
    workspaces = payload.get("workspacePaths") or []
    media_items = sorted(
        audit.get("media_items") or [],
        key=lambda x: x.get("wire_bytes", 0),
        reverse=True,
    )

    lines: list[str] = [
        "# AGY 对话交接卡（零模型自动生成）",
        "",
        f"- **生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- **原对话 ID**：`{conv_id}`",
        f"- **触发原因**：{reason}",
        f"- **工作区**：`{', '.join(workspaces) if workspaces else (payload.get('cwd') or '未指定')}`",
        f"- **当前累计媒体载荷**：原始 `{fmt_mb(audit['raw_media_bytes'])}` / 折算传输 `{fmt_mb(audit['wire_media_bytes'])}`（共 {len(media_items)} 次媒体条目）",
        "",
        "---",
        "",
        "## 一、原始任务目标",
        "",
        f"> {initial_goal}",
        "",
        "## 二、最近几轮用户要求（按时间顺序）",
        "",
    ]
    for idx, msg in enumerate(recent_users, 1):
        lines.append(f"{idx}. {msg}")

    if cp_summary:
        lines += [
            "",
            "## 三、最近一次历史压缩（CHECKPOINT）摘要",
            "",
            cp_summary,
        ]

    lines += ["", "## 四、已创建/修改过的文件", ""]
    if modified_files:
        for p in modified_files:
            lines.append(f"- `{p}`")
    else:
        lines.append("- （本阶段未记录到文件修改，或仅进行了分析/查询）")

    if read_files:
        lines += ["", "### 最近参考读取的关键文件（节选）", ""]
        for p in read_files[:12]:
            lines.append(f"- `{p}`")

    if recent_actions:
        lines += ["", "## 五、中断前最近执行步骤", ""] + recent_actions

    if media_items:
        lines += [
            "",
            "## 六、原对话占用体积最大的媒体（新对话切勿直接整包重读）",
            "",
            "| 来源 | 类型 | 原始大小 | 折算传输 | 文件路径 |",
            "| :--- | :--- | ---: | ---: | :--- |",
        ]
        for it in media_items[:8]:
            lines.append(
                f"| {it['source']} | {it['kind']} | {fmt_mb(it['raw_bytes'])} | {fmt_mb(it['wire_bytes'])} | `{it['path']}` |"
            )

    if bg_jobs:
        lines += [
            "",
            "## 七、后台自动压缩中的刚上传大文件（新对话直接用压缩版）",
            "",
        ]
        for job in bg_jobs:
            lines.append(f"- **原文件**：`{job['source_path']}`（{fmt_mb(job['raw_bytes'])}）")
            lines.append(f"  - **压缩输出目录**：`{job['out_dir']}`")
            lines.append(f"  - **预计输出主文件**：`{job['expected_output']}`")
            lines.append(f"  - **进度状态文件**：`{job['status_file']}`（状态变为 `done` 即可用；视频优先派子代理看）")

    relay_prompt = (
        f"请先读取交接卡 {str(out_path)}，接手我上一个对话的全部目标、进度和相关文件，"
        f"然后继续推进刚才未完成的任务。（如涉及图片或视频，请优先使用压缩后的路径并派子代理查看，不要把大原片塞进主对话。）"
    )
    if bg_jobs:
        bg_paths = "、".join(job["expected_output"] for job in bg_jobs[:3])
        relay_prompt += f" 刚上传的大文件已安排后台压缩，输出位于：{bg_paths}（若还在生成可先检查状态文件）。"

    lines += [
        "",
        "---",
        "",
        "## 八、一键接力口令（复制下面这句发到新对话）",
        "",
        "```text",
        relay_prompt,
        "```",
        "",
        f"原对话完整日志：`{payload.get('transcriptPath') or '无'}`",
    ]

    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path, relay_prompt
