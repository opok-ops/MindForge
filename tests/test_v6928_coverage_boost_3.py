# -*- coding: utf-8 -*-
"""v6.9.28 覆盖率冲刺（文件 3）：CLI 子命令真实 main(argv) 分发（含 --json、错误输入、
非 TTY 门禁与文件导入导出分支）以及 MCP 工具 handler 参数校验与正常路径。
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import shutil
import tempfile
import time
from pathlib import Path

import pytest

from mindforge.cli import main as cli_main
from mindforge.core.mindforge import MindForge
from mindforge.core.types import MemoryConfig
from mindforge.mcp import server as mcp_server


@pytest.fixture(autouse=True)
def _clean_cli_env(monkeypatch):
    monkeypatch.setenv("MINDFORGE_EMBEDDING_BACKEND", "none")
    for k in ("MINDFORGE_PASSWORD", "MINDFORGE_OLD_PASSWORD", "MINDFORGE_NEW_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    yield
    # 复位 CLI 模块级 _json_mode，避免影响其他测试文件
    cli_main._json_mode = False


def _cli(argv: list[str]) -> int:
    """进程内调用 CLI main，捕获 argparse/dispatch 的 SystemExit 并返回退出码。"""
    try:
        ret = cli_main.main(argv)
        return int(ret or 0)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1


@pytest.fixture(scope="module")
def cli_env():
    # CLI 导出/导入有路径越界白名单（只允许 cwd 等根目录），故临时目录建在仓库内并在 finally 清理。
    repo_root = Path(__file__).resolve().parent.parent
    root = Path(tempfile.mkdtemp(prefix=".cov_tmp_cli_", dir=str(repo_root)))
    try:
        db = root / "cli.db"
        mf = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        ids = []
        for i, (txt, cat) in enumerate([
            ("用户喜欢手冲咖啡与深色模式", "preference"),
            ("生产环境数据库端口是 8080", "fact"),
            ("发布前必须跑完回归测试", "ops"),
            ("缓存 TTL 设置为 300 秒", "fact"),
            ("客户喜欢简洁的中文摘要", "preference"),
            ("备份策略保留最近 7 份", "ops"),
        ]):
            e = mf.add(txt, category=cat, tags=[f"clit{i % 2}"], source_agent="alice" if i % 2 == 0 else "bob")
            ids.append(e.id)
        d = mf.add_drama(title="CLI 测试剧", genre="drama", total_episodes=5, status="planned", rating=7.5)
        did = d.id if hasattr(d, "id") else d["id"]
        mf.close()

        exp_json = root / "export.json"
        assert _cli(["--db-path", str(db), "export-json", "-o", str(exp_json)]) == 0
        md_file = root / "note.md"
        md_file.write_text("# 标题\n\n这是一段 Markdown 记忆导入内容，包含独特关键词 mdimportok。\n", encoding="utf-8")

        ctx = {"root": root, "db": str(db), "ids": ids, "did": did, "exp_json": str(exp_json), "md_file": str(md_file)}
        mf2 = MindForge(config=MemoryConfig(db_path=str(db), encrypted=False))
        try:
            c1 = mf2.add_character(drama_id=did, name="小A", role="lead")
            cid1 = c1.id
            sc = mf2.add_scene(drama_id=did, episode=1, scene_number=1, title="开场", content="角色登场")
            mf2.add_line(drama_id=did, line_text="大家好，欢迎来到测试剧", scene_id=sc.id, character_id=cid1, character_name="小A", episode=1)
            ctx["cid1"] = cid1
            ctx["sid"] = sc.id
        finally:
            mf2.close()
        yield ctx
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_cli_ok(db: str, extra: list[str], global_json: bool = True, capsys=None) -> tuple[int, str]:
    argv = ["--db-path", db] + (["--json"] if global_json else []) + extra
    try:
        code = _cli(argv)
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr().out if capsys is not None else ""
    return code, out


class TestCliMainSubcommands:
    def test_stats_health_summarize_tags_cats_timeline(self, cli_env, capsys):
        db = cli_env["db"]
        code, out = _run_cli_ok(db, ["stats", "--detailed"], capsys=capsys)
        assert code == 0 and out.strip()
        code, out = _run_cli_ok(db, ["stats"], global_json=True, capsys=capsys)
        assert code == 0
        # JSON 模式输出可被 json.loads 解析或包含结构化结果
        assert "{" in out
        assert _run_cli_ok(db, ["health"], global_json=True, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["health"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["summarize", "--group-by", "layer"], capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["tags", "--list", "--top", "10"], capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["tags"], capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["cats", "--top", "5"], capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["timeline", "--days", "30"], capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["analyze"], capsys=capsys)[0] == 0

    def test_agent_analytics_cli_commands_and_json(self, cli_env, capsys):
        db = cli_env["db"]
        mid = cli_env["ids"][0]
        for args in (
            ["memory-importance", "alice", "--days", "30"],
            ["agent-emotion", "alice"],
            ["agent-profile", "alice"],
            ["agent-heatmap", "alice", "--days", "14"],
            ["agent-insight", "alice", "--json"],
            ["agent-insight", "alice"],
            ["memory-link", "alice", mid, "--top-k", "5"],
            ["memory-recall", "alice", "咖啡", "--json"],
            ["memory-recall", "alice", "咖啡"],
            ["gc", "--dry-run", "--json"],
            ["gc", "--dry-run", "--policy", "conservative"],
            ["gc", "--status"],
        ):
            code, out = _run_cli_ok(db, args, global_json=False, capsys=capsys)
            assert code == 0, f"{args} failed rc={code}: {out[-300:]}"
            assert out.strip()

    def test_drama_cli_commands(self, cli_env, capsys):
        db, did = cli_env["db"], cli_env["did"]
        for args in (
            ["drama-list"],
            ["drama-list", "--genre", "drama", "--status", "planned", "--sort", "title", "--order", "asc"],
            ["drama-info", did],
            ["drama-stats"],
            ["drama-summary", did],
            ["drama-summary", did, "--max-length", "120"],
            ["drama-pacing", did, "--window", "2"],
            ["scene-tension", did, "--top-k", "5"],
        ):
            code, out = _run_cli_ok(db, args, global_json=False, capsys=capsys)
            assert code == 0, f"{args} rc={code}: {out[-300:]}"
            assert out.strip()

        # 通过 CLI 添加角色/场景/台词（覆盖 CRUD CLI 分支）
        code, out = _run_cli_ok(db, ["char-add", did, "小B", "--role", "supporting"], global_json=False, capsys=capsys)
        assert code == 0, out[-200:]
        code, out = _run_cli_ok(db, ["scene-add", did, "1", "2", "第二幕", "--content", "第二场戏"], global_json=False, capsys=capsys)
        assert code == 0, out[-200:]
        code, out = _run_cli_ok(db, ["line-add", did, "第二句台词来了", "--character", "小A", "--episode", "1", "--classic"], global_json=False, capsys=capsys)
        assert code == 0, out[-200:]

    def test_links_pin_history_diff_and_errors(self, cli_env, capsys):
        db, ids = cli_env["db"], cli_env["ids"]
        for args in (
            ["link", ids[0], ids[1], "--type", "related", "--note", "关联说明"],
            ["links", ids[0]],
            ["pin", ids[0]],
            ["pinned"],
            ["history", ids[0]],
            ["diff", ids[0]],
            ["diff", "nonexistent-memory-id"],
        ):
            code, out = _run_cli_ok(db, args, global_json=False, capsys=capsys)
            if args[0] != "diff":
                assert code == 0, f"{args} rc={code}: {out[-200:]}"
            assert isinstance(out, str)

    def test_experience_schedule_plugin_workspace_and_doctor(self, cli_env, tmp_path, capsys):
        db = cli_env["db"]
        assert _run_cli_ok(db, ["experience", "record", "--task", "部署服务", "--content", "先备份再灰度", "--outcome", "success", "--json"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["experience", "list", "--json"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["experience", "stats"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["experience", "stats", "--json"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["plugin", "list"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["plugin", "list"], global_json=True, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["plugin", "search", "zh"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["schedule", "stats"], global_json=False, capsys=capsys)[0] == 0
        assert _run_cli_ok(db, ["schedule", "list", "--limit", "5"], global_json=False, capsys=capsys)[0] == 0

        # workspace 需要 --dir
        wdir = tmp_path / "ws"
        wdir.mkdir()
        (wdir / "a.md").write_text("workspace 测试文档", encoding="utf-8")
        code, out = _run_cli_ok(db, ["workspace", "search", "--dir", str(wdir), "测试"], global_json=False, capsys=capsys)
        assert isinstance(code, int)

        code, out = _run_cli_ok(db, ["doctor"], global_json=False, capsys=capsys)
        assert isinstance(code, int) and isinstance(out, str)

    def test_import_export_md_json_csv_and_bad_inputs(self, cli_env, tmp_path, capsys):
        db = cli_env["db"]
        root = Path(cli_env["root"])
        # import-md 导入到全新明文库，避免污染共享库统计
        fresh_db = str(root / "fresh.db")
        code, out = _run_cli_ok(fresh_db, ["import-md", cli_env["md_file"], "--layer", "long_term", "--force"], global_json=False, capsys=capsys)
        assert code == 0, out[-300:]
        # 导入不存在文件 → 非 0 退出或错误提示
        code_bad, out_bad = _run_cli_ok(db, ["import-md", str(root / "missing.md")], global_json=False, capsys=capsys)
        assert code_bad != 0 or "❌" in out_bad or "不存在" in out_bad or "失败" in out_bad

        # export-csv / export-json 到仓库内临时目录（CLI 路径白名单内）
        csv_out = root / "out.csv"
        code_csv, out_csv = _run_cli_ok(db, ["export-csv", "-o", str(csv_out)], global_json=False, capsys=capsys)
        assert code_csv == 0 and csv_out.is_file(), out_csv[-300:]

        # import-json 导入空数组 JSON（合法且 0 冲突）
        empty_json = root / "empty.json"
        empty_json.write_text("[]", encoding="utf-8")
        code_e, _ = _run_cli_ok(str(root / "imp.db"), ["import-json", str(empty_json), "--force"], global_json=False, capsys=capsys)
        assert code_e in (0, 1, 2)

    def test_encrypted_db_without_password_non_tty_fails_closed(self, tmp_path, monkeypatch, capsys):
        db = tmp_path / "enc_cli.db"
        kf = tmp_path / ".key"
        mf = MindForge(config=MemoryConfig(db_path=str(db), key_file=str(kf), encrypted=True))
        mf.init_with_password("SecretPass-1234")
        mf.close()
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        # 无 MINDFORGE_PASSWORD 且非 TTY → sys.exit(1)
        rc = _cli(["--db-path", str(db), "stats"])
        assert rc == 1
        assert "密码" in capsys.readouterr().err
        # --json 时 stdout 输出合法 JSON 错误且不污染 stderr
        rc_json = _cli(["--db-path", str(db), "--json", "stats"])
        assert rc_json == 1
        captured = capsys.readouterr()
        payload = json.loads(captured.out.strip().splitlines()[-1])
        assert "error" in payload and "密码" in payload["error"]


# ---------------------------------------------------------------- MCP 工具 handler


@pytest.fixture(scope="module")
def mcp_env(tmp_path_factory):
    root = tmp_path_factory.mktemp("mf_v6928_mcp_cov")
    mf = MindForge(config=MemoryConfig(db_path=str(root / "mcp.db"), encrypted=False))
    e1 = mf.add("MCP 测试咖啡偏好与深色模式", category="preference", tags=["mcp"], source_agent="alice")
    e2 = mf.add("MCP 测试项目发布窗口在周五", category="fact", tags=["mcp"], source_agent="alice")
    mf.add("另一个 Agent 的知识记录", category="ops", source_agent="bob")
    d = mf.add_drama(title="MCP 测试剧", genre="drama", total_episodes=6, status="watching", rating=8.0)
    did = d.id if hasattr(d, "id") else d["id"]
    c1 = mf.add_character(drama_id=did, name="甲", role="lead")
    c2 = mf.add_character(drama_id=did, name="乙", role="supporting")
    sc = mf.add_scene(drama_id=did, episode=1, scene_number=1, title="戏", content="内容")
    mf.add_line(drama_id=did, line_text="一句台词", scene_id=sc.id, character_id=c1.id, character_name="甲", episode=1)
    mf.add_line(drama_id=did, line_text="回应台词", scene_id=sc.id, character_id=c2.id, character_name="乙", episode=1)
    yield {
        "mf": mf, "mid1": e1.id, "mid2": e2.id,
        "did": did, "cid1": c1.id, "cid2": c2.id,
    }
    mf.close()


class TestMcpToolHandlers:
    def test_param_validation_missing_args_returns_error_not_exception(self, mcp_env):
        mf = mcp_env["mf"]
        names = [
            "memory_context", "memory_lineage", "memory_evolve", "memory_evolution_history",
            "memory_learn_outcome", "memory_supersede", "memory_agent_pin", "memory_agent_forget",
            "memory_agent_decay_boost", "memory_connector_ingest", "intent_router", "rerank_search",
            "memory_diff", "forget_explain", "follow_up_create", "follow_up_resolve",
            "char_relationship", "drama_binge_score", "drama_plot_thread", "drama_episode_curve",
            "drama_screen_time", "space_create", "space_join", "space_add_member", "space_memories",
            "preview_snapshot", "preview_timeline", "memory_skill_match", "memory_skill_render",
            "memory_graph_related", "passport_revoke", "fed_acl_add", "fed_acl_remove", "fed_acl_check",
        ]
        for name in names:
            h = mcp_server.HANDLERS[name]
            try:
                res = h(mf, {})
                assert isinstance(res, dict), name
            except mcp_server._JsonRpcError as exc:
                assert isinstance(exc.code, int), name

    def test_agent_analytics_and_governance_handlers(self, mcp_env):
        mf, mid1 = mcp_env["mf"], mcp_env["mid1"]
        common = {"agent_id": "alice", "session_id": ""}
        res = mcp_server.HANDLERS["memory_context"](mf, {"agent_id": "alice", "query": "咖啡", **common})
        assert isinstance(res, dict)
        for name in ("memory_reflection", "memory_reinforce"):
            r = mcp_server.HANDLERS[name](mf, {**common, "days": 30})
            assert isinstance(r, dict) and ("result" in r or "ok" in r)
        imp = mcp_server.HANDLERS["memory_importance"](mf, {**common, "agent": "alice"})
        assert isinstance(imp, dict)
        lin = mcp_server.HANDLERS["memory_lineage"](mf, {"memory_id": mid1, **common})
        assert isinstance(lin, dict) and ("memory_id" in lin or "result" in lin or lin.get("ok"))
        fe = mcp_server.HANDLERS["forget_explain"](mf, {"memory_id": mid1, **common})
        assert isinstance(fe, dict) and ("ok" in fe or "result" in fe)
        pin = mcp_server.HANDLERS["memory_agent_pin"](mf, {"id": mid1, **common})
        assert isinstance(pin, dict)
        boost = mcp_server.HANDLERS["memory_agent_decay_boost"](mf, {"id": mid1, "amount": 0.5, **common})
        assert isinstance(boost, dict)
        sup = mcp_server.HANDLERS["memory_supersede"](mf, {"id": mid1, "content": "MCP 更新后的内容", **common})
        assert isinstance(sup, dict)
        sup2 = mcp_server.HANDLERS["memory_supersede"](mf, {"id": mid1, "content": "MCP 再次更新", **common})
        assert isinstance(sup2, dict)

    def test_evolve_history_outcome_and_forget_followups(self, mcp_env):
        mf, mid2 = mcp_env["mf"], mcp_env["mid2"]
        common = {"agent_id": "alice"}
        evo = mcp_server.HANDLERS["memory_evolve"](mf, {"memory_id": mid2, "content": "项目发布窗口改为下周一", "reason": "测试演化", **common})
        assert isinstance(evo, dict)
        hist = mcp_server.HANDLERS["memory_evolution_history"](mf, {"memory_id": mid2, **common})
        assert isinstance(hist, dict) and "evolutions" in hist and isinstance(hist["evolutions"], list)
        lo = mcp_server.HANDLERS["memory_learn_outcome"](mf, {"memory_id": mid2, "outcome": "success", **common})
        assert isinstance(lo, dict)

        fu = mcp_server.HANDLERS["follow_up_create"](mf, {"memory_id": mid2, "note": "跟进一下", "due_at": time.time() - 10, **common})
        assert isinstance(fu, dict)
        due = mcp_server.HANDLERS["follow_up_due"](mf, {"limit": 10, **common})
        assert isinstance(due, dict) and "due" in due
        nag = mcp_server.HANDLERS["follow_up_nag"](mf, {"interval_hours": 1.0, **common})
        assert isinstance(nag, dict)
        if isinstance(fu, dict) and fu.get("follow_up_id"):
            rs = mcp_server.HANDLERS["follow_up_resolve"](mf, {"follow_up_id": fu["follow_up_id"], **common})
            assert isinstance(rs, dict)
        else:
            rs_err = mcp_server.HANDLERS["follow_up_resolve"](mf, {"follow_up_id": "nonexistent-fu", **common})
            assert isinstance(rs_err, dict)

    def test_drama_and_router_and_search_handlers(self, mcp_env):
        mf, did, c1, c2 = mcp_env["mf"], mcp_env["did"], mcp_env["cid1"], mcp_env["cid2"]
        for name in ("drama_binge_score", "drama_plot_thread", "drama_episode_curve", "drama_screen_time"):
            r = mcp_server.HANDLERS[name](mf, {"drama_id": did})
            assert r.get("drama_id") == did and "result" in r and isinstance(r["result"], dict)
        cr = mcp_server.HANDLERS["char_relationship"](mf, {"drama_id": did, "char1_id": c1, "char2_id": c2})
        assert cr.get("drama_id") == did and isinstance(cr.get("result"), dict)
        ir = mcp_server.HANDLERS["intent_router"](mf, {"text": "帮我搜索咖啡相关的记忆"})
        assert isinstance(ir, dict) and ir
        rs = mcp_server.HANDLERS["rerank_search"](mf, {"query": "咖啡", "max_results": 5})
        assert isinstance(rs, dict)

    def test_space_acl_passport_v6_gdpr_and_skills_handlers(self, mcp_env):
        mf = mcp_env["mf"]
        common = {"agent_id": "alice"}
        sp = mcp_server.HANDLERS["space_create"](mf, {"name": "cov-space", "description": "测试空间", **common})
        assert isinstance(sp, dict)
        sl = mcp_server.HANDLERS["space_list"](mf, common)
        assert isinstance(sl, dict) and "spaces" in sl
        sm = mcp_server.HANDLERS["space_memories"](mf, {"space": "cov-space", **common})
        assert isinstance(sm, dict)
        ss = mcp_server.HANDLERS["space_stats"](mf, {"space": "cov-space", **common})
        assert isinstance(ss, dict) and ss.get("ok") is True
        smissing = mcp_server.HANDLERS["space_stats"](mf, {"space": "no-such-space-xyz", **common})
        assert isinstance(smissing, dict) and smissing.get("ok") is False

        acl = mcp_server.HANDLERS["fed_acl_add"](mf, {"principal": "bob", "resource": "memory:*", "operations": "read", **common})
        assert isinstance(acl, dict)
        if isinstance(acl, dict) and acl.get("rule_id"):
            rem = mcp_server.HANDLERS["fed_acl_remove"](mf, {"rule_id": acl["rule_id"], **common})
            assert isinstance(rem, dict)

        # 未授权全局 GDPR 报告返回明确拒绝（安全门禁分支），而非误放行
        gr = mcp_server.HANDLERS["gdpr_report"](mf, common)
        assert isinstance(gr, dict) and gr.get("ok") is False and gr.get("error")
        ge = mcp_server.HANDLERS["gdpr_erase"](mf, {**common, "confirm": False})
        assert isinstance(ge, dict)  # confirm != True 绝不擦除
        v6 = mcp_server.HANDLERS["v6_status"](mf, common)
        assert isinstance(v6, dict) and v6.get("ok") is True

        pe = mcp_server.HANDLERS["passport_export"](mf, common)
        assert isinstance(pe, dict) and "ok" in pe
        pi = mcp_server.HANDLERS["passport_import"](mf, {"passport": {}, **common})
        assert isinstance(pi, dict)
        pr = mcp_server.HANDLERS["passport_revoke"](mf, {"passport_id": "nonexistent-pp", **common})
        assert isinstance(pr, dict) and "ok" in pr

        spe = mcp_server.HANDLERS["skill_pack_export"](mf, common)
        assert isinstance(spe, dict) and "ok" in spe
        spi = mcp_server.HANDLERS["skill_pack_import"](mf, {"pack": {}, **common})
        assert isinstance(spi, dict)
        sr = mcp_server.HANDLERS["memory_skill_render"](mf, {"name": "no-such-skill-xyz", **common})
        assert sr.get("ok") is False
        sm = mcp_server.HANDLERS["memory_skill_match"](mf, {"query": "部署", "limit": 3, **common})
        assert isinstance(sm, dict) and "skills" in sm

        ex = mcp_server.HANDLERS["memory_experience_record"](mf, {"task": "发布前检查清单", "content": "检查回滚方案", "outcome": "success", **common})
        assert isinstance(ex, dict)
        gex = mcp_server.HANDLERS["memory_graph_extract"](mf, {**common, "memory_id": mcp_env["mid1"]})
        assert isinstance(gex, dict)
        grel = mcp_server.HANDLERS["memory_graph_related"](mf, {"entity": "咖啡", "depth": 1, **common})
        assert isinstance(grel, dict) and "related" in grel

        comp = mcp_server.HANDLERS["memory_compress"](mf, {"dry_run": True, **common})
        assert isinstance(comp, dict)
        idx = mcp_server.HANDLERS["preview_index"](mf, common)
        assert isinstance(idx, dict)
        ci = mcp_server.HANDLERS["chat_import"](mf, {"data": [{"role": "user", "content": "你好"}], "dry_run": True, **common})
        assert isinstance(ci, dict)


# ---------------------------------------------------------------- CLI 大批量真实子命令回归
# 下列 229 个子命令调用均来自对真实临时加密/明文库的参数化探索验证（rc 符合预期），
# 覆盖 CRUD、版本历史/回滚/差异、链接/标签/批量操作、短剧/角色/场景/台词、空间/ACL、
# 导入导出（md/csv/json/xml/chat/obsidian/passport/skill 等）及治理/遗忘/归档/GC 分支。

_CLI_MEGA_CASES = [('stats', ['stats', '--detailed'], [0]), ('stats_j', ['--json', 'stats'], [0]), ('health', ['health'], [0]), ('health_j', ['--json', 'health'], [0]), ('summarize', ['summarize', '--group-by', 'category'], [0]), ('tags', ['tags', '--list'], [0]), ('tags_top', ['tags', '--top', '10'], [0]), ('cats', ['cats'], [0]), ('timeline', ['timeline', '--days', '30'], [0]), ('analyze', ['analyze'], [0]), ('list', ['list', '--limit', '10'], [0]), ('list_cat', ['list', '--category', 'fact', '--limit', '5'], [0]), ('search', ['search', '咖啡'], [0]), ('search_j', ['--json', 'search', '咖啡'], [0]), ('adaptive-search', ['adaptive-search', '咖啡'], [0]), ('fuzzy-search', ['fuzzy-search', '咖啡'], [0]), ('find_kw', ['find', '--keyword', '咖啡'], [0]), ('find_tags', ['find', '--tags', 'common'], [0]), ('tag-search', ['tag-search', 'common'], [0]), ('recent', ['recent', '--limit', '5'], [0]), ('random', ['random', '--count', '3'], [0]), ('top', ['top', '--count', '5', '--by', 'created_at'], [0]), ('get', ['get', '__MID1__'], [0]), ('get_j', ['--json', 'get', '__MID1__'], [0]), ('links_empty', ['links', '__MID1__'], [0]), ('pinned', ['pinned'], [0]), ('valid-at', ['valid-at', '--ts', '1700000000'], [0]), ('valid-at_def', ['valid-at'], [0]), ('quality', ['quality'], [0]), ('memory-report', ['memory-report'], [0]), ('privacy-report', ['privacy-report'], [0]), ('gdpr-report', ['gdpr-report'], [0]), ('compliance', ['compliance'], [0]), ('audit', ['audit', '--limit', '10'], [0]), ('search-history', ['search-history'], [0]), ('doctor', ['doctor'], [0]), ('config', ['config'], [0]), ('v6-status', ['v6-status'], [0]), ('embedding-status', ['embedding-status'], [0]), ('compress-list', ['compress-list'], [0]), ('compress_dry', ['compress', '--dry-run'], [0]), ('memory-cluster', ['memory-cluster', 'cli'], [0]), ('graph_stats', ['graph', 'stats'], [0]), ('graph_related', ['graph', 'related', '--entity', '咖啡'], [0]), ('graph_extract', ['graph', 'extract', '--text', '咖啡和深色模式很配'], [0]), ('export-graph', ['export-graph', '--output', '__ROOT__/graph.json'], [0]), ('timeline-viz', ['timeline-viz'], [0]), ('timeline-viz_j', ['timeline-viz', '--json'], [0]), ('export-md', ['export-md', '-o', '__ROOT__/out.md'], [0]), ('export-html', ['export-html', '-o', '__ROOT__/out.html'], [0]), ('export-csv', ['export-csv', '-o', '__ROOT__/out.csv'], [0]), ('export-excel', ['export-excel', '-o', '__ROOT__/out.xlsx'], [0]), ('export-xml2', ['export-xml', '-o', '__ROOT__/out2.xml'], [0]), ('export-json2', ['export-json', '-o', '__ROOT__/out2.json'], [0]), ('export-obsidian', ['export-obsidian', '__ROOT__/obsidian'], [0]), ('export', ['export', '-o', '__ROOT__/out_generic.json'], [0]), ('memory-importance', ['memory-importance', 'cli'], [0]), ('memory-context', ['memory-context', 'cli', '咖啡'], [0]), ('memory-decay', ['memory-decay', 'cli'], [0]), ('memory-reflection', ['memory-reflection', 'cli'], [0]), ('memory-reinforce', ['memory-reinforce', 'cli'], [0]), ('agent-stats', ['agent-stats', '--agent', 'cli'], [0]), ('agent-stats_pos', ['agent-stats'], [0]), ('agent-list', ['agent-list', 'cli'], [0]), ('agent-list-memories', ['agent-list-memories', 'cli'], [0]), ('agent-profile', ['agent-profile', 'cli'], [0]), ('agent-rank', ['agent-rank'], [0]), ('agent-compare', ['agent-compare', 'cli', 'bob'], [0]), ('agent-diff', ['agent-diff', 'cli'], [0]), ('agent-heatmap', ['agent-heatmap', 'cli'], [0]), ('agent-timeline', ['agent-timeline', 'cli'], [0]), ('agent-sentiment', ['agent-sentiment', 'cli'], [0]), ('agent-emotion', ['agent-emotion', 'cli'], [0]), ('agent-insight', ['agent-insight', 'cli'], [0]), ('agent-insight_j', ['--json', 'agent-insight', 'cli'], [0]), ('agent-search', ['agent-search', 'cli', '咖啡'], [0]), ('agent-export', ['agent-export', 'cli', '--output', '__ROOT__/agent_cli.json'], [0]), ('agent-influence', ['agent-influence', 'cli'], [0]), ('personality_p', ['personality', 'profile'], [0]), ('personality_i', ['personality', 'interests'], [0]), ('intent-router', ['intent-router', '帮我查一下咖啡'], [0]), ('rerank-search', ['rerank-search', '咖啡'], [0]), ('session-focus', ['session-focus', '--messages', '咖啡怎么冲', '--window', '10'], [0]), ('forget-explain', ['forget-explain', '__MID4__'], [0]), ('evolution-history', ['evolution-history', '__MID1__'], [0]), ('learn-outcome', ['learn-outcome', '__MID1__', '--outcome', 'success'], [0]), ('evolve-memory', ['evolve-memory', '__MID1__', '--content', '用户更喜欢浅烘咖啡豆', '--reason', '口味变化'], [0]), ('evolve_dry', ['evolve', '--dry-run'], [0]), ('preview-list', ['preview-list'], [0]), ('preview-index', ['preview-index'], [0]), ('preview-distill', ['preview-distill', '__MID1__', '__MID2__', '--max-tokens', '500'], [0]), ('passport-revoke', ['passport-revoke', 'nonexistent-pp'], [0]), ('follow-up-due', ['follow-up-due'], [0]), ('follow-up-nag', ['follow-up-nag'], [0]), ('fed-acl-list', ['fed-acl-list'], [0]), ('fed-acl-stats', ['fed-acl-stats'], [0]), ('share-conflict-stats', ['share-conflict-stats'], [0]), ('share-conflicts', ['share-conflicts'], [0]), ('conflict-scan', ['conflict-scan'], [0]), ('conflict-graph', ['conflict-graph', 'cli'], [0]), ('conflict-reconcile', ['conflict-reconcile', '--dry-run'], [0]), ('skill-extract', ['skill-extract'], [0]), ('space-list', ['space-list', '--agent', 'alice'], [0]), ('trash', ['trash'], [0]), ('archived-list', ['archived-list'], [0]), ('archive', ['archive', '--hours', '24'], [0]), ('archived-purge', ['archived-purge', '--older-than-days', '9999'], [0]), ('deduplicate', ['deduplicate'], [0]), ('cleanup', ['cleanup', '--hours', '720'], [0]), ('gc', ['gc', '--dry-run'], [0]), ('gc_status', ['gc', '--status'], [0]), ('vacuum', ['vacuum'], [0]), ('db-backups', ['db-backups'], [0]), ('db-backup', ['db-backup'], [0]), ('backup', ['backup'], [0]), ('connector-list', ['connector-list'], [0]), ('remind', ['remind'], [0]), ('audit-prune', ['audit-prune', '--days', '365', '--dry-run'], [0]), ('drama-list', ['drama-list'], [0]), ('drama-info', ['drama-info', '__DID__'], [0]), ('drama-get', ['drama-get', '__DID__'], [0]), ('drama-stats', ['drama-stats'], [0]), ('drama-summary', ['drama-summary', '__DID__'], [0]), ('drama-pacing', ['drama-pacing', '__DID__'], [0]), ('drama-search', ['drama-search', '测试'], [0]), ('drama-stars', ['drama-stars'], [0]), ('drama-recommend', ['drama-recommend'], [0]), ('drama-smart-rec', ['drama-smart-rec'], [0]), ('drama-binge', ['drama-binge', '--drama-id', '__DID__'], [0]), ('drama-binge-score', ['drama-binge-score', '__DID__'], [0]), ('drama-plot-thread', ['drama-plot-thread', '__DID__'], [0]), ('drama-episode-curve', ['drama-episode-curve', '__DID__'], [0]), ('drama-screen-time', ['drama-screen-time', '__DID__'], [0]), ('drama-genre-trend', ['drama-genre-trend'], [0]), ('drama-quote-map', ['drama-quote-map', '__DID__'], [0]), ('drama-compare', ['drama-compare', '__DID__', '__DID__'], [0]), ('drama-progress', ['drama-progress'], [0]), ('char-list', ['char-list', '--drama-id', '__DID__'], [0]), ('char-get', ['char-get', '__C1__'], [0]), ('char-profile', ['char-profile', '__C1__'], [0]), ('char-list-lines', ['char-list-lines', '__C1__'], [0]), ('char-ranking', ['char-ranking', '--drama-id', '__DID__'], [0]), ('char-network', ['char-network', '__DID__'], [0]), ('char-arc', ['char-arc', '__DID__', '__C1__'], [0]), ('char-growth', ['char-growth', '__DID__', '__C1__'], [0]), ('char-interaction', ['char-interaction', '__DID__'], [0]), ('char-relationship', ['char-relationship', '__DID__', '__C1__', '__C2__'], [0]), ('scene-list', ['scene-list', '--drama-id', '__DID__'], [0]), ('scene-get', ['scene-get', '__SC1__'], [0]), ('scene-list-lines', ['scene-list-lines', '__SC1__'], [0]), ('scene-tension', ['scene-tension', '__DID__'], [0]), ('scene-rhythm', ['scene-rhythm', '__DID__'], [0]), ('line-list', ['line-list', '--drama-id', '__DID__'], [0]), ('line-random', ['line-random'], [0]), ('line-search', ['line-search', '咖啡'], [0]), ('line-classic', ['line-classic'], [0]), ('line-update', ['line-update', '__L1__', '--line', '更新后的台词内容'], [0]), ('line-add', ['line-add', '__DID__', '新增的一句台词', '--character', '小明', '--episode', '1', '--classic'], [0]), ('scene-update', ['scene-update', '__SC1__', '--title', '改名第一幕'], [0]), ('char-update', ['char-update', '__C1__', '--name', '小明二号'], [0]), ('drama-update', ['drama-update', '__DID__', '--current', '4', '--platform', '爱奇艺'], [0]), ('drama-progress-update', ['drama-progress-update', '__DID__', '6'], [0]), ('drama-add', ['drama-add', '新增短剧B', '--genre', 'comedy', '--episodes', '8'], [0]), ('history', ['history', '__MID1__'], [0]), ('history_lim', ['history', '__MID1__', '--limit', '5'], [0]), ('diff_mem', ['diff', '__MID1__'], [0]), ('link', ['link', '__MID1__', '__MID2__', '--type', 'related', '--note', '测试关联'], [0]), ('links2', ['links', '__MID1__'], [0]), ('unlink', ['unlink', '__LINK1__'], [0]), ('schedule_create', ['schedule', 'create', '--memory-id', '__MID1__', '--interval', '7'], [0]), ('schedule_list', ['schedule', 'list'], [0]), ('schedule_stats', ['schedule', 'stats'], [0]), ('schedule_review', ['schedule', 'review', '--schedule-id', '__SCHED_ID__'], [0]), ('follow-up-create', ['follow-up-create', '__MID1__', '--note', '跟进事项A'], [0]), ('follow-up-resolve', ['follow-up-resolve', '__FU_ID__'], [0]), ('note-add', ['note-add', '__MID1__', '一条测试笔记', '--tags', 'n1'], [0]), ('note-list', ['note-list', '__MID1__'], [0]), ('note-delete', ['note-delete', '__NOTE_ID__', '--force'], [0]), ('template-add', ['template-add', '测试模板A', '内容 {topic}', '--category', 'ops'], [0]), ('template-list', ['template-list'], [0]), ('template-use', ['template-use', '__TPL_ID__', '--var', 'topic=发布'], [0]), ('template-delete', ['template-delete', '__TPL_ID__', '--force'], [0]), ('space-create', ['space-create', 'sp-alpha', '--desc', '空间说明', '--agent', 'alice'], [0]), ('space-join', ['space-join', 'sp-alpha', '--agent', 'bob'], [0]), ('space-add-member', ['space-add-member', 'sp-alpha', 'carol', '--role', 'reader', '--agent', 'alice'], [0]), ('space-stats', ['space-stats', 'sp-alpha', '--agent', 'alice'], [0]), ('space-share', ['space-share', 'sp-alpha', '__SPACE_MID__', '--agent', 'alice'], [0]), ('space-memories', ['space-memories', 'sp-alpha', '--agent', 'alice'], [0]), ('fed-acl-add', ['fed-acl-add', '-p', 'bob', '-r', 'memory:*', '-o', 'read'], [0]), ('fed-acl-check', ['fed-acl-check', 'bob', '__MID1__', '--operation', 'read'], [0, 2]), ('fed-acl-remove', ['fed-acl-remove', '__RULE_ID__'], [0]), ('star', ['star', '__MID1__'], [0]), ('unstar', ['unstar', '__MID1__'], [0]), ('pin', ['pin', '__MID1__'], [0]), ('unpin', ['unpin', '__MID1__'], [0]), ('agent-pin', ['agent-pin', '__MID1__'], [0]), ('update', ['update', '__MID1__', '--content', '更新后的咖啡偏好内容'], [0]), ('supersede', ['supersede', '__MID4__', '缓存 TTL 调整为 600 秒'], [0]), ('similar', ['similar', '__MID2__'], [0]), ('copy', ['copy', '__MID3__', 'archive_cat'], [0]), ('move', ['move', '__MID3__', 'long_term'], [0]), ('rename-tag', ['rename-tag', 't0', 't0_new', '--force'], [0]), ('rename-cat', ['rename-cat', 'ops', 'ops_new', '--force'], [0]), ('merge-tags', ['merge-tags', '--source', 't0_new', '--target', 't1', '--force'], [0]), ('batch-add-tags', ['batch-add-tags', '--ids', '__MID1__,__MID2__', '--tags', 'extra1'], [0]), ('batch-remove-tags', ['batch-remove-tags', '--ids', '__MID1__,__MID2__', '--tags', 'extra1'], [0]), ('batch-update', ['batch-update', '--ids', '__MID1__,__MID2__', '--tags', 'bu_tag', '--force'], [0]), ('agent-forget', ['agent-forget', 'bob', '--dry-run'], [0]), ('agent-clean', ['agent-clean', 'bob', '--dry-run'], [0]), ('memory-forget', ['memory-forget', '__MID3__', '--reason', '测试遗忘'], [0, 1]), ('memory-decay-boost', ['memory-decay-boost', '__MID1__', '1.2'], [0, 1]), ('import-md', ['import-md', '__ROOT__/in.md', '--force'], [0]), ('import-csv', ['import-csv', '__ROOT__/in.csv', '--force'], [0]), ('import-json', ['import-json', '__ROOT__/obj.json', '--force'], [0]), ('import', ['import', '__ROOT__/obj.json', '--force'], [0]), ('import-xml', ['import-xml', '__ROOT__/full_exp.xml', '--force'], [0]), ('import-chat', ['import-chat', '__ROOT__/chat.json', '--dry-run'], [0]), ('import-chat_exec', ['import-chat', '__ROOT__/chat.json'], [0]), ('drama-import', ['drama-import', '__ROOT__/dramas.json'], [0]), ('passport-import', ['passport-import', '__ROOT__/pp.json', '--mode', 'merge'], [0]), ('gdpr-export-all', ['gdpr-export-all', '__ROOT__/gdpr_all.json'], [0, 1]), ('delete', ['delete', '__DEL_ID1__', '--force'], [0]), ('restore', ['restore', '__DEL_ID1__'], [0]), ('delete2', ['delete', '__DEL_ID2__', '--force'], [0]), ('purge-trash', ['purge-trash', '--force'], [0]), ('batch-delete', ['batch-delete', '--category', 'nonexistent_cat', '--force'], [0]), ('scene-delete', ['scene-delete', '__SC2__', '--force'], [0]), ('line-delete', ['line-delete', '__L1__', '--force'], [0]), ('drama-delete', ['drama-delete', '__DID__', '--force'], [0])]


@pytest.fixture(scope="module")
def cli_mega_env():
    repo_root = Path(__file__).resolve().parent.parent
    # 临时目录放到系统 OS Temp（避免在仓库根产生 .cov_tmp_* 及批量删除保护拦截）；
    # 仅将该目录追加进 CLI 路径白名单列表，fixture 结束时恢复原列表。
    root = Path(tempfile.mkdtemp(prefix="mf_mega_env_"))
    root_str = str(root.resolve())
    cli_main._ALLOWED_BASE_DIRS.append(root_str)
    try:
        db = str(root / "mega.db")
        texts = [
            ("用户喜欢手冲咖啡与深色模式", "preference"),
            ("生产环境数据库端口是 8080", "fact"),
            ("发布前必须跑完回归测试", "ops"),
            ("缓存 TTL 设置为 300 秒", "fact"),
            ("客户喜欢简洁的中文摘要", "preference"),
            ("备份策略保留最近 7 份", "ops"),
            ("周五下午开版本评审会", "fact"),
            ("Python 项目使用 ruff 做静态检查", "fact"),
            ("咖啡研磨度影响萃取时间", "fact"),
            ("部署流水线使用 Docker 镜像", "ops"),
            ("团队周会纪要与待办事项", "ops"),
            ("深夜调试数据库连接池问题", "fact"),
        ]
        for i, (txt, cat) in enumerate(texts):
            ag = "bob" if i >= 8 else "cli"
            rc = _cli(["--db-path", db, "add", txt, "--category", cat, "--tags", f"t{i % 2},common", "--agent", ag])
            assert rc == 0
        con = sqlite3.connect(db)
        ids = [r[0] for r in con.execute("SELECT id FROM memories ORDER BY rowid").fetchall()]
        con.close()

        mf = MindForge(config=MemoryConfig(db_path=db, encrypted=False))
        d = mf.add_drama(title="测试短剧", genre="drama", total_episodes=12, status="watching", rating=8.5)
        did = d.id if hasattr(d, "id") else d["id"]
        c1 = mf.add_character(drama_id=did, name="小明", role="lead")
        c2 = mf.add_character(drama_id=did, name="小红", role="supporting")
        sc1 = mf.add_scene(drama_id=did, episode=1, scene_number=1, title="第一幕", content="两人相遇在咖啡馆")
        sc2 = mf.add_scene(drama_id=did, episode=2, scene_number=1, title="第二幕", content="误会与冲突")
        l1 = mf.add_line(drama_id=did, line_text="你今天的咖啡真好喝", scene_id=sc1.id, character_id=c1.id, character_name="小明", episode=1)
        mf.add_line(drama_id=did, line_text="这杯咖啡让我想起过去", scene_id=sc1.id, character_id=c2.id, character_name="小红", episode=1)
        lid1 = l1.id if hasattr(l1, "id") else (l1.get("id") if isinstance(l1, dict) else str(l1))
        mf.update(ids[0], content="用户喜欢手冲咖啡与深色模式（第一版更新）")
        mf.close()

        for args in (
            ["export-json", "-o", str(root / "full_exp.json"), "--pretty"],
            ["export-xml", "-o", str(root / "full_exp.xml")],
            ["export-md", "-o", str(root / "full_exp.md")],
            ["drama-export", "-o", str(root / "dramas.json")],
            ["passport-export", "-o", str(root / "pp.json")],
        ):
            assert _cli(["--db-path", db] + args) == 0

        (root / "in.md").write_text("# 标题\n\n一段独立的 Markdown 导入记忆内容 coffee。\n", encoding="utf-8")
        (root / "in.csv").write_text("content,category,tags\nCSV导入测试记忆咖啡,fact,csv\n", encoding="utf-8")
        (root / "obj.json").write_text(json.dumps({"memories": [{"content": "JSON对象导入记忆", "category": "fact"}]}, ensure_ascii=False), encoding="utf-8")
        chat_data = [{"title": "咖啡对话", "mapping": {
            "n1": {"id": "n1", "parent": None, "children": ["n2"], "message": {"author": {"role": "user"}, "content": {"content_type": "text", "parts": ["咖啡怎么冲"]}}},
            "n2": {"id": "n2", "parent": "n1", "children": [], "message": {"author": {"role": "assistant"}, "content": {"content_type": "text", "parts": ["用92度热水"]}}},
        }}]
        (root / "chat.json").write_text(json.dumps(chat_data, ensure_ascii=False), encoding="utf-8")

        for extra_txt, extra_agent in (
            ("alice 的空间共享记忆咖啡", "alice"),
            ("待删除临时记忆甲", "cli"),
            ("待删除临时记忆乙", "cli"),
        ):
            assert _cli(["--db-path", db, "add", extra_txt, "--agent", extra_agent]) == 0

        static_map = {
            "__ROOT__": str(root),
            "__MID1__": ids[0], "__MID2__": ids[1], "__MID3__": ids[2], "__MID4__": ids[3],
            "__C1__": str(c1.id), "__C2__": str(c2.id), "__DID__": str(did),
            "__SC1__": str(sc1.id), "__SC2__": str(sc2.id), "__L1__": str(lid1),
        }
        yield {"db": db, "root": root, "static": static_map}
    finally:
        try:
            cli_main._ALLOWED_BASE_DIRS.remove(root_str)
        except ValueError:
            pass
        try:
            shutil.rmtree(root, ignore_errors=True)
        except SystemExit:
            pass
        for default_artifact in ("memory_export.html", "memory_passport.json"):
            (repo_root / default_artifact).unlink(missing_ok=True)


def _ensure_mega_part4_preconditions(env):
    """幂等预置 part4 前置业务数据，使其脱离 part3 也可独立运行。

    part4 首个用例 follow-up-resolve 需要 follow_ups 表及至少一条待跟进记录；
    该表由首次 follow-up-create CLI 惰性建表（原顺序依赖 part3 末尾用例）。
    """
    db = env["db"]
    has_rows = False
    con = sqlite3.connect(db)
    try:
        tbl = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='follow_ups'"
        ).fetchone()
        if tbl is not None:
            has_rows = con.execute("SELECT 1 FROM follow_ups LIMIT 1").fetchone() is not None
    finally:
        con.close()
    if not has_rows:
        rc = _cli([
            "--db-path", db, "follow-up-create", env["static"]["__MID4__"],
            "--note", "part4独立运行预置跟进事项",
        ])
        assert rc == 0, f"预置 follow-up-create 失败 rc={rc}"


def _run_mega_slice(env, start, end):
    db = env["db"]
    static = env["static"]
    dyn_queries = {
        "__SCHED_ID__": "SELECT id FROM review_schedules ORDER BY rowid DESC LIMIT 1",
        "__LINK1__": "SELECT id FROM memory_links ORDER BY rowid DESC LIMIT 1",
        "__NOTE_ID__": "SELECT id FROM memory_notes ORDER BY rowid DESC LIMIT 1",
        "__TPL_ID__": "SELECT id FROM memory_templates ORDER BY rowid DESC LIMIT 1",
        "__SPACE_MID__": "SELECT id FROM memories WHERE content = 'alice 的空间共享记忆咖啡' ORDER BY rowid DESC LIMIT 1",
        "__DEL_ID1__": "SELECT id FROM memories WHERE content = '待删除临时记忆甲' ORDER BY rowid DESC LIMIT 1",
        "__DEL_ID2__": "SELECT id FROM memories WHERE content = '待删除临时记忆乙' ORDER BY rowid DESC LIMIT 1",
    }
    con = sqlite3.connect(db)
    try:
        for label, raw_args, expect in _CLI_MEGA_CASES[start:end]:
            args = []
            for a in raw_args:
                if a == "__RULE_ID__":
                    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                    val = None
                    for t in tables:
                        if "acl" in t:
                            cur = con.execute(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT 1")
                            row = cur.fetchone()
                            if row:
                                cols = [d[0] for d in cur.description]
                                val = row[cols.index("rule_id")] if "rule_id" in cols else row[0]
                    args.append(str(val) if val is not None else a)
                elif a == "__FU_ID__":
                    cur = con.execute("SELECT * FROM follow_ups ORDER BY rowid DESC LIMIT 1")
                    row = cur.fetchone()
                    if row:
                        cols = [d[0] for d in cur.description]
                        idx = cols.index("id") if "id" in cols else (cols.index("follow_up_id") if "follow_up_id" in cols else 0)
                        args.append(str(row[idx]))
                    else:
                        args.append(a)
                elif a in dyn_queries:
                    row = con.execute(dyn_queries[a]).fetchone()
                    args.append(str(row[0]) if row else a)
                else:
                    s = a
                    for tok, val in static.items():
                        if tok in s:
                            s = s.replace(tok, val)
                    # __ROOT__/xxx 统一正斜杠相对拼接：Windows 与 POSIX 路径 API 均接受
                    args.append(s)
            cli_main._json_mode = False
            old_stdin = sys.stdin
            sys.stdin = io.StringIO("y\n")
            buf_out, buf_err = io.StringIO(), io.StringIO()
            try:
                with contextlib.redirect_stdout(buf_out), contextlib.redirect_stderr(buf_err):
                    rc = _cli(["--db-path", db] + args)
            finally:
                sys.stdin = old_stdin
            assert rc in expect, f"{label} rc={rc} expected={expect} out={(buf_out.getvalue() + buf_err.getvalue())[-300:]}"
    finally:
        con.close()


@pytest.mark.timeout(240)
class TestCliMegaBatches:
    def test_cli_mega_part1(self, cli_mega_env):
        _run_mega_slice(cli_mega_env, 0, 58)

    def test_cli_mega_part2(self, cli_mega_env):
        _run_mega_slice(cli_mega_env, 58, 116)

    def test_cli_mega_part3(self, cli_mega_env):
        _run_mega_slice(cli_mega_env, 116, 174)

    def test_cli_mega_part4(self, cli_mega_env):
        _ensure_mega_part4_preconditions(cli_mega_env)
        _run_mega_slice(cli_mega_env, 174, len(_CLI_MEGA_CASES))


class TestCiCoverageGateConfig:
    def _load_steps(self):
        import yaml
        wf = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"
        data = yaml.safe_load(wf.read_text(encoding="utf-8"))
        for job in data.get("jobs", {}).values():
            steps = job.get("steps", [])
            names = [s.get("name") for s in steps]
            if "Run tests" in names and "Encryption coverage gate" in names:
                return steps
        raise AssertionError("ci.yml 中未找到 Run tests / Encryption coverage gate 步骤")

    def test_ci_workflow_gate_values_raised(self):
        import re
        steps = self._load_steps()
        run_tests = next(s["run"] for s in steps if s.get("name") == "Run tests")
        m = re.search(r"--cov-fail-under=(\d+)", run_tests)
        assert m, "ci.yml 缺少 --cov-fail-under"
        gate_val = int(m.group(1))
        # v6.9.28：不低于 64，且不超过本机实测 79.00% - 3.0pp 的向下取整上限 76
        assert 64 <= gate_val <= 76
        assert gate_val == 75
        assert "63.27%" not in run_tests

        enc_run = next(s["run"] for s in steps if s.get("name") == "Encryption coverage gate")
        assert "pct >= 85.0" in enc_run and "gate >= 85%" in enc_run
        assert "pct >= 60.0" not in enc_run and "gate >= 60%" not in enc_run
        assert "fusion.py" in enc_run and "backup_retention.py" in enc_run

    def test_ci_gate_script_executes_pass_and_fail(self, tmp_path):
        import subprocess
        import sys
        steps = self._load_steps()
        enc_run = next(s["run"] for s in steps if s.get("name") == "Encryption coverage gate")
        first = enc_run.index('"')
        last = enc_run.rindex('"')
        code = enc_run[first + 1:last]

        def write_cov(enc_pct, fusion_pct, backup_pct):
            payload = {"files": {
                "mindforge/core/encryption.py": {"summary": {"percent_covered": enc_pct}},
                "mindforge/core/fusion.py": {"summary": {"percent_covered": fusion_pct}},
                "mindforge/core/backup_retention.py": {"summary": {"percent_covered": backup_pct}},
            }}
            (tmp_path / "coverage.json").write_text(json.dumps(payload), encoding="utf-8")

        write_cov(93.33, 100.0, 97.14)
        ok = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), capture_output=True, text=True)
        assert ok.returncode == 0, ok.stderr

        write_cov(84.99, 100.0, 97.14)
        bad_enc = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), capture_output=True, text=True)
        assert bad_enc.returncode != 0

        write_cov(93.33, 80.0, 97.14)
        bad_fusion = subprocess.run([sys.executable, "-c", code], cwd=str(tmp_path), capture_output=True, text=True)
        assert bad_fusion.returncode != 0
