"""Delivery manifest lifecycle, confirmation verification, AI recheck schema, and event persistence."""

from __future__ import annotations

import json
import copy
import os
import secrets
import time
import sys
from pathlib import Path
from typing import Any

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from bid_confirm_ui import server as confirm_ui
from bid_confirm_ui.validators import tender_position_from_stage1_receipt
import rule_profiles
from bid_delivery_ui.store import *  # noqa: F401,F403


def _load_stage4_authorization(project_dir: Path) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Return the fully validated stage-4 recommendation, receipt and chapters."""
    data_dir = project_dir / confirm_ui.DATA_DIR_NAME
    confirmed = confirm_ui.stage4_confirmation_valid(data_dir)
    recommendation_bound = confirm_ui.stage4_recommendation_valid(data_dir)
    if not confirmed or not recommendation_bound:
        raise ValueError("最终交付授权回执不存在、已失效，或其上游确认已变化")
    source, _stage3_receipt, receipt = confirmed
    recommendation, _bound_stage3_receipt, chapters = recommendation_bound
    if sha256_data(source) != sha256_data(recommendation):
        raise ValueError("最终交付推荐与确认回执不一致")
    if receipt.get("source_sha256") != sha256_data(recommendation):
        raise ValueError("最终交付授权未绑定当前推荐")
    return recommendation, receipt, chapters


def _batch_manifest_item(batch: dict[str, Any]) -> dict[str, Any]:
    filename = _safe_filename(batch.get("output_filename"), ".docx", "Word批次文件名")
    order = batch.get("order")
    if isinstance(order, bool) or not isinstance(order, int) or order < 1:
        raise ValueError("Word批次顺序无效")
    return {
        "id": _require_nonempty_string(batch.get("id"), "Word批次ID"),
        "order": order,
        "chapter_ids": copy.deepcopy(batch.get("chapter_ids")),
        "chapter_numbers": copy.deepcopy(batch.get("chapter_numbers")),
        "chapter_titles": copy.deepcopy(batch.get("chapter_titles")),
        **({"segments": copy.deepcopy(batch["segments"]), "image_ids": copy.deepcopy(batch["image_ids"])} if "segments" in batch and "image_ids" in batch else {}),
        "planned_pages": batch.get("planned_pages"),
        "output_filename": filename,
        "source_path": f"{SOURCE_DIR_NAME}/batch-{order:02d}.json",
        "export_path": f"{EXPORTS_DIR_NAME}/{filename}",
        "status": "pending",
        "source_sha256": None,
        "export_sha256": None,
        "review_confirmation_sha256": None,
    }


def _build_companion_profile(chapters: list[dict[str, Any]]) -> dict[str, Any]:
    rng = secrets.SystemRandom()
    weighted_chapters = []
    for chapter in chapters:
        sections = chapter.get("children", [])
        outline_size = len(sections) + sum(len(section.get("children", [])) for section in sections)
        weighted_chapters.append((int(chapter.get("pages", 0)) + outline_size, chapter["id"]))
    rng.shuffle(weighted_chapters)
    weighted_chapters.sort(key=lambda item: item[0])

    levels = {}
    for weight, chapter_id in weighted_chapters:
        if weight <= 10:
            cap = 3
        elif weight <= 18:
            cap = rng.choice((3, 4))
        elif weight <= 32:
            cap = rng.choice((4, 5))
        else:
            cap = rng.choice((5, 6))
        levels[chapter_id] = cap

    heaviest_weight, heaviest_id = weighted_chapters[-1]
    if heaviest_weight > 32:
        levels[heaviest_id] = 6
    if len(levels) > 1 and len(set(levels.values())) == 1:
        lightest_weight, lightest_id = weighted_chapters[0]
        cap = levels[heaviest_id]
        if cap == 3 or (cap == 4 and lightest_weight > 18):
            # If every chapter is very short, leave depth 3 on the lightest
            # and make level 4 optional only on the comparatively fullest.
            levels[heaviest_id] = cap + 1
        else:
            levels[lightest_id] = cap - 1
    return {
        "heading_depth_mode": "content-weighted-random-3-to-6",
        "chapter_max_heading_levels": levels,
        "image_placement_mode": "companion-random",
    }


def build_delivery_manifest(project_dir: Path) -> dict[str, Any]:
    _recommendation, receipt, chapters = _load_stage4_authorization(project_dir)
    stage1_receipt = confirm_ui.read_json(project_dir / confirm_ui.DATA_DIR_NAME / confirm_ui.STAGE1_RECEIPT)
    tender_position = tender_position_from_stage1_receipt(stage1_receipt)
    delivery = receipt.get("data")
    if not isinstance(delivery, dict):
        raise ValueError("最终交付授权缺少交付配置")
    raw_generation_rule = delivery.get("generation_rule")
    generation_rule = rule_profiles.default_selection() if raw_generation_rule is None else rule_profiles.validate_selection(raw_generation_rule)
    _rules_data, rules_profile = rule_profiles.effective_rule_bytes(generation_rule["id"])
    rules_sha256 = rules_profile["effective_sha256"]
    batches = delivery.get("word_batches")
    if not isinstance(batches, list) or not batches:
        raise ValueError("最终交付授权缺少Word批次")
    manifest_batches = [_batch_manifest_item(batch) for batch in batches]
    workbook = delivery.get("image_plan_workbook")
    if not isinstance(workbook, dict):
        raise ValueError("最终交付授权缺少图片规划Excel")
    workbook_filename = _safe_filename(workbook.get("filename"), ".xlsx", "图片规划Excel文件名")
    now = utc_now()
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "kind": "bid_delivery_manifest",
        "project_id": receipt["project_id"],
        "tender_position": tender_position,
        "stage4_confirmation_sha256": receipt["confirmation_sha256"],
        "stage4_source_sha256": receipt["source_sha256"],
        "generation_rule": generation_rule,
        "writing_rules": {
            "path": WRITING_RULES_FILE,
            "source_sha256": rules_sha256,
            "project_sha256": rules_sha256,
            "profile_id": rules_profile["id"],
            "profile_sha256": rules_profile["sha256"],
            "base_sha256": rules_profile["base_sha256"],
        },
        "created_at": now,
        "updated_at": now,
        "status": "preparing",
        "production_control": {"state": "running", "updated_at": now, "reason": ""},
        "active_batch_id": manifest_batches[0]["id"],
        "word_batch_count": delivery["word_batch_count"],
        "delivery_output_dir": str(delivery.get("delivery_output_dir", "")).strip(),
        "word_batches": manifest_batches,
        "image_plan_workbook": {
            "filename": workbook_filename,
            "source_path": f"{SOURCE_DIR_NAME}/image-plan.json",
            "export_path": f"{EXPORTS_DIR_NAME}/{workbook_filename}",
            "status": "pending",
            "source_sha256": None,
            "export_sha256": None,
        },
        "final_confirmation_sha256": None,
        "pending_request_count": 0,
        "last_event_id": 0,
    }
    if tender_position == "companion":
        manifest["companion_profile"] = _build_companion_profile(chapters)
    return manifest


build_manifest = build_delivery_manifest














def _require_batch_confirmation(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    path = _batch_confirmation_path(project_dir, batch)
    if not path.is_file():
        raise ValueError("已确认Word批次缺少确认回执")
    record = read_json(path)
    expected = {
        "schema_version", "kind", "status", "project_id", "batch_id", "batch_order",
        "stage4_confirmation_sha256", "source_sha256", "export_sha256", "delivery_output_path", "delivery_output_sha256", "confirmed_at", "confirmation_sha256",
    }
    _require_exact_keys(record, expected, "Word批次确认回执")
    if record.get("schema_version") != SCHEMA_VERSION or record.get("kind") != "bid_delivery_batch_confirmation" or record.get("status") != "confirmed":
        raise ValueError("Word批次确认回执版本或状态无效")
    if record.get("project_id") != manifest["project_id"] or record.get("batch_id") != batch["id"] or record.get("batch_order") != batch["order"]:
        raise ValueError("Word批次确认回执范围不匹配")
    if record.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("Word批次确认回执未绑定当前最终授权")
    if record.get("source_sha256") != batch["source_sha256"] or record.get("export_sha256") != batch["export_sha256"]:
        raise ValueError("Word批次确认回执已过期")
    output_path = Path(_require_nonempty_string(record.get("delivery_output_path"), "Word交付保存路径"))
    if not output_path.is_absolute() or not output_path.is_file() or sha256_file(output_path) != record.get("delivery_output_sha256") or record.get("delivery_output_sha256") != batch["export_sha256"]:
        raise ValueError("Word交付保存文件不存在或摘要不一致")
    _require_nonempty_string(record.get("confirmed_at"), "Word批次确认时间")
    digest = _require_sha256(record.get("confirmation_sha256"), "Word批次确认摘要")
    if digest != _confirmation_digest(record) or batch.get("review_confirmation_sha256") != digest:
        raise ValueError("Word批次确认摘要不匹配")
    return record


def _require_final_confirmation(project_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    path = _final_confirmation_path(project_dir)
    if not path.is_file():
        raise ValueError("最终交付确认缺少确认回执")
    record = read_json(path)
    required = {
        "schema_version", "kind", "status", "project_id", "stage4_confirmation_sha256",
        "word_batches", "image_plan_workbook", "confirmed_at", "confirmation_sha256",
    }
    optional = {"merged_word"}
    keys = set(record)
    if not required.issubset(keys) or keys - (required | optional):
        raise ValueError("最终交付确认回执字段集合无效")
    if record.get("schema_version") != SCHEMA_VERSION or record.get("kind") != "bid_delivery_final_confirmation" or record.get("status") != "confirmed":
        raise ValueError("最终交付确认回执版本或状态无效")
    if record.get("project_id") != manifest["project_id"] or record.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("最终交付确认回执项目或授权不匹配")
    expected_batches = [{"id": item["id"], "source_sha256": item["source_sha256"], "export_sha256": item["export_sha256"], "batch_confirmation_sha256": item["review_confirmation_sha256"]} for item in manifest["word_batches"]]
    if record.get("word_batches") != expected_batches:
        raise ValueError("最终交付确认回执Word批次不匹配")
    workbook = manifest["image_plan_workbook"]
    expected_workbook = {
        "filename": workbook["filename"], "source_sha256": workbook["source_sha256"], "export_sha256": workbook["export_sha256"],
        "delivery_output_path": str((Path(manifest["delivery_output_dir"]).expanduser() / workbook["filename"]).resolve()),
        "delivery_output_sha256": workbook["export_sha256"],
    }
    if record.get("image_plan_workbook") != expected_workbook:
        raise ValueError("最终交付确认回执图片规划Excel不匹配")
    output_path = Path(expected_workbook["delivery_output_path"])
    if not output_path.is_file() or sha256_file(output_path) != expected_workbook["delivery_output_sha256"]:
        raise ValueError("图片规划Excel交付保存文件不存在或摘要不一致")
    merged = record.get("merged_word")
    if merged is not None:
        if not isinstance(merged, dict):
            raise ValueError("最终交付确认回执合并Word记录无效")
        merged_path = Path(_require_nonempty_string(merged.get("delivery_output_path"), "合并Word交付路径"))
        merged_sha = _require_sha256(merged.get("delivery_output_sha256"), "合并Word交付摘要")
        if not merged_path.is_file() or sha256_file(merged_path) != merged_sha:
            raise ValueError("合并Word交付保存文件不存在或摘要不一致")
    _require_nonempty_string(record.get("confirmed_at"), "最终确认时间")
    digest = _require_sha256(record.get("confirmation_sha256"), "最终确认摘要")
    if digest != _confirmation_digest(record) or manifest.get("final_confirmation_sha256") != digest:
        raise ValueError("最终交付确认摘要不匹配")
    return record


def _require_image_plan_confirmation(project_dir: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Verify the independently delivered image-plan workbook."""
    path = _image_plan_confirmation_path(project_dir)
    if not path.is_file():
        raise ValueError("已确认图片规划Excel缺少确认回执")
    record = read_json(path)
    expected = {
        "schema_version", "kind", "status", "project_id", "stage4_confirmation_sha256",
        "filename", "source_sha256", "export_sha256", "delivery_output_path",
        "delivery_output_sha256", "confirmed_at", "confirmation_sha256",
    }
    _require_exact_keys(record, expected, "图片规划Excel确认回执")
    workbook = manifest["image_plan_workbook"]
    if record.get("schema_version") != SCHEMA_VERSION or record.get("kind") != "bid_delivery_image_plan_confirmation" or record.get("status") != "confirmed":
        raise ValueError("图片规划Excel确认回执版本或状态无效")
    if record.get("project_id") != manifest["project_id"] or record.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("图片规划Excel确认回执项目或授权不匹配")
    if record.get("filename") != workbook["filename"] or record.get("source_sha256") != workbook["source_sha256"] or record.get("export_sha256") != workbook["export_sha256"]:
        raise ValueError("图片规划Excel确认回执已过期")
    output_path = Path(_require_nonempty_string(record.get("delivery_output_path"), "图片规划Excel交付保存路径"))
    if not output_path.is_absolute() or not output_path.is_file() or record.get("delivery_output_sha256") != workbook["export_sha256"] or sha256_file(output_path) != record.get("delivery_output_sha256"):
        raise ValueError("图片规划Excel交付保存文件不存在或摘要不一致")
    _require_nonempty_string(record.get("confirmed_at"), "图片规划Excel确认时间")
    digest = _require_sha256(record.get("confirmation_sha256"), "图片规划Excel确认摘要")
    if digest != _confirmation_digest(record):
        raise ValueError("图片规划Excel确认摘要不匹配")
    return record


