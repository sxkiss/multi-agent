#!/usr/bin/env python3
"""批量导入 mem0 记忆到知识库（2026-10-13）

流程：拉取全部记忆（/memories?limit=2000）→ 逐条 KnowledgeAdd(text=) 入库
命名：mem0-<agent>-<id前8位>
进度：分批打印到 stdout + 写日志文件，支持断点续传（跳过已入库 doc_id）
"""
import fcntl
import json
import os
import sys
import time

# 单实例锁：cron 每10分钟触发，但一次全量同步可能跑十几分钟，
# 不加锁会多进程并发写 chunks.json.tmp 互相 rename 导致写失败/损坏。
LOCK_F = "/home/sxkiss/multi-agent/scripts/.import_mem0.lock"
_lock_handle = open(LOCK_F, "w")
try:
    fcntl.flock(_lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    print(f"[{time.strftime('%H:%M:%S')}] 已有同步实例在运行，本次跳过", flush=True)
    sys.exit(0)

sys.path.insert(0, "/home/sxkiss/multi-agent")
import requests
from chat_client.tools.knowledge import _get_kb

LOG = "/home/sxkiss/multi-agent/mem0_import.log"
MEM0_URL = "http://127.0.0.1:8000/memories"


def log(msg: str):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def get_agent(m: dict) -> str:
    return str(m.get("agent_id") or m.get("user_id") or "unknown")


def main():
    # 1. 拉取全部记忆
    log("拉取 mem0 全部记忆…")
    r = requests.get(MEM0_URL, params={"limit": 2000}, timeout=15)
    data = r.json()
    mems = data.get("results") or []
    log(f"共 {len(mems)} 条记忆")

    if not mems:
        log("无记忆可导入")
        return

    # 2. 已导入的 doc_id（断点续传）
    kb = _get_kb()
    existing = set()
    try:
        for d in kb.list_documents():
            n = d.get("name") or ""
            if n.startswith("mem0-"):
                existing.add(n)
    except Exception as e:
        log(f"读取已有文档失败（继续）: {e}")

    # 3. 逐条入库
    ok = 0
    fail = 0
    skip = 0
    t0 = time.time()
    for i, m in enumerate(mems, 1):
        mid = str(m.get("id") or "")
        text = str(m.get("memory") or "").strip()
        agent = get_agent(m)
        name = f"mem0-{agent}-{mid[:8]}" if mid else f"mem0-{agent}-{i}"
        if name in existing:
            skip += 1
            continue
        if not text:
            skip += 1
            continue
        try:
            res = kb.add_document(text=text, name=name)
            if res.get("status"):
                ok += 1
                existing.add(name)
            else:
                fail += 1
                log(f"  ✗ 失败 [{i}/{len(mems)}] {name}: {res.get('msg','')[:100]}")
        except Exception as e:
            fail += 1
            log(f"  ✗ 异常 [{i}/{len(mems)}] {name}: {e}")
        if i % 25 == 0:
            dt = time.time() - t0
            log(f"  进度 {i}/{len(mems)} 成功={ok} 失败={fail} 跳过={skip} 耗时={dt:.0f}s")

    dt = time.time() - t0
    log(f"完成：成功={ok} 失败={fail} 跳过={skip} 总耗时={dt:.0f}s")
    log(f"知识库文档总数: {len(kb.list_documents())}")


if __name__ == "__main__":
    main()