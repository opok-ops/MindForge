"""Offline reproduction of scoring, session date and credential handling."""
import json
import sys
import urllib.request
from unittest.mock import MagicMock, patch

import pytest

from benchmarks import locomo_ctxwin_eval as ctx, rejudge_v3
from mindforge.bench.judges import LLMJudge, LLM_ERROR, parse_score
from mindforge.core.embedding import OpenAIBackend, HTTPBackend


def test_score_protocol():
    for i in range(1, 11):
        assert parse_score(f" {i}\n") == i
    for raw in ("", "0", "11", "2/10", "-9", "8.5", "7 or 10", "²"):
        assert parse_score(raw) == 0


def test_malformed_judge_is_failure():
    judge = LLMJudge("test")
    with patch.object(judge, "_chat", return_value="2/10") as chat:
        result = judge.score({"question": "how many?", "gold_answer": 0}, "1", [])
    assert "金标准答案：0" in chat.call_args.args[0]
    assert not result["correct"] and result["judge_raw"] == LLM_ERROR


@pytest.mark.parametrize("backend", [OpenAIBackend(api_key="test"),
                                     HTTPBackend("https://example.com", "test")])
def test_redirect_drops_credentials(backend):
    with patch("urllib.request.urlopen") as send:
        send.return_value.__enter__.return_value.read.return_value = b'{"data":[]}'
        backend._call_api(["text"])
    req = send.call_args.args[0]
    assert req.get_header("Authorization") == "Bearer test"
    redirected = urllib.request.HTTPRedirectHandler().redirect_request(
        req, None, 302, "Found", {}, "https://example.org/")
    assert not redirected.has_header("Authorization")


def test_resume_rejects_bad_rows(tmp_path):
    path = tmp_path / "out"
    row = json.dumps(dict(qid="a", judge=9, pred="hello")) + "\n"
    path.write_text(row)
    assert ctx.completed_ids(path) == {"a"}
    for bad in (row * 2, row.rstrip(), row.replace("hello", "__LLM_ERROR__"),
                row.replace("9", "0")):
        path.write_text(bad)
        with pytest.raises(ValueError):
            ctx.completed_ids(path)


def test_rejudge_failed_then_resume(tmp_path, monkeypatch):
    src, dst = tmp_path / "in", tmp_path / "out"
    row = dict(qid="a", cat=2, q="when", gold="2020", pred="2020")
    src.write_text((json.dumps(row) + "\n") * 2)
    monkeypatch.setattr(sys, "argv", ["rejudge", str(src), str(dst)])
    monkeypatch.setattr(rejudge_v3, "KEYFILE", src)
    with patch.object(rejudge_v3, "llm_call", return_value=LLM_ERROR):
        with pytest.raises(SystemExit):
            rejudge_v3.main()
    assert not dst.read_text()
    with patch.object(rejudge_v3, "llm_call", return_value="9") as chat:
        rejudge_v3.main()
        rejudge_v3.main()
        chat.assert_called_once()
    assert json.loads(dst.read_text())["correct"]


@pytest.mark.parametrize("flags,replies", [
    ([], ["0", "10"]),
    (["--verify"], ["0", LLM_ERROR]),
    (["--refuse-retry", "90"], ["not mentioned in the conversation", LLM_ERROR]),
    ([], ["0", "4/10"]),
])
def test_ctxwin_dates_and_failures(tmp_path, monkeypatch, flags, replies):
    src, dst = tmp_path / "data", tmp_path / "out"
    conv = {"session_1": [{"text": "hello"}], "session_2": [{"text": "world"}],
            "session_1_date_time": "9:15 pm on 8 May, 2023",
            "session_2_date_time": "1:56 pm on 9 May, 2023"}
    src.write_text(json.dumps([dict(conversation=conv, qa=[
        dict(question="how many?", category=2, answer=0)])]))
    monkeypatch.setattr(sys, "argv", ["ctx", "--data", str(src), "--out", str(dst),
                                      "--date-table", *flags])
    monkeypatch.setattr(ctx, "KEYFILE", src)
    monkeypatch.setenv("MINDFORGE_EMBEDDING_BACKEND", "fake")
    monkeypatch.setenv("HF_ENDPOINT", "https://example.org")
    mf = MagicMock()
    mf.search.return_value.chunks = []
    with patch("mindforge.core.mindforge.MindForge", return_value=mf), \
            patch.object(ctx, "llm_call", side_effect=replies) as chat:
        if replies[-1] == "10":
            ctx.main()
            assert json.loads(dst.read_text())["gold"] == 0
        else:
            with pytest.raises(SystemExit):
                ctx.main()
            assert not dst.read_text()
    assert mf.search.call_args.kwargs["time_anchor"] == "2023-05-09"
    assert "ctxdate:2023-05-08" in mf.add.call_args_list[0].kwargs["tags"]
    assert "2023-05-09（Tuesday）" in chat.call_args_list[0].args[0][0]["content"]


def test_rest_listener_isolation(monkeypatch):
    from mindforge.api import server
    first, second = object(), object()
    base = server.MindForgeAPIHandler.mindforge
    monkeypatch.setenv("MINDFORGE_TRUST_PROXY", "0")
    with patch.object(server, "BoundedThreadingHTTPServer") as factory:
        server.start_api_server(first, host="127.0.0.1", port=0)
        handler = factory.call_args.args[1]
        monkeypatch.setenv("MINDFORGE_TRUST_PROXY", "1")
        server.start_api_server(second, host="127.0.0.1", port=0)
        other = factory.call_args.args[1]
        factory.side_effect = OSError("address in use")
        with pytest.raises(OSError):
            server.start_api_server(object(), host="127.0.0.1", port=0)
    assert handler.mindforge is first and not handler._trust_proxy
    assert other.mindforge is second and other._trust_proxy
    assert server.MindForgeAPIHandler.mindforge is base
