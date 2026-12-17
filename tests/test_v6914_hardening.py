"""Regression tests for offline import, evaluation and metadata handling."""
import http.client
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from benchmarks import locomo_core_api_eval, locomo_decomp_eval, locomo_deepseek_eval
from benchmarks.report_xml import read_report
from mindforge.bench.datasets import load_locomo
from mindforge.cli import main as cli
from mindforge.modules.event_bus import EventBus
from scripts import baidu_push, baidu_status


def test_dataset_refusal_and_zero(tmp_path):
    path = tmp_path / "qa.json"
    path.write_text(json.dumps([{"qa": [
        {"category": "5", "question": "a?", "adversarial_answer": "bait"},
        {"category": 2, "question": "b?", "answer": 0}]}]))
    first, second = load_locomo(str(path))
    assert first["category"] == "adversarial"
    assert first["gold_answer"] == "not mentioned in the conversation"
    assert second["gold_answer"] == "0"


@pytest.mark.parametrize("module", [
    locomo_core_api_eval, locomo_decomp_eval, locomo_deepseek_eval])
def test_eval_resume_after_bad_score(module, tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    out = tmp_path / "test.jsonl"
    path.write_text(json.dumps([{"qa": [{"category": 2, "question": "a?", "answer": 0}]}]))
    monkeypatch.setattr("sys.argv", ["eval", "--data", str(path), "--out", str(out)])
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy")
    monkeypatch.setenv("MINDFORGE_EMBEDDING_BACKEND", "fake")
    monkeypatch.setenv("HF_ENDPOINT", "https://example.org")
    monkeypatch.setattr(module, "KEYFILE", path, raising=False)
    with patch("mindforge.core.mindforge.MindForge") as mf, \
            patch.object(module, "llm_call", side_effect=["0", "2/10", "0", "9"]) as call:
        mf.return_value.search.return_value.chunks = []
        with pytest.raises(SystemExit):
            module.main()
        assert not out.exists() or not out.read_text()
        module.main()
        module.main()
        assert call.call_count == 4
        assert json.loads(out.read_text())["judge"] == 9
        assert str(json.loads(out.read_text())["gold"]) == "0"


def test_batch_array_and_invalid_row(tmp_path):
    path = tmp_path / "input.json"
    args = SimpleNamespace(input=str(path))
    with patch.object(cli, "_get_memory") as factory:
        path.write_text('[{"content":"ok"}]')
        assert cli.cmd_batch_add(args) == 0
        factory.return_value.batch_add.assert_called_once_with([{"content": "ok"}])
        factory.return_value.close.assert_called_once()
        path.write_text('[null]')
        assert cli.cmd_batch_add(args) == 1
        factory.assert_called_once()


def test_cli_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_ALLOWED_BASE_DIRS", [tmp_path])
    assert cli._safe_export_path(None, "out.xml", ".xml") == tmp_path / "out.xml"
    target = tmp_path / "data.xml"
    target.touch()
    link = tmp_path / "link.xml"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        cli._safe_import_path(str(link))


def test_private_xml_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_ALLOWED_BASE_DIRS", [tmp_path])
    output = tmp_path / "data.xml"
    entry = MagicMock(content="A & B", category="news", tags=["a&b"], starred=True)
    entry.memory_type = cli.MemoryType.CODE
    with patch.object(cli, "_get_memory") as factory:
        factory.return_value.list.return_value = [entry]
        assert cli.cmd_export_xml(SimpleNamespace(output=str(output))) == 0
        if os.name != "nt":
            assert output.stat().st_mode & 0o077 == 0
        assert cli.cmd_import_xml(SimpleNamespace(input=str(output), force=True)) == 0
        added = factory.return_value.add.call_args.kwargs
        assert added["content"] == "A & B" and added["tags"] == ["a&b"]
        assert added["memory_type"] == cli.MemoryType.CODE and added["starred"]


def test_xml_rejects_dtd(tmp_path):
    path = tmp_path / "input.xml"
    path.write_bytes('<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x><x/>'.encode("utf-16"))
    for reader in (read_report, baidu_push.extract_urls_from_sitemap):
        with pytest.raises(ValueError, match="DTD"):
            reader(path)


def test_sitemap_filters_invalid_entries(tmp_path):
    path = tmp_path / "pages.xml"
    path.write_text("<urlset><loc>https://example.org/#frag</loc><loc>https://example.org/</loc>"
                    "<otherloc>https://example.org/fake</otherloc><loc>file:///tmp/a</loc></urlset>")
    assert baidu_push.extract_urls_from_sitemap(path) == ["https://example.org/"]
    assert baidu_status.fetch("file:///tmp/a")[0] is None


def test_redact_token():
    with patch.object(baidu_push, "_push_urls", return_value=(False, "a+b a b a%20b")):
        assert baidu_push.push_urls("site", "a b", ["url"]) == (False, "*** *** ***")


def test_non_global_addresses_blocked():
    from mindforge.modules.connectors import _resolve_safe_ip
    with patch("socket.getaddrinfo", return_value=[]):
        assert _resolve_safe_ip("example.org") is None
    mixed = [(None, None, None, None, (ip, 0)) for ip in ("93.184.216.34", "127.0.0.1")]
    with patch("socket.getaddrinfo", return_value=mixed):
        assert _resolve_safe_ip("example.org") is None
    assert EventBus._is_blocked_ip("100.64.0.1")
    assert cli._is_private_ip("100.64.0.1")
    with patch("socket.getaddrinfo", return_value=[]), pytest.raises(ValueError):
        cli._validate_url_safe("https://example.org/")


@pytest.mark.parametrize("status", [200, 302, 404])
def test_https_import_uses_verified_host(status):
    args = SimpleNamespace(url="https://example.org:9443/path?q=1",
                           category=None, tags=None, layer="short_term")
    response = MagicMock(status=status)
    response.read.return_value = b"<title>test</title><script>hidden</script>hello"
    with patch.object(cli, "_get_memory") as factory, \
            patch.object(cli, "_validate_url_safe", return_value="93.184.216.34"), \
            patch("socket.create_connection") as connect, \
            patch("ssl.create_default_context") as ctx, \
            patch.object(http.client.HTTPSConnection, "getresponse", return_value=response):
        assert cli.cmd_import_url(args) == (0 if status == 200 else 1)
        assert connect.call_args.args[0] == ("93.184.216.34", 9443)
        assert ctx.return_value.wrap_socket.call_args.kwargs["server_hostname"] == "example.org"
        factory.return_value.close.assert_called_once()
        if status == 200:
            assert factory.return_value.add.call_args.kwargs["content"] == "test hello"
        else:
            factory.return_value.add.assert_not_called()

def test_redirect_uses_new_hosts_validated_address():
    import urllib.request
    from mindforge.modules.connectors import _FixedIPHTTPSHandler, _SafeRedirectHandler
    req = urllib.request.Request("https://first.example/")
    with patch("mindforge.modules.connectors._resolve_safe_ip", return_value="8.8.8.8"):
        new = _SafeRedirectHandler().redirect_request(
            req, None, 302, "Found", {}, "https://second.example/")
    handler = _FixedIPHTTPSHandler("93.184.216.34")
    with patch.object(handler, "do_open") as opened:
        handler.https_open(new)
    connection = opened.call_args.args[0]("second.example")
    assert connection._fixed_ip == "8.8.8.8"
    assert connection.host == "second.example"
