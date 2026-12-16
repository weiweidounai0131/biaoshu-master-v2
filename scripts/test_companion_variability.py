"""Exercise the free companion-bid workflow through its generators and validators."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from random import Random
from unittest.mock import patch

import build_stage3_recommendations as stage3
from bid_confirm_ui import server as confirm
from bid_confirm_ui.validators import validate_image_plan
from bid_delivery_ui import export_word, manifest, validators


SCRIPTS = Path(__file__).resolve().parent
FIXED_NOTE = "一级章节导语后、首个二级标题前"


def outline_node(number: str, order: int, children: list | None = None, pages: int = 0) -> dict:
    return {
        "id": f"node-{number}", "number": number, "title": f"内容 {number}",
        "level": number.count(".") + 1, "order": order, "pages": pages,
        "children": children or [],
    }


class CompanionVariabilityTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.data = self.project / confirm.DATA_DIR_NAME
        self.chapters = []
        for index, pages in enumerate((3, 12, 24, 55), 1):
            sections = [outline_node(f"{index}.1", 1, [outline_node(f"{index}.1.1", 1)]),
                        outline_node(f"{index}.2", 2, [outline_node(f"{index}.2.1", 1)])]
            self.chapters.append(outline_node(str(index), index, sections, pages))

    def run_script(self, name: str, *arguments: object) -> str:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / name), str(self.project), *map(str, arguments)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def receipt(self, stage: str, source: dict, data: dict, **fields: object) -> dict:
        receipt = {
            "schema_version": 1, "stage": stage, "status": "confirmed", "project_id": "variability-test",
            "source_sha256": confirm.sha256_data(source), "data": data, **fields,
        }
        receipt["confirmation_sha256"] = confirm.sha256_data(receipt)
        confirm.atomic_write_json(self.data / f"{stage}-confirmation.json", receipt)
        return receipt

    def prepare_inventory(self, tender_position: str | None = "companion") -> tuple[Path, dict, dict]:
        stage1_source = {
            "schema_version": 1, "stage": "stage1", "project_id": "variability-test",
            "project": {"project_name": "测试项目"}, "scoring": {},
            "formatting": {"target_pages": 3}, "boundaries": {},
        }
        fields = {"tender_position": tender_position} if tender_position else {}
        confirm.atomic_write_json(self.data / confirm.STAGE1_INPUT, stage1_source)
        stage1_receipt = self.receipt("stage1", stage1_source, stage1_source, **fields)
        parent = {"stage1_confirmation_sha256": stage1_receipt["confirmation_sha256"]}
        stage2_source = {
            "schema_version": 1, "stage": "stage2", "project_id": "variability-test", "target_pages": 3,
            "coverage": {"total": 0, "mapped": 0, "unmapped": []}, "chapters": self.chapters, **parent,
        }
        confirm.atomic_write_json(self.data / confirm.STAGE2_INPUT, stage2_source)
        stage2_receipt = self.receipt("stage2", stage2_source, {
            "chapters": self.chapters, "coverage": stage2_source["coverage"],
            "planned_pages": sum(chapter["pages"] for chapter in self.chapters),
        }, **parent)
        settings, images = [], []
        for chapter in self.chapters:
            number = chapter["number"]
            settings.append({"chapter_number": number, "overview_policy": "required", "overview_reason": "概览"})
            for order in range(1, 4 if chapter["children"] else 2):
                overview = order == 1
                images.append({
                    "id": f"image-{number}-{order}", "figure_no": f"图{number}-{order}", "order": order,
                    "anchor_heading_number": number if overview else f"{number}.1",
                    "placement_note": FIXED_NOTE, "name": f"表达 {number}-{order}",
                    "type": "章首总览图" if overview else "流程图", "purpose": "梳理执行步骤",
                    "core_nodes": ["准备", "验证"], "composition": "左右排列",
                    "orientation": "landscape", "is_chapter_overview": overview, "ai_prompt": "原始提示词",
                })
        inventory = {
            "schema_version": 1, "stage": "stage3-inventory", "project_id": "variability-test",
            "visual_direction": {"palette": "蓝色", "style": "线框", "background": "浅色", "density": "适中", "avoid": ["照片"]},
            "chapter_settings": settings, "images": images, "cleanup_actions": [],
        }
        path = self.project / "inventory.json"
        confirm.atomic_write_json(path, inventory)
        return path, inventory, stage2_receipt

    def authorize(self, tender_position: str | None = "companion") -> None:
        inventory_path, _, _ = self.prepare_inventory(tender_position)
        self.run_script("build_stage3_recommendations.py", inventory_path)
        source = confirm.read_json(self.data / confirm.STAGE3_INPUT)
        stage3_data = {key: source[key] for key in ("visual_direction", "chapter_settings", "images", "cleanup_actions")}
        stage3_receipt = self.receipt("stage3", source, stage3_data, stage2_confirmation_sha256=source["stage2_confirmation_sha256"])
        self.run_script("build_stage4_recommendations.py")
        source = confirm.read_json(self.data / confirm.STAGE4_INPUT)
        delivery = dict(source["delivery"], delivery_output_dir=str(self.project))
        self.receipt("stage4", source, delivery, stage3_confirmation_sha256=stage3_receipt["confirmation_sha256"])

    def test_version(self) -> None:
        version = confirm.read_json(SCRIPTS.parent / "skill-version.json")
        self.assertEqual((version["version"], version["updated_at"]), ("0.2.1", "2026-12-16"))

    def test_stage1_uses_position_specific_heading_guidance(self) -> None:
        intake = {"project_id": "variability-test"}
        confirm.atomic_write_json(self.data / confirm.INTAKE_INPUT, intake)
        for position in ("main", "companion"):
            with self.subTest(position=position):
                self.receipt("intake", intake, {}, tender_position=position)
                self.run_script("build_stage1_recommendations.py")
                formatting = confirm.read_json(self.data / confirm.STAGE1_INPUT)["formatting"]
                self.assertEqual(formatting["max_heading_level"], 6)
                if position == "main":
                    self.assertEqual(formatting["heading_style"], "全部标题加粗、文字颜色为黑色，无首行缩进，段前间距10磅；标题层级按内容自然拆分，最多六级。")
                else:
                    self.assertIn("内容少的章节最多到三级，中等章节到四至五级，内容丰富的章节按需展开到六级", formatting["heading_style"])

    def test_stage3_randomizes_same_chapter_anchors_notes_and_figure_numbers(self) -> None:
        self.assertEqual(stage3.companion_visual_direction()["selection_mode"], "companion-random")
        path, inventory, stage2_receipt = self.prepare_inventory()
        self.run_script("build_stage3_recommendations.py", path)
        plan = confirm.read_json(self.data / confirm.STAGE3_INPUT)
        validate_image_plan(plan, stage2_receipt)
        self.assertEqual(plan["visual_direction"]["placement_mode"], "companion-random")
        self.assertEqual({image["id"] for image in plan["images"]}, {image["id"] for image in inventory["images"]})
        settings = {item["chapter_number"]: item for item in plan["chapter_settings"]}
        self.assertIn(sum(item["overview_policy"] == "exempt" for item in settings.values()), (2, 3))
        by_number, _ = stage3.outline_indexes(self.chapters)
        rank = {number: index for index, number in enumerate(by_number)}
        for number, setting in settings.items():
            images = [image for image in plan["images"] if image["chapter_number"] == number]
            self.assertEqual([image["order"] for image in images], [1, 2, 3])
            self.assertEqual([image["figure_no"] for image in images], [f"图{number}-{i}" for i in (1, 2, 3)])
            anchors = [image["position"]["outline_number"] for image in images]
            self.assertEqual(anchors, sorted(anchors, key=rank.get))
            self.assertEqual(len(set(anchors)), 3)
            self.assertEqual(len({image["position"]["placement_note"] for image in images}), 3)
            for image, anchor in zip(images, anchors):
                note = image["position"]["placement_note"]
                self.assertNotEqual(note, FIXED_NOTE)
                self.assertIn(note, image["ai_prompt"])
                self.assertIn(f"{anchor} {by_number[anchor]['title']}", image["ai_prompt"])
                self.assertIn(f"生成一张中文{image['type']}", image["ai_prompt"])
                if image["id"].endswith("-1"):
                    retained = setting["overview_policy"] == "required"
                    self.assertEqual(image["is_chapter_overview"], retained)
                    self.assertEqual(image["type"], "章首总览图" if retained else "流程图")
                    self.assertEqual(anchor == number, retained)
                if not image["is_chapter_overview"]:
                    self.assertIn(by_number[anchor]["level"], (2, 3))
                    self.assertTrue(anchor.startswith(f"{number}."))
                    self.assertNotEqual(anchor, f"{number}.1")

    def test_stage3_preserves_inventory_positions_when_requested_or_main(self) -> None:
        for position, options in (("main", ()), ("companion", ("--no-randomize-placement",))):
            with self.subTest(position=position):
                path, inventory, stage2_receipt = self.prepare_inventory(position)
                self.run_script("build_stage3_recommendations.py", path, *options)
                plan = confirm.read_json(self.data / confirm.STAGE3_INPUT)
                validate_image_plan(plan, stage2_receipt)
                self.assertNotIn("placement_mode", plan["visual_direction"])
                for original, planned in zip(inventory["images"], plan["images"]):
                    self.assertEqual(planned["position"]["outline_number"], original["anchor_heading_number"])
                    self.assertEqual(planned["position"]["placement_note"], FIXED_NOTE)
                    for key in ("id", "figure_no", "order", "type", "is_chapter_overview", "ai_prompt"):
                        self.assertEqual(planned[key], original[key])

    def test_stage3_handles_single_chapter_and_legacy_root_without_sections(self) -> None:
        self.chapters = self.chapters[:1]
        path, _, stage2_receipt = self.prepare_inventory()
        self.run_script("build_stage3_recommendations.py", path, "--no-randomize-placement")
        original = confirm.read_json(self.data / confirm.STAGE3_INPUT)
        policies = set()
        for seed in (0, 1):
            plan = deepcopy(original)
            by_number, _ = stage3.outline_indexes(self.chapters)
            with patch.object(stage3.secrets, "SystemRandom", return_value=Random(seed)):
                stage3.apply_companion_image_placement_variation(plan["images"], plan["chapter_settings"], by_number, plan["visual_direction"])
            validate_image_plan(plan, stage2_receipt)
            policies.add(plan["chapter_settings"][0]["overview_policy"])
        self.assertEqual(policies, {"required", "exempt"})

        self.chapters[0]["children"] = []
        path, _, stage2_receipt = self.prepare_inventory()
        self.run_script("build_stage3_recommendations.py", path)
        plan = confirm.read_json(self.data / confirm.STAGE3_INPUT)
        validate_image_plan(plan, stage2_receipt)
        self.assertTrue(plan["images"][0]["is_chapter_overview"])
        self.assertEqual(plan["images"][0]["position"]["outline_number"], "1")
        self.assertNotEqual(plan["images"][0]["position"]["placement_note"], FIXED_NOTE)

    def test_manifest_uses_confirmed_weight_and_keeps_profile_on_init_resume(self) -> None:
        self.authorize()
        built = manifest.build_delivery_manifest(self.project)
        validators.validate_manifest(built)
        self.assertEqual(built["tender_position"], "companion")
        profile = built["companion_profile"]
        self.assertEqual(profile["heading_depth_mode"], "content-weighted-random-3-to-6")
        self.assertEqual(profile["image_placement_mode"], "companion-random")
        self.assertEqual(set(profile["chapter_max_heading_levels"]), {chapter["id"] for chapter in self.chapters})
        thin, light, medium, thick = [profile["chapter_max_heading_levels"][chapter["id"]] for chapter in self.chapters]
        self.assertEqual((thin, thick), (3, 6))
        self.assertIn(light, (3, 4))
        self.assertIn(medium, (4, 5))

        invalid = deepcopy(built)
        invalid["companion_profile"]["chapter_max_heading_levels"]["node-1"] = 7
        with self.assertRaisesRegex(ValueError, "标题层级上限必须为3至6"):
            validators.validate_manifest(invalid)

        with ThreadPoolExecutor(max_workers=2) as executor:
            starts = [executor.submit(self.run_script, "bid_delivery_ui/server.py", "--init") for _ in range(2)]
            stdout, concurrent = [json.loads(start.result()) for start in starts]
        self.assertEqual({stdout["created"], concurrent["created"]}, {False, True})
        self.assertEqual(stdout["companion_profile"], concurrent["companion_profile"])
        self.assertEqual(stdout["tender_position"], "companion")
        self.assertEqual(stdout["companion_profile"], validators.load_manifest(self.project)["companion_profile"])
        resumed = json.loads(self.run_script("bid_delivery_ui/server.py", "--init"))
        self.assertFalse(resumed["created"])
        self.assertEqual(resumed["companion_profile"], stdout["companion_profile"])

    def test_outline_counts_affect_weight_and_similar_chapters_still_vary(self) -> None:
        fewer, more = deepcopy(self.chapters[:2])
        fewer["pages"] = more["pages"] = 29
        fewer["children"].pop()
        levels = manifest._build_companion_profile([fewer, more])["chapter_max_heading_levels"]
        self.assertIn(levels[fewer["id"]], (4, 5))
        self.assertEqual(levels[more["id"]], 6)
        for pages in (2, 12, 24, 55):
            with self.subTest(pages=pages):
                for chapter in self.chapters:
                    chapter["pages"] = pages
                levels = manifest._build_companion_profile(self.chapters)["chapter_max_heading_levels"]
                self.assertGreater(len(set(levels.values())), 1)
                self.assertTrue(all(3 <= cap <= 6 for cap in levels.values()))
                if pages == 2:
                    self.assertEqual(sorted(levels.values()), [3, 3, 3, 4])

    def test_batch_source_enforces_caps_and_reports_warnings_in_word_validation(self) -> None:
        self.authorize()
        delivery, _ = validators.initialize_delivery(self.project)
        batch = delivery["word_batches"][0]
        source = {
            "schema_version": 1, "kind": "bid_delivery_source", "project_id": delivery["project_id"],
            "stage4_confirmation_sha256": delivery["stage4_confirmation_sha256"],
            "writing_rules_sha256": delivery["writing_rules"]["project_sha256"],
            "batch_id": batch["id"], "batch_order": batch["order"], "source_version": 1,
            "generated_at": "2026-12-10", "updated_at": "2026-12-10",
            "planned_pages": batch["planned_pages"], "actual_pages": None,
            "chapters": [dict({key: node[key] for key in ("id", "number", "title", "level")}, order=index)
                         for index, node in enumerate(self.chapters, 1)],
            "blocks": [],
        }

        def add_block(chapter_id: str, block_type: str, **fields: object) -> None:
            order = len(source["blocks"]) + 1
            source["blocks"].append({"id": f"block-{order}", "order": order, "type": block_type,
                                     "chapter_id": chapter_id, **fields})

        for chapter in self.chapters:
            depth = 6 if chapter["number"] == "4" else 3
            number = chapter["number"]
            for level in range(2, depth + 1):
                number += ".1"
                add_block(chapter["id"], "heading", level=level, number=number, title="实施要求")
            for text in ("核实已登记的实施条件。", "对照检查结果记录处置情况。"):
                add_block(chapter["id"], "paragraph", text=text)

        validators.validate_batch_source(source, delivery, batch)
        path = self.project / "preview.docx"
        export_word.document_from_source(source).save(path)
        metrics = export_word.validate_docx(path, source, manifest=delivery)["checks"]["structure"]
        self.assertEqual(metrics["heading_counts"]["6"], 1)
        self.assertFalse(any("1.1.1未设置四级标题" in warning for warning in metrics["warnings"]))
        self.assertTrue(any("3.1.1未设置四级标题" in warning for warning in metrics["warnings"]))

        invalid = deepcopy(source)
        invalid["blocks"].insert(2, {"id": "over-cap", "type": "heading", "chapter_id": "node-1",
                                     "level": 4, "number": "1.1.1.1", "title": "超限标题"})
        for index, block in enumerate(invalid["blocks"], 1):
            block["order"] = index
        with self.assertRaisesRegex(ValueError, "陪标模式第1章标题层级超限.*本章上限为3级"):
            validators.validate_batch_source(invalid, delivery, batch)
        for position in (None, "main", "companion"):
            legacy = {key: value for key, value in delivery.items() if key not in ("tender_position", "companion_profile")}
            if position:
                legacy["tender_position"] = position
            validators.validate_manifest(legacy, self.project)
            validators.validate_batch_source(invalid, legacy, batch)
            self.assertTrue(any("1.1.1未设置四级标题" in warning
                                for warning in validators.source_structure_metrics(source, legacy)["warnings"]))

    def test_missing_tender_position_defaults_to_main(self) -> None:
        self.authorize(tender_position=None)
        stdout = json.loads(self.run_script("bid_delivery_ui/server.py", "--init"))
        self.assertEqual(stdout["tender_position"], "main")
        self.assertNotIn("companion_profile", stdout)


if __name__ == "__main__":
    unittest.main()
