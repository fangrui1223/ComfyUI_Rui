import ctypes
import os
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import NamedTuple

from comfy_api.latest import io

from .operations import _directory_stamp


ImageGroups = io.Custom("RUI_IMAGE_PATH_GROUPS")
PairPlan = io.Custom("RUI_IMAGE_PAIR_PLAN")
FlowControl = io.Custom("FLOW_CONTROL")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
PAIR_MODES = ["cycle_shorter", "strict_one_to_one", "flat_by_folder"]


@dataclass(frozen=True)
class GroupedImagePaths:
    root: Path
    folders: dict[Path, tuple[str, ...]]


class ImagePair(NamedTuple):
    path_a: str
    path_b: str
    group_index: int
    group_item_index: int


def _sort_paths(paths):
    if os.name == "nt":
        compare_names = ctypes.windll.shlwapi.StrCmpLogicalW
        compare_names.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
        compare_names.restype = ctypes.c_int

        def compare(left, right):
            order = compare_names(left.name, right.name)
            return order or ((left.name > right.name) - (left.name < right.name))

        return sorted(paths, key=cmp_to_key(compare))

    def natural_key(path):
        parts = re.split(r"([0-9]+)", path.name.casefold())
        return [int(part) if i % 2 else part for i, part in enumerate(parts)], path.name

    return sorted(paths, key=natural_key)


def _images(folder):
    return _sort_paths(path for path in folder.iterdir() if path.suffix.lower() in IMAGE_EXTENSIONS and path.is_file())


def _match_flat_by_folder(groups_a, groups_b):
    subfolders_a = {folder: images for folder, images in groups_a.folders.items() if folder != groups_a.root}
    subfolders_b = {folder: images for folder, images in groups_b.folders.items() if folder != groups_b.root}
    if not subfolders_a and not subfolders_b:
        raise ValueError("两侧都是平铺目录。请在组内匹配方式选择「顺序匹配，少的一侧循环」。")
    if subfolders_a and subfolders_b:
        raise ValueError("平铺图按组分配需要一侧为平铺图片，另一侧含一级子文件夹。")

    flat_is_a = not subfolders_a
    if flat_is_a:
        flat_paths, subfolders = groups_a, subfolders_b
        flat_area, grouped_area = "A", "B"
    else:
        flat_paths, subfolders = groups_b, subfolders_a
        flat_area, grouped_area = "B", "A"

    references = flat_paths.folders[flat_paths.root]
    if len(references) != len(subfolders):
        raise ValueError(
            f"平铺图按组分配数量不符：{flat_area} 区有 {len(references)} 张平铺图，"
            f"{grouped_area} 区有 {len(subfolders)} 个一级子文件夹。"
            "跳过末尾图片后，两个数量必须相同。"
        )

    pairs = []
    for group_index, (reference, (folder, images)) in enumerate(zip(references, subfolders.items())):
        if not images:
            raise ValueError(f"{grouped_area} 区子文件夹「{folder.name}」没有可配对的图片。")
        if flat_is_a:
            pairs.extend(ImagePair(reference, image, group_index, index) for index, image in enumerate(images))
        else:
            pairs.extend(ImagePair(image, reference, group_index, index) for index, image in enumerate(images))
    return pairs


