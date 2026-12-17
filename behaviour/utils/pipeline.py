import asyncio
import importlib
from behaviour.utils.queueevent import Event
from behaviour.utils.hashing import hash_file
import traceback
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from behaviour.utils.warning_msg import send_warning_message
from dataclasses import asdict
from behaviour.utils.permissionmanager import get_users
from behaviour.dispatch_behav.core import StepProcessError
from queue import Empty
import json


executor = ThreadPoolExecutor(max_workers=10)


class PipelineStopped(RuntimeError):
    """记录导致队列退出的任务，统一在出口告警。"""


class Pipeline():

    def __init__(self, loop, logger, queue:asyncio.Queue, stream_queue:asyncio.Queue) -> None:
        self.loop = loop
        self.queue = queue
        self.stream_queue = stream_queue
        self.state_file = Path(os.environ['STATE_DIR']) / 'state.json'
        self.logger = logger
        self.module_hash = {}
        self._stop = asyncio.Event()

    async def run(self):
        self.logger.info(
            "behaviour 事件流水线 pipeline启动 queue=%s",
            id(self.queue),
        )

        try:
            if self.state_file.exists():
                event_list = self._safe_load_state()
                for event in event_list:
                    self.queue.put_nowait(
                        Event(**event)
                    )
                try:
                    self.state_file.unlink(missing_ok=True)
                    self.logger.info("已加载 %d 个历史事件并清理状态文件", len(event_list))
                except OSError as e:
                    self.logger.error("删除状态文件失败: %s", e)
                

            while not self._stop.is_set():
                try:
                    ev = await asyncio.wait_for(self.queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    ev = None
                if ev is not None:
                    self.logger.info(
                        "behaviour pipeline 捕获到事件 %s，队列剩余 %d",
                        ev.manifest_file,
                        self.queue.qsize(),
                    )
                    await self._process_event(ev)

            await self._flush_all()
        except Exception as exc:
            context = f"异常类型：{type(exc).__name__}"
            if isinstance(exc, PipelineStopped):
                context = str(exc)
            send_warning_message("回传处理队列异常退出，后续回传可能延迟。", context)
            self.logger.exception("pipeline 异常退出")
            raise
        
    def _safe_load_state(self) -> list[dict]:
        """安全加载状态文件，处理空文件和JSON格式错误"""
        try:
            size = self.state_file.stat().st_size
        except OSError:
            return []

        # ✅ 核心修复：空文件直接返回默认值
        if size == 0:
            self.logger.warning("状态文件为空，跳过加载: %s", self.state_file)
            return []

        try:
            with self.state_file.open('r', encoding='utf-8') as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            self.logger.error("状态文件JSON解析失败: %s，内容可能已损坏", e)
            # 备份损坏文件以便事后排查
            backup = self.state_file.with_suffix('.json.corrupt')
            try:
                self.state_file.rename(backup)
                self.logger.info("已备份损坏的状态文件至: %s", backup)
            except OSError:
                pass
            return []
        except OSError as e:
            self.logger.error("读取状态文件失败: %s", e)
            return []

        if not isinstance(data, list):
            self.logger.error("状态文件格式错误，期望list但得到 %s", type(data).__name__)
            return []

        return data

    async def _process_event(self, event: Event):
        step = event.step
        try:
            module = importlib.import_module(f'behaviour.dispatch_behav.{step}')

            if self.module_hash.get(step):
                module_file = module.__file__
                if not module_file:
                    raise RuntimeError(f"无法获取模块 {step} 的文件路径")
                current_hash = hash_file(module_file)
                if self.module_hash[step] != current_hash:
                    importlib.reload(module)
                    self.module_hash[step] = current_hash
            else:
                module_file = module.__file__
                if not module_file:
                    raise RuntimeError(f"无法获取模块 {step} 的文件路径")
                self.module_hash[step] = hash_file(module_file)

            vendor_name = event.manifest_file.split('/')[3]
            userlist = get_users(user_name=vendor_name)
            if not userlist:
                # 账号不存在时 userlist[0] 会越界并阻塞整个 pipeline，这里直接拒收本次回传
                msg = f'找不到外包商账号 {vendor_name}，已拒收本次回传'
                try:
                    send_warning_message(msg, f"回传清单：{event.manifest_file}", action="请核实外包方账户与上传目录是否匹配。")
                except Exception:
                    # 通知失败也要正常拒收当前事件，不能让异常阻塞后续队列
                    self.logger.exception('未知账号拒收通知发送失败')
                raise StepProcessError(msg, event)

            component = module.Component(event)
            component.append_msg_ids(userlist[0]['dingtalk_id'])
            await self.loop.run_in_executor(executor, component.process)
            self.logger.info(f'事件 {event.manifest_file} 处理完成'+event.summery())
        except StepProcessError:
            self.logger.error(f'导入模块{step}时出现常规捕获性错误')
            self.logger.error(traceback.format_exc())
        except Exception as exc:
            self.queue.put_nowait(event)
            self.logger.error(f'导入模块{step}时出现意外的错误')
            self.logger.error(traceback.format_exc())
            await self._flush_all()
            raise PipelineStopped(
                f"异常类型：{type(exc).__name__}\n环节：{step}\n清单：{event.manifest_file}"
            ) from exc




    async def _flush_all(self):
        if not self.state_file.exists():
            self.state_file.touch()
        event_list = self._safe_load_state()
        event_list = event_list or []
        while True:
            try:
                event = self.queue.get_nowait()
                event_list.append(asdict(event))
            except asyncio.QueueEmpty:
                break
            except Empty:
                break
        with self.state_file.open('w') as f:
            json.dump(event_list, f, indent=4)

    

    def stop(self):
        self._stop.set()