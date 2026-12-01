#!/usr/bin/env python3
"""Shared stdlib-only helpers for agy-media-guard hooks.

Keep this module strictly stdlib-only so hot-path hooks start in ~45ms.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".tif", ".tiff", ".heic", ".heif", ".avif",
}
VIDEO_EXTS = {
    ".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v",
    ".wmv", ".flv", ".mpeg", ".mpg", ".ts", ".3gp",
}
AUDIO_EXTS = {
    ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma", ".opus",
}
PDF_EXTS = {".pdf"}

DEFAULT_CONFIG: dict[str, Any] = {
    "yellow_mb": 14.0,
    "red_mb": 20.0,
    "base64_overhead_factor": 1.3333,
    "yellow_rewarn_delta_mb": 2.0,
    "show_session_start_banner": True,
    "enable_floating_pill": True,
    "progress_step_mb": 3.0,
    "max_log_entries": 400,
    "max_image_mb": 1.5,
    "image_max_dimension": 1920,
    "image_jpeg_quality": 82,
    "max_video_mb": 3.0,
    "max_audio_mb": 3.0,
    "max_pdf_mb": 5.0,
    "max_full_text_read_mb": 5.0,
    "text_warn_mb": 6.0,
    "video_target_mb": 2.4,
    "video_max_height": 720,
    "video_fps": 12,
    "safe_escape_models": ["argon", "flash"],
    "force_bypass_keyword": "[强制放行]",
    "raw_image_keyword": "[原图]",
    "background_compress_on_red_upload": True,
    "cache_retention_days": 7,
}

MB = 1024 * 1024


def force_utf8_stdio() -> None:
    for stream_name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def get_cache_dir() -> Path:
    override = os.environ.get("AGY_MEDIA_GUARD_CACHE_DIR", "").strip()
    base = Path(override) if override else (PLUGIN_ROOT / ".cache")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_config_path() -> Path:
    override = os.environ.get("AGY_MEDIA_GUARD_CONFIG", "").strip()
    return Path(override) if override else (PLUGIN_ROOT / "config.json")


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    p = get_config_path()
    try:
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if not k.startswith("_"):
                        cfg[k] = v
    except Exception:
        pass
    return cfg


def read_hook_stdin() -> dict[str, Any]:
    force_utf8_stdio()
    raw = sys.stdin.read()
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_hook_stdout(obj: dict[str, Any]) -> None:
    force_utf8_stdio()
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def normalize_file_path(raw_path: str) -> str:
    if not raw_path:
        return ""
    p = raw_path.strip()
    if p.lower().startswith("file://"):
        parsed = urlparse(p)
        p = unquote(parsed.path)
        if os.name == "nt" and len(p) >= 3 and p[0] == "/" and p[2] == ":":
            p = p[1:]
    try:
        return os.path.abspath(p)
    except Exception:
        return p


def path_key(raw_path: str) -> str:
    norm = normalize_file_path(raw_path)
    return os.path.normcase(norm) if norm else ""


def to_file_uri(path: str | Path) -> str:
    p = Path(path).resolve()
    return "file:///" + str(p).replace("\\", "/")


def classify_media_ext(path: str, mime_type: str = "") -> str | None:
    ext = Path(path).suffix.lower() if path else ""
    if ext in IMAGE_EXTS:
        return "image"
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in PDF_EXTS:
        return "pdf"
    mt = (mime_type or "").lower()
    if mt.startswith("image/"):
        return "image"
    if mt.startswith("video/"):
        return "video"
    if mt.startswith("audio/"):
        return "audio"
    if mt == "application/pdf":
        return "pdf"
    return None


def fmt_mb(num_bytes: int | float) -> str:
    return f"{num_bytes / MB:.2f} MB"


def parse_iso_ts(ts_str: str | None) -> float | None:
    if not ts_str:
        return None
    try:
        s = ts_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def safe_file_size(path: str) -> int:
    try:
        if path and os.path.isfile(path):
            return os.path.getsize(path)
    except Exception:
        pass
    return 0


def is_in_cache(path: str) -> bool:
    try:
        cache_norm = os.path.normcase(os.path.abspath(str(get_cache_dir())))
        target_norm = os.path.normcase(os.path.abspath(path))
        return target_norm == cache_norm or target_norm.startswith(cache_norm + os.sep)
    except Exception:
        return False


def file_fingerprint(path: str) -> str:
    try:
        st = os.stat(path)
        sig = f"{path_key(path)}|{st.st_size}|{int(st.st_mtime_ns)}"
    except Exception:
        sig = path_key(path)
    return hashlib.sha1(sig.encode("utf-8", errors="ignore")).hexdigest()[:16]


def single_file_limit_bytes(kind: str, cfg: dict[str, Any]) -> int:
    if kind == "image":
        return int(float(cfg.get("max_image_mb", 1.5)) * MB)
    if kind == "video":
        return int(float(cfg.get("max_video_mb", 3.0)) * MB)
    if kind == "audio":
        return int(float(cfg.get("max_audio_mb", 3.0)) * MB)
    if kind == "pdf":
        return int(float(cfg.get("max_pdf_mb", 5.0)) * MB)
    return 0


def infer_brain_dir(payload: dict[str, Any]) -> Path | None:
    art = payload.get("artifactDirectoryPath") or ""
    if art:
        p = Path(normalize_file_path(art))
        if p.exists():
            return p
    tp = payload.get("transcriptPath") or ""
    if tp:
        p = Path(normalize_file_path(tp))
        # Typically: <brain>/<cid>/.system_generated/logs/transcript.jsonl
        for parent in p.parents:
            if (parent / ".user_uploaded").is_dir() or (parent / ".system_generated").is_dir():
                return parent
    cid = payload.get("conversationId") or ""
    if cid:
        cand = Path.home() / ".gemini" / "antigravity" / "brain" / cid
        if cand.is_dir():
            return cand
    return None


def extract_tool_path(args: dict[str, Any]) -> tuple[str | None, str]:
    if not isinstance(args, dict):
        return None, ""
    for k in ("Path", "AbsolutePath", "path", "file_path", "FilePath"):
        val = args.get(k)
        if isinstance(val, str) and val.strip():
            return k, normalize_file_path(val)
    return None, ""


def audit_conversation(payload: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Audit active context media & text load since the last CHECKPOINT."""
    factor = float(cfg.get("base64_overhead_factor", 1.3333))
    tp_raw = payload.get("transcriptPath") or ""
    tp = Path(normalize_file_path(tp_raw)) if tp_raw else None
    brain_dir = infer_brain_dir(payload)

    rows: list[dict[str, Any]] = []
    if tp and tp.is_file():
        try:
            with tp.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            rows.append(obj)
                    except Exception:
                        continue
        except Exception:
            rows = []

    # Locate the latest completed CHECKPOINT (compaction / auto-clean boundary)
    last_cp_pos = -1
    last_cp_step_index: str | int | None = None
    last_cp_ts: float | None = None
    for idx, row in enumerate(rows):
        if row.get("type") == "CHECKPOINT" and row.get("status") in (None, "", "DONE"):
            last_cp_pos = idx
            last_cp_step_index = row.get("step_index", idx)
            last_cp_ts = parse_iso_ts(row.get("created_at"))

    seen_uploaded_before: set[str] = set()
    for row in rows[: max(0, last_cp_pos + 1)]:
        if row.get("type") == "USER_INPUT":
            for m in row.get("media") or []:
                if isinstance(m, dict):
                    uri = m.get("uri") or m.get("path") or ""
                    if uri:
                        seen_uploaded_before.add(path_key(uri))

    active_rows = rows[last_cp_pos + 1 :] if last_cp_pos >= 0 else rows
    media_items: list[dict[str, Any]] = []
    seen_uploaded_after: set[str] = set()
    latest_user_media: list[dict[str, Any]] = []
    text_bytes = 0

    n = len(active_rows)
    for i, row in enumerate(active_rows):
        rtype = row.get("type")
        step_index = row.get("step_index", i)

        content = row.get("content")
        if isinstance(content, str):
            text_bytes += len(content.encode("utf-8", errors="ignore"))

        if rtype == "USER_INPUT":
            this_turn_media: list[dict[str, Any]] = []
            for m in row.get("media") or []:
                if not isinstance(m, dict):
                    continue
                uri = m.get("uri") or m.get("path") or ""
                norm = normalize_file_path(uri)
                mime = m.get("mime_type") or m.get("mimeType") or ""
                kind = classify_media_ext(norm, mime) or "image"
                raw_sz = safe_file_size(norm)
                if raw_sz <= 0:
                    continue
                seen_uploaded_after.add(path_key(norm))
                item = {
                    "path": norm,
                    "name": Path(norm).name,
                    "kind": kind,
                    "source": "user_upload",
                    "step_index": step_index,
                    "raw_bytes": raw_sz,
                    "wire_bytes": int(round(raw_sz * factor)),
                }
                media_items.append(item)
                this_turn_media.append(item)
            latest_user_media = this_turn_media

        elif rtype == "PLANNER_RESPONSE":
            tcs = row.get("tool_calls") or []
            if not isinstance(tcs, list) or not tcs:
                continue
            # Collect subsequent GENERIC steps that belong to this PLANNER_RESPONSE
            generic_results: list[dict[str, Any]] = []
            j = i + 1
            while j < n and len(generic_results) < len(tcs):
                nxt = active_rows[j]
                nxt_type = nxt.get("type")
                if nxt_type == "GENERIC":
                    generic_results.append(nxt)
                elif nxt_type in ("PLANNER_RESPONSE", "USER_INPUT", "CHECKPOINT"):
                    break
                j += 1

            for k, tc in enumerate(tcs):
                if not isinstance(tc, dict):
                    continue
                tname = (tc.get("name") or "").lower()
                if tname not in ("read_file", "view_file"):
                    continue
                # Must have a corresponding completed GENERIC step; denied/failed reads do NOT enter context
                if k >= len(generic_results):
                    continue
                res_step = generic_results[k]
                if res_step.get("status") != "DONE":
                    continue
                args = tc.get("args") or tc.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except Exception:
                        args = {}
                _, fpath = extract_tool_path(args)
                if not fpath:
                    continue
                kind = classify_media_ext(fpath)
                # Prefer actual loaded media bytes recorded on the completed GENERIC step
                # (e.g. compressed JPEG after PreToolUse overwrite) instead of pre-overwrite raw file.
                actual_media = [
                    m for m in (res_step.get("media") or [])
                    if isinstance(m, dict)
                    and safe_file_size(normalize_file_path(m.get("uri") or m.get("path") or "")) > 0
                ]
                if actual_media:
                    for am in actual_media:
                        am_path = normalize_file_path(am.get("uri") or am.get("path") or "")
                        am_mime = am.get("mime_type") or am.get("mimeType") or ""
                        am_kind = classify_media_ext(am_path, am_mime) or kind or "image"
                        am_sz = safe_file_size(am_path)
                        if am_sz <= 0:
                            continue
                        media_items.append({
                            "path": am_path,
                            "name": Path(fpath).name,
                            "kind": am_kind,
                            "source": "read_file",
                            "step_index": step_index,
                            "raw_bytes": am_sz,
                            "wire_bytes": int(round(am_sz * factor)),
                        })
                    continue
                if not kind:
                    continue
                raw_sz = safe_file_size(fpath)
                if raw_sz <= 0:
                    continue
                media_items.append({
                    "path": fpath,
                    "name": Path(fpath).name,
                    "kind": kind,
                    "source": "read_file",
                    "step_index": step_index,
                    "raw_bytes": raw_sz,
                    "wire_bytes": int(round(raw_sz * factor)),
                })

    # Fallback check: catch brand-new files in .user_uploaded not yet flushed into transcript.jsonl
    fresh_uploads: list[dict[str, Any]] = []
    if brain_dir:
        uu_dir = brain_dir / ".user_uploaded"
        if uu_dir.is_dir():
            try:
                for entry in sorted(uu_dir.iterdir(), key=lambda x: x.stat().st_mtime):
                    if not entry.is_file():
                        continue
                    norm = normalize_file_path(str(entry))
                    pk = path_key(norm)
                    if pk in seen_uploaded_before or pk in seen_uploaded_after:
                        continue
                    st = entry.stat()
                    if last_cp_ts is not None and st.st_mtime <= last_cp_ts:
                        continue
                    kind = classify_media_ext(norm) or "image"
                    raw_sz = st.st_size
                    if raw_sz <= 0:
                        continue
                    item = {
                        "path": norm,
                        "name": entry.name,
                        "kind": kind,
                        "source": "fresh_user_upload",
                        "step_index": "pending",
                        "raw_bytes": raw_sz,
                        "wire_bytes": int(round(raw_sz * factor)),
                    }
                    media_items.append(item)
                    fresh_uploads.append(item)
            except Exception:
                pass

    raw_media_bytes = sum(it["raw_bytes"] for it in media_items)
    wire_media_bytes = sum(it["wire_bytes"] for it in media_items)

    # Identify brand-new oversized uploaded media candidates for async background compression
    recent_uploads = fresh_uploads if fresh_uploads else latest_user_media
    oversized_recent_uploads: list[dict[str, Any]] = []
    for it in recent_uploads:
        lim = single_file_limit_bytes(it["kind"], cfg)
        if lim > 0 and it["raw_bytes"] > lim and it["kind"] in ("video", "image", "audio"):
            oversized_recent_uploads.append(it)

    return {
        "raw_media_bytes": raw_media_bytes,
        "wire_media_bytes": wire_media_bytes,
        "text_bytes": text_bytes,
        "media_items": media_items,
        "oversized_recent_uploads": oversized_recent_uploads,
        "last_checkpoint_pos": last_cp_pos,
        "last_checkpoint_step_index": last_cp_step_index,
        "last_checkpoint_ts": last_cp_ts,
        "active_step_count": len(active_rows),
        "brain_dir": str(brain_dir) if brain_dir else "",
        "transcript_rows": rows,
        "active_rows": active_rows,
    }


