# AGY Media Guard (`agy-media-guard`)

> 专为 Google Antigravity (AGY) 编写的**上下文媒体载荷监控与防卡死守护插件**：14 MB 黄灯预警、20 MB 红灯提前叫停并本地生成交接卡、大图读取前自动压缩、大视频硬拦截与内置 `PyAV` 切片、AGY 原生侧边栏面板 + Windows 桌面迷你浮条与系统托盘。

## 效果预览

| AGY 原生侧边栏「媒体护盾」 | 独立桌面迷你浮条（悬停展开预警） |
| :---: | :---: |
| ![AGY Sidecar 监控面板](assets/preview-sidecar.png) | ![桌面迷你浮条展开面板](assets/preview-floating-pill.png) |

---

## 能力与安全透明声明

为了让每位使用者装前放心，本插件的全部能力边界公开如下：

| 维度 | 声明 |
|---|---|
| **包含组件** | `2` 个技能（`handoff`、`media-subagent`）· `1` 份常驻规则（`rules/AGENTS.md`）· `3` 个本地钩子（`SessionStart` / `PreInvocation` / `PreToolUse`）· `1` 个本地 Sidecar 面板（`sidecars/panel`）· `0` 个远程 MCP |
| **宿主安全性** | **0 宿主侵入**：不修改 `app.asar`，不注入 `Antigravity.exe` 进程，不探测调试端口，不改写 `~/.gemini/config/config.json` |
| **隐私与网络** | **纯本地运行，0 遥测上报**：所有体积统计、压图、切片与交接卡均在本机完成，不向任何第三方服务器发送对话数据 |
| **可逆性** | 全部运行时缓存隔离在插件目录 `.cache/` 内（7 天自动清理），删掉插件目录即彻底卸载、零残留 |

---

## 为什么需要它？

在 AGY 中使用部分不会自动压小历史媒体的模型（如 Gemini 4 Neon）时，每次对话回调都会重传历史里累计的大图、大视频原片；一旦累计载荷逼近接口单次请求体上限，模型不会像 Claude 那样及时弹红字报错，而是容易卡死在 `Working` 无法推进。

本插件通过 AGY 原生 **Hooks + Rules + Skills + Sidecar** 补齐前置校验与可视化监控。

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

## 适用与验证的 Antigravity 版本

| 项目 | 实测情况 |
|---|---|
| **问题发现与开发版本** | Google Antigravity Desktop **`v2.35.x`**（搭配 Gemini 4 Neon） |
| **最新实机验证版本** | Google Antigravity Desktop **`v2.36.0`**（Electron `44.9.1`，2026-11-28 实机验证） |
| **为何仍需本插件** | 截至 `v2.36.0`，AGY 官方更新尚未针对历史大图/大视频上下文载荷提供前置压缩、大视频硬拦截切片、14 MB/20 MB 红绿灯熔断与零模型交接卡；本插件在 `v2.36.0` 下全部钩子、侧边栏、桌面迷你浮条与 Win32 系统托盘均实测兼容生效。 |
| **未来版本兼容说明** | 若未来 Antigravity 更高版本（如 `v2.37+`）或模型服务端原生修复了媒体载荷撑爆问题，直接停用或删除本插件目录即可，不会对宿主留下任何残留。 |

---

## 新手安装、启用与卸载指南

### 安装前确认
- **Google Antigravity (AGY)**（桌面端 `v2.35+`，支持 Hooks 与 Sidecar 插件）
- **Python 3.10+**（核心 14 MB/20 MB 红绿灯熔断、零模型交接卡、桌面浮条与系统托盘**仅用标准库即可运行**）
- **Node.js 20+**（用于 AGY Sidecar 侧边栏，AGY 内置运行时已自带，无需单独安装）
- **可选依赖**（想开启「自动压大图」和「无需外部 `ffmpeg.exe` 压视频/切片」时再装）：`Pillow`、`av`（PyAV）

### 第 1 步：把插件装进 AGY 插件目录（四种方式任选其一）

#### 方式一：最省事——直接让你的 AGY 自己帮你装（推荐小白）
打开你的 Antigravity，直接把下面这句话发给它：
> 帮我把这个 AGY 插件安装到我的全局插件目录 `~/.gemini/config/plugins/agy-media-guard`：`https://github.com/Ding-Dong-Kun/agy-media-guard`，安装 `requirements.txt` 依赖，并帮我检查安装目录结构是否正确（确认 `plugin.json` 直接位于该目录下）。

#### 方式二：通过 AGY Market 链接直装（已装社区插件市场的用户）
如果你已经在 AGY 里安装了社区插件市场 **AGY Market**，直接点其顶栏的「链接添加」，粘贴本仓库地址 `https://github.com/Ding-Dong-Kun/agy-media-guard` 即可自动预检并安装。

#### 方式三：下载 ZIP 手动安装（不懂 Git 也能 1 分钟搞定）
1. 在本仓库页面点击绿色按钮 **`<> Code` → `Download ZIP`**（或点击右侧 **Releases** 下载最新的 `agy-media-guard_vX.Y.Z.zip`）。
2. 打开本机 AGY 插件目录（若 `plugins` 文件夹不存在就手动新建一个）：
   - **Windows**：在资源管理器地址栏输入 `%USERPROFILE%\.gemini\config\plugins` 回车
   - **macOS / Linux**：`~/.gemini/config/plugins`
3. 把压缩包里的内容解压成一个名为 `agy-media-guard` 的文件夹，放进上面的 `plugins` 目录里。
4. **最常见避坑（防多套一层文件夹）**：检查一下文件层级，必须长这样：
   ```text
   ✅ 正确：...\.gemini\config\plugins\agy-media-guard\plugin.json
   ❌ 错误：...\.gemini\config\plugins\agy-media-guard\agy-media-guard-main\plugin.json
   ```