class RuiImagePathReader(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="RuiImagePathReader",
            display_name="Rui Image Path Reader",
            category="Rui/Batch",
            inputs=[
                io.String.Input("source_path", default=""),
                io.Int.Input("skip_last_n", default=0, min=0, max=1000000),
                io.Boolean.Input("current_folder_only", default=False, optional=True),
            ],
            outputs=[ImageGroups.Output("image_groups")],
        )

    @classmethod
    def fingerprint_inputs(cls, source_path, skip_last_n, current_folder_only=False):
        if source_path is None or current_folder_only is None:
            return float("NaN")
        return _directory_stamp(os.path.expanduser(source_path.strip()), include_subfolders=not current_folder_only)

    @classmethod
    def execute(cls, source_path, skip_last_n=0, current_folder_only=False):
        path = Path(source_path.strip()).expanduser()
        if not source_path.strip() or not path.exists():
            raise ValueError(f"找不到图片或目录：{source_path!r}")
        if skip_last_n < 0:
            raise ValueError("跳过末尾张数不能小于 0。")

        path = path.absolute()
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
            return io.NodeOutput(GroupedImagePaths(path.parent, {path.parent: (str(path),)}))
        if not path.is_dir():
            raise ValueError(f"不支持的图片文件：{path}")

        root_images = _images(path)
        groups = {}
        if current_folder_only:
            if not root_images:
                raise ValueError(f"「仅当前目录」没有找到可读取的图片：{path}")
        else:
            groups = {folder: _images(folder) for folder in path.iterdir() if folder.is_dir()}
        if root_images or not groups:
            groups[path] = root_images

        result = {}
        for folder in _sort_paths(groups):
            images = groups[folder]
            if skip_last_n:
                images = images[:-skip_last_n]
            result[folder] = tuple(map(str, images))
        return io.NodeOutput(GroupedImagePaths(path, result))


class RuiImagePairPlan(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="RuiImagePairPlan",
            display_name="Rui Image Pair Plan",
            category="Rui/Batch",
            inputs=[
                ImageGroups.Input("groups_a"),
                ImageGroups.Input("groups_b"),
                io.Combo.Input("match_mode", options=PAIR_MODES, default=PAIR_MODES[0]),
            ],
            outputs=[PairPlan.Output("pair_plan"), io.Int.Output("total")],
        )

    @classmethod
    def execute(cls, groups_a, groups_b, match_mode="cycle_shorter"):
        if match_mode not in PAIR_MODES:
            raise ValueError(f"不支持的匹配方式：{match_mode!r}")
        if match_mode == "flat_by_folder":
            pairs = _match_flat_by_folder(groups_a, groups_b)
            return io.NodeOutput(tuple(pairs), len(pairs))

        groups_a, groups_b = groups_a.folders, groups_b.folders
        if len(groups_a) != len(groups_b):
            raise ValueError(
                f"A、B 组数必须相同，当前 A 区 {len(groups_a)} 组，B 区 {len(groups_b)} 组。"
            )
        # Reserve all same-name matches before assigning any of the remaining folders.
        named_b = defaultdict(deque)
        unmatched_b = dict.fromkeys(groups_b)
        for folder_b in groups_b:
            named_b[os.path.normcase(folder_b.name)].append(folder_b)
        matches = {}
        for folder_a in groups_a:
            candidates = named_b.get(os.path.normcase(folder_a.name))
            if candidates:
                folder_b = candidates.popleft()
                matches[folder_a] = folder_b
                del unmatched_b[folder_b]

        pairs = []
        group_index = 0
        fallback_b = iter(unmatched_b)
        for folder_a, images_a in groups_a.items():
            folder_b = matches[folder_a] if folder_a in matches else next(fallback_b)
            images_b = groups_b[folder_b]
            count_a, count_b = len(images_a), len(images_b)
            if not count_a and not count_b:
                continue
            if not count_a or not count_b or (match_mode == "strict_one_to_one" and count_a != count_b):
                raise ValueError(
                    f"无法配对 A 组 {folder_a.name}（{count_a} 张）与 B 组 {folder_b.name}（{count_b} 张）。"
                    "请检查图片数量和跳过末尾张数。"
                )
            for index in range(max(count_a, count_b)):
                pairs.append(ImagePair(images_a[index % count_a], images_b[index % count_b], group_index, index))
            group_index += 1

        if not pairs:
            raise ValueError("没有可配对的图片，请检查目录和跳过末尾张数。")
        return io.NodeOutput(tuple(pairs), len(pairs))


