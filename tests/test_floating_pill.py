#!/usr/bin/env python3
"""Zero-mock end-to-end verification suite for the desktop floating pill.

Verifies:
1. Real desktop screenshots (PIL.ImageGrab) for collapsed Green pill,
   expanded Yellow dashboard, and expanded Red dashboard with handoff card.
2. Real AGY Sidecar (main.mjs) spawns floating_pill.py automatically on startup,
   and hard-killing main.mjs causes floating_pill.py to auto-exit within ~3s
   (zero zombie windows: opens with AGY, closes with AGY).
3. Single-instance lock prevents duplicate pills.
4. Setting enable_floating_pill=false causes running pill to exit automatically.
5. Real Tk interactive actions: pin/expand toggle, Windows clipboard copy, log clear.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
SCREENSHOTS_DIR = Path(__file__).resolve().parent / "screenshots"
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(SCRIPTS_DIR))

from floating_pill import MediaGuardFloatingPill, is_pid_alive  # noqa: E402

MB = 1024 * 1024


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _write_sized_png(path: Path, size_bytes: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * max(0, size_bytes - 8))


def _make_noisy_png(path: Path) -> None:
    from PIL import Image

    im = Image.frombytes("RGB", (1200, 900), os.urandom(1200 * 900 * 3))
    im.save(path, format="PNG", compress_level=1)


def _run_hook(script_rel: str, payload: dict, cache_dir: Path, cfg_path: Path) -> dict:
    env = os.environ.copy()
    env["PLUGIN_ROOT"] = str(PLUGIN_ROOT)
    env["AGY_MEDIA_GUARD_CACHE_DIR"] = str(cache_dir)
    env["AGY_MEDIA_GUARD_CONFIG"] = str(cfg_path)
    p = subprocess.run(
        [sys.executable, "-X", "utf8", str(PLUGIN_ROOT / script_rel)],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert p.returncode == 0, f"Hook {script_rel} failed: {p.stderr}\n{p.stdout}"
    return json.loads(p.stdout)


class TestFloatingPillE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp_root = Path(tempfile.mkdtemp(prefix="agy_mg_pill_e2e_"))
        cls.cache_dir = cls.tmp_root / "cache"
        cls.cache_dir.mkdir(parents=True, exist_ok=True)
        cls.cfg_path = cls.tmp_root / "config.json"
        shutil.copy2(PLUGIN_ROOT / "config.json", cls.cfg_path)

        # Populate realistic Green, Yellow, and Red conversations via real hooks
        fixtures = cls.tmp_root / "fixtures"
        fixtures.mkdir(parents=True, exist_ok=True)
        real_png = fixtures / "big_ui.png"
        _make_noisy_png(real_png)
        big_vid = fixtures / "capture_4k.mp4"
        _write_sized_png(big_vid, int(6.5 * MB))

        def mk_conv(cid: str) -> tuple[str, Path, Path, Path]:
            brain = cls.tmp_root / "brain" / cid
            uu = brain / ".user_uploaded"
            tp = brain / ".system_generated" / "logs" / "transcript.jsonl"
            uu.mkdir(parents=True, exist_ok=True)
            tp.parent.mkdir(parents=True, exist_ok=True)
            return cid, brain, uu, tp

        # 1) Green + compressed image + blocked video
        c1, b1, u1, t1 = mk_conv("pill_green_01")
        _run_hook("scripts/session_start.py", {"conversationId": c1, "transcriptPath": str(t1), "artifactDirectoryPath": str(b1), "modelName": "gemini-4-neon-xhigh"}, cls.cache_dir, cls.cfg_path)
        t1.write_text("", encoding="utf-8")
        _run_hook("scripts/pre_tool_use.py", {"conversationId": c1, "transcriptPath": str(t1), "artifactDirectoryPath": str(b1), "modelName": "gemini-4-neon-xhigh", "lastUserInput": "看图", "toolCall": {"id": "1", "name": "read_file", "args": {"Path": str(real_png)}}}, cls.cache_dir, cls.cfg_path)
        _run_hook("scripts/pre_tool_use.py", {"conversationId": c1, "transcriptPath": str(t1), "artifactDirectoryPath": str(b1), "modelName": "gemini-4-neon-xhigh", "lastUserInput": "看视频", "toolCall": {"id": "2", "name": "read_file", "args": {"Path": str(big_vid)}}}, cls.cache_dir, cls.cfg_path)
        g_img = u1 / "layout_shot.png"
        _write_sized_png(g_img, int(2.7 * MB))
        t1.write_text(json.dumps({"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>检查界面</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(g_img)}]}) + "\n", encoding="utf-8")
        _run_hook("scripts/pre_invocation.py", {"conversationId": c1, "transcriptPath": str(t1), "artifactDirectoryPath": str(b1), "modelName": "gemini-4-neon-xhigh", "lastUserInput": "检查界面"}, cls.cache_dir, cls.cfg_path)

        # 2) Yellow
        c2, b2, u2, t2 = mk_conv("pill_yellow_02")
        y1 = u2 / "stage1.png"
        y2 = u2 / "stage2.png"
        _write_sized_png(y1, int(7.4 * MB))
        _write_sized_png(y2, int(4.0 * MB))
        t2.write_text("\n".join([
            json.dumps({"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>调整样式</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(y1)}]}),
            json.dumps({"step_index": "2", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>补图</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(y2)}]}),
        ]) + "\n", encoding="utf-8")
        _run_hook("scripts/pre_invocation.py", {"conversationId": c2, "transcriptPath": str(t2), "artifactDirectoryPath": str(b2), "modelName": "gemini-4-neon-xhigh", "lastUserInput": "补图"}, cls.cache_dir, cls.cfg_path)

        # 3) Red + real zero-LLM handoff
        c3, b3, u3, t3 = mk_conv("pill_red_03")
        r1 = u3 / "clip_part1.png"
        r2 = u3 / "clip_part2.png"
        _write_sized_png(r1, int(9.0 * MB))
        _write_sized_png(r2, int(7.0 * MB))
        t3.write_text("\n".join([
            json.dumps({"step_index": "0", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>修复媒体累积导致卡死</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(r1)}]}),
            json.dumps({"step_index": "1", "type": "PLANNER_RESPONSE", "status": "DONE", "tool_calls": [{"name": "edit_file", "args": {"Path": "C:/proj/guard.py"}}]}),
            json.dumps({"step_index": "2", "type": "GENERIC", "status": "DONE", "content": "ok"}),
            json.dumps({"step_index": "3", "type": "USER_INPUT", "status": "DONE", "content": "<USER_REQUEST>再传大图</USER_REQUEST>", "media": [{"mime_type": "image/png", "uri": str(r2)}]}),
        ]) + "\n", encoding="utf-8")
        _run_hook("scripts/pre_invocation.py", {"conversationId": c3, "transcriptPath": str(t3), "artifactDirectoryPath": str(b3), "workspacePaths": ["C:/proj"], "modelName": "gemini-4-neon-xhigh", "lastUserInput": "再传大图"}, cls.cache_dir, cls.cfg_path)

    @classmethod
    def tearDownClass(cls) -> None:
        time.sleep(0.3)
        shutil.rmtree(cls.tmp_root, ignore_errors=True)

    def test_01_capture_real_desktop_screenshots(self) -> None:
        from PIL import Image

        pill_script = str(SCRIPTS_DIR / "floating_pill.py")
        captures = [
            ("pill_green_01", False, SCREENSHOTS_DIR / "pill_01_collapsed_green.png"),
            ("pill_yellow_02", True, SCREENSHOTS_DIR / "pill_02_expanded_yellow.png"),
            ("pill_red_03", True, SCREENSHOTS_DIR / "pill_03_expanded_red_handoff.png"),
        ]
        for cid, expanded, out_file in captures:
            cmd = [
                sys.executable, "-X", "utf8", pill_script,
                "--cache-dir", str(self.cache_dir),
                "--config", str(self.cfg_path),
                "--conv-id", cid,
                "--pos", "120,60",
                "--capture-out", str(out_file),
                "--capture-delay-ms", "450",
            ]
            if expanded:
                cmd.append("--expanded")
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=20)
            self.assertEqual(p.returncode, 0, f"Capture failed for {cid}: {p.stderr}")
            self.assertTrue(out_file.is_file(), f"Screenshot missing: {out_file}")
            with Image.open(out_file) as im:
                self.assertGreater(im.width, 280)
                self.assertGreater(im.height, 30 if not expanded else 400)

    def test_02_sidecar_lifecycle_opens_and_closes_with_agy(self) -> None:
        """Real Sidecar (main.mjs) spawns pill on boot, and killing Sidecar auto-kills pill."""
        iso_cache = self.tmp_root / "lifecycle_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.cache_dir / "live_status.json", iso_cache / "live_status.json")
        shutil.copy2(self.cache_dir / "guard.jsonl", iso_cache / "guard.jsonl")

        port = _free_port()
        main_js = PLUGIN_ROOT / "sidecars" / "panel" / "main.mjs"
        sdk_path = Path.home() / ".gemini" / "config" / "node_modules"
        env = os.environ.copy()
        env.update({
            "NODE_PATH": str(sdk_path),
            "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:1",
            "ANTIGRAVITY_CSRF_TOKEN": "test-csrf",
            "ANTIGRAVITY_SIDECAR_WEB_PORT": str(port),
            "ANTIGRAVITY_SIDECAR_UI_TOKEN": "test-tok",
            "AGY_MEDIA_GUARD_CACHE_DIR": str(iso_cache),
            "AGY_MEDIA_GUARD_CONFIG": str(self.cfg_path),
        })

        sidecar_proc = subprocess.Popen(
            ["node", str(main_js)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        pill_pid = 0
        try:
            # Wait for pill.lock written by spawned floating_pill.py
            lock_path = iso_cache / "pill.lock"
            deadline = time.time() + 8.0
            while time.time() < deadline:
                if lock_path.is_file():
                    try:
                        pill_pid = int(json.loads(lock_path.read_text(encoding="utf-8")).get("pid", 0))
                        if pill_pid > 0 and is_pid_alive(pill_pid):
                            break
                    except Exception:
                        pass
                time.sleep(0.15)

            self.assertGreater(pill_pid, 0, "Sidecar failed to spawn floating_pill.py")
            self.assertTrue(is_pid_alive(pill_pid), f"Floating pill PID {pill_pid} not alive")

            # Verify live Win32 visibility & screen rect recorded by pill_runtime.json
            rt_path = iso_cache / "pill_runtime.json"
            rt_deadline = time.time() + 4.0
            while time.time() < rt_deadline and not rt_path.is_file():
                time.sleep(0.1)
            self.assertTrue(rt_path.is_file(), "pill_runtime.json not written")
            rt = json.loads(rt_path.read_text(encoding="utf-8"))
            self.assertEqual(int(rt.get("pid", 0)), pill_pid)
            self.assertTrue(rt.get("visible"), f"Floating pill window not visible: {rt}")
            self.assertGreater(rt["rect"][2] - rt["rect"][0], 250)

            # Test single-instance lock: second pill must exit immediately and NOT kill first
            dup = subprocess.run(
                [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "floating_pill.py"),
                 "--parent-pid", str(sidecar_proc.pid),
                 "--cache-dir", str(iso_cache),
                 "--config", str(self.cfg_path)],
                timeout=8,
            )
            self.assertEqual(dup.returncode, 0)
            self.assertTrue(is_pid_alive(pill_pid), "Duplicate launch should not disturb original pill")

            # Hard-kill parent Sidecar (simulating AGY closing / crashing) -> pill MUST auto-exit via watchdog!
            sidecar_proc.kill()
            sidecar_proc.wait(timeout=5)

            exit_deadline = time.time() + 6.0
            while time.time() < exit_deadline:
                if not is_pid_alive(pill_pid):
                    break
                time.sleep(0.15)
            self.assertFalse(is_pid_alive(pill_pid), f"Zombie floating pill PID {pill_pid} stayed alive after Sidecar died!")
        finally:
            if sidecar_proc.poll() is None:
                sidecar_proc.kill()
            if sidecar_proc.stdout:
                sidecar_proc.stdout.close()
            if sidecar_proc.stderr:
                sidecar_proc.stderr.close()
            if pill_pid > 0 and is_pid_alive(pill_pid):
                subprocess.run(["taskkill", "/F", "/PID", str(pill_pid)], capture_output=True)

    def test_03_config_disable_causes_auto_exit(self) -> None:
        iso_cache = self.tmp_root / "cfg_disable_cache"
        iso_cache.mkdir(parents=True, exist_ok=True)
        iso_cfg = self.tmp_root / "cfg_toggle.json"
        shutil.copy2(self.cfg_path, iso_cfg)

        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(SCRIPTS_DIR / "floating_pill.py"),
             "--parent-pid", str(os.getpid()),
             "--cache-dir", str(iso_cache),
             "--config", str(iso_cfg)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            lock_path = iso_cache / "pill.lock"
            deadline = time.time() + 6.0
            while time.time() < deadline and not lock_path.is_file():
                time.sleep(0.1)
            self.assertTrue(lock_path.is_file(), "Pill did not start")

            # Flip enable_floating_pill -> false
            cfg_data = json.loads(iso_cfg.read_text(encoding="utf-8"))
            cfg_data["enable_floating_pill"] = False
            iso_cfg.write_text(json.dumps(cfg_data, ensure_ascii=False), encoding="utf-8")

            proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0)
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_04_interactive_pin_clipboard_and_clear_logs(self) -> None:
        iso_cache = self.tmp_root / "ui_act_cache"
        shutil.copytree(self.cache_dir, iso_cache)
        os.environ["AGY_MEDIA_GUARD_CACHE_DIR"] = str(iso_cache)
        os.environ["AGY_MEDIA_GUARD_CONFIG"] = str(self.cfg_path)

        app = MediaGuardFloatingPill(
            parent_pid=0,
            cache_dir=iso_cache,
            initial_conv_id="pill_red_03",
            initial_expanded=False,
            disable_parent_check=True,
            pos_override=(140, 80),
        )
        try:
            self.assertFalse(app.expanded)
            app.toggle_pin()
            self.assertTrue(app.expanded)
            self.assertTrue(app.pinned)

            app.copy_latest_handoff()
            clip = app.root.clipboard_get()
            self.assertIn("handoff_", clip)

            app.clear_logs()
            self.assertEqual((iso_cache / "guard.jsonl").read_text(encoding="utf-8").strip(), "")

            app.toggle_pin()
            self.assertFalse(app.pinned)
        finally:
            app.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
