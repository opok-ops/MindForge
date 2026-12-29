"""7.0.3 PATCH 安全加固契约：敏感导出写入前即 0600、嵌入响应限量读取。"""
import io
import json
import os
import sys
import urllib.request
import zipfile

import pytest

from mindforge.core.embedding import OllamaBackend, OpenAIBackend, _require_http_url
from mindforge.core.paths import open_private_text_file, write_private_text

_POSIX = sys.platform != "win32" and hasattr(os, "fchmod")


def _mode(path) -> int:
    return os.stat(str(path)).st_mode & 0o777


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_private_helpers_tighten_existing_0644_before_write(tmp_path):
    p = tmp_path / "out.txt"
    p.write_text("old", encoding="utf-8")
    os.chmod(p, 0o644)
    with open_private_text_file(p) as f:
        assert _mode(p) == 0o600, "写入内容之前文件权限就必须已是 0600"
        f.write("new secret")
    assert _mode(p) == 0o600
    assert p.read_text(encoding="utf-8") == "new secret"

    q = tmp_path / "out2.txt"
    write_private_text(q, "abc")
    assert _mode(q) == 0o600


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_export_json_and_csv_mode_during_write(tmp_path, monkeypatch):
    from mindforge import MindForge
    mf = MindForge(db_path=str(tmp_path / "m.db"), encrypted=False)
    try:
        mf.add("private preference", category="pref")
        out = tmp_path / "exp.json"
        real_dump = json.dump
        seen = []

        def spy_dump(obj, fp, *a, **kw):
            if hasattr(fp, "fileno"):
                seen.append((os.fstat(fp.fileno()).st_mode & 0o777) == 0o600)
            return real_dump(obj, fp, *a, **kw)

        monkeypatch.setattr(json, "dump", spy_dump)
        assert mf.export_json(str(out)) >= 1
        assert seen and all(seen)
        monkeypatch.setattr(json, "dump", real_dump)
        csv_out = tmp_path / "exp.csv"
        mf.export_csv(str(csv_out))
        assert _mode(csv_out) == 0o600
    finally:
        mf.close()


@pytest.mark.skipif(not _POSIX, reason="POSIX 权限位语义")
def test_backup_zip_is_owner_only(tmp_path):
    from mindforge import MindForge
    mf = MindForge(db_path=str(tmp_path / "m.db"), encrypted=False)
    try:
        mf.add("backup me")
        dest = tmp_path / "bk.zip"
        info = mf.backup(str(dest), include_key=False)
        assert _mode(info["path"]) == 0o600
        with zipfile.ZipFile(info["path"]) as zf:
            assert "memory.db" in zf.namelist()
    finally:
        mf.close()


class _FakeResp:
    def __init__(self, body: bytes, max_chunk: int = 65536):
        self.buf = io.BytesIO(body)
        self.max_chunk = max_chunk
        self.sizes = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        self.sizes.append(size)
        if size is None or size <= 0:
            raise AssertionError("unbounded resp.read() is forbidden")
        return self.buf.read(min(size, self.max_chunk))


def test_openai_and_ollama_embedding_reads_are_bounded(monkeypatch):
    payloads = {
        "openai": json.dumps({"data": [{"embedding": [0.1, 0.2]}]}).encode(),
        "ollama": json.dumps({"embedding": [0.3, 0.4]}).encode(),
    }
    current = {}

    def fake_urlopen(req, timeout=None):
        r = _FakeResp(current["body"])
        current["resp"] = r
        return r

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    oa = OpenAIBackend.__new__(OpenAIBackend)
    oa._api_base = "http://127.0.0.1:1/v1"
    oa._api_key = "sk-test"
    oa._model_name = "m"
    current["body"] = payloads["openai"]
    assert oa._call_api(["hello"]) == [[0.1, 0.2]]
    assert current["resp"].sizes and all(s > 0 for s in current["resp"].sizes)

    ol = OllamaBackend.__new__(OllamaBackend)
    ol._host = "http://127.0.0.1:1"
    ol._model_name = "nomic"
    current["body"] = payloads["ollama"]
    assert ol._call_api("hello") == [0.3, 0.4]
    assert current["resp"].sizes and all(s > 0 for s in current["resp"].sizes)


def test_embedding_oversized_response_aborts_cleanly(monkeypatch):
    big = b"x" * (17 * 1024 * 1024)

    def fake_urlopen(req, timeout=None):
        return _FakeResp(big)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    oa = OpenAIBackend.__new__(OpenAIBackend)
    oa._api_base = "http://127.0.0.1:1/v1"
    oa._api_key = "sk-test"
    oa._model_name = "m"
    assert oa._call_api(["hello"]) is None


def test_embedding_url_rejects_userinfo_and_non_http():
    with pytest.raises(ValueError):
        _require_http_url("http://user:pw@127.0.0.1:11434/v1")
    with pytest.raises(ValueError):
        _require_http_url("file:///etc/passwd")
    assert _require_http_url("http://127.0.0.1:11434/v1") == "http://127.0.0.1:11434/v1"
