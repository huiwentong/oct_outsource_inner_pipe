import json
import tempfile
import weakref
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from pathlib import Path

from PySide6 import QtCore, QtWidgets
from shiboken6 import isValid

from components.core import StepComponent, register
from utils.paths import entity_root, relies, strip_version, to_ftp
from utils.shotgun import latest_publish, shot_assets
from utils.usd import usd_deps

RIG_TYPES = {"CH", "PROP"}
USD_TYPES = {"ASB", "ENV"}
SKIP_STATUS = {"omt": "作废", "hld": "暂停"}  # 这些状态的 link 资产不发包
PICKER_ROOT = Path("W:/projects/lib/Ani_lib/MG_picker")

# 当前存活的 lay / ani 组件, 供 "应用到全部" 同步 nemo 勾选
_LIVE: weakref.WeakValueDictionary = weakref.WeakValueDictionary()


def _existing(paths, notes, label):
    """筛出存在的路径, 不存在的往 notes 里追加提示.

    Args:
        paths (Iterable[str | Path]): 待检查的本地路径
        notes (list[str]): 提示列表, 原地追加
        label (str): 提示前缀, 通常是实体名

    Returns:
        set[str]: 存在的路径
    """
    out = set()
    for p in paths:
        if Path(p).exists():
            out.add(str(p))
        else:
            notes.append(f"{label} 缺少 {Path(p).name}")
    return out


def _publish_dir(name: str, task: str, project: str) -> tuple[Path | None, str | None]:
    """查最新发布的版本目录, 区分 "没有发布" 和 "有发布但路径为空 / 不存在" 两类问题.

    Args:
        name (str): 资产名
        task (str): SG 任务名, 如 ``rigging``
        project (str): 项目名

    Returns:
        tuple[Path | None, str | None]: (版本目录, 提示); 有问题时版本目录为 None
    """
    v = latest_publish(name, task, project)
    if not v:
        return None, f"{name} 没有 {task} 发布"
    path = v.get("sg_path_to_v_folder")
    if not path:
        return None, f"{name} 的 {task} 发布在 Shotgun 上没有填版本目录路径"
    if not Path(path).exists():
        return None, f"{name} 的 {task} 发布路径不存在: {path}"
    return Path(path), None


