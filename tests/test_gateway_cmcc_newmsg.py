"""cmcc-newmsg 通道测试：注册/配置/入站解析/出站帧（mock WS）。"""
import asyncio, json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


class TestRegistration:
    def test_in_platform_kinds(self):
        from platform_ext import gateway as gw
        assert "cmcc-newmsg" in gw.PLATFORM_KINDS
        meta = gw.PLATFORM_KINDS["cmcc-newmsg"]
        names = [f["name"] for f in meta["config_fields"]]
        assert "api_key" in names and "server_url" in names and "upload_url" in names
        assert "api_key" in gw._SENSITIVE_FIELDS
        # api_key 必填
        req = [f["name"] for f in meta["config_fields"] if f.get("required")]
        assert req == ["api_key"]

    def test_sdk_available_and_deps(self):
        from platform_ext import gateway as gw
        assert gw._sdk_available("cmcc-newmsg") is True
        assert gw._missing_deps("cmcc-newmsg") == []

    def test_norm_cfg_strips_meta_fields(self):
        from platform_ext import gateway as gw
        out = gw._norm_cfg("cmcc-newmsg", {
            "api_key": "ak_x", "server_url": "wss://a", "upload_url": "https://b",
            "version": "2.2", "template": "hermes", "mode": "single", "workspace": "/tmp",
        })
        assert out == {"api_key": "ak_x", "server_url": "wss://a",
                       "upload_url": "https://b", "version": "2.2"}

    def test_instance_create_body(self):
        from platform_ext import gateway as gw
        inst = gw._instance_create_body({"kind": "cmcc-newmsg", "api_key": "ak_abc123"})
        assert inst["kind"] == "cmcc-newmsg" and inst["configured"] is True
        assert inst["api_key"] == "ak_abc123"
        inst2 = gw._instance_create_body({"kind": "cmcc-newmsg"})
        assert inst2["configured"] is False


class TestConfig:
    def test_defaults(self):
        from platform_ext.gateway_cmcc_newmsg import CMCCNewMsgConfig
        c = CMCCNewMsgConfig.from_dict({"api_key": "ak_1"})
        assert c.ws_url == "wss://5gvas01.cmicmaap.com/gtw-ai/openclaw/ws/msg"
        assert c.http_upload_base == "https://5gvas01.cmicmaap.com/gtw-ai/openclaw/api"
        assert c.plugin_version == "2.2"
        assert c.missing_credentials() == []

    def test_required_api_key(self):
        from platform_ext.gateway_cmcc_newmsg import CMCCNewMsgConfig
        c = CMCCNewMsgConfig.from_dict({})
        assert c.missing_credentials() == ["api_key"]

    def test_timeout_coercion(self):
        from platform_ext.gateway_cmcc_newmsg import CMCCNewMsgConfig
        c = CMCCNewMsgConfig.from_dict({"api_key": "ak_1", "timeout": "12"})
        assert c.timeout == 12.0


class TestParseInbound:
    def _ch(self):
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        return build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="cmcc-1")

    def test_text_message(self):
        from octop_gateway.models import TextContent
        ch = self._ch()
        m = ch.parse_inbound({"type": "message", "messageId": "m1", "from": "13800001111",
                              "content": "你好", "timestamp": 1})
        assert m.channel_type == "cmcc-newmsg"
        assert m.channel_subject.subject_id == "13800001111"
        assert m.text == "你好"
        assert m.metadata["cmcc_message_id"] == "m1"

    def test_idempotent_inbound_message(self):
        from octop_gateway.models import InboundMessage, TextContent, ChannelSubject
        ch = self._ch()
        orig = InboundMessage(channel_id="cmcc-1", channel_type="cmcc-newmsg",
                              channel_subject=ChannelSubject(subject_id="138"),
                              content=[TextContent(text="x")])
        assert ch.parse_inbound(orig) is orig

    def test_media_message_image(self):
        from octop_gateway.models import ImageContent, TextContent
        ch = self._ch()
        m = ch.parse_inbound({"type": "media_message", "from": "13800001111",
                              "content": "", "mediaType": "IMAGE",
                              "mediaUrl": "https://cdn/a.jpg", "mediaFileName": "a.jpg",
                              "mediaMimeType": "image/jpeg"})
        imgs = [p for p in m.content if isinstance(p, ImageContent)]
        assert imgs and imgs[0].url == "https://cdn/a.jpg"
        assert m.has_media

    def test_media_message_file(self):
        from octop_gateway.models import FileContent
        ch = self._ch()
        m = ch.parse_inbound({"type": "media_message", "from": "138",
                              "mediaType": "FILE", "mediaUrl": "https://cdn/a.pdf",
                              "mediaFileName": "a.pdf"})
        fs = [p for p in m.content if isinstance(p, FileContent)]
        assert fs and fs[0].filename == "a.pdf"

    def test_empty_payload(self):
        ch = self._ch()
        m = ch.parse_inbound({})
        assert m.text == "" and not m.has_media


