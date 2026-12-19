"""Prompt 缓存监控与上下文注入测试。"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_responses_usage_maps_cached_tokens():
    from chat_client.responses_client import _usage_chunk

    usage = SimpleNamespace(
        total_tokens=120,
        input_tokens=100,
        output_tokens=20,
        input_tokens_details=SimpleNamespace(cached_tokens=64),
    )
    chunk = _usage_chunk(usage, "resp_1")
    assert chunk.usage.prompt_tokens_details["cached_tokens"] == 64

    plain = SimpleNamespace(total_tokens=10, input_tokens=8, output_tokens=2)
    assert _usage_chunk(plain, None).usage.prompt_tokens_details["cached_tokens"] == 0


def test_anthropic_usage_maps_cache_tokens():
    from chat_client.anthropic_client import _usage_chunk

    usage = SimpleNamespace(
        total_tokens=150,
        input_tokens=20,
        output_tokens=30,
        cache_read_input_tokens=80,
        cache_creation_input_tokens=20,
    )
    chunk = _usage_chunk(usage, "msg_1")
    assert chunk.usage.prompt_tokens_details["cached_tokens"] == 80
    assert chunk.usage.prompt_tokens == 120


def test_cached_tokens_from_usage_handles_dict_and_object():
    from chat_client.agent import _cached_tokens_from_usage

    assert _cached_tokens_from_usage({"prompt_tokens_details": {"cached_tokens": 7}}) == 7
    assert _cached_tokens_from_usage(
        SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=9))
    ) == 9
    assert _cached_tokens_from_usage(SimpleNamespace(prompt_tokens_details=None)) == 0


def test_record_usage_writes_cached_tokens_and_summarizes_old_rows(tmp_path, monkeypatch):
    from platform_ext import usage

    ledger = tmp_path / "usage_ledger.jsonl"
    monkeypatch.setattr(usage, "LEDGER_FILE", str(ledger))
    usage.record_usage(
        model="gpt-4o",
        input_tokens=100,
        output_tokens=20,
        total_tokens=120,
        cached_tokens=64,
    )
    rows = usage._read_ledger()
    assert rows[0]["cached_tokens"] == 64

    rows.append({
        "model": "gpt-4o",
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "cost_usd": 0.0,
    })
    summary = usage._summarize(rows, "total")
    assert summary["summary"]["cached_tokens"] == 64


def test_build_messages_injects_context_outside_system(tmp_path):
    from chat_client.agent import Agent
    from chat_client.memory import MemoryManager

    mem = MemoryManager(session_id="t_cache_ctx", sessions_dir=str(tmp_path))
    mem.add_message("user", "当前问题")
    agent = Agent.__new__(Agent)
    agent.system_prompt = "静态系统提示"
    agent.memory = mem
    agent.context_window_kb = 0

    first = agent._build_messages("参考资料 A")
    second = agent._build_messages("参考资料 B")

    assert first[0] == second[0]
    assert first[0] == {"role": "system", "content": "静态系统提示"}
    # 参考资料追加到末尾，不插入历史中间，避免破坏 prompt 缓存前缀
    assert first[-1] == {"role": "user", "content": "[参考资料]\n参考资料 A"}
    assert first[-2] == {"role": "user", "content": "当前问题"}
    # 前缀（除末尾参考资料外）在两次调用间完全一致，保证缓存命中
    assert first[:-1] == second[:-1]
