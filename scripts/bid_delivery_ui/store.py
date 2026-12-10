"""Constants, atomic storage, path helpers, and writing-rule snapshots for bid_delivery_ui."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import time
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

SCRIPT_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))

from bid_confirm_ui import server as confirm_ui
import rule_profiles


SCHEMA_VERSION = 1
DELIVERY_DIR_NAME = "bid_delivery"
MANIFEST_NAME = "manifest.json"
EVENTS_DIR_NAME = "events"
SOURCE_DIR_NAME = "source"
REQUESTS_DIR_NAME = "requests"
RESULTS_DIR_NAME = "results"
CONFIRMATIONS_DIR_NAME = "confirmations"
EXPORTS_DIR_NAME = "exports"
HISTORY_DIR_NAME = "history"
LOCK_NAME = "lock.json"

PROJECT_STATUSES = {
    "preparing",
    "generating",
    "ai_rechecking",
    "awaiting_batch_review",
    "revision_pending",
    "revising",
    "awaiting_next_batch",
    "all_batches_confirmed",
    "final_ready",
    "final_confirmed",
    "export_pending",
}
BATCH_STATUSES = {
    "pending",
    "generating",
    "ai_rechecking",
    "ready_for_review",
    "revision_pending",
    "regenerating",
    "confirmed",
    "export_pending",
}
WORKBOOK_STATUSES = {"pending", "generating", "ready_for_review", "revision_pending", "regenerating", "export_pending", "confirmed"}
EVENT_TYPES = {"revision", "direct-edit", "batch-confirmed", "image-plan-confirmed", "final-confirmed", "production-paused", "production-resumed"}
REQUEST_STATUSES = {"pending", "applying", "applied", "superseded"}
SOURCE_BLOCK_TYPES = {
    "heading",
    "paragraph",
    "list",
    "table",
    "image_placeholder",
    "material_placeholder",
    "page_break",
}
AI_RECHECK_STATUSES = {"running", "passed", "failed"}
AI_RECHECK_SEVERITIES = {"blocking", "warning", "info"}
AI_RECHECK_REQUIRED_SCOPE = {
    "writing_rules",
    "project_facts",
    "outline_scoring",
    "duplicate_control",
    "cross_batch_consistency",
    "word_export",
    "page_budget",
}
MAX_READER_BLOCKS = 80
PAGE_TOLERANCE = 0.10
ESTIMATED_PAGE_UNITS = 900
MAX_LEVEL3_PER_LEVEL2 = 7
MAX_LEVEL4_PER_LEVEL3 = 7
MIN_DEEP_SUPPORT_BLOCKS = 2
PAGE_CALIBRATION_FILE = "page-calibration.json"
REPLAN_ACTUAL_RATIO = 0.85
WRITING_RULES_FILE = "stage4-writing-rules.md"


def utc_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def canonical_json(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_data(data: Any) -> str:
    return hashlib.sha256(canonical_json(data)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return data


def _replace_with_retry(temp_path: Path, path: Path) -> None:
    # Windows readers and antivirus scanners can briefly deny replacement.
    for attempt in range(1, 9):
        try:
            os.replace(temp_path, path)
            return
        except OSError as exc:
            transient = (
                isinstance(exc, PermissionError)
                or exc.errno in {errno.EAGAIN, errno.EBUSY, errno.ETXTBSY}
                or getattr(exc, "winerror", None) in {32, 33}
            )
            if attempt == 8 or not transient:
                raise
            time.sleep(0.025 * attempt)


def atomic_write_json(path: Path, data: dict[str, Any], *, replace: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        if replace:
            _replace_with_retry(temp_path, path)
        else:
            os.link(temp_path, path)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def delivery_dir(project_dir: Path) -> Path:
    return project_dir / DELIVERY_DIR_NAME


def manifest_path(project_dir: Path) -> Path:
    return delivery_dir(project_dir) / MANIFEST_NAME


def event_dir(project_dir: Path) -> Path:
    return delivery_dir(project_dir) / EVENTS_DIR_NAME


def required_delivery_dirs(project_dir: Path) -> list[Path]:
    root = delivery_dir(project_dir)
    return [
        root,
        root / SOURCE_DIR_NAME,
        root / REQUESTS_DIR_NAME,
        root / RESULTS_DIR_NAME,
        root / CONFIRMATIONS_DIR_NAME,
        root / EXPORTS_DIR_NAME,
        root / HISTORY_DIR_NAME,
        root / EVENTS_DIR_NAME,
    ]


def ensure_delivery_dirs(project_dir: Path) -> None:
    for path in required_delivery_dirs(project_dir):
        path.mkdir(parents=True, exist_ok=True)


def writing_rules_path(project_dir: Path) -> Path:
    return delivery_dir(project_dir) / WRITING_RULES_FILE


def writing_rules_source_path() -> Path:
    return SCRIPT_ROOT.parent / "references" / WRITING_RULES_FILE


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        _replace_with_retry(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _read_writing_rules_source() -> tuple[bytes, str]:
    source_path = writing_rules_source_path()
    if not source_path.is_file():
        raise ValueError(f"缺少Stage4标书生成规则文件：{source_path}")
    data = source_path.read_bytes()
    if not data.strip():
        raise ValueError("Stage4标书生成规则文件为空")
    return data, hashlib.sha256(data).hexdigest()


def snapshot_writing_rules(project_dir: Path, expected_source_sha256: str | None = None, *, overwrite: bool = False, generation_rule: dict[str, Any] | None = None) -> dict[str, str]:
    """Materialize the base rules plus the selected local overlay."""
    selection = rule_profiles.default_selection() if generation_rule is None else rule_profiles.validate_selection(generation_rule)
    data, profile = rule_profiles.effective_rule_bytes(selection["id"])
    source_sha256 = profile["effective_sha256"]
    if expected_source_sha256 is not None and source_sha256 != expected_source_sha256:
        raise ValueError("Skill内Stage4标书生成规则已变化，不能继续使用旧授权")
    target = writing_rules_path(project_dir)
    if overwrite or not target.is_file() or sha256_file(target) != source_sha256:
        _atomic_write_bytes(target, data)
    project_sha256 = sha256_file(target)
    if project_sha256 != source_sha256:
        raise ValueError("项目内Stage4标书生成规则快照写入失败")
    return {
        "path": WRITING_RULES_FILE,
        "source_sha256": source_sha256,
        "project_sha256": project_sha256,
        "profile_id": profile["id"],
        "profile_sha256": profile["sha256"],
        "base_sha256": profile["base_sha256"],
    }


def _validate_writing_rules_metadata(project_dir: Path | None, metadata: Any) -> None:
    if not isinstance(metadata, dict):
        raise ValueError("Stage4标书生成规则状态无效")
    legacy_keys = {"path", "source_sha256", "project_sha256"}
    profile_keys = legacy_keys | {"profile_id", "profile_sha256", "base_sha256"}
    if set(metadata) != legacy_keys and set(metadata) != profile_keys:
        raise ValueError("Stage4标书生成规则状态 fields are invalid")
    if _require_relative_path(metadata.get("path"), "Stage4标书生成规则路径") != WRITING_RULES_FILE:
        raise ValueError("Stage4标书生成规则路径无效")
    _require_sha256(metadata.get("source_sha256"), "Skill标书生成规则摘要")
    _require_sha256(metadata.get("project_sha256"), "项目标书生成规则摘要")
    if set(metadata) == profile_keys:
        profile = rule_profiles.profile_descriptor(metadata.get("profile_id"))
        if metadata.get("profile_sha256") != profile["sha256"] or metadata.get("base_sha256") != profile["base_sha256"] or metadata.get("source_sha256") != profile["effective_sha256"]:
            raise ValueError("项目内Stage4规则配置已变化，请重新授权")
    if project_dir is not None:
        target = writing_rules_path(project_dir)
        if not target.is_file() or sha256_file(target) != metadata["project_sha256"]:
            raise ValueError("项目内Stage4标书生成规则缺失或已被替换，请重新初始化交付工作台")


def page_calibration_path(project_dir: Path) -> Path:
    return delivery_dir(project_dir) / RESULTS_DIR_NAME / PAGE_CALIBRATION_FILE


def load_page_calibration(project_dir: Path) -> dict[str, Any]:
    """Return the project-local WPS/source estimate ratio, if calibrated."""
    path = page_calibration_path(project_dir)
    if not path.is_file():
        return {"ratio": 1.0, "sample_count": 0, "samples": []}
    data = read_json(path)
    if data.get("kind") != "bid_delivery_page_calibration":
        raise ValueError("页数校准记录类型无效")
    ratio = data.get("ratio", 1.0)
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not math.isfinite(float(ratio)) or ratio <= 0:
        raise ValueError("页数校准比例无效")
    samples = data.get("samples", [])
    if not isinstance(samples, list):
        raise ValueError("页数校准样本无效")
    return {"ratio": float(ratio), "sample_count": len(samples), "samples": samples}


def record_page_calibration(project_dir: Path, manifest: dict[str, Any], batch: dict[str, Any], raw_estimated_pages: int, actual_pages: int) -> dict[str, Any]:
    """Persist a weighted project ratio from a real WPS observation."""
    if raw_estimated_pages <= 0:
        return load_page_calibration(project_dir)
    current = load_page_calibration(project_dir)
    samples = [sample for sample in current["samples"] if sample.get("batch_id") != batch["id"]]
    samples.append({
        "batch_id": batch["id"],
        "planned_pages": batch["planned_pages"],
        "estimated_pages": raw_estimated_pages,
        "actual_pages": actual_pages,
        "ratio": actual_pages / raw_estimated_pages,
        "recorded_at": utc_now(),
    })
    total_estimated = sum(float(sample.get("estimated_pages", 0)) for sample in samples)
    total_actual = sum(float(sample.get("actual_pages", 0)) for sample in samples)
    ratio = total_actual / total_estimated if total_estimated > 0 else 1.0
    calibration = {
        "schema_version": 1,
        "kind": "bid_delivery_page_calibration",
        "project_id": manifest["project_id"],
        "updated_at": utc_now(),
        "ratio": ratio,
        "sample_count": len(samples),
        "samples": samples,
    }
    atomic_write_json(page_calibration_path(project_dir), calibration)
    return {"ratio": ratio, "sample_count": len(samples), "samples": samples}


def _require_exact_keys(data: dict[str, Any], expected: set[str], label: str) -> None:
    if set(data) != expected:
        missing = sorted(expected - set(data))
        extra = sorted(set(data) - expected)
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if extra:
            details.append("unsupported " + ", ".join(extra))
        raise ValueError(f"{label} fields are invalid: " + "; ".join(details))


def _require_nonempty_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _require_sha256(value: Any, label: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{label} must be a SHA-256 string")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValueError(f"{label} must be a SHA-256 string") from exc
    return value


def _require_relative_path(value: Any, label: str) -> str:
    raw = _require_nonempty_string(value, label)
    path = PurePosixPath(raw)
    if path.is_absolute() or ".." in path.parts or raw.startswith("./"):
        raise ValueError(f"{label} must be a safe delivery-relative path")
    return raw


def _safe_filename(value: Any, suffix: str, label: str) -> str:
    raw = _require_nonempty_string(value, label)
    if Path(raw).name != raw or not raw.lower().endswith(suffix):
        raise ValueError(f"{label} must be a plain filename ending in {suffix}")
    return raw


def _next_revision_filename(filename: str) -> str:
    """Return the next audit/review filename while preserving the base name."""
    path = Path(filename)
    stem = path.stem
    match = re.match(r"^(.*)—审校版(\d+)$", stem)
    if match:
        base, number = match.groups()
        revision = int(number) + 1
    else:
        base, revision = stem, 1
    return f"{base}—审校版{revision}{path.suffix}"


def _require_positive_int(value: Any, label: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{label}必须是大于等于{minimum}的整数")
    return value


def _require_string_list(value: Any, label: str, *, allow_empty: bool = False) -> list[str]:
    if not isinstance(value, list) or (not allow_empty and not value):
        raise ValueError(f"{label}必须是{'可为空的' if allow_empty else '非空的'}文本列表")
    cleaned: list[str] = []
    for item in value:
        cleaned.append(_require_nonempty_string(item, label))
    return cleaned


def _batch_by_id(manifest: dict[str, Any], batch_id: str) -> dict[str, Any]:
    for batch in manifest["word_batches"]:
        if batch["id"] == batch_id:
            return batch
    raise ValueError("Word批次不存在")


def _safe_delivery_file(project_dir: Path, relative_path: str) -> Path:
    root = delivery_dir(project_dir).resolve()
    candidate = (root / PurePosixPath(relative_path)).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("交付文件路径越出项目目录")
    return candidate


def _delivery_output_dir(manifest: dict[str, Any]) -> Path:
    raw = str(manifest.get("delivery_output_dir", "")).strip()
    if not raw:
        raise ValueError("最终授权未设置交付物保存位置，请返回第04阶段重新授权")
    destination = Path(raw).expanduser()
    if not destination.is_absolute() or not destination.is_dir():
        raise ValueError("交付物保存位置当前不可用，请返回第04阶段重新选择")
    return destination.resolve()


def publish_confirmed_file(project_dir: Path, manifest: dict[str, Any], internal_path: Path, filename: str) -> dict[str, str]:
    """Copy a verified internal export to the user-authorized output folder."""
    destination = _delivery_output_dir(manifest)
    target = destination / _safe_filename(filename, Path(filename).suffix.lower(), "交付文件名")
    source_digest = sha256_file(internal_path)
    fd, tmp_name = tempfile.mkstemp(dir=destination, prefix=".bid-delivery-", suffix=".tmp")
    os.close(fd)
    staged_path = Path(tmp_name)
    try:
        shutil.copy2(internal_path, staged_path)
        if sha256_file(staged_path) != source_digest:
            raise ValueError("交付物保存后的文件校验不一致")
        _replace_with_retry(staged_path, target)
    except Exception:
        try:
            staged_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return {"path": str(target), "sha256": source_digest}


def _next_sequence(root: Path, prefix: str) -> int:
    highest = 0
    for path in root.glob(f"{prefix}-*.json"):
        # Keep the delivery runtime compatible with Python 3.8, which is
        # still bundled by some local AI hosts.
        suffix = path.stem[len(prefix) + 1:]
        if suffix.isdigit():
            highest = max(highest, int(suffix))
    return highest + 1


def _request_path(project_dir: Path, request_id: str) -> Path:
    return _safe_delivery_file(project_dir, f"{REQUESTS_DIR_NAME}/{request_id}.json")


def _result_path(project_dir: Path, request_id: str) -> Path:
    return _safe_delivery_file(project_dir, f"{RESULTS_DIR_NAME}/{request_id}-result.json")


def _history_path(project_dir: Path, record_id: str) -> Path:
    return _safe_delivery_file(project_dir, f"{HISTORY_DIR_NAME}/{record_id}.json")


def _batch_confirmation_path(project_dir: Path, batch: dict[str, Any]) -> Path:
    return _safe_delivery_file(project_dir, f"{CONFIRMATIONS_DIR_NAME}/batch-{batch['order']:02d}-confirmation.json")


def _final_confirmation_path(project_dir: Path) -> Path:
    return _safe_delivery_file(project_dir, f"{CONFIRMATIONS_DIR_NAME}/final-confirmation.json")


def _image_plan_confirmation_path(project_dir: Path) -> Path:
    return _safe_delivery_file(project_dir, f"{CONFIRMATIONS_DIR_NAME}/image-plan-confirmation.json")


def _ai_recheck_path(project_dir: Path, batch: dict[str, Any]) -> Path:
    return _safe_delivery_file(project_dir, f"{RESULTS_DIR_NAME}/ai-recheck-batch-{batch['order']:02d}.json")


def _archive_confirmation(path: Path, project_dir: Path, label: str) -> None:
    """Keep an invalidated receipt as an auditable history record."""
    if not path.exists():
        return
    root = _safe_delivery_file(project_dir, HISTORY_DIR_NAME)
    root.mkdir(parents=True, exist_ok=True)
    destination = root / f"{label}-{int(time.time() * 1000)}.json"
    os.replace(path, destination)


def _prepare_revision_filename(project_dir: Path, batch: dict[str, Any]) -> str:
    """Allocate an audit-version export name and retain the current export.

    The old confirmed file remains in the user output directory.  A copy in
    the new internal export path lets the strict manifest validator continue
    to read the in-progress revision until the AI writes and re-exports the
    replacement source.
    """
    old_filename = batch["output_filename"]
    new_filename = _next_revision_filename(old_filename)
    old_path = _safe_delivery_file(project_dir, batch["export_path"])
    new_path = _safe_delivery_file(project_dir, f"{EXPORTS_DIR_NAME}/{new_filename}")
    if old_path.is_file() and old_path != new_path:
        new_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old_path, new_path)
    batch["output_filename"] = new_filename
    batch["export_path"] = f"{EXPORTS_DIR_NAME}/{new_filename}"
    return new_filename


def _confirmation_digest(record: dict[str, Any]) -> str:
    unsigned = dict(record)
    unsigned.pop("confirmation_sha256", None)
    return sha256_data(unsigned)

__all__ = [
    "SCRIPT_ROOT",
    "SCHEMA_VERSION",
    "DELIVERY_DIR_NAME",
    "MANIFEST_NAME",
    "EVENTS_DIR_NAME",
    "SOURCE_DIR_NAME",
    "REQUESTS_DIR_NAME",
    "RESULTS_DIR_NAME",
    "CONFIRMATIONS_DIR_NAME",
    "EXPORTS_DIR_NAME",
    "HISTORY_DIR_NAME",
    "LOCK_NAME",
    "PROJECT_STATUSES",
    "BATCH_STATUSES",
    "WORKBOOK_STATUSES",
    "EVENT_TYPES",
    "REQUEST_STATUSES",
    "SOURCE_BLOCK_TYPES",
    "AI_RECHECK_STATUSES",
    "AI_RECHECK_SEVERITIES",
    "AI_RECHECK_REQUIRED_SCOPE",
    "MAX_READER_BLOCKS",
    "PAGE_TOLERANCE",
    "ESTIMATED_PAGE_UNITS",
    "MAX_LEVEL3_PER_LEVEL2",
    "MAX_LEVEL4_PER_LEVEL3",
    "MIN_DEEP_SUPPORT_BLOCKS",
    "PAGE_CALIBRATION_FILE",
    "REPLAN_ACTUAL_RATIO",
    "WRITING_RULES_FILE",
    "utc_now",
    "canonical_json",
    "sha256_data",
    "sha256_file",
    "read_json",
    "_replace_with_retry",
    "atomic_write_json",
    "delivery_dir",
    "manifest_path",
    "event_dir",
    "required_delivery_dirs",
    "ensure_delivery_dirs",
    "writing_rules_path",
    "writing_rules_source_path",
    "_atomic_write_bytes",
    "_read_writing_rules_source",
    "snapshot_writing_rules",
    "_validate_writing_rules_metadata",
    "page_calibration_path",
    "load_page_calibration",
    "record_page_calibration",
    "_require_exact_keys",
    "_require_nonempty_string",
    "_require_sha256",
    "_require_relative_path",
    "_safe_filename",
    "_next_revision_filename",
    "_require_positive_int",
    "_require_string_list",
    "_batch_by_id",
    "_safe_delivery_file",
    "_delivery_output_dir",
    "publish_confirmed_file",
    "_next_sequence",
    "_request_path",
    "_result_path",
    "_history_path",
    "_batch_confirmation_path",
    "_final_confirmation_path",
    "_image_plan_confirmation_path",
    "_ai_recheck_path",
    "_archive_confirmation",
    "_prepare_revision_filename",
    "_confirmation_digest",
]
