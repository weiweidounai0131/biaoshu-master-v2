---
name: biaoshu-master
description: 面向所有行业正式投标与方案竞标场景的本地优先、分阶段AI标书协作与交付工作流。适用于政企、通信、软件、SaaS、系统集成、工程建设、制造、能源、医疗、教育、咨询、运营、采购、培训及其他需要正式方案的项目；入口区分背景资料与参考资料并保持写作边界，支持需求与评分证据分析、目录和页数预算、分批Word生成、图片规划、逐图AI生图提示词、逻辑一致性检查、全批次终审确认与可选一键合并完整Word交付。仅当用户在当前消息明确引用本技能名称、`$biaoshu-master`或其路径时启用，不因对话仅涉及标书而自动调用。强制在每个大流程结束后停止并等待用户明确确认，不得列出阶段后在同一轮一口气全部执行。
---

# Biaoshu Master 标书协作工作流

## 1. 显式调用与初始化前置（硬规则）

- **显式调用**：仅当用户当前消息明确出现 `$biaoshu-master`、`biaoshu-master`、本技能路径或“使用主标技能”时加载执行；不得因对话仅涉及标书/招标自动触发。同一未结束工作流的连续步骤按确认闸门继续。
- **专属规则制作模式**：若用户显式调用本技能并包含“制作专属的标书生成规则”意图，立即转入 [专属规则制作模式](references/custom-rule-authoring.md)，不进入 G0–G7、不建项目工作区、不启确认台。默认规则 `references/stage4-writing-rules.md` 不可覆盖。
- **运行依赖**：首次调用先执行 `python3 scripts/install_dependencies.py`（清华镜像安装 `python-docx`、`openpyxl`、`xlrd`，详见 [INSTALL.md](INSTALL.md)），不依赖任何厂商私有 npm/MCP/插件。
- **版本检查**：显式调用后先运行 `python3 scripts/check_skill_update.py`，依次检查 [GitHub Contents API](https://api.github.com/repos/weiweidounai0131/biaoshu-master-v2/contents/skill-version.json?ref=main) 和 [GitHub raw](https://github.com/weiweidounai0131/biaoshu-master-v2/raw/refs/heads/main/skill-version.json)。若返回 `update_available`，先征得用户同意再更新。
  - 回复“是”且工作区干净时运行 `--update`，完成后提示用户重新调用并提交需求（更新前后资料与回执不得混用）；回复“否”则记录并继续；未明确回复保持等待；远端不可达则说明后继续。
- **隐私与发布**：项目资料、确认回执、Word/Excel 成稿、本机绝对路径与凭据仅保存在本地。经用户明确授权后，完成测试和版本递增，再发布到 [GitHub 免费版仓库](https://github.com/weiweidounai0131/biaoshu-master-v2) 并核对远端提交。

### 首次调用回复词（仅首轮或询问用法时发送一次）

> 我会按确认台的分阶段流程协作完成标书：先确认项目资料与“主标/陪标”定位，再建立评分响应和页数预算，确认章节框架与图片规划，获得写作授权后分批生成 Word，并逐批进行审阅、页数复核和审校版迭代，最后完成全部交付确认。主要交付物为用户选择数量的 1 至 5 个 Word 标书文件（全批次确认后可选择一键合并生成 1 份完整合并版 Word），以及 1 个图片规划 Excel（包含每张图可直接交给其他 AI 或设计工具使用的 AI 生图提示词）；本技能全程不调用生图模型、不插入图片。本 Skill 经过多轮测试，在 Claude、GPT、GLM、MiniMax、DeepSeek 等模型上表现良好，建议尽量使用上述模型运行。

---

## 2. 全局红线与按需参考索引

### 必须遵守的 6 条红线

1. **资料两分与事实边界**：`background_paths`（招标文件、需求书、评分表、澄清、客户正式资料）是项目事实与承诺底座；`reference_paths`（历史标书、公司经验）仅作方法与表达参考，严禁提升为事实或带入其中的客户、人员、证书、业绩、数字、日期或承诺。正文中严禁出现“根据会议”“需求书提到”“内部资料显示”“为满足评分”等制作痕迹，严禁虚构人员/证书/业绩/数据/授权。
2. **前端确认权威**：用户在确认台提交的字段即为权威要求（即使偏离默认值），直接按回执执行，禁止反问或要求聊天重复确认；回看前序阶段不改变后台状态，仅点击“修改本阶段”并二次确认后才归档下游并回退。
3. **浏览器优先与前台连续等待**：本地确认台与审校台是必经流程，宿主中立（不连接厂商专属 API）。所有 `--wait` / `--wait-only` 命令必须**前台阻塞运行**，严禁 `run_in_background=true`、异步拆任务或发“请提交后告诉我”结束回合；若宿主强制转入后台，必须在同一轮立刻前台续等。仅用户明确要求聊天确认，或确认台重试后健康检查仍失败（并写入 `fallback-record.json`）时才可回退聊天确认。
4. **原子写入与阶段守卫**：生成 `stage1`–`stage4` 推荐前必须先运行 `python3 scripts/stage_runtime_guard.py <project_dir> --stage <stage>`；推荐文件生成期间保持 `generation_status: generating`，完整校验并绑定上游哈希后才原子落盘 `generation_status: complete`。禁止宣称未实际执行的动作。
5. **全程不生图、不插图**：本技能固定交付用户选定数量的 `1–5` 份分批 Word（全批次确认后可选一键合并生成 1 份完整合并版 Word）+ `1` 份含逐图 `AI生图提示词` 的图片规划 Excel，不调用生图模型、不产出图片文件、不插入图片。
6. **一个回合只守当前闸门**：聊天路径下每个大流程交付可核验结果、风险与待确认项后停止；UI 路径下遵循连续确认编排，直到 Stage 4 最终交付锁定（`final-confirmed`）或用户明确在对话中要求暂停。

### 按需读取参考文档（进入对应阶段前再读，勿一次性全读）

| 阶段 / 场景 | 必读文档 |
|---|---|
| 确认台文件协议、状态机、回退与中断恢复 | [references/confirmation-ui.md](references/confirmation-ui.md) |
| Stage 1 评分提取、Stage 2 目录/重分配/整体调整、Stage 3 视觉方向与提示词 | [references/stage1-3-guide.md](references/stage1-3-guide.md) |
| Stage 4 写作论证规则、纵向加厚、重复控制与格式门禁 | [references/stage4-writing-rules.md](references/stage4-writing-rules.md) |
| Stage 4 生产与审校台协议、AI 复校、回修、暂停恢复与最终确认合并 | [references/production-review.md](references/production-review.md) |
| Stage 4 多批次子代理并行生产协议 | [references/parallel-batch-production.md](references/parallel-batch-production.md) |
| G7 终审检查表 / 工作模板 / 专属规则制作 | [review-checklists.md](references/review-checklists.md) · [workflow-templates.md](references/workflow-templates.md) · [custom-rule-authoring.md](references/custom-rule-authoring.md) |

---

## 3. 工作区管理与闸门编排

状态流转：`G0资料接收 → G1项目口径 → G2评分矩阵 → G3目录页数 → G4正文批次 → G5图片规划Excel → G6整合校正 → G7终审`

### 项目工作区解析与恢复
- 每次新建或恢复前先运行：
  `python3 scripts/project_workspace.py resolve --project-name "..." --client "..." [--tender-reference "..."] [--background-path <绝对路径>]`
  后续全部命令使用返回的 `project_dir` 和 `project_id`（默认根目录 `~/Documents/biaoshu-master-projects`，可用 `BIAOSHU_PROJECTS_ROOT`/`--root` 覆盖；多候选时要求明确 `--project-key`/`--project-dir`）。
- **新轮次 vs 恢复中断**：
  - 新一轮：`python3 scripts/prepare_intake.py <project_dir> --project-id <project_id> --background "..." --background-path <绝对路径> --reference-path <绝对路径>`（归档旧状态并新建 `run_id`）。
  - 恢复中断：先读 `bid_confirm_ui/workflow-state.json`、`callback-events.jsonl` 与各阶段文件，补齐“已确认但缺下游推荐”的断点，再运行 `prepare_intake.py <project_dir> --resume` 保留原入口与 `run_id`。

### 确认台统一命令与退出码协议（G0 → Stage 4 授权）

```bash
# 1) G0 串行前置：先 prepare_intake.py 并确认 prefill_ready: true，再单命令启动并前台等待入口回执
python3 scripts/bid_confirm_ui/server.py <project_dir> --daemon --wait --wait-stage intake --wait-timeout 0

# 2) 后续各阶段（stage1 / stage2 / stage3 / stage4）严格串行：
#    运行 stage_runtime_guard.py → 生成并原子写入完整推荐 → 立即前台阻塞续等
python3 scripts/stage_runtime_guard.py <project_dir> --stage <stage>
python3 scripts/bid_confirm_ui/server.py <project_dir> --wait-only --wait-stage <stage> --wait-timeout 0
```

- **必须给出本地 URL**：无论 `browser_opened=true/false`，首次可用时在回复中给出本地 URL；已有健康服务时只附着，绝不重复打开新页。
- **等待命令退出码处理**：
  - `0`：当前阶段已获有效回执，**在同一持续对话中立即读取回执 → 生成下一阶段推荐 → 续等下一阶段**（不结束回合）。
  - `5`：用户重开了更早阶段，旧等待撤销；立即读 `workflow-state.json` 从 `active_stage` 恢复。
  - `6`（仅 Stage 2）：收到 `stage2-rebalance-request.json`，重配章节下二三级标题、保留 `score_factor_id`/`score_point_id` 与匹配 `rebalance_request_id` 落盘后重等 `stage2`。
  - `7`（Stage 2/3）：收到 `stage2/3-ai-adjust-request.json`，结合 `instruction` 与 `current_data` 重生成完整推荐并写入匹配 `ai_adjust_request_id` 后重等同一阶段。

---

## 4. 各阶段核心动作（G0–G7）

### G0：入口资料与定位确认
- 严禁并行启动确认台：先提取对话背景、背景资料与参考资料路径，运行 `prepare_intake.py` 并核验 `prefill_ready: true` 且两类路径无交叉重复，再启动 `--daemon --wait --wait-stage intake`。
- 用户在弹窗单选主标/陪标并一次提交生成 `intake-confirmation.json`（不设 `00` 导航步骤，后续不可再改资料路径）。

### G1–G3：口径与评分提取（Stage 1）→ 标书框架（Stage 2）→ 图片规划（Stage 3）→ 最终授权（Stage 4）
- 详细字段、评分表提取、必需标题映射、页数预算与视觉方向五项规则，进入前必读 [references/stage1-3-guide.md](references/stage1-3-guide.md)。
- **Stage 1**：先 `build_stage1_recommendations.py` 建骨架，完整读取资料与评分表后写入 `stage1-recommendations.json`（默认整体移除商务评分行并记录 `omitted_categories`，`reviewed: false`）。
- **Stage 2**：依据 G1 回执建立评分响应矩阵，按评分因素与必需二级标题置顶规则生成锁定的一至三级目录与页数预算，写入 `stage2-recommendations.json`。
- **Stage 3**：完整预填 `visual_direction` 五项（`palette`/`style`/`background`/`density`/`avoid`，均非空）与逐图规划及 `ai_prompt`，写入 `stage3-recommendations.json`。
  陪标使用 `build_stage3_recommendations.py` 随机豁免部分章节的章首总览图，并在同章随机分散二、三级锚点和节内放置时点，避免每章固定章首、首个二级标题或首段。
- **Stage 4 最终授权页**：实测当前宿主子代理能力后运行 `python3 scripts/build_stage4_recommendations.py <project_dir>`（仅确认支持并行子代理时附加 `--subagents-available --subagent-max-parallel <上限>`）；用户选择 `1–5` 批 Word 与生成规则并授权后生成 `stage4-confirmation.json`。

### G4 & G5：正文分批生产、AI 复校、审校台与图片规划 Excel

进入正文生产前，必读 [references/stage4-writing-rules.md](references/stage4-writing-rules.md) 与 [references/production-review.md](references/production-review.md)；多批次并行生产另读 [references/parallel-batch-production.md](references/parallel-batch-production.md)。

1. **初始化与无缝切换（不得关闭前置确认台或新开页）**：
   ```bash
   python3 scripts/bid_delivery_ui/server.py <project_dir> --init
   python3 scripts/bid_delivery_ui/server.py <project_dir> --daemon --no-browser
   ```
   `--init` 会固化 `bid_delivery/stage4-writing-rules.md` 并在 `manifest.json` 登记 `writing_rules_sha256`；原确认台页面会自动 `location.replace()` 切入审校台。每批 `source/batch-NN.json` 必须写入匹配的 `writing_rules_sha256`。
2. **目录先行、页数硬约束与正式导出**：
   - 严格遵循 Stage 2 锁定的一至三级骨架（仅在已有三级标题下按需扩展四至六级，同级三级/四级密度 ≤ 7），严禁写入“本章（续）”等分批过渡段。
   - 陪标按 `--init` 输出及 `manifest.json` 的 `companion_profile.chapter_max_heading_levels` 执行各章标题上限。内容少的章以三级为主，中等章按需展开到四至五级，内容丰富的章可展开到六级，禁止各章一律拆到六级。每个 `image_placeholder` 必须按 Stage 3 已确认的标题锚点和 `placement_note` 放置，保留章节间和节内错位。
   - **Word 默认格式**：仿宋_GB2312 四号全黑色；标题加粗、无缩进、段前 10 磅；正文首行缩进 2 字符、1.25 倍行距；列表用 `·`；表格无底色黑色单边框、居中、无缩进；图片先用独立红色占位提示。
   - 主对话 AI 与所有并行子代理须先用 `export_word.py <project_dir> --batch <batch_id> --preview` 预估，子代理加 `--source <worker_source.json>`。低于计划 90% 时只做集中纵向加厚和本地预估，严禁正式导出或 AI 复校。`meets_page_floor: true` 后方可正式导出，优先写足 100%，允许超标，不设上限。
   - 并行时每个子代理的 prompt 必须带[派发硬约束模板](references/parallel-batch-production.md#协调者派发子代理必带硬约束模板)。子代理全程禁止运行 `create_ai_recheck_template.py`、`ai_recheck.py` 或自写七项 AI 复校报告。
3. **AI 复校硬闸门（每批人工审阅前必过）**：
   ```bash
   python3 scripts/bid_delivery_ui/create_ai_recheck_template.py <project_dir> --batch <batch_id>
   # 完整读取规则快照、源稿、Word、validation.json 并逐项填写 7 项 scope 结论（rules_read: true, status: passed|failed）
   python3 scripts/bid_delivery_ui/ai_recheck.py <project_dir> --batch <batch_id> --report <report.json> --validate-only
   python3 scripts/bid_delivery_ui/ai_recheck.py <project_dir> --batch <batch_id> --report <report.json>
   ```
   仅当返回 `report_status: passed` 且 `batch_status: ready_for_review` 时开放人工审阅。失败则修复、预估达标、重导出后再复校。并行模式由主协调者收齐全部达标批次后，逐批导出并统一执行一次完整 AI 复校。
4. **图片规划 Excel（G5）**：运行 `python3 scripts/bid_delivery_ui/export_image_plan.py <project_dir>`，基于 Stage 3 权威回执用 `openpyxl` 确定性导出单工作表「图片规划清单」并登记审校台。
5. **前台事件等待、受控回修、WPS 页数迭代与暂停恢复**：
   - 读取 `manifest.json.last_event_id`，以前台方式持续等待：
     `python3 scripts/bid_delivery_ui/server.py <project_dir> --wait-only --wait-event user-action --after-event-id <last_event_id> --wait-timeout 0`
   - 收到 `batch-confirmed`/`image-plan-confirmed` 继续下一批。收到 AI 改写请求或 `revision` 事件后核对源稿哈希，应用修改、预估达标、重导出并复校后续等。用户反馈 WPS 实测页数时运行 `record_wps_page_check.py`，仅低于计划 90% 时用 `begin_revision.py` 扩充并产出 `—审校版N`。
   - **暂停/恢复**：仅由当前 AI 通过 `--set-production-control paused|running` 控制（不关闭服务）；跨回合恢复先执行 `--resume` 再查 `--control-status`；前序阶段被重开时立即停止旧 Stage 4 链并切回新 `active_stage`。
6. **最终交付确认与可选一键合并完整 Word**：
   - 全部 Word 批次与图片规划 Excel 均已确认且无待处理请求后，审校台左侧解锁「确认全部交付」；批次数 > 1 时弹窗询问用户是否合并所有批次生成 1 份完整合并版 Word（`<项目名>-完整合并版.docx`，同时保留全部 N 份分批 Word，由 `merge_word.py` 确定性生成并校验）。
   - 等待命令收到 `final-confirmed` 事件后，读取 `confirmations/final-confirmation.json`，向用户汇总分批 Word、完整合并版 Word（如有）及图片规划 Excel 路径，确认审校服务已关闭后直接结束任务。

### G6 & G7：手工整合校正与终审定稿（按需执行）
- 用户要求手工整合、替图或终审时，先复制非覆盖版本，删除过渡段与占位提示、核对编号/黄色材料位/正式口径，完整执行 [references/review-checklists.md](references/review-checklists.md) 与 `python3 scripts/audit_bid_docx.py`；交付差异表、实际页数与问题处置清单（正文与图片均确认且用户明确要求前不导出 PDF）。

---

## 5. 统一工具与交付纪律

- 优先通过统一入口 `python3 scripts/cli.py`（或对应子脚本）执行工作区、确认台、导出、复校与审校台操作。
- 输出文件放入授权交付目录，原稿默认保留，修订稿使用清晰版本名；不把结构抽取校验说成视觉/WPS 实测校验。
- 聊天闸门回复固定包含：本阶段完成结果、关键风险与缺口、待确认事项、下一阶段名称及“收到确认后再继续”。
