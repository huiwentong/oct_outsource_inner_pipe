from logger.notifications import alert


def send_warning_message(msg, context="", action="检查收包队列和任务状态，确认文件是否需要重新处理。"):
    return alert("回传处理（behaviour）", msg, action, context)
