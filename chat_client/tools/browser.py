"""browser_use —— 内置浏览器自动化工具。

底层走 vendored octop_browser 的 CDP 引擎（真实 Chrome），支持导航、
DOM 快照、点击、输入、截图、标签页等。multi-agent 工具是同步的，这里用专用后台
事件循环跑 async browser_tool，避免与 FastAPI/agent 的 loop 冲突。

配合 /browser 可视化面板（实时画面 + 鼠标键盘控制）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from typing import Any

from . import register_tool
from .base import _xml_response

logger = logging.getLogger(__name__)

def _screenshots_dir() -> str:
    base = os.environ.get("PROJECT_ROOT") or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(base, "workspace", "outbound", "screenshots")

# 专用后台事件循环
_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _get_loop() -> asyncio.AbstractEventLoop:
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            t = threading.Thread(target=loop.run_forever, daemon=True, name="browser-use-loop")
            t.start()
            _loop = loop
        return _loop


def _run(coro, timeout: float = 120.0):
    return asyncio.run_coroutine_threadsafe(coro, _get_loop()).result(timeout=timeout)


BROWSER_USE_DESC = """
- 内置浏览器自动化（真实 Chrome，基于 CDP）。可打开网页、抓取 DOM、点击、
  输入、截图、管理标签页。适合需要真实渲染/登录态/JS 交互的网页任务。
- 需要「实时看画面 + 手动操作」时，用 Web 面板 /browser（不经过本工具）。
- 会话按 profile 复用，登录态（cookies）持久化在磁盘 profile 中。
- 代理：直接调用本工具 action 设置/读取代理（set_proxy / get_proxy，运行时
  保存到磁盘，重启浏览器会话生效）；也可在浏览器面板 /browser 的「代理设置」中
  配置；或通过环境变量 BROWSER_USE_PROXY 设置（如 "http://127.0.0.1:7890"）。

可用 action：
  navigate      打开 URL（参数 url）
  dom_tree      获取页面可交互元素树（参数 level: interactive|full）
  screenshot    截图（返回 base64 图片说明）
  click         按坐标点击（参数 x, y）
  type          输入文本（参数 text；可选 ref 指定元素）
  fill          填充表单元素（参数 ref, text）
  press         按键（参数 key，如 Enter）
  select        下拉选择（参数 ref, text=值）
  scroll        滚动（参数 direction: up|down, amount）
  hover         悬停（参数 x, y 或 ref）
  eval_js       执行 JS（参数 expression）
  wait          等待（参数 key=CSS 选择器出现，可选 timeout_ms=毫秒）
  upload_file   文件上传（参数 path=本地文件绝对路径；可选 ref/selector 指定
                <input type=file>，留空自动找第一个可见的；多文件用 paths）
  go_back / go_forward / reload
  new_tab / switch_tab（tab_id）/ close_tab（tab_id）/ list_tabs
  close_session 关闭浏览器会话
  set_proxy     设置代理（参数 proxy=代理地址，可选 proxy_enabled=是否启用；
                保存后自动终止浏览器进程，下次启动即用新代理）
  get_proxy     读取当前生效代理配置
  restart_browser 强制重启浏览器进程（终止当前 Chrome，下次操作按当前代理
                配置重新拉起；改代理/代理失效后用这个立即生效）
