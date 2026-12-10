from fastapi import Depends, FastAPI, HTTPException, Response, Request, Header
from fastapi.sse import EventSourceResponse, ServerSentEvent
from collections.abc import AsyncIterable
from . import logger
import asyncio
from contextlib import asynccontextmanager
from behaviour.utils.pipeline import Pipeline
from behaviour.utils.queueevent import make_event, Event
from behaviour.utils import shotgun_method
from dataclasses import asdict
import requests
import hmac
import hashlib
import time
import secrets
import base64
from typing import Annotated, Optional
import json
from pydantic import BaseModel
import httpx

import logging


class HealthFilter(logging.Filter):
    def filter(self, record):
        return "/health" not in record.getMessage()


logging.getLogger("uvicorn.access").addFilter(HealthFilter())

_http_client: Optional[httpx.Client] = None

def get_http_client() -> httpx.Client:
    global _http_client
    if _http_client is None:
        _http_client = httpx.Client(
            base_url="http://vsftpd:8000",
            timeout=httpx.Timeout(3.0, connect=2.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            headers={"Accept": "application/json"},
        )
    return _http_client

def _fetch_users() -> dict[str, dict]:
    """从上游拉用户表。生产级：超时、状态码、JSON 结构、异常全部处理。"""
    client = get_http_client()
    try:
        resp = client.get("/get_user")
    except httpx.TimeoutException:
        logger.error("get_user 上游超时")
        raise HTTPException(status_code=503, detail="auth service unavailable")
    except httpx.HTTPError:
        logger.exception("get_user 上游请求失败")
        raise HTTPException(status_code=503, detail="auth service unavailable")
    if resp.status_code != 200:
        logger.error("get_user 上游返回异常状态码: %s", resp.status_code)
        raise HTTPException(status_code=503, detail="auth service unavailable")
    try:
        data = resp.json()
        users = data.get("users") if isinstance(data, dict) else data
        if not isinstance(users, list):
            raise ValueError("users field must be a list")
        return {u["name"]: u for u in users}
    except (ValueError, KeyError, TypeError):
        logger.exception("get_user 上游返回结构不符合预期")
        raise HTTPException(status_code=502, detail="auth service bad response")


def _fetch_ug_maps() -> dict[str, list[str]]:
    client = get_http_client()
    try:
        resp = client.get("/ug_maps")
    except httpx.TimeoutException:
        logger.error("get_ug_maps 上游超时")
        raise HTTPException(status_code=503, detail="auth service unavailable")
    except httpx.HTTPError:
        logger.exception("get_ug_maps 上游请求失败")
        raise HTTPException(status_code=503, detail="auth service unavailable")
    if resp.status_code != 200:
        logger.error("get_ug_maps 上游返回异常状态码: %s", resp.status_code)
        raise HTTPException(status_code=503, detail="auth service unavailable")
    try:
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("ug_maps response must be a dictionary")
        ug_maps = data.get("ugmaps")
        if not isinstance(ug_maps, dict):
            ug_maps = data
        return ug_maps
    except (ValueError, KeyError, TypeError):
        logger.exception("get_ug_maps 上游返回结构不符合预期")
        raise HTTPException(status_code=502, detail="auth service bad response")


def classify_user_groups(
    ug_maps: dict[str, list[str]],
) -> dict[str, dict[str, list[str]]]:
    """将每个用户的权限组按项目、实体和环节分类。"""
    project_codes = shotgun_method.get_all_project_codes()
    if isinstance(project_codes, str):
        raise RuntimeError(f"获取项目 code 失败: {project_codes}")

    project_codes = set(project_codes)
    step_codes = set(shotgun_method.STEP_MAP.values())
    classified = {}
    for user, groups in ug_maps.items():
        categories = {
            "project": [],
            "entity": [],
            "step": [],
        }
        for group in groups:
            if group in project_codes:
                category = "project"
            elif group in step_codes:
                category = "step"
            else:
                category = "entity"
            categories[category].append(group)
        classified[user] = categories
    return classified


queue = asyncio.Queue()
stream_queue = asyncio.Queue()
vendor_sse = set()  # 记录哪些 vendor 正在使用 SSE，避免重复推送


class OberserveOctData(BaseModel):
    rel_path: str
    vendors: list[str]
    event_type: str
    checksum: Optional[str] = None
    timestamp: int

class QuerySGData(BaseModel):
    token: str
    project: str
    entity: str
    task_name: list

class TokenRequest(BaseModel):
    vendor: str
    passwd: str

@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()
    pip = Pipeline(loop, logger=logger, queue=queue, stream_queue=stream_queue)
    task = loop.create_task(pip.run())
    logger.info(f'behaviour pipeline 启动！{id(queue)}')
    try:
        yield
    finally:
        pip.stop()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("behaviour pipeline 异常退出")


app = FastAPI(lifespan=lifespan)


SECRET_KEY = b"change-me-to-a-long-random-secret"
TOKEN_TTL = 300  


def _sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def create_token(vendor: str, ttl: int = TOKEN_TTL) -> str:
    payload = {
        "sub": vendor,
        "exp": int(time.time()) + ttl,
        "jti": secrets.token_urlsafe(8),
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(SECRET_KEY, body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}"


def verify_token(token: str) -> dict:
    try:
        body, sig_b64 = token.split(".", 1)
    except ValueError:
        raise HTTPException(status_code=401, detail="invalid token format")

    expected = hmac.new(SECRET_KEY, body.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _b64url_decode(sig_b64)):
        raise HTTPException(status_code=401, detail="invalid signature")

    payload = json.loads(_b64url_decode(body))
    if payload["exp"] < int(time.time()):
        raise HTTPException(status_code=401, detail="token expired")
    return payload



@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.get("/observe_manifest")
def observe(manifest_path: str, vendor:str):
    try:
        manifest_path = '/srv/ftp/' + manifest_path


        event = make_event(manifest_path=manifest_path, vendor=vendor)

    except ValueError as e:
        logger.warning(
            "创建 Event 失败，manifest=%s，原因：%s",
            manifest_path,
            e,
        )
        raise HTTPException(
            status_code=400,
            detail=str(e),
        )

    except Exception:
        logger.exception(
            "创建 Event 时发生未知错误，manifest=%s",
            manifest_path,
        )
        raise HTTPException(
            status_code=500,
            detail="创建事件失败",
        )

    queue.put_nowait(event)

    return {
        "status": "queued",
        "event": asdict(event),
    }


@app.post("/observe_oct")
def observe_oct(data: OberserveOctData):
    try:
        dataraw = data.model_dump()

    except ValueError as e:
        logger.warning(
            "创建 Event 失败，manifest=%s，原因：%s",
            data.rel_path,
            e,
        )
        raise HTTPException(
            status_code=400,
            detail=str(e),
        )

    except Exception:
        logger.exception(
            "创建 Event 时发生未知错误，manifest=%s",
            data.rel_path,
        )
        raise HTTPException(
            status_code=500,
            detail="创建事件失败",
        )

    stream_queue.put_nowait(dataraw)
    logger.info(f"创建 stream Event 成功，{str(dataraw)}")

    return {
        "status": "queued",
        "event": dataraw
    }


@app.post("/auth/token")
def issue_token(req: TokenRequest, request: Request):
    all_users = _fetch_users()
    user = all_users.get(req.vendor)

    if not user or "password" not in user:
        hmac.compare_digest(_sha256_hex(req.passwd), _sha256_hex("dummy"))
        raise HTTPException(status_code=401, detail="invalid credentials")

    stored = _sha256_hex(user["password"])
    if not hmac.compare_digest(stored, _sha256_hex(req.passwd)):
        logger.warning("登录失败 vendor=%s ip=%s", req.vendor, request.client.host)
        raise HTTPException(status_code=401, detail="invalid credentials")

    logger.info("登录成功 vendor=%s ip=%s", req.vendor, request.client.host)
    token = create_token(req.vendor)
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_TTL}



@app.get('/all_available_fields')
def all_available_field(token: str = Header(...)):
    try:
        logger.info(token)
        token_payload = verify_token(token)
        vendor = token_payload["sub"]
        ug_maps = classify_user_groups(_fetch_ug_maps())
        dataraw = ug_maps[vendor]
    except Exception:
        logger.exception(
            f"查询时发生未知错误"
        )
        raise HTTPException(
            status_code=500,
            detail="查询 SG 失败",
        )
    return {
        "status": "success",
        "sg_data": dataraw
    }


@app.post("/query_sg_entity_task")
def query_sg(query_data: QuerySGData):
    try:
        token_payload = verify_token(query_data.token)
        vendor = token_payload["sub"]
        ug_maps = _fetch_ug_maps()
        groups = ug_maps.get(vendor, [])

        if not query_data.entity in groups or not query_data.project in groups:
            raise HTTPException(status_code=403, detail="vendor does not have permission for this entity")

        dataraw = shotgun_method.get_entity_task_infos(query_data.project, query_data.entity, query_data.task_name)
        if isinstance(dataraw, str):
            raise HTTPException(status_code=403, detail=dataraw)
        
    except ValueError as e:
        raise HTTPException(
            status_code=500,
            detail=e,
        )
    
    except Exception:
        logger.exception(
            f"查询 SG 时发生未知错误，请求体：{query_data.model_dump()}"
        )
        raise HTTPException(
            status_code=500,
            detail="查询 SG 失败",
        )
    
    return {
        "status": "success",
        "sg_data": dataraw
    }


@app.get("/query_sg_tasks")
def query_sg_tasks(project: str, entity: str, token: str = Header(...)):
    try:
        token_payload = verify_token(token)
        vendor = token_payload["sub"]
        ug_maps = _fetch_ug_maps()
        groups = ug_maps.get(vendor, [])

        if not entity in groups or not project in groups:
            raise HTTPException(status_code=403, detail="vendor does not have permission for this entity")

        dataraw = shotgun_method.get_tasks(project, entity)
        if isinstance(dataraw, str):
            raise HTTPException(status_code=403, detail=dataraw)
        
    except ValueError as e:
        raise HTTPException(
            status_code=500,
            detail=e,
        )
    
    except Exception:
        logger.exception(
            f"查询 SG 时发生未知错误，请求体：project={project}, entity={entity}"
        )
        raise HTTPException(
            status_code=500,
            detail="查询 SG 失败",
        )
    
    return {
        "status": "success",
        "sg_data": dataraw
    }


def _authorize_stream(vendor: str, token: str) -> tuple[str, float]:
    verified = verify_token(token)
    if verified["sub"] != vendor:
        raise HTTPException(status_code=403, detail="token does not match vendor")

    if vendor in vendor_sse:
        raise HTTPException(status_code=409, detail="vendor already has an active SSE connection, please contact support if you need multiple connections")

    vendor_sse.add(vendor)
    return vendor, verified["exp"] 


@app.get("/items/stream", response_class=EventSourceResponse)
async def stream_items(
    request: Request,
    vendor_and_exp: Annotated[tuple[str, float], Depends(_authorize_stream)],
) -> AsyncIterable[ServerSentEvent]:
    
    vendor, exp = vendor_and_exp
    try:
        while True:
            if time.time() >= exp:          # token 到期，主动断开
                yield ServerSentEvent(
                    event="stream_end",
                    data={"reason": "token_expired", "message": "token 已过期，请重新连接"},
                )
                break
            if await request.is_disconnected():
                break

            try:
                rawdata:dict = await asyncio.wait_for(stream_queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ServerSentEvent(comment="ping")   # 心跳
                continue

            if vendor not in rawdata.get("vendors", []):
                continue

            yield ServerSentEvent(
                data=rawdata,
                event="item_update",
                id=str(rawdata['timestamp']),
            )
        
    except Exception:
        logger.exception("SSE send event failed for vendor=%s", vendor)
    finally:
        vendor_sse.discard(vendor)

