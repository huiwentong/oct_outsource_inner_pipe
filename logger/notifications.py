"""后台服务共用的钉钉格式和网关。"""
import json
import logging
from datetime import datetime

import requests

GATEWAY = "http://192.168.20.217:8080/ding/msg"


def format_message(title, intro, sections):
    blocks = [f"### {title}", intro]
    for heading, lines in sections:
        if lines:
            blocks.append(f"#### {heading}\n" + "\n".join(
                "- " + str(line).replace("\n", "\n  ") for line in lines
            ))
    blocks.append(f"发送时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
    return "\n\n".join(blocks)


def send_ding(user, title, text):
    if not user:
        raise ValueError("未配置钉钉接收人")
    response = requests.post(f"{GATEWAY}/simple", params={"user_id": user},
                             data=json.dumps({"title": title, "text": text}), timeout=10)
    response.raise_for_status()
    return response


def alert(service, problem, action, context=""):
    title = f"服务告警 · {service}"
    text = format_message(title, problem, [
        ("相关信息", context.splitlines()),
        ("建议处理", [action, "请按发送时间查阅对应服务日志。"]),
    ])
    for attempt in range(5):
        try:
            response = requests.post(f"{GATEWAY}/simple2",
                                     data=json.dumps({"title": title, "text": text}), timeout=10)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError):
            if attempt == 4:
                logging.getLogger(__name__).exception("%s发送失败", title)