@lru_cache(maxsize=None)
def collect_asset(name: str, asset_type: str, project: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """收集单个资产的发包文件: CH / PROP 取 rigging 发布, ASB / ENV 解析 asb usda 依赖, 其他类型不收集.

    Args:
        name (str): 资产名
        asset_type (str): SG 的 sg_asset_type, 如 ``CH`` / ``ENV``
        project (str): 项目名

    Returns:
        tuple[frozenset[str], tuple[str, ...]]: (本地文件路径集合, 提示列表)
    """
    notes: list[str] = []
    files: set[str] = set()
    if asset_type in RIG_TYPES:
        v_dir, note = _publish_dir(name, "rigging", project)
        if not v_dir:
            return frozenset(), (note,)
        rig_dir = v_dir.parent / strip_version(v_dir.name)
        root = v_dir.parent.parent
        files |= _existing([rig_dir / f"{name}.ma", rig_dir / "sourceimages", rig_dir / "controller_data.json",
             root / "asb" / f"{name}.usda"],  # asb usda 只作占位, 不解析依赖
            notes, name,
        )
    elif asset_type in USD_TYPES:
        v_dir, note = _publish_dir(name, "model", project)
        if not v_dir:
            return frozenset(), (note,)
        entry = v_dir.parent.parent / "asb" / f"{name}.usda"
        if not entry.exists():
            return frozenset(), (f"{name} 缺少 {entry}",)
        deps, unresolved = usd_deps(str(entry))
        files |= deps
        notes += [f"解析不到: {u}" for u in unresolved]  # prim 路径已指明资产, 不加前缀以便去重
        # 同目录的 no_tex 版本 (可无): 没有被任何 usda 引用, 解析不到, 需单独加; 它只引用 {name}.usda, 依赖已收齐
        no_tex = entry.with_name(f"{name}.no_tex.usda")
        if no_tex.exists():
            files.add(str(no_tex))
    return frozenset(files), tuple(notes)


@lru_cache(maxsize=None)
def collect_nemo(name: str, project: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """收集角色的 nemo 绑定及同级 sourceimages / data 依赖; 没有发布的只提示, 不阻止发包.

    Args:
        name (str): 资产名
        project (str): 项目名

    Returns:
        tuple[frozenset[str], tuple[str, ...]]: (本地文件路径集合, 提示列表)
    """
    notes: list[str] = []
    files: set[str] = set()
    for task in ("rigging_nemo", "rigging_nemo_low"):
        v_dir, note = _publish_dir(name, task, project)
        if not v_dir:
            notes.append(f"{note}, 已跳过")
            continue
        nemo_dir = v_dir.parent / strip_version(v_dir.name)
        files |= _existing(
            [nemo_dir / f"{name}.ma", nemo_dir / "sourceimages", nemo_dir / "data"],
            notes, f"{name} {task}",
        )
    return frozenset(files), tuple(notes)


def _is_lay_version_usda(path: Path, shot_root: Path) -> bool:
    """是否为 {镜头}/lay/{版本目录}/{版本目录}.usda, 如 lay/s990080.lay.rough_layout.v001/s990080.lay.rough_layout.v001.usda."""
    return path.suffix == ".usda" and path.stem == path.parent.name and path.parent.parent == shot_root / "lay"


@lru_cache(maxsize=None)
def collect_shot(shot: str, project: str, task: str, need_asb: bool, strict: bool) -> tuple[frozenset[str], tuple[str, ...]]:
    """收集镜头 task 的 SG 最新 Publish: 带版本号目录下的 ma / 拍屏 mov / sound / maya_usd, 按需加 layout 场景.

    用带版本号目录而不是无版本号目录: ma 里 stage 和 sound 写死的是带版本号的路径.

    Args:
        shot (str): 镜头名
        project (str): 项目名
        task (str): SG 任务名, ``rough_layout`` / ``blocking``
        need_asb (bool): 是否必须带 layout 场景 asb_all.usda / asb_all.no_tex.usda (blk / ani 打开要用)
        strict (bool): ma / 拍屏 mov 缺失时是否报错; False 时只提示, 有的文件照收 (layout)

    Returns:
        tuple[frozenset[str], tuple[str, ...]]: (本地文件路径集合, 提示列表)

    Raises:
        ValueError: 没有发布或版本目录不存在; strict 时 ma / 拍屏 mov 不存在; need_asb 时缺 layout 场景文件
    """
    v = latest_publish(shot, task, project)
    if not v:
        raise ValueError(f"{shot} 没有 {task} 发布")
    notes: list[str] = []

    def missing(msg: str):
        if strict:
            raise ValueError(msg)
        notes.append(msg)

    ma = v.get("sg_path_to_geometry")
    v_dir = Path(ma).parent if ma else Path(v.get("sg_path_to_v_folder") or "")
    if not v_dir.name or not v_dir.exists():
        raise ValueError(f"{shot} {task} 的版本目录不存在: {v_dir}")
    files: set[str] = set()
    if ma and Path(ma).exists():
        files.add(ma)
    else:
        missing(f"{shot} {task} 的 ma 文件不存在: {ma}")
    movs = {str(p) for p in (v_dir / "preview").glob("*.mov")}
    if movs:
        files |= movs
    else:
        missing(f"{shot} {v_dir.name} 没有拍屏 mov")
    files |= _existing([v_dir / "sound", v_dir / "maya_usd"], notes, v_dir.name)

    if need_asb:
        root = v_dir.parent.parent
        asb_all, no_tex = root / "asb" / f"{shot}.asb_all.usda", root / "asb" / f"{shot}.asb_all.no_tex.usda"
        missing = [p.name for p in (asb_all, no_tex) if not p.exists()]
        if missing:
            raise ValueError(f"{shot} 缺少 layout 场景文件: {', '.join(missing)}")
        files |= {str(asb_all), str(no_tex)}
        files |= _existing([root / "lay" / f"{shot}.lay.usda"], notes, shot)  # asb_all 引用了它
        deps, unresolved = usd_deps(str(asb_all))
        # 镜头目录外的依赖 (场景资产) 全部补齐; 镜头目录下只额外保留 rough_layout 版本 usda,
        # 即 lay/{版本目录}/{版本目录}.usda: asb_all 经 lay.usda 引用它, 里面只有各资产的 active 开关,
        # 缺了会报 Could not open asset 警告, 场景被 layout 关掉时也无法还原. 版本目录下的 component 等仍不发
        files |= {f for f in deps if not Path(f).is_relative_to(root) or _is_lay_version_usda(Path(f), root)}
        notes += [f"解析不到: {u}" for u in unresolved]  # 与资产同格式, 同一缺失只显示一次
    return frozenset(files), tuple(notes)


@lru_cache(maxsize=None)
def _picker_dirs(project: str) -> dict[str, str]:
    """列出项目的 MG picker 目录; 目录名有大小写不一致的 (如 JiangLiuEr), 统一按小写建索引.

    Args:
        project (str): 项目名, 对应 MG_picker 下的大写目录, 如 ``mk2`` → ``MK2``

    Returns:
        dict[str, str]: {小写目录名: 目录路径 (正斜杠)}, 如 ``{"jiangliuer": "W:/projects/lib/Ani_lib/MG_picker/MK2/JiangLiuEr"}``;
            项目没有 picker 目录时返回空字典
    """
    root = PICKER_ROOT / project.upper()
    return {p.name.lower(): p.as_posix() for p in root.iterdir() if p.is_dir()} if root.is_dir() else {}


def find_picker(name: str, project: str) -> str | None:
    """按资产名找 MG picker 目录 (W:/projects/lib/Ani_lib/MG_picker/{项目}/{资产}), 找不到返回 None.

    Args:
        name (str): 资产名
        project (str): 项目名

    Returns:
        str | None: picker 目录的本地路径
    """
    return _picker_dirs(project).get(name.lower())


def default_path_files(local_paths) -> dict[str, str]:
    """为涉及的每个实体 (资产和镜头) 在临时目录生成 default_path.json.

    Args:
        local_paths (Iterable[str]): 本次要上传的 I 盘本地路径

    Returns:
        dict[str, str]: {本地 json 路径: FTP 目标路径}
    """
    out = {}
    roots = {entity_root(p) for p in local_paths} - {None}
    for i_root, ftp_root in roots:
        name = ftp_root.rsplit("/", 1)[-1]
        json_file = Path(tempfile.gettempdir()) / "oct_default_path" / ftp_root.strip("/") / "default_path.json"
        json_file.parent.mkdir(parents=True, exist_ok=True)
        json_file.write_text(
            json.dumps({"entity_name": name, "default_path": i_root}, indent=4, ensure_ascii=False),
            encoding="utf-8",
        )
        out[str(json_file)] = f"{ftp_root}/default_path.json"
    return out


# 提示按关键字分组排序, 越靠前越重要; 都不匹配的排在 "解析不到" 之前
_NOTE_ORDER = (
    ("ma 文件不存在", "没有拍屏 mov", "版本目录不存在", "缺少 layout 场景文件", "镜头文件收集失败"),  # 镜头主文件
    ("没有 rough_layout", "没有 blocking"),  # 镜头没有发布
    ("没有 rigging", "没有 rigging_nemo", "没有 model", "发布路径不存在", "没有填版本目录路径"),  # 资产没有发布
    ("缺少",),  # 缺少 sound / maya_usd / 资产附属文件等
    ("没有 MG picker", "MG picker 一并跳过"),
    ("已跳过", "不在 I:/projects 下"),
)


def _note_rank(note: str) -> int:
    """提示的分组序号, 用于排序: 按 _NOTE_ORDER 的顺序, 未匹配的排倒数第二, "解析不到" 最后."""
    if "解析不到" in note:  # 场次资产的会带 "(场次资产) " 前缀
        return len(_NOTE_ORDER) + 1
    return next((i for i, keys in enumerate(_NOTE_ORDER) if any(k in note for k in keys)), len(_NOTE_ORDER))


@register('lay')
@dataclass
class LayComponent(StepComponent):
    """layout 发包: 收集镜头关联的资产 (ASB/ENV 解析 USD 依赖, CH/PROP 收 rig) + rough_layout 最新发布."""
    step:str = "lay"
    name:str = "Layout"
    color:str = "#14b8a6"
    description:str = "lay环节所需要的资产和layout镜头相关文件"
    order:int = 6
    # 以下为类属性, 不进 dataclass 字段
    tasks = ("rough_layout",)  # 镜头文件的候选任务, 多于一个时界面给下拉框, 默认发布时间最新的
    required = False  # 没有可用的镜头发布时是否拦截; layout 只提示
    need_asb = False  # 是否必须带 layout 场景 asb_all; layout 直接填入资产, 不需要

    def analysis_relies(self):
        """依赖从上传路径反推, 在 analysis_transfer_folders 末尾的 _refresh 里计算."""

    def analysis_transfer_folders(self):
        self.notes, self.errors = [], []
        self._rig_assets, self._nemo_keys, self._nemo_notes = [], [], []
        self._shot_keys, self._shot_notes, self._shot_errors = [], [], []
        if self.entity_type != 'shot':
            self.errors.append(f'{self.name}发包只支持镜头')
        else:
            self._collect()
        self._refresh()

    def _collect(self):
        assets = shot_assets(self.entity, self.project)  # 镜头资产 + 所属场次资产
        if not assets:
            self.notes.append(f'{self.entity} 及其场次在 Shotgun 上都没有关联资产')
        skipped = []
        for name, asset_type, from_sequence, status in assets:
            if status in SKIP_STATUS:
                skipped.append(f'{name} ({SKIP_STATUS[status]})')
                continue
            files, notes = collect_asset(name, asset_type, self.project)
            self._add(files)
            self.notes += [f'(场次资产) {n}' for n in notes] if from_sequence else notes
            if asset_type in RIG_TYPES:
                if asset_type == "CH":  # nemo 只收角色, 道具不查询也不提示缺失
                    self._rig_assets.append(name)
                if files:  # 没有 rig 文件就没有 default_path.json, picker 单独发过去落不了盘
                    self._add_picker(name, asset_type, entity_root(next(iter(files))))
        if skipped:  # 合并成一条放最后, 避免挤掉缺文件等提示
            self.notes.append(f"已跳过: {', '.join(skipped)}")
        self._fill_versions()

    def _fill_versions(self):
        """查 tasks 各自的 SG 最新 Publish, 按发布时间新到旧填入下拉框, 并收集最新的那个."""
        found = [(t, v) for t in self.tasks if (v := latest_publish(self.entity, t, self.project))]
        found.sort(key=lambda tv: tv[1]["created_at"], reverse=True)
        box = self._version_box
        box.blockSignals(True)  # 填充时不触发切换, 最后统一收集一次
        box.clear()
        for t, v in found:
            version = Path(v.get("sg_path_to_v_folder") or "").name.rsplit(".", 1)[-1]
            box.addItem(f"{t}  {version}  · {v['created_at']:%Y-%m-%d %H:%M}", t)
        box.blockSignals(False)
        self._version_row.setVisible(len(found) > 1)
        self._use_version(found[0][0] if found else None)

    def _use_version(self, task: str | None):
        """换成 task 的镜头文件: 先撤掉上一次的镜头文件和提示, 再收集; 问题按 required 记为错误或提示.

        Args:
            task (str | None): SG 任务名; None 表示 tasks 都没有发布
        """
        for k in self._shot_keys:
            self.transfer_folders.pop(k, None)
        self._shot_keys, self._shot_notes, self._shot_errors = [], [], []
        try:
            if task is None:
                raise ValueError(f"{self.entity} 没有 {' / '.join(self.tasks)} 发布")
            files, notes = collect_shot(self.entity, self.project, task, self.need_asb, self.required)
            self._shot_keys = self._add(files)
            self._shot_notes = list(notes)
            # 初始化时可能没收到镜头文件 (默认版本无效), 切到有效版本后要补上镜头的 default_path.json
            self.gener_default_path()
        except ValueError as e:
            (self._shot_errors if self.required else self._shot_notes).append(str(e))
        except Exception as e:  # SG / 网络盘 / USD 解析等意外异常: 同样记下, 不能让旧文件已撤、新文件没加时检查照样通过
            (self._shot_errors if self.required else self._shot_notes).append(
                f"{self.entity} {task} 镜头文件收集失败: {type(e).__name__}: {e}")
        self._refresh()

    def _add_picker(self, name: str, asset_type: str, root: tuple[str, str] | None):
        """把资产的 MG picker 目录加入上传清单, 放到它的 rig 目录下; 道具一般不做 picker, 只提示角色缺失.

        Args:
            name (str): 资产名
            asset_type (str): SG 的 sg_asset_type, ``CH`` / ``PROP``
            root (tuple[str, str] | None): 该资产 rig 文件的 ``entity_root`` 结果 (I 盘根目录, FTP 根目录),
                保证 picker 和 rig 文件落在同一个 FTP 实体目录下; 为 None 时不加 picker

        Returns:
            None: 原地写入 ``self.transfer_folders`` 和 ``self.notes``
        """
        picker = find_picker(name, self.project)
        if not picker:
            if asset_type == "CH":
                self.notes.append(f"{name} 没有 MG picker")
        elif root:
            self.transfer_folders[picker] = f"{root[1]}/rig/mg_picker"
        else:  # rig 文件不在 I:/projects 下, _add 已提示跳过, 这里说明 picker 为什么也没发
            self.notes.append(f"{name} 的 rig 文件不在 I:/projects 下, MG picker 一并跳过")

    def _add(self, files) -> list[str]:
        """加入上传清单 (按 FTP 路径去重), 返回新加入的本地路径."""
        dsts = set(self.transfer_folders.values())
        added = []
        for f in sorted(files):
            dst = to_ftp(f)
            if not dst:
                self.notes.append(f'不在 I:/projects 下, 已跳过: {f}')
            elif dst not in dsts:
                self.transfer_folders[f] = dst
                dsts.add(dst)
                added.append(f)
        return added

    def _refresh(self):
        assets, steps = relies(self.transfer_folders.values())
        # 本镜头 + 本环节也要授权: 外包要能读自己镜头环节目录 (含 requirements 下手动上传的文件)
        self.rely_assets = sorted({*assets, self.entity})
        self.rely_steps = sorted({*steps, self.step})
        # 会拦截发包的错误标红放前面, 只提示不拦截的标黄; 保序去重, 同一句既是错误又是提示时按错误算
        errors = list(dict.fromkeys(self._all_errors()))
        notes = [n for n in dict.fromkeys(self._shot_notes + self.notes + self._nemo_notes) if n not in errors]
        notes.sort(key=_note_rank)  # 同类放一起, 重要的在前; sort 稳定, 组内保持原顺序
        lines = [(e, '#dc2626') for e in errors] + [(n, '#ca8a04') for n in notes]
        spans = [f'<span style="color:{c};">{escape(t)}</span>' for t, c in lines]
        self._notes_html = '<br>'.join(spans)  # 完整列表, 点击 "查看全部" 时弹窗显示
        html = '<br>'.join(spans[:8])
        if len(lines) > 8:
            html += (f'<br><span style="color:#64748b;">…等共 {len(lines)} 条 (错误 {len(errors)} 条), </span>'
                     '<a href="all">点击查看全部</a>')
        self._notes_label.setText(html)
        self._notes_label.setVisible(bool(lines))

    def _toggle_nemo(self, checked: bool):
        for k in self._nemo_keys:
            self.transfer_folders.pop(k, None)
        self._nemo_keys, self._nemo_notes = [], []
        if checked:
            for name in self._rig_assets:
                files, notes = collect_nemo(name, self.project)
                self._nemo_keys += self._add(files)
                self._nemo_notes += notes
        self._refresh()

    def _apply_nemo_to_all(self):
        checked = self.nemo_box.isChecked()
        for comp in list(_LIVE.values()):
            if isValid(comp.nemo_box):  # 已删除的任务行, Qt 控件已销毁
                comp.nemo_box.setChecked(checked)

    def gener_default_path(self):
        """不用 core 的实现: 它按资产写死, 镜头会报错且路径不对, 见 ani_collector_plan.md."""
        self.transfer_folders.update(default_path_files(list(self.transfer_folders)))

    def _show_all_notes(self, _link: str = ''):
        """弹窗显示全部错误 / 提示, 颜色同提示栏, 可滚动、可选中复制."""
        dialog = QtWidgets.QDialog(self._notes_label)
        dialog.setWindowTitle(f'{self.entity} · {self.name} 全部提示')
        dialog.resize(900, 600)
        view = QtWidgets.QTextBrowser()
        view.setHtml(self._notes_html)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        lay = QtWidgets.QVBoxLayout(dialog)
        lay.addWidget(view)
        lay.addWidget(buttons)
        dialog.exec()

    def _all_errors(self) -> list[str]:
        return self.errors + self._shot_errors

    def check_relies_folders(self):
        if self._all_errors():
            raise ValueError('; '.join(self._all_errors()))
        super().check_relies_folders()

    def extra_ui(self):
        self.custom_frame = QtWidgets.QFrame()
        v_lay = QtWidgets.QVBoxLayout(self.custom_frame)
        _LIVE[id(self)] = self
        self.nemo_box = nemo_box = QtWidgets.QCheckBox('同时收集 nemo 绑定及 data 依赖 (仅角色, 没有 nemo 发布的会跳过)')
        nemo_box.toggled.connect(self._toggle_nemo)
        apply_all = QtWidgets.QPushButton('应用到全部')
        apply_all.setToolTip('把本行的 nemo 勾选状态同步到所有 Layout / Blocking / Animation 任务')
        apply_all.clicked.connect(self._apply_nemo_to_all)
        nemo_row = QtWidgets.QHBoxLayout()
        nemo_row.addWidget(nemo_box)
        nemo_row.addWidget(apply_all)
        nemo_row.addStretch(1)
        # 镜头文件版本下拉框: 只有候选任务多于一个 (blk) 时显示, 在 _fill_versions 里填充
        self._version_box = QtWidgets.QComboBox()
        self._version_box.setToolTip('镜头 maya 文件和拍屏取自哪个任务的最新发布, 默认发布时间最新的')
        self._version_box.currentIndexChanged.connect(lambda i: self._use_version(self._version_box.itemData(i)))
        self._version_row = QtWidgets.QWidget()
        version_lay = QtWidgets.QHBoxLayout(self._version_row)
        version_lay.setContentsMargins(0, 0, 0, 0)
        version_lay.addWidget(QtWidgets.QLabel('镜头文件来源'))
        version_lay.addWidget(self._version_box)
        version_lay.addStretch(1)
        self._version_row.setVisible(False)
        self._notes_label = QtWidgets.QLabel()
        self._notes_label.setTextFormat(QtCore.Qt.TextFormat.RichText)  # 错误红 / 提示黄, 见 _refresh
        self._notes_label.linkActivated.connect(self._show_all_notes)
        self._notes_label.setWordWrap(True)
        self._notes_label.setVisible(False)
        v_lay.addLayout(nemo_row)
        v_lay.addWidget(self._version_row)
        v_lay.addWidget(self._notes_label)