class RuiImagePairLoopStart(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="RuiImagePairLoopStart",
            display_name="Rui Image Pair Loop Start",
            category="Rui/Flow",
            inputs=[
                PairPlan.Input("pair_plan"),
                io.Int.Input("start_index", default=0, min=0, max=1000000),
            ],
            outputs=[
                FlowControl.Output("flow_control"),
                io.Int.Output("current_index"),
                io.Int.Output("total"),
                io.String.Output("image_path_a"),
                io.String.Output("image_path_b"),
                io.Int.Output("group_index"),
                io.Int.Output("group_item_index"),
            ],
        )

    @classmethod
    def execute(cls, pair_plan, start_index=0):
        total = len(pair_plan)
        if not 0 <= start_index < total:
            raise ValueError(f"配对编号 {start_index} 超出范围。有效范围为 0–{total - 1}。")
        return io.NodeOutput("stub", start_index, total, *pair_plan[start_index])


def _text_files(folder):
    return _sort_paths(path for path in folder.iterdir() if path.suffix.lower() == ".txt" and path.is_file())


def _read_txt(path):
    try:
        return path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(f"请将提示词文件「{path.name}」保存为 UTF-8 编码。") from error


class RuiTextFolderReader(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="RuiTextFolderReader",
            display_name="Rui Read Text by Index",
            category="Rui/Text",
            inputs=[
                io.String.Input("text_directory", default=""),
                io.Int.Input("index", default=0, min=0, max=1000000, force_input=True),
            ],
            outputs=[io.String.Output("text")],
        )

    @classmethod
    def fingerprint_inputs(cls, text_directory, index):
        if text_directory is None:
            return float("NaN")
        folder = Path(text_directory.strip()).expanduser()
        if not text_directory.strip() or not folder.is_dir():
            return ()
        return tuple((path.name, path.stat().st_mtime_ns) for path in _text_files(folder))

    @classmethod
    def execute(cls, text_directory, index):
        folder = Path(text_directory.strip()).expanduser()
        if not text_directory.strip() or not folder.is_dir():
            raise ValueError(f"找不到提示词目录：{text_directory!r}")
        files = _text_files(folder)
        if not 0 <= index < len(files):
            raise ValueError(f"找不到第 {index + 1} 条提示词，目录中共有 {len(files)} 个 .txt 文件：{folder}")
        return io.NodeOutput(_read_txt(files[index]))


class RuiTextLinePicker(io.ComfyNode):
    @classmethod
    def define_schema(cls):
        return io.Schema(
            node_id="RuiTextLinePicker",
            display_name="Rui Pick Text Line",
            category="Rui/Text",
            inputs=[
                io.Int.Input("index", default=0, min=0, max=1000000, force_input=True),
                io.String.Input("file_path", default=""),
                io.String.Input("text", optional=True, force_input=True),
            ],
            outputs=[io.String.Output("text")],
        )

    @classmethod
    def fingerprint_inputs(cls, index, file_path, text=None):
        if text is not None:
            return ()
        if file_path is None:
            return float("NaN")
        path = Path(file_path.strip()).expanduser()
        if path.suffix.lower() == ".txt" and path.is_file():
            stat = path.stat()
            return (stat.st_mtime_ns, stat.st_size)
        return ()

    @classmethod
    def execute(cls, index, file_path="", text=None):
        if text is None:
            path = Path(file_path.strip()).expanduser()
            if not file_path.strip():
                raise ValueError("请连接上游文本或填写 TXT 文件路径。")
            if path.suffix.lower() != ".txt" or not path.is_file():
                raise ValueError(f"找不到 TXT 文件：{file_path!r}")
            text = _read_txt(path)

        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not 0 <= index < len(lines):
            raise ValueError(f"提示词编号 {index} 超出范围（从 0 开始）。分割后共有 {len(lines)} 条非空文本。")
        return io.NodeOutput(lines[index])


NODE_CLASS_MAPPINGS = {
    "RuiImagePathReader": RuiImagePathReader,
    "RuiImagePairPlan": RuiImagePairPlan,
    "RuiImagePairLoopStart": RuiImagePairLoopStart,
    "RuiTextFolderReader": RuiTextFolderReader,
    "RuiTextLinePicker": RuiTextLinePicker,
}
