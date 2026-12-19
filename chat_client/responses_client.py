#!/usr/bin/env python3
"""
小巧的 Responses API 客户端适配层。

把 chat 风格的 messages / tools 转成 Responses 的 instructions / input / tools，
并把 ``client.responses.create(stream=True)`` 的事件流"翻译"成 agent 主循环
已经认识的 chat.delta 形状（choices / usage），从而让主循环零改动即可跑通。

关键点（踩坑记录）：
    - assistant 的函数调用必须发成**带 id** 的 function_call item。
      上游 agnes 的 ResponseInput 反序列化强制要求 id，缺 id 会返回 400：
      ``Invalid JSON data: Failed to deserialize the JSON body into the target type:
      input: data did not match any variant of untagged enum ResponseInput``
    - agnes 的 ResponseInput 不接受 ``reasoning`` item，因此 reasoning_content
      不转成 input item（正文/工具照常）。
    - function_call_output 用 ``call_id`` 关联，``output`` 为纯文本。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Iterator

from chat_client.api_retry import ResponsesAPIError, extract_responses_status, extract_responses_code


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _text_of(content: Any) -> str:
    """把 chat 的 content（str / list[part] / None）压平成纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, dict):
                if "text" in p and p.get("type") in (None, "text", "output_text", "input_text"):
                    parts.append(str(p.get("text") or ""))
                elif p.get("type") == "text":
                    parts.append(str(p.get("text") or ""))
            elif isinstance(p, str):
                parts.append(p)
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _user_content_items(content: Any) -> list[dict[str, Any]]:
    """user 消息 content → Responses 的 input content 数组（文本 / 图片）。"""
    if isinstance(content, str):
        return [{"type": "input_text", "text": content}]
    items: list[dict[str, Any]] = []
    if isinstance(content, list):
        for p in content:
            if not isinstance(p, dict):
                continue
            ptype = p.get("type")
            if ptype == "image_url":
                url = p.get("image_url")
                if isinstance(url, dict):
                    url = url.get("url")
                if url:
                    items.append({"type": "input_image", "image_url": url})
            else:
                items.append({"type": "input_text", "text": str(p.get("text") or "")})
    return items or [{"type": "input_text", "text": ""}]


def convert_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """chat 工具定义（{type:function, function:{...}}）→ Responses 工具定义。"""
    out: list[dict[str, Any]] = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and isinstance(t.get("function"), dict):
            fn = t["function"]
            nt: dict[str, Any] = {
                "type": "function",
                "name": fn.get("name"),
                "description": fn.get("description") or "",
            }
            if fn.get("parameters") is not None:
                nt["parameters"] = fn["parameters"]
            if "strict" in fn:
                nt["strict"] = fn["strict"]
            out.append(nt)
        else:  # 已经是 Responses 形状，原样透传
            out.append(t)
    return out