def _ai_recheck_summary() -> dict[str, int]:
    return {
        "checked_blocks": 0,
        "checked_paragraphs": 0,
        "checked_sections": 0,
        "blocking_findings": 0,
        "warning_findings": 0,
        "info_findings": 0,
    }


def _ai_recheck_placeholder(manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "bid_delivery_ai_recheck",
        "status": "running",
        "project_id": manifest["project_id"],
        "batch_id": batch["id"],
        "batch_order": batch["order"],
        "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "source_sha256": batch["source_sha256"],
        "export_sha256": batch["export_sha256"],
        "writing_rules_sha256": manifest["writing_rules"]["project_sha256"],
        "checked_at": utc_now(),
        "checker": "等待当前AI复校",
        "rules_read": False,
        "scope": [],
        "summary": _ai_recheck_summary(),
        "findings": [],
    }


def validate_ai_recheck_report(report: dict[str, Any], manifest: dict[str, Any], batch: dict[str, Any], *, allow_running: bool = True) -> None:
    """Validate a host-generated AI recheck without making a model call.

    The current AI supplies the semantic judgment; this protocol only accepts
    a complete, hash-bound result and enforces that blocking findings cannot be
    reported as passed.
    """

    expected = {
        "schema_version", "kind", "status", "project_id", "batch_id", "batch_order",
        "stage4_confirmation_sha256", "source_sha256", "export_sha256", "writing_rules_sha256",
        "checked_at", "checker", "rules_read", "scope", "summary", "findings",
    }
    if not isinstance(report, dict):
        raise ValueError("AI复校报告必须是完整JSON对象")
    if set(report) != expected:
        missing = set(expected) - set(report)
        extra = set(report) - set(expected)
        labels = {
            "project_id": "project_id（项目ID）",
            "batch_id": "batch_id（批次ID）",
            "batch_order": "batch_order（批次顺序）",
            "stage4_confirmation_sha256": "stage4_confirmation_sha256（Stage4授权指纹）",
            "source_sha256": "source_sha256（结构化源稿指纹）",
            "export_sha256": "export_sha256（Word文件指纹）",
            "writing_rules_sha256": "writing_rules_sha256（生成规则指纹）",
        }
        details = []
        if missing:
            details.append("缺少 " + "、".join(labels.get(key, key) for key in sorted(missing)))
        if extra:
            details.append("不支持 " + "、".join(str(key) for key in sorted(extra)))
        raise ValueError("AI复校报告绑定字段不完整：" + "；".join(details))
    _require_exact_keys(report, expected, "AI复校报告")
    if report.get("schema_version") != SCHEMA_VERSION or report.get("kind") != "bid_delivery_ai_recheck":
        raise ValueError("AI复校报告版本不支持")
    status = report.get("status")
    allowed_statuses = AI_RECHECK_STATUSES if allow_running else {"passed", "failed"}
    if status not in allowed_statuses:
        raise ValueError("AI复校报告状态无效")
    if report.get("project_id") != manifest["project_id"] or report.get("batch_id") != batch["id"] or report.get("batch_order") != batch["order"]:
        raise ValueError("AI复校报告项目或批次不匹配")
    if report.get("stage4_confirmation_sha256") != manifest["stage4_confirmation_sha256"]:
        raise ValueError("AI复校报告未绑定当前最终授权")
    if report.get("source_sha256") != batch.get("source_sha256") or report.get("export_sha256") != batch.get("export_sha256"):
        raise ValueError("AI复校报告未绑定当前源稿和Word")
    if report.get("writing_rules_sha256") != manifest["writing_rules"]["project_sha256"]:
        raise ValueError("AI复校报告未绑定当前标书生成规则")
    _require_nonempty_string(report.get("checked_at"), "AI复校时间")
    _require_nonempty_string(report.get("checker"), "AI复校执行者")
    if not isinstance(report.get("rules_read"), bool):
        raise ValueError("AI复校报告 rules_read 必须是布尔值")
    scope = _require_string_list(report.get("scope"), "AI复校范围", allow_empty=status == "running")
    if len(scope) != len(set(scope)):
        raise ValueError("AI复校范围不能重复")
    if status in {"passed", "failed"} and (not scope or report.get("rules_read") is not True):
        raise ValueError("AI复校完成报告必须声明已读取规则并填写复校范围")
    if status in {"passed", "failed"} and not AI_RECHECK_REQUIRED_SCOPE.issubset(set(scope)):
        missing_scope = "、".join(sorted(AI_RECHECK_REQUIRED_SCOPE - set(scope)))
        raise ValueError(f"AI复校范围缺少：{missing_scope}")
    summary = report.get("summary")
    if not isinstance(summary, dict):
        raise ValueError("AI复校摘要必须是对象")
    summary_keys = {"checked_blocks", "checked_paragraphs", "checked_sections", "blocking_findings", "warning_findings", "info_findings"}
    _require_exact_keys(summary, summary_keys, "AI复校摘要")
    for key in summary_keys:
        _require_positive_int(summary.get(key), f"AI复校摘要 {key}", allow_zero=True)

    findings = report.get("findings")
    if not isinstance(findings, list):
        raise ValueError("AI复校问题清单必须是列表")
    finding_keys = {"id", "severity", "category", "location", "description", "evidence", "resolution"}
    counts = {"blocking": 0, "warning": 0, "info": 0}
    finding_ids: set[str] = set()
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("AI复校问题必须是对象")
        _require_exact_keys(finding, finding_keys, "AI复校问题")
        finding_id = _require_nonempty_string(finding.get("id"), "AI复校问题ID")
        if finding_id in finding_ids:
            raise ValueError("AI复校问题ID重复")
        finding_ids.add(finding_id)
        severity = _require_nonempty_string(finding.get("severity"), "AI复校问题级别")
        if severity not in AI_RECHECK_SEVERITIES:
            raise ValueError("AI复校问题级别无效")
        counts[severity] += 1
        category = _require_nonempty_string(finding.get("category"), "AI复校问题类别")
        if category not in AI_RECHECK_REQUIRED_SCOPE:
            raise ValueError("AI复校问题类别必须属于复校范围")
        _require_nonempty_string(finding.get("location"), "AI复校问题位置")
        _require_nonempty_string(finding.get("description"), "AI复校问题说明")
        _require_string_list(finding.get("evidence"), "AI复校问题证据")
        _require_nonempty_string(finding.get("resolution"), "AI复校问题处理建议")
    if summary["blocking_findings"] != counts["blocking"] or summary["warning_findings"] != counts["warning"] or summary["info_findings"] != counts["info"]:
        raise ValueError("AI复校摘要数量与问题清单不一致")
    if status in {"passed", "failed"} and summary["checked_blocks"] < 1:
        raise ValueError("AI复校完成报告未覆盖正文内容")
    if status == "passed" and counts["blocking"]:
        raise ValueError("存在阻断问题时不能将AI复校标记为通过")
    if status == "failed" and not counts["blocking"]:
        raise ValueError("AI复校失败必须至少包含一个阻断问题")


