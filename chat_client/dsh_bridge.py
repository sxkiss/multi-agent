"""
dsh 模式桥梁：dsh headless 子进程 → NDJSON 事件流 → ChatJob SSE 事件。
续聊：--session-id session-<uuid>。API key 经 DSH_UPSTREAM_API_KEY 注入。
"""

import json
import logging
import os
import re
import select
import signal
import subprocess
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)

# ── dsh 环境发现（DSH_HOME 官方变量，缺省 ~/.dsh）──────────────────────

def dsh_home() -> str:
    return os.environ.get("DSH_HOME") or os.path.expanduser("~/.dsh")


def _dsh_path() -> str:
    p = os.environ.get("DSH_BIN")
    if p and os.path.exists(p):
        return p
    found = subprocess.run(["which", "dsh"], capture_output=True, text=True).stdout.strip()
    if found:
        return found
    for c in ("~/.npm-global/bin/dsh", "~/.local/bin/dsh"):
        c = os.path.expanduser(c)
        if os.path.exists(c):
            return c
    return "dsh"


def _bootstrap_profile() -> str:
    """确保 multi profile 存在（首次运行自动从 headless 模板创建），返回 profile 名。"""
    profile = os.environ.get("DSH_PROFILE") or "multi"
    prof_dir = os.path.join(dsh_home(), "profiles", profile)
    patch = os.path.join(prof_dir, "cordis.patch.yml")
    if not os.path.exists(patch):
        os.makedirs(prof_dir, exist_ok=True)
        subprocess.run(
            [_dsh_path(), "--profile", profile, "--from-default-profile", "headless", "--dump-config"],
            capture_output=True, timeout=60,
            env={**os.environ, "PATH": os.path.dirname(_dsh_path()) + os.pathsep + os.environ.get("PATH", "")},
        )
        with open(patch, "w", encoding="utf-8") as f:
            f.write(_default_patch_yaml())
        logger.info("dsh profile %s 已初始化: %s", profile, prof_dir)
    return profile


def _default_patch_yaml() -> str:
    base_url = _upstream_base_url()
    model = _upstream_model()
    return f"""- id: llm-pi-ai
  name: '@deepseek-ai/dsh-llm-pi-ai'
  config:
    providers:
      custom-upstream:
        displayName: 本机上游
        apiKeyEnv: DSH_UPSTREAM_API_KEY
        api: openai-completions
        baseURL: {base_url}
        models:
          - id: {model}
- id: agent-default-model
  name: '@deepseek-ai/dsh-agent-default-model'
  config:
    provider: custom-upstream
    model: {model}
- id: session-title-llm
  name: '@deepseek-ai/dsh-session-title-first-prompt-llm'
  disabled: true
"""


def _upstream_base_url() -> str:
    return _config().get("api_base_url") or "http://127.0.0.1:3333/v1"


def _upstream_model() -> str:
    return _config().get("default_model") or "auto"


_CONFIG_CACHE: dict | None = None


def _config() -> dict:
    global _CONFIG_CACHE
    if _CONFIG_CACHE is None:
        try:
            cfg = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json")
            with open(cfg, "r", encoding="utf-8") as f:
                _CONFIG_CACHE = json.load(f) or {}
        except Exception:
            _CONFIG_CACHE = {}
    return _CONFIG_CACHE


def _upstream_api_key() -> str:
    return (_config().get("api_key") or "").strip()


# ── dsh CLI 子进程管理 ──────────────────────────────────────────────

