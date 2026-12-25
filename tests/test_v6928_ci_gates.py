"""Unit tests for v6.9.28 release CI gate and Docker smoke scripts (no real docker/gh/sleep)."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, rel_path: str):
    path = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gate = _load_module("release_gate_v6928_test", "scripts/release_gate.py")
smoke = _load_module("docker_smoke_v6928_test", "scripts/docker_smoke.py")


def _run(conclusion=None, status="completed", run_id=1):
    return {
        "conclusion": conclusion,
        "status": status,
        "databaseId": run_id,
        "headBranch": "master",
        "event": "push",
    }


# ---------------------------------------------------------------- release_gate: decide_gate


class TestDecideGate:
    def test_only_in_progress_waits_then_success_passes(self):
        action, _ = gate.decide_gate([_run(None, "in_progress")], now=10.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert action == "wait"
        action, reason = gate.decide_gate([_run("success")], now=40.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert (action, reason) == ("pass", "success")

    def test_master_success_with_tag_in_progress_passes_immediately(self):
        runs = [_run(None, "in_progress", 2), _run("success", "completed", 1)]
        action, reason = gate.decide_gate(runs, 1.0, 0.0, 2700, 120, False)
        assert (action, reason) == ("pass", "success")

    def test_cancelled_and_skipped_not_treated_as_success(self):
        runs = [_run("cancelled"), _run("skipped")]
        action, _ = gate.decide_gate(runs, 1.0, 0.0, 2700, 120, False)
        assert action == "fail"
        action, _ = gate.decide_gate(runs + [_run(None, "queued")], 1.0, 0.0, 2700, 120, False)
        assert action == "wait"

    def test_failure_with_new_run_in_progress_keeps_waiting(self):
        runs = [_run("failure", "completed", 1), _run(None, "in_progress", 2)]
        action, _ = gate.decide_gate(runs, now=20.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert action == "wait"
        # 后续仍只剩 failure 完成且无运行中 → fail
        action, reason = gate.decide_gate([_run("failure", "completed", 1)], now=50.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert action == "fail" and reason == "failure"
        # 后续 success → pass
        action, _ = gate.decide_gate([_run("failure", "completed", 1), _run("success", "completed", 2)], now=80.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert action == "pass"

    def test_all_failure_fails_even_with_force_and_latest_conclusion(self):
        runs = [_run("failure", "completed", 10), _run("timed_out", "completed", 11)]
        action, reason = gate.decide_gate(runs, 5.0, 0.0, 2700, 120, True)
        assert action == "fail"
        assert reason == "timed_out"  # databaseId 最大（最新）的结论

    def test_empty_list_grace_and_timeout_and_force(self):
        assert gate.decide_gate([], now=119.0, start=0.0, timeout=2700, empty_grace=120, force=False)[0] == "wait"
        action, reason = gate.decide_gate([], now=120.0, start=0.0, timeout=2700, empty_grace=120, force=False)
        assert action == "fail" and "timeout" in reason
        action, reason = gate.decide_gate([], now=121.0, start=0.0, timeout=2700, empty_grace=120, force=True)
        assert action == "pass" and "force" in reason

    def test_in_progress_timeout_and_force(self):
        runs = [_run(None, "queued")]
        assert gate.decide_gate(runs, now=2700.0, start=0.0, timeout=2700, empty_grace=120, force=False)[0] == "fail"
        assert gate.decide_gate(runs, now=2700.0, start=0.0, timeout=2700, empty_grace=120, force=True)[0] == "pass"


# ---------------------------------------------------------------- release_gate: run_gate / fetch_runs


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 0.01)


def test_run_gate_waits_and_prints_success(capsys):
    clock = FakeClock()
    calls = [
        [_run(None, "in_progress")],
        [_run(None, "in_progress"), _run("failure", "completed")],
        [_run("success", "completed")],
    ]
    seen = []

    def fake_fetch(sha, workflow):
        seen.append((sha, workflow))
        return calls.pop(0)

    rc = gate.run_gate(
        "abc123", timeout_seconds=2700, poll_interval_seconds=30, empty_grace_seconds=120,
        fetch_fn=fake_fetch, sleep_fn=clock.sleep, clock=clock,
    )
    assert rc == 0
    assert len(seen) == 3 and seen[0] == ("abc123", "ci.yml")
    assert "CI conclusion for abc123 = success" in capsys.readouterr().out


def test_run_gate_empty_grace_then_fail_without_real_sleep(capsys):
    clock = FakeClock()
    rc = gate.run_gate(
        "deadbeef", timeout_seconds=2700, poll_interval_seconds=30, empty_grace_seconds=60,
        fetch_fn=lambda sha, wf: [],
        sleep_fn=clock.sleep, clock=clock,
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "CI conclusion for deadbeef = timeout" in out


def test_run_gate_force_passes_empty_after_grace_but_not_red_ci(capsys):
    clock = FakeClock()
    rc = gate.run_gate(
        "deadbeef", timeout_seconds=2700, poll_interval_seconds=10, empty_grace_seconds=20,
        force=True, fetch_fn=lambda sha, wf: [],
        sleep_fn=clock.sleep, clock=clock,
    )
    assert rc == 0 and "::warning::" in capsys.readouterr().out

    rc_red = gate.run_gate(
        "deadbeef", timeout_seconds=2700, poll_interval_seconds=10,
        force=True, fetch_fn=lambda sha, wf: [_run("failure", "completed")],
        sleep_fn=clock.sleep, clock=clock,
    )
    assert rc_red == 1


def test_run_gate_fetch_errors_retry_then_fail_and_recover(capsys):
    clock = FakeClock()

    def flaky_fetch(sha, workflow):
        if clock.t < 1065.0:
            raise RuntimeError("gh api transient 502")
        return [_run("success")]

    rc = gate.run_gate(
        "abc", poll_interval_seconds=30, max_fetch_errors=5,
        fetch_fn=flaky_fetch, sleep_fn=clock.sleep, clock=clock,
    )
    assert rc == 0

    def always_fail(sha, workflow):
        raise RuntimeError("gh broken")

    rc_fail = gate.run_gate(
        "abc", poll_interval_seconds=10, max_fetch_errors=3,
        fetch_fn=always_fail, sleep_fn=clock.sleep, clock=clock,
    )
    assert rc_fail == 1
    assert "无法查询同 SHA 的 CI run" in capsys.readouterr().err


def test_fetch_runs_invokes_gh_with_expected_args(monkeypatch):
    captured = {}

    class FakeProc:
        returncode = 0
        stdout = json.dumps([_run("success")])
        stderr = ""

    def fake_subprocess_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(gate.subprocess, "run", fake_subprocess_run)
    monkeypatch.setenv("GH_TOKEN", "tok123")
    runs = gate.fetch_runs("cafebabe", "ci.yml")
    assert len(runs) == 1 and runs[0]["conclusion"] == "success"
    assert captured["cmd"] == [
        "gh", "run", "list", "--workflow=ci.yml", "--commit", "cafebabe",
        "--limit", "50", "--json", "conclusion,status,databaseId,headBranch,event",
    ]
    assert captured["kwargs"]["check"] is False

    class BadProc:
        returncode = 4
        stdout = ""
        stderr = "auth required"

    monkeypatch.setattr(gate.subprocess, "run", lambda *a, **k: BadProc())
    with pytest.raises(RuntimeError):
        gate.fetch_runs("cafebabe")


def test_main_parses_force_and_env(monkeypatch):
    seen = {}

    def fake_run_gate(**kwargs):
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(gate, "run_gate", fake_run_gate)
    monkeypatch.delenv("FORCE_CI_GATE", raising=False)
    assert gate.main(["--sha", "s1", "--force"]) == 0
    assert seen["force"] is True and seen["sha"] == "s1"
    assert gate.main(["--sha", "s2"]) == 0
    assert seen["force"] is False
    monkeypatch.setenv("FORCE_CI_GATE", "true")
    assert gate.main(["--sha", "s3"]) == 0
    assert seen["force"] is True


# ---------------------------------------------------------------- docker_smoke fakes


def _cl_frame(obj):
    body = json.dumps(obj).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _default_inspect(user="mindforge"):
    return json.dumps([{
        "Config": {
            "User": user,
            "Healthcheck": {"Test": ["CMD", "python", "-c", "exit(0)"]},
        },
    }])


def _default_stdio_out(tool_count=90):
    return (
        _cl_frame({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}})
        + _cl_frame({"jsonrpc": "2.0", "id": 2, "result": {"tools": [{"name": f"t{i}"} for i in range(tool_count)]}})
    )


class FakeDockerRunner:
    def __init__(self, inspect_out=None, inspect_rc=0, probe_overrides=None, stdio_result=None, stdio_exc=None):
        self.inspect_out = inspect_out if inspect_out is not None else _default_inspect()
        self.inspect_rc = inspect_rc
        self.probe_overrides = probe_overrides or {}
        self.stdio_result = stdio_result if stdio_result is not None else (0, _default_stdio_out(), b"", False)
        self.stdio_exc = stdio_exc
        self.run_calls = []
        self.stdio_calls = []

    def run(self, args, timeout=60.0):
        self.run_calls.append(list(args))
        if args[:2] == ["image", "inspect"]:
            return self.inspect_rc, self.inspect_out, "inspect err" if self.inspect_rc else ""
        if args[:1] == ["run"] and "--entrypoint" in args:
            ep = args[args.index("--entrypoint") + 1]
            if ep == "MindForge-mcp":
                return self.probe_overrides.get("help", (0, "usage: MindForge-mcp", ""))
            if "-v" in args:
                return self.probe_overrides.get("volume", (0, "DOCKER_NONROOT_OK\n", ""))
            return self.probe_overrides.get("default", (0, "DOCKER_NONROOT_OK\n", ""))
        if args[:3] == ["volume", "rm", "-f"] or args[:2] == ["rm", "-f"]:
            return 0, "", ""
        return 0, "", ""

    def run_stdio(self, args, payload, timeout=60.0):
        self.stdio_calls.append((list(args), payload))
        if self.stdio_exc is not None:
            raise self.stdio_exc
        return self.stdio_result


class TestDockerSmoke:
    def test_full_success_and_cleanup(self):
        runner = FakeDockerRunner()
        smoke.run_smoke("mindforge:ci", runner=runner)
        cmds = runner.run_calls
        # 默认无挂载与 named volume 两次非 root 探针，都覆盖了 --entrypoint python
        probes = [c for c in cmds if c[:1] == ["run"] and "python" in c]
        assert len(probes) == 2
        assert all(c[c.index("--entrypoint") + 1] == "python" for c in probes)
        vol_cmds = [c for c in cmds if "-v" in c]
        assert len(vol_cmds) == 1 and vol_cmds[0][vol_cmds[0].index("-v") + 1].endswith(":/data")
        vol_name = vol_cmds[0][vol_cmds[0].index("-v") + 1].split(":")[0]
        assert ["volume", "rm", "-f", vol_name] in cmds
        # MCP stdio 以镜像默认入口（不带 --entrypoint）运行，且按容器名清理
        assert len(runner.stdio_calls) == 1
        stdio_args = runner.stdio_calls[0][0]
        assert "--entrypoint" not in stdio_args and "--name" in stdio_args
        cname = stdio_args[stdio_args.index("--name") + 1]
        assert ["rm", "-f", cname] in cmds
        # 发送的三帧确实是 Content-Length 帧协议（与 MindForge MCP stdio 一致）
        payload = runner.stdio_calls[0][1]
        assert payload.count(b"Content-Length:") == 3

    def test_metadata_rejects_root_user_and_missing_healthcheck(self):
        for bad_user in ("root", "0", "", "0:0"):
            runner = FakeDockerRunner(inspect_out=_default_inspect(bad_user))
            with pytest.raises(smoke.SmokeError):
                smoke.run_smoke("img", runner=runner)
        no_hc = json.dumps([{"Config": {"User": "mindforge"}}])
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(inspect_out=no_hc))
        none_hc = json.dumps([{"Config": {"User": "mindforge", "Healthcheck": {"Test": ["NONE"]}}}])
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(inspect_out=none_hc))
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(inspect_rc=1))

    def test_probe_nonzero_rc_or_missing_marker_rejected(self):
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(probe_overrides={"default": (1, "", "permission denied")}))
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(probe_overrides={"default": (0, "hello", "")}))

    def test_volume_probe_failure_still_cleans_up_volume(self):
        runner = FakeDockerRunner(probe_overrides={"volume": (1, "", "read-only")})
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=runner)
        rm_vol = [c for c in runner.run_calls if c[:3] == ["volume", "rm", "-f"]]
        assert len(rm_vol) == 1 and rm_vol[0][3].startswith("mf-smoke-")

    def test_help_failure_rejected(self):
        runner = FakeDockerRunner(probe_overrides={"help": (2, "", "bad flag")})
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=runner)

    def test_wrong_tool_count_jsonrpc_error_and_missing_init_clean_container(self):
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(stdio_result=(0, _default_stdio_out(89), b"", False)))
        err_out = _cl_frame({"jsonrpc": "2.0", "id": 1, "error": {"code": -32600, "message": "bad"}})
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(stdio_result=(1, err_out, b"", False)))
        only_init = _cl_frame({"jsonrpc": "2.0", "id": 1, "result": {"ok": 1}})
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(stdio_result=(0, only_init, b"", False)))

        runner = FakeDockerRunner(stdio_result=(0, _default_stdio_out(89), b"", False))
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=runner)
        stdio_args = runner.stdio_calls[0][0]
        cname = stdio_args[stdio_args.index("--name") + 1]
        assert ["rm", "-f", cname] in runner.run_calls

    def test_stdio_exception_still_runs_container_cleanup(self):
        runner = FakeDockerRunner(stdio_exc=TimeoutError("boom"))
        with pytest.raises(TimeoutError):
            smoke.run_smoke("img", runner=runner)
        assert any(c[:2] == ["rm", "-f"] for c in runner.run_calls)

    def test_total_timeout_guard(self):
        ticks = iter([0.0, 0.0, 1000.0])
        with pytest.raises(smoke.SmokeError):
            smoke.run_smoke("img", runner=FakeDockerRunner(), total_timeout=300.0, clock=lambda: next(ticks))

    def test_main_help_and_error_exit_codes(self, monkeypatch, capsys):
        with pytest.raises(SystemExit) as exc_info:
            smoke.main(["--help"])
        assert exc_info.value.code == 0
        monkeypatch.setattr(smoke, "run_smoke", lambda image, total_timeout=300.0: None)
        assert smoke.main(["myimg"]) == 0

        def boom(image, total_timeout=300.0):
            raise smoke.SmokeError("bad image")

        monkeypatch.setattr(smoke, "run_smoke", boom)
        assert smoke.main([]) == 1
        assert "::error::bad image" in capsys.readouterr().err


def test_parse_mcp_output_supports_ndjson_lines_and_partial_frames():
    line_out = b'\n{"jsonrpc":"2.0","id":1,"result":{"a":1}}\n{"id":2,"result":{"tools":[]}}\n'
    msgs = smoke.parse_mcp_output(line_out)
    assert [m["id"] for m in msgs] == [1, 2]


# ---------------------------------------------------------------- workflow YAML contracts


class TestWorkflowYaml:
    def test_ci_yml_docker_job_contract(self):
        data = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        jobs = data["jobs"]
        docker = jobs["docker"]
        assert docker["name"] == "docker (build & smoke)"
        assert docker["runs-on"] == "ubuntu-latest"
        assert docker["timeout-minutes"] == 20
        assert "needs" not in docker
        steps = docker["steps"]
        assert steps[0]["uses"] == jobs["lint"]["steps"][0]["uses"]
        run_texts = [s.get("run", "") for s in steps]
        assert any("docker build -t mindforge:ci ." in t for t in run_texts)
        assert any("scripts/docker_smoke.py mindforge:ci" in t for t in run_texts)
        # 不动既有 mypy 门禁与 needs 链；覆盖率门禁不低于 v6.9.28 上调后的 75
        import re
        assert jobs["smoke-wheel"]["needs"] == ["test"]
        test_run = "\n".join(s.get("run", "") for s in jobs["test"]["steps"])
        cov_m = re.search(r"--cov-fail-under=(\d+)", test_run)
        assert cov_m is not None and int(cov_m.group(1)) >= 75
        typecheck_run = "\n".join(s.get("run", "") for s in jobs["typecheck"]["steps"])
        assert "mypy==1.14.1" in typecheck_run and "mypy --config-file mypy.ini" in typecheck_run

    def test_release_yml_gate_contract(self):
        data = yaml.safe_load((REPO_ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
        assert data["permissions"]["actions"] == "read"
        # PyYAML 1.1 会把裸键 `on:` 解析为布尔 True
        on_block = data.get("on", data.get(True))
        assert "force_ci_gate" in on_block["workflow_dispatch"]["inputs"]
        consistency = data["jobs"]["consistency"]
        assert consistency["timeout-minutes"] == 60
        gate_steps = [s for s in consistency["steps"] if s.get("name") == "Gate on CI conclusion for same SHA"]
        assert len(gate_steps) == 1
        step = gate_steps[0]
        assert "scripts/release_gate.py" in step["run"]
        assert "--sha" in step["run"] and "--timeout-seconds 2700" in step["run"]
        assert step["env"]["GH_TOKEN"] is not None and "FORCE_CI_GATE" in step["env"]
        assert "gh run list" not in step["run"]
