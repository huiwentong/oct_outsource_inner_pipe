"""collector 启动入口: uv run collector"""

from PySide6.QtWidgets import QApplication

from ui.collector import CollectorWindow
from ui.ftp_login import FtpLoginDialog
from ui.style import apply_style


def main() -> None:
    app = QApplication([])
    apply_style(app)
    if not FtpLoginDialog().exec():
        return

    window = CollectorWindow()
    window.show()
    app.exec()


if __name__ == "__main__":
    main()
