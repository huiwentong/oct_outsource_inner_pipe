from pathlib import Path
import json
from abc import abstractmethod, ABC
from behaviour.utils.queueevent import Event
from behaviour import logger
from behaviour.utils.shotgun_method import check_shotgun_entitys
import shutil
from logger.notifications import format_message, send_ding


class StepProcessError(RuntimeError):
    """步骤组件处理失败时抛出的自定义异常"""

    def __init__(self, message: str, event: Event | None = None):
        self.event = event
        super().__init__(message)

    def __str__(self):
        base = super().__str__()
        if self.event:
            return f"{base} | {self.event.summery()}"
        return base



class StepComponent(ABC):

    def __init__(self, event:Event) -> None:
        self.event = event
        self.logger = logger
        self.msg_ids = []
        self.project = ""

    def append_msg_ids(self, id):
        self.msg_ids.append(id)
    
    def process(self):
        for check in (self.check_manifest_file, self.check_extra, self.check_shotgun):
            error = check()
            if error:
                self.logger.error(error)
                self.send_message("回传校验未通过", error)
                raise StepProcessError(str(error), self.event)

        self.copy_to_w()
        try:
            job_id = self.publish_to_ddline()
            if not job_id:
                raise RuntimeError("未获取到 Deadline 任务编号")
        except Exception as exc:
            self.logger.exception("提交 Deadline 发布任务失败")
            self.send_message("发布任务提交失败")
            raise StepProcessError(f"提交 Deadline 发布任务失败：{exc}", self.event) from exc
        self.logger.info(f"已提交发布任务 {job_id}，清单 {self.event.manifest_file}")
        self.send_message("回传已接收")

    def check_manifest_file(self):
        with Path(self.event.manifest_file).open('r') as f:
            data:dict = json.load(f)

        wrong_message = ''

        self.project = data.get("project", "")
        try:
            preview = data['previews']
            upload_file = data['upload_files']
            data['publish_options']
            entity_name = data['entity_name']
            asset_type = data['type']
            task_name = data['task_name']
            task_step = data['task_step']
            project = data['project']
            comment = data['comment']
        except KeyError as exc:
            return f"回传清单缺少字段：{exc.args[0]}"
        
        if not isinstance(preview, list) or not isinstance(upload_file, list):
            return "回传清单中的 previews 和 upload_files 必须是文件列表。"
        if not all(isinstance(name, str) and name for name in preview + upload_file):
            return "回传清单中存在无效的文件名，请检查预览文件和上传文件列表。"

        # 任务名本身可能带下划线（rough_layout / blocking_a），只去掉 _manifest 后缀
        manifest_name = Path(self.event.manifest_file).stem.removesuffix('_manifest')

        if manifest_name != task_name:
            self.logger.error(f'清单文件名对应任务 {manifest_name}，清单内填写的是 {task_name}，请保持一致。')
            wrong_message = f'清单文件名对应任务 {manifest_name}，清单内填写的是 {task_name}，请保持一致。'
            return wrong_message

        wrong_message = check_shotgun_entitys(project, entity_name, asset_type, task_name, task_step)
        

        root = Path(self.event.manifest_file).parent
        for file in preview + upload_file:
            path_file:Path = root / file
            # manifest 来自外包商：必须是相对路径（绝对路径在拷贝时 dst_folder / file 会变成复制到自身），
            # 且不能用 ../ 跳出回传目录
            if Path(file).is_absolute() or not path_file.resolve().is_relative_to(root.resolve()):
                wrong_message += f'文件{file}不在manifest所在目录内\n'
            elif not path_file.exists():
                wrong_message += f'未找到文件：{file}\n'

        if wrong_message:
            self.logger.error(wrong_message)
            return wrong_message



        if not comment:
            self.logger.error('没有找到备注！')
            return '回传清单缺少备注，请填写 comment 后重新提交。'



    @abstractmethod
    def check_extra(self) -> str:
        return ''



    def check_shotgun(self):
        error_msg = ''
        return error_msg


    def copy_to_w(self):
        dst_folder = Path(self.event.dst_path) / self.event.version
        source_folder = Path(self.event.manifest_file).parent
        if not source_folder.exists():
            raise FileNotFoundError(f"源路径不存在: {source_folder}")

        if not source_folder.is_dir():
            raise NotADirectoryError(f"源路径不是目录: {source_folder}")

        dst_folder.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copytree(
                str(source_folder),
                str(dst_folder),
                dirs_exist_ok=True
            )
        except Exception as e:
            raise RuntimeError(
                f"复制失败: {source_folder} -> {dst_folder}"
            ) from e
        


    @abstractmethod
    def publish_to_ddline(self):
        return ''


    def send_message(self, status, error=None):
        event = self.event
        title = f"{status} · {event.asset} / {event.step}"
        details = [
            f"项目：{self.project or '未识别'}",
            f"回传账户：{event.vendor}",
            f"清单：{Path(event.manifest_file).name}",
        ]
        sections = []
        if error:
            reason = str(error).strip()
            if isinstance(error, Exception) or "Traceback" in reason or "/srv/" in reason:
                intro = "系统未能完成校验，请联系项目负责人核查，暂勿重复上传。"
            else:
                intro = "请按下方提示检查文件，修正后重新回传。如有疑问，请联系项目负责人。"
                sections.append(("校验提示", reason.splitlines()))
        elif status == "发布任务提交失败":
            intro = "文件已收到，发布任务的提交结果未确认。请联系项目负责人核查，暂勿重复上传。"
        else:
            intro = "文件已通过校验，发布任务已提交。请等待处理结果，无需重复上传。"
            details.append(f"回传版本：{event.version}")
        sections.append(("回传信息", details))
        text = format_message(title, intro, sections)
        for uid in self.msg_ids:
            if not uid:
                continue
            try:
                send_ding(uid, title, text)
            except Exception:
                self.logger.exception("钉钉通知发送失败: %s", uid)
