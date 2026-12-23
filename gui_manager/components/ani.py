from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from components.core import register
from components.lay import LayComponent, _existing
from utils.shotgun import latest_publish
from utils.usd import usd_deps


def _is_lay_version_usda(path: Path, shot_root: Path) -> bool:
    """是否为 {镜头}/lay/{版本目录}/{版本目录}.usda, 如 lay/s990080.lay.rough_layout.v001/s990080.lay.rough_layout.v001.usda."""
    return path.suffix == ".usda" and path.stem == path.parent.name and path.parent.parent == shot_root / "lay"


@lru_cache(maxsize=None)
def collect_shot(shot: str, project: str, task: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """收集镜头文件: <shot>.asb_all.usda / <shot>.lay.usda 及其依赖, 以及上游环节 task 的 ma 文件.

    Args:
        shot (str): 镜头名
        project (str): 项目名
        task (str): 上游任务, 流程 lay -> blk -> ani: blk 拿 rough_layout, ani 拿 blocking

    Returns:
        tuple[frozenset[str], tuple[str, ...]]: (本地文件路径集合, 提示列表)

    Raises:
        ValueError: 镜头没有 rough_layout / 上游任务发布, 或 ma 文件不存在
    """
    rough = latest_publish(shot, "rough_layout", project)
    if not rough:
        raise ValueError(f"{shot} 没有 rough_layout 发布")
    rough_ma = rough.get("sg_path_to_geometry")
    if not rough_ma or not Path(rough_ma).exists():
        raise ValueError(f"{shot} rough_layout 的 ma 文件不存在: {rough_ma}")
    notes: list[str] = []
    root = Path(rough["sg_path_to_v_folder"]).parent.parent

    # {shot}.asb_all.usda 是镜头的场景 usda, layout 改过场景后再发布的文件, 解析依赖补齐其引用的场景资产
    asb_all_usda = root / "asb" / f"{shot}.asb_all.usda"
    files = set(_existing([asb_all_usda, root / "lay" / f"{shot}.lay.usda"], notes, shot))
    if asb_all_usda.exists():
        deps, unresolved = usd_deps(str(asb_all_usda))
        # 镜头目录外的依赖 (场景资产) 全部补齐; 镜头目录下只额外保留 rough_layout 版本 usda,
        # 即 lay/{版本目录}/{版本目录}.usda: asb_all 经 lay.usda 引用它, 里面只有各资产的 active 开关,
        # 缺了会报 Could not open asset 警告, 场景被 layout 关掉时也无法还原. 版本目录下的 component 等仍不发
        files |= {f for f in deps if not Path(f).is_relative_to(root) or _is_lay_version_usda(Path(f), root)}
        notes += [f"解析不到: {u}" for u in unresolved]  # 与 lay 同格式, 同一缺失只显示一次
    asb_all_no_tex_usda = root / "asb" / f"{shot}.asb_all.no_tex.usda"
    if asb_all_no_tex_usda.exists():
        files.add(str(asb_all_no_tex_usda))

    v = rough if task == "rough_layout" else latest_publish(shot, task, project)
    if not v:
        raise ValueError(f"{shot} 没有 {task} 发布")
    ma = v.get("sg_path_to_geometry")
    if not ma or not Path(ma).exists():  # 上游 ma 是这次发包的主文件, 缺了直接拦住
        raise ValueError(f"{shot} {task} 的 ma 文件不存在: {ma}")
    ma = Path(ma)
    files.add(str(ma))
    if (ma.parent / "maya_usd").exists():
        files.add(str(ma.parent / "maya_usd"))
    return frozenset(files), tuple(notes)



@register('ani')
@dataclass
class AniComponent(LayComponent):
    """Animation 发包: layout 的资产 + 镜头文件 + blocking 的 ma."""
    step:str = "ani"
    name:str = "Animation"
    color:str = "#f59e0b"
    order:int = 8
    description:str = "ani环节所需要的资产和layout镜头相关文件"
    task = "blocking"  # 上游任务; 类属性, 不进 dataclass 字段

    def _collect(self):
        super()._collect()
        try:
            files, notes = collect_shot(self.entity, self.project, self.task)
        except ValueError as e:  # 没有 rough_layout / 上游发布或 ma 文件缺失
            self.errors.append(str(e))
            return
        self._add(files)
        self.notes += notes


@register('blk')
@dataclass
class BlkComponent(AniComponent):
    """Blocking 发包: layout 的资产 + 镜头文件 + rough_layout 的 ma."""
    step:str = "blk"
    name:str = "Blocking"
    color:str = "#eab308"
    order:int = 7
    description:str = "blk环节所需要的资产和layout镜头相关文件"
    task = "rough_layout"
