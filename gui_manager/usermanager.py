"""usermanager 启动入口: uv run usermanager"""

from PySide6.QtWidgets import QApplication

from ui.ftp_login import FtpLoginDialog
from ui.style import apply_style
from ui.usermanager import UserManagerWindow


def main() -> None:
    app = QApplication([])
    apply_style(app)
    if not FtpLoginDialog().exec():
        return

    window = UserManagerWindow()
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
