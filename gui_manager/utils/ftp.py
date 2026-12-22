from __future__ import annotations

import ftplib
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from typing import Optional
from utils.hashing import hash_file
from utils.db import Database
from ftplib import FTP_TLS, error_perm

from utils.config import server_config


def _split_remote_dir(remote_dir: str) -> list[str]:
    """把远程路径拆成逐级目录列表，便于逐层创建。"""
    parts = remote_dir.replace("\\", "/").split("/")
    return [p for p in parts if p]


class FTPSessionReuseFTP_TLS(ftplib.FTP_TLS):
    """支持 TLS 会话复用的 FTPS 客户端。

    某些 FTPS 服务器会要求数据连接复用控制连接的 TLS 会话，
    否则上传/下载时会报：
        522 SSL connection failed: session reuse required
    """

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        if self._prot_p:
            conn = self.context.wrap_socket(
                conn,
                server_hostname=self.host,
                session=self.sock.session,
            )
        return conn, size


class FtpClient:
    """从配置读取服务器和账号，密码由调用方提供或复用本次登录。

    用法::

        with FtpClient() as ftp:
            ftp.upload_dir(Path(r"D:/project/asset"), "/oct/mk2/asset")

    后续需要更多操作（下载、删除、重命名等）时直接扩展此类即可。
    """

    _session_password: str | None = None

    @classmethod
    def login(cls, password: str) -> None:
        """通过 FTPS 验证后，仅在当前进程中保留密码。"""
        with cls(password=password):
            cls._session_password = password

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        user: Optional[str] = None,
        password: Optional[str] = None,
    ):
        cfg = server_config()
        self.host = host or cfg.get("server_ip", "127.0.0.1")
        self.port = port or int(cfg.get("ftp_port", 21))
        self.user = user or cfg.get("ftp_user", "")
        self.password = password if password is not None else self._session_password
        if not self.password:
            raise ValueError("请输入 FTP 密码")
        self.db = Database()

    def connect(self) -> FTPSessionReuseFTP_TLS:
        ftp = FTPSessionReuseFTP_TLS()
        try:
            ftp.connect(self.host, self.port, timeout=30)
            ftp.login(self.user, self.password)
            ftp.prot_p()
        except Exception:
            ftp.close()
            raise
        return ftp

    def __enter__(self):
        self._ftp = self.connect()
        self._known_dirs: set[str] = set()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            self._ftp.quit()
        except Exception:
            self._ftp.close()

    def _run_with_retry(self, action: str, operation: Callable[[], None]) -> None:
        for attempt in range(3):
            try:
                if attempt:
                    self._ftp = self.connect()
                operation()
                return
            except (EOFError, ConnectionError, TimeoutError, ssl.SSLEOFError,
                    ssl.SSLZeroReturnError, ftplib.error_temp) as exc:
                self._ftp.close()
                if attempt == 2:
                    raise ConnectionError(f"{action} 重试两次后仍失败：{exc!r}") from exc
                print(f"{action} 失败（{exc!r}），重新连接并重试 {attempt + 1}/2")
                time.sleep(2 ** attempt)

    def ensure_remote_dir(self, remote_dir: str) -> None:
        """逐级创建远程目录（目录已存在时不报错）。"""
        current = ""
        for part in _split_remote_dir(remote_dir):
            current = f"{current}/{part}"
            if current in self._known_dirs:
                continue
            self._run_with_retry(f"创建目录 {current}", lambda: self._mkdir(current))
            self._known_dirs.add(current)

    def _mkdir(self, path: str) -> None:
        try:
            self._ftp.mkd(path)
        except error_perm as exc:
            # 550 也可能表示无权创建，确认目录可访问后才缓存。
            if not str(exc).startswith("550"):
                raise
            previous = self._ftp.pwd()
            try:
                self._ftp.cwd(path)
            except error_perm:
                raise exc
            self._ftp.cwd(previous)

    def upload_file(self, local_path: Path, remote_path: str) -> str:
        """上传单个文件, 远程内容相同则跳过. 返回本地文件指纹 (供判断外包方是否有更新)."""
        remote_path = remote_path.replace("\\", "/")
        self.ensure_remote_dir(str(Path(remote_path).parent))

        db_remote_path = "oct/" + remote_path.split("oct/")[1]
        file_status = self.db.get_file_status(db_remote_path)
        cs = file_status.get('checksum') if file_status else None
        checksum = hash_file(local_path)
        if checksum == cs:
            print(f"文件 {local_path} 与远程 {remote_path} 相同，跳过上传。")
            return checksum

        def upload():
            # 每次重试都从文件开头重新上传，覆盖中断的部分。
            with Path(local_path).open("rb") as fh:
                print(f"上传: {local_path} -> {remote_path}")
                self._ftp.storbinary(f"STOR {remote_path}", fh)

        self._run_with_retry(f"上传 {remote_path}", upload)
        return checksum

    def upload_dir(self, local_dir: Path, remote_dir: str) -> None:
        """递归上传本地目录到远程目录。"""
        remote_dir = remote_dir.replace("\\", "/")
        self.ensure_remote_dir(remote_dir)
        local_dir = Path(local_dir)

        for path in local_dir.iterdir():
            remote_path = f"{remote_dir}/{path.name}"

            if path.is_file():
                self.upload_file(path, remote_path)

            elif path.is_dir():
                self.upload_dir(path, remote_path)


if __name__ == "__main__":
    print("FTP 上传工具。请在自己的代码中调用 FtpClient，例如：")
    print("    from utils.ftp import FtpClient")
    print("    with FtpClient() as ftp:")
    print("        ftp.upload_dir(Path(r'D:/data'), '/oct/mk2/asset')")
