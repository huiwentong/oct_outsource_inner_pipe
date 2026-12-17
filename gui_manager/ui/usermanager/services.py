"""外包方账户和权限管理。"""

from __future__ import annotations
from utils.message import account_notice, send_notice
from typing import Any
from utils.permissionmanager import (
    create_user,
    delete_user as pm_delete_user,
    get_all_user as pm_get_all_user,
    get_all_groups as pm_get_all_groups,
    get_ug_maps as pm_get_ug_maps,
    set_user_groups as pm_set_user_groups,
)
from utils.config import server_config
from utils.shotgun import (
    analyze_permission_groups,
    create_sg_user,
    current_sg_user_in_group,
)
import traceback

FTP_USER_PERMISSION_GROUP_ID = 704


def check_permission() -> bool:
    """当前 SG 用户属于 FTP 用户管理员组时，才允许运行本工具。"""
    return current_sg_user_in_group(FTP_USER_PERMISSION_GROUP_ID)


def create_vendor_user(data: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
    """在数据库 / FTP 中新增外包方用户，返回 (是否成功, 提示信息, 返回数据)。"""
    username = data["name"]

    try:
        c = server_config()
        public_host = c['ftp_public_host']
        ret = create_user(
            name=username,
            description=data.get('description'),
            ding_id=data.get('ding_id'),
            email=data.get('email'),
            password=data.get('password')
        )
        if ret.get('message') == 'User created successfully':
            password = ret.get('userpswd')
            uid = ret.get('userid')
        else:
            return False, "创建失败！", ret
            
        return True, "创建成功", {
            "username": username,
            'description': data.get('description'),
            "user_id": uid,
            "ding_id": data.get('ding_id'),
            "email": data.get('email'),
            "password": password,
            "frp_address": public_host,
            "frp_port": c['ftp_port'],
        }
    except:
        traceback.print_exc()
        return False, "创建失败！", {'traceback': traceback.format_exc()}


def fetch_all_users() -> list[dict[str, Any]]:
    """获取所有外包方人员，供删除面板展示。

    数据源：utils.permissionmanager.get_all_user()（GET /get_user）。
    """
    ret = pm_get_all_user()
    if not isinstance(ret, dict):
        return []
    return ret.get("users") or []


def delete_vendor_user(name: str) -> tuple[bool, str]:
    """删除指定外包方用户。

    数据源：utils.permissionmanager.delete_user()（DELETE /users/{name}）。
    """
    try:
        pm_delete_user(name)
        return True, f"外包方用户「{name}」已删除"
    except Exception as exc:
        return False, f"删除失败：{exc}"


def fetch_permission_snapshot() -> tuple[dict[str, list[str]], list[str], dict[str, str]]:
    """读取服务器权限快照并分析权限组类型。

    返回 ``(ug_maps, all_groups, categories)``。其中 ``ug_maps`` 同时作为
    页面中的 orig_dict；调用方必须复制后再构建运行时 new_dict。
    """
    ug_maps = pm_get_ug_maps()
    all_groups = pm_get_all_groups()

    # 服务器映射可能包含刚创建但尚未出现在 /get_group 结果里的组，一并展示。
    names = list(dict.fromkeys(
        all_groups
        + [group for groups in ug_maps.values() for group in groups]
    ))
    categories = analyze_permission_groups(names)
    return ug_maps, sorted(names), categories


def overwrite_user_groups(uname: str, groups: list[str]) -> dict[str, Any]:
    """通过 /add_u2g 用完整列表覆盖单个用户的权限组。"""
    return pm_set_user_groups(uname, groups)


def continue_after_success(data: dict[str, Any]) -> list[str]:
    issues = []
    try:
        create_sg_user(data)
    except Exception:
        traceback.print_exc()
        issues.append("ShotGrid 账户创建失败，请联系管理员手动创建。")

    failed = send_notice(account_notice(data, sg_failed=bool(issues)),
                         data["username"], data.get("ding_id"), data.get("email"))
    if failed:
        issues.append(f"{'、'.join(failed)}通知未确认送达，请核实后补发。")
    if not data.get("ding_id") and not data.get("email"):
        issues.append("未填写联系方式，请单独告知外包方登录信息。")
    return issues
