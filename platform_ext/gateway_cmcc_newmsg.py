"""中国移动新消息（5G 消息）通道 —— 作为 octop-gateway 的自定义 BaseChannel。

把「中国移动新消息 Channel」（官方 OpenClaw 插件 cmcc-newmsg）的协议用 Python 复刻，
接入 multi-agent 的统一 gateway 通讯器体系，从而与微信/飞书/企业微信等一样：
在「通讯器」前端面板配置 API Key / 服务地址，可启停、可自动启动、配置存
platform_ext.gateway.instances。

协议（从官方插件包 @openclaw/cmcc-newmsg-channel 1.0.0 的 dist 逆向得出）：
- WebSocket 长连：wss://5gvas01.cmicmaap.com/gtw-ai/openclaw/ws/msg
  握手带 header `X-API-Key: <apiKey>`
- 连上后发送认证帧：{"type":"auth","apiKey":...,"version":...}
  服务端回 {"type":"auth_ok"} / {"type":"auth_failed","message":...}
- 心跳：每 15s 发 {"type":"ping"}，10s 内未收到 pong 则断开重连
- 出站文本：{"type":"send","apiKey":...,"to":<手机号>,"content":...,"messageId":...}
- 出站富媒体：同上 + mediaType/mediaUrl/mediaFileName/mediaMimeType/mediaSize/thumbnailUrl
- 入站：type = "message" | "text_message" | "media_message"
  字段：messageId|id、from|phone、content、timestamp、mediaType、mediaUrl、
        mediaFileName、thumbnailUrl、mediaSize、mediaMimeType
- 富媒体上传：POST {uploadUrl}/upload（multipart 字段名 file，header X-Api-Key）
  响应 {"code":10200,"message":"成功","data":"<mediaUrl>"}

数据流与 SDK 其它 channel 完全一致：
  收：WS 收帧 → parse_inbound() → self.enqueue() → ChannelManager worker
      → gateway_processor → multi-agent agent 对话
  发：agent 回复 → _send_text/_send_media → WS send 帧 / 上传后 send 帧
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import uuid
from dataclasses import dataclass
from typing import Any

from octop_gateway.channel import BaseChannel, ChannelConfig
from octop_gateway.constraints import ChannelConstraints
from octop_gateway.models import (
    AudioContent,
    ChannelSubject,
    FileContent,
    ImageContent,
    InboundMessage,
    TextContent,
    VideoContent,
)

logger = logging.getLogger("gateway-cmcc-newmsg")

DEFAULT_WS_URL = "wss://5gvas01.cmicmaap.com/gtw-ai/openclaw/ws/msg"
DEFAULT_UPLOAD_URL = "https://5gvas01.cmicmaap.com/gtw-ai/openclaw/api"
DEFAULT_VERSION = "2.2"

# 协议常量（对齐官方插件 dist/websocket.js）
_HEARTBEAT_INTERVAL = 15.0
_HEARTBEAT_TIMEOUT = 10.0
_AUTH_TIMEOUT = 10.0
_BASE_RECONNECT_DELAY = 3.0
_MAX_RECONNECT_DELAY = 60.0

# 媒体类型（对齐官方 dist/types.js）
_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
_VIDEO_EXT = (".mp4", ".webm", ".3gp", ".mov", ".avi")
_AUDIO_EXT = (".mp3", ".wav", ".aac", ".m4a", ".ogg")


def _media_type_from_ext(filename: str) -> str:
    low = (filename or "").lower()
    if low.endswith(_IMAGE_EXT):
        return "IMAGE"
    if low.endswith(_VIDEO_EXT):
        return "VIDEO"
    if low.endswith(_AUDIO_EXT):
        return "AUDIO"
    return "FILE"


@dataclass
class CMCCNewMsgConfig(ChannelConfig):
    """中国移动新消息通道配置（字段与前端 _PLATFORM_META.config_fields 对齐）。"""

    api_key: str = ""
    server_url: str = ""
    upload_url: str = ""
    version: str = ""
    timeout: float = 30.0

    required_credentials = ("api_key",)

    def __post_init__(self) -> None:
        # 前端 number 字段可能以字符串传入，统一转数值
        try:
            self.timeout = float(self.timeout)
        except (TypeError, ValueError):
            self.timeout = 30.0

    @property
    def ws_url(self) -> str:
        return (self.server_url or "").strip() or DEFAULT_WS_URL

    @property
    def http_upload_base(self) -> str:
        return (self.upload_url or "").strip() or DEFAULT_UPLOAD_URL

    @property
    def plugin_version(self) -> str:
        return (self.version or "").strip() or DEFAULT_VERSION


class CMCCNewMsgChannel(BaseChannel):
    """中国移动新消息通道：WebSocket 长连收发文本 + 富媒体。"""

    channel_type = "cmcc-newmsg"

    def __init__(
        self,
        processor,
        *,
        config: CMCCNewMsgConfig,
        channel_id: str | None = None,
        tenant_id: str | None = None,
        debounce_seconds: float = 0.0,
        constraints: ChannelConstraints | None = None,
    ) -> None:
        super().__init__(
            processor,
            channel_id=channel_id,
            tenant_id=tenant_id,
            debounce_seconds=debounce_seconds,
            constraints=constraints,
            config=config,
        )
        self._config = config
        self._ws: Any = None
        self._task: asyncio.Task | None = None
        self._stop_evt: asyncio.Event | None = None
        self._connected = False
        self._auth_ok = False
        self._send_lock = asyncio.Lock()
        self._reconnect_attempts = 0
        self._seen_ids: set[str] = set()
        self._pong_evt = asyncio.Event()

    def _default_constraints(self) -> ChannelConstraints:
        return ChannelConstraints(
            send_rate_limit=(60, 60.0),
            show_thinking=False,
            show_tool_hints=True,
        )

    # ── 生命周期 ────────────────────────────────────────────────
    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        if not self._config.api_key:
            raise RuntimeError("CMCCNewMsgChannel: api_key is required")
        self._stop_evt = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name=f"cmcc-newmsg-{self.channel_id}")
        logger.info(
            "CMCCNewMsgChannel started: ws=%s upload=%s version=%s",
            self._config.ws_url, self._config.http_upload_base, self._config.plugin_version,
        )

    async def stop(self) -> None:
        if self._stop_evt is not None:
            self._stop_evt.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        await self._close_ws()
        logger.info("CMCCNewMsgChannel stopped")

    async def _close_ws(self) -> None:
        ws, self._ws = self._ws, None
        self._connected = False
        self._auth_ok = False
        if ws is not None:
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass

    # ── 连接循环（含重连退避） ──────────────────────────────────
    async def _run_loop(self) -> None:
        assert self._stop_evt is not None
        while not self._stop_evt.is_set():
            try:
                await self._connect_once()
                # _connect_once 正常返回 = 连接已断开，走重连
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("CMCCNewMsgChannel 连接异常")
            if self._stop_evt.is_set():
                break
            delay = min(_BASE_RECONNECT_DELAY * (2 ** self._reconnect_attempts), _MAX_RECONNECT_DELAY)
            self._reconnect_attempts = min(self._reconnect_attempts + 1, 10)
            logger.info("CMCCNewMsgChannel %.1fs 后重连（第 %d 次）", delay, self._reconnect_attempts)
            try:
                await asyncio.wait_for(self._stop_evt.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass

    async def _connect_once(self) -> None:
        import websockets

        headers = {"X-API-Key": self._config.api_key}
        connect_kwargs: dict[str, Any] = {
            "ping_interval": None,   # 心跳由协议层 ping/pong 自己管
            "ping_timeout": None,
            "close_timeout": 5,
            "open_timeout": 15,
        }
        # websockets >=13 用 additional_headers，老版本用 extra_headers
        try:
            ws_ctx = websockets.connect(self._config.ws_url, additional_headers=headers, **connect_kwargs)
        except TypeError:
            ws_ctx = websockets.connect(self._config.ws_url, extra_headers=headers, **connect_kwargs)

        async with ws_ctx as ws:
            self._ws = ws
            # 1) 认证
            await ws.send(json.dumps({
                "type": "auth",
                "apiKey": self._config.api_key,
                "version": self._config.plugin_version,
            }))
            ok = await self._wait_auth(ws)
            if not ok:
                logger.error("CMCCNewMsgChannel 认证失败")
                return
            self._connected = True
            self._auth_ok = True
            self._reconnect_attempts = 0
            logger.info("CMCCNewMsgChannel 已连接并认证成功")

            hb_task = asyncio.create_task(self._heartbeat_loop(ws))
            try:
                async for raw in ws:
                    try:
                        await self._handle_frame(raw)
                    except Exception:  # noqa: BLE001
                        logger.exception("CMCCNewMsgChannel 处理入站帧失败")
            finally:
                hb_task.cancel()
                try:
                    await hb_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
                self._connected = False
                self._auth_ok = False

    async def _wait_auth(self, ws: Any) -> bool:
        """等待 auth_ok。

        注意：服务端在 auth_ok 之前会先推一帧
        ``{"type":"connected","message":"已连接到WS代理服务"}``，
        因此必须循环读帧，直到 auth_ok / auth_failed 或超时。
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _AUTH_TIMEOUT
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.error("CMCCNewMsgChannel 认证响应超时")
                return False
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                logger.error("CMCCNewMsgChannel 认证响应超时")
                return False
            try:
                msg = json.loads(raw)
            except Exception:  # noqa: BLE001
                logger.warning("CMCCNewMsgChannel 认证期间非 JSON 帧: %s", str(raw)[:200])
                continue
            mtype = str(msg.get("type") or "")
            if mtype == "auth_ok":
                return True
            if mtype == "auth_failed":
                logger.error("CMCCNewMsgChannel 认证被拒: %s", msg.get("message") or msg)
                return False
            # connected / pong 等过渡帧：继续等 auth_ok
            logger.debug("CMCCNewMsgChannel 认证期间收到过渡帧: %s", mtype)

    async def _heartbeat_loop(self, ws: Any) -> None:
        """每 15s 发 ping，10s 内未收到 pong 视为断线并关闭连接触发重连。"""
        try:
            while True:
                await asyncio.sleep(_HEARTBEAT_INTERVAL)
                if not self._connected:
                    return
                self._pong_evt.clear()
                try:
                    await ws.send(json.dumps({"type": "ping"}))
                except Exception:  # noqa: BLE001
                    return
                try:
                    await asyncio.wait_for(self._pong_evt.wait(), timeout=_HEARTBEAT_TIMEOUT)
                except asyncio.TimeoutError:
                    logger.warning("CMCCNewMsgChannel 心跳超时，断开重连")
                    try:
                        await ws.close()
                    except Exception:  # noqa: BLE001
                        pass
                    return
        except asyncio.CancelledError:
            raise

    # ── 入站帧处理 ──────────────────────────────────────────────
    async def _handle_frame(self, raw: Any) -> None:
        try:
            msg = json.loads(raw)
        except Exception:  # noqa: BLE001
            logger.warning("CMCCNewMsgChannel 无法解析帧: %s", str(raw)[:200])
            return

        mtype = str(msg.get("type") or "")
        if mtype == "pong":
            self._pong_evt.set()
            return
        if mtype == "auth_ok":
            return
        if mtype in ("connected", "media_processed"):
            return
        if mtype == "auth_failed":
            logger.error("CMCCNewMsgChannel 认证失败帧: %s", msg.get("message"))
            await self._close_ws()
            return
        if mtype == "error":
            logger.error("CMCCNewMsgChannel 服务端错误: %s", msg.get("message"))
            return
        if mtype in ("message", "text_message", "media_message"):
            mid = str(msg.get("messageId") or msg.get("id") or "")
            if mid:
                if mid in self._seen_ids:
                    return
                self._seen_ids.add(mid)
                if len(self._seen_ids) > 2000:
                    self._seen_ids = set(list(self._seen_ids)[-1000:])
            self.enqueue(msg)
            return
        logger.debug("CMCCNewMsgChannel 未知帧类型: %s", mtype)

    def parse_inbound(self, raw_payload: Any) -> InboundMessage:
        """把 5G 消息入站帧归一化成 InboundMessage。"""
        if isinstance(raw_payload, InboundMessage):
            return raw_payload
        data = raw_payload if isinstance(raw_payload, dict) else {}

        sender = str(data.get("from") or data.get("phone") or data.get("apiKey") or "unknown")
        text = str(data.get("content") or "")
        media_url = str(data.get("mediaUrl") or "")
        media_type = str(data.get("mediaType") or "").upper()
        media_file_name = str(data.get("mediaFileName") or "")
        media_mime = str(data.get("mediaMimeType") or "")

        meta = {
            "cmcc_message_id": str(data.get("messageId") or data.get("id") or ""),
            "cmcc_media_type": media_type,
            "cmcc_media_url": media_url,
            "sender_id": sender,
        }

        content: list[Any] = []
        if media_url:
            if media_type == "IMAGE" or media_mime.startswith("image/"):
                content.append(ImageContent(url=media_url, mime_type=media_mime or None))
            elif media_type == "VIDEO" or media_mime.startswith("video/"):
                content.append(VideoContent(
                    url=media_url,
                    mime_type=media_mime or None,
                    thumbnail_url=str(data.get("thumbnailUrl") or "") or None,
                ))
            elif media_type == "AUDIO" or media_mime.startswith("audio/"):
                content.append(AudioContent(url=media_url, mime_type=media_mime or None))
            else:
                content.append(FileContent(
                    url=media_url,
                    filename=media_file_name or "",
                    mime_type=media_mime or None,
                ))
        if text:
            content.append(TextContent(text=text))
        if not content:
            content.append(TextContent(text=""))

        return InboundMessage(
            channel_id=self.channel_id,
            channel_type=self.channel_type,
            tenant_id=self._tenant_id,
            channel_subject=ChannelSubject(
                subject_id=sender,
                chat_type="direct",
                metadata=dict(meta),
            ),
            channel_session_id=self.channel_id,
            content=content,
            metadata=meta,
        )

    # ── 出站 ────────────────────────────────────────────────────
    async def _ws_send_json(self, payload: dict[str, Any]) -> None:
        if not self._connected or self._ws is None:
            raise RuntimeError("CMCCNewMsgChannel 未连接")
        async with self._send_lock:
            await self._ws.send(json.dumps(payload, ensure_ascii=False))

    async def _send_text(self, subject: ChannelSubject, text: str) -> None:
        if not text.strip():
            return
        to = subject.subject_id
        await self._ws_send_json({
            "type": "send",
            "apiKey": self._config.api_key,
            "to": to,
            "content": text,
            "messageId": "msg_" + uuid.uuid4().hex[:16],
        })

    async def _send_content(self, subject: ChannelSubject, parts: list[Any]) -> None:
        for part in parts:
            if isinstance(part, TextContent):
                await self._send_text(subject, part.text)
            else:
                await self._send_media(subject, part)

    async def _send_media(self, subject: ChannelSubject, media: Any) -> None:
        """上传本地/URL 媒体到 5G 消息平台，再发 send 帧。"""
        media_type, filename = self._media_type_and_filename(media)
        try:
            if getattr(media, "url", None):
                remote_url = str(media.url)
            else:
                raw, mime = await self.load_media_bytes(media)
                remote_url = await self._upload_bytes(raw, filename, mime)
            if not remote_url:
                raise RuntimeError("上传后未拿到 mediaUrl")
            payload: dict[str, Any] = {
                "type": "send",
                "apiKey": self._config.api_key,
                "to": subject.subject_id,
                "mediaType": media_type,
                "content": "",
                "mediaUrl": remote_url,
                "messageId": "msg_" + uuid.uuid4().hex[:16],
            }
            if filename:
                payload["mediaFileName"] = filename
            await self._ws_send_json(payload)
        except Exception:  # noqa: BLE001
            logger.exception("CMCCNewMsgChannel 富媒体发送失败，降级为文本")
            url = getattr(media, "url", "") or ""
            await self._send_text(subject, f"[{media_type.lower()} 发送失败] {url}".strip())

    @staticmethod
    def _media_type_and_filename(media: Any) -> tuple[str, str]:
        if isinstance(media, ImageContent):
            default_name = "image.png"
        elif isinstance(media, VideoContent):
            default_name = "video.mp4"
        elif isinstance(media, AudioContent):
            default_name = "audio.mp3"
        elif isinstance(media, FileContent):
            default_name = "file.bin"
        else:
            default_name = "file.bin"
        filename = str(getattr(media, "filename", "") or "")
        if not filename:
            url = str(getattr(media, "url", "") or "")
            filename = os.path.basename(url.split("?")[0]) if url else ""
        if not filename:
            mime = getattr(media, "mime_type", None)
            ext = mimetypes.guess_extension(mime) if mime else None
            filename = f"media{ext}" if ext else default_name
        return _media_type_from_ext(filename), filename

    async def _upload_bytes(self, raw: bytes, filename: str, mime: str = "") -> str:
        """POST {uploadUrl}/upload（multipart 字段 file，header X-Api-Key）→ mediaUrl。"""
        import aiohttp

        upload_url = self._config.http_upload_base.rstrip("/") + "/upload"
        if not upload_url.startswith("https://"):
            raise RuntimeError(f"拒绝非 https 上传地址: {upload_url}")
        form = aiohttp.FormData()
        form.add_field("file", raw, filename=filename or "file.bin",
                       content_type=mime or "application/octet-stream")
        headers = {"X-Api-Key": self._config.api_key}
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            async with sess.post(upload_url, data=form, headers=headers) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text)
                except Exception as exc:  # noqa: BLE001
                    raise RuntimeError(f"上传响应非 JSON: {text[:200]}") from exc
                if int(data.get("code") or 0) != 10200:
                    raise RuntimeError(f"上传失败: {data.get('message') or data}")
                url = str(data.get("data") or "")
                if not url:
                    raise RuntimeError("上传响应 data 为空")
                return url


def build_cmcc_newmsg_channel(processor, *, config: dict[str, Any], channel_id: str | None = None):
    """工厂：由前端保存的扁平配置 dict 构造 CMCCNewMsgChannel 实例。"""
    cfg = CMCCNewMsgConfig.from_dict(config)
    return CMCCNewMsgChannel(processor, config=cfg, channel_id=channel_id)
