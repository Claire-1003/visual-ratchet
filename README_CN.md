[English](README.md) | [简体中文](README_CN.md)

# Visual Ratchet（视觉爬坡棘轮）

**一个通用开源的 Agent Skill：基于 Google Gemini Decisions API，为 AI 编程与创作代理提供可校准的视觉打分、硬红线拦截与“只进不退”的 Keep/Revert 爬坡棘轮。**

> 你的 AI 写代码有单测守逻辑、Linter 守规范、编译器守类型。**那为什么做 UI、PPT 和视频画面时，它还在盲人摸象？**

---

## Before → After：真实 3 轮视觉爬坡战绩

以下为本仓库 1280×640 GitHub 封面海报的真实 3 轮爬坡记录（`graphic_design` 标尺 + `--context` 防删字红线，目标阈值 `8.7`，上限 `3` 轮）：

<table>
  <thead>
    <tr>
      <th width="33%" align="center">Round 1 · <code>v1</code><br/><code>7.46 / 10</code> · <code>KEEP</code></th>
      <th width="33%" align="center">Round 2 · <code>v2</code><br/><code>7.86 / 10</code>（<code>+0.40</code>）· <code>KEEP</code></th>
      <th width="33%" align="center">Round 3 · <code>v3</code><br/><code>8.01 / 10</code>（<code>+0.15</code>）· <code>LOCKED</code></th>
    </tr>
  </thead>
  <tbody>
    <tr>
      <td width="33%" align="center"><img src="assets/demo-v1.png" width="100%" alt="v1 初版" /></td>
      <td width="33%" align="center"><img src="assets/demo-v2.png" width="100%" alt="v2 爬坡中" /></td>
      <td width="33%" align="center"><img src="assets/demo-v3.png" width="100%" alt="v3 锁定最佳" /></td>
    </tr>
    <tr>
      <td width="33%" align="center">最弱项：<code>stopping_power</code>（6.74）</td>
      <td width="33%" align="center">最弱项：<code>stopping_power</code>（7.21）</td>
      <td width="33%" align="center">3 项硬红线全过 · 锁定（<code>8.01</code>）</td>
    </tr>
  </tbody>
</table>

真实 3 轮爬坡 CLI 打分日志（`content_integrity` 全程 ≥ 0.89，零删字）：

```text
visual-ratchet | mode=ratchet | rubric=graphic_design | model=gemini-decision-1
------------------------------------------------------------------------
[KEEP           ] cover_poster | score=7.46/10 (best=7.46) | round=1
    -> Improved to 7.46 (best updated); target weakest dimension 'stopping_power_and_focal_point' (6.74/10) next.
[KEEP           ] cover_poster | score=7.86/10 (best=7.86) | round=2
    -> Improved to 7.86 (best updated); target weakest dimension 'stopping_power_and_focal_point' (7.21/10) next.
[STOP_MAX_ROUNDS] cover_poster | score=8.01/10 (best=8.01) | round=3
    -> Reached max rounds (3/3); lock best (8.01) and ship.
```

---

## 1 分钟极速安装与零阻力体验

### 安装 Skill

```bash
# 方式 A：通过 skills CLI 一键安装
npx skills add Claire-1003/visual-ratchet

# 方式 B：手动克隆到 Agent 全局技能目录
git clone https://github.com/Claire-1003/visual-ratchet.git ~/.agents/skills/visual-ratchet
```

### 安装依赖并执行离线 Dry-Run 校验

```bash
pip install -r requirements.txt
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --dry-run
```

### 运行真实视觉打分（需配置 `GEMINI_API_KEY`）

