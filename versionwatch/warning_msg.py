from logger.notifications import alert, format_message, send_ding


def send_warning_message(msg, context="", action="检查监控服务、挂载目录和下游服务的连接状态。"):
    return alert("文件监控（versionwatch）", msg, action, context)


MAX_ITEMS_PER_SECTION = 50


def _limited(items):
    lines = items[:MAX_ITEMS_PER_SECTION]
    if len(items) > len(lines):
        lines.append(f"另有 {len(items) - len(lines)} 项未展示，请查看本次扫描日志。")
    return lines


def send_simple_message(msg, title, user):
    if isinstance(msg, dict):
        errors = msg.get("errors") or []
        updates = msg.get("need_to_update") or []
    else:
        errors, updates = msg
    title = f"{title} · 异常 {len(errors)} 项 · 待更新 {len(updates)} 项"
    if errors:
        intro = "部分文件无法比对，请先核对路径和文件是否存在。"
    elif updates:
        intro = "FTP 与制作盘的文件存在差异，请确认版本后更新物料。"
    else:
        intro = "本次比对未发现异常或待更新项，无需处理。"
    if updates and errors:
        intro += "另有文件版本差异，请确认后更新物料。"
    text = format_message(title, intro, [
        ("无法比对", _limited(errors)),
        ("待核对版本 · 项目 / 类型 / 名称 / 环节 / 子目录",
         _limited([item.replace("|", " / ") for item in updates])),
    ])
    return send_ding(user, title, text).json()