class DshProcess:
    def __init__(self, workspace: str, reuse_session_id: str = "",
                 profile: str = "multi"):
        self.workspace = workspace
        self.reuse_session_id = reuse_session_id  # 完整 sessionId，如 session-<uuid>
        self.profile = profile
        self._proc: subprocess.Popen | None = None

    def start(self, prompt: str = "") -> None:
        env = os.environ.copy()
        key = _upstream_api_key()
        if key:
            env["DSH_UPSTREAM_API_KEY"] = key
        profile = _bootstrap_profile()
        if profile != self.profile:
            self.profile = profile
        # 补 PATH（systemd 环境可能缺 npm-global bin）
        dsh_bin = os.path.dirname(_dsh_path())
        if os.path.isdir(dsh_bin) and dsh_bin not in env.get("PATH", ""):
            env["PATH"] = dsh_bin + os.pathsep + env.get("PATH", "")

        cmd = [_dsh_path(), "--profile", self.profile, "--json"]
        if self.reuse_session_id:
            cmd += ["--session-id", self.reuse_session_id]
        if prompt:
            cmd.append(prompt)

        logger.info("dsh 启动: %s ...", " ".join(cmd[:5]))
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=self.workspace,
            env=env, start_new_session=True,
        )

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def kill(self) -> None:
        if self._proc:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
                deadline = time.time() + 8
                while self._proc.poll() is None and time.time() < deadline:
                    time.sleep(0.2)
                if self._proc.poll() is None:
                    os.killpg(os.getpgid(self._proc.pid), signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            self._proc = None

    def close(self) -> None:
        self.kill()


# ── dsh NDJSON 事件 → ChatJob SSE 事件转换 ──────────────────────────

class DshEventTransformer:
    """将 dsh --json stdout NDJSON 转换为 ChatJob SSE 事件"""

    def __init__(self):
        self.thread_id: str = ""
        self.usage: dict = {}

    def transform(self, raw_line: str) -> list[tuple[str, Any]]:
        try:
            ev = json.loads(raw_line.strip())
        except Exception:
            return []
        return self._handle(ev)

    def _handle(self, ev: dict) -> list[tuple[str, Any]]:
        etype = ev.get("type", "")
        results = []

        # session：拿到真实会话 id（session-<uuid>）
        if etype == "session":
            self.thread_id = ev.get("sessionId", "")
            return []

        # status：usage 采集（step_end 带 usage）
        if etype == "status":
            usage = ev.get("usage") or {}
            if usage:
                self.usage = {
                    "input_tokens": usage.get("inputTokens", 0),
                    "output_tokens": usage.get("outputTokens", 0),
                }
            return []

        # thinking：思考链
        if etype == "thinking":
            text = ev.get("text", "")
            if text:
                results.append(("message_think", text))
            return results

        # text：正文
        if etype == "text":
            text = ev.get("text", "")
            if text:
                results.append(("message", text))
            return results

        # tool_call：工具调用
        if etype == "tool_call":
            tool_name = ev.get("tool", "")
            tool_input = ev.get("input", {}) or {}
            tool_id = ev.get("callId", "")
            args_str = json.dumps(tool_input, ensure_ascii=False)
            results.append(("tool_call", {"tool": tool_name, "args": args_str, "id": tool_id}))
            return results

        # tool_result：工具结果
        if etype == "tool_result":
            output = ev.get("result", "")
            results.append(("tool_result", {
                "tool": "",
                "result": str(output)[:50000],
                "id": ev.get("callId", ""),
            }))
            return results

        # final：结束（可能带错误）
        if etype == "final":
            reason = ev.get("reason", {}) or {}
            if reason.get("kind") == "error":
                err = (reason.get("error") or {}).get("message", "dsh 错误")
                results.append(("error", {"data": str(err)[:500]}))
            return results

        return []


# ── 同步入口：在后台线程中运行 ──────────────────────────────────────────

def run_dsh_chat(
    session_id: str, user_input: str, job: Any,
    model: str = "auto", system_prompt: str | None = None,
    workspace: str = "", reasoning_effort: str = "max",
    base_url: str = "", api_key: str = "",
    profile: str = "multi",
) -> None:
    ws = workspace or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    # 续聊：从 session_id 提取 UUID，重建完整 sessionId
    u = re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        str(session_id or ""),
    )
    reuse_sid = f"session-{u.group(0)}" if u else ""

    logger.info("dsh 启动 ws=%s reuse=%s profile=%s", ws, reuse_sid or "(新建)", profile)

    proc = DshProcess(
        workspace=ws, reuse_session_id=reuse_sid, profile=profile,
    )
    if hasattr(job, "attach_agent"):
        job.attach_agent(proc)

    try:
        proc.start(prompt=user_input)

        def _drain_stderr():
            try:
                for _ in iter(proc._proc.stderr.readline, b''):
                    pass
            except Exception:
                pass
        threading.Thread(target=_drain_stderr, daemon=True).start()

        transformer = DshEventTransformer()
        buf = b""
        MAX_BUF = 20 * 1024 * 1024
        t0 = time.time()
        TIMEOUT = 300
        done = False
        sent_meta = False

        while not done and (time.time() - t0) < TIMEOUT:
            ready, _, _ = select.select([proc._proc.stdout], [], [], 2)
            if not ready:
                if not proc.is_alive():
                    try:
                        remaining = os.read(proc._proc.stdout.fileno(), 65536)
                        if not remaining:
                            break
                        buf += remaining
                    except OSError:
                        break
                continue
            try:
                chunk = os.read(proc._proc.stdout.fileno(), 65536)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            if len(buf) > MAX_BUF:
                buf = b""
            while b"\n" in buf:
                line_bytes, buf = buf.split(b"\n", 1)
                line_str = line_bytes.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue
                for ev, data in transformer.transform(line_str):
                    job.append(ev, data)
                if transformer.thread_id and not sent_meta:
                    job.append("meta_info", {
                        "user_msg_id": session_id,
                        "ai_msg_id": transformer.thread_id,
                        "dsh_session_id": transformer.thread_id,
                    })
                    sent_meta = True
                try:
                    obj = json.loads(line_str)
                    if obj.get("type") == "final":
                        done = True
                        break
                except Exception:
                    pass

        if transformer.usage:
            job.append("usage", {"usage": transformer.usage})

        job.append("message_end", None)
        job.finish("done")
    except Exception as e:
        logger.exception("dsh 模式对话异常")
        job.append("error", {"data": f"dsh 异常: {str(e)[:500]}"})
        job.append("message_end", None)
        job.finish("error")
    finally:
        proc.close()


# ── 历史查询 ─────────────────────────────────────────────────────────

