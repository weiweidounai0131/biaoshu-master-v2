"""Structured source validation, outline alignment, page estimation, and AI recheck registration."""

from __future__ import annotations

import math
import copy
import json
import sys
from pathlib import Path
from typing import Any, Optional

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from bid_confirm_ui import server as confirm_ui
import rule_profiles
from bid_delivery_ui.image_prompt import compose_ai_image_prompt, prompt_for_image
from bid_delivery_ui.store import *  # noqa: F401,F403
from bid_delivery_ui.manifest import *  # noqa: F401,F403


def _require_table_rows(value: Any, columns: list[str]) -> list[list[str]]:
    if not isinstance(value, list):
        raise ValueError("表格行必须是列表")
    rows: list[list[str]] = []
    for row in value:
        if not isinstance(row, list) or len(row) != len(columns):
            raise ValueError("表格行列数必须与表头一致")
        rows.append([_require_nonempty_string(item, "表格单元格") for item in row])
    return rows


def _source_chapter_map(chapters: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    seen_ids: set[str] = set()
    numbers: set[str] = set()
    output: dict[str, dict[str, Any]] = {}
    for index, chapter in enumerate(chapters, 1):
        if not isinstance(chapter, dict):
            raise ValueError("源稿章节必须是对象")
        _require_exact_keys(chapter, {"id", "number", "title", "level", "order"}, "源稿章节")
        chapter_id = _require_nonempty_string(chapter.get("id"), "源稿章节ID")
        number = _require_nonempty_string(chapter.get("number"), "源稿章节编号")
        _require_nonempty_string(chapter.get("title"), "源稿章节标题")
        if chapter_id in seen_ids or number in numbers:
            raise ValueError("源稿章节ID或编号重复")
        if _require_positive_int(chapter.get("level"), "源稿章节层级") > 6:
            raise ValueError("源稿章节层级不能超过六级")
        if chapter.get("order") != index:
            raise ValueError("源稿章节顺序必须从1连续编号")
        seen_ids.add(chapter_id)
        numbers.add(number)
        output[chapter_id] = chapter
    return output


def source_structure_metrics(source: dict[str, Any], manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate heading attachment and return density metrics for review."""
    chapter_map = {str(chapter["id"]): chapter for chapter in source["chapters"]}
    caps = {}
    if manifest and manifest.get("tender_position") == "companion":
        caps = manifest.get("companion_profile", {}).get("chapter_max_heading_levels", {})
    records: list[dict[str, Any]] = []
    stacks: dict[str, list[dict[str, Any]]] = {}
    seen_numbers: set[tuple[str, str]] = set()
    support_types = {"paragraph", "list", "table", "image_placeholder", "material_placeholder"}

    for block in source["blocks"]:
        chapter_id = str(block["chapter_id"])
        stack = stacks.setdefault(chapter_id, [])
        if block["type"] == "heading":
            level = int(block["level"])
            number = str(block["number"]).strip()
            cap = caps.get(chapter_id)
            if isinstance(cap, int) and 3 <= cap <= 6 and level > cap:
                chapter_num = chapter_map[chapter_id]["number"]
                raise ValueError(f"陪标模式第{chapter_num}章标题层级超限：{number}为{level}级，本章上限为{cap}级（按内容量在3-6级波动）")
            key = (chapter_id, number)
            if key in seen_numbers:
                raise ValueError(f"源稿标题编号重复：{number}")
            while stack and int(stack[-1]["level"]) >= level:
                stack.pop()
            parent = stack[-1] if stack else None
            if level == 2:
                chapter_number = str(chapter_map[chapter_id].get("number", "")).strip()
                if chapter_number and not number.startswith(chapter_number + "."):
                    raise ValueError(f"二级标题{number}未挂靠一级章节{chapter_number}")
            elif parent is None or int(parent["level"]) != level - 1:
                raise ValueError(f"标题{number}缺少有效的{level - 1}级父标题")
            elif not number.startswith(parent["number"] + "."):
                raise ValueError(f"标题{number}未挂靠父标题{parent['number']}")
            record = {
                "chapter_id": chapter_id,
                "level": level,
                "number": number,
                "children": [],
                "support_blocks": 0,
                "paragraph_lengths": [],
            }
            if parent is not None:
                parent["children"].append(record)
            records.append(record)
            seen_numbers.add(key)
            stack.append(record)
        elif block["type"] in support_types and stack:
            current = stack[-1]
            current["support_blocks"] += 1
            if block["type"] == "paragraph":
                current["paragraph_lengths"].append(len(str(block["text"]).strip()))

    heading_counts = {str(level): 0 for level in range(2, 7)}
    support_counts: dict[str, int] = {}
    average_paragraph_chars: dict[str, float] = {}
    warnings: list[str] = []
    for record in records:
        level = int(record["level"])
        heading_counts[str(level)] += 1
        child_count = len(record["children"])
        if level == 2 and child_count > MAX_LEVEL3_PER_LEVEL2:
            raise ValueError(f"三级标题数量超限：{record['number']}下有{child_count}个，最多{MAX_LEVEL3_PER_LEVEL2}个")
        if level == 3 and child_count > MAX_LEVEL4_PER_LEVEL3:
            raise ValueError(f"四级标题数量超限：{record['number']}下有{child_count}个，最多{MAX_LEVEL4_PER_LEVEL3}个")
        if level >= 2 and record["support_blocks"] == 0 and not record["children"]:
            raise ValueError(f"标题{record['number']}下没有正文、列表或表格支撑")
        if level >= 4 and not record["children"] and record["support_blocks"] < MIN_DEEP_SUPPORT_BLOCKS:
            raise ValueError(f"四级及以下标题{record['number']}正文支撑不足，至少需要{MIN_DEEP_SUPPORT_BLOCKS}个内容块")
        if level == 2 and 0 < child_count < 4:
            warnings.append(f"{record['number']}下三级标题较少（{child_count}个），请确认是否需要合并或展开")
        if level == 3 and child_count == 0 and caps.get(record["chapter_id"]) != 3:
            warnings.append(f"{record['number']}未设置四级标题，正文应优先在现有段落内讲透")
        support_counts[record["number"]] = record["support_blocks"]
        lengths = record["paragraph_lengths"]
        if lengths:
            average_paragraph_chars[record["number"]] = round(sum(lengths) / len(lengths), 1)

    return {
        "heading_counts": heading_counts,
        "support_blocks_by_heading": support_counts,
        "average_paragraph_chars": average_paragraph_chars,
        "warnings": warnings,
        "limits": {
            "max_level3_per_level2": MAX_LEVEL3_PER_LEVEL2,
            "max_level4_per_level3": MAX_LEVEL4_PER_LEVEL3,
            "min_deep_support_blocks": MIN_DEEP_SUPPORT_BLOCKS,
        },
    }


def validate_source_against_confirmed_outline(project_dir: Path, source: dict[str, Any], batch: dict[str, Any]) -> None:
    """Keep the selected Stage-2 level 2/3 segments locked during production."""
    bound = confirm_ui.stage2_confirmation_valid(project_dir / confirm_ui.DATA_DIR_NAME)
    if not bound:
        raise ValueError("标书框架确认回执不存在或已失效，不能校验正文目录")
    _stage2_source, receipt = bound
    data = receipt.get("data")
    roots = data.get("chapters") if isinstance(data, dict) else None
    if not isinstance(roots, list):
        raise ValueError("已确认标书框架缺少目录树")

    expected: list[tuple[str, int, str, str]] = []
    node_paths: dict[str, list[str]] = {}
    node_map: dict[str, dict[str, Any]] = {}

    def index_tree(nodes: Any, chapter_id: str, prefix: str, path_prefix: list[str]) -> None:
        if not isinstance(nodes, list):
            raise ValueError("已确认目录树结构无效")
        for index, node in enumerate(nodes, 1):
            if not isinstance(node, dict):
                raise ValueError("已确认目录节点无效")
            number = str(node.get("number") or (f"{prefix}.{index}" if prefix else str(index))).strip()
            node_id = str(node.get("id", "")).strip()
            if not node_id or node_id in node_map:
                raise ValueError("已确认目录节点ID缺失或重复")
            node_paths[node_id] = [*path_prefix, node_id]
            node_map[node_id] = {**node, "number": number, "_chapter_id": chapter_id}
            index_tree(node.get("children", []), chapter_id, number, [*path_prefix, node_id])

    roots_by_id: dict[str, dict[str, Any]] = {}
    for root in roots:
        if not isinstance(root, dict):
            raise ValueError("已确认一级章节无效")
        chapter_id = str(root.get("id", "")).strip()
        if chapter_id:
            roots_by_id[chapter_id] = root
            index_tree(root.get("children", []), chapter_id, str(root.get("number", "")).strip(), [chapter_id])

    include_ids: set[str] = set()

    def walk_outline_nodes(node: dict[str, Any]):
        yield node
        children = node.get("children", [])
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    yield from walk_outline_nodes(child)

    segments = batch.get("segments")
    if isinstance(segments, list) and segments:
        for segment in segments:
            path = segment.get("path_ids") if isinstance(segment, dict) else None
            if not isinstance(path, list) or not path:
                raise ValueError("Word批次目录分段缺少路径")
            selected_id = str(path[-1])
            if selected_id not in node_map and selected_id not in roots_by_id:
                raise ValueError("Word批次目录分段不属于已确认框架")
            include_ids.update(str(item) for item in path[1:])
            selected_node = node_map[selected_id] if selected_id in node_map else roots_by_id[selected_id]
            for node in walk_outline_nodes(selected_node):
                node_id = str(node.get("id", "")).strip()
                if node_id:
                    include_ids.add(node_id)
    else:
        include_ids.update(node_paths)

    def collect(nodes: Any, chapter_id: str, prefix: str) -> None:
        for index, node in enumerate(nodes, 1):
            number = str(node.get("number") or (f"{prefix}.{index}" if prefix else str(index))).strip()
            level = int(node.get("level") or len(number.split(".")))
            if str(node.get("id", "")).strip() in include_ids and level in {2, 3}:
                expected.append((chapter_id, level, number, str(node.get("title", "")).strip()))
            collect(node.get("children", []), chapter_id, number)

    for root in roots:
        chapter_id = str(root.get("id", "")).strip()
        if chapter_id in batch.get("chapter_ids", []):
            collect(root.get("children", []), chapter_id, str(root.get("number", "")).strip())

    # Older manually-created confirmations may contain no level-2/3 outline.
    # Keep those projects readable while enforcing the lock for current runs.
    if not expected:
        return
    actual = [
        (str(block["chapter_id"]), int(block["level"]), str(block["number"]).strip(), str(block["title"]).strip())
        for block in source["blocks"]
        if block["type"] == "heading" and int(block["level"]) in {2, 3}
    ]
    if actual == expected:
        return
    expected_numbers = {item[2] for item in expected}
    missing = [item[2] for item in expected if item not in actual]
    extra = [item[2] for item in actual if item not in expected]
    changed = [item[2] for item in actual if item[2] in expected_numbers and item not in expected]
    details = []
    if missing:
        details.append("缺少" + "、".join(missing[:8]))
    if extra:
        details.append("新增" + "、".join(extra[:8]))
    if changed:
        details.append("标题或层级变化" + "、".join(changed[:8]))
    raise ValueError("正文一至三级目录未遵守阶段2确认骨架：" + "；".join(details or ["顺序不一致"]) + "；请回到阶段2重新确认目录")


def validate_batch_source(source: dict[str, Any], manifest: dict[str, Any], batch: dict[str, Any]) -> None:
    """Validate the host-neutral, read-only source used by the review page."""
    _require_exact_keys(source, {
        "schema_version", "kind", "project_id", "stage4_confirmation_sha256", "batch_id", "batch_order",
        "source_version", "generated_at", "updated_at", "writing_rules_sha256", "planned_pages", "actual_pages", "chapters", "blocks",
    }, "Word结构化源稿")
    if source.get("schema_version") != SCHEMA_VERSION or source.get("kind") != "bid_delivery_source":
        raise ValueError("Word结构化源稿版本不支持")
    if source.get("project_id") != manifest["project_id"]:
        raise ValueError("Word结构化源稿项目不匹配")
    if source.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("Word结构化源稿未绑定当前最终授权")
    _require_sha256(source.get("writing_rules_sha256"), "Word结构化源稿标书生成规则摘要")
    if source["writing_rules_sha256"] != manifest["writing_rules"]["project_sha256"]:
        raise ValueError("Word结构化源稿未读取当前Stage4标书生成规则")
    if source.get("batch_id") != batch["id"] or source.get("batch_order") != batch["order"]:
        raise ValueError("Word结构化源稿批次不匹配")
    _require_positive_int(source.get("source_version"), "Word结构化源稿版本号")
    _require_nonempty_string(source.get("generated_at"), "Word结构化源稿生成时间")
    _require_nonempty_string(source.get("updated_at"), "Word结构化源稿更新时间")
    if source.get("planned_pages") != batch["planned_pages"]:
        raise ValueError("Word结构化源稿计划页数与批次不一致")
    actual_pages = source.get("actual_pages")
    if actual_pages is not None:
        _require_positive_int(actual_pages, "Word结构化源稿实际页数")
    chapters = source.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("Word结构化源稿缺少章节")
    chapter_map = _source_chapter_map(chapters)
    if list(chapter_map) != batch["chapter_ids"]:
        raise ValueError("Word结构化源稿章节范围与批次授权不一致")
    if [chapter_map[item]["number"] for item in batch["chapter_ids"]] != batch["chapter_numbers"]:
        raise ValueError("Word结构化源稿章节编号与批次授权不一致")
    if [chapter_map[item]["title"] for item in batch["chapter_ids"]] != batch["chapter_titles"]:
        raise ValueError("Word结构化源稿章节标题与批次授权不一致")
    blocks = source.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("Word结构化源稿缺少内容块")
    seen_ids: set[str] = set()
    for index, block in enumerate(blocks, 1):
        if not isinstance(block, dict):
            raise ValueError("Word结构化源稿内容块必须是对象")
        block_type = block.get("type")
        if block_type not in SOURCE_BLOCK_TYPES:
            raise ValueError("Word结构化源稿内容块类型不支持")
        common = {"id", "order", "type", "chapter_id"}
        expected = common | ({"level", "number", "title"} if block_type == "heading" else {"text"} if block_type == "paragraph" else {"items"} if block_type == "list" else {"columns", "rows"} if block_type == "table" else {"figure_no", "name", "note"} if block_type == "image_placeholder" else {"label", "note"} if block_type == "material_placeholder" else set())
        _require_exact_keys(block, expected, "Word结构化源稿内容块")
        block_id = _require_nonempty_string(block.get("id"), "内容块ID")
        if block_id in seen_ids:
            raise ValueError("Word结构化源稿内容块ID重复")
        if block.get("order") != index:
            raise ValueError("Word结构化源稿内容块顺序必须从1连续编号")
        if block.get("chapter_id") not in chapter_map:
            raise ValueError("Word结构化源稿内容块未关联本批章节")
        if block_type == "heading":
            level = _require_positive_int(block.get("level"), "小标题层级")
            if not 2 <= level <= 6:
                raise ValueError("小标题层级必须为2至6")
            _require_nonempty_string(block.get("number"), "小标题编号")
            _require_nonempty_string(block.get("title"), "小标题名称")
        elif block_type == "paragraph":
            _require_nonempty_string(block.get("text"), "正文内容")
        elif block_type == "list":
            _require_string_list(block.get("items"), "列表项")
        elif block_type == "table":
            columns = _require_string_list(block.get("columns"), "表格表头")
            _require_table_rows(block.get("rows"), columns)
        elif block_type == "image_placeholder":
            _require_nonempty_string(block.get("figure_no"), "图片占位图号")
            _require_nonempty_string(block.get("name"), "图片占位名称")
            _require_nonempty_string(block.get("note"), "图片占位说明")
        elif block_type == "material_placeholder":
            _require_nonempty_string(block.get("label"), "材料待补标签")
            _require_nonempty_string(block.get("note"), "材料待补说明")
        seen_ids.add(block_id)
    source_structure_metrics(source, manifest)


def page_bounds(planned_pages: int) -> tuple[int, Optional[int]]:
    """Return the minimum accepted page count and an unlimited maximum."""
    planned = _require_positive_int(planned_pages, "计划页数")
    return max(1, (planned * 9 + 9) // 10), None


def estimate_source_pages(source: dict[str, Any], calibration_ratio: float = 1.0) -> dict[str, Any]:
    """Estimate pagination pressure from structured source blocks.

    Tables, lists and placeholders consume vertical space beyond their literal
    text. The result catches materially thin drafts before Word review; WPS
    remains the rendered-document authority.
    """
    if isinstance(calibration_ratio, bool) or not isinstance(calibration_ratio, (int, float)) or not math.isfinite(float(calibration_ratio)) or calibration_ratio <= 0:
        raise ValueError("页数校准比例无效")
    chapter_units = {chapter["id"]: 0 for chapter in source["chapters"]}
    forced_breaks = 0
    for block in source["blocks"]:
        kind = block["type"]
        if kind == "paragraph":
            units = len(block["text"])
        elif kind == "heading":
            units = max(50, len(block["title"]) + 24)
        elif kind == "list":
            units = sum(max(70, len(item) + 28) for item in block["items"])
        elif kind == "table":
            units = 110 + sum(max(130, sum(len(cell) for cell in row) + 42) for row in block["rows"])
        elif kind in {"image_placeholder", "material_placeholder"}:
            units = 150
        else:
            forced_breaks += 1
            units = 0
        chapter_units[block["chapter_id"]] += units
    total_units = sum(chapter_units.values())
    raw_estimated_pages = max(1, (total_units + ESTIMATED_PAGE_UNITS - 1) // ESTIMATED_PAGE_UNITS + forced_breaks)
    estimated_pages = max(1, int(math.ceil(raw_estimated_pages * float(calibration_ratio))))
    return {
        "estimated_pages": estimated_pages,
        "raw_estimated_pages": raw_estimated_pages,
        "calibration_ratio": float(calibration_ratio),
        "estimated_units": total_units,
        "units_per_page": ESTIMATED_PAGE_UNITS,
        "chapter_estimates": [
            {"chapter_id": chapter["id"], "title": chapter["title"], "estimated_units": chapter_units[chapter["id"]]}
            for chapter in source["chapters"]
        ],
    }


def _require_source_page_floor(source: dict[str, Any], batch: dict[str, Any], calibration_ratio: float = 1.0) -> dict[str, Any]:
    estimate = estimate_source_pages(source, calibration_ratio)
    lower_bound, _ = page_bounds(batch["planned_pages"])
    if estimate["estimated_pages"] < lower_bound:
        chapters = sorted(estimate["chapter_estimates"], key=lambda item: item["estimated_units"])
        thin = "、".join(item["title"] for item in chapters[:3])
        raise ValueError(
            f"源稿预计约{estimate['estimated_pages']}页，低于计划{batch['planned_pages']}页的允许下限{lower_bound}页；"
            "无论主对话还是子代理，未达允许下限前严禁正式导出或执行 AI 复校。"
            f"请先按累计缺页量集中扩充薄弱章节（{thin}），并用 "
            "export_word.py <project_dir> --batch <batch_id> --preview 预估达标后再正式导出"
        )
    return estimate


def validate_batch_image_alignment(project_dir: Path, source: dict[str, Any], batch: dict[str, Any]) -> None:
    """Reject source/Stage-3 drift before it reaches Word or the review page."""
    stage3_source, _stage3_receipt = _stage3_image_plan(project_dir)
    if isinstance(batch.get("image_ids"), list):
        selected_image_ids = set(batch["image_ids"])
        expected = {
            image["figure_no"]: (image["chapter_id"], image["name"])
            for image in stage3_source["images"]
            if image.get("id") in selected_image_ids
        }
    else:
        expected = {
            image["figure_no"]: (image["chapter_id"], image["name"])
            for image in stage3_source["images"]
            if image["chapter_id"] in batch["chapter_ids"]
        }
    actual = {
        block["figure_no"]: (block["chapter_id"], block["name"])
        for block in source["blocks"]
        if block["type"] == "image_placeholder"
    }
    if actual != expected:
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        changed = sorted(number for number in set(expected) & set(actual) if expected[number] != actual[number])
        details = []
        if missing:
            details.append(f"缺少{'、'.join(missing)}")
        if extra:
            details.append(f"多出{'、'.join(extra)}")
        if changed:
            details.append(f"位置或名称不一致{'、'.join(changed)}")
        raise ValueError("Word源稿图片占位与已确认图片规划不一致：" + "；".join(details))


def load_batch_source_for_export(
    project_dir: Path, batch_id: str, *, preview: bool = False, source_path: Optional[Path] = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Load a generated or edited source before its Word file is registered.

    This is intentionally separate from ``load_batch_source``: a host may only
    export a source that is bound to the active final-delivery receipt, but the
    export itself must exist before the normal review reader can be opened.
    """
    if source_path is not None and not preview:
        raise ValueError("自定义源稿路径仅用于预览")
    manifest = load_manifest(project_dir, read_only=preview)
    batch = _batch_by_id(manifest, batch_id)
    allowed_statuses = {"generating", "regenerating", "export_pending"}
    if source_path is not None:
        allowed_statuses.add("pending")
    if batch["status"] not in allowed_statuses:
        raise ValueError("当前Word批次不处于可导出状态")
    if source_path is None:
        source_path = _safe_delivery_file(project_dir, batch["source_path"])
    else:
        source_path = source_path.expanduser().resolve()
    if not source_path.is_file():
        raise ValueError(f"需要先生成可读取的结构化源稿：{source_path}")
    source = read_json(source_path)
    validate_batch_source(source, manifest, batch)
    validate_source_against_confirmed_outline(project_dir, source, batch)
    validate_batch_image_alignment(project_dir, source, batch)
    return manifest, batch, source


def _stage3_image_plan(project_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    confirmed = confirm_ui.stage3_confirmation_valid(project_dir / confirm_ui.DATA_DIR_NAME)
    if not confirmed:
        raise ValueError("图片规划确认回执不存在、已失效，或其上游确认已变化")
    _source, _stage2_receipt, receipt = confirmed
    data = receipt.get("data")
    if not isinstance(data, dict):
        raise ValueError("图片规划确认回执缺少用户确认的数据")
    return data, receipt


def build_image_plan_source(project_dir: Path) -> dict[str, Any]:
    """Persist the one Excel source from the confirmed Stage-3 image plan.

    It records planning instructions only. No asset path, generated image, or
    image insertion operation is part of this source.
    """
    manifest = load_manifest(project_dir)
    stage3_source, stage3_receipt = _stage3_image_plan(project_dir)
    workbook = manifest["image_plan_workbook"]
    visual_direction = copy.deepcopy(stage3_source["visual_direction"])
    images = copy.deepcopy(stage3_source["images"])
    for image in images:
        image["ai_prompt"] = prompt_for_image(image, visual_direction)
    source = {
        "schema_version": SCHEMA_VERSION,
        "kind": "bid_delivery_image_plan_source",
        "project_id": manifest["project_id"],
        "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "stage3_confirmation_sha256": stage3_receipt["confirmation_sha256"],
        "generated_at": utc_now(),
        "visual_direction": visual_direction,
        "images": images,
        "cleanup_actions": copy.deepcopy(stage3_source["cleanup_actions"]),
    }
    validate_image_plan_source(source, manifest, project_dir)
    path = _safe_delivery_file(project_dir, workbook["source_path"])
    atomic_write_json(path, source)
    workbook["source_sha256"] = sha256_file(path)
    workbook["export_sha256"] = None
    workbook["status"] = "generating"
    _write_manifest(project_dir, manifest)
    return source


def validate_image_plan_source(source: dict[str, Any], manifest: dict[str, Any], project_dir: Path) -> None:
    expected = {
        "schema_version", "kind", "project_id", "stage4_confirmation_sha256",
        "stage3_confirmation_sha256", "generated_at", "visual_direction", "images", "cleanup_actions",
    }
    _require_exact_keys(source, expected, "图片规划结构化源稿")
    if source.get("schema_version") != SCHEMA_VERSION or source.get("kind") != "bid_delivery_image_plan_source":
        raise ValueError("图片规划结构化源稿版本不支持")
    if source.get("project_id") != manifest["project_id"]:
        raise ValueError("图片规划结构化源稿项目不匹配")
    if source.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("图片规划结构化源稿未绑定当前最终授权")
    _require_sha256(source.get("stage3_confirmation_sha256"), "图片规划阶段三确认摘要")
    _require_nonempty_string(source.get("generated_at"), "图片规划源稿生成时间")
    stage3_source, stage3_receipt = _stage3_image_plan(project_dir)
    if source["stage3_confirmation_sha256"] != stage3_receipt["confirmation_sha256"]:
        raise ValueError("图片规划结构化源稿未绑定当前图片确认")
    # The confirmed Stage-3 plan is the immutable baseline.  A delivery-stage
    # Excel may carry a locally saved revision, but it must still satisfy the
    # same chapter, figure-number and placement constraints as that baseline.
    candidate = copy.deepcopy(stage3_source)
    candidate["visual_direction"] = source["visual_direction"]
    candidate["images"] = source["images"]
    candidate["cleanup_actions"] = source["cleanup_actions"]
    confirmed = confirm_ui.stage3_confirmation_valid(project_dir / confirm_ui.DATA_DIR_NAME)
    if not confirmed:
        raise ValueError("图片规划确认回执不存在、已失效，或其上游确认已变化")
    _baseline, stage2_receipt, _stage3_receipt = confirmed
    confirm_ui.validate_image_plan(candidate, stage2_receipt)


def load_batch_source(project_dir: Path, batch_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] not in {"ready_for_review", "confirmed"}:
        raise ValueError("当前Word批次尚未生成可审校内容")
    _require_recorded_artifacts(project_dir, batch)
    if batch["status"] == "ready_for_review":
        _require_ai_recheck_passed(project_dir, manifest, batch)
    source_path = _safe_delivery_file(project_dir, batch["source_path"])
    source = read_json(source_path)
    validate_batch_source(source, manifest, batch)
    validate_source_against_confirmed_outline(project_dir, source, batch)
    validate_batch_image_alignment(project_dir, source, batch)
    return manifest, batch, source


def _require_recorded_artifacts(project_dir: Path, batch: dict[str, Any]) -> None:
    source_hash = _require_sha256(batch.get("source_sha256"), "Word源稿摘要", nullable=True)
    export_hash = _require_sha256(batch.get("export_sha256"), "Word导出摘要", nullable=True)
    if not source_hash or not export_hash:
        raise ValueError("Word批次尚未登记源稿和导出文件，不能进入审校或确认")
    source_path = _safe_delivery_file(project_dir, batch["source_path"])
    export_path = _safe_delivery_file(project_dir, batch["export_path"])
    if not source_path.is_file() or not export_path.is_file():
        raise ValueError("Word批次源稿或导出文件不存在")
    if sha256_file(source_path) != source_hash or sha256_file(export_path) != export_hash:
        raise ValueError("Word批次源稿或导出文件已变化，需要重新登记")


def _require_recorded_source(project_dir: Path, batch: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    source_hash = _require_sha256(batch.get("source_sha256"), "Word源稿摘要", nullable=True)
    if not source_hash:
        raise ValueError("Word批次缺少已登记的结构化源稿")
    source_path = _safe_delivery_file(project_dir, batch["source_path"])
    if not source_path.is_file() or sha256_file(source_path) != source_hash:
        raise ValueError("Word批次结构化源稿已变化，需要重新登记")
    source = read_json(source_path)
    validate_batch_source(source, manifest, batch)
    validate_source_against_confirmed_outline(project_dir, source, batch)
    validate_batch_image_alignment(project_dir, source, batch)
    return source


def validate_ai_recheck_submission(project_dir: Path, batch_id: str, report: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check report bindings against the current batch without writing state."""
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    if manifest["status"] != "ai_rechecking" or batch["status"] != "ai_rechecking":
        raise ValueError("当前Word批次不在AI复校状态，不能登记复校结果")
    _require_recorded_artifacts(project_dir, batch)
    source = _require_recorded_source(project_dir, batch, manifest)
    _require_source_page_floor(source, batch, load_page_calibration(project_dir)["ratio"])
    validate_ai_recheck_report(report, manifest, batch, allow_running=False)
    coverage = _ai_recheck_coverage(source)
    summary = report["summary"]
    for key in ("checked_blocks", "checked_paragraphs", "checked_sections"):
        if summary[key] < coverage[key]:
            raise ValueError(f"AI复校报告未覆盖全部{key.replace('checked_', '')}")
    return manifest, batch


def record_ai_recheck(project_dir: Path, batch_id: str, report: dict[str, Any]) -> dict[str, Any]:
    """Record the current AI's completed semantic recheck and advance the gate."""
    manifest, batch = validate_ai_recheck_submission(project_dir, batch_id, report)
    path = _ai_recheck_path(project_dir, batch)
    atomic_write_json(path, report)
    if report["status"] == "passed":
        batch["status"] = "ready_for_review"
        manifest["status"] = "awaiting_batch_review"
    else:
        batch["status"] = "regenerating"
        manifest["status"] = "revising"
    updated = _write_manifest(project_dir, manifest)
    return {"manifest": updated, "report": report, "report_path": str(path)}


def _validate_state_consistency(manifest: dict[str, Any]) -> None:
    """Reject state combinations that would let a host skip a review gate."""
    batches = manifest["word_batches"]
    active_id = manifest["active_batch_id"]
    status = manifest["status"]
    by_id = {batch["id"]: batch for batch in batches}
    active = by_id.get(active_id) if isinstance(active_id, str) else None
    confirmed = [batch for batch in batches if batch["status"] == "confirmed"]
    if status == "preparing":
        if not active or active["status"] != "pending" or confirmed:
            raise ValueError("准备状态必须指向首个待生成Word批次")
    elif status == "generating":
        if not active or active["status"] != "generating":
            raise ValueError("生成状态必须指向正在生成的Word批次")
    elif status == "ai_rechecking":
        if not active or active["status"] != "ai_rechecking":
            raise ValueError("AI复校状态必须指向正在复校的Word批次")
    elif status == "awaiting_batch_review":
        if not active or active["status"] != "ready_for_review":
            raise ValueError("审校状态必须指向待审校Word批次")
    elif status == "revision_pending":
        workbook_pending = manifest["image_plan_workbook"]["status"] == "revision_pending"
        if (not active or active["status"] != "revision_pending") and not workbook_pending:
            raise ValueError("修改待处理状态必须指向待修改Word批次或图片规划")
        if manifest["pending_request_count"] < 1:
            raise ValueError("修改待处理状态必须指向待修改Word批次")
    elif status == "revising":
        workbook_revising = manifest["image_plan_workbook"]["status"] == "regenerating"
        if (not active or active["status"] != "regenerating") and not workbook_revising:
            raise ValueError("修改中状态必须指向重新生成的Word批次")
    elif status == "export_pending":
        workbook_pending = manifest["image_plan_workbook"]["status"] == "export_pending"
        if ((not active or active["status"] != "export_pending") and not workbook_pending) or manifest["pending_request_count"]:
            raise ValueError("待重新导出状态必须指向已修改的Word批次")
    elif status == "awaiting_next_batch":
        if not active or active["status"] != "pending" or not confirmed:
            raise ValueError("下一批等待状态必须保留已确认批次并指向待生成批次")
    elif status in {"all_batches_confirmed", "final_ready", "final_confirmed"}:
        if active is not None or len(confirmed) != len(batches):
            raise ValueError("最终阶段只能在全部Word批次确认后进入")
    if status == "final_confirmed" and not manifest.get("final_confirmation_sha256"):
        raise ValueError("最终确认状态缺少确认摘要")
    if status != "final_confirmed" and manifest.get("final_confirmation_sha256") is not None:
        raise ValueError("非最终确认状态不得保留最终确认摘要")


def load_manifest(project_dir: Path, *, read_only: bool = False) -> dict[str, Any]:
    path = manifest_path(project_dir)
    if not path.exists():
        raise ValueError("尚未初始化生产与审校交付清单")
    manifest = read_json(path)
    # A pre-location manifest remains readable so that an already-open project
    # can be reopened at stage 4 and explicitly select its delivery folder.
    changed = False
    if "delivery_output_dir" not in manifest:
        manifest["delivery_output_dir"] = ""
        changed = True
    if "writing_rules" not in manifest:
        if read_only:
            raise ValueError("交付清单缺少Stage4规则快照，请由协调者先初始化生产与审校工作台")
        # Migrate an older authorized workspace without discarding its source
        # or export history. New batches will carry the snapshot hash.
        manifest["writing_rules"] = snapshot_writing_rules(project_dir, overwrite=True, generation_rule=manifest.get("generation_rule"))
        changed = True
    if "generation_rule" not in manifest:
        manifest["generation_rule"] = rule_profiles.default_selection()
        changed = True
    if "production_control" not in manifest:
        manifest["production_control"] = {"state": "running", "updated_at": utc_now(), "reason": ""}
        changed = True
    if changed and not read_only:
        atomic_write_json(path, manifest)
    validate_manifest(manifest, project_dir)
    return manifest


def initialize_delivery(project_dir: Path) -> tuple[dict[str, Any], bool]:
    """Create an empty-but-authorized manifest, or safely resume one.

    The bool is True only when a new manifest was written. Existing manifests
    are never silently replaced: they must still bind to the current stage-4
    authorization and pass strict validation.
    """
    path = manifest_path(project_dir)
    if path.exists():
        return load_manifest(project_dir), False
    manifest = build_manifest(project_dir)
    validate_manifest(manifest)
    ensure_delivery_dirs(project_dir)
    manifest["writing_rules"] = snapshot_writing_rules(project_dir, manifest["writing_rules"]["source_sha256"], overwrite=True, generation_rule=manifest.get("generation_rule"))
    try:
        # Concurrent companion initializations must all use the first saved profile.
        atomic_write_json(path, manifest, replace=manifest["tender_position"] != "companion")
    except FileExistsError:
        return load_manifest(project_dir), False
    return manifest, True


def _validate_manifest_batch(batch: Any, index: int) -> None:
    if not isinstance(batch, dict):
        raise ValueError("Word批次状态必须是对象")
    expected = {
        "id", "order", "chapter_ids", "chapter_numbers", "chapter_titles", "planned_pages", "output_filename",
        "source_path", "export_path", "status", "source_sha256", "export_sha256", "review_confirmation_sha256",
    }
    optional = {"segments", "image_ids"}
    present_optional = optional.intersection(batch)
    if present_optional and present_optional != optional:
        raise ValueError("Word批次目录分段和图片分配必须同时存在")
    _require_exact_keys(batch, expected | present_optional, "Word批次状态")
    if batch.get("order") != index:
        raise ValueError("Word批次状态顺序必须从1连续编号")
    _require_nonempty_string(batch.get("id"), "Word批次ID")
    filename = _safe_filename(batch.get("output_filename"), ".docx", "Word批次文件名")
    source_path = _require_relative_path(batch.get("source_path"), "Word源稿路径")
    export_path = _require_relative_path(batch.get("export_path"), "Word导出路径")
    if source_path != f"{SOURCE_DIR_NAME}/batch-{index:02d}.json":
        raise ValueError("Word源稿路径与批次不一致")
    if export_path != f"{EXPORTS_DIR_NAME}/{filename}":
        raise ValueError("Word导出路径与文件名不一致")
    if batch.get("status") not in BATCH_STATUSES:
        raise ValueError("Word批次状态不支持")
    _require_sha256(batch.get("source_sha256"), "Word源稿摘要", nullable=True)
    _require_sha256(batch.get("export_sha256"), "Word导出摘要", nullable=True)
    _require_sha256(batch.get("review_confirmation_sha256"), "Word确认摘要", nullable=True)
    for field in ("chapter_ids", "chapter_numbers", "chapter_titles"):
        if not isinstance(batch.get(field), list) or not batch[field]:
            raise ValueError("Word批次缺少章节范围")
    if len(batch["chapter_ids"]) != len(batch["chapter_numbers"]) or len(batch["chapter_ids"]) != len(batch["chapter_titles"]):
        raise ValueError("Word批次章节范围长度不一致")
    if isinstance(batch.get("planned_pages"), bool) or not isinstance(batch.get("planned_pages"), int) or batch["planned_pages"] < 0:
        raise ValueError("Word批次计划页数无效")
    if present_optional:
        if not isinstance(batch["segments"], list) or not batch["segments"]:
            raise ValueError("Word批次至少需要一个目录分段")
        if not isinstance(batch["image_ids"], list) or any(not isinstance(item, str) or not item.strip() for item in batch["image_ids"]) or len(batch["image_ids"]) != len(set(batch["image_ids"])):
            raise ValueError("Word批次图片分配无效")


def validate_manifest(manifest: dict[str, Any], project_dir: Path | None = None) -> None:
    expected = {
        "schema_version", "kind", "project_id", "stage4_confirmation_sha256", "stage4_source_sha256",
        "created_at", "updated_at", "status", "active_batch_id", "word_batch_count", "delivery_output_dir", "word_batches",
        "image_plan_workbook", "final_confirmation_sha256", "pending_request_count", "last_event_id",
    }
    optional = {"writing_rules", "generation_rule", "production_control", "tender_position", "companion_profile"}
    missing = expected - set(manifest)
    extra = set(manifest) - expected - optional
    if missing or extra:
        details = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if extra:
            details.append("unsupported " + ", ".join(sorted(extra)))
        raise ValueError("交付清单 fields are invalid: " + "; ".join(details))
    if manifest.get("schema_version") != SCHEMA_VERSION or manifest.get("kind") != "bid_delivery_manifest":
        raise ValueError("交付清单版本不支持")
    if manifest.get("tender_position", "main") not in ("main", "companion"):
        raise ValueError("交付清单投标定位无效")
    if "companion_profile" in manifest:
        profile = manifest["companion_profile"]
        if not isinstance(profile, dict):
            raise ValueError("陪标配置必须是对象")
        _require_exact_keys(profile, {"heading_depth_mode", "chapter_max_heading_levels", "image_placement_mode"}, "陪标配置")
        if profile["heading_depth_mode"] != "content-weighted-random-3-to-6" or profile["image_placement_mode"] != "companion-random":
            raise ValueError("陪标配置的标题层级或插图模式不支持")
        caps = profile["chapter_max_heading_levels"]
        if not isinstance(caps, dict) or not caps:
            raise ValueError("陪标配置缺少各章标题层级上限")
        for chapter_id, cap in caps.items():
            _require_nonempty_string(chapter_id, "陪标配置章节ID")
            if not isinstance(cap, int) or not 3 <= cap <= 6:
                raise ValueError(f"陪标配置章节{chapter_id}的标题层级上限必须为3至6")
    _require_nonempty_string(manifest.get("project_id"), "项目ID")
    _require_sha256(manifest.get("stage4_confirmation_sha256"), "最终授权摘要")
    _require_sha256(manifest.get("stage4_source_sha256"), "最终授权来源摘要")
    if "generation_rule" in manifest:
        rule_profiles.validate_selection(manifest["generation_rule"])
    if "writing_rules" in manifest:
        _validate_writing_rules_metadata(project_dir, manifest["writing_rules"])
    if "production_control" in manifest:
        control = manifest["production_control"]
        _require_exact_keys(control, {"state", "updated_at", "reason"}, "生产中断状态")
        if control.get("state") not in {"running", "paused"}:
            raise ValueError("生产中断状态无效")
        _require_nonempty_string(control.get("updated_at"), "生产中断状态更新时间")
        if not isinstance(control.get("reason"), str) or len(control["reason"]) > 500:
            raise ValueError("生产中断说明无效")
    _require_sha256(manifest.get("final_confirmation_sha256"), "最终交付确认摘要", nullable=True)
    _require_nonempty_string(manifest.get("created_at"), "创建时间")
    _require_nonempty_string(manifest.get("updated_at"), "更新时间")
    if manifest.get("status") not in PROJECT_STATUSES:
        raise ValueError("交付项目状态不支持")
    count = manifest.get("word_batch_count")
    batches = manifest.get("word_batches")
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 5:
        raise ValueError("Word批次数必须是1至5之间的整数")
    output_dir = manifest.get("delivery_output_dir")
    if not isinstance(output_dir, str):
        raise ValueError("交付物保存位置无效")
    if not isinstance(batches, list) or len(batches) != count:
        raise ValueError("Word批次与授权数量不一致")
    seen_ids: set[str] = set()
    for index, batch in enumerate(batches, 1):
        _validate_manifest_batch(batch, index)
        if batch["id"] in seen_ids:
            raise ValueError("Word批次ID重复")
        seen_ids.add(batch["id"])
    active = manifest.get("active_batch_id")
    if active is not None and active not in seen_ids:
        raise ValueError("当前Word批次不存在")
    if manifest["status"] in {"all_batches_confirmed", "final_ready", "final_confirmed"} and active is not None:
        raise ValueError("全部批次完成后不得保留当前Word批次")
    workbook = manifest.get("image_plan_workbook")
    if not isinstance(workbook, dict):
        raise ValueError("图片规划Excel状态无效")
    _require_exact_keys(workbook, {"filename", "source_path", "export_path", "status", "source_sha256", "export_sha256"}, "图片规划Excel状态")
    filename = _safe_filename(workbook.get("filename"), ".xlsx", "图片规划Excel文件名")
    if _require_relative_path(workbook.get("source_path"), "图片规划源稿路径") != f"{SOURCE_DIR_NAME}/image-plan.json":
        raise ValueError("图片规划源稿路径无效")
    if _require_relative_path(workbook.get("export_path"), "图片规划导出路径") != f"{EXPORTS_DIR_NAME}/{filename}":
        raise ValueError("图片规划导出路径无效")
    if workbook.get("status") not in WORKBOOK_STATUSES:
        raise ValueError("图片规划Excel状态不支持")
    _require_sha256(workbook.get("source_sha256"), "图片规划源稿摘要", nullable=True)
    _require_sha256(workbook.get("export_sha256"), "图片规划导出摘要", nullable=True)
    if isinstance(manifest.get("pending_request_count"), bool) or not isinstance(manifest.get("pending_request_count"), int) or manifest["pending_request_count"] < 0:
        raise ValueError("待处理修改数量无效")
    if isinstance(manifest.get("last_event_id"), bool) or not isinstance(manifest.get("last_event_id"), int) or manifest["last_event_id"] < 0:
        raise ValueError("事件序号无效")
    _validate_state_consistency(manifest)
    if project_dir is not None:
        recommendation, receipt, _chapters = _load_stage4_authorization(project_dir)
        if manifest["project_id"] != receipt.get("project_id"):
            raise ValueError("交付清单项目与最终授权不一致")
        if manifest["stage4_confirmation_sha256"] != receipt.get("confirmation_sha256"):
            raise ValueError("最终授权已经变化，当前交付清单不能继续使用")
        if manifest["stage4_source_sha256"] != sha256_data(recommendation):
            raise ValueError("最终交付建议已经变化，当前交付清单不能继续使用")
        for batch in batches:
            if batch["status"] in {"ready_for_review", "revision_pending", "confirmed", "ai_rechecking"}:
                _require_recorded_artifacts(project_dir, batch)
            if batch["status"] == "ai_rechecking":
                report = _load_ai_recheck(project_dir, manifest, batch, allow_running=True)
                if report.get("status") != "running":
                    raise ValueError("AI复校状态必须对应运行中的复校报告")
            if batch["status"] == "confirmed":
                _require_batch_confirmation(project_dir, manifest, batch)
            elif batch["status"] == "export_pending":
                _require_recorded_source(project_dir, batch, manifest)
        if workbook["status"] == "confirmed":
            _require_image_plan_confirmation(project_dir, manifest)
        if manifest["status"] == "final_confirmed":
            _require_final_confirmation(project_dir, manifest)


def _write_manifest(project_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    manifest["updated_at"] = utc_now()
    validate_manifest(manifest, project_dir)
    atomic_write_json(manifest_path(project_dir), manifest)
    return manifest


def _persist_event_and_manifest(project_dir: Path, manifest: dict[str, Any], event_type: str, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    updated, event = _event_payload(manifest, event_type, payload)
    validate_manifest(updated, project_dir)
    event_path = event_dir(project_dir) / f"event-{event['event_id']:06d}.json"
    if event_path.exists():
        raise ValueError("交付事件序号冲突")
    atomic_write_json(event_path, event)
    try:
        atomic_write_json(manifest_path(project_dir), updated)
    except OSError:
        # A failed manifest replacement must leave the event number reusable.
        event_path.unlink(missing_ok=True)
        raise
    return updated, event

__all__ = [
    "SCRIPT_ROOT",
    "_require_table_rows",
    "_source_chapter_map",
    "source_structure_metrics",
    "validate_source_against_confirmed_outline",
    "validate_batch_source",
    "page_bounds",
    "estimate_source_pages",
    "_require_source_page_floor",
    "validate_batch_image_alignment",
    "load_batch_source_for_export",
    "_stage3_image_plan",
    "build_image_plan_source",
    "validate_image_plan_source",
    "load_batch_source",
    "_require_recorded_artifacts",
    "_require_recorded_source",
    "validate_ai_recheck_submission",
    "record_ai_recheck",
    "_validate_state_consistency",
    "load_manifest",
    "initialize_delivery",
    "_validate_manifest_batch",
    "validate_manifest",
    "_write_manifest",
    "_persist_event_and_manifest",
]
