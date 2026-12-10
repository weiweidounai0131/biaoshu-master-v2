"""Schema and business-rule validators for Stage 1-4 confirmation payloads."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

SCRIPTS_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

import rule_profiles
from bid_confirm_ui import stage4_batches
from bid_confirm_ui.constants import *  # noqa: F401,F403


def validate_intake(source: dict[str, Any]) -> None:
    required = {"schema_version", "stage", "project_id", "background"}
    missing = sorted(required - source.keys())
    if missing:
        raise ValueError("missing intake fields: " + ", ".join(missing))
    if source.get("schema_version") not in {1, 2} or source.get("stage") != "intake":
        raise ValueError("unsupported intake schema")
    if not isinstance(source.get("background"), str):
        raise ValueError("intake background has invalid type")
    if source.get("schema_version") == 1:
        if not isinstance(source.get("source_paths"), list):
            raise ValueError("legacy intake source_paths has invalid type")
    elif not isinstance(source.get("background_paths"), list) or not isinstance(source.get("reference_paths"), list):
        raise ValueError("intake background_paths and reference_paths have invalid types")
    validate_material_separation(intake_materials(source))
    if "tender_position" in source:
        normalize_tender_position(source.get("tender_position"))


def validate_intake_prefill_ready(source: dict[str, Any]) -> None:
    """Require the AI to finish prefill before any browser window is opened."""
    validate_intake(source)
    if source.get("prefill_ready") is not True:
        raise ValueError("入口预填尚未完成；请先运行 prepare_intake.py 写入项目背景和资料路径，再启动确认台")


def tender_position_from_stage1_receipt(receipt: dict[str, Any]) -> str:
    data = receipt.get("data") if isinstance(receipt.get("data"), dict) else {}
    return normalize_tender_position(receipt.get("tender_position") or data.get("tender_position"))


def validate_stage1(source: dict[str, Any]) -> None:
    required = {"schema_version", "stage", "project_id", "project", "scoring", "formatting", "boundaries"}
    missing = sorted(required - source.keys())
    if missing:
        raise ValueError("missing fields: " + ", ".join(missing))
    if source.get("schema_version") != 1 or source.get("stage") != "stage1":
        raise ValueError("unsupported stage1 schema")
    for key in ("project", "scoring", "formatting", "boundaries"):
        if not isinstance(source.get(key), dict):
            raise ValueError(f"{key} must be an object")
    if source.get("generation_status") not in {None, "generating", "complete"}:
        raise ValueError("stage1 generation_status is invalid")
    if "tender_position" in source:
        normalize_tender_position(source.get("tender_position"))


def _quote_matches_source(source_text: str, quote_text: str) -> bool:
    """Allow direct substring match or whitespace/newline-normalized match."""
    cleaned = quote_text.strip()
    if len(cleaned) < 2:
        return False
    if quote_text in source_text or cleaned in source_text:
        return True
    collapse = lambda value: re.sub(r"[\s\u3000]+", " ", value).strip()
    compact = lambda value: re.sub(r"[\s\u3000]+", "", value)
    if len(compact(cleaned)) < 2:
        return False
    return collapse(cleaned) in collapse(source_text) or compact(cleaned) in compact(source_text)


def validate_scoring_extraction(extraction: Any, require_review: bool = True) -> None:
    """Validate the user-reviewed, source-backed score-point table from Stage 1."""
    if not isinstance(extraction, dict):
        raise ValueError("评分表尚未逐项分析，请先完成必需二级标题核对")
    if extraction.get("schema_version") != 1:
        raise ValueError("Stage1标题提取结构版本不受支持，请重新生成核对结果")
    status = extraction.get("status")
    criteria = extraction.get("criteria")
    if not isinstance(criteria, list):
        raise ValueError("评分标准必须逐项列出")
    try:
        source_count = int(extraction.get("source_criterion_count", -1))
    except (TypeError, ValueError):
        raise ValueError("评分表识别到的标准数量无效")
    if source_count != len(criteria):
        raise ValueError(f"评分表识别到 {source_count} 条标准，但表中列出 {len(criteria)} 条，请补齐后再确认")
    if require_review and extraction.get("reviewed") is not True:
        raise ValueError("请先勾选已核对评分因素、原文和必需二级标题数量与顺序")

    if status == "no_rubric":
        if criteria or source_count != 0:
            raise ValueError("标记为无评分表时，评分标准列表必须为空")
        if not str(extraction.get("no_rubric_reason", "")).strip():
            raise ValueError("请说明为什么本项目没有需要提取的评分表")
        return
    if status != "ready":
        raise ValueError("评分表提取尚未完成，请让AI完整读取评分表后刷新页面")
    if not criteria:
        raise ValueError("评分表提取结果为空，请检查评分文件是否已读取")

    criterion_ids: set[str] = set()
    factor_labels: dict[str, str] = {}
    point_ids: set[str] = set()
    for criterion_index, criterion in enumerate(criteria, 1):
        if not isinstance(criterion, dict):
            raise ValueError(f"第 {criterion_index} 条评分标准格式无效")
        criterion_id = str(criterion.get("criterion_id", "")).strip()
        factor_id = str(criterion.get("factor_id", "")).strip()
        factor = str(criterion.get("factor", "")).strip()
        requirement_text = str(criterion.get("requirement_text", ""))
        scoring_rule = str(criterion.get("scoring_rule", ""))
        if not criterion_id or criterion_id in criterion_ids:
            raise ValueError("评分标准编号必须填写且不能重复")
        criterion_ids.add(criterion_id)
        if not factor_id or not factor:
            raise ValueError(f"第 {criterion_index} 条评分标准缺少评分因素")
        previous_factor = factor_labels.setdefault(factor_id, factor)
        if previous_factor != factor:
            raise ValueError(f"评分因素“{previous_factor}”的名称不一致")
        if not requirement_text.strip() and not scoring_rule.strip():
            raise ValueError(f"第 {criterion_index} 条评分标准原文为空")
        if not isinstance(criterion.get("in_scope"), bool):
            raise ValueError(f"第 {criterion_index} 条评分标准的纳入范围状态无效")
        if not criterion["in_scope"]:
            if not str(criterion.get("exclusion_reason", "")).strip():
                raise ValueError(f"第 {criterion_index} 条评分标准未纳入框架，请填写原因")
            continue
        points = criterion.get("points")
        if not isinstance(points, list) or not points:
            raise ValueError(f"第 {criterion_index} 条评分标准没有提取出必需二级标题")
        for point_index, point in enumerate(points, 1):
            if not isinstance(point, dict):
                raise ValueError(f"第 {criterion_index} 条的第 {point_index} 个评分点格式无效")
            point_id = str(point.get("point_id", "")).strip()
            title = str(point.get("title", "")).strip()
            if not point_id or point_id in point_ids:
                raise ValueError("评分点编号必须填写且不能重复")
            point_ids.add(point_id)
            if not title:
                raise ValueError(f"第 {criterion_index} 条的第 {point_index} 个二级标题不能为空")
            if point.get("order") != point_index:
                raise ValueError(f"“{title}”的评分点顺序编号无效")
            quotes = point.get("source_quotes")
            if not isinstance(quotes, list) or not quotes:
                raise ValueError(f"“{title}”缺少对应的评分表原文标记")
            for quote in quotes:
                if not isinstance(quote, dict):
                    raise ValueError(f"“{title}”的原文标记格式无效")
                field = quote.get("field")
                text = str(quote.get("text", ""))
                source_text = factor if field == "factor" else requirement_text if field == "requirement_text" else scoring_rule if field == "scoring_rule" else None
                if source_text is None or not _quote_matches_source(source_text, text):
                    raise ValueError(f"“{title}”的原文标记未能在对应评分标准中找到，请修正后再确认")


def validate_scorepoint_outline(chapters: Any, extraction: Any) -> None:
    """Require confirmed scoring points to be exact, ordered level-2 headings."""
    if not isinstance(extraction, dict):
        return  # Existing projects confirmed before this feature remain readable.
    validate_scoring_extraction(extraction)
    if extraction.get("status") == "no_rubric":
        return

    factor_names: dict[str, str] = {}
    expected_by_factor: dict[str, list[dict[str, str]]] = {}
    for criterion in extraction["criteria"]:
        if not criterion["in_scope"]:
            continue
        factor_id = str(criterion["factor_id"])
        factor_names[factor_id] = str(criterion["factor"])
        expected_by_factor.setdefault(factor_id, []).extend(
            {"point_id": str(point["point_id"]), "title": str(point["title"])}
            for point in criterion["points"]
        )

    if not expected_by_factor:
        return
    if not isinstance(chapters, list):
        raise ValueError("标书框架缺少已确认的评分因素章节")

    chapter_by_factor: dict[str, tuple[int, dict[str, Any]]] = {}
    point_locations: dict[str, tuple[str, int, dict[str, Any]]] = {}
    for chapter_index, chapter in enumerate(chapters):
        if not isinstance(chapter, dict):
            continue
        factor_id = str(chapter.get("score_factor_id", "")).strip()
        children = chapter.get("children", [])
        if not isinstance(children, list):
            children = []
        if factor_id:
            if factor_id not in expected_by_factor:
                raise ValueError("框架引用了未纳入本次范围的评分因素")
            if factor_id in chapter_by_factor:
                raise ValueError(f"评分因素“{factor_names[factor_id]}”被拆到了多个一级章节")
            if str(chapter.get("title", "")).strip() != factor_names[factor_id]:
                raise ValueError(f"一级章节标题必须与评分因素一致：“{factor_names[factor_id]}”")
            chapter_by_factor[factor_id] = (chapter_index, chapter)

        non_score_seen = False
        for child_index, child in enumerate(children):
            point_id = str(child.get("score_point_id", "")).strip() if isinstance(child, dict) else ""
            if point_id:
                if not factor_id:
                    raise ValueError("评分点二级标题必须放在对应的评分因素一级章节下")
                if non_score_seen:
                    raise ValueError("评分点二级标题必须排在该评分因素章节的其他内容之前")
                if point_id in point_locations:
                    raise ValueError("同一个评分点不能重复放入框架")
                point_locations[point_id] = (factor_id, child_index, child)
            else:
                non_score_seen = True

    def validate_score_marker_levels(nodes: Any, expected_level: int) -> None:
        if not isinstance(nodes, list):
            return
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if node.get("score_factor_id") and expected_level != 1:
                raise ValueError("评分因素标识只能放在一级章节")
            if node.get("score_point_id") and expected_level != 2:
                raise ValueError("评分点标识只能放在二级标题")
            validate_score_marker_levels(node.get("children", []), expected_level + 1)

    validate_score_marker_levels(chapters, 1)

    factor_positions = [chapter_by_factor[factor_id][0] for factor_id in expected_by_factor if factor_id in chapter_by_factor]
    if factor_positions != sorted(factor_positions):
        raise ValueError("评分因素一级章节的顺序必须与已确认的评分表顺序一致")

    expected_point_ids: set[str] = set()
    for factor_id, expected_points in expected_by_factor.items():
        mapped = chapter_by_factor.get(factor_id)
        if not mapped:
            raise ValueError(f"框架缺少评分因素一级章节：“{factor_names[factor_id]}”")
        children = mapped[1].get("children", [])
        if len(children) < len(expected_points):
            raise ValueError(f"“{factor_names[factor_id]}”下缺少已确认的评分点二级标题")
        for child_index, point in enumerate(expected_points):
            child = children[child_index]
            point_id = str(point["point_id"])
            expected_point_ids.add(point_id)
            if not isinstance(child, dict) or str(child.get("score_point_id", "")).strip() != point_id:
                raise ValueError(f"“{factor_names[factor_id]}”的评分点顺序或二级标题位置不正确")
            if int(child.get("level", 0)) != 2:
                raise ValueError(f"“{point['title']}”必须作为二级标题")
            if str(child.get("title", "")).strip() != point["title"]:
                raise ValueError(f"评分点二级标题必须与已确认的提取标题一致：“{point['title']}”")

    if set(point_locations) != expected_point_ids:
        raise ValueError("框架中的评分点与已确认清单不一致，可能有遗漏或重复")


def validate_stage2(source: dict[str, Any], stage1_receipt: dict[str, Any]) -> None:
    required = {"schema_version", "stage", "project_id", "stage1_confirmation_sha256", "target_pages", "chapters"}
    missing = sorted(required - source.keys())
    if missing:
        raise ValueError("missing fields: " + ", ".join(missing))
    if source.get("schema_version") != 1 or source.get("stage") != "stage2":
        raise ValueError("unsupported stage2 schema")
    if source.get("project_id") != stage1_receipt.get("project_id"):
        raise ValueError("stage2 project does not match stage1")
    if source.get("stage1_confirmation_sha256") != stage1_receipt.get("confirmation_sha256"):
        raise ValueError("stage2 recommendation is stale because stage1 changed")
    try:
        confirmed_target = int(stage1_receipt.get("data", {}).get("formatting", {}).get("target_pages", 0))
        source_target = int(source.get("target_pages", 0))
    except (TypeError, ValueError):
        raise ValueError("stage2 target pages are invalid")
    if source_target != confirmed_target:
        raise ValueError("stage2 target pages do not match the confirmed project settings")
    if not isinstance(source.get("chapters"), list) or not source["chapters"]:
        raise ValueError("stage2 chapters must be a non-empty array")
    if source.get("generation_status") not in {None, "generating", "complete"}:
        raise ValueError("stage2 generation_status is invalid")
    if "tender_position" in source and normalize_tender_position(source.get("tender_position")) != tender_position_from_stage1_receipt(stage1_receipt):
        raise ValueError("stage2 tender position does not match stage1")
    extraction = stage1_receipt.get("data", {}).get("scoring_extraction")
    if extraction is not None and source.get("generation_status") != "generating":
        validate_scorepoint_outline(source["chapters"], extraction)


def validate_outline(chapters: Any, target_pages: int, coverage: Any = None, tender_position: str = "main") -> int:
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("at least one chapter is required")
    seen_ids: set[str] = set()

    def walk(nodes: Any, expected_level: int) -> None:
        if not isinstance(nodes, list):
            raise ValueError("children must be an array")
        for order, node in enumerate(nodes, 1):
            if not isinstance(node, dict):
                raise ValueError("outline node must be an object")
            node_id = str(node.get("id", "")).strip()
            title = str(node.get("title", "")).strip()
            if not node_id or node_id in seen_ids:
                raise ValueError("outline node IDs must be unique")
            if not title:
                raise ValueError("outline titles cannot be blank")
            if int(node.get("level", 0)) != expected_level:
                raise ValueError("outline level is invalid")
            if int(node.get("order", 0)) != order:
                raise ValueError("sibling order is invalid")
            seen_ids.add(node_id)
            children = node.get("children", [])
            if expected_level >= 3 and children:
                raise ValueError("the confirmation UI supports headings through level 3")
            walk(children, expected_level + 1)

    walk(chapters, 1)
    total = 0
    for chapter in chapters:
        try:
            pages = int(chapter.get("pages", 0))
        except (TypeError, ValueError):
            raise ValueError("chapter pages must be integers")
        if pages < 0:
            raise ValueError("chapter pages cannot be negative")
        total += pages
    if total < target_pages:
        raise ValueError(f"planned pages {total} are below the confirmed target {target_pages}")
    # Aggregate coverage is optional; the point-by-point mapping is enforced
    # separately by validate_scorepoint_outline when Stage 1 has a rubric.
    return total


def validate_image_plan(data: Any, stage2_receipt: dict[str, Any]) -> None:
    if not isinstance(data, dict):
        raise ValueError("stage3 data must be an object")
    required_top = {"visual_direction", "chapter_settings", "images", "cleanup_actions"}
    missing_top = sorted(required_top - data.keys())
    if missing_top:
        raise ValueError("missing image-plan fields: " + ", ".join(missing_top))
    visual_direction = data.get("visual_direction")
    if not isinstance(visual_direction, dict) or not visual_direction:
        raise ValueError("visual_direction must be a non-empty object")
    for field in ("palette", "style", "background", "density"):
        if not visual_direction_text(visual_direction, field):
            raise ValueError(f"visual_direction.{field} must contain an AI suggestion")
    if not visual_direction_avoid(visual_direction):
        raise ValueError("visual_direction.avoid must contain at least one visual restriction")
    chapter_settings = data.get("chapter_settings")
    cleanup_actions = data.get("cleanup_actions")
    if not isinstance(chapter_settings, list):
        raise ValueError("chapter_settings must be an array")
    if not isinstance(cleanup_actions, list):
        raise ValueError("cleanup_actions must be an array")
    images = data.get("images")
    if not isinstance(images, list) or not images:
        raise ValueError("at least one planned image is required")
    stage2_data = stage2_receipt.get("data")
    chapters = stage2_data.get("chapters") if isinstance(stage2_data, dict) else None
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("confirmed stage2 chapters are unavailable")
    chapter_map: dict[str, tuple[str, str]] = {}
    outline_map: dict[str, tuple[str, str, str]] = {}

    def collect_outline(nodes: Any, prefix: str = "", root_chapter_id: str = "") -> None:
        if not isinstance(nodes, list):
            raise ValueError("confirmed stage2 outline children are invalid")
        for index, node in enumerate(nodes, 1):
            if not isinstance(node, dict):
                raise ValueError("confirmed stage2 outline node is invalid")
            node_id = str(node.get("id", "")).strip()
            number = str(node.get("number", f"{prefix}.{index}" if prefix else index)).strip()
            title = str(node.get("title", "")).strip()
            if not node_id or not number or not title:
                raise ValueError("confirmed stage2 outline node is incomplete")
            root_id = root_chapter_id or node_id
            outline_map[node_id] = (number, title, root_id)
            collect_outline(node.get("children", []), number, root_id)

    collect_outline(chapters)
    for index, chapter in enumerate(chapters, 1):
        if not isinstance(chapter, dict):
            raise ValueError("confirmed stage2 chapter is invalid")
        chapter_id = str(chapter.get("id", "")).strip()
        if not chapter_id:
            raise ValueError("confirmed stage2 chapter ID is missing")
        chapter_number = str(chapter.get("number", index)).strip() or str(index)
        chapter_title = str(chapter.get("title", "")).strip()
        chapter_map[chapter_id] = (chapter_number, chapter_title)

    seen_settings: set[str] = set()
    for setting in chapter_settings:
        if not isinstance(setting, dict):
            raise ValueError("chapter setting must be an object")
        required_setting = {"chapter_id", "chapter_number", "chapter_title", "overview_policy", "overview_reason"}
        missing_setting = sorted(required_setting - setting.keys())
        if missing_setting:
            raise ValueError("missing chapter-setting fields: " + ", ".join(missing_setting))
        if set(setting) != required_setting:
            raise ValueError("chapter setting contains unsupported fields")
        chapter_id = str(setting.get("chapter_id", "")).strip()
        if not chapter_id or chapter_id not in chapter_map:
            raise ValueError("chapter setting references an unknown chapter")
        if chapter_id in seen_settings:
            raise ValueError("chapter settings must be unique per chapter")
        expected = chapter_map[chapter_id]
        if str(setting.get("chapter_number", "")).strip() != expected[0] or str(setting.get("chapter_title", "")).strip() != expected[1]:
            raise ValueError("chapter setting number or title is stale")
        if setting.get("overview_policy") not in {"required", "exempt"}:
            raise ValueError("chapter setting overview_policy must be required or exempt")
        reason = setting.get("overview_reason")
        if not isinstance(reason, str):
            raise ValueError("chapter setting overview_reason must be a string")
        if setting.get("overview_policy") == "exempt" and not reason.strip():
            raise ValueError("exempt chapter setting requires overview_reason")
        seen_settings.add(chapter_id)
    if seen_settings != set(chapter_map):
        raise ValueError("chapter_settings must contain exactly one item for every stage2 chapter")

    seen_actions: set[str] = set()
    for action in cleanup_actions:
        if not isinstance(action, dict):
            raise ValueError("cleanup action must be an object")
        action_fields = {"id", "action", "target", "reason"}
        if set(action) != action_fields:
            raise ValueError("cleanup action contains unsupported fields")
        for field in action_fields:
            value = action.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"cleanup action {field} must be a non-empty string")
        action_id = action["id"].strip()
        if action_id in seen_actions:
            raise ValueError("cleanup action IDs must be unique")
        seen_actions.add(action_id)

    seen_ids: set[str] = set()
    seen_figures: set[str] = set()
    orders_by_chapter: dict[str, set[int]] = {}
    text_fields = (
        "id", "figure_no", "chapter_id", "chapter_number", "chapter_title",
        "name", "type", "purpose", "composition", "orientation", "origin",
    )
    for image in images:
        if not isinstance(image, dict):
            raise ValueError("planned image must be an object")
        image_fields = {
            "id", "figure_no", "order", "chapter_id", "chapter_number", "chapter_title",
            "position", "name", "type", "purpose", "core_nodes", "composition",
            "orientation", "is_chapter_overview", "origin",
        }
        allowed_image_fields = image_fields | {"ai_prompt"}
        if set(image) != image_fields and set(image) != allowed_image_fields:
            raise ValueError("planned image contains unsupported fields")
        if "ai_prompt" in image and (not isinstance(image["ai_prompt"], str) or not image["ai_prompt"].strip()):
            raise ValueError("planned image ai_prompt must be a non-empty string")
        values: dict[str, str] = {}
        for field in text_fields:
            value = image.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"planned image {field} must be a non-empty string")
            values[field] = value.strip()
        if values["id"] in seen_ids:
            raise ValueError("planned image IDs must be unique")
        if values["figure_no"] in seen_figures:
            raise ValueError("planned figure numbers must be unique")
        order = image.get("order")
        if isinstance(order, bool) or not isinstance(order, int) or order < 1:
            raise ValueError("planned image order must be a positive integer")
        chapter_orders = orders_by_chapter.setdefault(values["chapter_id"], set())
        if order in chapter_orders:
            raise ValueError("planned image orders must be unique within each chapter")
        seen_ids.add(values["id"])
        seen_figures.add(values["figure_no"])
        chapter_orders.add(order)
        expected = chapter_map.get(values["chapter_id"])
        if not expected:
            raise ValueError(f"planned image references unknown chapter: {values['chapter_id']}")
        if values["chapter_number"] != expected[0] or values["chapter_title"] != expected[1]:
            raise ValueError("planned image chapter number or title is stale")
        if values["figure_no"] != f"图{values['chapter_number']}-{order}":
            raise ValueError("planned figure number must match its chapter number and order")
        if values["type"] not in IMAGE_TYPES:
            raise ValueError("planned image type is unsupported")
        if not isinstance(image.get("is_chapter_overview"), bool):
            raise ValueError("planned image is_chapter_overview must be a boolean")
        position = image.get("position")
        if not isinstance(position, dict):
            raise ValueError("planned image position must be an object")
        position_fields = {"outline_node_id", "outline_number", "outline_title", "placement_note"}
        if set(position) != position_fields:
            raise ValueError("planned image position contains unsupported fields")
        position_values: dict[str, str] = {}
        for field in position_fields:
            value = position.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"planned image position.{field} must be a non-empty string")
            position_values[field] = value.strip()
        outline = outline_map.get(position_values["outline_node_id"])
        if not outline:
            raise ValueError("planned image position references an unknown outline node")
        if position_values["outline_number"] != outline[0] or position_values["outline_title"] != outline[1]:
            raise ValueError("planned image outline number or title is stale")
        if outline[2] != values["chapter_id"]:
            raise ValueError("planned image position must belong to its chapter")
        core_nodes = image.get("core_nodes")
        if not isinstance(core_nodes, list) or not core_nodes:
            raise ValueError("planned image core_nodes must be a non-empty array")
        if any(not isinstance(node, str) or not node.strip() for node in core_nodes):
            raise ValueError("planned image core_nodes must contain non-empty strings")
    for chapter_id, orders in orders_by_chapter.items():
        if orders != set(range(1, len(orders) + 1)):
            raise ValueError(f"planned image orders must be continuous within chapter {chapter_id}")


def stage3_plan_warnings(data: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    overview_chapters = {
        str(image.get("chapter_id", "")).strip()
        for image in data.get("images", [])
        if isinstance(image, dict) and image.get("is_chapter_overview") is True
    }
    for setting in data.get("chapter_settings", []):
        if not isinstance(setting, dict) or setting.get("overview_policy") != "required":
            continue
        chapter_id = str(setting.get("chapter_id", "")).strip()
        if chapter_id not in overview_chapters:
            number = str(setting.get("chapter_number", "")).strip()
            title = str(setting.get("chapter_title", "")).strip()
            warnings.append(f"第{number}章 {title} 设为建议总览图，但当前图片清单中已无总览图")
    return warnings


def validate_stage3(source: dict[str, Any], stage2_receipt: dict[str, Any]) -> None:
    required = {
        "schema_version", "stage", "project_id", "stage2_confirmation_sha256",
        "visual_direction", "chapter_settings", "images", "cleanup_actions",
    }
    missing = sorted(required - source.keys())
    if missing:
        raise ValueError("missing stage3 fields: " + ", ".join(missing))
    if source.get("schema_version") != 1 or source.get("stage") != "stage3":
        raise ValueError("unsupported stage3 schema")
    if source.get("project_id") != stage2_receipt.get("project_id"):
        raise ValueError("stage3 project does not match stage2")
    if source.get("stage2_confirmation_sha256") != stage2_receipt.get("confirmation_sha256"):
        raise ValueError("stage3 recommendation is stale because stage2 changed")
    if source.get("generation_status") not in {None, "generating", "complete"}:
        raise ValueError("stage3 generation_status is invalid")
    validate_image_plan(source, stage2_receipt)


def validate_subagent_execution(data: dict[str, Any], capabilities: Any) -> None:
    execution = data.get("subagent_execution")
    if execution is None:
        return
    if not isinstance(execution, dict) or set(execution) != {"mode", "instructions", "max_parallel"}:
        raise ValueError("子代理安排字段无效")
    mode = execution.get("mode")
    instructions = execution.get("instructions")
    max_parallel = execution.get("max_parallel")
    if mode not in {"ai_arranged", "user_arranged", "single_agent"}:
        raise ValueError("子代理安排方式无效")
    if not isinstance(instructions, str) or len(instructions) > 4000:
        raise ValueError("子代理分工说明必须是4000字以内的文本")
    if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or not 1 <= max_parallel <= 5:
        raise ValueError("子代理并发数无效")
    if mode == "single_agent":
        if instructions.strip() or max_parallel != 1:
            raise ValueError("单AI生产方式不能包含子代理安排")
        return
    if not isinstance(capabilities, dict) or capabilities.get("subagents_available") is not True:
        raise ValueError("当前宿主没有登记可用的子代理能力")
    capacity = capabilities.get("max_parallel")
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 2:
        raise ValueError("当前宿主没有有效的子代理并发上限")
    if max_parallel > capacity:
        raise ValueError("子代理并发数超过当前宿主能力上限")
    if mode == "user_arranged" and not instructions.strip():
        raise ValueError("请填写希望使用的子代理和分工")
    if mode == "ai_arranged" and instructions.strip():
        raise ValueError("AI安排子代理时不应包含用户分工文本")


def validate_delivery_plan(data: Any, chapters: list[dict[str, Any]], image_count: int, images: list[dict[str, Any]] | None = None, subagent_capabilities: Any = None) -> None:
    if not isinstance(data, dict):
        raise ValueError("stage4 data must be an object")
    required = {"word_batch_count", "word_batches", "image_plan_workbook", "skill_boundary", "additional_notes"}
    allowed = required | {"delivery_output_dir", "generation_rule", "subagent_execution"}
    if not required.issubset(data) or not set(data).issubset(allowed):
        raise ValueError("stage4 data fields are incomplete or unsupported")
    batch_count = data.get("word_batch_count")
    if isinstance(batch_count, bool) or not isinstance(batch_count, int) or not 1 <= batch_count <= 5:
        raise ValueError("Word生成批次必须是1至5之间的整数")
    batches = data.get("word_batches")
    if not isinstance(batches, list) or len(batches) != batch_count:
        raise ValueError("Word批次明细数量必须与选择的生成批次一致")
    chapter_map = {str(chapter.get("id", "")).strip(): chapter for chapter in chapters}
    expected_ids = [str(chapter.get("id", "")).strip() for chapter in chapters]
    if any(not chapter_id for chapter_id in expected_ids):
        raise ValueError("标书框架包含无效章节ID")
    seen_files: set[str] = set()
    fields_legacy = {"id", "order", "chapter_ids", "chapter_numbers", "chapter_titles", "planned_pages", "output_filename"}
    fields_segmented = fields_legacy | {"segments", "image_ids"}
    batch_shapes = {frozenset(batch) for batch in batches if isinstance(batch, dict)}
    if len(batch_shapes) != 1:
        raise ValueError("Word批次不能混用旧的整章分组与新的目录分段格式")
    shape = next(iter(batch_shapes), frozenset())
    if shape == frozenset(fields_segmented):
        expected_image_ids = None
        if images is not None:
            expected_image_ids = [str(image.get("id", "")).strip() for image in images]
            if any(not image_id for image_id in expected_image_ids):
                raise ValueError("已确认图片缺少稳定ID")
        stage4_batches.validate_batch_plan(batches, chapters, expected_image_ids)
        if sum(len(batch["image_ids"]) for batch in batches) != image_count:
            raise ValueError("Word批次圖片分配數量與圖片規劃不一致")
    elif shape == frozenset(fields_legacy):
        seen_chapters: list[str] = []
        for index, batch in enumerate(batches, 1):
            if not isinstance(batch, dict):
                raise ValueError("Word批次明细必须是对象")
            if batch.get("order") != index or str(batch.get("id", "")).strip() != f"word-batch-{index}":
                raise ValueError("Word批次顺序必须从1连续编号")
            ids = batch.get("chapter_ids")
            numbers = batch.get("chapter_numbers")
            titles = batch.get("chapter_titles")
            if not isinstance(ids, list) or not ids or not isinstance(numbers, list) or not isinstance(titles, list) or len(ids) != len(numbers) or len(ids) != len(titles):
                raise ValueError("每个Word批次必须包含有效的一级章节范围")
            for position, chapter_id in enumerate(ids):
                chapter_id = str(chapter_id).strip()
                chapter = chapter_map.get(chapter_id)
                if not chapter or str(numbers[position]).strip() != str(chapter.get("number", "")).strip() or str(titles[position]).strip() != str(chapter.get("title", "")).strip():
                    raise ValueError("Word批次章节编号或标题已过期")
                seen_chapters.append(chapter_id)
            planned_pages = batch.get("planned_pages")
            expected_pages = sum(int(chapter_map[str(chapter_id).strip()].get("pages", 0) or 0) for chapter_id in ids)
            if isinstance(planned_pages, bool) or not isinstance(planned_pages, int) or planned_pages != expected_pages:
                raise ValueError("Word批次预计页数与所含章节不一致")
            filename = str(batch.get("output_filename", "")).strip()
            if not filename.lower().endswith(".docx") or filename in seen_files:
                raise ValueError("Word批次文件名必须唯一且以.docx结尾")
            seen_files.add(filename)
        if seen_chapters != expected_ids:
            raise ValueError("旧版Word批次必须按原顺序完整覆盖全部一级章节，且不得重复")
    else:
        raise ValueError("Word批次字段格式无效")

    workbook = data.get("image_plan_workbook")
    if not isinstance(workbook, dict):
        raise ValueError("图片规划Excel交付定义无效")
    workbook_fields = {"count", "format", "filename", "purpose", "worksheet_names", "columns", "image_count"}
    if set(workbook) != workbook_fields:
        raise ValueError("图片规划Excel交付字段不完整")
    if workbook.get("count") != 1 or workbook.get("format") != ".xlsx":
        raise ValueError("图片规划交付物必须固定为1个.xlsx文件")
    if not str(workbook.get("filename", "")).strip().lower().endswith(".xlsx"):
        raise ValueError("图片规划Excel文件名必须以.xlsx结尾")
    if workbook.get("image_count") != image_count:
        raise ValueError("图片规划Excel中的图片数量与已确认清单不一致")
    if not isinstance(workbook.get("worksheet_names"), list) or not workbook["worksheet_names"]:
        raise ValueError("图片规划Excel必须定义工作表")
    if not isinstance(workbook.get("columns"), list) or not workbook["columns"]:
        raise ValueError("图片规划Excel必须定义输出字段")
    if not isinstance(workbook.get("purpose"), str) or not workbook["purpose"].strip():
        raise ValueError("图片规划Excel必须说明用途")

    boundary = data.get("skill_boundary")
    expected_boundary = {
        "generate_word_documents": True,
        "generate_image_plan_excel": True,
        "generate_images": False,
        "insert_images": False,
    }
    if boundary != expected_boundary:
        raise ValueError("技能交付边界必须是Word加图片规划Excel，且不得生成或插入图片")
    if not isinstance(data.get("additional_notes"), str):
        raise ValueError("additional_notes must be a string")
    if "delivery_output_dir" in data and not isinstance(data.get("delivery_output_dir"), str):
        raise ValueError("交付物保存位置必须是文本")
    if "generation_rule" in data:
        rule_profiles.validate_selection(data["generation_rule"])
    validate_subagent_execution(data, subagent_capabilities)
    execution = data.get("subagent_execution")
    if isinstance(execution, dict) and execution.get("mode") != "single_agent":
        if batch_count < 2 or execution.get("max_parallel", 0) > batch_count:
            raise ValueError("子代理生产至少需要两个批次，且并发数不能超过批次数")


def validate_delivery_output_dir(data: dict[str, Any]) -> str:
    """Require an existing local folder at the point a user grants production."""
    raw = str(data.get("delivery_output_dir", "")).strip()
    if not raw:
        raise ValueError("请选择交付物保存位置后再授权开始")
    destination = Path(raw).expanduser()
    if not destination.is_absolute() or not destination.is_dir():
        raise ValueError("交付物保存位置必须是当前设备中已存在的文件夹")
    return str(destination.resolve())


def validate_stage4(source: dict[str, Any], stage3_receipt: dict[str, Any], chapters: list[dict[str, Any]]) -> None:
    required = {"schema_version", "stage", "project_id", "generated_at", "stage3_confirmation_sha256", "summary", "delivery"}
    allowed = required | {"generation_status", "production_capabilities"}
    if not required.issubset(source) or not set(source).issubset(allowed):
        raise ValueError("stage4 recommendation fields are incomplete or unsupported")
    if source.get("schema_version") != 1 or source.get("stage") != "stage4":
        raise ValueError("unsupported stage4 schema")
    if source.get("project_id") != stage3_receipt.get("project_id"):
        raise ValueError("stage4 project does not match stage3")
    if source.get("stage3_confirmation_sha256") != stage3_receipt.get("confirmation_sha256"):
        raise ValueError("stage4 recommendation is stale because stage3 changed")
    if source.get("generation_status") not in {None, "generating", "complete"}:
        raise ValueError("stage4 generation_status is invalid")
    summary = source.get("summary")
    if not isinstance(summary, dict):
        raise ValueError("stage4 summary must be an object")
    image_count = len(stage3_receipt.get("data", {}).get("images", []))
    if summary.get("image_count") != image_count or summary.get("chapter_count") != len(chapters):
        raise ValueError("stage4 summary counts are stale")
    expected_pages = sum(int(chapter.get("pages", 0) or 0) for chapter in chapters)
    if summary.get("planned_pages") != expected_pages:
        raise ValueError("stage4 summary planned pages are stale")
    for field in ("project_name", "client", "project_overview"):
        if not isinstance(summary.get(field), str):
            raise ValueError(f"stage4 summary {field} must be a string")
    capabilities = source.get("production_capabilities")
    if capabilities is not None:
        if not isinstance(capabilities, dict) or set(capabilities) != {"word_batch_capacity", "subagents"}:
            raise ValueError("Stage4宿主能力信息无效")
        capacity = capabilities.get("word_batch_capacity")
        if isinstance(capacity, bool) or not isinstance(capacity, int) or not 1 <= capacity <= stage4_batches.MAX_BATCH_COUNT:
            raise ValueError("Stage4可分批次数无效")
        if capacity != stage4_batches.max_batch_count(chapters):
            raise ValueError("Stage4可分批次数与当前已确认目录不一致")
        subagents = capabilities.get("subagents")
        if not isinstance(subagents, dict) or set(subagents) != {"subagents_available", "max_parallel", "checked_at"} or not isinstance(subagents.get("subagents_available"), bool) or not isinstance(subagents.get("checked_at"), str) or not subagents["checked_at"].strip():
            raise ValueError("Stage4子代理能力检查信息无效")
        max_parallel = subagents.get("max_parallel")
        if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or (subagents["subagents_available"] and max_parallel < 2) or (not subagents["subagents_available"] and max_parallel != 0):
            raise ValueError("Stage4子代理并发上限与能力检查不一致")
    validate_delivery_plan(source.get("delivery"), chapters, image_count, stage3_receipt.get("data", {}).get("images", []), (capabilities or {}).get("subagents"))

__all__ = [
    "SCRIPTS_ROOT",
    "validate_intake",
    "validate_intake_prefill_ready",
    "tender_position_from_stage1_receipt",
    "validate_stage1",
    "validate_scoring_extraction",
    "validate_scorepoint_outline",
    "validate_stage2",
    "validate_outline",
    "validate_image_plan",
    "stage3_plan_warnings",
    "validate_stage3",
    "validate_subagent_execution",
    "validate_delivery_plan",
    "validate_delivery_output_dir",
    "validate_stage4",
]
