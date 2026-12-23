from dataclasses import dataclass

from components.core import register
from components.lay import LayComponent


@register('ani')
@dataclass
class AniComponent(LayComponent):
    """Animation 发包: layout 的资产 + blocking / animation 最新发布二选一 + layout 场景."""
    step:str = "ani"
    name:str = "Animation"
    color:str = "#f59e0b"
    order:int = 8
    description:str = "ani环节所需要的资产和layout镜头相关文件"
    tasks = ("blocking", "animation")  # 两个都有时界面给下拉框, 默认发布时间最新的; 只认主任务, _a/b/c 不管
    required = True
    need_asb = True


@register('blk')
@dataclass
class BlkComponent(LayComponent):
    """Blocking 发包: layout 的资产 + blocking / rough_layout 最新发布二选一 + layout 场景."""
    step:str = "blk"
    name:str = "Blocking"
    color:str = "#eab308"
    order:int = 7
    description:str = "blk环节所需要的资产和layout镜头相关文件"
    tasks = ("blocking", "rough_layout")  # 两个都有时界面给下拉框, 默认发布时间最新的
    required = True
    need_asb = True
