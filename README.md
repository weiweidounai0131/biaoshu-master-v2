<div align="center">

<h1>标书 Master（Biaoshu Master）</h1>

<p><strong>跨宿主、本地优先、零构建离线的 AI 标书协作与交付工作流 Skill</strong></p>

<p>资料两分与主/陪标定位 → 项目口径与评分逐项核对 → 目录框架与篇幅预算 → 图片规划与逐图提示词 → 分批 Word 生成与 AI 七维复校 → 人工审阅与一键合并交付</p>

<p>
  <a href="https://github.com/weiweidounai0131/biaoshu-master-v2/blob/main/skill-version.json"><img src="https://img.shields.io/badge/Release-v0.2.1-b91c1c?style=flat-square" alt="v0.2.1" /></a>
  <img src="https://img.shields.io/badge/Host-Claude%20%2F%20Codex%20%2F%20Antigravity%20%2F%20Cursor-111827?style=flat-square" alt="Host: Claude / Codex / Antigravity / Cursor" />
  <img src="https://img.shields.io/badge/Python%203.8%2B-Zero--Build-2563eb?style=flat-square" alt="Python 3.8+ Zero-Build" />
  <img src="https://img.shields.io/badge/Local--First-Offline%20UI-0f766e?style=flat-square" alt="Local-First Offline UI" />
  <img src="https://img.shields.io/badge/Edition-Free-7c3aed?style=flat-square" alt="Free Edition" />
</p>

<p>
  <a href="#-界面预览">🖼️ 界面预览</a> •
  <a href="#-项目简介">✨ 项目简介</a> •
  <a href="#release-evolution">⚡ v0.1 → v0.2 进化</a> •
  <a href="#-核心功能一览">🚀 核心功能</a> •
  <a href="#-安装与快速开始">⬇️ 安装与使用</a> •
  <a href="#-项目结构与安全边界">📂 目录与边界</a>
</p>

<br />

<img src="./assets/screenshots/05-stage4-workbench.png" alt="标书 Master 生产与审校台，左侧为交付状态，中间为 Word 正文，右侧为审校面板" width="100%" />

</div>

---

## ✨ 项目简介

**标书 Master** 面向正式投标和方案竞标。AI 负责读取依据、编排目录、起草正文和复校，你在本地确认台核对关键决定，再到审校台逐批确认交付。

- **评分逐项可追溯**。保留评分原文和必需二级标题，将确认后的评分要求落到目录和正文。
- **写作前锁定范围**。先确认事实、章节和篇幅，再规划插图位置和逐图提示词。
- **交付量可控**。选定 **1–5 批 Word + 1 份图片规划 Excel**，全部确认后可将多批 Word 一键合并。
- **中断可恢复**。阶段回执、目录、源稿、校验报告与审校结论随项目落盘。

---

## 🖼️ 界面预览

截图使用虚构的「智慧园区综合运营服务示范项目」。演示设定为 6 项技术评分、6 个一级章节、100 页预算、8 张规划图和 2 个 Word 批次。

<table>
  <tr>
    <td width="50%" align="center">
      <a href="./assets/screenshots/01-stage1-scope.png"><img src="./assets/screenshots/01-stage1-scope.png" alt="Stage 1 项目口径与评分核对" /></a><br />
      <sub><strong>Stage 1 · 项目口径与评分核对</strong><br />确认服务对象与范围，核对评分原文与必需标题</sub>
    </td>
    <td width="50%" align="center">
      <a href="./assets/screenshots/02-stage2-framework.png"><img src="./assets/screenshots/02-stage2-framework.png" alt="Stage 2 标书框架与篇幅预算" /></a><br />
      <sub><strong>Stage 2 · 标书框架与篇幅预算</strong><br />关联评分要求，分配各章篇幅</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <a href="./assets/screenshots/03-stage3-images.png"><img src="./assets/screenshots/03-stage3-images.png" alt="Stage 3 图片规划与逐图 AI 提示词" /></a><br />
      <sub><strong>Stage 3 · 图片规划与逐图 AI 提示词</strong><br />统一视觉方向，定位构图、节点与放置标题</sub>
    </td>
    <td width="50%" align="center">
      <a href="./assets/screenshots/04-stage4-confirm.png"><img src="./assets/screenshots/04-stage4-confirm.png" alt="Stage 4 最终交付确认" /></a><br />
      <sub><strong>Stage 4 · 最终交付确认</strong><br />核对 Word 批次、图片规划 Excel 和输出位置</sub>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <a href="./assets/screenshots/05-stage4-workbench.png"><img src="./assets/screenshots/05-stage4-workbench.png" alt="Stage 4 生产与审校台" width="100%" /></a><br />
      <sub><strong>Stage 4 · 生产与审校台</strong><br />对照批次状态阅读正文，通过右侧面板提交审校意见</sub>
    </td>
  </tr>
</table>

---

<a name="release-evolution"></a>

## ⚡ v0.1.x → v0.2.x 核心进化

| 维度 | v0.1.x | v0.2.1 |
| :--- | :--- | :--- |
| **界面与交互** | 确认页和审校台各自维护页面样式 | **经典红、圆角扁平布局、15 px 毛玻璃**，统一阶段导航、表单与工作台反馈 |
| **脚本架构** | 从各脚本单独进入，服务承担多项职责 | 按 CLI、UI 服务、工作流与校验、状态持久化、导出交付五层组织，以 **`scripts/cli.py`** 为统一入口 |
| **图片规划 Excel** | 基础 `openpyxl` 导出，带可选 Node 增强路径 | 单工作表由 **纯 Python `openpyxl`** 统一生成，运行时无需 Node |
| **完整 Word 交付** | 逐批交付 Word | 所有批次确认后，按原批次顺序**确定性合并**为一份完整 Word |
| **陪标差异化** | 共用常规标题深度与图片规划方式 | **章级 3–6 级标题上限 + 图片位置随机化**，保留评分原文与必需标题顺序 |
| **Windows / macOS 交付** | 批次导出与人工确认 | 补强 Windows 目录选择与文件共享冲突重试，并加强最终交付的文件校验及重复提交处理 |
| **自动化验证** | 持续回归确认和审校流程 | **111 项 Python 单测**，覆盖页数下限、子代理复校限制、分批与合并、工作流、陪标变体和更新行为 |

