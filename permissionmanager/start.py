import os
import pwd
import subprocess
from pathlib import Path
import psycopg2
from permissionmanager.core.user_manager import Database, FTPUserManager
from permissionmanager.core.warning_msg import send_warning_message
from logger.core import get_log
import traceback

logger = get_log("permissionmanager")

def user_exists(username: str) -> bool:
    try:
        pwd.getpwnam(username)
        return True
    except KeyError:
        return False


def create_ftp_user(
    username: str,
    password: str,
    home: str = "/srv/ftp",
):
    if not user_exists(username):
        subprocess.run(
            [
                "useradd",
                "-m",
                "-d", home,
                "-s", "/bin/bash",
                username,
            ],
            check=True,
        )

        # 设置密码
        subprocess.run(
            ["chpasswd"],
            input=f"{username}:{password}\n",
            text=True,
            check=True,
        )

    # 创建 FTP 目录
    ftp_dir = Path(home)
    ftp_dir.mkdir(parents=True, exist_ok=True)

    # chown -R username:username /srv/ftp
    subprocess.run(
        [
            "chown",
            "-R",
            f"{username}:{username}",
            str(ftp_dir),
        ],
        check=True,
    )

    # chmod -R u+rwX /srv/ftp
    subprocess.run(
        [
            "chmod",
            "-R",
            "u+rwX",
            str(ftp_dir),
        ],
        check=True,
    )


def prepare_vsftpd_log():
    log_dir = Path("/var/log/vsftpd")
    log_file = log_dir / "vsftpd.log"

    # mkdir -p /var/log/vsftpd
    log_dir.mkdir(parents=True, exist_ok=True)

    # touch /var/log/vsftpd/vsftpd.log
    log_file.touch(exist_ok=True)

    # chmod 666 /var/log/vsftpd/vsftpd.log
    os.chmod(log_file, 0o666)



def fill_by_db():
    db = Database()
    users = db.get_users()
    groups = db.get_groups()
    for group in groups:
        logger.info(f'create group {group["name"]}')
        FTPUserManager.create_group(
            groupname=group['name'],
            description=group['description'],
            db=False,
            gid=group['gid']
        )


    for user in users:
        logger.info(f'create user {user["name"]}')
        FTPUserManager.create_user(
            username=user['name'],
            password=user['password'],
            home=user['home'],
            ding=user['dingtalk_id'],
            email=user['email'],
            description=user['description'],
            db=False,
            uid=user['uid']
        )
        
        user_groups = db.get_user_groups(user['name'])
        g_names = [g['group_name'] for g in user_groups]
        FTPUserManager.set_user_group(
            username=user['name'],
            groupnames=g_names,
            db=False
        )

        # all_groups = [g['name'] for g in db.get_groups()]
        # FTPUserManager.set_user_group(
        #     username='oip_admin',
        #     groupnames=all_groups,
        #     db=False
        # )

def acl_has_group(path: Path, group: str) -> bool:
    result = subprocess.run(
        ["getfacl", "-cp", str(path)],
        capture_output=True,
        text=True,
        check=True,
    )

    prefix = f"group:{group}:"

    return any(
        line.startswith(prefix)
        for line in result.stdout.splitlines()
    )


def repair_oct_permissions(base: Path):
    # 前四层由项目、实体和环节组控制，只有环节下的子目录允许 other 列目录。
    deep_dir = ["-type", "d", "-path", f"{base}/*/*/*/*/*"]
    wrong_dir = ["(", "!", "-perm", "-005", "-o", "-perm", "/002", ")"]
    wrong_file = ["-type", "f", "(", "!", "-perm", "-004", "-o", "-perm", "/003", ")"]
    logger.info("开始修复 %s 历史权限，普通文件 other=r--，环节子目录 other=r-x", base)
    # 默认 ACL 只影响新建内容。分别修复已有目录和文件，保留命名组及 mask。
    subprocess.run(
        [
            "find", str(base),
            "(", "-type", "d",
            "-exec", "setfacl", "-n", "-m", "d:o::r-x", "{}", "+", ")",
            ",", "(", *deep_dir, *wrong_dir, "-exec", "chmod", "o=rx", "{}", "+", ")",
            ",", "(", *wrong_file, "-exec", "chmod", "o=r", "{}", "+", ")",
        ],
        check=True,
    )
    # 等待所有批次结束后再复查，避免在 -exec ... + 执行前读取旧权限。
    result = subprocess.run(
        [
            "find", str(base),
            "(", *deep_dir, *wrong_dir, "-o", *wrong_file, ")",
            "-print0", "-quit",
        ],
        check=True, stdout=subprocess.PIPE,
    )
    if result.stdout:
        path = os.fsdecode(result.stdout.rstrip(b"\0"))
        raise RuntimeError(f"FTP 历史权限修复后仍不符合要求：{path!r}")
    logger.info("%s 历史文件及环节子目录 other 权限复查通过", base)


