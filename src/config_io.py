"""Atomic preference files shared by the local server and the Windows notification process."""
from contextlib import contextmanager
import errno
import json
import os
import time
from uuid import uuid4


class ConfigError(Exception):
    """Only user-safe recovery instructions leave the local process."""

    def __init__(self, exc, action):
        code = getattr(exc, "winerror", None)
        if exc.errno == errno.ENOSPC or code in (39, 112):
            self.status, hint = 507, "磁盘空间不足，请释放空间后重试"
        elif exc.errno in (errno.EBUSY, errno.EEXIST) or code in (32, 33):
            self.status, hint = 409, "配置正在被占用，请稍后重试"
        elif isinstance(exc, PermissionError) or exc.errno == errno.EROFS:
            self.status, hint = 403, "请检查 out 目录的权限和配置文件的只读属性，再重试"
        else:
            self.status, hint = 503, "请检查 out 目录是否可用后重试"
        super().__init__(f"配置{action}失败。{hint}。")


def read_config(path, *, capture=False):
    """Missing is a new configuration. Damaged and inaccessible are distinct."""
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError:
        return None
    except OSError as exc:
        raise ConfigError(exc, "读取") from exc
    if not isinstance(value, dict):
        return None
    if capture:
        if any(type(value.get(k, 1)) is not int or not 1 <= value.get(k, 1) <= 16384 for k in ("w", "h")):
            return None
        if type(value.get("alpha", 1)) not in (int, float):
            return None
        if any(type(value.get(k, False)) is not bool for k in ("target_only", "stable", "mute_tips")):
            return None
        if any(value.get(k) is not None and type(value[k]) is not int for k in ("x", "y")):
            return None
        if any(not isinstance(value.get(k, ""), str) for k in ("watch_folder", "hotkey")):
            return None
    return value


def write_config(path, value, *, capture=False):
    from dataset import atomic_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        damaged = read_config(path, capture=capture) is None
        if damaged:
            backup = path.with_suffix(".broken-" + uuid4().hex + ".json")
            with atomic_path(backup) as tmp:
                tmp.write_bytes(path.read_bytes())
        with atomic_path(path) as tmp:
            tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        return damaged
    except OSError as exc:
        raise ConfigError(exc, "保存") from exc


@contextmanager
def capture_update(path):
    """Serialize read/merge/replace across the UI and the draggable notification."""
    guard = path.with_suffix(".writing")
    temporary = getattr(os, "O_TEMPORARY", 0)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(20):
            try:
                fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY | temporary, 0o600)
                break
            except FileExistsError:
                if attempt == 19:
                    raise
                time.sleep(0.01)
    except OSError as exc:
        raise ConfigError(exc, "保存") from exc
    try:
        yield
    finally:
        # Windows deletes the guard on close, including unexpected process exit.
        os.close(fd)
        if not temporary:
            guard.unlink(missing_ok=True)
