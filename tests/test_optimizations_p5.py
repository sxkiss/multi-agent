"""multi-agent P5 优化项（2026-10-15）单元测试：本地专家库自动发现。

- ExpertCatalog 扫描 experts/ 目录
- 专家摘要生成（注入系统提示用）
- InstallExpert 优先从本地库落地为成员

运行：python3 -m pytest tests/test_optimizations_p5.py -q
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _mk_expert(base, eid, label="测试专家", desc="描述", triggers=None, tools=None,
               soul="你是测试专家。", identity="## Name\n测试专家"):
    d = os.path.join(base, "experts", eid)
    os.makedirs(d, exist_ok=True)
    manifest = {
        "id": eid,
        "label": {"zh": label, "en": eid},
        "description": {"zh": desc},
        "icon": "🧪",
        "category": "测试",
        "triggers": triggers or ["测试"],
        "tools": tools or ["Read", "Bash"],
    }
    with open(os.path.join(d, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    with open(os.path.join(d, "SOUL.md"), "w", encoding="utf-8") as f:
        f.write(soul)
    with open(os.path.join(d, "IDENTITY.md"), "w", encoding="utf-8") as f:
        f.write(identity)
    return d


class TestExpertCatalog:
    def test_scan_finds_experts(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "e1", label="专家一")
        _mk_expert(base, "e2", label="专家二")
        cat = ExpertCatalog(base)
        experts = cat.scan(force=True)
        ids = {e.id for e in experts}
        assert ids == {"e1", "e2"}

    def test_scan_skips_non_expert_dirs(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        os.makedirs(os.path.join(base, "experts", "not-an-expert"))
        _mk_expert(base, "real")
        cat = ExpertCatalog(base)
        ids = {e.id for e in cat.scan(force=True)}
        assert ids == {"real"}

    def test_expert_fields(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "e1", label="运维专家", desc="运维描述",
                   triggers=["运维", "部署"], tools=["Read", "Bash"])
        e = ExpertCatalog(base).get("e1")
        assert e.label == "运维专家"
        assert e.description == "运维描述"
        assert e.triggers == ["运维", "部署"]
        assert e.tools == ["Read", "Bash"]
        assert "测试专家" in e.soul

    def test_missing_expert_returns_none(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        assert ExpertCatalog(str(tmp_path)).get("nope") is None

    def test_summary_generation(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "e1", label="专家一")
        summary = ExpertCatalog(base).generate_expert_summary()
        assert "本地专家库" in summary
        assert "专家一" in summary

    def test_empty_summary(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        assert ExpertCatalog(str(tmp_path)).generate_expert_summary() == ""

    def test_to_dict_with_prompt(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "e1")
        e = ExpertCatalog(base).get("e1")
        d = e.to_dict(with_prompt=True)
        assert "soul" in d and "identity" in d


class TestInstallFromLocal:
    def test_install_prefers_local_library(self, tmp_path, monkeypatch):
        """本地专家库已有同名专家时，InstallExpert 应优先读取本地，
        不触发网络取词（fetch_expert_prompt）。"""
        from chat_client.tools import task as TK
        from chat_client.tools import market as M

        base = str(tmp_path)
        # 本地库里放一个同名专家，验证它会被 InstallExpert 直接使用
        _mk_expert(base, "local-expert", label="本地专家",
                   desc="本地库专家", tools=["Read", "Bash"])
        crew_file = str(tmp_path / "crew_agents.json")
        monkeypatch.setattr(TK.AgentRegistry, "CUSTOM_AGENTS_FILE", crew_file)
        monkeypatch.setattr(M, "_MARKET_CACHE_DIR", os.path.join(base, "market_cache"))

        # 记录调用：本地命中时绝不应触发市场取词
        calls = []
        def _fetch(n):
            calls.append(n)
            return n, "市场专家提示词"
        monkeypatch.setattr(M, "fetch_expert_prompt", _fetch)
        monkeypatch.setattr(M, "find_expert_meta", lambda n: {"displayName": "市场专家"})

        out = M.InstallExpert(name="local-expert")
        assert "已安装为团队成员" in out, out
        assert calls == [], "本地命中时不应调用 fetch_expert_prompt（网络取词）"

        data = json.load(open(crew_file, encoding="utf-8"))
        member = data["agents"][0]
        assert member["name"] == "local-expert"
        # backstory 来自本地 SOUL.md（"你是测试专家。"），而非市场提示词
        assert "测试专家" in member["backstory"]
        assert "市场专家提示词" not in member["backstory"]
        # 使用本地专家推荐工具，而非通用默认工具集
        assert member["tools"] == ["Read", "Bash"]

    def test_install_falls_back_to_market(self, tmp_path, monkeypatch):
        """本地没有时回退到市场。"""
        from chat_client.tools import task as TK
        from chat_client.tools import market as M
        from chat_client import experts as EX

        base = str(tmp_path)
        os.makedirs(os.path.join(base, "experts"))
        crew_file = str(tmp_path / "crew_agents.json")
        monkeypatch.setattr(TK.AgentRegistry, "CUSTOM_AGENTS_FILE", crew_file)
        monkeypatch.setattr(EX, "get_catalog", lambda b: EX.ExpertCatalog(base))
        monkeypatch.setattr(M, "fetch_expert_prompt", lambda n: (n, "市场专家提示词"))
        monkeypatch.setattr(M, "find_expert_meta", lambda n: {"displayName": "市场专家"})

        out = M.InstallExpert(name="market-expert")
        assert "已安装为团队成员" in out, out
        data = json.load(open(crew_file, encoding="utf-8"))
        assert "市场专家提示词" in data["agents"][0]["backstory"]


class TestMarketCache:
    """P5：市场专家落盘后自动发现。"""

    def test_cache_market_expert_then_discovered(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        cat = ExpertCatalog(base)
        d = cat.cache_market_expert("marketing-expert", "你是营销专家。",
                                    {"displayName": {"zh": "营销专家"},
                                     "description": {"zh": "增长与营销"},
                                     "tags": [{"zh": "营销"}]})
        assert os.path.isdir(d)
        e = cat.get("marketing-expert")
        assert e is not None
        assert e.source == "market"
        assert "营销专家" in e.soul
        assert e.label == "营销专家"

    def test_bundled_takes_precedence_over_market(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "dup", label="内置版")
        cat = ExpertCatalog(base)
        cat.cache_market_expert("dup", "市场版", {"displayName": "市场版"})
        e = cat.get("dup")
        assert e.source == "bundled"
        assert e.label == "内置版"

    def test_summary_shows_both_sources(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "b1", label="内置一")
        cat = ExpertCatalog(base)
        cat.cache_market_expert("m1", "市场专家", {"displayName": "市场一"})
        s = cat.generate_expert_summary()
        assert "内置专家" in s and "市场专家缓存" in s
        assert "内置一" in s and "市场一" in s

    def test_cache_rejects_illegal_id(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        cat = ExpertCatalog(str(tmp_path))
        with pytest.raises(ValueError):
            cat.cache_market_expert("../../etc/passwd", "x")

    def test_market_cache_not_in_git(self, tmp_path):
        """market 目录应可被识别（source=market），便于前端区分。"""
        from chat_client.experts import ExpertCatalog
        cat = ExpertCatalog(str(tmp_path))
        cat.cache_market_expert("m2", "x", {})
        dicts = {e["id"]: e for e in cat.list_dicts()}
        assert dicts["m2"]["source"] == "market"


class TestExpertFullModel:
    """P5：专家完整数据模型（welcome/quick_prompts/files/color）。"""

    def test_full_manifest_fields(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        d = os.path.join(base, "experts", "full")
        os.makedirs(d)
        manifest = {
            "id": "full",
            "label": {"zh": "完整专家"},
            "description": {"zh": "描述"},
            "welcome_message": {"zh": "欢迎语"},
            "icon": "🚀",
            "color": "#123456",
            "category": "测试",
            "prompt_files": ["SOUL.md", "IDENTITY.md"],
            "quick_prompts": [
                {"title": {"zh": "快捷1"}, "description": {"zh": "d1"},
                 "prompt": {"zh": "p1"}, "color": "#fff", "icon_name": "star"},
            ],
        }
        json.dump(manifest, open(os.path.join(d, "manifest.json"), "w", encoding="utf-8"), ensure_ascii=False)
        open(os.path.join(d, "SOUL.md"), "w").write("你是完整专家。")
        open(os.path.join(d, "IDENTITY.md"), "w").write("# Identity")
        e = ExpertCatalog(base).get("full")
        assert e.welcome_message == "欢迎语"
        assert e.color == "#123456"
        assert len(e.quick_prompts) == 1
        assert e.quick_prompts[0]["title"] == "快捷1"
        assert e.prompt_files == ["SOUL.md", "IDENTITY.md"]

    def test_files_recursive_discovery(self, tmp_path):
        """discover_seed_paths：递归列出所有文件（排除 manifest）。"""
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        d = os.path.join(base, "experts", "rec")
        os.makedirs(os.path.join(d, "skills", "sub"))
        json.dump({"id": "rec"}, open(os.path.join(d, "manifest.json"), "w"))
        open(os.path.join(d, "SOUL.md"), "w").write("s")
        open(os.path.join(d, "skills", "sub", "helper.py"), "w").write("x")
        e = ExpertCatalog(base).get("rec")
        assert "SOUL.md" in e.files
        assert "skills/sub/helper.py" in e.files
        assert "manifest.json" not in e.files  # 排除 manifest

    def test_to_dict_has_full_fields(self, tmp_path):
        from chat_client.experts import ExpertCatalog
        base = str(tmp_path)
        _mk_expert(base, "e1")
        d = ExpertCatalog(base).get("e1").to_dict()
        for k in ("welcome_message", "quick_prompts", "color", "prompt_files", "files"):
            assert k in d