> [!TIP]
> **免费额度完全够日常使用。** `gemini-decision-1` 支持 **Gemini API 免费层**（前往 [Google AI Studio](https://aistudio.google.com/apikey) 即可免费申请 Key，无需绑卡），且每次打分**零输出 Token**；即便在付费层，输入也仅 `$0.10 / 100 万 tokens`，日常多轮爬坡几乎零成本。

```bash
# Windows PowerShell
$env:GEMINI_API_KEY="your-gemini-api-key"
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --state ./scratch/ratchet_state.json

# macOS / Linux
export GEMINI_API_KEY="your-gemini-api-key"
python scripts/visual_qa.py --input path/to/preview.png --rubric web_ui --state ./scratch/ratchet_state.json
```

---

## 核心理念：Visual + Hill-Climb + Ratchet（只进不退）

底层调用官方 **Google Gemini Decisions API**（`google-genai` SDK + `gemini-decision-1`），单次前向推理直接输出校准概率（**零输出 Token**）：
1. **硬红线（`noul`）**：二元缺陷或完整性检测（如文字重叠、字幕越界、删字作弊）。任一红线触发即强制 `REVERT`。
2. **连续审美分（`score`）**：4 档有序标尺归一化到 `0–10` 加权总分，精准定位下一轮应优先修复的 `weakest_dimension`。
3. **SHA-256 指纹缓存与单页隔离**：已达标（`PASS`）且文件内容、标尺、参考图、上下文未变动的项目直接返回 `CACHED_PASS`，零 API 浪费。

```mermaid
flowchart LR
    V1["渲染候选画面"] --> FP{"未变动且<br/>已 PASS?"}
    FP -- "是" --> CP["CACHED_PASS<br/>(零 API 调用)"]
    FP -- "否" --> API["Gemini Decisions API<br/>(硬红线 + 0-10 加权分)"]
    API --> GATE{"触发任一<br/>硬红线?"}
    GATE -- "是" --> REV["REVERT 回滚到 Best<br/>换一种改法"]
    GATE -- "否" --> THR{"总分 >= 阈值?"}
    THR -- "是" --> PASS["PASS 达标冻结"]
    THR -- "否" --> IMP{"涨分 >= min_delta?"}
    IMP -- "否（退步/持平）" --> REV
    IMP -- "否（停滞）" --> PLAT["STOP_PLATEAU<br/>(1 次定向诊断或锁定交付)"]
    IMP -- "是" --> CAP{"达到轮次上限?"}
    CAP -- "是" --> MAX["STOP_MAX_ROUNDS<br/>(锁定 Best 交付)"]
    CAP -- "否" --> KEEP["KEEP 更新 Best<br/>定向修最低分维度"]
    KEEP --> V1
    REV --> V1
```

---

## 两种模式与 6 套内置视觉域标尺

| 模式 | 参数 | 适用场景 |
| :--- | :--- | :--- |
| **迭代爬坡（默认）** | `--mode ratchet` | 视觉创作闭环，按 `KEEP` / `REVERT` / `PASS` / `CACHED_PASS` / `STOP_PLATEAU` / `STOP_MAX_ROUNDS` 严格推进。 |
| **批量初筛** | `--mode triage` | 对几十/上百张照片、生图候选或短视频做一次性打分排序，自动分桶为 `HOT`（≥ 8.0）、`WARM`（≥ 6.0）、`SKIP`。 |

| 内置预设（`--rubric`） | 适用场景 | 硬红线（`noul`） | 审美评分维度（`score`） |
| :--- | :--- | :--- | :--- |
| `web_ui` | Web / App / Dashboard / 游戏 UI | 文字重叠裁切、布局/资源破损、对比度不可读 | 视觉层级、对齐与间距、排版可读性、整体工艺质感 |
| `slides` | PPT / Google Slides / Reveal.js / Marp | 溢出/重叠、文字墙过载、占位符/破损图形 | 焦点清晰度、留白与平衡、远距可读性、视觉叙事质感 |
| `video_frame` | Remotion / Manim / 视频剪辑抽帧 | 字幕安全区越界、文字与主体碰撞、渲染伪影/黑屏 | 构图取景、字幕可读性、光影色彩、成片完成度 |
| `graphic_design` | 海报 / 视频封面 / 缩略图 / 社媒卡片 | 标题裁切/不可读、严重画面伪影 | 吸睛度与焦点、构图平衡、标题排版传达、色彩和谐度 |
| `diagram_chart` | 数据图表 / 科研图 / Mermaid & SVG 架构图 | 标签重叠截断、关键标签缺失/模糊、连线错乱裁切 | 理解清晰度、结构流向、标签排版、视觉编码质感 |
| `media_triage` | 批量照片与短视频素材初筛（`triage` 模式） | 严重虚焦/过曝欠曝、画面遮挡/损坏 | 主体清晰度、构图取景、光影色彩、成片可用性 |

---

## CLI 用法与自定义 Rubric

### 常用命令示例

```bash
# 1. 带风格参考图（--ref）与防删字红线（--context）的 PPT 爬坡
python scripts/visual_qa.py \
  --input ./renders/slide_03.png \
  --rubric slides \
  --ref ./brand/cover_style.png \
  --context ./notes/slide_03_keypoints.txt \
  --threshold 8.7 --max-rounds 3 \
  --state ./scratch/ratchet_state.json --json

# 2. 批量递归初筛素材目录
python scripts/visual_qa.py \
  --mode triage \
  --input ./raw_candidates \
  --recursive \
  --rubric media_triage --json

# 3. 跨版本文件名（demo-v1.png -> demo-v2.png）复用同一状态账本键
python scripts/visual_qa.py \
  --input ./assets/demo-v2.png \
  --item-key cover_poster \
  --rubric graphic_design \
  --state ./scratch/ratchet_state.json

# 4. 覆盖默认模型（也支持设置环境变量 VISUAL_RATCHET_MODEL）
python scripts/visual_qa.py --input ./ui.png --rubric web_ui --model gemini-decision-1
```

### 自定义 Rubric JSON 规范

通过 `--rubric ./my_rubric.json` 传入任意自定义标尺，所有 `dimensions` 的 `weight` 之和须为 `1.0`：

```json
{
  "name": "my_custom_rubric",
  "description": "Custom visual rubric.",
  "hard_gates": [
    {
      "id": "no_watermark",
      "instructions": "Does the image contain an unintended stock watermark?",
      "true_description": "A visible stock watermark or diagonal text overlay appears.",
      "false_description": "No unintended watermark is present.",
      "fail_when": "true",
      "threshold": 0.25
    }
  ],
  "dimensions": [
    {
      "id": "clarity",
      "weight": 0.5,
      "instructions": "How crisp and clear is the primary visual subject?",
      "criteria": [
        "Poor: muddy or confusing.",
        "Fair: recognizable but rough.",
        "Good: clean and clear.",
        "Excellent: sharp, publication-ready."
      ]
    },
    {
      "id": "polish",
      "weight": 0.5,
      "instructions": "How refined is the overall visual finish?",
      "criteria": [
        "Raw draft.",
        "Workable prototype.",
        "Polished design.",
        "Crafted studio quality."
      ]
    }
  ]
}
```

---

## 适配主流 AI Coding Agents

`SKILL.md` 遵循开放 Agent Skills 标准，可直接用于：
- **Antigravity / Codex**：放置于 `~/.agents/skills/visual-ratchet/`（或项目内 `.agents/skills/visual-ratchet/`）。
- **Claude Code**：放置于 `~/.claude/skills/visual-ratchet/`（或项目内 `.claude/skills/visual-ratchet/`）。
- **Cursor / OpenCode**：放置于工作区 skills 目录并在规则中引用 `SKILL.md`。

---

## 可选增强配置

### 1. 极简全局触发提示（`GEMINI.md` / `CLAUDE.md` / `AGENTS.md`）

将以下 4 行加入全局规则文件，让 Agent 在视觉任务中始终“先出 v1、只问一次、按需启动”：

```markdown
## Visual Ratchet Trigger
- 涉及视觉/多模态交付（Web/App UI、PPT/演示文稿、视频剪辑/抽帧、动效动画、封面/海报、数据/架构图表、批量素材初筛）时，先快速产出 v1 预览图或样本，严禁未经确认擅自启动多轮视觉爬坡。
- v1 完成后，用简短选项向用户询问一次是否启用 `visual-ratchet` 技能（不开启 / 轻量 2 轮≥8.3 / 高标 3 轮≥8.7 / 批量初筛）。
- 仅在用户确认后加载 `visual-ratchet` 执行；同一任务只问一次，达标或达轮次上限后自动停止。
```

### 2. 可选 Phase 2：无人值守 `Stop` 钩子（`.agents/hooks.json`）

适用于全自动 CI 或夜间批量精修场景，在 Agent 结束前自动复核视觉门禁（可选进阶配置，不影响开箱即用）：

```json
{
  "hooks": {
    "Stop": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "python ~/.agents/skills/visual-ratchet/scripts/visual_qa.py --input ./renders --rubric web_ui --state ./scratch/ratchet_state.json --threshold 8.5 --json"
          }
        ]
      }
    ]
  }
}
```

---

## 开源协议

MIT License — 详见 [LICENSE](LICENSE)。
