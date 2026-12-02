#!/usr/bin/env python3
"""Zero-mock end-to-end verification suite for agy-media-guard.

Invokes the actual Windows cmd /c commands declared in hooks.json over stdin/stdout,
generates real PNG images (Pillow) and real H.264 MP4 videos (PyAV), and asserts
every user-observable behavior.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from fractions import Fraction
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

from common import append_guard_log, cleanup_old_cache, load_config  # noqa: E402

MB = 1024 * 1024


def _make_noisy_png(path: Path, width: int = 1200, height: int = 900) -> Path:
    """Create a real valid PNG > 2 MB using high-entropy pixels."""
    from PIL import Image

    raw = os.urandom(width * height * 3)
    im = Image.frombytes("RGB", (width, height), raw)
    im.save(path, format="PNG", compress_level=1)
    assert path.stat().st_size > 2.0 * MB, f"Expected PNG > 2MB, got {path.stat().st_size}"
    return path


def _make_real_mp4(path: Path, width: int = 854, height: int = 480, fps: int = 12, seconds: int = 4) -> Path:
    """Create a real playable H.264 MP4 > 3.4 MB using PyAV with high-entropy frames."""
    import av
    from PIL import Image

    with av.open(str(path), mode="w") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        stream.bit_rate = 8_000_000
        stream.options = {"preset": "ultrafast", "crf": "10"}
        total = fps * seconds
        for i in range(total):
            # High-entropy RGB image produces real multi-MB H.264 stream
            raw = os.urandom(width * height * 3)
            img = Image.frombytes("RGB", (width, height), raw)
            frame = av.VideoFrame.from_image(img).reformat(width=width, height=height, format="yuv420p")
            frame.pts = i
            frame.time_base = Fraction(1, fps)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    assert path.stat().st_size > 3.2 * MB, f"Expected MP4 > 3.2MB, got {path.stat().st_size}"
    return path


def _make_sized_media(path: Path, size_bytes: int) -> Path:
    with path.open("wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + b"\x00" * max(0, size_bytes - 8))
    return path


def _write_transcript(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


class TestAgyMediaGuardE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="agy_mg_e2e_"))
        cls.cache_dir = cls.tmp_root / "cache"
        cls.cache_dir.mkdir(parents=True, exist_ok=True)
        cls.fixtures_dir = cls.tmp_root / "fixtures"
        cls.fixtures_dir.mkdir(parents=True, exist_ok=True)

        hooks_cfg = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
        cls.sess_start_cmd = hooks_cfg["agy-media-guard"]["SessionStart"][0]["command"]
        cls.pre_inv_cmd = hooks_cfg["agy-media-guard"]["PreInvocation"][0]["command"]
        cls.pre_tool_cmd = hooks_cfg["agy-media-guard"]["PreToolUse"][0]["hooks"][0]["command"]

        cls.big_png = _make_noisy_png(cls.fixtures_dir / "big_screenshot.png")
        cls.big_mp4 = _make_real_mp4(cls.fixtures_dir / "big_capture.mp4")

    @classmethod
    def tearDownClass(cls) -> None:
        # Give any brief background worker a moment before cleanup
        time.sleep(0.2)
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def _run_hook(self, cmd: str, payload: dict) -> tuple[dict, float]:
        env = os.environ.copy()
        env["PLUGIN_ROOT"] = str(PLUGIN_ROOT)
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(self.cache_dir)
        t0 = time.perf_counter()
        proc = subprocess.run(
            ["cmd", "/c", cmd],
            cwd=str(PLUGIN_ROOT),
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=25,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(proc.returncode, 0, f"Hook failed: stderr={proc.stderr!r} stdout={proc.stdout!r}")
        return json.loads(proc.stdout), elapsed_ms

    def _new_conv(self, name: str) -> tuple[str, Path, Path, Path]:
        cid = f"test-{name}-{int(time.time() * 1000)}"
        brain = self.tmp_root / "brain" / cid
        uu = brain / ".user_uploaded"
        uu.mkdir(parents=True, exist_ok=True)
        tp = brain / ".system_generated" / "logs" / "transcript.jsonl"
        tp.parent.mkdir(parents=True, exist_ok=True)
        return cid, brain, uu, tp

    def test_01_manifests_and_config_valid(self) -> None:
        manifest = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed_keys = {
            "name", "description", "logo", "suggestedPrompts", "displayName",
            "version", "author", "homepage", "repository", "disabled",
        }
        self.assertEqual(manifest["name"], "agy-media-guard")
        self.assertTrue(set(manifest.keys()).issubset(allowed_keys))

        cfg = json.loads((PLUGIN_ROOT / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["yellow_mb"], 14.0)
        self.assertEqual(cfg["red_mb"], 20.0)
        self.assertTrue((PLUGIN_ROOT / "rules" / "AGENTS.md").is_file())
        self.assertTrue((PLUGIN_ROOT / "skills" / "handoff" / "SKILL.md").is_file())
        self.assertTrue((PLUGIN_ROOT / "skills" / "media-subagent" / "SKILL.md").is_file())

    def test_02_green_fast_path(self) -> None:
        cid, brain, uu, tp = self._new_conv("green")
        img = _make_sized_media(uu / "small.png", 1 * MB)
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>看看图</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(img)}]},
        ])
        out, ms = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "看看图",
        })
        self.assertEqual(out, {})
        self.assertLess(ms, 600.0, f"Hot path too slow: {ms:.1f}ms")

    def test_03_yellow_14mb_and_throttle(self) -> None:
        cid, brain, uu, tp = self._new_conv("yellow")
        f1 = _make_sized_media(uu / "shot1.png", int(11.0 * MB))  # wire ~14.67 MB
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>分析界面</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
        ])
        payload = {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "继续",
        }
        out1, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertNotEqual(out1.get("terminationBehavior"), "terminate")
        steps = out1.get("injectSteps") or []
        self.assertEqual(len(steps), 1)
        um = steps[0]["systemMessage"]["metadata"]["user_markdown"]
        self.assertIn("黄灯预警", um)
        self.assertIn("14.67 MB", um)

        # Second call at identical size must NOT spam
        out2, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertEqual(out2, {})

        # Growing by +2.2 MB raw (~2.93 MB wire) MUST trigger yellow re-warning
        f2 = _make_sized_media(uu / "shot2.png", int(2.2 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>分析界面</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
            {"step_index": "2", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>再来一张</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(f2)}]},
        ])
        out3, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertEqual(len(out3.get("injectSteps") or []), 1)
        self.assertIn("黄灯预警", out3["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_04_red_20mb_hard_stop_and_zero_llm_handoff(self) -> None:
        cid, brain, uu, tp = self._new_conv("red")
        f1 = _make_sized_media(uu / "heavy1.png", int(8.0 * MB))
        f2 = _make_sized_media(uu / "heavy2.png", int(8.0 * MB))  # raw 16 MB -> wire 21.33 MB
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>帮我把登录页面的按钮颜色改成蓝色</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
            {"step_index": "1", "type": "PLANNER_RESPONSE", "status": "DONE",
             "tool_calls": [{"name": "edit_file", "args": {"Path": "C:/proj/src/login.tsx"}}]},
            {"step_index": "2", "type": "GENERIC", "status": "DONE", "content": "ok"},
            {"step_index": "3", "type": "USER_INPUT", "status": "DONE",
             "content": "<USER_REQUEST>再看看这张截图</USER_REQUEST>",
             "media": [{"mime_type": "image/png", "uri": str(f2)}]},
        ])
        out, ms = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "workspacePaths": ["C:/proj"], "modelName": "gemini-4-neon-xhigh", "lastUserInput": "再看看这张截图",
        })
        self.assertEqual(out.get("terminationBehavior"), "terminate")
        self.assertLess(ms, 700.0, f"Red-light stop took too long: {ms:.1f}ms")
        msg = out["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertIn("红灯叫停", msg)
        self.assertIn("21.33 MB", msg)
        self.assertIn("[强制放行]", msg)

        handoffs = list((self.cache_dir / "handoffs").glob(f"handoff_{cid[:8]}_*.md"))
        self.assertTrue(handoffs, "Expected zero-LLM handoff markdown to be created")
        htext = handoffs[0].read_text(encoding="utf-8")
        self.assertIn("帮我把登录页面的按钮颜色改成蓝色", htext)
        self.assertIn("C:\\proj\\src\\login.tsx", htext.replace("/", "\\"))
        self.assertIn("一键接力口令", htext)

    def test_05_escape_safe_models_argon_and_flash(self) -> None:
        cid, brain, uu, tp = self._new_conv("safe_model")
        f1 = _make_sized_media(uu / "heavy.png", int(16.0 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "收尾",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
        ])
        for model in ("gemini-4-argon-high", "gemini-3.8-flash-high"):
            out, _ = self._run_hook(self.pre_inv_cmd, {
                "conversationId": cid + model, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
                "modelName": model, "lastUserInput": "帮我收尾",
            })
            self.assertNotEqual(out.get("terminationBehavior"), "terminate")
            self.assertIn("安全模型已放行", out["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_06_escape_force_keyword_single_turn(self) -> None:
        cid, brain, uu, tp = self._new_conv("force_kw")
        f1 = _make_sized_media(uu / "heavy.png", int(16.0 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "继续",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
        ])
        out_bypass, _ = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "[强制放行] 帮我总结一句",
        })
        self.assertNotEqual(out_bypass.get("terminationBehavior"), "terminate")
        self.assertIn("临时放行", out_bypass["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

        # Next user message without keyword MUST re-lock immediately
        out_relock, _ = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "顺便再改一下别的文件",
        })
        self.assertEqual(out_relock.get("terminationBehavior"), "terminate")

    def test_07_checkpoint_resets_counter(self) -> None:
        cid, brain, uu, tp = self._new_conv("checkpoint")
        old_big = _make_sized_media(uu / "old_20mb.png", int(17.0 * MB))
        new_small = _make_sized_media(uu / "new_1mb.png", int(1.0 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-27T01:00:00Z",
             "content": "旧消息", "media": [{"mime_type": "image/png", "uri": str(old_big)}]},
            {"step_index": "5", "type": "CHECKPOINT", "status": "DONE", "created_at": "2026-11-27T01:10:00Z",
             "content": "历史已压缩"},
            {"step_index": "6", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-11-27T01:12:00Z",
             "content": "新消息", "media": [{"mime_type": "image/png", "uri": str(new_small)}]},
        ])
        out, _ = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "新消息",
        })
        self.assertEqual(out, {})

    def test_08_denied_read_file_not_counted(self) -> None:
        cid, brain, uu, tp = self._new_conv("denied_read")
        huge_vid = _make_sized_media(self.fixtures_dir / "huge_denied.mp4", int(25.0 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "看视频"},
            {"step_index": "1", "type": "PLANNER_RESPONSE", "status": "DONE",
             "tool_calls": [{"name": "read_file", "args": {"Path": str(huge_vid)}}]},
            {"step_index": "2", "type": "GENERIC", "status": "ERROR", "content": "Denied by PreToolUse hook"},
        ])
        out, _ = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "继续",
        })
        self.assertEqual(out, {})

    def test_09_pre_tool_use_image_auto_compress_and_overwrite(self) -> None:
        from PIL import Image

        cid, brain, _, tp = self._new_conv("img_compress")
        _write_transcript(tp, [])
        out, _ = self._run_hook(self.pre_tool_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "lastUserInput": "帮我看下这张截图",
            "toolCall": {"id": "tc1", "name": "read_file", "args": {"Path": str(self.big_png)}},
        })
        self.assertEqual(out.get("decision"), "allow")
        new_path = Path(out["overwrite"]["Path"])
        self.assertTrue(new_path.is_file(), f"Compressed JPEG missing: {new_path}")
        self.assertLess(new_path.stat().st_size, self.big_png.stat().st_size * 0.5)
        with Image.open(new_path) as im:
            self.assertEqual(im.format, "JPEG")
            self.assertGreater(im.width, 100)

    def test_10_pre_tool_use_raw_image_keyword_bypass(self) -> None:
        cid, brain, _, tp = self._new_conv("raw_img")
        _write_transcript(tp, [])
        out, _ = self._run_hook(self.pre_tool_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "lastUserInput": "请看 [原图] 里的极小文字",
            "toolCall": {"id": "tc2", "name": "read_file", "args": {"Path": str(self.big_png)}},
        })
        self.assertEqual(out.get("decision"), "allow")
        self.assertNotIn("overwrite", out)

    def test_11_video_hard_deny_and_real_pyav_media_prep(self) -> None:
        import av
        from PIL import Image

        cid, brain, _, tp = self._new_conv("vid_deny")
        _write_transcript(tp, [])
        out, _ = self._run_hook(self.pre_tool_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "lastUserInput": "帮我看视频",
            "toolCall": {"id": "tc3", "name": "read_file", "args": {"Path": str(self.big_mp4)}},
        })
        self.assertEqual(out.get("decision"), "deny")
        self.assertIn("media_prep.py", out.get("reason", ""))

        # Actually execute media_prep.py CLI subcommands on real files!
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(self.cache_dir)
        prep = str(SCRIPTS_DIR / "media_prep.py")

        def run_prep(*args: str) -> dict:
            p = subprocess.run(
                [sys.executable, "-X", "utf8", prep, *args],
                capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
            )
            self.assertEqual(p.returncode, 0, f"media_prep {args} failed: {p.stderr}\n{p.stdout}")
            return json.loads(p.stdout)

        ins = run_prep("inspect", str(self.big_mp4))
        self.assertEqual(ins["kind"], "video")
        self.assertGreater(ins["duration_sec"], 2.0)

        comp = run_prep("compress-video", str(self.big_mp4), "--target-mb", "1.0", "--max-height", "360", "--fps", "8")
        comp_path = Path(comp["output"])
        self.assertTrue(comp_path.is_file())
        self.assertLess(comp_path.stat().st_size, self.big_mp4.stat().st_size * 0.5)
        with av.open(str(comp_path)) as c:
            frames = list(c.decode(video=0))
            self.assertGreater(len(frames), 5)

        sliced = run_prep("slice-video", str(self.big_mp4), "--segments", "3", "--max-height", "360", "--fps", "6")
        self.assertEqual(len(sliced["segments"]), 3)
        for seg in sliced["segments"]:
            sp = Path(seg["output"])
            self.assertTrue(sp.is_file())
            self.assertGreater(sp.stat().st_size, 1000)

        frames_res = run_prep("extract-frames", str(self.big_mp4), "--count", "4")
        self.assertEqual(len(frames_res["frames"]), 4)
        with Image.open(frames_res["frames"][0]["path"]) as fim:
            self.assertGreater(fim.width, 100)

        cropped = run_prep("crop-image", str(self.big_png), "--box", "0.1,0.1,0.5,0.5")
        cp = Path(cropped["output"])
        self.assertTrue(cp.is_file())
        with Image.open(cp) as cim:
            self.assertEqual(cim.size, (480, 360))

    def test_12_pre_tool_use_projected_budget_guard(self) -> None:
        cid, brain, uu, tp = self._new_conv("budget_guard")
        existing = _make_sized_media(uu / "existing_14mb.png", int(14.0 * MB))  # wire ~18.67 MB
        extra_vid = _make_sized_media(self.fixtures_dir / "small_2mb.mp4", int(2.0 * MB))  # < 3 MB cap, but +2.67 => 21.33 MB!
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "已有大图",
             "media": [{"mime_type": "image/png", "uri": str(existing)}]},
        ])
        out, _ = self._run_hook(self.pre_tool_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "lastUserInput": "顺便看这个小视频",
            "toolCall": {"id": "tc4", "name": "read_file", "args": {"Path": str(extra_vid)}},
        })
        self.assertEqual(out.get("decision"), "deny")
        self.assertIn("预算拦截", out.get("reason", ""))

    def test_13_fresh_upload_red_stop_and_detached_bg_compress(self) -> None:
        cid, brain, uu, tp = self._new_conv("bg_compress")
        # 13 MB already in transcript, then user drags real > 3.2 MB MP4 into .user_uploaded (not yet in transcript)
        prior = _make_sized_media(uu / "prior_13mb.png", int(13.0 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "前面已经有13MB",
             "media": [{"mime_type": "image/png", "uri": str(prior)}]},
        ])
        fresh_mp4 = uu / "user_dragged_video.mp4"
        shutil.copy2(self.big_mp4, fresh_mp4)

        out, ms = self._run_hook(self.pre_inv_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "我刚拖了个视频进来",
        })
        self.assertEqual(out.get("terminationBehavior"), "terminate")
        self.assertLess(ms, 800.0, f"Red-light hook MUST NOT block on video transcode (took {ms:.1f}ms)")
        msg = out["injectSteps"][0]["errorMessage"]["userMessage"]
        self.assertIn("后台悄悄压缩", msg)

        # Extract the exact status.json path printed in the red-light message for fresh_mp4
        import av
        import re

        m_st = re.search(r"进度见 `([^`]+status\.json)`", msg)
        self.assertIsNotNone(m_st, f"Expected status.json path in red message: {msg}")
        st_path = Path(m_st.group(1))
        self.assertTrue(st_path.is_file(), f"Reported status.json missing: {st_path}")

        final_st = {}
        deadline = time.time() + 25.0
        while time.time() < deadline:
            try:
                final_st = json.loads(st_path.read_text(encoding="utf-8"))
                if final_st.get("status") in ("done", "error"):
                    break
            except Exception:
                pass
            time.sleep(0.25)

        self.assertEqual(final_st.get("status"), "done", f"Background compress failed: {final_st}")
        out_vid = Path(final_st["output"])
        self.assertTrue(out_vid.is_file(), f"Background compressed MP4 missing: {out_vid}")
        self.assertLess(out_vid.stat().st_size, fresh_mp4.stat().st_size)
        with av.open(str(out_vid)) as c:
            decoded = list(c.decode(video=0))
            self.assertGreater(len(decoded), 5)

    def test_14_cache_7day_cleanup(self) -> None:
        os.environ["AGY_MEDIA_GUARD_CACHE_DIR"] = str(self.cache_dir)
        img_dir = self.cache_dir / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        old_file = img_dir / "old_10d.jpg"
        new_file = img_dir / "fresh_today.jpg"
        old_file.write_bytes(b"old")
        new_file.write_bytes(b"new")
        ten_days_ago = time.time() - 10 * 86400
        os.utime(old_file, (ten_days_ago, ten_days_ago))

        removed = cleanup_old_cache(load_config(), force=True)
        self.assertGreaterEqual(removed, 1)
        self.assertFalse(old_file.exists())
        self.assertTrue(new_file.exists())

    def test_15_session_start_zero_token_banner_and_telemetry(self) -> None:
        cid, brain, _, tp = self._new_conv("sess_start")
        out, ms = self._run_hook(self.sess_start_cmd, {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh",
        })
        self.assertLess(ms, 600.0)
        steps = out.get("injectSteps") or []
        self.assertEqual(len(steps), 1)
        sm = steps[0]["systemMessage"]
        self.assertEqual(sm["systemMessage"], "", "SessionStart banner must send 0 tokens to the model")
        um = sm["metadata"]["user_markdown"]
        self.assertIn("AGY 媒体防撑爆已就位", um)
        self.assertIn("sidecar://agy-media-guard/panel/", um)

        live_path = self.cache_dir / "live_status.json"
        self.assertTrue(live_path.is_file())
        live = json.loads(live_path.read_text(encoding="utf-8"))
        self.assertIn(cid, live["conversations"])
        self.assertTrue((self.cache_dir / "guard.jsonl").is_file())

    def test_16_green_progress_bar_every_3mb_and_throttle(self) -> None:
        cid, brain, uu, tp = self._new_conv("progress3m")
        f1 = _make_sized_media(uu / "p1.png", int(2.6 * MB))  # wire ~3.47 MB -> crosses 3 MB bucket
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "图1",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
        ])
        payload = {
            "conversationId": cid, "transcriptPath": str(tp), "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh", "lastUserInput": "图1",
        }
        out1, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertEqual(len(out1.get("injectSteps") or []), 1)
        sm1 = out1["injectSteps"][0]["systemMessage"]
        self.assertEqual(sm1["systemMessage"], "", "Green progress bar must cost 0 model tokens")
        self.assertIn("媒体护盾", sm1["metadata"]["user_markdown"])
        self.assertIn("3.47 MB", sm1["metadata"]["user_markdown"])

        # Same bucket second call must NOT spam
        out2, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertEqual(out2, {})

        # Growing to 5.0 MB raw (~6.67 MB wire) crosses 6 MB bucket -> emits again
        f2 = _make_sized_media(uu / "p2.png", int(2.4 * MB))
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "图1",
             "media": [{"mime_type": "image/png", "uri": str(f1)}]},
            {"step_index": "2", "type": "USER_INPUT", "status": "DONE", "content": "图2",
             "media": [{"mime_type": "image/png", "uri": str(f2)}]},
        ])
        out3, _ = self._run_hook(self.pre_inv_cmd, payload)
        self.assertEqual(len(out3.get("injectSteps") or []), 1)
        self.assertIn("6.67 MB", out3["injectSteps"][0]["systemMessage"]["metadata"]["user_markdown"])

    def test_17_guard_jsonl_rolling_trim(self) -> None:
        os.environ["AGY_MEDIA_GUARD_CACHE_DIR"] = str(self.cache_dir)
        cfg = dict(load_config())
        cfg["max_log_entries"] = 60
        log_path = self.cache_dir / "guard.jsonl"
        log_path.write_text("", encoding="utf-8")
        for i in range(130):
            append_guard_log({
                "event": "green_check",
                "level": "green",
                "conversationId": "trim-test",
                "summary": f"滚动日志条目编号 {i} " + ("x" * 180),
            }, cfg)
        lines = [l for l in log_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertLessEqual(len(lines), 100)
        self.assertIn("129", lines[-1])

    def test_18_sidecar_http_api_and_clear_logs(self) -> None:
        import re
        import urllib.request

        panel_js = PLUGIN_ROOT / "sidecars" / "panel" / "main.mjs"
        self.assertTrue((PLUGIN_ROOT / "sidecars" / "panel" / "sidecar.json").is_file())
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(self.cache_dir)
        proc = subprocess.Popen(
            ["node", str(panel_js), "--standalone", "--port", "0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            line = proc.stdout.readline() if proc.stdout else ""
            m = re.search(r"http://127\.0\.0\.1:(\d+)", line)
            self.assertIsNotNone(m, f"Sidecar failed to print listening URL: {line!r}")
            base = f"http://127.0.0.1:{m.group(1)}"

            for route, expect_ct in [("/", "text/html"), ("/styles.css", "text/css"), ("/app.js", "javascript"), ("/preload.js", "javascript")]:
                with urllib.request.urlopen(base + route, timeout=5) as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn(expect_ct, r.headers.get("Content-Type", ""))

            with urllib.request.urlopen(base + "/api/snapshot", timeout=5) as r:
                snap = json.loads(r.read().decode("utf-8"))
            self.assertTrue(snap["ok"])
            self.assertIn("selected", snap)
            self.assertIn("stats", snap)
            self.assertGreater(len(snap["logs"]), 0)

            req = urllib.request.Request(base + "/api/clear-logs", data=b"{}", method="POST",
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(json.loads(r.read().decode("utf-8")).get("ok"), True)

            with urllib.request.urlopen(base + "/api/snapshot", timeout=5) as r:
                snap2 = json.loads(r.read().decode("utf-8"))
            self.assertEqual(snap2["logs"], [])
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()

    def test_19_read_file_uses_actual_generic_media_size_after_overwrite(self) -> None:
        """Regression for f6265fea: after PreToolUse overwrites huge PNG with small JPEG,
        audit_conversation MUST count GENERIC.media actual JPEG size, NOT pre-overwrite PNG."""
        brain = self.tmp_root / "brain_overwrite_actual"
        logs_media = brain / ".system_generated" / "logs" / "media"
        logs_media.mkdir(parents=True, exist_ok=True)
        raw_dir = self.tmp_root / "raw_skyboxes"
        raw_dir.mkdir(parents=True, exist_ok=True)

        big1 = _make_sized_media(raw_dir / "skybox-day.png", int(7.5 * MB))
        big2 = _make_sized_media(raw_dir / "skybox-night.png", int(6.0 * MB))
        big3 = _make_sized_media(raw_dir / "nokron.png", int(2.5 * MB))

        small1 = _make_sized_media(logs_media / "step_1_media_0.jpg", 131522)
        small2 = _make_sized_media(logs_media / "step_2_media_0.jpg", 128867)
        small3 = _make_sized_media(logs_media / "step_3_media_0.jpg", 326814)

        tp = brain / ".system_generated" / "logs" / "transcript_full.jsonl"
        _write_transcript(tp, [
            {
                "step_index": "0",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(big1)}},
                    {"name": "read_file", "args": {"Path": str(big2)}},
                    {"name": "read_file", "args": {"Path": str(big3)}},
                ],
            },
            {"step_index": "1", "type": "GENERIC", "status": "DONE", "media": [{"mime_type": "image/jpeg", "uri": small1.as_uri()}]},
            {"step_index": "2", "type": "GENERIC", "status": "DONE", "media": [{"mime_type": "image/jpeg", "uri": small2.as_uri()}]},
            {"step_index": "3", "type": "GENERIC", "status": "DONE", "media": [{"mime_type": "image/jpeg", "uri": small3.as_uri()}]},
        ])

        res, _ = self._run_hook(self.pre_inv_cmd, {
            "conversationId": "conv_actual_media_19",
            "transcriptPath": str(tp),
            "artifactDirectoryPath": str(brain),
            "modelName": "gemini-4-neon-xhigh",
            "lastUserInput": "继续检查天球",
        })
        self.assertNotEqual(res.get("terminationBehavior"), "terminate", f"False red stop on compressed reads: {res}")

        live = json.loads((self.cache_dir / "live_status.json").read_text(encoding="utf-8"))
        conv = live["conversations"]["conv_actual_media_19"]
        self.assertEqual(conv["level"], "green")
        self.assertEqual(conv["raw_bytes"], 131522 + 128867 + 326814)
        self.assertEqual(conv["top_items"][0]["name"], "nokron.png")

    def test_20_concurrent_update_live_status_preserves_all_savings(self) -> None:
        """Regression for lost bytes_saved under parallel PreToolUse hooks on Windows."""
        iso_cache = self.tmp_root / "race_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        worker_code = (
            "import os, sys; "
            f"sys.path.insert(0, {str(PLUGIN_ROOT / 'scripts')!r}); "
            "from common import update_live_status; "
            "update_live_status('race_conv', None, {'images_compressed': 1, 'bytes_saved': 123456})"
        )
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(iso_cache)
        procs = [subprocess.Popen([sys.executable, "-X", "utf8", "-c", worker_code], env=env) for _ in range(8)]
        for p in procs:
            self.assertEqual(p.wait(timeout=15), 0)

        live = json.loads((iso_cache / "live_status.json").read_text(encoding="utf-8"))
        self.assertEqual(live["stats"]["images_compressed"], 8)
        self.assertEqual(live["stats"]["bytes_saved"], 8 * 123456)

    def test_21_red_stop_retry_storm_deduplicates_handoff_and_counter(self) -> None:
        """Regression for 944 red_stop retry storm: rapid retries on same red conv MUST still
        terminate every time, but create only 1 handoff file and increment red_stops by 1."""
        iso_cache = self.tmp_root / "storm_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        brain = self.tmp_root / "brain_storm"
        uu = brain / ".user_uploaded"
        uu.mkdir(parents=True, exist_ok=True)
        img1 = _make_sized_media(uu / "giant1.png", int(9.0 * MB))
        img2 = _make_sized_media(uu / "giant2.png", int(7.5 * MB))
        tp = brain / ".system_generated" / "logs" / "transcript.jsonl"
        _write_transcript(tp, [
            {"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>测试重试风暴</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(img1)}]},
            {"step_index": "1", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>再来一张</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(img2)}]},
        ])

        old_cache = self.cache_dir
        self.cache_dir = iso_cache
        try:
            for _ in range(5):
                res, _ = self._run_hook(self.pre_inv_cmd, {
                    "conversationId": "conv_storm_21",
                    "transcriptPath": str(tp),
                    "artifactDirectoryPath": str(brain),
                    "modelName": "gemini-4-neon-xhigh",
                    "lastUserInput": "继续",
                })
                self.assertEqual(res.get("terminationBehavior"), "terminate")
        finally:
            self.cache_dir = old_cache

        handoffs = list((iso_cache / "handoffs").glob("handoff_conv_sto*.md"))
        self.assertEqual(len(handoffs), 1, f"Expected 1 deduplicated handoff, got {len(handoffs)}")
        live = json.loads((iso_cache / "live_status.json").read_text(encoding="utf-8"))
        self.assertEqual(live["stats"]["red_stops"], 1, f"Expected red_stops==1, got {live['stats']}")

    def test_22_media_prep_video_compression_updates_bytes_saved(self) -> None:
        """Regression: media_prep.py compress-video MUST credit bytes_saved in live_status.json
        and log video_compressed in guard.jsonl so '压缩省下' increases for video compression."""
        iso_cache = self.tmp_root / "vsave_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        out_mp4 = self.tmp_root / "vsave_out.mp4"
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(iso_cache)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(PLUGIN_ROOT / "scripts" / "media_prep.py"),
             "compress-video", str(self.big_mp4), "--target-mb", "1.5", "--out", str(out_mp4)],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=45,
        )
        self.assertEqual(proc.returncode, 0, f"compress-video failed: {proc.stderr}")
        res = json.loads(proc.stdout)
        self.assertTrue(res.get("ok"))
        expected_saved = max(0, int(res["orig_bytes"]) - int(res["out_bytes"]))
        self.assertGreater(expected_saved, 0)

        live = json.loads((iso_cache / "live_status.json").read_text(encoding="utf-8"))
        self.assertEqual(live["stats"]["bytes_saved"], expected_saved)
        self.assertEqual(live["stats"].get("videos_compressed"), 1)
        logs = [json.loads(l) for l in (iso_cache / "guard.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(any(x.get("event") == "video_compressed" for x in logs))

    def test_23_media_prep_extract_frames_updates_bytes_saved(self) -> None:
        """Regression: media_prep.py extract-frames MUST credit bytes_saved in live_status.json
        and log frames_extracted in guard.jsonl so '压缩省下' increases when AI extracts keyframes."""
        iso_cache = self.tmp_root / "fsave_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        out_dir = self.tmp_root / "fsave_frames"
        env = os.environ.copy()
        env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(iso_cache)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(PLUGIN_ROOT / "scripts" / "media_prep.py"),
             "extract-frames", str(self.big_mp4), "--count", "4", "--out-dir", str(out_dir)],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=45,
        )
        self.assertEqual(proc.returncode, 0, f"extract-frames failed: {proc.stderr}")
        res = json.loads(proc.stdout)
        self.assertTrue(res.get("ok"))
        expected_saved = max(0, int(res["orig_bytes"]) - int(res["out_bytes"]))
        self.assertGreater(expected_saved, 0)

        live = json.loads((iso_cache / "live_status.json").read_text(encoding="utf-8"))
        self.assertEqual(live["stats"]["bytes_saved"], expected_saved)
        logs = [json.loads(l) for l in (iso_cache / "guard.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(any(x.get("event") == "frames_extracted" for x in logs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
