#!/usr/bin/env python3
"""Media preprocessing CLI for agy-media-guard (Pillow + PyAV).

Subcommands:
  inspect <file>
  compress-image <file> [--max-dim 1920] [--quality 82] [--out <path>]
  crop-image <file> --box x1,y1,x2,y2 [--out <path>]
  compress-video <file> [--target-mb 2.4] [--max-height 720] [--fps 12] [--start 0] [--end 0] [--out <path>]
  slice-video <file> [--segments 4] [--max-height 720] [--fps 10] [--out-dir <dir>]
  extract-frames <file> [--count 8] [--max-dim 1280] [--out-dir <dir>]
  compress-audio <file> [--out <path>]
  bg-compress --input <file> --kind <video|image|audio> --out-dir <dir> [--config <path>]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from fractions import Fraction
from pathlib import Path
from typing import Any

from common import (
    MB,
    append_guard_log,
    file_fingerprint,
    fmt_mb,
    force_utf8_stdio,
    get_cache_dir,
    load_config,
    update_live_status,
)


def _record_compression_savings(kind: str, src_path: Path, orig_bytes: int, out_bytes: int) -> None:
    """Record bytes saved by media_prep.py (CLI or bg-compress) into live_status.json & guard.jsonl."""
    saved = max(0, int(orig_bytes) - int(out_bytes))
    if saved <= 0:
        return
    try:
        cfg = load_config()
        meta = {
            "image": ("image_compressed", "压制图片", {"images_compressed": 1}),
            "video": ("video_compressed", "压制视频", {"videos_compressed": 1}),
            "audio": ("audio_compressed", "压制音频", {}),
            "frames": ("frames_extracted", "视频抽帧", {"videos_compressed": 1}),
            "slice": ("video_sliced", "视频切片", {"videos_compressed": 1}),
        }
        event, action_cn, extra_delta = meta.get(kind, (f"{kind}_compressed", "压制媒体", {}))
        delta: dict[str, int] = {"bytes_saved": saved, **extra_delta}
        update_live_status(conv_id="", conv_snapshot=None, stats_delta=delta)
        append_guard_log(
            {
                "event": event,
                "level": "green",
                "conversationId": "",
                "model": "",
                "raw_mb": round(orig_bytes / MB, 2),
                "wire_mb": round(out_bytes / MB, 2),
                "red_mb": float(cfg.get("red_mb", 20.0)),
                "summary": f"{action_cn} {src_path.name}：{fmt_mb(orig_bytes)} → {fmt_mb(out_bytes)}（省下 {fmt_mb(saved)}）",
                "file": src_path.name,
            },
            cfg,
        )
    except Exception:
        pass


def _even(n: int) -> int:
    return max(2, (int(n) // 2) * 2)


def _compute_scaled_size(w: int, h: int, max_height: int) -> tuple[int, int]:
    if h <= max_height:
        return _even(w), _even(h)
    scale = max_height / float(h)
    return _even(round(w * scale)), _even(max_height)


def cmd_inspect(path: str) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {path}"}
    info: dict[str, Any] = {
        "ok": True,
        "path": str(p.resolve()),
        "size_bytes": p.stat().st_size,
        "size_mb": round(p.stat().st_size / MB, 3),
        "ext": p.suffix.lower(),
    }
    try:
        from PIL import Image
        with Image.open(p) as im:
            info.update({"kind": "image", "width": im.width, "height": im.height, "mode": im.mode, "format": im.format})
            return info
    except Exception:
        pass

    try:
        import av
        with av.open(str(p)) as container:
            dur = (container.duration / av.time_base) if container.duration else 0.0
            vstreams = [s for s in container.streams if s.type == "video"]
            astreams = [s for s in container.streams if s.type == "audio"]
            info["duration_sec"] = round(float(dur), 2)
            if vstreams:
                vs = vstreams[0]
                fps = float(vs.average_rate) if vs.average_rate else 0.0
                info.update({
                    "kind": "video",
                    "width": vs.codec_context.width,
                    "height": vs.codec_context.height,
                    "fps": round(fps, 2),
                    "codec": vs.codec_context.name,
                    "has_audio": bool(astreams),
                })
            elif astreams:
                as_ = astreams[0]
                info.update({
                    "kind": "audio",
                    "sample_rate": as_.codec_context.sample_rate,
                    "codec": as_.codec_context.name,
                })
            return info
    except Exception as exc:
        info["probe_note"] = str(exc)
        return info


def cmd_compress_image(
    src: str,
    max_dim: int = 1920,
    quality: int = 82,
    out: str | None = None,
) -> dict[str, Any]:
    from PIL import Image, ImageOps

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    out_dir = get_cache_dir() / "images"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(out) if out else (out_dir / f"{file_fingerprint(src)}_{p.stem[:40]}.jpg")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(p) as im:
        im = ImageOps.exif_transpose(im)
        orig_size = im.size
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            if im.mode == "P":
                im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1] if im.mode in ("RGBA", "LA") else None)
            im = bg
        elif im.mode != "RGB":
            im = im.convert("RGB")
        if max(im.size) > max_dim:
            im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        new_size = im.size
        im.save(out_path, format="JPEG", quality=quality, optimize=True, progressive=True)

    orig_b = p.stat().st_size
    out_b = out_path.stat().st_size
    _record_compression_savings("image", p, orig_b, out_b)
    return {
        "ok": True,
        "source": str(p.resolve()),
        "output": str(out_path.resolve()),
        "orig_bytes": orig_b,
        "out_bytes": out_b,
        "orig_dim": list(orig_size),
        "out_dim": list(new_size),
    }


def cmd_crop_image(src: str, box_str: str, out: str | None = None) -> dict[str, Any]:
    """Crop a region at original resolution so tiny text remains crystal clear.

    Supports pixel coords (x1,y1,x2,y2) or normalized ratios in [0, 1].
    """
    from PIL import Image, ImageOps

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    parts = [float(x.strip()) for x in box_str.split(",") if x.strip()]
    if len(parts) != 4:
        return {"ok": False, "error": "box 格式必须是 x1,y1,x2,y2（支持像素坐标或 0~1 比例）"}

    with Image.open(p) as im:
        im = ImageOps.exif_transpose(im)
        w, h = im.size
        x1, y1, x2, y2 = parts
        if all(0.0 <= v <= 1.0 for v in parts) and (x2 <= 1.0 and y2 <= 1.0) and (x2 - x1 <= 1.0):
            x1, y1, x2, y2 = int(round(x1 * w)), int(round(y1 * h)), int(round(x2 * w)), int(round(y2 * h))
        else:
            x1, y1, x2, y2 = int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2))
        x1 = max(0, min(w - 1, x1))
        y1 = max(0, min(h - 1, y1))
        x2 = max(x1 + 1, min(w, x2))
        y2 = max(y1 + 1, min(h, y2))

        cropped = im.crop((x1, y1, x2, y2))
        if cropped.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", cropped.size, (255, 255, 255))
            if cropped.mode == "P":
                cropped = cropped.convert("RGBA")
            bg.paste(cropped, mask=cropped.split()[-1] if cropped.mode in ("RGBA", "LA") else None)
            cropped = bg
        elif cropped.mode != "RGB":
            cropped = cropped.convert("RGB")

        out_dir = get_cache_dir() / "images"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = Path(out) if out else (out_dir / f"{file_fingerprint(src)}_{p.stem[:30]}_crop_{x1}_{y1}_{x2}_{y2}.png")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cropped.save(out_path, format="PNG", optimize=True)

    return {
        "ok": True,
        "source": str(p.resolve()),
        "output": str(out_path.resolve()),
        "crop_box_px": [x1, y1, x2, y2],
        "out_bytes": out_path.stat().st_size,
    }


def _transcode_video_segment(
    src: Path,
    out_path: Path,
    target_mb: float,
    max_height: int,
    target_fps: int,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    crf: int = 28,
) -> dict[str, Any]:
    import av

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(src)) as in_c:
        v_in = next((s for s in in_c.streams if s.type == "video"), None)
        if v_in is None:
            raise ValueError("输入文件不包含视频流")
        a_in = next((s for s in in_c.streams if s.type == "audio"), None)

        total_dur = (in_c.duration / av.time_base) if in_c.duration else 10.0
        seg_start = max(0.0, float(start_sec or 0.0))
        seg_end = float(end_sec) if (end_sec is not None and end_sec > seg_start) else float(total_dur)
        seg_dur = max(1.0, seg_end - seg_start)

        src_w = v_in.codec_context.width or 1280
        src_h = v_in.codec_context.height or 720
        out_w, out_h = _compute_scaled_size(src_w, src_h, max_height)

        src_fps = float(v_in.average_rate) if v_in.average_rate else float(target_fps)
        fps = max(1, min(int(round(src_fps)) if src_fps >= 1 else target_fps, int(target_fps)))

        # Compute target video bitrate within sane bounds
        audio_bps = 48_000 if a_in is not None else 0
        total_bps = int((target_mb * MB * 8.0 * 0.85) / seg_dur)
        video_bps = max(120_000, min(2_000_000, total_bps - audio_bps))

        if seg_start > 0:
            try:
                in_c.seek(int(seg_start * av.time_base), any_frame=False, backward=True)
            except Exception:
                pass

        with av.open(str(out_path), mode="w") as out_c:
            v_out = out_c.add_stream("libx264", rate=fps)
            v_out.width = out_w
            v_out.height = out_h
            v_out.pix_fmt = "yuv420p"
            v_out.bit_rate = video_bps
            v_out.options = {
                "preset": "veryfast",
                "crf": str(crf),
                "maxrate": str(int(video_bps * 1.25)),
                "bufsize": str(int(video_bps * 2.0)),
                "movflags": "+faststart",
            }

            a_out = None
            resampler = None
            if a_in is not None:
                try:
                    a_out = out_c.add_stream("aac", rate=24000)
                    a_out.bit_rate = 48_000
                    a_out.layout = "mono"
                    resampler = av.AudioResampler(format="fltp", layout="mono", rate=24000)
                except Exception:
                    a_out = None
                    resampler = None

            streams_to_decode = [v_in] + ([a_in] if a_out is not None else [])
            next_v_time = seg_start
            v_step = 1.0 / float(fps)
            v_pts = 0
            a_pts = 0
            written_frames = 0

            for packet in in_c.demux(*streams_to_decode):
                if packet.dts is None:
                    continue
                if packet.stream == v_in:
                    for frame in packet.decode():
                        ft = float(frame.time) if frame.time is not None else (written_frames * v_step)
                        if ft < seg_start:
                            continue
                        if end_sec is not None and ft > seg_end:
                            break
                        if ft + 1e-4 < next_v_time and written_frames > 0:
                            continue
                        next_v_time = max(next_v_time + v_step, ft + v_step * 0.5)
                        rf = frame.reformat(width=out_w, height=out_h, format="yuv420p")
                        rf.pts = v_pts
                        rf.time_base = Fraction(1, fps)
                        v_pts += 1
                        written_frames += 1
                        for out_pkt in v_out.encode(rf):
                            out_c.mux(out_pkt)
                elif a_out is not None and resampler is not None and packet.stream == a_in:
                    try:
                        for frame in packet.decode():
                            ft = float(frame.time) if frame.time is not None else seg_start
                            if ft < seg_start:
                                continue
                            if end_sec is not None and ft > seg_end:
                                continue
                            for rframe in resampler.resample(frame):
                                rframe.pts = a_pts
                                a_pts += rframe.samples
                                for out_pkt in a_out.encode(rframe):
                                    out_c.mux(out_pkt)
                    except Exception:
                        pass

            for out_pkt in v_out.encode():
                out_c.mux(out_pkt)
            if a_out is not None:
                try:
                    for out_pkt in a_out.encode():
                        out_c.mux(out_pkt)
                except Exception:
                    pass

    return {
        "output": str(out_path.resolve()),
        "out_bytes": out_path.stat().st_size,
        "out_mb": round(out_path.stat().st_size / MB, 3),
        "dim": [out_w, out_h],
        "fps": fps,
        "frames": written_frames,
        "start_sec": round(seg_start, 2),
        "end_sec": round(seg_end, 2),
    }


def cmd_compress_video(
    src: str,
    target_mb: float = 2.4,
    max_height: int = 720,
    fps: int = 12,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    out: str | None = None,
) -> dict[str, Any]:
    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    out_dir = get_cache_dir() / "videos"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(out) if out else (out_dir / f"{file_fingerprint(src)}_{p.stem[:36]}_compressed.mp4")

    res = _transcode_video_segment(
        src=p,
        out_path=out_path,
        target_mb=target_mb,
        max_height=max_height,
        target_fps=fps,
        start_sec=start_sec,
        end_sec=end_sec,
        crf=28,
    )
    # Second pass with smaller height & stronger CRF if still above target_mb * 1.15
    if res["out_bytes"] > int(target_mb * 1.15 * MB):
        res = _transcode_video_segment(
            src=p,
            out_path=out_path,
            target_mb=target_mb * 0.85,
            max_height=min(max_height, 480),
            target_fps=min(fps, 8),
            start_sec=start_sec,
            end_sec=end_sec,
            crf=33,
        )
    orig_b = p.stat().st_size
    res.update({"ok": True, "source": str(p.resolve()), "orig_bytes": orig_b})
    _record_compression_savings("video", p, orig_b, int(res.get("out_bytes", 0)))
    return res


def cmd_slice_video(
    src: str,
    segments: int = 4,
    target_mb: float = 2.2,
    max_height: int = 720,
    fps: int = 10,
    out_dir: str | None = None,
    record_stats: bool = True,
) -> dict[str, Any]:
    import av

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    with av.open(str(p)) as in_c:
        total_dur = (in_c.duration / av.time_base) if in_c.duration else 10.0

    n_seg = max(1, int(segments))
    dest_dir = Path(out_dir) if out_dir else (get_cache_dir() / "videos" / f"{file_fingerprint(src)}_{p.stem[:28]}_slices")
    dest_dir.mkdir(parents=True, exist_ok=True)

    seg_len = total_dur / float(n_seg)
    results = []
    for i in range(n_seg):
        s0 = i * seg_len
        s1 = total_dur if i == n_seg - 1 else (i + 1) * seg_len
        seg_out = dest_dir / f"seg_{i + 1:02d}_of_{n_seg:02d}.mp4"
        r = _transcode_video_segment(
            src=p,
            out_path=seg_out,
            target_mb=target_mb,
            max_height=max_height,
            target_fps=fps,
            start_sec=s0,
            end_sec=s1,
            crf=29,
        )
        results.append(r)

    orig_b = p.stat().st_size
    if record_stats:
        out_total = sum(int(r.get("out_bytes", 0)) for r in results)
        _record_compression_savings("slice", p, orig_b, out_total)
    return {
        "ok": True,
        "source": str(p.resolve()),
        "orig_bytes": orig_b,
        "duration_sec": round(float(total_dur), 2),
        "segments": results,
    }


def cmd_extract_frames(
    src: str,
    count: int = 8,
    max_dim: int = 1280,
    out_dir: str | None = None,
) -> dict[str, Any]:
    import av
    from PIL import Image

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}

    dest_dir = Path(out_dir) if out_dir else (get_cache_dir() / "videos" / f"{file_fingerprint(src)}_{p.stem[:28]}_frames")
    dest_dir.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, min(32, int(count)))

    saved: list[dict[str, Any]] = []
    with av.open(str(p)) as container:
        v_in = next((s for s in container.streams if s.type == "video"), None)
        if v_in is None:
            return {"ok": False, "error": "输入文件不包含视频流"}
        total_dur = (container.duration / av.time_base) if container.duration else 0.0
        targets = (
            [total_dur * (i + 0.5) / n_frames for i in range(n_frames)]
            if total_dur > 0
            else []
        )
        if targets:
            for idx, t in enumerate(targets, 1):
                try:
                    container.seek(int(t * av.time_base), any_frame=False, backward=True)
                except Exception:
                    pass
                got = None
                for frame in container.decode(v_in):
                    got = frame
                    if frame.time is None or frame.time >= t - 0.05:
                        break
                if got is not None:
                    img = got.to_image()
                    if max(img.size) > max_dim:
                        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                    fp = dest_dir / f"frame_{idx:02d}_{t:.1f}s.jpg"
                    img.save(fp, format="JPEG", quality=82, optimize=True)
                    saved.append({"path": str(fp.resolve()), "time_sec": round(t, 2), "bytes": fp.stat().st_size})
        else:
            # Fallback for containers without duration header
            all_frames = list(container.decode(v_in))
            step = max(1, len(all_frames) // n_frames)
            for idx, frame in enumerate(all_frames[::step][:n_frames], 1):
                img = frame.to_image()
                if max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
                fp = dest_dir / f"frame_{idx:02d}.jpg"
                img.save(fp, format="JPEG", quality=82, optimize=True)
                saved.append({"path": str(fp.resolve()), "bytes": fp.stat().st_size})

    orig_b = p.stat().st_size
    out_total = sum(int(x.get("bytes", 0)) for x in saved)
    if saved:
        _record_compression_savings("frames", p, orig_b, out_total)
    return {
        "ok": True,
        "source": str(p.resolve()),
        "orig_bytes": orig_b,
        "out_bytes": out_total,
        "frames": saved,
    }


def cmd_compress_audio(src: str, out: str | None = None) -> dict[str, Any]:
    import av

    p = Path(src)
    if not p.is_file():
        return {"ok": False, "error": f"文件不存在: {src}"}
    out_dir = get_cache_dir() / "videos"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = Path(out) if out else (out_dir / f"{file_fingerprint(src)}_{p.stem[:36]}_compressed.m4a")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with av.open(str(p)) as in_c:
        a_in = next((s for s in in_c.streams if s.type == "audio"), None)
        if a_in is None:
            return {"ok": False, "error": "输入文件不包含音频流"}
        with av.open(str(out_path), mode="w") as out_c:
            a_out = out_c.add_stream("aac", rate=24000)
            a_out.bit_rate = 48_000
            a_out.layout = "mono"
            resampler = av.AudioResampler(format="fltp", layout="mono", rate=24000)
            a_pts = 0
            for frame in in_c.decode(a_in):
                for rf in resampler.resample(frame):
                    rf.pts = a_pts
                    a_pts += rf.samples
                    for pkt in a_out.encode(rf):
                        out_c.mux(pkt)
            for pkt in a_out.encode():
                out_c.mux(pkt)

    orig_b = p.stat().st_size
    out_b = out_path.stat().st_size
    _record_compression_savings("audio", p, orig_b, out_b)
    return {
        "ok": True,
        "source": str(p.resolve()),
        "output": str(out_path.resolve()),
        "orig_bytes": orig_b,
        "out_bytes": out_b,
    }


def cmd_bg_compress(src: str, kind: str, out_dir: str, config_path: str | None = None) -> dict[str, Any]:
    if config_path:
        os.environ["AGY_MEDIA_GUARD_CONFIG"] = config_path
    cfg = load_config()
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    status_file = dest / "status.json"
    stem = Path(src).stem
    t0 = time.time()

    status_file.write_text(
        json.dumps({"status": "running", "source": src, "kind": kind, "started_at": t0}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    try:
        if kind == "image":
            out_file = dest / f"{stem}_compressed.jpg"
            res = cmd_compress_image(
                src,
                max_dim=int(cfg.get("image_max_dimension", 1920)),
                quality=int(cfg.get("image_jpeg_quality", 82)),
                out=str(out_file),
            )
            payload = {
                "status": "done",
                "source": src,
                "kind": kind,
                "output": res["output"],
                "outputs": [res["output"]],
                "orig_bytes": res["orig_bytes"],
                "out_bytes": res["out_bytes"],
                "elapsed_sec": round(time.time() - t0, 2),
            }
        elif kind == "video":
            out_file = dest / f"{stem}_compressed.mp4"
            res = cmd_compress_video(
                src,
                target_mb=float(cfg.get("video_target_mb", 2.4)),
                max_height=int(cfg.get("video_max_height", 720)),
                fps=int(cfg.get("video_fps", 12)),
                out=str(out_file),
            )
            outputs = [res["output"]]
            # If video is long (> 120s) or single compressed file still > max_video_mb, also slice cleanly
            max_v_bytes = int(float(cfg.get("max_video_mb", 3.0)) * MB)
            if res["out_bytes"] > max_v_bytes:
                n_seg = max(2, min(6, math.ceil(res["out_bytes"] / float(cfg.get("video_target_mb", 2.4) * MB))))
                sres = cmd_slice_video(
                    src,
                    segments=n_seg,
                    target_mb=float(cfg.get("video_target_mb", 2.4)),
                    max_height=min(int(cfg.get("video_max_height", 720)), 540),
                    fps=min(int(cfg.get("video_fps", 12)), 10),
                    out_dir=str(dest / "slices"),
                    record_stats=False,
                )
                outputs = [s["output"] for s in sres.get("segments", [])]
            payload = {
                "status": "done",
                "source": src,
                "kind": kind,
                "output": outputs[0],
                "outputs": outputs,
                "orig_bytes": res["orig_bytes"],
                "out_bytes": res["out_bytes"],
                "elapsed_sec": round(time.time() - t0, 2),
            }
        else:
            out_file = dest / f"{stem}_compressed.m4a"
            res = cmd_compress_audio(src, out=str(out_file))
            payload = {
                "status": "done",
                "source": src,
                "kind": kind,
                "output": res["output"],
                "outputs": [res["output"]],
                "orig_bytes": res["orig_bytes"],
                "out_bytes": res["out_bytes"],
                "elapsed_sec": round(time.time() - t0, 2),
            }

        status_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload
    except Exception as exc:
        err_payload = {
            "status": "error",
            "source": src,
            "kind": kind,
            "error": str(exc),
            "elapsed_sec": round(time.time() - t0, 2),
        }
        status_file.write_text(json.dumps(err_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return err_payload


def main() -> None:
    force_utf8_stdio()
    cfg = load_config()
    parser = argparse.ArgumentParser(description="agy-media-guard media preprocessing CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect")
    p_ins.add_argument("input")

    p_ci = sub.add_parser("compress-image")
    p_ci.add_argument("input")
    p_ci.add_argument("--max-dim", type=int, default=int(cfg.get("image_max_dimension", 1920)))
    p_ci.add_argument("--quality", type=int, default=int(cfg.get("image_jpeg_quality", 82)))
    p_ci.add_argument("--out", default=None)

    p_crop = sub.add_parser("crop-image")
    p_crop.add_argument("input")
    p_crop.add_argument("--box", required=True, help="x1,y1,x2,y2 (pixels or 0..1 ratios)")
    p_crop.add_argument("--out", default=None)

    p_cv = sub.add_parser("compress-video")
    p_cv.add_argument("input")
    p_cv.add_argument("--target-mb", type=float, default=float(cfg.get("video_target_mb", 2.4)))
    p_cv.add_argument("--max-height", type=int, default=int(cfg.get("video_max_height", 720)))
    p_cv.add_argument("--fps", type=int, default=int(cfg.get("video_fps", 12)))
    p_cv.add_argument("--start", type=float, default=0.0)
    p_cv.add_argument("--end", type=float, default=None)
    p_cv.add_argument("--out", default=None)

    p_sv = sub.add_parser("slice-video")
    p_sv.add_argument("input")
    p_sv.add_argument("--segments", type=int, default=4)
    p_sv.add_argument("--target-mb", type=float, default=float(cfg.get("video_target_mb", 2.4)))
    p_sv.add_argument("--max-height", type=int, default=int(cfg.get("video_max_height", 720)))
    p_sv.add_argument("--fps", type=int, default=min(10, int(cfg.get("video_fps", 12))))
    p_sv.add_argument("--out-dir", default=None)

    p_ef = sub.add_parser("extract-frames")
    p_ef.add_argument("input")
    p_ef.add_argument("--count", type=int, default=8)
    p_ef.add_argument("--max-dim", type=int, default=1280)
    p_ef.add_argument("--out-dir", default=None)

    p_ca = sub.add_parser("compress-audio")
    p_ca.add_argument("input")
    p_ca.add_argument("--out", default=None)

    p_bg = sub.add_parser("bg-compress")
    p_bg.add_argument("--input", required=True)
    p_bg.add_argument("--kind", required=True, choices=["video", "image", "audio"])
    p_bg.add_argument("--out-dir", required=True)
    p_bg.add_argument("--config", default=None)

    args = parser.parse_args()
    if args.cmd == "inspect":
        res = cmd_inspect(args.input)
    elif args.cmd == "compress-image":
        res = cmd_compress_image(args.input, args.max_dim, args.quality, args.out)
    elif args.cmd == "crop-image":
        res = cmd_crop_image(args.input, args.box, args.out)
    elif args.cmd == "compress-video":
        res = cmd_compress_video(args.input, args.target_mb, args.max_height, args.fps, args.start, args.end, args.out)
    elif args.cmd == "slice-video":
        res = cmd_slice_video(args.input, args.segments, args.target_mb, args.max_height, args.fps, args.out_dir)
    elif args.cmd == "extract-frames":
        res = cmd_extract_frames(args.input, args.count, args.max_dim, args.out_dir)
    elif args.cmd == "compress-audio":
        res = cmd_compress_audio(args.input, args.out)
    elif args.cmd == "bg-compress":
        res = cmd_bg_compress(args.input, args.kind, args.out_dir, args.config)
    else:
        res = {"ok": False, "error": f"Unknown command: {args.cmd}"}

    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("ok", True) and res.get("status") != "done":
        sys.exit(1)


if __name__ == "__main__":
    main()
