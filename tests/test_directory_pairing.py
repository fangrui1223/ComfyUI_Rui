import math
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

COMFY_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(COMFY_ROOT))
sys.path.insert(0, str(COMFY_ROOT / "custom_nodes"))

import nodes
from execution import CacheType, PromptExecutor
from ComfyUI_Rui import NODE_CLASS_MAPPINGS
from ComfyUI_Rui.rui_nodes.directory_pairing import (
    RuiImagePairLoopStart, RuiImagePairPlan, RuiImagePathReader, RuiTextFolderReader, RuiTextLinePicker,
)
from ComfyUI_Rui.rui_nodes.operations import RuiLightForEnd


class DirectoryPairingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def put_images(self, directory, *filenames):
        folder = self.root / directory
        folder.mkdir(parents=True, exist_ok=True)
        for filename in filenames:
            (folder / filename).touch()
        return folder

    def plan(self, match_mode="cycle_shorter", skip_a=0, skip_b=0):
        groups_a = RuiImagePathReader.execute(str(self.root / "A"), skip_a)[0]
        groups_b = RuiImagePathReader.execute(str(self.root / "B"), skip_b)[0]
        return RuiImagePairPlan.execute(groups_a, groups_b, match_mode).result

    def test_same_names_are_reserved_before_natural_order_fallback(self):
        for group in ("Set2", "Set10", "Shared"):
            self.put_images("A/" + group, "a.png")
        for group in ("Shared", "Zulu10", "Zulu2"):
            self.put_images("B/" + group, "b.png")

        pairs, total = self.plan()
        self.assertEqual(total, 3)
        self.assertEqual([(Path(pair.path_a).parent.name, Path(pair.path_b).parent.name) for pair in pairs],
                         [("Set2", "Zulu2"), ("Set10", "Zulu10"), ("Shared", "Shared")])

    def test_shorter_side_cycles_in_both_directions_and_resets_per_group(self):
        self.put_images("A/Set2", "a10.png", "a2.png", "a1.png", "a20.png", "notes.txt")
        self.put_images("B/Set2", "b2.png", "b1.png", "b3.png")
        self.put_images("A/Set10", "aa.png", "zz.png")
        self.put_images("B/Set10", "bb2.png", "bb1.png", "bb3.png")
        pairs, total = self.plan(skip_a=1, skip_b=1)
        self.assertEqual(total, 5)
        self.assertEqual([(Path(pair.path_a).name, Path(pair.path_b).name) for pair in pairs],
                         [("a1.png", "b1.png"), ("a2.png", "b2.png"), ("a10.png", "b1.png"),
                          ("aa.png", "bb1.png"), ("aa.png", "bb2.png")])
        self.assertEqual([pair.group_index for pair in pairs], [0, 0, 0, 1, 1])
        self.assertEqual([pair.group_item_index for pair in pairs], [0, 1, 2, 0, 1])
        self.assertEqual(RuiImagePairLoopStart.execute(pairs, start_index=4).result[-2:], (1, 1))

    def test_individual_file_and_flat_directory_pair_as_one_group_each(self):
        folder_a = self.put_images("A", "a.png", "unused.png")
        folder_b = self.put_images("B", "b2.JPG", "b1.png")
        groups_a = RuiImagePathReader.execute(str(folder_a / "a.png"), 1)[0]
        groups_b = RuiImagePathReader.execute(str(folder_b))[0]
        pairs, total = RuiImagePairPlan.execute(groups_a, groups_b).result
        self.assertEqual(total, 2)
        self.assertEqual([(Path(pair.path_a).name, Path(pair.path_b).name) for pair in pairs],
                         [("a.png", "b1.png"), ("a.png", "b2.JPG")])

    def test_unequal_group_counts_and_empty_side_are_errors(self):
        self.put_images("A/Set2", "a.png")
        self.put_images("B/Set2", "b.png")
        with self.assertRaisesRegex(ValueError, "A 区 1 组，B 区 2 组"):
            self.put_images("B/Set10", "b.png")
            self.plan()
        self.put_images("A/Set10", "a.png")
        with self.assertRaisesRegex(ValueError, r"Set2（0 张）.*Set2（1 张）"):
            self.plan(skip_a=1)
        with self.assertRaisesRegex(ValueError, "没有可配对"):
            self.plan(skip_a=1, skip_b=1)

    def test_strict_mode_requires_equal_image_counts_within_a_group(self):
        self.put_images("A", "a1.png", "a2.png")
        self.put_images("B", "b1.png")
        with self.assertRaisesRegex(ValueError, r"A（2 张）.*B（1 张）"):
            self.plan("strict_one_to_one")
        pairs, total = self.plan("strict_one_to_one", skip_a=1)
        self.assertEqual(total, 1)
        self.assertEqual(tuple(Path(path).name for path in pairs[0][:2]), ("a1.png", "b1.png"))
        for index in (-1, total):
            with self.assertRaisesRegex(ValueError, "超出范围"):
                RuiImagePairLoopStart.execute(pairs, index)

    def test_flat_images_are_assigned_in_natural_order_in_either_direction(self):
        flat = self.put_images("flat", "ref10.png", "ref2.png", "ref11.png")
        grouped = self.put_images("grouped", "root.png")
        self.put_images("grouped/Set10", "b1.png")
        self.put_images("grouped/Set2", "a10.png", "a2.png", "a11.png")
        flat_groups = RuiImagePathReader.execute(str(flat), 1)[0]
        grouped_images = RuiImagePathReader.execute(str(grouped))[0]
        pairs, total = RuiImagePairPlan.execute(flat_groups, grouped_images, "flat_by_folder").result
        self.assertEqual(total, 4)
        self.assertEqual([(Path(pair.path_a).name, Path(pair.path_b).name) for pair in pairs],
                         [("ref2.png", "a2.png"), ("ref2.png", "a10.png"),
                          ("ref2.png", "a11.png"), ("ref10.png", "b1.png")])
        reversed_pairs, reversed_total = RuiImagePairPlan.execute(grouped_images, flat_groups, "flat_by_folder").result
        self.assertEqual(reversed_total, total)
        self.assertEqual([pair.group_item_index for pair in pairs], [0, 1, 2, 0])
        self.assertEqual(reversed_pairs, tuple((b, a, group, index) for a, b, group, index in pairs))

    def test_flat_mode_requires_exact_counts_and_distinguishes_one_subfolder(self):
        self.put_images("A/Set2", "a.png")
        self.put_images("B", "ref2.png", "ref10.png")
        with self.assertRaisesRegex(ValueError, r"B 区有 2 张平铺图，A 区有 1 个一级子文件夹"):
            self.plan("flat_by_folder")
        pairs, total = self.plan("flat_by_folder", skip_b=1)
        self.assertEqual(total, 1)
        self.assertEqual(tuple(Path(path).name for path in pairs[0][:2]), ("a.png", "ref2.png"))
        with self.assertRaisesRegex(ValueError, r"B 区有 0 张平铺图，A 区有 1 个一级子文件夹"):
            self.plan("flat_by_folder", skip_b=2)
        with self.assertRaisesRegex(ValueError, "Set2.*没有可配对的图片"):
            self.plan("flat_by_folder", skip_a=1, skip_b=1)

    def test_flat_mode_rejects_two_flat_directories(self):
        self.put_images("A", "a.png")
        self.put_images("B", "b.png")
        with self.assertRaisesRegex(ValueError, "顺序匹配，少的一侧循环"):
            self.plan("flat_by_folder")

    def test_current_folder_only_cycles_direct_images_as_one_group(self):
        root_a = self.put_images("A", "a20.png", "a10.png", "a2.png", "notes.txt")
        root_b = self.put_images("B", "b.png")
        self.put_images("A/Set2", "ignored.png")
        self.put_images("B/Set3", "also_ignored.png")

        groups_a = RuiImagePathReader.execute(str(root_a), skip_last_n=1, current_folder_only=True)[0]
        groups_b = RuiImagePathReader.execute(str(root_b), current_folder_only=True)[0]
        pairs, total = RuiImagePairPlan.execute(groups_a, groups_b).result

        self.assertEqual(total, 2)
        self.assertEqual(pairs, (
            (str(root_a / "a2.png"), str(root_b / "b.png"), 0, 0),
            (str(root_a / "a10.png"), str(root_b / "b.png"), 0, 1),
        ))

    def test_current_folder_only_requires_direct_images(self):
        child = self.put_images("A/Set2", "a.png")
        with self.assertRaisesRegex(ValueError, "仅当前目录.*没有找到"):
            RuiImagePathReader.execute(str(child.parent), current_folder_only=True)

    def test_reader_rechecks_directory_structure_and_linked_paths(self):
        folder = self.put_images("A/Set2", "a.png")
        root = folder.parent
        initial = RuiImagePathReader.fingerprint_inputs(str(root), 0)
        self.put_images("A/Set10", "b.png")
        self.assertNotEqual(initial, RuiImagePathReader.fingerprint_inputs(str(root), 0))
        self.assertTrue(math.isnan(RuiImagePathReader.fingerprint_inputs(None, 0)))

    def test_group_number_does_not_advance_for_two_empty_folders(self):
        self.put_images("A/Set1")
        self.put_images("B/Set1")
        self.put_images("A/Set2", "a.png")
        self.put_images("B/Set2", "b.png")
        pairs, _ = self.plan()
        self.assertEqual(RuiImagePairLoopStart.execute(pairs, 0).result[-2:], (0, 0))

    def test_text_reader_selects_whole_files_in_natural_order(self):
        folder = self.put_images("prompts", "0.md")
        self.put_images("prompts/subfolder", "0.txt")
        for number in (10, 2, 1):
            (folder / f"{number}.txt").write_text(f"提示词 {number}\n第二行\n", encoding="utf-8-sig")
        texts = [RuiTextFolderReader.execute(str(folder), index)[0] for index in range(3)]
        self.assertEqual(texts, [f"提示词 {number}\n第二行\n" for number in (1, 2, 10)])
        with self.assertRaisesRegex(ValueError, "第 4 条.*共有 3 个"):
            RuiTextFolderReader.execute(str(folder), 3)

    def test_line_picker_prefers_upstream_text_and_ignores_empty_lines(self):
        path = self.root / "备用.txt"
        path.write_text("备用\n第二条", encoding="utf-8-sig")
        self.assertEqual(RuiTextLinePicker.execute(1, str(path))[0], "第二条")
        self.assertEqual(RuiTextLinePicker.execute(1, str(path), text="上游\r\n\r\n 高光 ")[0], "高光")
        with self.assertRaisesRegex(ValueError, "共有 0 条"):
            RuiTextLinePicker.execute(0, str(path), text="")
        with self.assertRaisesRegex(ValueError, "编号 2.*共有 2 条"):
            RuiTextLinePicker.execute(2, str(path))


class PairLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_executor_runs_each_pair_through_the_existing_loop_end(self):
        received = []

        class PairProbe:
            @classmethod
            def INPUT_TYPES(cls):
                return {"required": {
                    "path_a": ("STRING",), "path_b": ("STRING",), "index": ("INT",),
                    "text": ("STRING",), "direct": ("STRING",),
                }}

            RETURN_TYPES = ("INT",)
            FUNCTION = "record"

            def record(self, path_a, path_b, index, text, direct):
                received.append((index, Path(path_a).name, Path(path_b).name, text, direct))
                return (index,)

        server = SimpleNamespace(client_id=None, send_sync=lambda *args: None)
        executor = PromptExecutor(server, cache_type=CacheType.CLASSIC, cache_args={"ram": 0, "ram_inactive": 0})
        classes = {cls.__name__: cls for cls in
                   (RuiImagePathReader, RuiImagePairPlan, RuiImagePairLoopStart, RuiTextFolderReader,
                    RuiTextLinePicker, RuiLightForEnd, PairProbe)}
        self.assertTrue(all(name in NODE_CLASS_MAPPINGS for name in classes if name != "PairProbe"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            directories = {
                "A/Set2": ("a1.png", "a2.png"),
                "A/Set10": ("a3.png",),
                "B": ("b2.png", "b10.png"),
            }
            for area, filenames in directories.items():
                folder = root / area
                folder.mkdir(parents=True)
                for filename in filenames:
                    (folder / filename).touch()
            text_folder = root / "texts"
            text_folder.mkdir()
            (text_folder / "10.txt").write_text("第二组提示词", encoding="utf-8")
            (text_folder / "2.txt").write_text("第一组第一条\n\n第一组第二条", encoding="utf-8")
            direct_file = root / "common.txt"
            direct_file.write_text("通用第一条\n通用第二条", encoding="utf-8")
            prompt = {
                "a": {"class_type": "RuiImagePathReader", "inputs": {"source_path": str(root / "A"), "skip_last_n": 0}},
                "b": {"class_type": "RuiImagePathReader", "inputs": {"source_path": str(root / "B"), "skip_last_n": 0}},
                "plan": {"class_type": "RuiImagePairPlan", "inputs": {
                    "groups_a": ["a", 0], "groups_b": ["b", 0], "match_mode": "flat_by_folder",
                }},
                "start": {"class_type": "RuiImagePairLoopStart", "inputs": {"pair_plan": ["plan", 0], "start_index": 0}},
                "text": {"class_type": "RuiTextFolderReader", "inputs": {
                    "text_directory": str(text_folder), "index": ["start", 5],
                }},
                "group_line": {"class_type": "RuiTextLinePicker", "inputs": {
                    "index": ["start", 6], "file_path": "", "text": ["text", 0],
                }},
                "direct_line": {"class_type": "RuiTextLinePicker", "inputs": {
                    "index": ["start", 6], "file_path": str(direct_file),
                }},
                "probe": {"class_type": "PairProbe", "inputs": {
                    "path_a": ["start", 3], "path_b": ["start", 4], "index": ["start", 1],
                    "text": ["group_line", 0], "direct": ["direct_line", 0],
                }},
                "end": {"class_type": "RuiLightForEnd", "inputs": {
                    "flow": ["start", 0], "index": ["start", 1], "total": ["start", 2], "loop_done": ["probe", 0],
                }},
            }
            with patch.dict(nodes.NODE_CLASS_MAPPINGS, classes):
                await executor.execute_async(prompt, "rui-image-pair-loop-test", execute_outputs=["end"])
        self.assertTrue(executor.success, executor.status_messages)
        self.assertEqual(received, [
            (0, "a1.png", "b2.png", "第一组第一条", "通用第一条"),
            (1, "a2.png", "b2.png", "第一组第二条", "通用第二条"),
            (2, "a3.png", "b10.png", "第二组提示词", "通用第一条"),
        ])