def build_request(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    model: str,
    *,
    temperature: float | None = None,
    top_p: float | None = None,
    reasoning_effort: str | None = None,
    max_output_tokens: int | None = None,
    store: bool = False,
    prompt_cache_key: str | None = None,
) -> dict[str, Any]:
    """把 chat 历史 + 工具定义组装成 Responses 请求体。"""
    instructions: list[str] = []
    input_items: list[dict[str, Any]] = []
    fc_seq = 0

    # 原始 tool_call id → 规范化后的 fc_ id。
    # function_call 与 function_call_output 必须共用同一份映射，否则配对断裂。
    id_map: dict[str, str] = {}
    # 收集历史中已有的 fc_ 编号，避免新生成的 id 与之冲突
    existing_fc = set()
    for _m in (messages or []):
        if isinstance(_m, dict) and (_m.get("role") == "assistant"):
            for _tc in (_m.get("tool_calls") or []):
                if isinstance(_tc, dict):
                    _cid = _tc.get("id") or ""
                    if _cid.startswith("fc_") and _cid[3:].isdigit():
                        existing_fc.add(int(_cid[3:]))

    def _normalize_id(raw: str) -> str:
        """把任意 tool_call id 规范化为 agnes 要求的 fc_ 形式（幂等）。"""
        nonlocal fc_seq
        if not raw:
            fc_seq += 1
            while fc_seq in existing_fc:
                fc_seq += 1
            existing_fc.add(fc_seq)
            out = f"fc_{fc_seq}"
            id_map[raw] = out
            return out
        if raw in id_map:
            return id_map[raw]
        if raw.startswith("fc_"):
            id_map[raw] = raw
            return raw
        fc_seq += 1
        while fc_seq in existing_fc:
            fc_seq += 1
        existing_fc.add(fc_seq)
        out = f"fc_{fc_seq}"
        id_map[raw] = out
        return out

    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")

        if role in ("system", "developer"):
            txt = _text_of(m.get("content"))
            if txt:
                instructions.append(txt)
            continue

        if role == "user":
            input_items.append(
                {"type": "message", "role": "user", "content": _user_content_items(m.get("content"))}
            )
            continue

        if role == "assistant":
            txt = m.get("content")
            if isinstance(txt, str) and txt:
                input_items.append(
                    {"type": "message", "role": "assistant",
                     "content": [{"type": "output_text", "text": txt}]}
                )
            elif not isinstance(txt, str):
                flat = _text_of(txt)
                if flat:
                    input_items.append(
                        {"type": "message", "role": "assistant",
                         "content": [{"type": "output_text", "text": flat}]}
                    )
            # reasoning_content 不转（agnes ResponseInput 不接受 reasoning item）
            for tc in (m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                fn = tc.get("function") or {}
                raw_id = tc.get("id") or ""
                args = fn.get("arguments")
                if not isinstance(args, str):
                    args = json.dumps(args or {}, ensure_ascii=False)
                # 上游 agnes 的 ResponseInput 强制要求 function_call 的 id / call_id
                # 都以 "fc_" 开头，否则反序列化失败 → 400 → 被 ccload/sub2api
                # 包装成 500（表现为多轮工具对话报 500）。
                #
                # 为什么 call_id 也要规范化：multi-agent → ccload → sub2api → agnes 链路上
                # 有两次协议转换，ccload 转 chat 时用 call_id，sub2api 转回
                # responses 时又把它当 id。只要 call_id 还是 call_xxx，修复就会被
                # 中间层抵消。两端都用 fc_ 才能穿透整条链路。
                fc_id = _normalize_id(raw_id)
                input_items.append({
                    "type": "function_call",
                    "id": fc_id,
                    "call_id": fc_id,
                    "name": fn.get("name") or "",
                    "arguments": args,
                })
            continue

        if role == "tool":
            raw_cid = m.get("tool_call_id") or ""
            output = _text_of(m.get("content"))
            # 与 function_call 共用映射，保证 call_id 配对一致
            cid = id_map.get(raw_cid) or _normalize_id(raw_cid)
            item: dict[str, Any] = {"type": "function_call_output", "call_id": cid, "output": output}
            if cid:
                item["id"] = f"fco_{cid}"
            input_items.append(item)
            continue

    payload: dict[str, Any] = {
        "model": model,
        "input": input_items,
        "stream": True,
        "store": bool(store),
    }
    if instructions:
        payload["instructions"] = "\n\n".join(instructions)
    ct = convert_tools(tools)
    if ct:
        payload["tools"] = ct
    if temperature is not None:
        payload["temperature"] = temperature
    if top_p is not None:
        payload["top_p"] = top_p
    if reasoning_effort:
        _EFFORT_MAP = {"xhigh": "max", "minimal": "low"}
        effort_val = _EFFORT_MAP.get(str(reasoning_effort).lower(), str(reasoning_effort))
        payload["reasoning"] = {"effort": effort_val}
    if max_output_tokens:
        payload["max_output_tokens"] = max_output_tokens
    # OpenAI Responses prompt caching：稳定标识符 + 隐式断点
    # （gpt-5.6+ 支持；不支持的网关/上游会忽略未知字段）
    if prompt_cache_key:
        payload["prompt_cache_key"] = prompt_cache_key
        payload["prompt_cache_options"] = {"mode": "implicit", "ttl": "30m"}
    return payload


# --------------------------------------------------------------------------- #
# stream adapter：Responses 事件 → chat.delta 形状
# --------------------------------------------------------------------------- #
def _ns(**kw: Any) -> SimpleNamespace:
    return SimpleNamespace(**kw)


def _chunk(*, content: str | None = None, reasoning: str | None = None,
           tool_calls: list[Any] | None = None, cid: str | None = None) -> SimpleNamespace:
    delta = _ns(
        content=content,
        reasoning_content=reasoning,
        tool_calls=tool_calls,
    )
    return _ns(choices=[_ns(delta=delta)], usage=None, id=cid)


def _usage_field(usage: Any, name: str) -> Any:
    if isinstance(usage, dict):
        return usage.get(name)
    return getattr(usage, name, None)


def _cached_tokens(usage: Any) -> int:
    details = _usage_field(usage, "input_tokens_details")
    if details is None:
        return 0
    if isinstance(details, dict):
        return int(details.get("cached_tokens") or 0)
    return int(getattr(details, "cached_tokens", 0) or 0)


def _usage_chunk(usage: Any, cid: str | None) -> SimpleNamespace:
    if usage is None:
        mapped = None
    else:
        mapped = _ns(
            total_tokens=_usage_field(usage, "total_tokens") or 0,
            prompt_tokens=_usage_field(usage, "input_tokens") or 0,
            completion_tokens=_usage_field(usage, "output_tokens") or 0,
            prompt_tokens_details={"cached_tokens": _cached_tokens(usage)},
        )
    return _ns(choices=[], usage=mapped, id=cid)


def _tc(index: int, *, cid: str | None = None, name: str | None = None,
        args: str | None = None) -> SimpleNamespace:
    return _ns(index=index, id=cid, function=_ns(name=name, arguments=args))


def iter_chat_chunks(client: Any, payload: dict[str, Any]) -> Iterator[SimpleNamespace]:
    """调用 Responses 流，产出与 chat.completions 等价的 chunk 序列。"""
    stream = client.responses.create(**payload)
    for ev in stream:
        et = getattr(ev, "type", None)

        if et == "response.output_text.delta":
            yield _chunk(content=getattr(ev, "delta", "") or "")

        elif et in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
            yield _chunk(reasoning=getattr(ev, "delta", "") or "")

        elif et == "response.output_item.added":
            item = getattr(ev, "item", None)
            if item is not None and getattr(item, "type", None) == "function_call":
                idx = getattr(ev, "output_index", 0)
                cid = getattr(item, "call_id", None) or getattr(item, "id", None)
                yield _chunk(tool_calls=[_tc(idx, cid=cid, name=getattr(item, "name", None) or "", args="")])

        elif et == "response.function_call_arguments.delta":
            idx = getattr(ev, "output_index", 0)
            yield _chunk(tool_calls=[_tc(idx, args=getattr(ev, "delta", "") or "")])

        elif et in ("response.completed", "response.incomplete"):
            resp = getattr(ev, "response", None)
            usage = getattr(resp, "usage", None) if resp is not None else None
            yield _usage_chunk(usage, getattr(resp, "id", None))

        elif et in ("response.failed", "error"):
            status = extract_responses_status(ev)
            code = extract_responses_code(ev)
            err = getattr(ev, "response", None) or getattr(ev, "error", None) or ev
            # 用带 status_code/code 的专用异常，使主循环 is_retryable_api_err 能按
            # 状态码或错误码（server_error / rate_limit_exceeded）判定是否重试
            raise ResponsesAPIError(f"Responses API 失败: {err}", status_code=status, code=code)
