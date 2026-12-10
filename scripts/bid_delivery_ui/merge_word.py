#!/usr/bin/env python3
"""Deterministically merge all confirmed Stage4 Word batches into one DOCX.

Rather than concatenating binary OOXML packages (which frequently breaks styles,
heading levels, or relationship IDs), this module merges the verified structured
batch sources in batch order, deduplicates cross-batch context headings, renders
one clean formatted DOCX via ``export_word.document_from_source``, verifies that
it reopens cleanly, and publishes it to the authorized delivery output folder.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from docx import Document

try:
    from . import export_word, protocol
except ImportError:
    import export_word
    import protocol


MERGED_VALIDATION_FILENAME = "merged-word-validation.json"


def default_merged_filename(manifest: dict[str, Any]) -> str:
    raw_name = str(manifest.get("project_name", "")).strip()
    if not raw_name and manifest.get("word_batches"):
        first = str(manifest["word_batches"][0].get("output_filename", ""))
        raw_name = re.sub(r"[-_]?第\d+批(?:[-_].*)?\.docx$", "", first, flags=re.IGNORECASE)
        raw_name = re.sub(r"\.docx$", "", raw_name, flags=re.IGNORECASE)
    stem = re.sub(r'[\\/:*?"<>|]+', "-", raw_name).strip(" .-") or "投标文件"
    stem = re.sub(r"[-_]?第\d+批(?:[-_].*)?$", "", stem, flags=re.IGNORECASE).strip(" .-") or "投标文件"
    stem = stem[:120]
    return protocol._safe_filename(f"{stem}-完整合并版.docx", ".docx", "合并Word文件名")


def _chapter_key(chapter: dict[str, Any]) -> str:
    cid = str(chapter.get("id", "")).strip()
    if cid:
        return cid
    return f"{str(chapter.get('number', '')).strip()} {str(chapter.get('title', '')).strip()}".strip()


def combine_batch_sources(
    project_dir: Path,
    manifest: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Combine all confirmed batch structured sources in batch order."""
    batches = sorted(manifest["word_batches"], key=lambda item: int(item["order"]))
    if not batches:
        raise ValueError("当前项目没有可合并的 Word 批次")

    merged_chapters: list[dict[str, Any]] = []
    seen_chapter_ids: dict[str, dict[str, Any]] = {}
    merged_blocks: list[dict[str, Any]] = []
    seen_heading_keys: set[tuple[str, int, str, str]] = set()

    deduped_chapters = 0
    deduped_context_headings = 0
    total_planned_pages = 0
    source_digests: list[dict[str, Any]] = []

    for batch in batches:
        if batch.get("status") != "confirmed":
            raise ValueError(f"批次 {batch.get('id', '')} 尚未确认交付，不能合并 Word")
        protocol._require_batch_confirmation(project_dir, manifest, batch)
        source_path = protocol._safe_delivery_file(project_dir, batch["source_path"])
        if not source_path.is_file():
            raise ValueError(f"批次 {batch['id']} 缺少结构化源稿，无法合并")
        expected_source_sha = str(batch.get("source_sha256") or "").strip()
        if not expected_source_sha:
            raise ValueError(f"批次 {batch['id']} 缺少源稿摘要，无法合并")
        actual_sha = protocol.sha256_file(source_path)
        if actual_sha != expected_source_sha:
            raise ValueError(f"批次 {batch['id']} 源稿摘要与交付清单不一致，无法合并")
        export_path = protocol._safe_delivery_file(project_dir, batch["export_path"])
        expected_export_sha = str(batch.get("export_sha256") or "").strip()
        if not export_path.is_file() or not expected_export_sha or protocol.sha256_file(export_path) != expected_export_sha:
            raise ValueError(f"批次 {batch['id']} 已导出 Word 文件缺失或摘要不一致，无法合并")

        source = protocol.read_json(source_path)
        total_planned_pages += int(batch.get("planned_pages") or source.get("planned_pages") or 0)
        source_digests.append({
            "batch_id": batch["id"],
            "batch_order": int(batch["order"]),
            "source_sha256": actual_sha,
            "export_sha256": expected_export_sha,
        })

        batch_chapter_map: dict[str, str] = {}
        for chapter in source.get("chapters", []):
            key = _chapter_key(chapter)
            cid = str(chapter.get("id", "")).strip() or key
            if key in seen_chapter_ids:
                deduped_chapters += 1
                existing_chapter = seen_chapter_ids[key]
                existing_chapter["planned_pages"] = int(existing_chapter.get("planned_pages") or 0) + int(chapter.get("planned_pages") or 0)
                batch_chapter_map[cid] = existing_chapter["id"]
            else:
                copied = copy.deepcopy(chapter)
                copied["id"] = cid
                seen_chapter_ids[key] = copied
                merged_chapters.append(copied)
                batch_chapter_map[cid] = cid

        leading_context_zone = True
        for raw_block in source.get("blocks", []):
            block = copy.deepcopy(raw_block)
            orig_cid = str(block.get("chapter_id", "")).strip()
            mapped_cid = batch_chapter_map.get(orig_cid, orig_cid)
            block["chapter_id"] = mapped_cid
            kind = block.get("type")

            if kind == "page_break":
                if not merged_blocks or merged_blocks[-1].get("type") == "page_break":
                    continue
                merged_blocks.append(block)
                continue

            if kind == "heading":
                h_key = (
                    mapped_cid,
                    int(block.get("level", 2)),
                    str(block.get("number", "")).strip(),
                    str(block.get("title", "")).strip(),
                )
                if leading_context_zone and h_key in seen_heading_keys:
                    deduped_context_headings += 1
                    continue
                seen_heading_keys.add(h_key)
            else:
                leading_context_zone = False

            merged_blocks.append(block)

    while merged_blocks and merged_blocks[-1].get("type") == "page_break":
        merged_blocks.pop()

    for order_idx, block in enumerate(merged_blocks, 1):
        block["order"] = order_idx
        block["id"] = f"merged-block-{order_idx:05d}"

    merged_source = {
        "schema_version": protocol.SCHEMA_VERSION,
        "kind": "bid_delivery_merged_source",
        "project_id": manifest["project_id"],
        "project_name": manifest.get("project_name", ""),
        "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "planned_pages": max(1, total_planned_pages),
        "chapters": merged_chapters,
        "blocks": merged_blocks,
    }
    stats = {
        "batch_count": len(batches),
        "chapter_count": len(merged_chapters),
        "block_count": len(merged_blocks),
        "deduped_chapters": deduped_chapters,
        "deduped_context_headings": deduped_context_headings,
        "source_batches": source_digests,
    }
    return merged_source, stats


