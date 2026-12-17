"""通知回归测试。只检查网关请求，不连接真实服务。"""
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

os.environ.setdefault("sg_server_url", "http://shotgun.invalid")
os.environ.setdefault("sg_script_name", "test")
os.environ.setdefault("sg_api_key", "test")

from behaviour.dispatch_behav.core import StepComponent, StepProcessError
from behaviour.utils.queueevent import Event
from versionwatch.warning_msg import send_simple_message


@pytest.fixture
def post(monkeypatch):
    mock = Mock()
    mock.return_value.json.return_value = {"code": 200}
    monkeypatch.setattr(requests, "post", mock)
    return mock


@pytest.fixture
def gui(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "gui_manager"))
    cfg = {"ftp_public_host": "203.0.113.5", "ftp_port": 21}
    monkeypatch.setitem(sys.modules, "utils.config", SimpleNamespace(server_config=lambda: cfg))
    spec = importlib.util.spec_from_file_location(
        "gui_notifications", Path(__file__).resolve().parents[1] / "gui_manager/utils/message.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payload(call):
    return json.loads(call.kwargs["data"])


def test_account(gui, post):
    data = dict(username="vendor_a", password="A*9_x!", frp_address="203.0.113.5", frp_port=21)
    notice = gui.account_notice(data, sg_failed=True)
    assert gui.send_notice(notice, "vendor_a", "id", "a@example.org") == []
    ding, mail = map(payload, post.call_args_list)
    for body in (ding["text"], mail["msg"]["content"]):
        for item in ("A*9_x!", "203.0.113.5", "/vendor_a/", "21", "ShotGrid", "发送时间"):
            assert item in body
        assert "/srv/" not in body and "frp_address" not in body
    assert "###" not in mail["msg"]["content"]
    assert mail["msg"]["content"].count("<tr>") == 4
    assert "<table" not in ding["text"]
    assert "A*9_x!" not in str([mail["msg"]["subject"], mail["msg"]["summary"], ding["title"]])


@pytest.mark.parametrize("changes", [None, {}, {"hero": {"status": "有更新"}}])
def test_pack(gui, post, changes):
    task = SimpleNamespace(project="demo", entity="hero", step="rig", name="绑定", description="请核对手指")
    notice = gui.pack_notice("vendor_a", [task], "artist", changes)
    response = Mock()
    response.json.return_value = {"code": 200}
    post.side_effect = [requests.Timeout(), response]
    assert gui.send_notice(notice, "vendor_a", "id", "a@example.org") == ["钉钉"]
    body = payload(post.call_args)["msg"]["content"]
    for item in ("203.0.113.5", "/oct/demo/", "hero", "绑定", "请核对手指", "artist"):
        assert item in body
    assert ("有更新" if changes else "暂无可用") in body
    assert "密码" not in body


class FakeStep(StepComponent):
    def check_extra(self):
        return None

    def publish_to_ddline(self):
        return "job-1"


@pytest.mark.parametrize("error,job,status", [
    ("缺少预览文件", None, "回传校验未通过"),
    ("Traceback /srv/secret", None, "回传校验未通过"),
    ("", None, "发布任务提交失败"),
    ("", "job-1", "回传已接收"),
])
def test_receipt(post, error, job, status):
    step = FakeStep(Event("vendor", "/srv/ftp/vendor/rig_manifest.json", "hero", "rig",
                          version="v001", dst_path="/srv/w/private"))
    step.project = "demo"
    step.append_msg_ids("id")
    step.check_manifest_file = Mock(return_value=error)
    step.copy_to_w = Mock()
    step.publish_to_ddline = Mock(return_value=job)
    if job:
        step.process()
    else:
        with pytest.raises(StepProcessError):
            step.process()
    post.assert_called_once()
    data = payload(post.call_args)
    assert status in data["title"]
    for item in (status, "hero", "rig_manifest.json", "demo", "vendor"):
        assert item in data["text"]
    assert "/srv/" not in data["text"] and "Traceback" not in data["text"]
    assert ("发布任务已提交" in data["text"]) == bool(job)


@pytest.mark.parametrize("module,name", [
    ("behaviour.utils.warning_msg", "回传处理"),
    ("permissionmanager.core.warning_msg", "权限管理"),
    ("versionwatch.warning_msg", "文件监控"),
])
def test_alert(post, module, name):
    importlib.import_module(module).send_warning_message("测试异常")
    assert post.call_args.args[0].endswith("/simple2")
    message = payload(post.call_args)
    assert name in message["title"]
    assert "测试异常" in message["text"] and "建议处理" in message["text"]


def test_scan(post):
    send_simple_message({}, "每日比对", "id")
    assert "无需处理" in payload(post.call_args)["text"]
    send_simple_message({"errors": ["路径缺失"] * 51,
                         "need_to_update": ["demo|asset|hero|rig|main"]}, "每日比对", "id")
    msg = payload(post.call_args)
    assert "异常 51" in msg["title"] and "待更新 1" in msg["title"]
    assert "另有 1 项未展示" in msg["text"]
    assert "demo / asset / hero / rig / main" in msg["text"]


def test_job(post, monkeypatch):
    from behaviour.utils import deadline
    job = SimpleNamespace(id="job01", status="Failed", name="demo_publish", project_name="demo",
                          batch_name="rig", plugin_name="CommandLine", user_name="artist",
                          date_submit_str="2026-12-17")
    monkeypatch.setattr(deadline, "get_job_info", lambda _: job)
    deadline.send_job_info_to_user(job.id, "id", "文件检查失败")
    msg = payload(post.call_args)
    assert "执行失败" in msg["title"]
    assert "job01" in msg["text"] and "错误日志" in msg["text"]


def test_mail_error_does_not_repeat_ding(gui, post):
    data = dict(username="vendor_a", password="demo", frp_address="203.0.113.5", frp_port=21)
    post.return_value.json.side_effect = [{"code": 200}, {"code": 500}]
    failed = gui.send_notice(gui.account_notice(data), "vendor_a", "id", "a@example.org")
    assert failed == ["邮件"] and post.call_count == 2


def test_email_html(gui):
    notice = gui.account_notice(dict(username="vendor_a", password="<a>&b", frp_address="203.0.113.5", frp_port=21))
    body = gui.render_email(notice, "12:00")
    assert "&lt;a&gt;&amp;b" in body and "<a>" not in body
    task = SimpleNamespace(project="demo", entity="hero", step="rig", name="绑定", description="第一行\n第二行<script>")
    body = gui.render_email(gui.pack_notice("vendor_a", [task], "artist", None), "12:00")
    assert "第一行<br>第二行&lt;script&gt;" in body
    assert body.count("<h3") == 3 and body.count("<p ") >= 7


def test_service_email(monkeypatch):
    from email import message_from_string, policy
    from unittest.mock import MagicMock
    from permissionmanager.core.notify import Notify

    smtp = MagicMock()
    monkeypatch.setattr("smtplib.SMTP_SSL", smtp)
    content = "权限已更新。\r\n\r\n项目：A&B\n任务：<rig>"
    Notify("id", "user@example.org").send_email(
        "smtp.example.org", 465, "service", "dummy", "no-reply@example.org",
        "user@example.org", "权限更新", content,
    )
    server = smtp.return_value.__enter__.return_value
    server.sendmail.assert_called_once()
    msg = message_from_string(server.sendmail.call_args.args[2], policy=policy.default)
    assert msg["Subject"] == "权限更新"
    assert msg.get_content_type() == "multipart/alternative"
    assert msg.get_body(("plain",)).get_content().strip() == content.replace("\r\n", "\n")
    html = msg.get_body(("html",)).get_content()
    assert "十月文化" in html and "发送时间" in html and "权限更新" in html
    assert "权限已更新。<br><br>项目：A&amp;B<br>任务：&lt;rig&gt;" in html
