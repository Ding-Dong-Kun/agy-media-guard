# AGY Media Guard (`agy-media-guard`)

> 专为 Google Antigravity (AGY) 打造的**高仿 Claude 红字防噎死守护插件**：14 MB 亮黄灯预警、20 MB 毫秒级弹红字硬叫停并零模型秒出交接卡、大图无感压缩、大视频门前硬拦截与内置 `PyAV` 切片、子代理隔离看媒体、AGY 动画侧边栏面板 + 随 AGY 同启同关的独立桌面迷你浮条。

---

## 为什么需要它？

在 AGY 中使用部分不会自动压小历史媒体的模型（如 Gemini 4 Neon）时，每次对话回调都会重传历史里累计的大图、大视频原片；一旦累计载荷逼近接口单次请求体上限，模型不会像 Claude 那样及时弹红字报错，而是会直接卡死在 `Working` 无法推进。

本插件通过 AGY 原生 **Hooks + Rules + Skills + Sidecar** 彻底补齐这套防线，**绝不修改 `app.asar`，绝不注入 `Antigravity.exe` 宿主进程**。

---

## 核心特性

1. **🟡 14 MB 黄灯预警 / 🔴 20 MB 毫秒级红灯熔断（`PreInvocation` 钩子）**
   - 精准识别 `CHECKPOINT`（历史压缩/自动清理）分界点，只统计最近一次压缩之后新进入上下文的媒体（用户上传 + 模型成功 `read_file`，失败/被拒读取绝不误算），并按 `×1.33` Base64 传输膨胀折算。
   - **14 MB 亮黄灯**：界面内联显示原始与折算传输体积、占用前 3 名文件，提醒可随时交接开新对话（防刷屏节流）。
   - **20 MB 弹红字硬叫停**：调用模型前约 `15~50 ms` 内直接熔断（`terminationBehavior: "terminate"`），杜绝卡死在 `Working`。
   - **零模型秒出交接卡（`handoff.md`）**：撞红灯瞬间直接本地解析对话记录生成交接文档与一行可直接复制的接力口令；手滑拖入超大原片时，毫秒弹红字的同时在后台另起独立进程悄悄压小视频，绝不阻塞界面。
2. **🚧 门前硬拦 + 懒加载预处理（`PreToolUse` 钩子 + 内置 `media_prep.py`）**
   - **大图（默认 > 1.5 MB）**：按需懒加载 `Pillow` 毫秒缩图压成轻量 JPEG 并通过 `overwrite` 无感替换路径；看极小字时支持局部原画裁剪（`crop-image`）或消息带 `[原图]` 豁免。
   - **大视频 / 大音频（默认 > 3 MB）**：直接 `deny` 拒绝一口闷，指导模型用内置 `PyAV` 脚本（无需安装外部 `ffmpeg.exe`）压小、切 4 段或抽关键帧。
   - **门前总预算兜底**：即便单个文件不大，只要读进去会冲破 20 MB 红线也会在门前提前拦住。
3. **🚀 治本 + 治标双技能**
   - `media-subagent`：引导主对话派独立子代理查看多图/视频切片，只带回纯文字结论（主对话 **0 媒体增长**）。
   - `handoff`：说一句「帮我交接开新对话」即可生成高质量交接单，并支持一键自动调用 AGY 本地接口创建接力新对话。
4. **🛡️ 实时可见的双前台仪表盘（0 上下文 Token 消耗）**
   - **聊天内联轻反馈**：`SessionStart` 新对话开场亮一行 0-token 绿灯就位条；绿灯区每涨 `3 MB` 附一行极简 Unicode 进度条；后台滚动记录 `.cache/guard.jsonl`。
   - **AGY 原生右侧辅助栏「媒体护盾」**：三灯呼吸/脉冲/闪烁动效、带 14 MB 黄灯刻度线的流光水位条、压图省流四格统计、前台日志筛选/暂停/清空、一键复制或新建接力对话。
   - **独立桌面迷你浮条 + 系统托盘（随 AGY 同启同关）**：开启 AGY 自动在屏幕顶部浮出无叉号防误触迷你胶囊，**鼠标悬停自动展开完整监控面板，移开自动缩回**；展开面板右上角 `×` 仅收起面板绝不关浮条；点「隐藏」或右键隐藏后常驻 Windows 右下角系统托盘（绿/黄/红实时圆点图标），随时可通过**左键点击托盘图标**或 **AGY 右侧「媒体护盾」侧边栏顶栏的「召回浮条」按钮**秒级召回，隐藏期间触发新一次 20 MB 红灯熔断时还会自动弹出警示；关闭 AGY 自动卸载托盘图标并退出，零残留。
