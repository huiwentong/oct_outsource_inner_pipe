from logger.notifications import alert


def send_warning_message(msg, context="", action="检查用户组创建结果和 FTP 目录权限，恢复后核对授权。"):
    return alert("权限管理（permissionmanager）", msg, action, context)
