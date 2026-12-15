"""Collector 和 UserManager 共用的启动登录窗口。"""

from ftplib import error_perm

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout,
)

from utils.ftp import FtpClient


class _LoginThread(QThread):
    def __init__(self, password: str, parent: QDialog):
        super().__init__(parent)
        self.password = password
        self.error = "FTP 登录失败，请重试。"

    def run(self) -> None:
        try:
            FtpClient.login(self.password)
        except error_perm:
            self.error = "FTP 服务器拒绝登录，请检查账号和密码。"
        except Exception:
            self.error = "无法完成 FTP 登录，请检查网络和服务器配置。"
        else:
            self.error = ""
        finally:
            self.password = ""


class FtpLoginDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("FTP 登录")
        self.setMinimumWidth(340)
        self.worker = None
        layout = QVBoxLayout(self)
        self.status = QLabel("请输入 FTP 密码")
        layout.addWidget(self.status)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        layout.addWidget(self.password)
        self.buttons = QDialogButtonBox()
        self.buttons.addButton("登录", QDialogButtonBox.AcceptRole).setDefault(True)
        self.buttons.addButton("取消", QDialogButtonBox.RejectRole)
        self.buttons.accepted.connect(self._login)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

    def _login(self) -> None:
        password = self.password.text()
        if not password or self.worker is not None:
            self.password.setFocus()
            return
        self.password.clear()
        self.password.setEnabled(False)
        self.buttons.setEnabled(False)
        self.status.setText("正在验证 FTP 密码…")
        self.worker = _LoginThread(password, self)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _finished(self) -> None:
        error = self.worker.error
        self.worker.deleteLater()
        self.worker = None
        if not error:
            self.accept()
            return
        self.status.setText(error)
        self.buttons.setEnabled(True)
        self.password.setEnabled(True)
        self.password.setFocus()

    def reject(self) -> None:
        if self.worker is None:
            super().reject()