def cleanup_old_cache(cfg: dict[str, Any], force: bool = False) -> int:
    """Silently remove cached artifacts older than cache_retention_days.

    Throttled to run at most once every 6 hours unless force=True.
    """
    cache = get_cache_dir()
    stamp = cache / ".last_cleanup"
    now = time.time()
    if not force and stamp.is_file():
        try:
            if now - stamp.stat().st_mtime < 6 * 3600:
                return 0
        except Exception:
            pass

    retention_days = max(1, int(cfg.get("cache_retention_days", 7)))
    cutoff = now - retention_days * 86400
    removed = 0
    for sub in ("images", "videos", "bg", "handoffs", "state"):
        target_dir = cache / sub
        if not target_dir.is_dir():
            continue
        for root, dirs, files in os.walk(target_dir, topdown=False):
            for fn in files:
                fp = Path(root) / fn
                try:
                    if fp.stat().st_mtime < cutoff:
                        fp.unlink(missing_ok=True)
                        removed += 1
                except Exception:
                    pass
            for dn in dirs:
                dp = Path(root) / dn
                try:
                    if not any(dp.iterdir()):
                        dp.rmdir()
                except Exception:
                    pass

    try:
        stamp.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")
    except Exception:
        pass
    return removed


def load_conv_state(conv_id: str) -> dict[str, Any]:
    if not conv_id:
        return {}
    p = get_cache_dir() / "state" / f"{conv_id}.json"
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
    except Exception:
        pass
    return {}


