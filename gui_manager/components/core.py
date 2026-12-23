from __future__ import annotations

import importlib
import pkgutil
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields
from typing import Any, Optional, Type, Union
from PySide6 import QtCore, QtWidgets
import components  # noqa: F401  仅为 auto-discover 提供包路径
from typing import ClassVar
from utils.permissionmanager import add_group2vendor, create_group, get_user_groups
from utils.shotgun import get_asset_type
from pathlib import Path
import tempfile
import json
import os
from utils.ftp import FtpClient


def inspect_component(component):
    inspect_string = ''
    for _f in fields(component):
        k = _f.name
        v = getattr(component, k)
        if isinstance(v, QtWidgets.QFrame):
            continue
        inspect_string += f'{k}: {str(v)}\n'
    return inspect_string

@dataclass
class FieldSpec:
    """环节补充资料中的一个字段定义，UI 会根据 kind 自动生成控件。"""

    key: str                       # 字段标识，读取数据时使用
    label: str                     # 显示名称
    kind: str = "text"             # text | combo | check
    options: Optional[list[str]] = None   # kind == combo 时使用
    default: Any = ""              # 默认值 / mock 自动加载值
    placeholder: str = ""
    help: str = ""



@dataclass
class StepComponent:
    """collector 针对“单个制作环节”的能力模块基类。

    当前全部使用 mock 数据；后续把每个环节真实的抓包逻辑补充到
    ``collect`` / ``mock_defaults`` 即可，UI 不需要改动。
    """

    project:str
    entity:str
    entity_type:str
    transfer_folders: dict = field(default_factory=dict)
    rely_steps: list[str] = field(default_factory=list)
    rely_assets: list[str] = field(default_factory=list)
    auto_build_frame: QtWidgets.QFrame | None = None
    custom_frame: QtWidgets.QFrame | None = None
    ftp_tar: str = ''
    


    def __post_init__(self):
        self.default_ftp_path()
        self.auto_build()
        self.extra_ui()
        self.analysis_relies()
        self.analysis_transfer_folders()
        self.gener_default_path()
        


    def default_ftp_path(self):
        """数据默认上传到 ftp 的路径。"""
        self.ftp_tar = f"/oct/{self.project}/{self.entity_type}/{self.entity}/{self.step}/requirements"

    def auto_build(self):
        self.auto_build_frame = QtWidgets.QFrame()
        

        h_lay = QtWidgets.QHBoxLayout(self.auto_build_frame)
        h_lay.setSpacing(8)

        extra_label = QtWidgets.QLabel('额外上传')
        extra_file_picker = QtWidgets.QPushButton('选择文件')
        extra_folder_picker = QtWidgets.QPushButton('选择文件夹')
        extra_file_line = QtWidgets.QLineEdit()
        extra_file_line.setEnabled(False)

        des_label = QtWidgets.QLabel('备注')
        des_eline = QtWidgets.QLineEdit()
        des_eline.setText(self.description)
        des_eline.textChanged.connect(lambda text: setattr(self, 'description', text))

        

        extra_file_picker.clicked.connect(lambda: self.pick_button(extra_file_line))
        extra_folder_picker.clicked.connect(lambda: self.pick_button(extra_file_line, folder=True))


        h_lay.addWidget(extra_label)
        h_lay.addWidget(extra_file_picker)
        h_lay.addWidget(extra_folder_picker)
        h_lay.addWidget(extra_file_line)
        h_lay.addWidget(des_label)
        h_lay.addWidget(des_eline)


    def pick_button(self, editline: QtWidgets.QLineEdit, folder: bool = False):
        if folder:
            directory = QtWidgets.QFileDialog.getExistingDirectory(editline, '选择文件夹')
            paths = [directory] if directory else []
        else:
            paths, _ = QtWidgets.QFileDialog.getOpenFileNames(editline, '选择文件')
        if not paths:
            return

        selected = editline.property('selectedPaths') or []
        for path in paths:
            if path not in selected:
                selected.append(path)
                self.transfer_folders[path] = str(Path(self.ftp_tar) / Path(path).name)
        editline.setProperty('selectedPaths', selected)
        editline.setText('  '.join(selected))
        editline.setToolTip('\n'.join(selected))

    def gener_default_path(self):
        mapping = {
            "ASB": "asb",
            "CH": "chr",
            "EFX": "efx",
            "ENV": "env",
            "PROP": "prp",
            "SCN": "scn",
        }
        for asset in self.rely_assets:
            asset_name = asset
            asset_path = f"/oct/{self.project}/{self.entity_type}/{asset_name}"
            asset_type = get_asset_type(asset_name, self.project)
            if not asset_type:
                raise ValueError(f"无法获取资产 {asset_name} 的类型，请检查 Shotgun 数据！")

            asset_type = mapping[asset_type]
            config_file = Path(tempfile.gettempdir()) / f"{asset_name}/default_path.json"
            default_paths = {}

            if config_file.exists():
                config_file.unlink()

            default_path = f'I:/projects/{self.project.lower()}/asset/{asset_type}/{asset_name}'

            d_path_file = Path(asset_path) / config_file.name
            if d_path_file.exists():
                return

            default_paths = {
                "entity_name": asset_name,
                "default_path": default_path
            }

            if not Path(config_file).parent.exists():
                Path(config_file).parent.mkdir(parents=True, exist_ok=True)

            try:
                with config_file.open("w", encoding="utf-8") as f:
                    json.dump(
                        default_paths,
                        f,
                        indent=4,
                        ensure_ascii=False
                    )
            except Exception:
                pass

            self.transfer_folders[str(config_file)] = str(d_path_file)


    def start_collection(self, vendors: list[str]):
        self.check_relies_folders()
        all_group = self.rely_assets+self.rely_steps+[self.project]
        for _g in all_group:
            r = create_group(_g)
            print(r)
        
        for vendor in vendors:
            # /add_u2g 现在按完整列表覆盖权限；collector 的语义仍是追加本次授权。
            groups = list(dict.fromkeys(
                get_user_groups(vendor) + all_group
            ))
            ret = add_group2vendor(vender=vendor, groups=groups)
            print(ret)

        # 没有文件传到本实体时 FTP 上就没有这个目录, 外包看不到; 固定建出本行的 requirements 空目录
        with FtpClient() as ftp:
            ftp.ensure_remote_dir(self.ftp_tar)

        for source, dst in self.transfer_folders.items():
            with FtpClient() as ftp:
                path_s = Path(source)
                if not path_s.exists():
                    raise FileExistsError(f'file {source} dose not exist!')
                if path_s.is_dir():
                    ftp.upload_dir(Path(source), dst)
                else:
                    ftp.upload_file(Path(source), dst)



    def check_relies_folders(self):
        """检查依赖环节和依赖资产的传输文件夹是否存在。"""
        for k,v in self.transfer_folders.items():
            if not Path(k).exists():
                raise FileNotFoundError(f"依赖文件夹不存在: {k}")
        if not self.rely_steps or not self.rely_assets:
            raise ValueError("没有依赖环节和依赖资产，检查不通过！")

    @abstractmethod
    def analysis_relies(self):
        """用于解析所有的依赖环节和依赖资产"""
        pass


    @abstractmethod
    def analysis_transfer_folders(self):
        """用于解析所有需要打包的传输的文件和文件夹夹"""
        pass



    def extra_ui(self):
        """返回一个额外的 UI 控件，显示在环节补充资料的下方。

        TODO(后续补充): 这里可以返回一个 QTreeView / QTableView，显示该环节的
        历史抓包记录，供用户参考。
        """