def _dsh_sessions_dir() -> str:
    return os.path.join(dsh_home(), "storages", "session_projcache", "sessions")


def query_dsh_sessions(workspace_filter: str = "") -> list[dict]:
    """扫描 dsh 会话存储，提取标题/时间/目录。

    标题取 rows.title.val，时间取 rows.sessionListMetadata.val.lastPromptAt。
    """
    sessions = []
    base = _dsh_sessions_dir()
    if not os.path.isdir(base):
        return sessions
    for f in sorted(os.listdir(base)):
        if not f.startswith("session-") or not f.endswith(".json"):
            continue
        try:
            path = os.path.join(base, f)
            sid = f[:-5]
            with open(path, "r", encoding="utf-8", errors="replace") as fp:
                d = json.load(fp) or {}
            rec = d.get("record", {}) or {}
            ident = rec.get("identity", {}) or {}
            file_cwd = ident.get("cwd", "") or ""
            rows = rec.get("rows", {}) or {}
            title = ""
            ts = 0
            trow = rows.get("title", {}) or {}
            if isinstance(trow, dict):
                title = str(trow.get("val", "") or "").strip()[:60]
            lm = rows.get("sessionListMetadata", {}) or {}
            if isinstance(lm, dict):
                val = lm.get("val", {}) or {}
                ts = int(val.get("lastPromptAt", 0) or 0)
            if not ts:
                ts = int(os.path.getmtime(path) * 1000)
            if workspace_filter and file_cwd != workspace_filter:
                continue
            sessions.append({
                "id": sid,
                "title": title or "dsh 会话",
                "time_updated": ts,
                "cwd": file_cwd,
                "workspace": bool(workspace_filter) and file_cwd == workspace_filter,
            })
        except Exception:
            continue
    sessions.sort(key=lambda s: s["time_updated"], reverse=True)
    return sessions


def query_dsh_history(session_id: str) -> list[dict]:
    """读取 ~/.dsh/sessions/ 下 zstd 压缩会话日志，转为消息历史（与 codex 同构）。"""
    import glob as _glob
    import subprocess as _sp

    u = re.search(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        str(session_id or ""),
    )
    if not u:
        return []
    uuid = u.group(0)
    hits = _glob.glob(
        os.path.join(dsh_home(), "sessions", "**", f"session-{uuid}", "session.v*.jsonl.zstd"),
        recursive=True,
    )
    if not hits:
        return []
    path = hits[0]
    try:
        raw = _sp.run(["zstd", "-dc", path], capture_output=True, timeout=20).stdout
    except Exception:
        logger.warning("dsh 会话日志解压失败: %s", path, exc_info=True)
        return []

    history: list[dict] = []
    try:
        for line in raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            etype = ev.get("type", "")
            ts = (ev.get("time", 0) or 0) / 1000
            data = ev.get("data", {}) or {}

            if etype == "user/message":
                src = (data.get("source") or {}).get("kind", "")
                text = "".join(
                    p.get("text", "") for p in (data.get("content") or [])
                    if isinstance(p, dict) and p.get("type") == "text"
                )
                if src != "user" or not text or text.startswith("<system-reminder>"):
                    continue
                t = text.strip()
                if t.startswith("[") and t.endswith("]"):
                    try:
                        parts = json.loads(t)
                        inner = "".join(
                            p.get("text", "") for p in parts
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                        if inner:
                            text = inner
                    except Exception:
                        pass
                history.append({"role": "user", "content": text, "timestamp": ts})

            elif etype == "assistant/message":
                msg = data.get("message") or {}
                reasoning = ""
                text = ""
                tool_calls = []
                for p in (msg.get("content") or []):
                    if not isinstance(p, dict):
                        continue
                    pt = p.get("type")
                    if pt == "reasoning":
                        reasoning += p.get("text", "")
                    elif pt == "text":
                        text += p.get("text", "")
                    elif pt == "tool-call":
                        args = p.get("arguments", "")
                        if isinstance(args, str):
                            try:
                                args = json.loads(args)
                            except Exception:
                                args = {"raw": args}
                        tool_calls.append({
                            "id": p.get("id", ""),
                            "type": "function",
                            "function": {
                                "name": p.get("name", ""),
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        })
                if not text and not tool_calls and not reasoning:
                    continue
                history.append({
                    "role": "assistant",
                    "content": text,
                    "tool_calls": tool_calls or None,
                    "reasoning_content": reasoning or None,
                    "timestamp": ts,
                })

            elif etype == "tool/result":
                msg = data.get("message") or {}
                cid = msg.get("toolCallId", "") or (msg.get("source") or {}).get("callId", "")
                rtext = "".join(
                    p.get("text", "") for p in (msg.get("content") or [])
                    if isinstance(p, dict) and p.get("type") == "text"
                )
                history.append({
                    "role": "tool",
                    "tool_call_id": cid,
                    "content": str(rtext)[:50000],
                    "timestamp": ts,
                })
    except Exception:
        logger.warning("dsh 历史解析失败: %s", path, exc_info=True)
        return history
    return history
