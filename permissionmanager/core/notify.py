"""权限服务的钉钉及 SMTP 通知。"""
import smtplib
from datetime import datetime
from email.message import EmailMessage

from gui_manager.utils.email_template import render_email
from logger.notifications import format_message, send_ding


class Notify:
    def __init__(self, ding_id, email) -> None:
        self.dingid = ding_id
        self.email = email

    def send_simple_message(self, msg, title):
        text = format_message(title, msg["message"], [
            ("任务信息", [f"资产或镜头：{msg['ename']}", f"任务：{msg['tname']}"]),
            ("版本信息", [f"类型：{msg['type']}", f"名称：{msg['vname']}"]),
        ])
        return send_ding(self.dingid, title, text).json()

    def send_email(
        self,
        smtp_host: str,
        smtp_port: int,
        username: str,
        password: str,
        sender: str,
        receiver: str,
        subject: str,
        content: str,
    ):
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        html = render_email((subject, content, []), timestamp)
        msg = EmailMessage()
        msg.set_content(content, charset="utf-8")
        msg.add_alternative(html, subtype="html", charset="utf-8")
        msg["From"] = sender
        msg["To"] = receiver
        msg["Subject"] = subject

        with smtplib.SMTP_SSL(smtp_host, smtp_port) as server:
            server.login(username, password)
            server.sendmail(
                sender,
                receiver,
                msg.as_string(),
            )