# ---------- 注册表 ----------

_REGISTRY: dict[str, Type[StepComponent]] = {}
_DISCOVERED = False

def register(step):
    def func(
        component: Type[StepComponent]
    ) -> Type[StepComponent]:
        """注册环节组件；支持直接传类（以 @register 装饰）或实例。"""
        if not isinstance(component, type):
            raise TypeError(
                f"{cls} must inherit StepComponent"
            )
        _REGISTRY[step] = component
        return component

    return func


def _discover() -> None:
    """自动加载 components 下每个环节的模块（mod.py、tex.py...）。"""
    global _DISCOVERED
    if _DISCOVERED:
        return

    for module in pkgutil.iter_modules(components.__path__):
        if module.name in ("core",):
            continue
        importlib.import_module(f"components.{module.name}")
    _DISCOVERED = True


def get_component(step: str) -> type[StepComponent]:
    _discover()
    try:
        return _REGISTRY[step]
    except KeyError:
        raise KeyError(f"没有注册制作环节组件: {step!r}") from None


def all_components() -> list[type[StepComponent]]:
    _discover()
    return list(_REGISTRY.values())


def step_options() -> list[tuple[str, str, str]]:
    """返回 (step, 中文名, 颜色) 列表，按 order 排序，供 UI 渲染。"""
    comps = sorted(all_components(), key=lambda c: c.order)
    return [(comp.step, comp.name, comp.color) for comp in comps]