#### 方式四：官方 CLI 或 Git 命令行安装（适合开发者）

**使用 Antigravity CLI 一行直装（官方支持）：**
```bash
agy plugin install https://github.com/Ding-Dong-Kun/agy-media-guard
```

**或者使用 Git 克隆（日后更新只需 `git pull`）：**

- **Windows (PowerShell)：**
  ```powershell
  git clone https://github.com/Ding-Dong-Kun/agy-media-guard.git "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard"
  ```
- **macOS / Linux：**
  ```bash
  git clone https://github.com/Ding-Dong-Kun/agy-media-guard.git ~/.gemini/config/plugins/agy-media-guard
  ```

---

### 第 2 步：（可选）安装自动压图与视频切片依赖

不执行这一步，**14 MB 黄灯、20 MB 红灯熔断、零模型交接卡、侧边栏与桌面浮条也都能正常用**；执行这一步后解锁「读取大图自动无感压小」和「内置 `PyAV` 视频压制/切片」：

- **Windows (PowerShell)**：
  ```powershell
  pip install -r "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard\requirements.txt"
  ```
- **macOS / Linux**：
  ```bash
  pip3 install -r ~/.gemini/config/plugins/agy-media-guard/requirements.txt
  ```

---

### 第 3 步：重启生效 & 在 AGY 里查看/管理插件

- **默认自动启用**：按 AGY 官方机制，放进 `~/.gemini/config/plugins/agy-media-guard/` 且 `plugin.json` 未设置 `disabled: true` 的插件**默认就是开启状态**——只需**重启一次 Antigravity**即可自动加载生效，无需手动找开关开启。
- **如需查看状态、停用或卸载（注意不是左下角「设置」）**：
  1. 点击 AGY **左上角导航栏**、「自动化」正下方的 **自定义扩展（Customizations）**；
  2. 点击页面右上角分段切换器，从默认的「市场（Marketplace）」切到 **已安装（Installed）**；
  3. 在下方的 **`Plugins`** 折叠分区里找到 **`agy-media-guard`**，点击条目右侧的 **`⋮`** 菜单（或点开卡片）即可停用、重新启用或卸载。
  > 提示：启停插件请通过上述界面或 `agy plugin enable/disable` 操作，**不要手动编辑 `~/.gemini/config/config.json`**，避免与 AGY 后台配置冲突。

---

### 第 4 步：怎么一眼确认真的装好了？

重启 Antigravity 后，你会立刻看到这 **3 个真实生效信号**：
1. **桌面顶部浮出迷你胶囊条**（Windows 右下角系统托盘也会多出一个绿/黄/红圆点图标，鼠标悬停浮条会自动展开监控面板）；
2. **AGY 右侧辅助边栏**出现 **「媒体护盾」** 面板图标；
3. **在 AGY 里新建一个对话**并发送第一条消息，对话顶部会立即出现一行 0-token 绿灯就位提示条。

---

### 卸载与更新

- **更新**：Git 克隆安装的直接进目录运行 `git pull`；ZIP 安装的关闭 AGY 后覆盖更新（注意保留你自定义的 `config.json`）。
- **彻底卸载**：在 AGY 左上角 **自定义扩展 → 右上角「已安装（Installed）」→ `Plugins` 分区 → 条目右侧 `⋮` 菜单**里选择停用/卸载（或执行 `agy plugin uninstall agy-media-guard`，或关闭 AGY 后直接删除 `~/.gemini/config/plugins/agy-media-guard` 文件夹）——**不修改宿主任何文件，零残留**。

---

## 适用人群与已知局限

本工具由作者在日常 AGY 实机使用中反复验证并迭代，为了避免误导，这里诚实说明边界：

- **适合谁**：在 Google Antigravity (AGY) `v2.35.x – v2.36.0` 中频繁发送高清截图、设计稿或本地视频，且使用不会自动压缩历史媒体的模型（如 Gemini 4 Neon）的个人开发者。
- **已知局限**：
  1. **桌面浮条与系统托盘目前仅针对 Windows 10/11 验证**：macOS / Linux 可完整使用核心 14 MB / 20 MB 红绿灯钩子、大图压制、视频切片与 AGY 原生侧边栏，但桌面浮条的 Win32 系统托盘与父进程看门狗为 Windows 专属实现。
  2. **桌面浮条不嵌入 AGY 标题栏内部**：出于宿主进程安全边界，本插件不探测调试端口、不注入 `Antigravity.exe` 界面，而是通过官方 Sidecar 托管一个独立的置顶小窗口。
  3. **媒体预处理需可选依赖**：不安装 `Pillow` / `av` 时，核心 14 MB 黄灯、20 MB 红灯熔断与零模型交接卡仍可纯 Python 标准库运行；开启自动压图和视频切片需 `pip install -r requirements.txt`。
  4. **本插件为本地客户端插件**：运行在本机 AGY 插件目录，不属于静态网页应用，无需部署到 Vercel / Cloudflare Pages。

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
# 1. 核心钩子、PyAV 编解码、并发锁与 Sidecar API 端到端测试（23 项）
python -X utf8 tests/test_e2e.py

# 2. 真实 Chrome 浏览器 CDP 侧边栏交互与零报错测试（4 项）
node tests/test_panel_browser.mjs

# 3. 独立桌面浮条看门狗、托盘召回、红灯唤醒与改阈值记事本回退测试（7 项）
python -X utf8 tests/test_floating_pill.py
```

---

## 开源协议

[MIT License](LICENSE)   
