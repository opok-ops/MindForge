"""Advisory cross-process file locks for key rotation."""

from contextlib import contextmanager
import logging
import os
from pathlib import Path
import time

logger = logging.getLogger(__name__)


@contextmanager
def exclusive_file_lock(path: Path, timeout: float = 60.0):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt

            def acquire():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

            def release():
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            def release():
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for lock: {path}") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            # v6.9.27 (Y4)：释放阶段只捕获 OSError 并记日志，绝不掩盖临界区
            # 抛出的原始异常（如 rekey 中途失败的 SecurityError）。
            try:
                release()
            except OSError as exc:
                logger.warning("file lock release failed (%s): %s", path, exc)
