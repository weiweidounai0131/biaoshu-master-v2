"""Review reader payloads, direct edits, and controlled AI revision request queue."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from bid_confirm_ui import server as confirm_ui
from bid_delivery_ui.image_prompt import compose_ai_image_prompt, prompt_for_image
from bid_delivery_ui.store import *  # noqa: F401,F403
from bid_delivery_ui.manifest import *  # noqa: F401,F403
from bid_delivery_ui.validators import *  # noqa: F401,F403


def batch_reader_payload(project_dir: Path, batch_id: str, offset: int = 0, limit: int = 30) -> dict[str, Any]:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("阅读起始位置无效")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_READER_BLOCKS:
        raise ValueError(f"每次最多读取{MAX_READER_BLOCKS}个内容块")
    manifest, batch, source = load_batch_source(project_dir, batch_id)
    ai_recheck = _ai_recheck_overview(project_dir, manifest, batch)
    blocks = source["blocks"]
    slice_end = min(offset + limit, len(blocks))
    validation_page: dict[str, Any] = {}
    try:
        validation_page = _validated_word_check(project_dir, manifest, batch).get("page_verification", {})
    except (OSError, ValueError, json.JSONDecodeError):
        pass
    lower_bound, upper_bound = page_bounds(batch["planned_pages"])
    return {
        "batch": {
            "id": batch["id"], "order": batch["order"], "chapter_numbers": batch["chapter_numbers"],
            "chapter_titles": batch["chapter_titles"], "segments": copy.deepcopy(batch.get("segments", [])), "planned_pages": batch["planned_pages"],
            "actual_pages": source["actual_pages"], "status": batch["status"], "source_version": source["source_version"],
            "source_sha256": batch["source_sha256"], "export_filename": batch["output_filename"],
            "ai_recheck": ai_recheck,
            "page_verification": validation_page,
            "page_bounds": {"min": lower_bound, "max": upper_bound},
        },
        "chapters": source["chapters"],
        "blocks": source["blocks"][offset:slice_end],
        "paging": {"offset": offset, "limit": limit, "total": len(blocks), "next_offset": slice_end if slice_end < len(blocks) else None},
        "read_only": True,
        "manifest_status": manifest["status"],
    }


def batch_validation_payload(project_dir: Path, batch_id: str) -> dict[str, Any]:
    manifest, batch, _source = load_batch_source(project_dir, batch_id)
    path = _safe_delivery_file(project_dir, f"{RESULTS_DIR_NAME}/word-batch-{batch['order']:02d}-validation.json")
    if not path.is_file():
        raise ValueError("当前Word批次尚未完成本地导出校验")
    validation = read_json(path)
    if validation.get("project_id") != manifest["project_id"] or validation.get("batch_id") != batch_id:
        raise ValueError("当前Word批次导出校验记录不匹配")
    if validation.get("source_sha256") != batch["source_sha256"] or validation.get("export_sha256") != batch["export_sha256"]:
        raise ValueError("当前Word批次导出校验记录已过期")
    return {"batch_id": batch_id, "validation": validation, "read_only": True}


def ai_recheck_payload(project_dir: Path, batch_id: str) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    batch = _batch_by_id(manifest, batch_id)
    report = _load_ai_recheck(project_dir, manifest, batch, allow_running=True)
    if batch["status"] in {"regenerating", "revision_pending", "export_pending"} and report.get("status") == "passed":
        return {"batch_id": batch_id, "status": "not_started", "report": None, "read_only": True}
    return {"batch_id": batch_id, "status": report["status"], "report": report, "read_only": True}


def _validated_word_check(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    path = _safe_delivery_file(project_dir, f"{RESULTS_DIR_NAME}/word-batch-{batch['order']:02d}-validation.json")
    if not path.is_file():
        raise ValueError("缺少Word本地导出校验记录")
    validation = read_json(path)
    if validation.get("project_id") != manifest["project_id"] or validation.get("batch_id") != batch["id"]:
        raise ValueError("Word本地导出校验记录不匹配")
    if validation.get("source_sha256") != batch["source_sha256"] or validation.get("export_sha256") != batch["export_sha256"]:
        raise ValueError("Word本地导出校验记录已过期")
    page = validation.get("page_verification")
    if not isinstance(page, dict):
        raise ValueError("Word页数校验记录无效")
    return validation


def _final_inputs_ready(project_dir: Path, manifest: dict[str, Any]) -> bool:
    if manifest["pending_request_count"] or manifest["image_plan_workbook"]["status"] != "confirmed":
        return False
    try:
        image_plan_payload(project_dir)
        _require_image_plan_confirmation(project_dir, manifest)
        for batch in manifest["word_batches"]:
            if batch["status"] != "confirmed":
                return False
            _require_recorded_artifacts(project_dir, batch)
            _require_ai_recheck_passed(project_dir, manifest, batch)
            _require_batch_confirmation(project_dir, manifest, batch)
            page = _validated_word_check(project_dir, manifest, batch).get("page_verification", {})
            lower_bound, _ = page_bounds(batch["planned_pages"])
            if page.get("status") == "pending_wps_check":
                pages = page.get("estimated_pages")
            elif page.get("status") == "verified_wps":
                pages = page.get("actual_pages")
            else:
                return False
            if not isinstance(pages, int) or pages < lower_bound:
                return False
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return True


def final_delivery_payload(project_dir: Path) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    entries: list[dict[str, Any]] = []
    for batch in manifest["word_batches"]:
        item: dict[str, Any] = {"batch_id": batch["id"], "filename": batch["output_filename"], "status": batch["status"], "ready": False, "detail": "尚未确认", "ai_recheck": _ai_recheck_overview(project_dir, manifest, batch)}
        if batch["status"] == "confirmed":
            try:
                validation = _validated_word_check(project_dir, manifest, batch)
                page = validation.get("page_verification", {})
                lower_bound, _ = page_bounds(batch["planned_pages"])
                actual = page.get("actual_pages")
                if page.get("status") == "pending_wps_check":
                    estimate = page.get("estimated_pages")
                    item.update({"actual_pages": actual, "estimated_pages": estimate})
                    if not isinstance(estimate, int):
                        item["detail"] = "缺少AI预计页数，请先重新导出Word"
                    elif estimate < lower_bound:
                        item["detail"] = f"AI预计约{estimate}页，低于允许下限{lower_bound}页。请先扩充内容"
                    else:
                        item.update({"ready": True, "detail": (
                            f"AI预计约{estimate}页，已达到不低于{lower_bound}页的下限要求（允许超标）。WPS实际页数可选登记"
                        )})
                elif page.get("status") == "verified_wps":
                    item["actual_pages"] = actual
                    if not isinstance(actual, int):
                        item["detail"] = "缺少有效的WPS实测页数，请重新登记"
                    elif actual < lower_bound:
                        item["detail"] = f"WPS实际{actual}页，低于允许下限{lower_bound}页。请先扩充内容"
                    else:
                        item.update({"ready": True, "detail": (
                            f"Word已确认，WPS实际{actual}页，已达到不低于{lower_bound}页的下限要求（允许超标）"
                        )})
                else:
                    item["detail"] = "Word页数校验状态无效，请先重新导出Word"
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                item["detail"] = str(exc)
        entries.append(item)
    workbook = manifest["image_plan_workbook"]
    try:
        image_ready = workbook["status"] == "confirmed" and bool(image_plan_payload(project_dir)) and bool(_require_image_plan_confirmation(project_dir, manifest))
        image_detail = "图片规划Excel已确认并导出" if image_ready else "图片规划Excel待确认、导出或校验"
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        image_ready, image_detail = False, str(exc)
    eligible = _final_inputs_ready(project_dir, manifest)
    if eligible and manifest["status"] == "all_batches_confirmed":
        manifest["status"] = "final_ready"
        _write_manifest(project_dir, manifest)
    merged_word: dict[str, Any] | None = None
    final_receipt_path = _final_confirmation_path(project_dir)
    if manifest["status"] == "final_confirmed" and final_receipt_path.is_file():
        try:
            final_rec = read_json(final_receipt_path)
            if isinstance(final_rec.get("merged_word"), dict):
                merged_word = final_rec["merged_word"]
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    try:
        try:
            from . import merge_word as merge_word_mod
        except ImportError:
            import merge_word as merge_word_mod
        default_merged_name = merge_word_mod.default_merged_filename(manifest)
    except Exception:
        default_merged_name = "投标文件-完整合并版.docx"
    return {
        "status": manifest["status"], "eligible": eligible, "final_confirmed": manifest["status"] == "final_confirmed",
        "production_control": copy.deepcopy(manifest.get("production_control", {"state": "running", "updated_at": manifest["updated_at"], "reason": ""})),
        "word_batches": entries,
        "word_batch_count": manifest["word_batch_count"],
        "can_merge_word": manifest["word_batch_count"] > 1,
        "default_merged_filename": default_merged_name,
        "delivery_output_dir": manifest["delivery_output_dir"],
        "merged_word": merged_word,
        "image_plan_workbook": {"filename": workbook["filename"], "ready": image_ready, "detail": image_detail},
        "pending_request_count": manifest["pending_request_count"], "read_only": True,
    }


def _ai_recheck_overview(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any]) -> dict[str, Any]:
    """Return a compact, display-safe status for the delivery overview."""
    base = {
        "status": "not_started",
        "detail": "当前批次尚未完成Word导出，暂未开始AI复校",
        "summary": _ai_recheck_summary(),
        "checked_at": None,
        "report_path": f"{RESULTS_DIR_NAME}/ai-recheck-batch-{batch['order']:02d}.json",
    }
    if batch["status"] in {"pending", "generating"}:
        return base
    try:
        report = _load_ai_recheck(project_dir, manifest, batch, allow_running=True)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        base.update({"status": "invalid" if batch["status"] in {"ai_rechecking", "regenerating", "ready_for_review"} else "missing", "detail": str(exc)})
        return base
    summary = report["summary"]
    status = report["status"]
    if batch["status"] in {"regenerating", "revision_pending", "export_pending"} and status == "passed":
        base.update({"status": "not_started", "detail": "当前批次正在生成修订版，上一轮AI复校结果不适用于新版本"})
        return base
    if status == "running":
        detail = "AI复校中：正在核对规则、事实、目录、重复、跨批衔接和Word导出结果"
    elif status == "passed":
        detail = (
            f"AI复校已通过：覆盖{summary['checked_blocks']}个内容块，"
            f"发现{summary['warning_findings']}个提示项"
        )
    else:
        detail = (
            f"AI复校未通过：有{summary['blocking_findings']}个阻断问题，"
            "当前AI修复并重新导出后才会再次复校"
        )
    return {
        "status": status,
        "detail": detail,
        "summary": summary,
        "checked_at": report["checked_at"],
        "report_path": base["report_path"],
    }


def delivery_overview_payload(project_dir: Path) -> dict[str, Any]:
    """Return only display-safe metadata; do not load every long source file."""
    manifest = load_manifest(project_dir)
    recommendation, _receipt, _chapters = _load_stage4_authorization(project_dir)
    summary = recommendation.get("summary")
    if not isinstance(summary, dict):
        raise ValueError("最终交付推荐缺少项目摘要")
    batches: list[dict[str, Any]] = []
    for batch in manifest["word_batches"]:
        ai_recheck = _ai_recheck_overview(project_dir, manifest, batch)
        legacy_confirmed = batch["status"] == "confirmed" and ai_recheck["status"] in {"missing", "not_started"}
        readable = batch["status"] in {"ready_for_review", "confirmed"} and (ai_recheck["status"] == "passed" or legacy_confirmed)
        wps_status = "not_available"
        actual_pages = None
        if readable and batch["status"] in {"ready_for_review", "confirmed"}:
            try:
                page = _validated_word_check(project_dir, manifest, batch).get("page_verification", {})
                wps_status = str(page.get("status", "pending_wps_check"))
                actual_pages = page.get("actual_pages")
            except (OSError, ValueError, json.JSONDecodeError):
                wps_status = "pending_wps_check"
        lower_bound, upper_bound = page_bounds(batch["planned_pages"])
        batches.append({
            "id": batch["id"], "order": batch["order"], "chapter_numbers": batch["chapter_numbers"],
            "chapter_titles": batch["chapter_titles"], "planned_pages": batch["planned_pages"],
            "segments": copy.deepcopy(batch.get("segments", [])),
            "status": batch["status"], "display_status": batch["status"], "readable": readable,
            "export_filename": batch["output_filename"], "ai_recheck": ai_recheck,
            "wps_status": wps_status, "actual_pages": actual_pages,
            "page_bounds": {"min": lower_bound, "max": upper_bound},
        })
    workbook = manifest["image_plan_workbook"]
    return {
        "project": {
            "name": summary.get("project_name", ""), "client": summary.get("client", ""),
            "overview": summary.get("project_overview", ""), "planned_pages": summary.get("planned_pages"),
            "chapter_count": summary.get("chapter_count"), "image_count": summary.get("image_count"),
        },
        "delivery": {"status": manifest["status"], "word_batch_count": manifest["word_batch_count"], "active_batch_id": manifest["active_batch_id"], "pending_request_count": manifest["pending_request_count"]},
        "production_control": copy.deepcopy(manifest.get("production_control", {"state": "running", "updated_at": manifest["updated_at"], "reason": ""})),
        "batches": batches,
        "image_plan_workbook": {"filename": workbook["filename"], "status": workbook["status"], "planned_image_count": summary.get("image_count")},
        "read_only": True,
    }


def _revision_record(project_dir: Path, *, project_id: str, record_id: str, kind: str, batch_id: str, block_id: str | None, before_source_sha256: str, after_source_sha256: str | None, detail: dict[str, Any]) -> None:
    record = {
        "schema_version": SCHEMA_VERSION, "kind": "bid_delivery_revision", "id": record_id, "revision_kind": kind,
        "project_id": project_id, "batch_id": batch_id, "block_id": block_id,
        "before_source_sha256": before_source_sha256, "after_source_sha256": after_source_sha256,
        "created_at": utc_now(), "detail": detail,
    }
    atomic_write_json(_history_path(project_dir, record_id), record)


def _write_source_and_mark_export_pending(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any], source: dict[str, Any], *, record_id: str, kind: str, block_id: str | None, detail: dict[str, Any]) -> dict[str, Any]:
    source_path = _safe_delivery_file(project_dir, batch["source_path"])
    before_hash = batch["source_sha256"]
    if not isinstance(before_hash, str):
        raise ValueError("Word批次缺少源稿摘要")
    source["source_version"] += 1
    source["updated_at"] = utc_now()
    if batch["status"] == "confirmed":
        _prepare_revision_filename(project_dir, batch)
    validate_batch_source(source, manifest, batch)
    validate_source_against_confirmed_outline(project_dir, source, batch)
    validate_batch_image_alignment(project_dir, source, batch)
    atomic_write_json(source_path, source)
    if batch["status"] == "confirmed":
        _archive_confirmation(_batch_confirmation_path(project_dir, batch), project_dir, f"batch-{batch['order']:02d}-confirmation-invalidated")
    after_hash = sha256_file(source_path)
    batch["source_sha256"] = after_hash
    batch["export_sha256"] = None
    batch["review_confirmation_sha256"] = None
    batch["status"] = "export_pending"
    manifest["active_batch_id"] = batch["id"]
    manifest["status"] = "export_pending"
    _revision_record(project_dir, project_id=manifest["project_id"], record_id=record_id, kind=kind, batch_id=batch["id"], block_id=block_id, before_source_sha256=before_hash, after_source_sha256=after_hash, detail=detail)
    return _write_manifest(project_dir, manifest)


def _editable_block(source: dict[str, Any], block_id: str) -> dict[str, Any]:
    for block in source["blocks"]:
        if block["id"] == block_id:
            if block["type"] not in {"paragraph", "list", "table"}:
                raise ValueError("直接编辑仅支持正文、列表和表格")
            return block
    raise ValueError("要编辑的内容块不存在")


def apply_direct_edit(project_dir: Path, batch_id: str, block_id: str, expected_source_sha256: str,
                      replacement_text: str | None = None, replacement_items: list[str] | None = None,
                      replacement_columns: list[str] | None = None, replacement_rows: list[list[str]] | None = None) -> dict[str, Any]:
    """Apply a deterministic paragraph, list, or table replacement with audit history."""
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认；请先建立新的修订版本再修改")
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] == "export_pending":
        raise ValueError("当前批次已有修改，Word需重新导出后才能继续修改")
    if batch["status"] not in {"ready_for_review", "confirmed"}:
        raise ValueError("当前Word批次不能直接修改")
    _require_ai_recheck_passed(project_dir, manifest, batch)
    source = _require_recorded_source(project_dir, batch, manifest)
    if expected_source_sha256 != batch["source_sha256"]:
        raise ValueError("源稿已更新，请刷新页面后再提交修改")
    block = _editable_block(source, block_id)
    block_type = block["type"]
    if block_type == "paragraph":
        text = _require_nonempty_string(replacement_text, "替换正文")
        if block["text"] == text:
            raise ValueError("替换正文与当前内容一致")
        before, after = block["text"], text
        block["text"] = text
    elif block_type == "list":
        if not isinstance(replacement_items, list) or not replacement_items:
            raise ValueError("替换列表必须至少包含一项")
        items = [_require_nonempty_string(item, "替换列表项") for item in replacement_items]
        if block["items"] == items:
            raise ValueError("替换列表与当前内容一致")
        before, after = copy.deepcopy(block["items"]), items
        block["items"] = items
    else:
        if not isinstance(replacement_columns, list) or not replacement_columns:
            raise ValueError("替换表格必须包含表头")
        if not isinstance(replacement_rows, list):
            raise ValueError("替换表格行格式无效")
        columns = [_require_nonempty_string(item, "替换表头") for item in replacement_columns]
        rows: list[list[str]] = []
        for row in replacement_rows:
            if not isinstance(row, list) or len(row) != len(columns):
                raise ValueError("替换表格每行列数必须与表头一致")
            rows.append([_require_nonempty_string(item, "替换表格单元格") for item in row])
        if block["columns"] == columns and block["rows"] == rows:
            raise ValueError("替换表格与当前内容一致")
        before = {"columns": copy.deepcopy(block["columns"]), "rows": copy.deepcopy(block["rows"])}
        after = {"columns": columns, "rows": rows}
        block["columns"], block["rows"] = columns, rows
    record_id = f"direct-{_next_sequence(_safe_delivery_file(project_dir, HISTORY_DIR_NAME), 'direct'):04d}"
    updated = _write_source_and_mark_export_pending(project_dir, manifest, batch, source, record_id=record_id, kind="direct_edit", block_id=block_id, detail={"block_type": block_type, "before": before, "after": after})
    updated, event = _persist_event_and_manifest(project_dir, updated, "direct-edit", {"batch_id": batch_id, "record_id": record_id, "kind": "direct_edit"})
    return {"manifest": updated, "record_id": record_id, "source_sha256": batch["source_sha256"], "event": event}


def validate_ai_request(request: dict[str, Any]) -> None:
    _require_exact_keys(request, {"schema_version", "kind", "id", "project_id", "batch_id", "block_id", "source_sha256", "instruction", "status", "created_at", "updated_at"}, "AI修改请求")
    if request.get("schema_version") != SCHEMA_VERSION or request.get("kind") not in {"bid_delivery_ai_request", "bid_delivery_image_plan_ai_request"}:
        raise ValueError("AI修改请求版本不支持")
    _require_nonempty_string(request.get("id"), "AI修改请求ID")
    _require_nonempty_string(request.get("project_id"), "AI修改请求项目ID")
    _require_nonempty_string(request.get("batch_id"), "AI修改请求批次ID")
    if request.get("block_id") is not None:
        _require_nonempty_string(request.get("block_id"), "AI修改请求内容块ID")
    _require_sha256(request.get("source_sha256"), "AI修改请求源稿摘要")
    _require_nonempty_string(request.get("instruction"), "AI修改说明")
    if request.get("status") not in REQUEST_STATUSES:
        raise ValueError("AI修改请求状态不支持")
    _require_nonempty_string(request.get("created_at"), "AI修改请求创建时间")
    _require_nonempty_string(request.get("updated_at"), "AI修改请求更新时间")


def create_ai_request(project_dir: Path, batch_id: str, block_id: str | None, expected_source_sha256: str, instruction: str) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认；请先建立新的修订版本再提交修改")
    batch = _batch_by_id(manifest, batch_id)
    if batch["status"] == "export_pending":
        raise ValueError("当前批次已有修改，Word需重新导出后才能提交AI修改")
    if batch["status"] not in {"ready_for_review", "confirmed"}:
        raise ValueError("当前Word批次不能提交AI修改")
    _require_ai_recheck_passed(project_dir, manifest, batch)
    source = _require_recorded_source(project_dir, batch, manifest)
    if expected_source_sha256 != batch["source_sha256"]:
        raise ValueError("源稿已更新，请刷新页面后再提交AI修改")
    if block_id is not None:
        _editable_block(source, block_id)
    clean_instruction = _require_nonempty_string(instruction, "AI修改说明")
    request_id = f"request-{_next_sequence(_safe_delivery_file(project_dir, REQUESTS_DIR_NAME), 'request'):04d}"
    now = utc_now()
    request = {"schema_version": SCHEMA_VERSION, "kind": "bid_delivery_ai_request", "id": request_id, "project_id": manifest["project_id"], "batch_id": batch_id, "block_id": block_id, "source_sha256": batch["source_sha256"], "instruction": clean_instruction, "status": "pending", "created_at": now, "updated_at": now}
    validate_ai_request(request)
    was_confirmed = batch["status"] == "confirmed"
    if was_confirmed:
        _prepare_revision_filename(project_dir, batch)
        _archive_confirmation(_batch_confirmation_path(project_dir, batch), project_dir, f"batch-{batch['order']:02d}-confirmation-invalidated")
        batch["review_confirmation_sha256"] = None
    batch["status"] = "revision_pending"
    manifest["active_batch_id"] = batch_id
    manifest["status"] = "revision_pending"
    manifest["pending_request_count"] += 1
    validate_manifest(manifest, project_dir)
    atomic_write_json(_request_path(project_dir, request_id), request)
    updated, event = _persist_event_and_manifest(project_dir, manifest, "revision", {"batch_id": batch_id, "request_id": request_id})
    return {"manifest": updated, "request": request, "event": event}


def create_image_plan_ai_request(project_dir: Path, image_id: str, expected_source_sha256: str, instruction: str) -> dict[str, Any]:
    """Queue an AI rewrite for one confirmed image-plan record.

    This is intentionally separate from direct editing: a browser only records
    the request; the host claims it and supplies the replacement JSON.
    """
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认；请先建立新的修订版本再提交修改")
    workbook = manifest["image_plan_workbook"]
    if workbook["status"] == "export_pending":
        raise ValueError("图片规划已有修改，Excel需重新导出后才能提交AI修改")
    if workbook["status"] not in {"ready_for_review", "confirmed"}:
        raise ValueError("当前图片规划Excel不能提交AI修改")
    source_path = _safe_delivery_file(project_dir, workbook["source_path"])
    source = read_json(source_path)
    validate_image_plan_source(source, manifest, project_dir)
    if expected_source_sha256 != workbook["source_sha256"]:
        raise ValueError("图片规划已更新，请刷新页面后再提交AI修改")
    if not any(item.get("id") == image_id for item in source["images"]):
        raise ValueError("要修改的图片规划记录不存在")
    request_id = f"request-{_next_sequence(_safe_delivery_file(project_dir, REQUESTS_DIR_NAME), 'request'):04d}"
    now = utc_now()
    request = {"schema_version": SCHEMA_VERSION, "kind": "bid_delivery_image_plan_ai_request", "id": request_id, "project_id": manifest["project_id"], "batch_id": "image-plan", "block_id": image_id, "source_sha256": workbook["source_sha256"], "instruction": _require_nonempty_string(instruction, "AI修改说明"), "status": "pending", "created_at": now, "updated_at": now}
    validate_ai_request(request)
    atomic_write_json(_request_path(project_dir, request_id), request)
    workbook["status"] = "revision_pending"
    manifest["status"] = "revision_pending"
    manifest["pending_request_count"] += 1
    updated, event = _persist_event_and_manifest(project_dir, manifest, "revision", {"batch_id": "image-plan", "request_id": request_id, "kind": "image_plan_ai_request"})
    return {"manifest": updated, "request": request, "event": event}


def _load_request(project_dir: Path, request_id: str) -> dict[str, Any]:
    request = read_json(_request_path(project_dir, request_id))
    validate_ai_request(request)
    return request


def begin_ai_request(project_dir: Path, request_id: str) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    request = _load_request(project_dir, request_id)
    if request["kind"] == "bid_delivery_image_plan_ai_request":
        workbook = manifest["image_plan_workbook"]
        if request["project_id"] != manifest["project_id"] or request["status"] != "pending" or manifest["status"] != "revision_pending" or workbook["status"] != "revision_pending":
            raise ValueError("当前图片规划没有待处理的AI修改")
        if request["source_sha256"] != workbook["source_sha256"]:
            request["status"] = "superseded"; request["updated_at"] = utc_now(); atomic_write_json(_request_path(project_dir, request_id), request)
            manifest["pending_request_count"] -= 1; workbook["status"] = "export_pending"; manifest["status"] = "export_pending"; _write_manifest(project_dir, manifest)
            raise ValueError("AI修改请求对应的图片规划已变化，已自动失效")
        request["status"] = "applying"; request["updated_at"] = utc_now(); atomic_write_json(_request_path(project_dir, request_id), request)
        workbook["status"] = "regenerating"; manifest["status"] = "revising"; manifest["pending_request_count"] -= 1
        return {"manifest": _write_manifest(project_dir, manifest), "request": request}
    batch = _batch_by_id(manifest, request["batch_id"])
    if request["project_id"] != manifest["project_id"] or request["status"] != "pending":
        raise ValueError("AI修改请求不可处理")
    if manifest["status"] != "revision_pending" or batch["status"] != "revision_pending":
        raise ValueError("当前批次没有待处理的AI修改")
    if request["source_sha256"] != batch["source_sha256"]:
        request["status"] = "superseded"
        request["updated_at"] = utc_now()
        atomic_write_json(_request_path(project_dir, request_id), request)
        manifest["pending_request_count"] -= 1
        batch["status"] = "export_pending"
        manifest["status"] = "export_pending"
        _write_manifest(project_dir, manifest)
        raise ValueError("AI修改请求对应的源稿已变化，已自动失效")
    request["status"] = "applying"
    request["updated_at"] = utc_now()
    atomic_write_json(_request_path(project_dir, request_id), request)
    batch["status"] = "regenerating"
    manifest["status"] = "revising"
    manifest["pending_request_count"] -= 1
    return {"manifest": _write_manifest(project_dir, manifest), "request": request}


def list_ai_requests(project_dir: Path, batch_id: str | None = None) -> list[dict[str, Any]]:
    manifest = load_manifest(project_dir)
    records: list[dict[str, Any]] = []
    for path in sorted(_safe_delivery_file(project_dir, REQUESTS_DIR_NAME).glob("request-*.json")):
        request = read_json(path)
        validate_ai_request(request)
        if request["project_id"] != manifest["project_id"]:
            raise ValueError("AI修改请求项目不匹配")
        if batch_id is None or request["batch_id"] == batch_id:
            records.append(request)
    return records


def apply_ai_request_result(project_dir: Path, request_id: str, replacement_text: str) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    request = _load_request(project_dir, request_id)
    batch = _batch_by_id(manifest, request["batch_id"])
    if request["status"] != "applying" or manifest["status"] != "revising" or batch["status"] != "regenerating":
        raise ValueError("AI修改请求当前不能写入结果")
    source = _require_recorded_source(project_dir, batch, manifest)
    if request["source_sha256"] != batch["source_sha256"]:
        raise ValueError("AI修改请求源稿已变化，拒绝覆盖新版本")
    if request["block_id"] is None:
        raise ValueError("当前协议仅支持对指定正文段落写入AI修改结果")
    block = _editable_block(source, request["block_id"])
    text = _require_nonempty_string(replacement_text, "AI修改后的正文")
    kind = block["type"]
    if kind == "paragraph":
        before_value: Any = block["text"]
        block["text"] = text
    elif kind == "list":
        before_value = list(block["items"])
        items = [line.strip().lstrip("·•- ").strip() for line in text.splitlines() if line.strip()]
        if not items:
            raise ValueError("AI修改后的列表不能为空")
        block["items"] = items
    elif kind == "table":
        before_value = {"columns": list(block["columns"]), "rows": copy.deepcopy(block["rows"])}
        parsed = json.loads(text)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("columns"), list) or not isinstance(parsed.get("rows"), list):
            raise ValueError("AI修改后的表格内容必须是包含 columns 和 rows 的 JSON 对象")
        block["columns"] = [str(c) for c in parsed["columns"]]
        block["rows"] = [[str(cell) for cell in row] for row in parsed["rows"]]
    else:
        raise ValueError("不支持的内容块类型")
    result = {"schema_version": SCHEMA_VERSION, "kind": "bid_delivery_ai_result", "request_id": request_id, "project_id": manifest["project_id"], "batch_id": batch["id"], "block_id": request["block_id"], "before_source_sha256": batch["source_sha256"], "replacement_text": text, "created_at": utc_now()}
    atomic_write_json(_result_path(project_dir, request_id), result)
    request["status"] = "applied"
    request["updated_at"] = utc_now()
    atomic_write_json(_request_path(project_dir, request_id), request)
    updated = _write_source_and_mark_export_pending(project_dir, manifest, batch, source, record_id=f"ai-{request_id}", kind="ai_request", block_id=request["block_id"], detail={"request_id": request_id, "instruction": request["instruction"], "before_text": before_value, "after_text": text})
    return {"manifest": updated, "request": request, "result": result, "source_sha256": batch["source_sha256"]}


def image_plan_payload(project_dir: Path) -> dict[str, Any]:
    manifest = load_manifest(project_dir)
    workbook = manifest["image_plan_workbook"]
    if workbook["status"] not in {"ready_for_review", "export_pending", "confirmed"}:
        raise ValueError("图片规划Excel尚未导出")
    source_path = _safe_delivery_file(project_dir, workbook["source_path"])
    export_path = _safe_delivery_file(project_dir, workbook["export_path"])
    if not source_path.is_file() or not export_path.is_file():
        raise ValueError("图片规划结构化源稿或Excel文件不存在")
    if sha256_file(source_path) != workbook["source_sha256"]:
        raise ValueError("图片规划结构化源稿或Excel文件已变化，需要重新导出")
    if workbook["status"] != "export_pending" and sha256_file(export_path) != workbook["export_sha256"]:
        raise ValueError("图片规划结构化源稿或Excel文件已变化，需要重新导出")
    source = read_json(source_path)
    validate_image_plan_source(source, manifest, project_dir)
    return {
        "filename": workbook["filename"], "status": workbook["status"],
        "source_sha256": workbook["source_sha256"], "export_sha256": workbook["export_sha256"],
        "image_count": len(source["images"]), "visual_direction": source["visual_direction"],
        "cleanup_actions": source["cleanup_actions"], "images": source["images"],
        "read_only": workbook["status"] == "confirmed",
    }


def apply_image_plan_direct_edit(project_dir: Path, image_id: str, expected_source_sha256: str, replacement: dict[str, Any]) -> dict[str, Any]:
    """Save a deterministic delivery-stage Excel row edit.

    The edit remains local and marks only the XLSX for re-export.  It does not
    call a model or mutate the confirmed Stage-3 receipt.
    """
    manifest = load_manifest(project_dir)
    if manifest["status"] == "final_confirmed":
        raise ValueError("最终交付已确认；请先建立新的修订版本再修改")
    workbook = manifest["image_plan_workbook"]
    if workbook["status"] not in {"ready_for_review", "export_pending", "confirmed"}:
        raise ValueError("图片规划Excel尚未生成可编辑内容")
    was_confirmed = workbook["status"] == "confirmed"
    source_path = _safe_delivery_file(project_dir, workbook["source_path"])
    source = read_json(source_path)
    validate_image_plan_source(source, manifest, project_dir)
    if expected_source_sha256 != workbook["source_sha256"]:
        raise ValueError("图片规划已更新，请刷新页面后再提交修改")
    if not isinstance(replacement, dict):
        raise ValueError("图片规划修改内容必须是对象")
    editable = {"name", "type", "purpose", "core_nodes", "composition", "orientation", "is_chapter_overview", "placement_note", "ai_prompt"}
    if not replacement or set(replacement) - editable:
        raise ValueError("图片规划修改字段无效")
    image = next((item for item in source["images"] if item.get("id") == image_id), None)
    if image is None:
        raise ValueError("要编辑的图片规划记录不存在")
    before = copy.deepcopy(image)
    for key, value in replacement.items():
        if key == "placement_note":
            image["position"]["placement_note"] = _require_nonempty_string(value, "具体放置说明")
        elif key == "core_nodes":
            image[key] = _require_string_list(value, "核心节点")
        elif key == "is_chapter_overview":
            if not isinstance(value, bool):
                raise ValueError("是否章首总览图必须为布尔值")
            image[key] = value
        elif key == "ai_prompt":
            image[key] = _require_nonempty_string(value, "ai_prompt")
        else:
            image[key] = _require_nonempty_string(value, key)
    if "ai_prompt" not in replacement:
        image["ai_prompt"] = compose_ai_image_prompt(image, source.get("visual_direction") or {})
    if image == before:
        raise ValueError("图片规划修改内容与当前记录一致")
    validate_image_plan_source(source, manifest, project_dir)
    if was_confirmed:
        _archive_confirmation(_image_plan_confirmation_path(project_dir), project_dir, "image-plan-confirmation-invalidated")
    atomic_write_json(source_path, source)
    before_hash = workbook["source_sha256"]
    workbook["source_sha256"] = sha256_file(source_path)
    workbook["export_sha256"] = None
    workbook["status"] = "export_pending"
    if manifest["status"] in {"final_ready", "all_batches_confirmed"}:
        manifest["status"] = "all_batches_confirmed"
    record_id = f"image-plan-direct-{_next_sequence(_safe_delivery_file(project_dir, HISTORY_DIR_NAME), 'image-plan-direct'):04d}"
    _revision_record(project_dir, project_id=manifest["project_id"], record_id=record_id, kind="image_plan_direct_edit", batch_id="image-plan", block_id=image_id, before_source_sha256=before_hash, after_source_sha256=workbook["source_sha256"], detail={"before": before, "after": image})
    updated, event = _persist_event_and_manifest(project_dir, manifest, "direct-edit", {"batch_id": "image-plan", "record_id": record_id, "kind": "image_plan_direct_edit"})
    return {"manifest": updated, "record_id": record_id, "source_sha256": workbook["source_sha256"], "event": event}


def apply_image_plan_ai_request_result(project_dir: Path, request_id: str, replacement: dict[str, Any]) -> dict[str, Any]:
    """Apply one host-produced image-plan replacement, then require re-export."""
    manifest = load_manifest(project_dir)
    request = _load_request(project_dir, request_id)
    workbook = manifest["image_plan_workbook"]
    if request["kind"] != "bid_delivery_image_plan_ai_request" or request["status"] != "applying" or manifest["status"] != "revising" or workbook["status"] != "regenerating":
        raise ValueError("图片规划AI修改请求当前不能写入结果")
    source_path = _safe_delivery_file(project_dir, workbook["source_path"])
    source = read_json(source_path)
    validate_image_plan_source(source, manifest, project_dir)
    if request["source_sha256"] != workbook["source_sha256"]:
        raise ValueError("图片规划AI修改请求源稿已变化，拒绝覆盖新版本")
    image_id = request["block_id"]
    image = next((item for item in source["images"] if item.get("id") == image_id), None)
    if image is None or not isinstance(replacement, dict):
        raise ValueError("图片规划AI修改结果无效")
    editable = {"name", "type", "purpose", "core_nodes", "composition", "orientation", "is_chapter_overview", "placement_note", "ai_prompt"}
    if not replacement or set(replacement) - editable:
        raise ValueError("图片规划AI修改字段无效")
    before = copy.deepcopy(image)
    for key, value in replacement.items():
        if key == "placement_note": image["position"]["placement_note"] = _require_nonempty_string(value, "具体放置说明")
        elif key == "core_nodes": image[key] = _require_string_list(value, "核心节点")
        elif key == "is_chapter_overview":
            if not isinstance(value, bool): raise ValueError("是否章首总览图必须为布尔值")
            image[key] = value
        elif key == "ai_prompt":
            image[key] = _require_nonempty_string(value, "ai_prompt")
        else: image[key] = _require_nonempty_string(value, key)
    if "ai_prompt" not in replacement:
        image["ai_prompt"] = compose_ai_image_prompt(image, source.get("visual_direction") or {})
    validate_image_plan_source(source, manifest, project_dir)
    result = {"schema_version": SCHEMA_VERSION, "kind": "bid_delivery_image_plan_ai_result", "request_id": request_id, "project_id": manifest["project_id"], "image_id": image_id, "before_source_sha256": workbook["source_sha256"], "replacement": replacement, "created_at": utc_now()}
    atomic_write_json(_result_path(project_dir, request_id), result)
    atomic_write_json(source_path, source)
    before_hash = workbook["source_sha256"]
    workbook["source_sha256"] = sha256_file(source_path); workbook["export_sha256"] = None; workbook["status"] = "export_pending"
    request["status"] = "applied"; request["updated_at"] = utc_now(); atomic_write_json(_request_path(project_dir, request_id), request)
    record_id = f"ai-{request_id}"
    _revision_record(project_dir, project_id=manifest["project_id"], record_id=record_id, kind="image_plan_ai_request", batch_id="image-plan", block_id=image_id, before_source_sha256=before_hash, after_source_sha256=workbook["source_sha256"], detail={"request_id": request_id, "instruction": request["instruction"], "before": before, "after": image})
    manifest["status"] = "export_pending"
    return {"manifest": _write_manifest(project_dir, manifest), "request": request, "result": result, "source_sha256": workbook["source_sha256"]}

__all__ = [
    "SCRIPT_ROOT",
    "batch_reader_payload",
    "batch_validation_payload",
    "ai_recheck_payload",
    "_validated_word_check",
    "_final_inputs_ready",
    "final_delivery_payload",
    "_ai_recheck_overview",
    "delivery_overview_payload",
    "_revision_record",
    "_write_source_and_mark_export_pending",
    "_editable_block",
    "apply_direct_edit",
    "validate_ai_request",
    "create_ai_request",
    "create_image_plan_ai_request",
    "_load_request",
    "begin_ai_request",
    "list_ai_requests",
    "apply_ai_request_result",
    "image_plan_payload",
    "apply_image_plan_direct_edit",
    "apply_image_plan_ai_request_result",
]