def refresh_file_acs():
    if not os.path.exists('/srv/ftp/oct'):
        logger.warning("/srv/ftp/oct 不存在，跳过历史权限修复")
        return
    
    subprocess.run(
        [
            'setfacl',
            '-m',
            'd:u::rwx,d:g::rwx,d:o::r-x',
            '/srv/ftp/oct'
        ],
        check=True,
    )
    base = Path("/srv/ftp/oct")
    subprocess.run(
        [
            'setfacl',
            '-m',
            f'o:r-x',
            str(base)
        ],
        check=True,
    )

    for root, dirs, files in os.walk(base):
        path = Path(root)
        parts = path.relative_to(base).parts


        
        if len(parts) in (1, 2):
            group = parts[0]
            if not FTPUserManager.group_exists(group):
                FTPUserManager.create_group(group, 'docker init auto create')
            
            # if not acl_has_group(path, group):
            subprocess.run(
                [
                    'setfacl',
                    '-m',
                    f'g:{group}:r-x,o:--x',
                    str(path)
                ],
                check=True,
            )

        elif len(parts) == 3:
            entity = parts[2]
            if not FTPUserManager.group_exists(entity):
                FTPUserManager.create_group(entity, 'docker init auto create')

            # if not acl_has_group(path, entity):
            subprocess.run(
                [
                    'setfacl',
                    '-m',
                    f'g:{entity}:r-x,o:--x',
                    str(path)
                ],
                check=True,
            )
            
        elif len(parts) == 4:
            # 更深层的目录和文件由下面的 find 统一处理。
            dirs.clear()
            step = parts[3]
            if not FTPUserManager.group_exists(step):
                FTPUserManager.create_group(step, 'auto create')
            
            # if not acl_has_group(path, step):
            subprocess.run(
                [
                    'setfacl',
                    '-m',
                    f'g:{step}:r-x,o:--x',
                    str(path)
                ],
                check=True,
            )
            subprocess.run(
                [
                    'setfacl',
                    '-d',
                    '-m',
                    f'g:{step}:r-x,o:r-x',
                    str(path)
                ],
                check=True,
            )
    repair_oct_permissions(base)

    # /srv/ftp/{user}
    #
    # 例如：
    # /srv/ftp/yuanli
    # /srv/ftp/hongli
    #
    # owner = user
    # group = oip_admin
    # oip_admin = r-x
    #
    # 并通过 default ACL 让未来创建的文件/目录继承。
    # ---------------------------------------------------------

    ftp_base = Path("/srv/ftp")

    if not ftp_base.exists():
        return

    # if not FTPUserManager.group_exists("oip_admin"):
    #     FTPUserManager.create_group(
    #         "oip_admin",
    #         "ftp admin group"
    #     )

    for user_dir in ftp_base.iterdir():

        if not user_dir.is_dir():
            continue

        username = user_dir.name

        # 跳过 oct
        if username == "oct":
            continue

        # 用户不存在就跳过
        if not user_exists(username):
            continue

        subprocess.run(
            [
                "chown",
                "-R",
                f"{username}:oip_admin",
                str(user_dir),
            ],
            check=True,
        )


        subprocess.run(
            [
                "setfacl",
                "-R",
                "-m",
                "g:oip_admin:r-x,o:---",
                str(user_dir),
            ],
            check=True,
        )

        for root, dirs, files in os.walk(user_dir):
            path = Path(root)
            subprocess.run(
                [
                    "setfacl",
                    "-m",
                    "d:u::rwx,"
                    "d:g::r-x,"
                    "d:g:oip_admin:r-x,"
                    "d:o::---",
                    str(path),
                ],
                check=True,
            )


def start():
    passw = os.environ['FTP_PASS']
    if not passw:
        raise RuntimeError("FTP_PASS is not set in environment variables.")
    create_ftp_user(
        username="oip_admin",
        password=passw,
    )
    prepare_vsftpd_log()
    logger.info("Starting sync ftp users and groups...")
    try:
        fill_by_db()
        refresh_file_acs()
    except Exception as e:
        send_warning_message("权限初始化失败，文件授权和用户组创建可能未完成。", f"异常类型：{type(e).__name__}")
        logger.error(traceback.format_exc())
        raise RuntimeError(e)