"""


@register_tool(category="浏览器", name_cn="浏览器自动化", risk_level="medium", timeout=300)
def browser_use(action: str, url: str = "", x: int = 0, y: int = 0,
                text: str = "", ref: str = "", key: str = "",
                direction: str = "down", amount: int = 300,
                expression: str = "", tab_id: str = "",
                level: str = "interactive", profile: str = "default",
                proxy: str = "", proxy_enabled: bool = True,
                **kwargs) -> str:
    """
    内置浏览器自动化（真实 Chrome / CDP）。打开网页、抓取 DOM、点击、输入、
    截图、管理标签页。适合需要真实渲染 / 登录态 / JS 交互的网页任务。

    Args:
        action: 操作类型（navigate/dom_tree/screenshot/click/type/fill/press/
            select/scroll/hover/eval_js/wait/go_back/go_forward/reload/
            new_tab/switch_tab/close_tab/list_tabs/close_session/
            set_proxy/get_proxy）
        url: navigate 时的目标 URL
        x: 点击/悬停的 X 坐标
        y: 点击/悬停的 Y 坐标
        text: type/fill/select 的文本
        ref: 元素引用（dom_tree 返回的 ref）
        key: press 的按键 或 wait 的 CSS 选择器
        direction: scroll 方向（up/down）
        amount: scroll 像素数
        expression: eval_js 的 JS 表达式
        tab_id: 标签页 ID
        level: dom_tree 详细度（interactive/full）
        profile: 浏览器 profile 名（默认 default，登录态按 profile 持久化）
        proxy: set_proxy 时的代理地址（如 "http://127.0.0.1:7890" 或
            "socks5://127.0.0.1:1080"）
        proxy_enabled: set_proxy 时是否启用代理（默认 True；False 表示清除代理配置）

    代理配置：
        直接调用本工具 action=set_proxy 设置代理、action=get_proxy 读取当前
        生效代理。代理配置持久化到磁盘，重启浏览器会话后生效。也可在浏览器
        面板 /browser 的「代理设置」中配置，或通过环境变量 BROWSER_USE_PROXY 设置。
    """
    try:
        from platform_ext.browser import ensure_vendor_on_path  # noqa: PLC0415
        ensure_vendor_on_path()
        from octop_browser.tool_interface import browser_tool  # noqa: PLC0415
    except ImportError as exc:  # noqa: BLE001
        return _xml_response("error", f"浏览器引擎未就绪: {exc}")

    params: dict[str, Any] = {}
    if action == "navigate":
        if not url:
            return _xml_response("error", "navigate 需要 url 参数")
        params["url"] = url
    elif action == "screenshot":
        # 截图保存到 workspace/outbound/screenshots/（/api/files/raw 可访问），
        shots_dir = _screenshots_dir()
        try:
            os.makedirs(shots_dir, exist_ok=True)
        except OSError as exc:  # noqa: BLE001
            logger.warning("创建截图目录失败: %s", exc)
        if full_page := kwargs.get("full_page"):
            params["full_page"] = bool(full_page)
        params["path"] = os.path.join(
            shots_dir, f"shot_{int(time.time() * 1000)}.png"
        )
    elif action == "click":
        params["x"] = x
        params["y"] = y
        if ref:
            params["ref"] = ref
    elif action == "hover":
        params["x"] = x
        params["y"] = y
        if ref:
            params["ref"] = ref
    elif action in ("type", "fill"):
        params["text"] = text
        if ref:
            params["ref"] = ref
    elif action == "press":
        params["key"] = key
    elif action == "select":
        params["ref"] = ref
        params["value"] = text
    elif action == "scroll":
        params["direction"] = direction
        params["amount"] = amount
    elif action == "eval_js":
        if not expression:
            return _xml_response("error", "eval_js 需要 expression 参数")
        params["expression"] = expression
    elif action == "wait":
        # 引擎签名: wait(url_contains, text, selector, timeout_ms)
        # 之前把 key 传给不存在的 for_selector 参数，wait 永远立即返回
        if key:
            params["selector"] = key
        if (ms := kwargs.get("timeout_ms")) is not None:
            params["timeout_ms"] = int(ms)
    elif action == "upload_file":
        # 文件上传（CDP DOM.setFileInputFiles，免系统选择框）
        # path: 本地文件绝对路径（或 paths: 路径列表，多文件）
        # 兼容三种传参：显式 path=、kwargs path=、url= 误传（toolcall 层）
        # ref/selector: 目标 <input type=file>（留空自动找第一个可见的）
        raw = (kwargs.get("paths") or kwargs.get("path")
               or (url if url.lower().endswith((".csr", ".crt", ".pem", ".key", ".zip", ".pdf", ".png", ".jpg", ".jpeg", ".txt", ".csv", ".xlsx")) else "")
               or text or "")
        paths = [p.strip() for p in (raw.split(",") if isinstance(raw, str) and raw else [raw]) if p.strip()]
        if not paths:
            return _xml_response("error", "upload_file 需要 path 参数（本地文件绝对路径）")
        for p in paths:
            if not os.path.isabs(p):
                return _xml_response("error", f"upload_file 需要绝对路径: {p}")
        params["paths"] = paths
        if ref:
            params["ref"] = ref
        if kwargs.get("selector"):
            params["selector"] = kwargs["selector"]
    elif action in ("switch_tab", "close_tab"):
        if tab_id:
            params["tab_id"] = tab_id
    elif action == "dom_tree":
        params["level"] = level

    # ── 代理配置（set_proxy / get_proxy）──────────────────
    # 不经过 browser_tool（CDP 引擎不认识这两个 action），直接读写持久化配置。
    if action in ("set_proxy", "get_proxy", "restart_browser"):
        try:
            from platform_ext.browser import proxy_config  # noqa: PLC0415
            if action == "get_proxy":
                cfg = proxy_config.load_proxy_config()
                env = os.environ.get("BROWSER_USE_PROXY", "").strip()
                eff = proxy_config.effective_proxy()
                return _xml_response(
                    "success",
                    json.dumps({
                        "configured": cfg,
                        "env_proxy": env,
                        "effective_proxy": eff,
                    }, ensure_ascii=False, indent=2),
                    tool_name="browser_use",
                )
            if action == "restart_browser":
                # 强制重启浏览器：杀掉当前 Chrome 进程（含旧代理参数），
                # 下次操作会用当前 proxy.json 重新拉起。
                cur = _run(browser_tool(action="close_session", profile=profile, kill=True))
                ok = bool(getattr(cur, "success", False))
                cfg = proxy_config.load_proxy_config()
                eff = proxy_config.effective_proxy()
                payload = {
                    "restarted": ok,
                    "effective_proxy": eff,
                    "hint": "浏览器进程已终止，下次操作将按当前代理配置重新启动",
                }
                return _xml_response(
                    "success",
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    tool_name="browser_use",
                )
            # set_proxy
            proxy = (proxy or "").strip()
            enabled = bool(proxy_enabled) and bool(proxy)
            cfg = proxy_config.save_proxy_config(enabled, proxy)
            eff = proxy_config.effective_proxy()
            # 若当前已有运行中的浏览器会话，自动 kill（含 --proxy-server 参数的
            # 旧进程），使下次启动直接读取新代理。
            killed = False
            try:
                cur = _run(browser_tool(action="close_session", profile=profile, kill=True))
                killed = bool(getattr(cur, "success", False))
            except Exception:  # noqa: BLE001
                killed = False
            payload = {
                "configured": cfg,
                "env_proxy": os.environ.get("BROWSER_USE_PROXY", "").strip(),
                "effective_proxy": eff,
            }
            if killed:
                payload["hint"] = "代理已保存并终止浏览器进程，下次打开网页将自动使用新代理"
            else:
                payload["hint"] = "代理已保存，下次打开浏览器会话时将自动使用新代理"
            return _xml_response(
                "success",
                json.dumps(payload, ensure_ascii=False, indent=2),
                tool_name="browser_use",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("browser_use proxy config failed: action=%s", action)
            return _xml_response("error", f"代理配置失败（{action}）: {exc}")

    try:
        result = _run(browser_tool(action=action, profile=profile, **params))
    except Exception as exc:  # noqa: BLE001
        logger.exception("browser_use failed: action=%s", action)
        return _xml_response("error", f"浏览器操作失败（{action}）: {exc}")

    if not getattr(result, "success", False):
        return _xml_response("error", getattr(result, "error", None) or f"{action} 执行失败")
    content = getattr(result, "content", "") or ""

    # screenshot：content 是保存的 PNG 路径 → 返回 Markdown 图片，使对话界面能显示画面
    if action == "screenshot":
        shot_path = (content or "").strip()
        # 兼容：若返回的是 JSON（旧行为），尝试解析出路径
        if shot_path.startswith("{"):
            try:
                parsed = json.loads(shot_path)
                shot_path = parsed.get("path") or parsed.get("content") or ""
            except Exception:  # noqa: BLE001
                shot_path = ""
        if shot_path and shot_path.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
            abs_path = os.path.abspath(shot_path)
            md = f"浏览器截图：\n\n![screenshot]({abs_path})"
            return _xml_response("success", md, tool_name="browser_use")

    # dom_tree 等返回结构化 JSON，直接透传
    if content.strip().startswith(("{", "[")):
        return content
    return _xml_response("success", content)
