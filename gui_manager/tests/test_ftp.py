import ftplib
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch


class UploadTests(unittest.TestCase):
    def setUp(self):
        # 支持从仓库根目录运行，无需加载 GUI 的服务器配置。
        gui_root = str(Path(__file__).resolve().parents[1])
        self.enterContext(patch.object(sys, "path", [gui_root, *sys.path]))
        self.enterContext(patch.dict(sys.modules, {
            "utils.db": Mock(), "utils.config": Mock(),
        }))
        from utils.ftp import FtpClient

        self.enterContext(patch("utils.ftp.time.sleep"))
        self.enterContext(patch("utils.ftp.server_config", return_value={}))
        db = self.enterContext(patch("utils.ftp.Database"))
        db.return_value.get_file_status.return_value = None
        self.sessions = [Mock() for _ in range(3)]
        self.connect = self.enterContext(patch.object(
            FtpClient, "connect", side_effect=self.sessions
        ))
        self.client = self.enterContext(FtpClient(password="test"))

    def test_disconnect_during_mkdir_and_upload(self):
        first, second, third = self.sessions
        first.mkd.side_effect = [None, EOFError()]
        second.mkd.side_effect = [ftplib.error_perm("550 Already exists"), None]
        second.pwd.return_value = "/"

        def interrupt(command, stream):
            stream.read(2)
            raise EOFError()

        uploaded = {}
        second.storbinary.side_effect = interrupt
        third.storbinary.side_effect = lambda cmd, fh: uploaded.update({cmd: fh.read()})
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "0010").mkdir()
        for name in ("a.jpg", "b.jpg"):
            (root / "0010" / name).write_bytes(name.encode())
        self.client.upload_dir(root, "/oct/deps")

        self.assertEqual(first.mkd.call_args_list, [call("/oct"), call("/oct/deps")])
        self.assertEqual(second.cwd.call_args_list, [call("/oct/deps"), call("/")])
        self.assertEqual(second.mkd.call_args_list, [call("/oct/deps"), call("/oct/deps/0010")])
        third.mkd.assert_not_called()
        self.assertEqual(uploaded, {
            "STOR /oct/deps/0010/a.jpg": b"a.jpg",
            "STOR /oct/deps/0010/b.jpg": b"b.jpg",
        })

    def test_retry_limit(self):
        for session in self.sessions:
            session.mkd.side_effect = EOFError()
        with self.assertRaisesRegex(ConnectionError, "/oct"):
            self.client.ensure_remote_dir("/oct")
        self.assertEqual(self.connect.call_count, 3)

    def test_permission_error_is_not_cached(self):
        session = self.sessions[0]
        session.mkd.side_effect = [ftplib.error_perm("550 Denied"), None]
        session.cwd.side_effect = ftplib.error_perm("550 Missing")
        with self.assertRaisesRegex(ftplib.error_perm, "Denied"):
            self.client.ensure_remote_dir("/oct")
        self.client.ensure_remote_dir("/oct")
        self.assertEqual(session.mkd.call_count, 2)
        self.assertEqual(self.connect.call_count, 1)