---

## 🚀 核心功能一览

### 1. 资料两分与主标 / 陪标定位

背景资料决定项目事实、评分口径和承诺边界。历史标书与成熟方案用作参考。入口确认资料归类与标书定位，并将决定绑定项目回执。

### 2. 评分核对与目录页数预算

逐条对照评分因素、评分要求、计分规则及引用片段，确认必需二级标题和顺序。以此组织一至三级目录和各章节的页数预算，形成分批编制的框架。

### 3. 图片规划与逐图提示词

为每张图指定图号、放置标题、表达目的、核心节点和构图。可在确认台调整统一视觉方向，最终导出单工作表 Excel，供其他工具使用逐图提示词。

### 4. 分批 Word 编制

选择 **1–5 批**和适用的生成规则。系统按目录与篇幅拆分批次，校验源稿结构、章节覆盖及规划占位。每批先预估页数，达到计划的 **90%** 后才正式导出 Word。允许超标，不设上限。

### 5. AI 七维复校与人工审阅

主对话 AI 在页数达标并正式导出后核对七项规则，报告绑定源稿和 Word。并行编制时，子代理负责各批次的页数预估和本地校验，不得自行执行 AI 复校。主协调者收齐全部达标批次并逐批正式导出后，统一执行 AI 复校。复校通过后，用户可标记段落、表格或图片占位，直接修改支持的内容，或提交 AI 修改请求。

### 6. 分批验收和一键合并

逐批确认 Word，再确认图片规划 Excel。最终交付时可选按既定顺序合并多批 Word，并保留独立批次文件。

### 7. 回执驱动的恢复与回退

确认回执、导出检验与修订记录保存在项目目录。前序页面支持只读回看，主动重新打开阶段修改时，下游结果会归档并按新口径重走确认。

### 8. 陪标防雷同双随机性

各章按内容量和页数分配 **3–6 级**的标题深度上限。图片可在不同章节豁免总览图，并在允许的二、三级标题与节内时点之间错开分布。评分原文、确认后的标题和事实依据仍受工作流校验约束。

---

## ⬇️ 安装与快速开始

需要 **Python 3.8+**、浏览器，以及支持本地 Skill 和脚本执行的宿主。本地 UI 无需构建，浏览器通过本机回环地址访问。

### Git 安装

以下以 Codex 的用户技能目录为例。Claude、Antigravity 和 Cursor 使用各自支持的技能目录。

```bash
mkdir -p ~/.codex/skills
git clone https://github.com/weiweidounai0131/biaoshu-master-v2.git ~/.codex/skills/biaoshu-master
cd ~/.codex/skills/biaoshu-master
python3 scripts/install_dependencies.py
```

### ZIP 安装

1. 下载 [GitHub 源码 ZIP](https://github.com/weiweidounai0131/biaoshu-master-v2/archive/refs/heads/main.zip)，或使用根目录为 `biaoshu-master/` 的 v0.2.1 安装包。
2. 解压后将内含 `SKILL.md` 的文件夹命名为 `biaoshu-master`，放入宿主技能目录。
3. 在该目录运行 `python3 scripts/install_dependencies.py`。依赖及故障排查见 [INSTALL.md](INSTALL.md)。

> **v0.1.x 用户**需要从新 GitHub 仓库重新安装。v0.2.0 起使用新的版本查询与下载地址。

### 在宿主中调用

```text
请使用 $biaoshu-master，按主标编写智慧园区综合运营服务项目技术标。
背景资料是需求说明书和技术评分表，历史方案只作参考。
先打开本地确认台，逐阶段提交供我确认，再开始编制正文。
```

长文写作和复校可选 Claude、GPT、GLM、MiniMax 或 DeepSeek 系列的长上下文模型，模型及并行子代理可用性取决于宿主。

---

## 📂 项目结构与安全边界

```text
biaoshu-master/
├── SKILL.md                      # 宿主入口与阶段闸门
├── INSTALL.md                    # 安装与运行依赖
├── skill-version.json            # GitHub 版本清单
├── skill-update.json             # GitHub 查询与下载配置
├── agents/                       # 宿主元数据
├── references/                   # 确认台协议、写作规则、终审清单
├── rules/                        # 通用规则索引和领域预设
├── scripts/
│   ├── cli.py                    # 统一 CLI
│   ├── bid_confirm_ui/           # 阶段确认、校验和状态管理
│   └── bid_delivery_ui/          # 生产审校、Word / Excel 导出与合并
└── assets/                       # 品牌素材和虚构演示截图
```

本地确认台与审校台只绑定回环地址。项目材料、回执、正文、表格、修订和交付文件由本地项目目录及用户选定的交付目录保存。依赖安装和版本检查会访问对应服务，模型如何处理输入由所选宿主决定。

图片交付限于位置、用途、构图和提示词。Skill 不调用生图模型，不保存生成图片，也不向 Word 插入图片。

版本、安装及源码统一通过 [GitHub 免费版仓库](https://github.com/weiweidounai0131/biaoshu-master-v2) 提供。