def _atomic_replace_retry(tmp: Path, dst: Path, retries: int = 12, delay: float = 0.015) -> bool:
    """Replace dst with tmp with brief retries for transient Windows reader locks."""
    for attempt in range(max(1, retries)):
        try:
            os.replace(tmp, dst)
            return True
        except PermissionError:
            if attempt + 1 >= retries:
                break
            time.sleep(delay)
        except Exception:
            break
    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    return False


@contextlib.contextmanager
def _cache_file_lock(lock_path: Path, timeout_sec: float = 2.0) -> Iterator[None]:
    """Cross-process advisory file lock so concurrent hooks never drop stats updates."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = None
    locked = False
    try:
        fh = open(lock_path, "a+b")
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        deadline = time.monotonic() + max(0.2, timeout_sec)
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.01)
        else:
            import fcntl
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.01)
        yield
    finally:
        if fh is not None:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except Exception:
                    pass
            try:
                fh.close()
            except Exception:
                pass


def save_conv_state(conv_id: str, state: dict[str, Any]) -> None:
    if not conv_id:
        return
    state_dir = get_cache_dir() / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    p = state_dir / f"{conv_id}.json"
    tmp = state_dir / f"{conv_id}.{os.getpid()}.tmp"
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        _atomic_replace_retry(tmp, p)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


def render_progress_bar(wire_bytes: int | float, red_bytes: int | float, width: int = 10) -> str:
    ratio = 0.0 if red_bytes <= 0 else max(0.0, min(1.0, float(wire_bytes) / float(red_bytes)))
    filled = int(round(ratio * width))
    return "[" + ("▓" * filled) + ("░" * (width - filled)) + "]"


def append_guard_log(entry: dict[str, Any], cfg: dict[str, Any]) -> None:
    """Append a structured JSONL event into .cache/guard.jsonl with automatic rolling trim."""
    cache = get_cache_dir()
    log_path = cache / "guard.jsonl"
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        **entry,
    }
    try:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        return

    max_entries = max(50, int(cfg.get("max_log_entries", 400)))
    try:
        # Trim only when file grows noticeably past cap (cheap size heuristic first)
        if log_path.stat().st_size > max_entries * 260:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > max_entries + 40:
                kept = lines[-max_entries:]
                tmp = cache / f"guard.{os.getpid()}.tmp"
                tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
                _atomic_replace_retry(tmp, log_path)
    except Exception:
        pass


def update_live_status(
    conv_id: str,
    conv_snapshot: dict[str, Any] | None = None,
    stats_delta: dict[str, int] | None = None,
) -> None:
    """Atomically update .cache/live_status.json for the Sidecar UI dashboard (process-locked)."""
    cache = get_cache_dir()
    status_path = cache / "live_status.json"
    lock_path = cache / "live_status.lock"
    with _cache_file_lock(lock_path, timeout_sec=2.5):
        data: dict[str, Any] = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "active_conversation_id": "",
            "stats": {
                "checks": 0,
                "images_compressed": 0,
                "bytes_saved": 0,
                "videos_blocked": 0,
                "yellow_alerts": 0,
                "red_stops": 0,
            },
            "conversations": {},
        }
        try:
            if status_path.is_file():
                loaded = json.loads(status_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update(loaded)
                    if not isinstance(data.get("stats"), dict):
                        data["stats"] = {}
                    if not isinstance(data.get("conversations"), dict):
                        data["conversations"] = {}
        except Exception:
            pass

        now_iso = datetime.now(timezone.utc).isoformat()
        data["updated_at"] = now_iso

        stats = data["stats"]
        for k in ("checks", "images_compressed", "bytes_saved", "videos_blocked", "yellow_alerts", "red_stops"):
            stats.setdefault(k, 0)
        if stats_delta:
            for k, v in stats_delta.items():
                stats[k] = int(stats.get(k, 0)) + int(v)

        if conv_id:
            data["active_conversation_id"] = conv_id
            if conv_snapshot is not None:
                convs = data["conversations"]
                existing = convs.get(conv_id) if isinstance(convs.get(conv_id), dict) else {}
                merged = dict(existing)
                merged.update(conv_snapshot)
                merged["conversationId"] = conv_id
                merged["updated_at"] = now_iso
                convs[conv_id] = merged
                # Keep most recent 25 conversations so live_status.json stays tiny
                if len(convs) > 25:
                    sorted_ids = sorted(
                        convs.keys(),
                        key=lambda cid: str(convs[cid].get("updated_at", "")),
                        reverse=True,
                    )
                    data["conversations"] = {cid: convs[cid] for cid in sorted_ids[:25]}

        tmp = cache / f"live_status.{os.getpid()}.tmp"
        try:
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            _atomic_replace_retry(tmp, status_path)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass

