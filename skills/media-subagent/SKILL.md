---
name: media-subagent
description: 用独立子代理（subagent）隔离查看本地图片、截图或压缩切片后的视频，只把纯文字观察结论带回主对话，实现主对话 0 媒体增长。当用户想体验子代理看图/看视频，或主对话需要分析多张图/视频分段而不想撑爆上下文时使用。
---

# 子代理隔离看图 / 看视频（零污染主对话）

## 为什么这样做？
主对话一旦直接 `read_file` 图片或视频，这些媒体数据会永久留在主对话历史里，每次发消息都要重传，很快就会撞到 14 MB 黄灯 / 20 MB 红灯。
**子代理（subagent）拥有自己独立的短命上下文**：让它去读图/看视频切片，然后**只返回结构化纯文字结论**，主对话连 1 KB 媒体都不会增加！

## 标准执行步骤

1. **大视频先压小或切片（主对话先不动 `read_file`）**：
   先用插件脚本把大视频压小、分段或抽帧：
   ```powershell
   # 查看视频时长、分辨率、大小
   python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard\scripts\media_prep.py" inspect "<视频路径>"
   # 长视频切成 4 段轻量化 MP4（推荐）
   python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard\scripts\media_prep.py" slice-video "<视频路径>" --segments 4
   # 或者均匀抽取 8 张关键帧 JPEG
   python -X utf8 "$env:USERPROFILE\.gemini\config\plugins\agy-media-guard\scripts\media_prep.py" extract-frames "<视频路径>" --count 8
   ```
   （图片如果 > 1.5 MB，子代理读取时 `PreToolUse` 钩子也会自动把它无感压成轻量 JPEG；如果需要看极小字，先用 `media_prep.py crop-image "<图片路径>" --box x1,y1,x2,y2` 裁出原画局部图。）

2. **派出独立子代理去读媒体**：
   调用 `invoke_subagent`：
   - `TypeName`: `"research"`（只读沙箱，轻量安全，自带 `read_file`）
   - `Role`: `"Media Inspector"`（或按批次命名如 `"Video Slice 1-2 Inspector"`）
   - `Model`: `"flash"`（或用户指定的模型；`flash` 看图/视频极快且省成本）
   - `Prompt` 必须写明：
     1. 要读取的精确文件绝对路径清单（单次子代理建议不超过 4~6 张图或 1~2 段 ≤ 3 MB 视频切片）；
     2. 需要提取的具体问题清单（文字、报错信息、时间轴事件、界面问题、数值等）；
     3. **要求只返回简洁的结构化中文纯文字报告**（包含时间戳/位置/原文引用），不要复述冗长废话。

3. **主对话汇总结论**：
   收到子代理回传的纯文字报告后，主对话基于文字直接推理、写代码或回复用户。整个过程主对话累计媒体体积 **+0 MB**！
