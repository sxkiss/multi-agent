"""文件浏览 / 上传 / 下载路由。

从 web_server.py 抽出的第一个按域拆分模块（优-1 第一阶段）。只负责
``/api/files/*``，避免继续把文件能力、聊天、备份等职责堆在单文件里。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
import urllib.parse

from fastapi import File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

import public

logger = logging.getLogger(__name__)

_BASE_DIR = ""
_FILE_BROWSE_ROOTS: list[str] = []
_SERVE_ROOTS: list[str] = []


def get_serve_roots() -> list[str]:
    """供其他模块（如多模态图片校验）复用的文件白名单。"""
    return list(_SERVE_ROOTS)


# ------------------------------------------------------------------
# 短时效签名 URL（P0-3）
# ------------------------------------------------------------------

SIGN_TTL_SECONDS = 600  # 签名有效期 10 分钟；临近过期由前端自动续签

_file_sign_base_dir = ""  # register_file_routes 时注入，供密钥读取


def _file_sign_secret() -> str:
    """签名密钥：复用 auth 模块的 JWT secret（auth.json secret 字段）。

    与 JWT 同源意味着：secret 轮换（auth.json 重建）时旧签名 URL 一并失效，
    无需单独管理密钥生命周期。
    """
    try:
        from auth import _secret  # 惰性导入，避免启动期耦合
        return _secret(_file_sign_base_dir)
    except Exception:
        logger.warning("读取 JWT 签名密钥失败，签名 URL 不可用", exc_info=True)
        return ""


def _file_sig(path: str, exp: str) -> str:
    """HMAC-SHA256(path + "." + exp, secret)，hex 编码。

    消息只含 path 与 exp：签名即"对指定路径在指定时刻前的只读授权"。
    """
    secret = _file_sign_secret()
    if not secret:
        return ""
    msg = f"{path}.{exp}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_file_sig(path: str, sig: str, exp: str) -> bool:
    """校验签名 URL：exp 未过期 + HMAC 常量时间比较。

    path 必须与签名时的原始值逐字节一致（不做归一化），防止同义
    路径（如 uploads/./a.png）绕过签名绑定。
    """
    if not sig or not exp:
        return False
    try:
        exp_i = int(exp)
    except (TypeError, ValueError):
        return False
    if exp_i <= 0 or int(time.time()) > exp_i:
        return False
    expect = _file_sig(path, exp)
    if not expect:
        return False
    return hmac.compare_digest(expect, sig)


def _safe_resolve(requested: str):
    if not requested:
        return _FILE_BROWSE_ROOTS[0]
    req = os.path.realpath(os.path.expanduser(requested))
    for root in _FILE_BROWSE_ROOTS:
        r = os.path.realpath(root)
        if req == r or req.startswith(r + os.sep):
            return req
    return None


def _safe_resolve_serve(requested: str):
    if not requested:
        return None
    req = os.path.realpath(os.path.expanduser(requested))
    for root in _SERVE_ROOTS:
        r = os.path.realpath(root)
        if req == r or req.startswith(r + os.sep):
            return req
    return None


def register_file_routes(app, base_dir: str) -> None:
    global _BASE_DIR, _FILE_BROWSE_ROOTS, _SERVE_ROOTS, _file_sign_base_dir
    _BASE_DIR = base_dir
    _file_sign_base_dir = base_dir
    _FILE_BROWSE_ROOTS = [
        os.path.abspath(os.path.join(base_dir, "workspace")),
        os.path.abspath(os.path.expanduser("~")),
        "/tmp",
    ]
    _SERVE_ROOTS = _FILE_BROWSE_ROOTS + [
        os.path.abspath(os.path.join(base_dir, "uploads"))
    ]

    @app.get("/api/files/raw")
    async def api_files_raw(request: Request, path: str = ""):
        """安全提供文件内容（图片/视频/音频/文档预览下载）。

        鉴权（P0-3）：三种方式按优先级——
        1. ?sig=<hmac>&exp=<unix_ts> 短时效签名 URL（推荐，img 等无法带
           Authorization 头的场景用此方式，token 不再进 URL/日志/Referer）；
        2. ?token=<JWT> 旧兼容方式（会进入访问日志，兼容期内保留）；
        3. 两者皆无：交给全局鉴权中间件（浏览器同源请求会自动带 cookie
           或由中间件按 Authorization 头校验，无凭证则 401）。
        """
        if not path:
            return JSONResponse(public.returnMsg(False, "缺少 path"))
        cand = path if os.path.isabs(path) else os.path.abspath(os.path.join(_BASE_DIR, path))
        real = _safe_resolve_serve(cand)
        if real is None or not os.path.isfile(real):
            return JSONResponse(public.returnMsg(False, "文件不存在或不在允许访问的范围内"))
        # 有 sig 时必须校验通过才放行（防止"无 token 时直接裸奔"）；
        # sig 校验失败直接拒绝，不回退到无凭证状态。
        sig = request.query_params.get("sig", "")
        if sig:
            exp = request.query_params.get("exp", "")
            if not verify_file_sig(path, sig, exp):
                return JSONResponse(public.returnMsg(False, "签名无效或已过期"), status_code=401)
        try:
            return FileResponse(real)
        except Exception:
            logger.warning("读取文件失败（路径不返回客户端）", exc_info=True)
            return JSONResponse(public.returnMsg(False, "读取文件失败"))

    # ------------------------------------------------------------------
    # 短时效签名 URL（P0-3）：校验函数在模块层级（下方），供 auth 中间件
    # 在 JWT 校验前对带 sig 的 /api/files/raw 请求做放行判定。
    # ------------------------------------------------------------------

    @app.post("/api/files/sign")
    async def api_files_sign(request: Request):
        """为站内文件签发短时效签名 URL（受全局 JWT 中间件保护）。

        body: {"path": "uploads/a.png"}（相对或绝对路径，须在白名单内）
        返回: {"url": "/api/files/raw?path=...&sig=...&exp=..."}
        签发前先做白名单校验，避免为任意路径签发可访问凭证。
        """
        try:
            body = await request.json()
        except Exception:
            body = {}
        path = str(body.get("path") or "").strip()
        if not path:
            return JSONResponse(public.returnMsg(False, "缺少 path"))
        cand = path if os.path.isabs(path) else os.path.abspath(os.path.join(_BASE_DIR, path))
        if _safe_resolve_serve(cand) is None:
            return JSONResponse(public.returnMsg(False, "路径不在允许访问的范围内"))
        exp = str(int(time.time()) + SIGN_TTL_SECONDS)
        sig = _file_sig(path, exp)
        if not sig:
            return JSONResponse(public.returnMsg(False, "签名服务不可用"))
        url = "/api/files/raw?path=" + urllib.parse.quote(path, safe="") + "&sig=" + sig + "&exp=" + exp
        return JSONResponse(public.return_data(True, data={"url": url, "exp": int(exp)}))

    @app.get("/api/files/browse")
    async def api_files_browse(path: str = ""):
        target = _safe_resolve(path)
        if target is None:
            return JSONResponse(public.returnMsg(False, "路径不在允许浏览的范围内"))
        if not os.path.isdir(target):
            parent = os.path.dirname(target)
            preselect = os.path.basename(target) if os.path.isfile(target) else ""
            target = parent if os.path.isdir(parent) else _FILE_BROWSE_ROOTS[0]
        else:
            preselect = ""
        try:
            entries = []
            for name in sorted(os.listdir(target)):
                if name.startswith("."):
                    continue
                full = os.path.join(target, name)
                try:
                    st = os.stat(full)
                except Exception:
                    logger.warning("读取目录项失败，已跳过", exc_info=True)
                    continue
                is_dir = os.path.isdir(full)
                entries.append({
                    "name": name,
                    "type": "dir" if is_dir else "file",
                    "size": 0 if is_dir else st.st_size,
                    "mtime": int(st.st_mtime),
                })
            entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
            parent = os.path.dirname(target)
            return JSONResponse(public.return_data(True, data={
                "path": target,
                "parent": parent if parent != target else "",
                "preselect": preselect,
                "items": entries,
            }))
        except Exception:
            logger.warning("浏览目录失败（详情不返回客户端）", exc_info=True)
            return JSONResponse(public.returnMsg(False, "浏览失败"))

    @app.post("/api/files/upload")
    async def api_files_upload(file: UploadFile = File(...)):
        max_upload_size = int(os.environ.get("BT_MAX_UPLOAD_SIZE_MB", "100")) * 1024 * 1024
        upload_dir = os.path.join(_BASE_DIR, "uploads")
        try:
            os.makedirs(upload_dir, exist_ok=True)
        except Exception:
            logger.warning("创建上传目录失败", exc_info=True)
            return JSONResponse(public.returnMsg(False, "无法创建上传目录"))
        fname = os.path.basename(file.filename or "upload.bin")
        dest = os.path.join(upload_dir, fname)
        if os.path.exists(dest):
            base, ext = os.path.splitext(fname)
            dest = os.path.join(upload_dir, f"{base}_{int(time.time())}{ext}")
        content_length = file.size
        if content_length is not None and content_length > max_upload_size:
            return JSONResponse(public.returnMsg(
                False, f"文件大小超过限制（{max_upload_size // 1024 // 1024}MB）"
            ))
        try:
            size = 0
            with open(dest, "wb") as out:
                while True:
                    chunk = await file.read(8192)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_upload_size:
                        os.remove(dest)
                        return JSONResponse(public.returnMsg(
                            False,
                            f"文件大小超过限制（{max_upload_size // 1024 // 1024}MB）",
                        ))
                    out.write(chunk)
            # 返回绝对路径：下游（插件引用的 file attachment / agent 的
            # _process_file_reference）直接用该路径 Read，不依赖调用方 cwd。
            # 相对路径 uploads/xxx 只在 multi-agent 根为 cwd 时命中，换工作目录就落空。
            # /api/files/raw 已兼容绝对路径（uploads 在 _SERVE_ROOTS 白名单内）。
            return JSONResponse(public.return_data(True, data={
                "name": fname,
                "path": dest,
                "url": "/api/files/raw?path=" + urllib.parse.quote(dest),
                "size": size,
            }))
        except Exception:
            logger.warning("上传文件失败（详情不返回客户端）", exc_info=True)
            return JSONResponse(public.returnMsg(False, "上传失败"))
