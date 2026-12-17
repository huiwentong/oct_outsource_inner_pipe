"""外包方通知。两种渠道共用内容，邮件用 HTML，钉钉用 Markdown。"""
import json
from datetime import datetime

import requests

from utils.config import server_config
from utils.email_template import render_email

GATEWAY = "http://192.168.20.217:8080/ding/msg"


def account_notice(data, sg_failed=False):
    name = data["username"]
    sections = [
        ("FTP 登录信息", [
            f"服务器地址：{data['frp_address']}",
            f"端口：{data['frp_port']}",
            f"用户名：{name}",
            f"密码：{data['password']}",
        ]),
        ("登录后", [
            "在 /oct/ 下查看已授权的项目物料。",
            f"将完成的文件回传到 /{name}/ 目录。",
            "请妥善保管密码，切勿转发本通知。",
        ]),
    ]
    if sg_failed:
        sections.append(("账户状态", ["ShotGrid 账户创建失败，管理员需另行处理。FTP 账户已创建。"]))
    return f"FTP 账户已开通 · {name}", "请使用 FTP 客户端连接下方服务器。", sections


def pack_notice(vendor, components, sender, changes):
    cfg = server_config()
    projects = list(dict.fromkeys(c.project for c in components))
    tasks = []
    for c in components:
        note = (c.description or "").strip()
        if note == f"这是一个{c.step}的资产":
            note = ""
        item = f"{c.project} / {c.entity} / {c.name}（{c.step}）"
        tasks.append(f"{item}　备注：{note}" if note else item)
    summary = []
    if changes:
        for status in ("新增", "有更新", "未变"):
            names = sorted(k for k, v in changes.items() if v["status"] == status)
            if names:
                summary.append(f"{status}（{len(names)}）：{'、'.join(names)}")
    if not summary:
        summary.append("暂无可用的版本对比结果，请按下方清单核对物料。")
    return (
        f"项目物料已发出 · {'、'.join(projects)}",
        f"本次共 {len(tasks)} 项任务，请登录 FTP 查看物料并核对备注。",
        [
            ("资产与镜头变更", summary),
            ("任务清单 · 项目 / 资产或镜头 / 环节", tasks),
            ("领取信息", [
                f"FTP 地址：{cfg['ftp_public_host']}　端口：{cfg['ftp_port']}",
                f"账户：{vendor}",
                "下载目录：" + "、".join(f"/oct/{project}/" for project in projects),
                f"发包人：{sender}",
                "如有文件缺失或无法访问，请联系发包人并提供项目、任务和账户名。",
            ]),
        ],
    )


def render(notice, timestamp, markdown=False):
    if not markdown:
        return render_email(notice, timestamp)
    title, intro, sections = notice
    blocks = [f"### {title}", intro]
    for label, items in sections:
        heading = f"#### {label}"
        lines = []
        for item in items:
            if label == "FTP 登录信息":
                key, value = item.split("：", 1)
                # 密码中的星号、下划线等必须按原文显示。
                fence = chr(96)
                while fence in value:
                    fence += chr(96)
                item = f"{key}：{fence} {value} {fence}"
            lines.append("- " + item.replace("\n", "\n  "))
        blocks.append("\n".join([heading, *lines]))
    blocks.append(f"发送时间：{timestamp}")
    return "\n\n".join(blocks)


def send_notice(notice, name, ding_id, email):
    """独立发送到已配置的渠道，返回网关未确认的渠道名。"""
    title, intro, _ = notice
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    failures = []
    for channel, recipient in (("钉钉", ding_id), ("邮件", email)):
        if not recipient:
            continue
        if channel == "钉钉":
            endpoint, params = "simple", {"user_id": recipient}
            payload = {"title": title, "text": render(notice, timestamp, markdown=True)}
        else:
            endpoint, params = "email", None
            payload = {
                "msg": {"subject": f"【十月文化】{title}", "summary": intro,
                        "content": render(notice, timestamp)},
                "user": {"name": name, "email": recipient},
            }
        try:
            response = requests.post(f"{GATEWAY}/{endpoint}", params=params,
                                     data=json.dumps(payload), timeout=10)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or result.get("success") is False:
                failures.append(channel)
            elif channel == "邮件" and str(result.get("code")) != "200":
                failures.append(channel)
            elif str(result.get("errcode", result.get("code", 200))) not in ("0", "200"):
                failures.append(channel)
        except (requests.RequestException, ValueError):
            failures.append(channel)
    return failures