def validate_merged_docx(path: Path, merged_source: dict[str, Any]) -> dict[str, Any]:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        if "[Content_Types].xml" not in names or "word/document.xml" not in names:
            raise ValueError("合并后的 Word 文件结构无效")
    reopened = Document(path)
    heading_paragraphs = [
        p for p in reopened.paragraphs
        if p.style and re.fullmatch(r"Heading [1-6]", p.style.name or "")
    ]
    if not heading_paragraphs and merged_source["chapters"]:
        raise ValueError("合并后的 Word 文件缺少章节标题样式")
    return {
        "docx_package_valid": True,
        "docx_reopenable": True,
        "paragraph_count": len(reopened.paragraphs),
        "heading_count": len(heading_paragraphs),
        "table_count": len(reopened.tables),
        "image_placeholder_count": sum(1 for b in merged_source["blocks"] if b.get("type") == "image_placeholder"),
        "material_placeholder_count": sum(1 for b in merged_source["blocks"] if b.get("type") == "material_placeholder"),
    }


def merge_batch_words(
    project_dir: Path,
    *,
    output_filename: str | None = None,
) -> dict[str, Any]:
    """Merge all confirmed Word batches and publish the combined DOCX."""
    project_dir = project_dir.expanduser().resolve()
    manifest = protocol.load_manifest(project_dir)
    merged_source, stats = combine_batch_sources(project_dir, manifest)

    filename = (
        protocol._safe_filename(output_filename, ".docx", "合并Word文件名")
        if output_filename
        else default_merged_filename(manifest)
    )
    export_rel = f"{protocol.EXPORTS_DIR_NAME}/{filename}"
    internal_path = protocol._safe_delivery_file(project_dir, export_rel)
    internal_path.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(dir=internal_path.parent, prefix=f".{internal_path.name}.", suffix=".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        document = export_word.document_from_source(merged_source)
        document.save(tmp_path)
        checks = validate_merged_docx(tmp_path, merged_source)
        protocol._replace_with_retry(tmp_path, internal_path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    published = protocol.publish_confirmed_file(project_dir, manifest, internal_path, filename)
    merged_at = protocol.utc_now()

    result = {
        "schema_version": protocol.SCHEMA_VERSION,
        "kind": "bid_delivery_merged_word",
        "project_id": manifest["project_id"],
        "stage4_confirmation_sha256": manifest["stage4_confirmation_sha256"],
        "filename": filename,
        "export_path": export_rel,
        "export_sha256": published["sha256"],
        "delivery_output_path": published["path"],
        "delivery_output_sha256": published["sha256"],
        "batch_count": stats["batch_count"],
        "chapter_count": stats["chapter_count"],
        "block_count": stats["block_count"],
        "deduped_chapters": stats["deduped_chapters"],
        "deduped_context_headings": stats["deduped_context_headings"],
        "checks": checks,
        "merged_at": merged_at,
    }
    validation_path = protocol._safe_delivery_file(
        project_dir, f"{protocol.RESULTS_DIR_NAME}/{MERGED_VALIDATION_FILENAME}"
    )
    protocol.atomic_write_json(validation_path, result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="合并全部已确认批次生成完整标书 Word")
    parser.add_argument("project_dir", type=Path)
    parser.add_argument("--filename", default=None, help="可选自定义合并后的 .docx 文件名")
    args = parser.parse_args()
    try:
        result = merge_batch_words(args.project_dir, output_filename=args.filename)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, "merged_word": result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