class TestSend:
    def test_send_text_frame(self):
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        from octop_gateway.models import ChannelSubject
        ch = build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="cmcc-1")
        ch._connected = True
        ch._ws = MagicMock()
        ch._ws.send = AsyncMock()
        subj = ChannelSubject(subject_id="13800001111")
        asyncio.run(ch._send_text(subj, "hello"))
        frame = json.loads(ch._ws.send.call_args[0][0])
        assert frame["type"] == "send" and frame["apiKey"] == "ak_1"
        assert frame["to"] == "13800001111" and frame["content"] == "hello"
        assert frame["messageId"].startswith("msg_")

    def test_send_text_not_connected_raises(self):
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        from octop_gateway.models import ChannelSubject
        ch = build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="cmcc-1")
        with pytest.raises(RuntimeError):
            asyncio.run(ch._send_text(ChannelSubject(subject_id="138"), "x"))

    def test_media_type_and_filename(self):
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        from octop_gateway.models import ImageContent, VideoContent, FileContent
        ch = build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="cmcc-1")
        assert ch._media_type_and_filename(ImageContent(url="https://c/x.png")) == ("IMAGE", "x.png")
        assert ch._media_type_and_filename(VideoContent(url="https://c/x.mp4")) == ("VIDEO", "x.mp4")
        t, n = ch._media_type_and_filename(FileContent(url="https://c/x.pdf", filename="x.pdf"))
        assert t == "FILE" and n == "x.pdf"


class TestStartInstance:
    def test_start_instance_uses_custom_channel(self, monkeypatch):
        from platform_ext import gateway as gw
        captured = {}
        fake_mgr = MagicMock()
        fake_mgr.start = AsyncMock()
        async def fake_add(*a, **kw):
            if a and hasattr(a[0], "channel_type"):
                captured["type"] = a[0].channel_type
                captured["api_key"] = a[0]._config.api_key
            else:
                captured["by_type"] = kw.get("channel_type")
            return "ch-cmcc"
        fake_mgr.add_channel = fake_add
        monkeypatch.setattr(gw, "_get_manager", lambda: fake_mgr)
        monkeypatch.setattr(gw, "_manager_running", False, raising=False)
        monkeypatch.setattr(gw, "_manager_instances", {}, raising=False)
        monkeypatch.setattr(gw, "_manager_kind_of", {}, raising=False)
        monkeypatch.setattr(gw, "_manager_kinds", set(), raising=False)
        monkeypatch.setattr("platform_ext.gateway_processor.make_processor", lambda: object())
        asyncio.run(gw._start_instance("cmcc-i1", "cmcc-newmsg", {"api_key": "ak_test"}))
        assert captured.get("type") == "cmcc-newmsg"
        assert captured.get("api_key") == "ak_test"
        assert "by_type" not in captured


class TestWaitAuth:
    def test_skips_connected_frame_then_auth_ok(self):
        """服务端 auth_ok 前会先推 {"type":"connected"} 过渡帧，必须跳过继续等。"""
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        ch = build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="c1")
        frames = [
            json.dumps({"type": "connected", "message": "已连接到WS代理服务"}),
            json.dumps({"type": "auth_ok", "message": "认证成功"}),
        ]
        class _FakeWS:
            def __init__(self): self.i = 0
            async def recv(self):
                v = frames[self.i]; self.i += 1; return v
        assert asyncio.run(ch._wait_auth(_FakeWS())) is True

    def test_auth_failed(self):
        from platform_ext.gateway_cmcc_newmsg import build_cmcc_newmsg_channel
        ch = build_cmcc_newmsg_channel(object(), config={"api_key": "ak_1"}, channel_id="c1")
        class _FakeWS:
            async def recv(self):
                return json.dumps({"type": "auth_failed", "message": "bad key"})
        assert asyncio.run(ch._wait_auth(_FakeWS())) is False