5. **🧹 自动缓存卫生**：压缩缓存与交接卡统一存放在 `.cache/`，超过 7 天自动静默清理。

---

## 快速安装

### 环境要求
- **Google Antigravity (AGY)**（支持 Hooks 与 Sidecar 插件）
- **Python 3.10+**（核心红绿灯、交接卡、桌面浮条仅依赖标准库 `stdlib` + `Tkinter`）
- **Node.js 20+**（用于 AGY Sidecar 侧边栏，AGY 内置运行时已自带）
- **可选依赖**（开启自动压大图 & 无 `ffmpeg.exe` 压视频/切片功能）：`Pillow`、`av`（PyAV）

### 方式一：Git 克隆安装（推荐）

**Windows (PowerShell)：**
```powershell
git clone https://github.com/<你的用户名>/agy-media-guard.git "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard"
pip install -r "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard\requirements.txt"
```

**macOS / Linux：**
```bash
git clone https://github.com/<你的用户名>/agy-media-guard.git ~/.gemini/config/plugins/agy-media-guard
pip3 install -r ~/.gemini/config/plugins/agy-media-guard/requirements.txt
```

### 方式二：下载 Release 压缩包
在 GitHub Releases 页面下载最新版 `agy-media-guard_vX.Y.Z.zip`，解压到 `~/.gemini/config/plugins/agy-media-guard/`（确保 `plugin.json` 直接位于该目录下），可选运行 `pip install -r requirements.txt`，在 AGY 插件页启用或重载窗口即可生效。

---

## 三条红灯逃生通道

撞到 20 MB 红灯熔断后：
1. **推荐（最稳）**：复制红字或浮条里的接力口令，新开对话粘贴发送即可无缝继续（或在侧边栏点「一键新建接力对话」）。
2. **安全模型解锁**：切换模型到 `Argon` 或 `Flash` 再发消息，红灯自动放行供收尾或 `/compact`。
3. **自担风险强冲一次**：消息里带上 `[强制放行]` 临时放行本轮（下一条去掉暗号自动重新上锁）。

---

## 调参说明（改完立即生效，无需重启）

直接编辑插件目录下的 `config.json`（内置完整中文说明）：
- `yellow_mb` / `red_mb`：黄灯 / 红灯折算传输门槛（默认 `14.0` / `20.0`）
- `base64_overhead_factor`：传输膨胀系数（默认 `1.3333`；想按纯原始体积算可改 `1.0`）
- `max_image_mb` / `max_video_mb`：单图自动压 / 单视频硬拦截门槛（默认 `1.5` / `3.0`）
- `show_session_start_banner` / `progress_step_mb`：开场 0-token 绿灯条与绿灯每涨 N MB 进度提示
- `enable_floating_pill`：是否开启随 AGY 同启同关的独立桌面迷你浮条（默认 `true`）
- `cache_retention_days`：缓存自动清理天数（默认 `7`）

---

## 自动化验证测试

```powershell
# 1. 核心钩子、PyAV 编解码与 Sidecar API 端到端测试（18 项）
python -X utf8 tests/test_e2e.py

# 2. 真实 Chrome 浏览器 CDP 侧边栏交互与零报错测试（4 项）
node tests/test_panel_browser.mjs

# 3. 独立桌面浮条生命周期看门狗、剪贴板与真实窗口渲染测试（4 项）
python -X utf8 tests/test_floating_pill.py
```

---

## 开源协议

[MIT License](LICENSE)