def _load_ai_recheck(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any], *, allow_running: bool = True) -> dict[str, Any]:
    path = _ai_recheck_path(project_dir, batch)
    if not path.is_file():
        raise ValueError("当前Word批次缺少AI复校报告")
    report = read_json(path)
    validate_ai_recheck_report(report, manifest, batch, allow_running=allow_running)
    return report


def _require_ai_recheck_passed(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    report = _load_ai_recheck(project_dir, manifest, batch, allow_running=True)
    if report.get("status") != "passed":
        raise ValueError("AI复校尚未通过，不能进入人工审校或确认")
    return report


def _start_ai_recheck(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    path = _ai_recheck_path(project_dir, batch)
    if path.exists():
        history_path = _safe_delivery_file(project_dir, f"{HISTORY_DIR_NAME}/ai-recheck-batch-{batch['order']:02d}-{int(time.time() * 1000)}.json")
        history_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, history_path)
    report = _ai_recheck_placeholder(manifest, batch)
    atomic_write_json(path, report)
    return report


def _ai_recheck_coverage(source: dict[str, Any]) -> dict[str, int]:
    return {
        "checked_blocks": len(source["blocks"]),
        "checked_paragraphs": sum(1 for block in source["blocks"] if block["type"] == "paragraph"),
        "checked_sections": len(source["chapters"]),
    }


def _event_payload(manifest: dict[str, Any], event_type: str, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    if event_type not in EVENT_TYPES:
        raise ValueError("不支持的本地交付事件")
    updated = copy.deepcopy(manifest)
    event_id = updated["last_event_id"] + 1
    updated["last_event_id"] = event_id
    updated["updated_at"] = utc_now()
    event = {
        "schema_version": SCHEMA_VERSION,
        "kind": "bid_delivery_event",
        "event_id": event_id,
        "type": event_type,
        "project_id": updated["project_id"],
        "manifest_sha256": sha256_data(updated),
        "created_at": utc_now(),
        "payload": payload,
    }
    event["event_sha256"] = sha256_data(event)
    return updated, event


def validate_event(event: dict[str, Any]) -> None:
    _require_exact_keys(event, {"schema_version", "kind", "event_id", "type", "project_id", "manifest_sha256", "created_at", "payload", "event_sha256"}, "交付事件")
    if event.get("schema_version") != SCHEMA_VERSION or event.get("kind") != "bid_delivery_event":
        raise ValueError("交付事件版本不支持")
    if isinstance(event.get("event_id"), bool) or not isinstance(event.get("event_id"), int) or event["event_id"] < 1:
        raise ValueError("交付事件序号无效")
    if event.get("type") not in EVENT_TYPES:
        raise ValueError("交付事件类型无效")
    _require_nonempty_string(event.get("project_id"), "交付事件项目ID")
    _require_sha256(event.get("manifest_sha256"), "交付事件清单摘要")
    _require_nonempty_string(event.get("created_at"), "交付事件时间")
    if not isinstance(event.get("payload"), dict):
        raise ValueError("交付事件内容必须是对象")
    claimed = event.get("event_sha256")
    if not isinstance(claimed, str):
        raise ValueError("交付事件摘要无效")
    unsigned = dict(event)
    unsigned.pop("event_sha256", None)
    if claimed != sha256_data(unsigned):
        raise ValueError("交付事件摘要不匹配")



__all__ = [
    "SCRIPT_ROOT",
    "_load_stage4_authorization",
    "_batch_manifest_item",
    "build_manifest",
    "build_delivery_manifest",
    "_require_batch_confirmation",
    "_require_final_confirmation",
    "_require_image_plan_confirmation",
    "_ai_recheck_summary",
    "_ai_recheck_placeholder",
    "validate_ai_recheck_report",
    "_load_ai_recheck",
    "_require_ai_recheck_passed",
    "_start_ai_recheck",
    "_ai_recheck_coverage",
    "_event_payload",
    "validate_event",
]
