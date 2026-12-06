#!/usr/bin/env python3
import os
import sys
import errno
import json
import math
import time
import re
import select
import secrets
import shutil
import subprocess
import fcntl
import signal
import ctypes
import grp
import pwd
import socket
import stat
import struct
import tempfile
from datetime import date
from pathlib import Path

# Enforce secure file permissions: owner-only (rwx------ / rw-------)
os.umask(0o077)

STATE_DIR = Path.home() / ".local/state/omarchy/theju-bot.bandwidth"
LEGACY_DIR = Path.home() / ".local/state/omarchy/bandwhich-usage"
STATE_FILE = STATE_DIR / "stats.json"
LOCK_FILE = STATE_DIR / "daemon.lock"
TRUSTED_BANDWHICH_PATHS = (
    "/usr/bin/bandwhich",
    "/usr/local/bin/bandwhich",
    "/bin/bandwhich",
)
MAX_ERR_LOG_BYTES = 65536
MAX_RECOVERY_STATS_BYTES = 1024 * 1024
MAX_MIGRATION_FILE_BYTES = MAX_RECOVERY_STATS_BYTES
MAX_MIGRATION_TOTAL_BYTES = 8 * 1024 * 1024
MAX_MIGRATION_ENTRIES = 1024
MAX_STDOUT_LINE_BYTES = 65536
MAX_TICK_LINES = 10000
MAX_PORT_MAPPINGS = 20000
MAX_PROC_FIELD_LEN = 256
LEGACY_OVERSIZED_WARNING = (
    "Legacy history could not be imported because legacy stats.json exceeds the "
    "1 MiB recovery size limit; existing state and legacy files were preserved."
)

try:
    _LIBC = ctypes.CDLL("libc.so.6")
except Exception:
    _LIBC = None


def _set_pdeathsig():
    """Ensure child processes receive SIGTERM if their parent dies (even on SIGKILL)."""
    if _LIBC is not None:
        try:
            _LIBC.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG = 1
        except Exception:
            pass


def _open_dir_nofollow(path, dir_fd=None):
    """Open an existing directory without following symlinks and verify its identity."""
    st = os.lstat(path, dir_fd=dir_fd)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "Refusing to traverse symlinked directory", os.fspath(path))
    if not stat.S_ISDIR(st.st_mode):
        raise NotADirectoryError(errno.ENOTDIR, "Path is not a directory", os.fspath(path))

    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        st_fd = os.fstat(fd)
        if not stat.S_ISDIR(st_fd.st_mode) or st_fd.st_dev != st.st_dev or st_fd.st_ino != st.st_ino:
            raise OSError(errno.ELOOP, "Directory changed during verification", os.fspath(path))
        return fd
    except Exception:
        os.close(fd)
        raise


def _open_file_nofollow(name: str, dir_fd: int):
    """Open an existing regular file under dir_fd without following symlinks."""
    st = os.lstat(name, dir_fd=dir_fd)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "Refusing to open symlinked file", name)
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "Path is not a regular file", name)

    flags = os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(name, os.O_RDONLY | flags, dir_fd=dir_fd)
    except PermissionError:
        fd = os.open(name, os.O_WRONLY | flags, dir_fd=dir_fd)
    try:
        st_fd = os.fstat(fd)
        if not stat.S_ISREG(st_fd.st_mode) or st_fd.st_dev != st.st_dev or st_fd.st_ino != st.st_ino:
            raise OSError(errno.ELOOP, "File changed during verification", name)
        return fd
    except Exception:
        os.close(fd)
        raise


def enforce_private_permissions(root: Path):
    """Ensure directory tree uses strict owner-only modes (0o700 dirs, 0o600 files)."""
    root_fd = _open_dir_nofollow(Path(root))
    stack = [root_fd]
    visited = set()
    try:
        st_root = os.fstat(root_fd)
        visited.add((st_root.st_dev, st_root.st_ino))
        os.fchmod(root_fd, 0o700)

        while stack:
            cur_fd = stack.pop()
            try:
                with os.scandir(cur_fd) as entries:
                    for entry in entries:
                        if entry.name in ("", ".", "..") or entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            try:
                                sub_fd = _open_dir_nofollow(entry.name, dir_fd=cur_fd)
                            except OSError:
                                continue
                            try:
                                st_sub = os.fstat(sub_fd)
                                key = (st_sub.st_dev, st_sub.st_ino)
                                if key in visited:
                                    os.close(sub_fd)
                                    continue
                                visited.add(key)
                                os.fchmod(sub_fd, 0o700)
                                stack.append(sub_fd)
                            except Exception:
                                os.close(sub_fd)
                                raise
                        elif entry.is_file(follow_symlinks=False):
                            try:
                                file_fd = _open_file_nofollow(entry.name, dir_fd=cur_fd)
                            except OSError:
                                continue
                            try:
                                os.fchmod(file_fd, 0o600)
                            finally:
                                os.close(file_fd)
            finally:
                os.close(cur_fd)
    except Exception:
        while stack:
            try:
                os.close(stack.pop())
            except OSError:
                pass
        raise


def _verify_non_symlink_state_paths(state_path: Path):
    """Fail closed if state_path or its parent directory is a symlink."""
    if state_path.parent.is_symlink():
        raise OSError(errno.ELOOP, "Refusing symlinked state parent directory", os.fspath(state_path.parent))
    if state_path.is_symlink():
        raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))


STATE_WRITER_LOCK = ".stats.lock"


def _open_exclusive_lock(dir_fd: int, lock_name: str, nonblocking: bool = False) -> int:
    """Open and exclusively lock a regular 0o600 lock file under a verified dir_fd."""
    if not lock_name or lock_name in (".", ".."):
        raise OSError(errno.EINVAL, "Invalid lock file name", lock_name)
    try:
        st_existing = os.lstat(lock_name, dir_fd=dir_fd)
        if stat.S_ISLNK(st_existing.st_mode):
            raise OSError(errno.ELOOP, "Refusing symlinked lock file", lock_name)
        if not stat.S_ISREG(st_existing.st_mode):
            raise OSError(errno.EINVAL, "Lock path is not a regular file", lock_name)
    except FileNotFoundError:
        pass

    lock_fd = os.open(
        lock_name,
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=dir_fd,
    )
    try:
        st = os.fstat(lock_fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "Lock path is not a regular file", lock_name)
        os.fchmod(lock_fd, 0o600)
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        fcntl.flock(lock_fd, flags)
        return lock_fd
    except Exception:
        os.close(lock_fd)
        raise


def _open_migrate_lock(parent_fd: int, state_name: str) -> int:
    """Open and exclusively lock .{state_name}.migrate.lock under a verified parent_fd."""
    if not state_name or state_name in (".", ".."):
        raise OSError(errno.EINVAL, "Invalid state directory name", state_name)
    return _open_exclusive_lock(parent_fd, f".{state_name}.migrate.lock")


def _open_state_writer_lock(state_fd: int) -> int:
    """Serialize stats.json reads/writes/recovery under a verified state dir_fd."""
    return _open_exclusive_lock(state_fd, STATE_WRITER_LOCK)


def _try_acquire_daemon_lock_nonblocking(state_fd: int):
    """Acquire daemon.lock without blocking or truncating it; return None if a live daemon holds it."""
    try:
        return _open_exclusive_lock(state_fd, "daemon.lock", nonblocking=True)
    except OSError as e:
        if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
            return None
        raise


def ensure_state_dir_fd(state_dir: Path = STATE_DIR) -> int:
    """Safely create state_dir (0o700) if absent and return a verified O_NOFOLLOW dir_fd."""
    state_path = Path(state_dir)
    _verify_non_symlink_state_paths(state_path)

    parent_path = state_path.parent
    if not os.path.lexists(parent_path):
        os.makedirs(parent_path, mode=0o700, exist_ok=True)
    _verify_non_symlink_state_paths(state_path)

    parent_fd = _open_dir_nofollow(parent_path)
    try:
        try:
            st_child = os.lstat(state_path.name, dir_fd=parent_fd)
            if stat.S_ISLNK(st_child.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
        except FileNotFoundError:
            lock_fd = _open_migrate_lock(parent_fd, state_path.name)
            try:
                try:
                    st_child = os.lstat(state_path.name, dir_fd=parent_fd)
                    if stat.S_ISLNK(st_child.st_mode):
                        raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
                except FileNotFoundError:
                    try:
                        os.mkdir(state_path.name, 0o700, dir_fd=parent_fd)
                    except FileExistsError:
                        pass
            finally:
                os.close(lock_fd)
        dir_fd = _open_dir_nofollow(state_path.name, dir_fd=parent_fd)
        try:
            os.fchmod(dir_fd, 0o700)
            return dir_fd
        except Exception:
            os.close(dir_fd)
            raise
    finally:
        os.close(parent_fd)


MIGRATION_MARKER = ".migrated"


def _open_rel_dir_nofollow(root_fd: int, rel_dirs: tuple[str, ...]) -> int:
    """Open a relative directory path under root_fd with O_NOFOLLOW at every component."""
    cur_fd = os.dup(root_fd)
    try:
        for part in rel_dirs:
            next_fd = _open_dir_nofollow(part, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except Exception:
        os.close(cur_fd)
        raise


def _write_migration_marker(root_fd: int):
    """Create and fsync MIGRATION_MARKER (0o600) in root_fd if absent."""
    try:
        st = os.lstat(MIGRATION_MARKER, dir_fd=root_fd)
        if stat.S_ISLNK(st.st_mode):
            raise OSError(errno.ELOOP, "Refusing symlinked migration marker", MIGRATION_MARKER)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "Migration marker is not a regular file", MIGRATION_MARKER)
        return
    except FileNotFoundError:
        pass

    marker_fd = os.open(
        MIGRATION_MARKER,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=root_fd,
    )
    try:
        os.fchmod(marker_fd, 0o600)
        os.write(marker_fd, b"1\n")
        os.fsync(marker_fd)
    finally:
        os.close(marker_fd)
    os.fsync(root_fd)


def _has_migration_marker(root_fd: int) -> bool:
    """Return True if MIGRATION_MARKER exists as a regular file in root_fd; reject symlinks."""
    try:
        st = os.lstat(MIGRATION_MARKER, dir_fd=root_fd)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "Refusing symlinked migration marker", MIGRATION_MARKER)
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "Migration marker is not a regular file", MIGRATION_MARKER)
    return True


def _copy_stream_bounded(src_f, dst_f, max_bytes: int, target_name: str) -> int:
    """Copy up to max_bytes from src_f to dst_f in fixed chunks, raising EFBIG if exceeded."""
    total = 0
    chunk_size = 65536
    while True:
        chunk = src_f.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise OSError(errno.EFBIG, f"Legacy migration exceeds {max_bytes}-byte copy limit", target_name)
        dst_f.write(chunk)
    return total


def _stage_legacy_tree(
    legacy_path: Path,
    state_path: Path,
    parent_fd: int,
    skip_stats: bool = False,
    max_file_bytes: int = MAX_MIGRATION_FILE_BYTES,
    max_total_bytes: int = MAX_MIGRATION_TOTAL_BYTES,
    max_entries: int = MAX_MIGRATION_ENTRIES,
):
    """Copy legacy_path into a private 0o700 staging dir within hard size/entry bounds and verify entries."""
    src_root_fd = None
    dst_root_fd = None
    staging_path = None
    stack = []
    expected_dirs = []
    expected_files = []
    legacy_has_stats = False
    total_copied_bytes = 0
    seen_entries = 0
    try:
        src_root_fd = _open_dir_nofollow(legacy_path)
        try:
            st_stats = os.lstat("stats.json", dir_fd=src_root_fd)
            if stat.S_ISLNK(st_stats.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked legacy stats.json", os.fspath(legacy_path / "stats.json"))
            if not stat.S_ISREG(st_stats.st_mode):
                raise OSError(errno.EINVAL, "Legacy stats.json is not a regular file", os.fspath(legacy_path / "stats.json"))
            if not skip_stats:
                legacy_has_stats = True
        except FileNotFoundError:
            pass

        staging_str = tempfile.mkdtemp(
            prefix=f".{state_path.name}.migrate.",
            dir=os.fspath(state_path.parent),
        )
        staging_path = Path(staging_str)
        dst_root_fd = _open_dir_nofollow(staging_path.name, dir_fd=parent_fd)
        os.fchmod(dst_root_fd, 0o700)

        st_src_root = os.fstat(src_root_fd)
        visited = {(st_src_root.st_dev, st_src_root.st_ino)}
        stack.append((src_root_fd, dst_root_fd, ()))
        src_root_fd = None
        dst_root_fd = None

        while stack:
            cur_src_fd, cur_dst_fd, rel_parts = stack.pop()
            try:
                with os.scandir(cur_src_fd) as entries:
                    for entry in entries:
                        if entry.name in ("", ".", "..", MIGRATION_MARKER):
                            continue
                        if skip_stats and rel_parts == () and entry.name == "stats.json":
                            continue
                        seen_entries += 1
                        if seen_entries > max_entries:
                            raise OSError(errno.EFBIG, f"Legacy state exceeds {max_entries} entries", os.fspath(legacy_path))
                        if entry.is_symlink():
                            if rel_parts == () and entry.name == "stats.json":
                                raise OSError(errno.ELOOP, "Refusing symlinked legacy stats.json", os.fspath(legacy_path / "stats.json"))
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            sub_src_fd = _open_dir_nofollow(entry.name, dir_fd=cur_src_fd)
                            st_sub = os.fstat(sub_src_fd)
                            key = (st_sub.st_dev, st_sub.st_ino)
                            if key in visited:
                                os.close(sub_src_fd)
                                continue
                            visited.add(key)
                            sub_dst_fd = None
                            try:
                                os.mkdir(entry.name, 0o700, dir_fd=cur_dst_fd)
                                sub_dst_fd = _open_dir_nofollow(entry.name, dir_fd=cur_dst_fd)
                                os.fchmod(sub_dst_fd, 0o700)
                            except Exception:
                                os.close(sub_src_fd)
                                if sub_dst_fd is not None:
                                    os.close(sub_dst_fd)
                                raise
                            sub_rel = rel_parts + (entry.name,)
                            expected_dirs.append(sub_rel)
                            stack.append((sub_src_fd, sub_dst_fd, sub_rel))
                        elif entry.is_file(follow_symlinks=False):
                            src_file_fd = _open_file_nofollow(entry.name, dir_fd=cur_src_fd)
                            st_src_file = os.fstat(src_file_fd)
                            if st_src_file.st_size > max_file_bytes:
                                os.close(src_file_fd)
                                raise OSError(errno.EFBIG, f"Legacy file exceeds {max_file_bytes}-byte limit", entry.name)
                            if total_copied_bytes + st_src_file.st_size > max_total_bytes:
                                os.close(src_file_fd)
                                raise OSError(errno.EFBIG, f"Legacy state exceeds {max_total_bytes}-byte total limit", entry.name)
                            dst_file_fd = None
                            try:
                                dst_file_fd = os.open(
                                    entry.name,
                                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                    0o600,
                                    dir_fd=cur_dst_fd,
                                )
                                os.fchmod(dst_file_fd, 0o600)
                            except Exception:
                                os.close(src_file_fd)
                                if dst_file_fd is not None:
                                    os.close(dst_file_fd)
                                raise
                            remaining_allowed = min(max_file_bytes, max_total_bytes - total_copied_bytes)
                            with os.fdopen(src_file_fd, "rb") as src_f, os.fdopen(dst_file_fd, "wb") as dst_f:
                                copied_bytes = _copy_stream_bounded(src_f, dst_f, remaining_allowed, entry.name)
                                dst_f.flush()
                                os.fsync(dst_f.fileno())
                            total_copied_bytes += copied_bytes
                            expected_files.append((rel_parts + (entry.name,), copied_bytes))
                os.fsync(cur_dst_fd)
            finally:
                os.close(cur_src_fd)
                os.close(cur_dst_fd)

        enforce_private_permissions(staging_path)
        _verify_staged_tree(staging_path, parent_fd, expected_dirs, expected_files, legacy_has_stats)
        result = (staging_path, expected_dirs, expected_files)
        staging_path = None
        return result
    finally:
        for fd in (src_root_fd, dst_root_fd):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        while stack:
            s_fd, d_fd, _ = stack.pop()
            for fd in (s_fd, d_fd):
                try:
                    os.close(fd)
                except OSError:
                    pass
        if staging_path is not None and os.path.lexists(staging_path):
            shutil.rmtree(staging_path, ignore_errors=True)


def _verify_staged_tree(
    staging_path: Path,
    parent_fd: int,
    expected_dirs: list,
    expected_files: list,
    legacy_has_stats: bool,
):
    """Verify every expected legacy entry was staged cleanly with 0o700/0o600 before publication."""
    staging_fd = _open_dir_nofollow(staging_path.name, dir_fd=parent_fd)
    try:
        for rel_dir in expected_dirs:
            dfd = _open_rel_dir_nofollow(staging_fd, rel_dir)
            try:
                if stat.S_IMODE(os.fstat(dfd).st_mode) != 0o700:
                    raise OSError(errno.EACCES, "Staged directory has wrong permissions", "/".join(rel_dir))
            finally:
                os.close(dfd)

        staged_stats_seen = False
        for rel_parts, expected_size in expected_files:
            pfd = _open_rel_dir_nofollow(staging_fd, rel_parts[:-1])
            try:
                ffd = _open_file_nofollow(rel_parts[-1], dir_fd=pfd)
                try:
                    st = os.fstat(ffd)
                    if not stat.S_ISREG(st.st_mode) or st.st_size != expected_size:
                        raise OSError(errno.EIO, "Incomplete staged migration file", "/".join(rel_parts))
                    if stat.S_IMODE(st.st_mode) != 0o600:
                        raise OSError(errno.EACCES, "Staged file has wrong permissions", "/".join(rel_parts))
                finally:
                    os.close(ffd)
            finally:
                os.close(pfd)
            if rel_parts == ("stats.json",):
                staged_stats_seen = True

        if legacy_has_stats and not staged_stats_seen:
            raise OSError(errno.ENOENT, "Expected stats.json missing from staged migration", os.fspath(staging_path))
    finally:
        os.close(staging_fd)


def _read_file_bytes_nofollow(name: str, dir_fd: int, max_bytes: int = MAX_RECOVERY_STATS_BYTES) -> bytes:
    """Read up to max_bytes of a regular file inside dir_fd without following symlinks."""
    st = os.lstat(name, dir_fd=dir_fd)
    if stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "Refusing to open symlinked file", name)
    if not stat.S_ISREG(st.st_mode):
        raise OSError(errno.EINVAL, "Path is not a regular file", name)
    if st.st_size > max_bytes:
        raise OSError(errno.EFBIG, f"File exceeds {max_bytes}-byte recovery limit", name)

    ffd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
    try:
        st_fd = os.fstat(ffd)
        if not stat.S_ISREG(st_fd.st_mode) or st_fd.st_dev != st.st_dev or st_fd.st_ino != st.st_ino:
            raise OSError(errno.ELOOP, "File changed during verification", name)
        if st_fd.st_size > max_bytes:
            raise OSError(errno.EFBIG, f"File exceeds {max_bytes}-byte recovery limit", name)
        with os.fdopen(ffd, "rb") as f:
            ffd = -1
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise OSError(errno.EFBIG, f"File exceeds {max_bytes}-byte recovery limit", name)
        return data
    finally:
        if ffd >= 0:
            try:
                os.close(ffd)
            except OSError:
                pass


def _extract_legacy_history_entries(src_data: dict) -> dict:
    """Extract valid {YYYY-MM-DD: {down, up, total}} records (plus non-zero legacy active day)."""
    entries = {}
    raw_hist = src_data.get("history")
    if isinstance(raw_hist, dict):
        for day_key, rec in raw_hist.items():
            if not isinstance(rec, dict):
                continue
            try:
                _validate_iso_date(day_key, "history key")
                d_val = _coerce_nonneg_int(rec.get("down", 0), "down")
                u_val = _coerce_nonneg_int(rec.get("up", 0), "up")
                t_val = _coerce_nonneg_int(rec.get("total", d_val + u_val), "total")
            except ValueError:
                continue
            entries[day_key] = {"down": d_val, "up": u_val, "total": t_val}

    legacy_date = src_data.get("date")
    if isinstance(legacy_date, str):
        try:
            _validate_iso_date(legacy_date, "date")
            d_val = _coerce_nonneg_int(src_data.get("today_down", 0), "today_down")
            u_val = _coerce_nonneg_int(src_data.get("today_up", 0), "today_up")
            if (d_val > 0 or u_val > 0) and legacy_date not in entries:
                entries[legacy_date] = {"down": d_val, "up": u_val, "total": d_val + u_val}
        except ValueError:
            pass
    return entries


def _is_valid_active_state_dict(dst_data) -> bool:
    """Return True when parsed dst_data is a valid active state dictionary (including zero-usage snapshots)."""
    if not isinstance(dst_data, dict):
        return False
    try:
        sanitize_state(dict(dst_data), require_date=True)
        return True
    except ValueError:
        return "today" in dst_data and len(dst_data) > 0


def _has_usable_active_state(state_fd: int, max_bytes: int = MAX_RECOVERY_STATS_BYTES) -> bool:
    """Return True if stats.json inside state_fd is bounded and a valid active snapshot."""
    try:
        raw_dst = _read_file_bytes_nofollow("stats.json", state_fd, max_bytes=max_bytes)
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.EFBIG):
            return False
        raise
    try:
        parsed = json.loads(raw_dst.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return False
    return _is_valid_active_state_dict(parsed)


def _is_legacy_stats_oversized(legacy_path: Path, max_bytes: int = MAX_RECOVERY_STATS_BYTES) -> bool:
    """Return True if legacy_path/stats.json is a regular file larger than max_bytes."""
    leg_fd = _open_dir_nofollow(legacy_path)
    try:
        try:
            st_stats = os.lstat("stats.json", dir_fd=leg_fd)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(st_stats.st_mode):
            raise OSError(errno.ELOOP, "Refusing symlinked legacy stats.json", os.fspath(legacy_path / "stats.json"))
        if not stat.S_ISREG(st_stats.st_mode):
            raise OSError(errno.EINVAL, "Legacy stats.json is not a regular file", os.fspath(legacy_path / "stats.json"))
        return st_stats.st_size > max_bytes
    finally:
        os.close(leg_fd)


def _plan_stats_recovery(
    dst_parent_fd: int,
    staged_parent_fd: int,
    max_bytes: int = MAX_RECOVERY_STATS_BYTES,
):
    """Decide stats.json recovery: ('replace', None), ('merge', merged_dict), ('warn', msg), or (None, None)."""
    raw_dst = _read_file_bytes_nofollow("stats.json", dst_parent_fd, max_bytes=max_bytes)

    dst_data = None
    try:
        parsed_dst = json.loads(raw_dst.decode("utf-8"))
        if isinstance(parsed_dst, dict):
            dst_data = parsed_dst
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        pass

    dst_valid_active = _is_valid_active_state_dict(dst_data)

    try:
        raw_src = _read_file_bytes_nofollow("stats.json", staged_parent_fd, max_bytes=max_bytes)
    except OSError as e:
        if e.errno == errno.EFBIG and dst_valid_active:
            return "warn", LEGACY_OVERSIZED_WARNING
        raise

    try:
        src_data = json.loads(raw_src.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, None
    if not isinstance(src_data, dict):
        return None, None

    if dst_data is None:
        return "replace", None

    is_empty_day = (
        "date" in dst_data
        and dst_data.get("today_down", 0) == 0
        and dst_data.get("today_up", 0) == 0
        and not dst_data.get("apps")
        and not dst_data.get("history")
    )
    if is_empty_day:
        has_src_data = (
            src_data.get("today_down", 0) > 0
            or src_data.get("today_up", 0) > 0
            or bool(src_data.get("apps"))
            or bool(src_data.get("history"))
        )
        return ("replace", None) if has_src_data else (None, None)

    legacy_hist = _extract_legacy_history_entries(src_data)
    if not legacy_hist:
        return None, None

    dst_hist = dict(dst_data["history"]) if isinstance(dst_data.get("history"), dict) else {}
    active_date = dst_data.get("date")
    combined_hist = dict(dst_hist)
    for day_key, rec in legacy_hist.items():
        if day_key == active_date or day_key in combined_hist:
            continue
        combined_hist[day_key] = rec

    if len(combined_hist) == len(dst_hist):
        return None, None

    if len(combined_hist) > 30:
        kept_dates = sorted(combined_hist.keys(), reverse=True)[:30]
        combined_hist = {d: combined_hist[d] for d in kept_dates}
        if combined_hist == dst_hist:
            return None, None

    merged_dst = dict(dst_data)
    merged_dst["history"] = combined_hist
    return "merge", merged_dst


def _write_staged_json(dir_fd: int, filename: str, payload_obj: dict) -> int:
    """Write payload_obj as 0o600 JSON into staged dir_fd with fsync; return byte size."""
    raw = json.dumps(payload_obj).encode("utf-8")
    fd = os.open(
        filename,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=dir_fd,
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        return len(raw)
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _try_open_rel_dir_nofollow(root_fd: int, rel_dirs: tuple):
    """Open relative subdirs under root_fd with O_NOFOLLOW; return None if any component is missing."""
    cur_fd = os.dup(root_fd)
    try:
        for part in rel_dirs:
            try:
                next_fd = _open_dir_nofollow(part, dir_fd=cur_fd)
            except FileNotFoundError:
                os.close(cur_fd)
                return None
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except Exception:
        os.close(cur_fd)
        raise


def _recover_existing_state_locked(
    legacy_path: Path,
    state_path: Path,
    parent_fd: int,
    _post_stage_hook=None,
    _held_daemon_lock_fd=None,
):
    """Recover missing legacy state from dedicated staging_path, coordinated with daemon.lock and .stats.lock."""
    if not os.path.lexists(legacy_path) or legacy_path.is_symlink() or not legacy_path.is_dir():
        return None

    state_fd = _open_dir_nofollow(state_path.name, dir_fd=parent_fd)
    staging_path = None
    own_daemon_lock_fd = None
    recovery_warning = None
    try:
        if _has_migration_marker(state_fd):
            return None

        oversized_src_stats = _is_legacy_stats_oversized(legacy_path)
        if _held_daemon_lock_fd is not None:
            st_link = os.lstat("daemon.lock", dir_fd=state_fd)
            if stat.S_ISLNK(st_link.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked daemon.lock", "daemon.lock")
            if not stat.S_ISREG(st_link.st_mode):
                raise OSError(errno.EINVAL, "daemon.lock is not a regular file", "daemon.lock")
            st_held = os.fstat(_held_daemon_lock_fd)
            if (st_held.st_dev, st_held.st_ino) != (st_link.st_dev, st_link.st_ino):
                raise OSError(errno.EINVAL, "Held daemon.lock fd mismatch", "daemon.lock")
        else:
            own_daemon_lock_fd = _try_acquire_daemon_lock_nonblocking(state_fd)
            if own_daemon_lock_fd is None:
                # Defer recovery while an active collector holds daemon.lock, while still reporting oversized legacy stats.
                if oversized_src_stats:
                    wlock_fd = _open_state_writer_lock(state_fd)
                    try:
                        if _has_usable_active_state(state_fd):
                            return LEGACY_OVERSIZED_WARNING
                    finally:
                        os.close(wlock_fd)
                return None

        skip_oversized_stats = False
        if oversized_src_stats:
            wlock_fd = _open_state_writer_lock(state_fd)
            try:
                if _has_usable_active_state(state_fd):
                    skip_oversized_stats = True
                    recovery_warning = LEGACY_OVERSIZED_WARNING
            finally:
                os.close(wlock_fd)

        staging_path, expected_dirs, expected_files = _stage_legacy_tree(
            legacy_path,
            state_path,
            parent_fd,
            skip_stats=skip_oversized_stats,
        )

        if _post_stage_hook is not None:
            _post_stage_hook(staging_path, state_path)

        writer_lock_fd = _open_state_writer_lock(state_fd)
        try:
            staging_fd = _open_dir_nofollow(staging_path.name, dir_fd=parent_fd)
            try:
                planned_ops = []
                for rel_parts, expected_size in expected_files:
                    fname = rel_parts[-1]
                    rel_dir = rel_parts[:-1]
                    dst_pfd = _try_open_rel_dir_nofollow(state_fd, rel_dir)
                    src_pfd = _open_rel_dir_nofollow(staging_fd, rel_dir)
                    try:
                        action = None
                        src_name = fname
                        expected_dst_id = None
                        if dst_pfd is None:
                            action = "link"
                        else:
                            try:
                                st_existing = os.lstat(fname, dir_fd=dst_pfd)
                                if stat.S_ISLNK(st_existing.st_mode):
                                    raise OSError(errno.ELOOP, "Refusing symlink inside state directory", fname)
                                if not stat.S_ISREG(st_existing.st_mode):
                                    raise OSError(errno.EINVAL, "State entry is not a regular file", fname)
                                if rel_parts == ("stats.json",):
                                    plan_kind, plan_payload = _plan_stats_recovery(dst_pfd, src_pfd)
                                    if plan_kind == "replace":
                                        action = "replace"
                                    elif plan_kind == "merge":
                                        src_name = f".stats.json.merged.{os.getpid()}.{secrets.token_hex(6)}"
                                        expected_size = _write_staged_json(src_pfd, src_name, plan_payload)
                                        action = "replace"
                                    elif plan_kind == "warn":
                                        recovery_warning = plan_payload
                                    if action == "replace":
                                        expected_dst_id = (
                                            st_existing.st_dev,
                                            st_existing.st_ino,
                                            st_existing.st_mtime_ns,
                                            st_existing.st_size,
                                        )
                            except FileNotFoundError:
                                action = "link"
                        if action is not None:
                            planned_ops.append((rel_dir, src_name, fname, expected_size, action, expected_dst_id))
                    finally:
                        if dst_pfd is not None:
                            os.close(dst_pfd)
                        os.close(src_pfd)

                for rel_dir in expected_dirs:
                    cur_fd = os.dup(state_fd)
                    try:
                        for part in rel_dir:
                            try:
                                st = os.lstat(part, dir_fd=cur_fd)
                                if stat.S_ISLNK(st.st_mode):
                                    raise OSError(errno.ELOOP, "Refusing symlink inside state directory", part)
                            except FileNotFoundError:
                                os.mkdir(part, 0o700, dir_fd=cur_fd)
                                os.fsync(cur_fd)
                            next_fd = _open_dir_nofollow(part, dir_fd=cur_fd)
                            os.fchmod(next_fd, 0o700)
                            os.close(cur_fd)
                            cur_fd = next_fd
                    finally:
                        os.close(cur_fd)

                for rel_dir, src_name, fname, expected_size, action, expected_dst_id in planned_ops:
                    dst_pfd = _open_rel_dir_nofollow(state_fd, rel_dir)
                    src_pfd = _open_rel_dir_nofollow(staging_fd, rel_dir)
                    try:
                        st_src = os.lstat(src_name, dir_fd=src_pfd)
                        if not stat.S_ISREG(st_src.st_mode) or st_src.st_size != expected_size:
                            raise OSError(errno.EIO, "Staged recovery file incomplete before publish", src_name)
                        if action == "link":
                            try:
                                os.link(src_name, fname, src_dir_fd=src_pfd, dst_dir_fd=dst_pfd)
                            except FileExistsError:
                                # Concurrent external writer created this file just before publish; keep it.
                                continue
                            except OSError as e:
                                if e.errno not in (errno.EXDEV, errno.EPERM, errno.ENOSYS):
                                    raise
                                os.replace(src_name, fname, src_dir_fd=src_pfd, dst_dir_fd=dst_pfd)
                        else:
                            st_cur = os.lstat(fname, dir_fd=dst_pfd)
                            cur_id = (st_cur.st_dev, st_cur.st_ino, st_cur.st_mtime_ns, st_cur.st_size)
                            publish_name = src_name
                            if cur_id != expected_dst_id:
                                fresh_kind, fresh_payload = _plan_stats_recovery(dst_pfd, src_pfd)
                                if fresh_kind is None:
                                    continue
                                if fresh_kind == "warn":
                                    recovery_warning = fresh_payload
                                    continue
                                if fresh_kind == "replace":
                                    publish_name = fname
                                else:
                                    publish_name = f".stats.json.merged.{os.getpid()}.{secrets.token_hex(6)}"
                                    _write_staged_json(src_pfd, publish_name, fresh_payload)
                            os.replace(publish_name, fname, src_dir_fd=src_pfd, dst_dir_fd=dst_pfd)
                        os.fsync(dst_pfd)
                    finally:
                        os.close(dst_pfd)
                        os.close(src_pfd)
            finally:
                os.close(staging_fd)
        finally:
            os.close(writer_lock_fd)

        enforce_private_permissions(state_path)
        if recovery_warning is None:
            _write_migration_marker(state_fd)
        return recovery_warning
    finally:
        if own_daemon_lock_fd is not None:
            try:
                os.close(own_daemon_lock_fd)
            except OSError:
                pass
        os.close(state_fd)
        if staging_path is not None and os.path.lexists(staging_path):
            shutil.rmtree(staging_path, ignore_errors=True)


def _migrate_legacy_state_locked(legacy_path: Path, state_path: Path, parent_fd: int, _post_stage_hook=None):
    """Migrate legacy_path into state_path via 0o700 staging and atomic rename while lock is held."""
    try:
        st_dest = os.lstat(state_path.name, dir_fd=parent_fd)
        if stat.S_ISLNK(st_dest.st_mode):
            raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
        return
    except FileNotFoundError:
        pass

    if not os.path.lexists(legacy_path) or legacy_path.is_symlink() or not legacy_path.is_dir():
        return

    staging_path = None
    try:
        staging_path, _expected_dirs, _expected_files = _stage_legacy_tree(legacy_path, state_path, parent_fd)
        staging_fd = _open_dir_nofollow(staging_path.name, dir_fd=parent_fd)
        try:
            _write_migration_marker(staging_fd)
        finally:
            os.close(staging_fd)

        if _post_stage_hook is not None:
            _post_stage_hook(staging_path, state_path)

        try:
            st_dest = os.lstat(state_path.name, dir_fd=parent_fd)
            if stat.S_ISLNK(st_dest.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
            return
        except FileNotFoundError:
            pass

        try:
            os.rename(staging_path.name, state_path.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            os.fsync(parent_fd)
            staging_path = None
        except OSError as e:
            if e.errno in (errno.EEXIST, errno.ENOTEMPTY):
                return
            raise
    finally:
        if staging_path is not None and os.path.lexists(staging_path):
            shutil.rmtree(staging_path, ignore_errors=True)


def migrate_legacy_state(legacy_dir: Path, state_dir: Path, _post_stage_hook=None):
    """Migrate legacy state via a 0o700 staging directory and atomic rename under a shared lock."""
    legacy_path = Path(legacy_dir)
    state_path = Path(state_dir)
    _verify_non_symlink_state_paths(state_path)

    if state_path.is_symlink():
        raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
    if not os.path.lexists(state_path) and (
        not os.path.lexists(legacy_path) or legacy_path.is_symlink() or not legacy_path.is_dir()
    ):
        return

    if not os.path.lexists(state_path.parent):
        os.makedirs(state_path.parent, mode=0o700, exist_ok=True)
    _verify_non_symlink_state_paths(state_path)

    parent_fd = _open_dir_nofollow(state_path.parent)
    lock_fd = None
    try:
        lock_fd = _open_migrate_lock(parent_fd, state_path.name)
        _verify_non_symlink_state_paths(state_path)
        try:
            st_dest = os.lstat(state_path.name, dir_fd=parent_fd)
            if stat.S_ISLNK(st_dest.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
            return _recover_existing_state_locked(
                legacy_path,
                state_path,
                parent_fd,
                _post_stage_hook=_post_stage_hook,
            )
        except FileNotFoundError:
            _migrate_legacy_state_locked(
                legacy_path,
                state_path,
                parent_fd,
                _post_stage_hook=_post_stage_hook,
            )
            return None
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        os.close(parent_fd)


def init_state_dir(state_dir: Path, legacy_dir: Path, _post_stage_hook=None, _held_daemon_lock_fd=None):
    """Ensure existing real state_dir is owner-only and complete, or migrate from legacy_dir under lock."""
    state_path = Path(state_dir)
    legacy_path = Path(legacy_dir)
    _verify_non_symlink_state_paths(state_path)

    parent_path = state_path.parent
    if not os.path.lexists(parent_path):
        os.makedirs(parent_path, mode=0o700, exist_ok=True)
    _verify_non_symlink_state_paths(state_path)

    parent_fd = _open_dir_nofollow(parent_path)
    lock_fd = None
    try:
        lock_fd = _open_migrate_lock(parent_fd, state_path.name)
        _verify_non_symlink_state_paths(state_path)
        try:
            st_dest = os.lstat(state_path.name, dir_fd=parent_fd)
            if stat.S_ISLNK(st_dest.st_mode):
                raise OSError(errno.ELOOP, "Refusing symlinked state directory", os.fspath(state_path))
            enforce_private_permissions(state_path)
            return _recover_existing_state_locked(
                legacy_path,
                state_path,
                parent_fd,
                _post_stage_hook=_post_stage_hook,
                _held_daemon_lock_fd=_held_daemon_lock_fd,
            )
        except FileNotFoundError:
            _migrate_legacy_state_locked(
                legacy_path,
                state_path,
                parent_fd,
                _post_stage_hook=_post_stage_hook,
            )
            return None
    finally:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        os.close(parent_fd)

# Known local proxy and tunnel daemons that forward other applications' traffic.
# Counting both the client application and the local proxy core causes double-counting
# of all bandwidth metrics (live speeds, process usage, and daily totals).
PROXY_DAEMONS = {
    "v2raya_core", "v2raya",
    "xray", "v2ray", "xray-core", "v2ray-core",
    "sing-box",
    "clash", "clash-meta", "mihomo", "clash-verge",
    "dae", "daed",
    "sslocal", "ss-local", "ssserver", "shadowsocks-rust",
    "redsocks",
    "privoxy",
    "tor",
    "openvpn"
}

def get_hardware_bytes():
    rx, tx = 0, 0
    try:
        with open("/proc/net/dev", "r", encoding="utf-8") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                name, _, rest = line.partition(":")
                iface = name.strip()
                if iface == "lo" or iface.startswith(("veth", "docker", "br-", "virbr", "tun", "tap", "wg")):
                    continue
                parts = rest.split()
                if len(parts) >= 9:
                    rx += int(parts[0])
                    tx += int(parts[8])
    except Exception:
        pass
    return rx, tx

def get_active_interfaces():
    active = set()
    try:
        for entry in Path("/sys/class/net").iterdir():
            name = entry.name
            if name.startswith(("veth", "docker", "br-", "virbr")):
                continue
            try:
                flags = int((entry / "flags").read_text().strip(), 16)
                if not (flags & 0x1):  # IFF_UP
                    continue
                oper = (entry / "operstate").read_text().strip()
                if oper == "up":
                    active.add(name)
                elif oper == "unknown":
                    carrier = ""
                    try:
                        carrier = (entry / "carrier").read_text().strip()
                    except OSError:
                        pass
                    if (flags & 0x40) or carrier == "1":
                        active.add(name)
            except Exception:
                pass
    except Exception:
        pass
    return frozenset(active)

def get_local_hosts():
    hosts = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "::"}
    try:
        h = socket.gethostname().lower()
        hosts.add(h)
        hosts.add(f"{h}.")
    except Exception:
        pass
    try:
        # Non-blocking kernel route lookup: extract local host IPs without DNS
        with open("/proc/net/fib_trie", "r", encoding="utf-8") as f:
            prev = ""
            for line in f:
                if "host LOCAL" in line:
                    ip = prev.strip().lstrip("|-+ ")
                    if ip:
                        hosts.add(ip)
                prev = line
    except Exception:
        pass
    return hosts

LAST_HOSTS_REFRESH = 0
LOCAL_HOSTS = set()

def refresh_local_hosts(force=False):
    global LAST_HOSTS_REFRESH, LOCAL_HOSTS
    now = time.time()
    if force or now - LAST_HOSTS_REFRESH > 60 or not LOCAL_HOSTS:
        LOCAL_HOSTS = get_local_hosts()
        LAST_HOSTS_REFRESH = now
    return LOCAL_HOSTS

def is_local_address(addr):
    if not addr:
        return True
    a = addr.strip("[]").lower().rstrip(".")
    hosts = refresh_local_hosts()
    if a in hosts or f"{a}." in hosts:
        return True
    if a.startswith(("127.", "::ffff:127.", "fe80:")):
        return True
    return False

def normalize_app_name(name):
    if not name or name == "<UNKNOWN>":
        return "<UNKNOWN>"
    n = name.strip()
    nl = n.lower()
    if nl in ("language_server", "antigravity"):
        return "antigravity"
    return n

def _coerce_nonneg_int(val, field_name: str) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
        raise ValueError(f"Invalid non-negative integer for {field_name}")
    return int(val)


def _coerce_nonneg_float(val, field_name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val) or val < 0:
        raise ValueError(f"Invalid non-negative number for {field_name}")
    return float(val)


def _validate_iso_date(val, field_name: str) -> str:
    if not isinstance(val, str):
        raise ValueError(f"Invalid ISO date string for {field_name}")
    date.fromisoformat(val)
    return val


def sanitize_state(data, require_date: bool = False):
    if not isinstance(data, dict):
        raise ValueError("State root must be a JSON object")

    if "date" in data:
        _validate_iso_date(data["date"], "date")
    elif require_date:
        raise ValueError("Missing required 'date' field")

    for int_field in ("today_down", "today_up", "current_up_bps", "current_down_bps"):
        if int_field in data:
            data[int_field] = _coerce_nonneg_int(data[int_field], int_field)

    if "last_tick_time" in data:
        data["last_tick_time"] = _coerce_nonneg_float(data["last_tick_time"], "last_tick_time")

    for str_field in ("status", "error", "error_type"):
        if str_field in data and not isinstance(data[str_field], str):
            raise ValueError(f"Invalid string for {str_field}")

    if "apps" in data:
        apps_raw = data["apps"]
        if not isinstance(apps_raw, dict):
            raise ValueError("State 'apps' must be an object")
        cleaned_apps = {}
        for app_name, rec in apps_raw.items():
            if not isinstance(app_name, str) or not isinstance(rec, dict):
                raise ValueError("Invalid app entry in state 'apps'")
            d_val = _coerce_nonneg_int(rec.get("down", 0), f"apps[{app_name}].down")
            u_val = _coerce_nonneg_int(rec.get("up", 0), f"apps[{app_name}].up")
            if app_name.lower() in PROXY_DAEMONS or app_name == "<UNKNOWN>":
                continue
            target_name = "antigravity" if app_name == "language_server" else app_name
            merged = cleaned_apps.setdefault(target_name, {"down": 0, "up": 0})
            merged["down"] += d_val
            merged["up"] += u_val
        data["apps"] = cleaned_apps

    if "history" in data:
        hist_raw = data["history"]
        if not isinstance(hist_raw, dict):
            raise ValueError("State 'history' must be an object")
        cleaned_hist = {}
        for day_key, rec in hist_raw.items():
            _validate_iso_date(day_key, "history key")
            if not isinstance(rec, dict):
                raise ValueError(f"Invalid history record for {day_key}")
            d_val = _coerce_nonneg_int(rec.get("down", 0), f"history[{day_key}].down")
            u_val = _coerce_nonneg_int(rec.get("up", 0), f"history[{day_key}].up")
            t_val = _coerce_nonneg_int(rec.get("total", d_val + u_val), f"history[{day_key}].total")
            cleaned_hist[day_key] = {"down": d_val, "up": u_val, "total": t_val}
        data["history"] = cleaned_hist

    if "current_rates" in data:
        rates_raw = data["current_rates"]
        if not isinstance(rates_raw, dict):
            raise ValueError("State 'current_rates' must be an object")
        cleaned_rates = {}
        for app_name, rec in rates_raw.items():
            if not isinstance(app_name, str) or not isinstance(rec, dict):
                raise ValueError("Invalid entry in state 'current_rates'")
            u_val = _coerce_nonneg_int(rec.get("up", 0), f"current_rates[{app_name}].up")
            d_val = _coerce_nonneg_int(rec.get("down", 0), f"current_rates[{app_name}].down")
            entry = {"up": u_val, "down": d_val}
            if "exe" in rec:
                entry["exe"] = _sanitize_proc_text(rec.get("exe", ""))
            if "pid" in rec:
                pid_val = rec.get("pid")
                if isinstance(pid_val, int) and not isinstance(pid_val, bool) and pid_val >= 0:
                    entry["pid"] = pid_val
                else:
                    entry["pid"] = None
            if "pid_count" in rec:
                entry["pid_count"] = _coerce_nonneg_int(rec.get("pid_count", 0), f"current_rates[{app_name}].pid_count")
            if "user" in rec:
                entry["user"] = _sanitize_proc_text(rec.get("user", ""))
            if "unit" in rec:
                entry["unit"] = _sanitize_proc_text(rec.get("unit", ""))
            if "connections" in rec:
                entry["connections"] = _coerce_nonneg_int(rec.get("connections", 0), f"current_rates[{app_name}].connections")
            if "interfaces" in rec and isinstance(rec.get("interfaces"), list):
                entry["interfaces"] = sorted({
                    s for s in (_sanitize_proc_text(x, 64) for x in rec["interfaces"]) if s
                })
            if "protocols" in rec and isinstance(rec.get("protocols"), list):
                entry["protocols"] = sorted({
                    s.upper() for s in (_sanitize_proc_text(x, 32) for x in rec["protocols"]) if s
                })
            cleaned_rates[app_name] = entry
        data["current_rates"] = cleaned_rates

    return data


_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_FLATPAK_SCOPE_RE = re.compile(r"^(?:app-)?flatpak-([A-Za-z0-9_.-]+)-\d+\.scope$")


def _sanitize_proc_text(val, max_len: int = MAX_PROC_FIELD_LEN) -> str:
    """Strip ASCII control characters and bound length for untrusted /proc strings."""
    if not isinstance(val, str):
        return ""
    cleaned = _CONTROL_CHARS_RE.sub("", val).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def _parse_cgroup_unit(cgroup_text: str) -> str:
    """Extract a sanitized systemd unit, Flatpak app ID, or scope from /proc/<pid>/cgroup."""
    if not isinstance(cgroup_text, str) or not cgroup_text:
        return ""
    fallback_slice = ""
    for line in cgroup_text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        cg_path = parts[2].strip()
        if not cg_path:
            continue
        segments = [seg for seg in cg_path.split("/") if seg]
        for seg in reversed(segments):
            clean_seg = _sanitize_proc_text(seg)
            if not clean_seg:
                continue
            m_fp = _FLATPAK_SCOPE_RE.match(clean_seg)
            if m_fp:
                return _sanitize_proc_text(m_fp.group(1))
            if clean_seg.endswith((".service", ".scope")):
                return clean_seg
            if clean_seg.endswith(".slice") and not fallback_slice:
                fallback_slice = clean_seg
    return fallback_slice


def _collect_proc_metadata(
    app_names,
    proc_root: str = "/proc",
    stat_fn=os.stat,
    readlink_fn=os.readlink,
    pwuid_fn=pwd.getpwuid,
) -> dict:
    """Safely collect non-secret /proc/<pid> metadata (exe, pid, pid_count, user, unit) for active apps."""
    names = [n for n in app_names if isinstance(n, str) and n and n != "<UNKNOWN>"]
    result = {
        n: {"pid": None, "pid_count": 0, "exe": "", "user": "", "unit": ""}
        for n in names
    }
    if not names:
        return result

    comm_to_apps = {}
    for app_name in names:
        candidates = {app_name, app_name[:15]}
        if app_name == "antigravity":
            candidates.add("language_server")
        for cand in candidates:
            if cand:
                comm_to_apps.setdefault(cand, []).append(app_name)

    app_pids = {}
    try:
        with os.scandir(proc_root) as entries:
            for entry in entries:
                if not entry.name.isdigit():
                    continue
                pid = int(entry.name)
                comm_path = os.path.join(proc_root, entry.name, "comm")
                try:
                    comm_fd = os.open(comm_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                    try:
                        comm_raw = os.read(comm_fd, 64).decode("utf-8", errors="replace").rstrip("\r\n")
                    finally:
                        os.close(comm_fd)
                except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
                    continue
                matched_apps = comm_to_apps.get(comm_raw)
                if matched_apps:
                    for app_name in matched_apps:
                        app_pids.setdefault(app_name, []).append(pid)
    except OSError:
        return result

    for app_name in names:
        pids = sorted(app_pids.get(app_name, []))
        if not pids:
            continue
        pid_count = len(pids)
        chosen_pid = None
        user_str = ""
        exe_str = ""
        unit_str = ""
        saw_perm_error = False

        for pid in pids:
            proc_dir = os.path.join(proc_root, str(pid))
            try:
                st = stat_fn(proc_dir)
            except PermissionError:
                saw_perm_error = True
                continue
            except (FileNotFoundError, ProcessLookupError, OSError):
                continue

            chosen_pid = pid
            uid = st.st_uid
            try:
                user_str = _sanitize_proc_text(pwuid_fn(uid).pw_name)
            except (KeyError, TypeError, ValueError):
                user_str = _sanitize_proc_text(str(uid))

            try:
                raw_exe = readlink_fn(os.path.join(proc_dir, "exe"))
                if isinstance(raw_exe, str):
                    if raw_exe.endswith(" (deleted)"):
                        raw_exe = raw_exe[:-10]
                    exe_str = _sanitize_proc_text(raw_exe)
            except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
                exe_str = ""

            try:
                cg_fd = os.open(os.path.join(proc_dir, "cgroup"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    cg_raw = os.read(cg_fd, 4096).decode("utf-8", errors="replace")
                finally:
                    os.close(cg_fd)
                unit_str = _parse_cgroup_unit(cg_raw)
            except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
                unit_str = ""
            break

        if chosen_pid is None and saw_perm_error:
            chosen_pid = pids[0]

        result[app_name] = {
            "pid": chosen_pid,
            "pid_count": pid_count if chosen_pid is not None else 0,
            "exe": exe_str,
            "user": user_str,
            "unit": unit_str,
        }

    return result


def _aggregate_tick_rates(tick_lines, port_to_app, proc_metadata_fn=_collect_proc_metadata) -> dict:
    """Parse one tick's connection lines into per-app rates and safe process/connection metadata."""
    current_tick_rates = {}
    conn_meta = {}

    def _record_conn(app_name: str, iface: str, proto: str):
        meta = conn_meta.setdefault(app_name, {"connections": 0, "interfaces": set(), "protocols": set()})
        meta["connections"] += 1
        clean_iface = _sanitize_proc_text(iface, 64)
        if clean_iface:
            meta["interfaces"].add(clean_iface)
        clean_proto = _sanitize_proc_text(proto, 32).upper()
        if clean_proto:
            meta["protocols"].add(clean_proto)

    for l in tick_lines:
        m = CONN_REGEX.match(l)
        if not m:
            continue
        iface, lport, rhost, rport, proto, up_str, down_str, raw_app = m.groups()
        raw_app_lower = raw_app.lower()

        # Proxied traffic via local transparent proxy:
        if raw_app_lower in PROXY_DAEMONS:
            if iface == "lo" and is_local_address(rhost) and rport in port_to_app:
                real_app = port_to_app[rport][0]
                # Proxy received data from client port -> client's upload!
                down_bytes = int(down_str)
                if down_bytes > 0:
                    rates = current_tick_rates.setdefault(real_app, {"up": 0, "down": 0})
                    rates["up"] += down_bytes
                    _record_conn(real_app, iface, proto)
            continue

        if raw_app == "<UNKNOWN>":
            continue

        up_bytes = int(up_str)
        down_bytes = int(down_str)
        if up_bytes <= 0 and down_bytes <= 0:
            continue

        app_name = normalize_app_name(raw_app)
        # Skip local loopback IPC (e.g. localhost, 127.0.0.1)
        if not is_local_address(rhost):
            rates = current_tick_rates.setdefault(app_name, {"up": 0, "down": 0})
            rates["up"] += up_bytes
            rates["down"] += down_bytes
            _record_conn(app_name, iface, proto)

    proc_meta = proc_metadata_fn(current_tick_rates.keys()) if current_tick_rates else {}
    for app_name, rates in current_tick_rates.items():
        cmeta = conn_meta.get(app_name, {"connections": 0, "interfaces": set(), "protocols": set()})
        pmeta = proc_meta.get(app_name, {"pid": None, "pid_count": 0, "exe": "", "user": "", "unit": ""})
        rates["connections"] = cmeta["connections"]
        rates["interfaces"] = sorted(cmeta["interfaces"])
        rates["protocols"] = sorted(cmeta["protocols"])
        rates["pid"] = pmeta["pid"]
        rates["pid_count"] = pmeta["pid_count"]
        rates["exe"] = pmeta["exe"]
        rates["user"] = pmeta["user"]
        rates["unit"] = pmeta["unit"]

    return current_tick_rates


CONN_REGEX = re.compile(
    r'connection:\s+<\d+>\s+<([^>]+)>:(\d+)\s+=>\s+(\S+?):(\d+)\s+\((\w+)\)\s+up/down\s+Bps:\s+(\d+)/(\d+)\s+process:\s+"([^"]+)"'
)


def get_today_str():
    return date.today().isoformat()


def _build_default_state(today: str = None) -> dict:
    if today is None:
        today = get_today_str()
    return {
        "date": today,
        "today_down": 0,
        "today_up": 0,
        "apps": {},
        "history": {},
        "status": "ok",
        "current_up_bps": 0,
        "current_down_bps": 0,
        "current_rates": {},
    }


def _quarantine_corrupt_state(dir_fd: int):
    ts = int(time.time())
    for suffix in range(100):
        name = f"stats.json.corrupt.{ts}" if suffix == 0 else f"stats.json.corrupt.{ts}.{suffix}"
        try:
            os.lstat(name, dir_fd=dir_fd)
            continue
        except FileNotFoundError:
            try:
                os.rename("stats.json", name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
                os.fsync(dir_fd)
                return name
            except FileNotFoundError:
                return None
    return None


def load_state(dir_fd: int = None):
    today = get_today_str()
    own_dir_fd = False
    if dir_fd is None:
        dir_fd = ensure_state_dir_fd(STATE_DIR)
        own_dir_fd = True

    writer_lock_fd = None
    try:
        writer_lock_fd = _open_state_writer_lock(dir_fd)
        try:
            fd = os.open("stats.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
        except FileNotFoundError:
            return _build_default_state(today)

        try:
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise OSError(errno.EINVAL, "stats.json is not a regular file")
                if st.st_size > MAX_RECOVERY_STATS_BYTES:
                    raise ValueError(f"stats.json exceeds {MAX_RECOVERY_STATS_BYTES}-byte read limit")
                with os.fdopen(fd, "rb") as f:
                    fd = -1
                    raw_bytes = f.read(MAX_RECOVERY_STATS_BYTES + 1)
                if len(raw_bytes) > MAX_RECOVERY_STATS_BYTES:
                    raise ValueError(f"stats.json exceeds {MAX_RECOVERY_STATS_BYTES}-byte read limit")
                raw_text = raw_bytes.decode("utf-8")
            finally:
                if fd >= 0:
                    os.close(fd)

            data = json.loads(raw_text)
            data = sanitize_state(data, require_date=True)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as e:
            quarantined = _quarantine_corrupt_state(dir_fd)
            sys.stderr.write(f"Quarantined corrupt stats.json ({quarantined or 'failed'}): {e}\n")
            return _build_default_state(today)

        file_date = data.get("date", today)
        history = data.get("history", {})

        if file_date != today:
            prev_down = data.get("today_down", 0)
            prev_up = data.get("today_up", 0)
            if prev_down > 0 or prev_up > 0:
                history[file_date] = {
                    "down": prev_down,
                    "up": prev_up,
                    "total": prev_down + prev_up,
                }

            sorted_dates = sorted(history.keys(), reverse=True)
            if len(sorted_dates) > 30:
                history = {d: history[d] for d in sorted_dates[:30]}

            return {
                "date": today,
                "today_down": 0,
                "today_up": 0,
                "apps": {},
                "history": history,
                "status": data.get("status", "ok"),
                "current_up_bps": 0,
                "current_down_bps": 0,
                "current_rates": {},
            }

        data.setdefault("today_down", 0)
        data.setdefault("today_up", 0)
        data.setdefault("apps", {})
        data.setdefault("history", {})
        data.setdefault("status", "ok")
        data.setdefault("current_up_bps", 0)
        data.setdefault("current_down_bps", 0)
        data.setdefault("current_rates", {})
        return data
    finally:
        if writer_lock_fd is not None:
            try:
                os.close(writer_lock_fd)
            except OSError:
                pass
        if own_dir_fd:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def save_state(state, dir_fd: int = None):
    own_dir_fd = False
    if dir_fd is None:
        dir_fd = ensure_state_dir_fd(STATE_DIR)
        own_dir_fd = True

    writer_lock_fd = None
    tmp_name = None
    fd = -1
    try:
        writer_lock_fd = _open_state_writer_lock(dir_fd)
        for _ in range(16):
            candidate = f".stats.json.tmp.{os.getpid()}.{secrets.token_hex(8)}"
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                    0o600,
                    dir_fd=dir_fd,
                )
                tmp_name = candidate
                break
            except FileExistsError:
                continue
        if tmp_name is None or fd < 0:
            raise OSError(errno.EEXIST, "Unable to create unique temporary state file")

        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(state, f)
            f.flush()
            os.fsync(f.fileno())

        os.replace(tmp_name, "stats.json", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = None
        os.fsync(dir_fd)
    except Exception as e:
        sys.stderr.write(f"Error saving state: {e}\n")
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        if writer_lock_fd is not None:
            try:
                os.close(writer_lock_fd)
            except OSError:
                pass
        if own_dir_fd:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def acquire_daemon_lock(dir_fd: int = None):
    own_dir_fd = False
    if dir_fd is None:
        dir_fd = ensure_state_dir_fd(STATE_DIR)
        own_dir_fd = True

    lock_fd = None
    try:
        lock_fd = os.open(
            "daemon.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=dir_fd,
        )
        st = os.fstat(lock_fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "daemon.lock is not a regular file")
        os.fchmod(lock_fd, 0o600)
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(lock_fd, 0)
        os.write(lock_fd, f"{os.getpid()}\n".encode("utf-8"))
        os.fsync(lock_fd)
        return lock_fd
    except (BlockingIOError, OSError) as e:
        if lock_fd is not None:
            try:
                os.close(lock_fd)
            except OSError:
                pass
        if isinstance(e, OSError) and e.errno in (errno.ELOOP, errno.EINVAL, errno.ENOTDIR):
            raise
        return None
    finally:
        if own_dir_fd:
            try:
                os.close(dir_fd)
            except OSError:
                pass


def _read_lock_pid(dir_fd: int) -> str:
    fd = -1
    try:
        fd = os.open("daemon.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dir_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "unknown"
        raw = os.read(fd, 64).decode("utf-8", errors="replace").strip()
        return raw or "unknown"
    except Exception:
        return "unknown"
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _restrict_bandwhich_command(bandwhich_path: str) -> str:
    return (
        f"sudo setfacl -b {bandwhich_path} && "
        "sudo groupadd -f bandwhich && sudo usermod -aG bandwhich $USER && "
        f"sudo chown root:bandwhich {bandwhich_path} && sudo chmod 750 {bandwhich_path} && "
        f"sudo setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' {bandwhich_path}"
    )


def _permission_error_message(bandwhich_path: str) -> str:
    return (
        f"Insufficient permissions for {bandwhich_path}. Run: "
        f"{_restrict_bandwhich_command(bandwhich_path)} "
        "(then reboot, or restart systemd --user after logging out, for group membership to take effect)."
    )


def _group_reload_message(bandwhich_path: str) -> str:
    return (
        f"{bandwhich_path} is configured for the bandwhich group and your account is already a member, "
        "but the active systemd user session does not have the bandwhich group loaded yet. "
        "Reboot (or restart your user session manager) to start capturing bandwidth."
    )


def resolve_bandwhich_binary(candidates=TRUSTED_BANDWHICH_PATHS, stat_fn=os.lstat):
    """Resolve bandwhich from trusted root-owned system paths without following symlinks."""
    for candidate in candidates:
        try:
            st = stat_fn(candidate)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        if st.st_uid != 0:
            continue
        if (st.st_mode & 0o022) != 0:
            continue
        return candidate
    return None


def _broad_grant_warning_message(bandwhich_path: str) -> str:
    return (
        f"{bandwhich_path} retains broad capture permissions beyond root and the bandwhich group. "
        f"Restrict execution and restore capabilities: {_restrict_bandwhich_command(bandwhich_path)}"
    )


def _is_bandwhich_group(gid: int, grgid_fn=None) -> bool:
    if grgid_fn is None:
        grgid_fn = grp.getgrgid
    try:
        return grgid_fn(gid).gr_name == "bandwhich"
    except (KeyError, OSError):
        return False


def _acl_grants_broad_access(acl_blob: bytes, owning_gid: int, grgid_fn=None) -> bool:
    # Linux system.posix_acl_access xattr: <I version (2) followed by <HHI entries.
    if len(acl_blob) < 12 or (len(acl_blob) - 4) % 8 != 0:
        return False
    (version,) = struct.unpack("<I", acl_blob[:4])
    if version != 2:
        return False
    entries = [struct.unpack("<HHI", acl_blob[i : i + 8]) for i in range(4, len(acl_blob), 8)]
    mask = 0o7
    for tag, perm, _eid in entries:
        if tag == 0x10:  # ACL_MASK
            mask = perm & 0o7
            break
    for tag, perm, eid in entries:
        if tag == 0x20:  # ACL_OTHER
            if (perm & 0o7) != 0:
                return True
        elif tag == 0x02:  # ACL_USER
            if (perm & mask & 0o7) != 0 and eid != 0:
                return True
        elif tag == 0x08:  # ACL_GROUP
            if (perm & mask & 0o7) != 0 and eid != 0 and not _is_bandwhich_group(eid, grgid_fn=grgid_fn):
                return True
        elif tag == 0x04:  # ACL_GROUP_OBJ
            if (
                (perm & mask & 0o7) != 0
                and owning_gid != 0
                and not _is_bandwhich_group(owning_gid, grgid_fn=grgid_fn)
            ):
                return True
    return False


def _binary_has_broad_privilege(
    bandwhich_path: str,
    stat_fn=os.lstat,
    xattr_fn=None,
    grgid_fn=None,
) -> bool:
    """Return True when bandwhich_path with caps/setuid is runnable outside root and bandwhich."""
    try:
        st = stat_fn(bandwhich_path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    if xattr_fn is None:
        xattr_fn = getattr(os, "getxattr", None)

    def _get_xattr(attr_name: str):
        if xattr_fn is None:
            return None
        try:
            return xattr_fn(bandwhich_path, attr_name)
        except OSError:
            return None

    has_suid = (st.st_mode & stat.S_ISUID) != 0
    has_caps = bool(_get_xattr("security.capability"))
    if not has_suid and not has_caps:
        return False
    if (st.st_mode & 0o007) != 0:
        return True
    if (st.st_mode & 0o070) != 0 and st.st_gid != 0 and not _is_bandwhich_group(st.st_gid, grgid_fn=grgid_fn):
        return True
    acl_blob = _get_xattr("system.posix_acl_access")
    if acl_blob and _acl_grants_broad_access(acl_blob, st.st_gid, grgid_fn=grgid_fn):
        return True
    return False


def _pending_group_reload(
    bandwhich_path: str,
    stat_fn=os.lstat,
    xattr_fn=None,
    grgid_fn=None,
    grnam_fn=None,
    getgroups_fn=None,
    pwuid_fn=None,
) -> bool:
    """Return True when bandwhich is configured for group 'bandwhich' and user is a member, but session lacks its GID."""
    try:
        st = stat_fn(bandwhich_path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0:
        return False
    if (st.st_mode & 0o050) == 0 or not _is_bandwhich_group(st.st_gid, grgid_fn=grgid_fn):
        return False
    if _binary_has_broad_privilege(bandwhich_path, stat_fn=stat_fn, xattr_fn=xattr_fn, grgid_fn=grgid_fn):
        return False
    if xattr_fn is None:
        xattr_fn = getattr(os, "getxattr", None)
    has_suid = (st.st_mode & stat.S_ISUID) != 0
    has_caps = False
    if xattr_fn is not None:
        try:
            has_caps = bool(xattr_fn(bandwhich_path, "security.capability"))
        except OSError:
            has_caps = False
    if not has_suid and not has_caps:
        return False
    if grnam_fn is None:
        grnam_fn = grp.getgrnam
    if getgroups_fn is None:
        getgroups_fn = os.getgroups
    if pwuid_fn is None:
        pwuid_fn = pwd.getpwuid
    try:
        bw_group = grnam_fn("bandwhich")
        username = pwuid_fn(os.getuid()).pw_name
        active_groups = set(getgroups_fn())
    except (KeyError, OSError):
        return False
    is_member = (username in bw_group.gr_mem) or (os.getgid() == bw_group.gr_gid)
    return is_member and (bw_group.gr_gid not in active_groups)


def _permission_failure(
    bandwhich_path: str,
    stat_fn=os.lstat,
    xattr_fn=None,
    grgid_fn=None,
    grnam_fn=None,
    getgroups_fn=None,
    pwuid_fn=None,
):
    if _pending_group_reload(
        bandwhich_path,
        stat_fn=stat_fn,
        xattr_fn=xattr_fn,
        grgid_fn=grgid_fn,
        grnam_fn=grnam_fn,
        getgroups_fn=getgroups_fn,
        pwuid_fn=pwuid_fn,
    ):
        return False, "group_reload", _group_reload_message(bandwhich_path)
    return False, "permission", _permission_error_message(bandwhich_path)


def check_bandwhich(
    probe=False,
    candidates=TRUSTED_BANDWHICH_PATHS,
    stat_fn=os.lstat,
    run_fn=subprocess.run,
    xattr_fn=None,
    grgid_fn=None,
    access_fn=None,
    grnam_fn=None,
    getgroups_fn=None,
    pwuid_fn=None,
):
    bandwhich_path = resolve_bandwhich_binary(candidates=candidates, stat_fn=stat_fn)
    if not bandwhich_path:
        return (
            False,
            "not_installed",
            "bandwhich is not installed in a trusted root-owned system path (/usr/bin/bandwhich). Please install it (e.g. sudo pacman -S bandwhich).",
        )

    if access_fn is None:
        access_fn = os.access if stat_fn is os.lstat else (lambda _p, _m: True)
    try:
        executable = access_fn(bandwhich_path, os.X_OK)
    except OSError:
        executable = False
    if not executable:
        return _permission_failure(
            bandwhich_path,
            stat_fn=stat_fn,
            xattr_fn=xattr_fn,
            grgid_fn=grgid_fn,
            grnam_fn=grnam_fn,
            getgroups_fn=getgroups_fn,
            pwuid_fn=pwuid_fn,
        )

    broad_warning = (
        _broad_grant_warning_message(bandwhich_path)
        if _binary_has_broad_privilege(
            bandwhich_path,
            stat_fn=stat_fn,
            xattr_fn=xattr_fn,
            grgid_fn=grgid_fn,
        )
        else ""
    )

    if not probe:
        if broad_warning:
            return True, "warning", broad_warning
        return True, "", ""

    try:
        proc = run_fn(
            [bandwhich_path, "--raw", "--no-resolve", "-p"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=0.6,
        )
        if proc.returncode != 0:
            stderr_text = (proc.stderr or "").strip()
            if "Insufficient permissions" in stderr_text:
                return False, "permission", _permission_error_message(bandwhich_path)
            detail = stderr_text[:512] if stderr_text else f"bandwhich exited with code {proc.returncode}"
            return False, "error", detail
    except subprocess.TimeoutExpired:
        if broad_warning:
            return True, "warning", broad_warning
        return True, "", ""
    except PermissionError:
        return _permission_failure(
            bandwhich_path,
            stat_fn=stat_fn,
            xattr_fn=xattr_fn,
            grgid_fn=grgid_fn,
            grnam_fn=grnam_fn,
            getgroups_fn=getgroups_fn,
            pwuid_fn=pwuid_fn,
        )
    except OSError as e:
        if e.errno == errno.EACCES:
            return _permission_failure(
                bandwhich_path,
                stat_fn=stat_fn,
                xattr_fn=xattr_fn,
                grgid_fn=grgid_fn,
                grnam_fn=grnam_fn,
                getgroups_fn=getgroups_fn,
                pwuid_fn=pwuid_fn,
            )
        return False, "error", str(e)
    except Exception as e:
        return False, "error", str(e)

    if broad_warning:
        return True, "warning", broad_warning
    return True, "", ""


def _sleep_interruptible(seconds: float, is_stopped):
    deadline = time.monotonic() + seconds
    while not is_stopped():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.2, remaining))


def _spawn_bandwhich(bandwhich_bin: str, state_dir_fd: int, popen_fn=subprocess.Popen):
    err_fd = os.open(
        "bandwhich_err.log",
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=state_dir_fd,
    )
    try:
        st_err = os.fstat(err_fd)
        if not stat.S_ISREG(st_err.st_mode):
            raise OSError(errno.EINVAL, "bandwhich_err.log is not a regular file")
        os.fchmod(err_fd, 0o600)
    finally:
        try:
            os.close(err_fd)
        except OSError:
            pass
    return popen_fn(
        [bandwhich_bin, "--raw", "--no-resolve", "--connections", "-u", "bin-bytes"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        preexec_fn=_set_pdeathsig,
    )


def _append_err_log_bounded(
    state_dir_fd: int,
    chunk: bytes,
    written: int,
    max_bytes: int = MAX_ERR_LOG_BYTES,
) -> int:
    if not chunk or written >= max_bytes:
        return written
    to_write = chunk[: max_bytes - written]
    fd = os.open(
        "bandwhich_err.log",
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
        dir_fd=state_dir_fd,
    )
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError(errno.EINVAL, "bandwhich_err.log is not a regular file")
        os.fchmod(fd, 0o600)
        mv = memoryview(to_write)
        offset = 0
        while offset < len(mv):
            n = os.write(fd, mv[offset:])
            if n <= 0:
                break
            offset += n
        return written + offset
    finally:
        os.close(fd)


def _consume_stdout_bytes(
    stream_state: dict,
    chunk: bytes,
    max_line_bytes: int = MAX_STDOUT_LINE_BYTES,
) -> list[bytes]:
    """Split stdout bytes into bounded lines, dropping any single line exceeding max_line_bytes."""
    if not chunk:
        buf = stream_state.get("buf", b"")
        discarding = stream_state.get("discarding", False)
        stream_state["buf"] = b""
        stream_state["discarding"] = False
        if discarding or not buf:
            return []
        return [buf]

    lines = []
    data = chunk
    while data:
        if stream_state.get("discarding"):
            nl_idx = data.find(b"\n")
            if nl_idx == -1:
                break
            data = data[nl_idx + 1 :]
            stream_state["discarding"] = False
            continue

        buf = stream_state.get("buf", b"")
        nl_idx = data.find(b"\n")
        if nl_idx != -1:
            line = buf + data[:nl_idx]
            data = data[nl_idx + 1 :]
            stream_state["buf"] = b""
            if len(line) <= max_line_bytes:
                lines.append(line)
        else:
            if len(buf) + len(data) > max_line_bytes:
                stream_state["buf"] = b""
                stream_state["discarding"] = True
            else:
                stream_state["buf"] = buf + data
            break
    return lines


def _read_err_log(state_dir_fd: int, max_bytes: int = MAX_ERR_LOG_BYTES) -> str:
    fd = -1
    try:
        fd = os.open("bandwhich_err.log", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=state_dir_fd)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return ""
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
            fd = -1
            return f.read(max_bytes)
    except FileNotFoundError:
        return ""
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise
        return ""
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _reap_process(proc, wait_for_exit: bool = False):
    if proc is None:
        return
    if wait_for_exit and proc.poll() is None:
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except Exception:
                pass
    else:
        try:
            proc.wait(timeout=1)
        except Exception:
            pass
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


def run_daemon():
    try:
        recovery_warning = init_state_dir(STATE_DIR, LEGACY_DIR)
        state_dir_fd = ensure_state_dir_fd(STATE_DIR)
    except OSError as e:
        sys.stderr.write(f"Refusing insecure state directory {STATE_DIR}: {e}\n")
        sys.exit(1)
    if recovery_warning:
        sys.stderr.write(f"Warning: {recovery_warning}\n")

    lock_fd = None
    proc = None
    stop_requested = False

    def handle_signal(signum, frame):
        nonlocal stop_requested
        stop_requested = True

    old_sigterm = signal.signal(signal.SIGTERM, handle_signal)
    old_sigint = signal.signal(signal.SIGINT, handle_signal)

    try:
        try:
            lock_fd = acquire_daemon_lock(dir_fd=state_dir_fd)
        except OSError as e:
            sys.stderr.write(f"Refusing insecure daemon lock in {STATE_DIR}: {e}\n")
            sys.exit(1)

        if lock_fd is None:
            running_pid = _read_lock_pid(state_dir_fd)
            sys.stderr.write(f"Bandwidth collector daemon is already running (PID {running_pid}). Exiting.\n")
            sys.exit(0)

        # Complete any deferred legacy recovery under daemon.lock before loading collection state.
        try:
            held_warning = init_state_dir(STATE_DIR, LEGACY_DIR, _held_daemon_lock_fd=lock_fd)
        except OSError as e:
            sys.stderr.write(f"Refusing insecure state directory {STATE_DIR}: {e}\n")
            sys.exit(1)
        if held_warning and held_warning != recovery_warning:
            sys.stderr.write(f"Warning: {held_warning}\n")

        # Terminate automatically if parent process (e.g. Quickshell) exits
        _set_pdeathsig()

        state = None
        while not stop_requested:
            ok, err_type, err_msg = check_bandwhich(probe=True)
            if ok:
                if err_type == "warning" and err_msg:
                    sys.stderr.write(f"Warning: {err_msg}\n")
                break
            if state is None:
                state = load_state(dir_fd=state_dir_fd)
            state["status"] = "error"
            state["error_type"] = err_type
            state["error"] = err_msg
            save_state(state, dir_fd=state_dir_fd)
            sys.stderr.write(f"{err_msg}\n")
            _sleep_interruptible(5.0, lambda: stop_requested)

        if stop_requested:
            return

        state = load_state(dir_fd=state_dir_fd)
        state["status"] = "ok"
        state.pop("error", None)
        state.pop("error_type", None)
        save_state(state, dir_fd=state_dir_fd)

        consecutive_unexpected_exits = 0
        while not stop_requested:
            bandwhich_bin = resolve_bandwhich_binary()
            if bandwhich_bin is None:
                ok, err_type, err_msg = check_bandwhich(probe=True)
                state["status"] = "error"
                state["error_type"] = err_type
                state["error"] = err_msg
                save_state(state, dir_fd=state_dir_fd)
                _sleep_interruptible(5.0, lambda: stop_requested)
                continue

            refresh_local_hosts(force=True)
            active_ifaces = set(get_active_interfaces())
            restart_for_ifaces = False
            saw_tick = False

            try:
                proc = _spawn_bandwhich(bandwhich_bin, state_dir_fd)
            except OSError as e:
                state["status"] = "error"
                if e.errno == errno.EACCES:
                    _, err_type, err_msg = _permission_failure(bandwhich_bin)
                    state["error_type"] = err_type
                    state["error"] = err_msg
                else:
                    state["error_type"] = "error"
                    state["error"] = str(e)
                save_state(state, dir_fd=state_dir_fd)
                _sleep_interruptible(5.0, lambda: stop_requested)
                continue
            except Exception as e:
                state["status"] = "error"
                state["error_type"] = "error"
                state["error"] = str(e)
                save_state(state, dir_fd=state_dir_fd)
                _sleep_interruptible(5.0, lambda: stop_requested)
                continue

            port_to_app = {}
            tick_lines = []
            prev_hw_rx, prev_hw_tx = get_hardware_bytes()
            prev_hw_time = time.time()

            stdout_fd = proc.stdout.fileno()
            stderr_fd = proc.stderr.fileno() if proc.stderr is not None else None
            stream_state = {"buf": b"", "discarding": False}
            err_written = 0
            stdout_open = True
            stderr_open = stderr_fd is not None
            while not stop_requested and not restart_for_ifaces and stdout_open:
                watch_fds = [stdout_fd] + ([stderr_fd] if stderr_open else [])
                try:
                    readable, _, _ = select.select(watch_fds, [], [], 0.5)
                except InterruptedError:
                    continue
                if not readable:
                    continue

                if stderr_open and stderr_fd in readable:
                    try:
                        err_chunk = os.read(stderr_fd, 8192)
                    except InterruptedError:
                        err_chunk = b""
                    else:
                        if not err_chunk:
                            stderr_open = False
                        else:
                            try:
                                err_written = _append_err_log_bounded(state_dir_fd, err_chunk, err_written)
                            except OSError:
                                err_written = MAX_ERR_LOG_BYTES

                if stdout_fd not in readable:
                    continue
                try:
                    chunk = os.read(stdout_fd, 8192)
                except InterruptedError:
                    continue
                if not chunk:
                    stdout_open = False
                    lines_bytes = _consume_stdout_bytes(stream_state, b"")
                    if not lines_bytes:
                        break
                else:
                    lines_bytes = _consume_stdout_bytes(stream_state, chunk)

                for raw_line in lines_bytes:
                    line_str = raw_line.decode("utf-8", errors="replace").strip()
                    if not line_str:
                        continue
                    if line_str.startswith("Refreshing:"):
                        saw_tick = True
                        consecutive_unexpected_exits = 0
                        # End of a 1-second sample tick
                        curr_ifaces = set(get_active_interfaces())
                        if curr_ifaces - active_ifaces:
                            # A network interface came up after bandwhich started (e.g. Wi-Fi
                            # connected post-login); restart bandwhich so it captures on it.
                            restart_for_ifaces = True
                        active_ifaces &= curr_ifaces
                        now = time.time()
                        curr_hw_rx, curr_hw_tx = get_hardware_bytes()
                        dt = max(0.1, now - prev_hw_time)
                        delta_hw_rx = max(0, curr_hw_rx - prev_hw_rx) if prev_hw_rx is not None else 0
                        delta_hw_tx = max(0, curr_hw_tx - prev_hw_tx) if prev_hw_tx is not None else 0
                        prev_hw_rx, prev_hw_tx, prev_hw_time = curr_hw_rx, curr_hw_tx, now

                        hw_down_bps = int(delta_hw_rx / dt)
                        hw_up_bps = int(delta_hw_tx / dt)

                        # Pass 1: map outgoing client ports to application names
                        for l in tick_lines:
                            m = CONN_REGEX.match(l)
                            if not m:
                                continue
                            iface, lport, rhost, rport, proto, up_str, down_str, raw_app = m.groups()
                            if raw_app != "<UNKNOWN>" and raw_app.lower() not in PROXY_DAEMONS:
                                if len(port_to_app) >= MAX_PORT_MAPPINGS and lport not in port_to_app:
                                    for p in list(port_to_app.keys()):
                                        if now - port_to_app[p][1] > 60:
                                            del port_to_app[p]
                                    if len(port_to_app) >= MAX_PORT_MAPPINGS:
                                        port_to_app.pop(next(iter(port_to_app)))
                                port_to_app[lport] = (normalize_app_name(raw_app), now)

                        # Pass 2: attribute bandwidth and enrich with connection & /proc metadata
                        current_tick_rates = _aggregate_tick_rates(tick_lines, port_to_app)

                        # Prune client port map entries older than 60s
                        for p in list(port_to_app.keys()):
                            if now - port_to_app[p][1] > 60:
                                del port_to_app[p]

                        tick_lines = []

                        current_today = get_today_str()
                        if state.get("date") != current_today:
                            prev_date = state.get("date", current_today)
                            prev_down = state.get("today_down", 0)
                            prev_up = state.get("today_up", 0)
                            history = state.get("history", {})
                            if prev_down > 0 or prev_up > 0:
                                history[prev_date] = {
                                    "down": prev_down,
                                    "up": prev_up,
                                    "total": prev_down + prev_up,
                                }

                            sorted_dates = sorted(history.keys(), reverse=True)
                            if len(sorted_dates) > 30:
                                history = {d: history[d] for d in sorted_dates[:30]}

                            state = {
                                "date": current_today,
                                "today_down": 0,
                                "today_up": 0,
                                "apps": {},
                                "history": history,
                                "status": "ok",
                                "current_up_bps": 0,
                                "current_down_bps": 0,
                                "current_rates": {},
                            }

                        app_up_bps = sum(r.get("up", 0) for r in current_tick_rates.values())
                        app_down_bps = sum(r.get("down", 0) for r in current_tick_rates.values())

                        # Accumulate physical hardware wire traffic and distribute proportionally.
                        # This aligns with /proc/net/dev and WiFi stats, while ensuring sum(apps) <= total.
                        if delta_hw_rx > 0 or delta_hw_tx > 0:
                            state["today_down"] += delta_hw_rx
                            state["today_up"] += delta_hw_tx

                            if app_down_bps > 0 and delta_hw_rx > 0:
                                for app_name, rates in current_tick_rates.items():
                                    d = rates.get("down", 0)
                                    if d > 0:
                                        app_record = state["apps"].setdefault(app_name, {"down": 0, "up": 0})
                                        app_record["down"] += int(round(delta_hw_rx * (d / app_down_bps)))

                            if app_up_bps > 0 and delta_hw_tx > 0:
                                for app_name, rates in current_tick_rates.items():
                                    u = rates.get("up", 0)
                                    if u > 0:
                                        app_record = state["apps"].setdefault(app_name, {"down": 0, "up": 0})
                                        app_record["up"] += int(round(delta_hw_tx * (u / app_up_bps)))
                        elif app_down_bps > 0 or app_up_bps > 0:
                            cal_down = int(app_down_bps / 2.28)
                            cal_up = int(app_up_bps / 2.28)
                            state["today_down"] += cal_down
                            state["today_up"] += cal_up
                            for app_name, rates in current_tick_rates.items():
                                app_record = state["apps"].setdefault(app_name, {"down": 0, "up": 0})
                                app_record["down"] += int(rates.get("down", 0) / 2.28)
                                app_record["up"] += int(rates.get("up", 0) / 2.28)

                        # Ensure total always bounds sum of apps
                        apps_down_sum = sum(a.get("down", 0) for a in state["apps"].values())
                        apps_up_sum = sum(a.get("up", 0) for a in state["apps"].values())
                        state["today_down"] = max(state.get("today_down", 0), apps_down_sum)
                        state["today_up"] = max(state.get("today_up", 0), apps_up_sum)

                        state["current_down_bps"] = max(hw_down_bps, app_down_bps)
                        state["current_up_bps"] = max(hw_up_bps, app_up_bps)

                        state["current_rates"] = current_tick_rates
                        state["last_tick_time"] = now
                        state["status"] = "ok"
                        state.pop("error", None)
                        state.pop("error_type", None)

                        save_state(state, dir_fd=state_dir_fd)
                        if restart_for_ifaces or stop_requested:
                            break
                        continue

                    if len(tick_lines) < MAX_TICK_LINES:
                        tick_lines.append(line_str)

            # Drain any trailing buffered stderr up to MAX_ERR_LOG_BYTES before closing pipes.
            if stderr_open and not stop_requested and not restart_for_ifaces:
                for _ in range(16):
                    try:
                        ready_err, _, _ = select.select([stderr_fd], [], [], 0.05)
                    except InterruptedError:
                        continue
                    if not ready_err:
                        break
                    try:
                        err_chunk = os.read(stderr_fd, 8192)
                    except InterruptedError:
                        continue
                    if not err_chunk:
                        break
                    try:
                        err_written = _append_err_log_bounded(state_dir_fd, err_chunk, err_written)
                    except OSError:
                        err_written = MAX_ERR_LOG_BYTES

            _reap_process(proc, wait_for_exit=(not stop_requested and not restart_for_ifaces))
            rc = proc.returncode
            proc = None

            if stop_requested:
                break

            if not restart_for_ifaces:
                stderr_output = _read_err_log(state_dir_fd)
                if "Insufficient permissions" in stderr_output:
                    consecutive_unexpected_exits += 1
                    state["status"] = "error"
                    state["error_type"] = "permission"
                    state["error"] = _permission_error_message(bandwhich_bin)
                    save_state(state, dir_fd=state_dir_fd)
                else:
                    consecutive_unexpected_exits += 1
                    if (rc is not None and rc != 0) or not saw_tick or consecutive_unexpected_exits >= 2:
                        detail = (
                            stderr_output.strip()[:512]
                            if stderr_output.strip()
                            else f"bandwhich exited unexpectedly (code {rc})"
                        )
                        state["status"] = "error"
                        state["error_type"] = "error"
                        state["error"] = detail
                        save_state(state, dir_fd=state_dir_fd)

            _sleep_interruptible(0.1 if restart_for_ifaces else 2.0, lambda: stop_requested)
    finally:
        _reap_process(proc)
        signal.signal(signal.SIGTERM, old_sigterm)
        signal.signal(signal.SIGINT, old_sigint)
        if lock_fd is not None:
            try:
                os.ftruncate(lock_fd, 0)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass
        try:
            os.close(state_dir_fd)
        except OSError:
            pass


def build_status_payload(
    state,
    ok=True,
    err_type="",
    err_msg="",
    warning="",
    binary_path="",
    broad_capability_grant=False,
    now=None,
):
    try:
        safe_state = sanitize_state(dict(state)) if isinstance(state, dict) else _build_default_state()
    except ValueError:
        safe_state = _build_default_state()

    if now is None:
        now = time.time()

    status_val = safe_state.get("status", "ok")
    error_val = safe_state.get("error", "")
    error_type_val = safe_state.get("error_type", "")
    warning_val = warning or ""
    if not ok:
        status_val = "error"
        error_val = err_msg
        error_type_val = err_type
    elif warning_val or broad_capability_grant:
        if status_val == "ok":
            status_val = "warning"

    apps_raw = safe_state.get("apps", {})
    apps_down_sum = sum(a.get("down", 0) for a in apps_raw.values())
    apps_up_sum = sum(a.get("up", 0) for a in apps_raw.values())

    today_down = max(safe_state.get("today_down", 0), apps_down_sum)
    today_up = max(safe_state.get("today_up", 0), apps_up_sum)
    today_date = safe_state.get("date", get_today_str())

    # Check if current_rates is fresh (within last 3.5 seconds)
    last_tick = safe_state.get("last_tick_time", 0)
    is_fresh = (now - last_tick) <= 3.5

    current_up_bps = safe_state.get("current_up_bps", 0) if is_fresh else 0
    current_down_bps = safe_state.get("current_down_bps", 0) if is_fresh else 0
    rates_dict = safe_state.get("current_rates", {}) if is_fresh else {}

    # Build active current apps list with speed in Bps and safe process/connection metadata
    current_apps = []
    for name, r in rates_dict.items():
        u = r.get("up", 0)
        d = r.get("down", 0)
        tot = u + d
        if tot > 0:
            pid_val = r.get("pid", None)
            if isinstance(pid_val, bool) or not isinstance(pid_val, int) or pid_val < 0:
                pid_val = None
            current_apps.append({
                "name": name,
                "up_bps": u,
                "down_bps": d,
                "total_bps": tot,
                "exe": _sanitize_proc_text(r.get("exe", "")),
                "pid": pid_val,
                "pid_count": int(r.get("pid_count", 0) or 0),
                "user": _sanitize_proc_text(r.get("user", "")),
                "unit": _sanitize_proc_text(r.get("unit", "")),
                "connections": int(r.get("connections", 0) or 0),
                "interfaces": sorted({
                    s for s in (_sanitize_proc_text(x, 64) for x in (r.get("interfaces") or [])) if s
                }),
                "protocols": sorted({
                    s.upper() for s in (_sanitize_proc_text(x, 32) for x in (r.get("protocols") or [])) if s
                }),
            })
    current_apps.sort(key=lambda x: x["total_bps"], reverse=True)

    # Build cumulative apps list (ranked by total = download + upload descending)
    all_apps = []
    for name, stats in apps_raw.items():
        d = stats.get("down", 0)
        u = stats.get("up", 0)
        tot = d + u
        if tot > 0:
            all_apps.append({
                "name": name,
                "down": d,
                "up": u,
                "total": tot,
            })
    all_apps.sort(key=lambda x: x["total"], reverse=True)

    # Daily history
    history = safe_state.get("history", {})
    days = [{
        "date": today_date,
        "down": today_down,
        "up": today_up,
        "total": today_down + today_up,
        "is_today": True,
    }]
    for d_str in sorted(history.keys(), reverse=True):
        if d_str == today_date:
            continue
        rec = history[d_str]
        d_val = rec.get("down", 0)
        u_val = rec.get("up", 0)
        days.append({
            "date": d_str,
            "down": d_val,
            "up": u_val,
            "total": d_val + u_val,
            "is_today": False,
        })

    return {
        "date": today_date,
        "today_down": today_down,
        "today_up": today_up,
        "total": today_down + today_up,
        "current_down_bps": current_down_bps,
        "current_up_bps": current_up_bps,
        "current_total_bps": current_down_bps + current_up_bps,
        "status": status_val,
        "error": error_val,
        "error_type": error_type_val,
        "warning": warning_val,
        "broad_capability_grant": bool(broad_capability_grant),
        "binary_path": binary_path or "",
        "overview_apps": all_apps[:20],
        "current_apps": current_apps,
        "days": days[:14],
    }


def run_status():
    try:
        recovery_warning = init_state_dir(STATE_DIR, LEGACY_DIR)
        state_dir_fd = ensure_state_dir_fd(STATE_DIR)
    except OSError as e:
        sys.stderr.write(f"Refusing insecure state directory {STATE_DIR}: {e}\n")
        sys.exit(1)

    try:
        bandwhich_path = resolve_bandwhich_binary() or ""
        ok, err_type, err_msg = check_bandwhich(probe=False)
        state = load_state(dir_fd=state_dir_fd)
    except OSError as e:
        sys.stderr.write(f"Error reading state in {STATE_DIR}: {e}\n")
        sys.exit(1)
    finally:
        try:
            os.close(state_dir_fd)
        except OSError:
            pass

    broad_grant = ok and err_type == "warning" and bool(err_msg)
    warnings = [w for w in (recovery_warning, err_msg if broad_grant else "") if w]
    combined_warning = " | ".join(warnings)
    if combined_warning:
        sys.stderr.write(f"Warning: {combined_warning}\n")

    result = build_status_payload(
        state,
        ok=ok,
        err_type=err_type if not ok else "",
        err_msg=err_msg if not ok else "",
        warning=combined_warning,
        binary_path=bandwhich_path,
        broad_capability_grant=broad_grant,
    )
    print(json.dumps(result))

def run_self_check():
    assert normalize_app_name("language_server") == "antigravity"
    assert normalize_app_name("curl") == "curl"
    assert normalize_app_name("<UNKNOWN>") == "<UNKNOWN>"
    assert is_local_address("127.0.0.1") is True
    assert is_local_address("localhost") is True
    assert is_local_address("[::1]") is True
    assert is_local_address("[fe80::1]") is True
    assert is_local_address("8.8.8.8") is False
    assert is_local_address("[2404:6800:4003:c00::64]") is False

    active_ifaces = get_active_interfaces()
    assert isinstance(active_ifaces, frozenset)
    assert "lo" in active_ifaces

    rx, tx = get_hardware_bytes()
    assert isinstance(rx, int) and rx >= 0
    assert isinstance(tx, int) and tx >= 0

    # Test proportional hardware distribution
    delta_hw = 1000
    app_down = 400
    total_app_down = 800
    assert int(round(delta_hw * (app_down / total_app_down))) == 500

    # Test 30-day history rollover trimming
    test_hist = {f"2026-01-{i:02d}": {"down": 10, "up": 10, "total": 20} for i in range(1, 35)}
    sorted_d = sorted(test_hist.keys(), reverse=True)
    trimmed = {d: test_hist[d] for d in sorted_d[:30]} if len(sorted_d) > 30 else test_hist
    assert len(trimmed) == 30
    assert "2026-01-34" in trimmed
    assert "2026-01-01" not in trimmed

    line1 = 'connection: <12345> <lo>:41567 => 127.0.0.1:35334 (tcp) up/down Bps: 100/200 process: "language_server"'
    m = CONN_REGEX.match(line1)
    assert m is not None
    iface, lport, rhost, rport, proto, u, d, app = m.groups()
    assert iface == "lo" and lport == "41567" and rport == "35334"
    assert normalize_app_name(app) == "antigravity"

    local_ip = next(iter(refresh_local_hosts() & {"127.0.0.1"}), "127.0.0.1")
    for candidate in refresh_local_hosts():
        if "." in candidate and not candidate.startswith(("127.", "0.")):
            local_ip = candidate
            break
    line2 = f'connection: <12345> <lo>:443 => {local_ip}:41567 (tcp) up/down Bps: 0/5000 process: "v2raya_core"'
    m2 = CONN_REGEX.match(line2)
    assert m2 is not None
    iface2, lport2, rhost2, rport2, proto2, u2, d2, app2 = m2.groups()
    assert app2.lower() in PROXY_DAEMONS
    assert is_local_address(rhost2) is True
    assert rport2 == "41567"

    line3 = 'connection: <12345> <wlp3s0>:51234 => 142.251.155.4:443 (tcp) up/down Bps: 1200/45000 process: "zen-bin"'
    m3 = CONN_REGEX.match(line3)
    assert m3 is not None
    iface3, lport3, rhost3, rport3, proto3, u3, d3, app3 = m3.groups()
    assert iface3 == "wlp3s0" and app3 == "zen-bin"
    assert not is_local_address(rhost3)

    # Test legacy state migration strips world/group-readable permissions
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        legacy_dir = tmp_path / "legacy"
        nested_dir = legacy_dir / "nested"
        nested_dir.mkdir(parents=True)
        stats_file = legacy_dir / "stats.json"
        config_file = legacy_dir / "config.json"
        extra_file = nested_dir / "extra.json"
        stats_file.write_text('{"today": "2026-01-01"}', encoding="utf-8")
        config_file.write_text('{"unit": "MB"}', encoding="utf-8")
        extra_file.write_text('{"nested": true}', encoding="utf-8")
        os.chmod(legacy_dir, 0o755)
        os.chmod(nested_dir, 0o755)
        os.chmod(stats_file, 0o644)
        os.chmod(config_file, 0o644)
        os.chmod(extra_file, 0o644)

        migrated_dir = tmp_path / "state" / "theju-bot.bandwidth"
        old_umask = os.umask(0o022)
        try:
            migrate_legacy_state(legacy_dir, migrated_dir)
        finally:
            os.umask(old_umask)

        assert migrated_dir.exists()
        assert (migrated_dir / "stats.json").read_text(encoding="utf-8") == '{"today": "2026-01-01"}'
        assert (migrated_dir / "config.json").read_text(encoding="utf-8") == '{"unit": "MB"}'
        assert (migrated_dir / "nested" / "extra.json").read_text(encoding="utf-8") == '{"nested": true}'
        assert stat.S_IMODE(migrated_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((migrated_dir / "nested").stat().st_mode) == 0o700
        assert stat.S_IMODE((migrated_dir / "stats.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((migrated_dir / "config.json").stat().st_mode) == 0o600
        assert stat.S_IMODE((migrated_dir / "nested" / "extra.json").stat().st_mode) == 0o600

        # Ensure existing state is not overwritten and permissive modes are tightened
        (migrated_dir / "stats.json").write_text('{"today": "2026-01-02"}', encoding="utf-8")
        os.chmod(migrated_dir, 0o755)
        os.chmod(migrated_dir / "stats.json", 0o644)
        migrate_legacy_state(legacy_dir, migrated_dir)
        assert (migrated_dir / "stats.json").read_text(encoding="utf-8") == '{"today": "2026-01-02"}'
        enforce_private_permissions(migrated_dir)
        assert stat.S_IMODE(migrated_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE((migrated_dir / "stats.json").stat().st_mode) == 0o600

        # Ensure symlinked roots and symlinked entries cannot escape the state tree
        outside_dir = tmp_path / "outside_target"
        outside_sub = outside_dir / "sub"
        outside_sub.mkdir(parents=True)
        outside_file = outside_dir / "secret.txt"
        outside_nested = outside_sub / "nested.txt"
        outside_file.write_text("keep-perms", encoding="utf-8")
        outside_nested.write_text("keep-nested-perms", encoding="utf-8")
        os.chmod(outside_dir, 0o755)
        os.chmod(outside_sub, 0o755)
        os.chmod(outside_file, 0o644)
        os.chmod(outside_nested, 0o644)

        linked_root = tmp_path / "linked_state_root"
        linked_root.symlink_to(outside_dir)
        rejected_root = False
        try:
            enforce_private_permissions(linked_root)
        except OSError as exc:
            rejected_root = exc.errno in (errno.ELOOP, errno.ENOTDIR)
        assert rejected_root is True
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_sub.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644
        assert stat.S_IMODE(outside_nested.stat().st_mode) == 0o644

        # Startup initialization fails closed on live and broken symlinked STATE_DIR or parent
        for bad_state_path in (linked_root, tmp_path / "linked_parent_dir" / "state"):
            if bad_state_path == linked_root:
                target_check = linked_root
            else:
                (tmp_path / "linked_parent_dir").symlink_to(outside_dir)
                target_check = bad_state_path
            failed_init = False
            try:
                init_state_dir(target_check, legacy_dir)
            except OSError as exc:
                failed_init = exc.errno == errno.ELOOP
            assert failed_init is True
            failed_fd = False
            try:
                ensure_state_dir_fd(target_check)
            except OSError as exc:
                failed_fd = exc.errno == errno.ELOOP
            assert failed_fd is True
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644

        broken_state = tmp_path / "broken_state_root"
        broken_state.symlink_to(tmp_path / "nonexistent_target")
        failed_broken = False
        try:
            init_state_dir(broken_state, legacy_dir)
        except OSError as exc:
            failed_broken = exc.errno == errno.ELOOP
        assert failed_broken is True
        assert broken_state.is_symlink() and not broken_state.exists()

        # Real root containing symlinked subdir/file skips symlinks without altering targets
        real_root = tmp_path / "real_root"
        real_sub = real_root / "real_sub"
        real_sub.mkdir(parents=True)
        real_file = real_root / "real.json"
        real_nested = real_sub / "inner.json"
        real_file.write_text("{}", encoding="utf-8")
        real_nested.write_text("{}", encoding="utf-8")
        os.chmod(real_root, 0o755)
        os.chmod(real_sub, 0o755)
        os.chmod(real_file, 0o644)
        os.chmod(real_nested, 0o644)
        (real_root / "linked_sub").symlink_to(outside_dir)
        (real_root / "linked_file").symlink_to(outside_file)
        (real_root / "broken_entry").symlink_to(tmp_path / "missing_entry")

        enforce_private_permissions(real_root)
        assert stat.S_IMODE(real_root.stat().st_mode) == 0o700
        assert stat.S_IMODE(real_sub.stat().st_mode) == 0o700
        assert stat.S_IMODE(real_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(real_nested.stat().st_mode) == 0o600
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_sub.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644
        assert stat.S_IMODE(outside_nested.stat().st_mode) == 0o644

        # Legacy migration rejects symlinked roots and skips symlinked entries
        dest_from_linked_legacy = tmp_path / "dest_from_linked_legacy"
        migrate_legacy_state(linked_root, dest_from_linked_legacy)
        assert not os.path.lexists(dest_from_linked_legacy)

        failed_dest_symlink = False
        try:
            migrate_legacy_state(legacy_dir, linked_root)
        except OSError as exc:
            failed_dest_symlink = exc.errno == errno.ELOOP
        assert failed_dest_symlink is True
        assert not (outside_dir / "stats.json").exists()
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644

        legacy_with_links = tmp_path / "legacy_with_links"
        legacy_with_links.mkdir()
        (legacy_with_links / "real_legacy.json").write_text('{"ok": true}', encoding="utf-8")
        os.chmod(legacy_with_links / "real_legacy.json", 0o644)
        (legacy_with_links / "escape_dir").symlink_to(outside_dir)
        (legacy_with_links / "escape_file").symlink_to(outside_file)
        dest_filtered = tmp_path / "dest_filtered"
        migrate_legacy_state(legacy_with_links, dest_filtered)
        assert (dest_filtered / "real_legacy.json").read_text(encoding="utf-8") == '{"ok": true}'
        assert stat.S_IMODE((dest_filtered / "real_legacy.json").stat().st_mode) == 0o600
        assert not os.path.lexists(dest_filtered / "escape_dir")
        assert not os.path.lexists(dest_filtered / "escape_file")
        assert stat.S_IMODE(outside_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644

        # Staging migration race handling & leftover staging cleanup
        race_parent = tmp_path / "race_parent"
        race_parent.mkdir(mode=0o700)
        race_dest = race_parent / "theju-bot.bandwidth"

        def _simulate_winner(staging_dir, state_path):
            state_path.mkdir(mode=0o700)
            (state_path / "winner.txt").write_text("winner", encoding="utf-8")

        migrate_legacy_state(legacy_dir, race_dest, _post_stage_hook=_simulate_winner)
        assert (race_dest / "winner.txt").read_text(encoding="utf-8") == "winner"
        assert not (race_dest / "stats.json").exists()
        assert not [p for p in race_parent.iterdir() if p.is_dir() and ".migrate." in p.name]
        assert stat.S_IMODE((race_parent / f".{race_dest.name}.migrate.lock").stat().st_mode) == 0o600

        fail_dest = race_parent / "fail_dest"

        def _simulate_failure(staging_dir, state_path):
            raise RuntimeError("boom")

        failed_stage = False
        try:
            migrate_legacy_state(legacy_dir, fail_dest, _post_stage_hook=_simulate_failure)
        except RuntimeError:
            failed_stage = True
        assert failed_stage is True
        assert not os.path.lexists(fail_dest)
        assert not [p for p in race_parent.iterdir() if p.is_dir() and ".migrate." in p.name]

        # Failed init_state_dir leaves no partial STATE_DIR and allows clean retry
        retry_parent = tmp_path / "retry_parent"
        retry_legacy = retry_parent / "bandwhich-usage"
        retry_legacy.mkdir(parents=True, mode=0o700)
        legacy_payload = {
            "date": get_today_str(),
            "today_down": 4242,
            "today_up": 1337,
            "apps": {"curl": {"down": 4242, "up": 1337}},
            "history": {"2025-12-31": {"down": 100, "up": 200, "total": 300}},
        }
        (retry_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        retry_state = retry_parent / "theju-bot.bandwidth"

        failed_init_stage = False
        try:
            init_state_dir(retry_state, retry_legacy, _post_stage_hook=_simulate_failure)
        except RuntimeError:
            failed_init_stage = True
        assert failed_init_stage is True
        assert not os.path.lexists(retry_state)
        assert not [p for p in retry_parent.iterdir() if p.is_dir() and ".migrate." in p.name]

        init_state_dir(retry_state, retry_legacy)
        assert json.loads((retry_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
            "2025-12-31": {"down": 100, "up": 200, "total": 300}
        }

        # Symlinked migration lock fails closed with ELOOP
        symlink_lock_parent = tmp_path / "symlink_lock_parent"
        symlink_lock_parent.mkdir(mode=0o700)
        (symlink_lock_parent / ".theju-bot.bandwidth.migrate.lock").symlink_to(outside_file)
        lock_symlink_rejected = False
        try:
            init_state_dir(symlink_lock_parent / "theju-bot.bandwidth", retry_legacy)
        except OSError as exc:
            lock_symlink_rejected = exc.errno == errno.ELOOP
        assert lock_symlink_rejected is True
        assert not os.path.lexists(symlink_lock_parent / "theju-bot.bandwidth")
        assert stat.S_IMODE(outside_file.stat().st_mode) == 0o644

        # Unreadable legacy files/dirs fail closed without publishing partial STATE_DIR, and retry succeeds
        if os.geteuid() != 0:
            unreadable_cases = (
                ("unreadable_stats", "stats.json", 0o000),
                ("unreadable_nested_file", "nested/extra.json", 0o000),
                ("unreadable_nested_dir", "nested", 0o000),
            )
            for case_name, target_rel, bad_mode in unreadable_cases:
                case_parent = tmp_path / case_name
                case_legacy = case_parent / "bandwhich-usage"
                case_nested = case_legacy / "nested"
                case_nested.mkdir(parents=True, mode=0o700)
                (case_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
                (case_nested / "extra.json").write_text('{"nested": true}', encoding="utf-8")
                case_state = case_parent / "theju-bot.bandwidth"

                bad_target = case_legacy / target_rel
                restore_mode = 0o700 if bad_target.is_dir() else 0o600
                os.chmod(bad_target, bad_mode)
                failed_unreadable = False
                try:
                    init_state_dir(case_state, case_legacy)
                except OSError:
                    failed_unreadable = True
                finally:
                    os.chmod(bad_target, restore_mode)
                assert failed_unreadable is True, case_name
                assert not os.path.lexists(case_state), case_name
                assert not [p for p in case_parent.iterdir() if p.is_dir() and ".migrate." in p.name]

                init_state_dir(case_state, case_legacy)
                assert (case_state / MIGRATION_MARKER).is_file()
                assert stat.S_IMODE((case_state / MIGRATION_MARKER).stat().st_mode) == 0o600
                assert json.loads((case_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
                    "2025-12-31": {"down": 100, "up": 200, "total": 300}
                }
                assert (case_state / "nested" / "extra.json").read_text(encoding="utf-8") == '{"nested": true}'

        # Symlinked legacy stats.json fails closed without publishing STATE_DIR
        sym_stats_parent = tmp_path / "sym_stats_parent"
        sym_stats_legacy = sym_stats_parent / "bandwhich-usage"
        sym_stats_legacy.mkdir(parents=True, mode=0o700)
        (sym_stats_legacy / "stats.json").symlink_to(outside_file)
        sym_stats_state = sym_stats_parent / "theju-bot.bandwidth"
        sym_stats_rejected = False
        try:
            init_state_dir(sym_stats_state, sym_stats_legacy)
        except OSError as exc:
            sym_stats_rejected = exc.errno == errno.ELOOP
        assert sym_stats_rejected is True
        assert not os.path.lexists(sym_stats_state)

        # Partial STATE_DIR left by earlier versions recovers missing/placeholder legacy state safely
        partial_empty_parent = tmp_path / "partial_empty"
        partial_empty_legacy = partial_empty_parent / "bandwhich-usage"
        partial_empty_state = partial_empty_parent / "theju-bot.bandwidth"
        (partial_empty_legacy / "nested").mkdir(parents=True, mode=0o700)
        partial_empty_state.mkdir(parents=True, mode=0o700)
        (partial_empty_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        (partial_empty_legacy / "config.json").write_text('{"unit": "MB"}', encoding="utf-8")
        (partial_empty_legacy / "nested" / "extra.json").write_text('{"nested": true}', encoding="utf-8")
        (partial_empty_state / "config.json").write_text('{"unit": "KB"}', encoding="utf-8")
        (partial_empty_state / "daemon.lock").write_text("99999\n", encoding="utf-8")

        if os.geteuid() != 0:
            os.chmod(partial_empty_legacy / "stats.json", 0o000)
            recovery_blocked = False
            try:
                init_state_dir(partial_empty_state, partial_empty_legacy)
            except OSError:
                recovery_blocked = True
            finally:
                os.chmod(partial_empty_legacy / "stats.json", 0o600)
            assert recovery_blocked is True
            assert not (partial_empty_state / MIGRATION_MARKER).exists()
            assert not (partial_empty_state / "stats.json").exists()

        init_state_dir(partial_empty_state, partial_empty_legacy)
        assert (partial_empty_state / MIGRATION_MARKER).is_file()
        assert json.loads((partial_empty_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
            "2025-12-31": {"down": 100, "up": 200, "total": 300}
        }
        assert (partial_empty_state / "config.json").read_text(encoding="utf-8") == '{"unit": "KB"}'
        assert (partial_empty_state / "daemon.lock").read_text(encoding="utf-8") == "99999\n"
        assert (partial_empty_state / "nested" / "extra.json").read_text(encoding="utf-8") == '{"nested": true}'

        # Partial STATE_DIR with zero-default or truncated stats.json from earlier partial run also recovers
        for bad_stats_content in (
            "",
            json.dumps({"date": get_today_str(), "today_down": 0, "today_up": 0, "apps": {}, "history": {}}),
        ):
            ph_parent = tmp_path / ("ph_empty" if bad_stats_content == "" else "ph_zero")
            ph_legacy = ph_parent / "bandwhich-usage"
            ph_state = ph_parent / "theju-bot.bandwidth"
            ph_legacy.mkdir(parents=True, mode=0o700)
            ph_state.mkdir(parents=True, mode=0o700)
            (ph_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
            (ph_state / "stats.json").write_text(bad_stats_content, encoding="utf-8")
            init_state_dir(ph_state, ph_legacy)
            assert (ph_state / MIGRATION_MARKER).is_file()
            assert json.loads((ph_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
                "2025-12-31": {"down": 100, "up": 200, "total": 300}
            }

        # Existing nonzero stats.json preserves current counters & apps while importing missing legacy dates
        preserve_parent = tmp_path / "preserve_existing"
        preserve_legacy = preserve_parent / "bandwhich-usage"
        preserve_state = preserve_parent / "theju-bot.bandwidth"
        preserve_legacy.mkdir(parents=True, mode=0o700)
        preserve_state.mkdir(parents=True, mode=0o700)
        older_active_legacy = {
            "date": "2026-01-01",
            "today_down": 555,
            "today_up": 66,
            "apps": {"firefox": {"down": 555, "up": 66}},
            "history": {"2025-12-31": {"down": 100, "up": 200, "total": 300}},
        }
        (preserve_legacy / "stats.json").write_text(json.dumps(older_active_legacy), encoding="utf-8")
        newer_payload = {
            "date": get_today_str(),
            "today_down": 9999,
            "today_up": 111,
            "apps": {"curl": {"down": 9999, "up": 111}},
            "history": {},
        }
        (preserve_state / "stats.json").write_text(json.dumps(newer_payload), encoding="utf-8")
        init_state_dir(preserve_state, preserve_legacy)
        assert (preserve_state / MIGRATION_MARKER).is_file()
        merged_preserve = json.loads((preserve_state / "stats.json").read_text(encoding="utf-8"))
        assert merged_preserve["today_down"] == 9999
        assert merged_preserve["today_up"] == 111
        assert merged_preserve["apps"] == {"curl": {"down": 9999, "up": 111}}
        assert merged_preserve["history"] == {
            "2025-12-31": {"down": 100, "up": 200, "total": 300},
            "2026-01-01": {"down": 555, "up": 66, "total": 621},
        }

        # Bounded recovery reads reject oversized stats.json without OOM and preserve both files
        limit_dir = tmp_path / "bounded_read"
        limit_dir.mkdir(mode=0o700)
        (limit_dir / "small.json").write_bytes(b"a" * 32)
        (limit_dir / "big.json").write_bytes(b"b" * 33)
        limit_fd = _open_dir_nofollow(limit_dir)
        try:
            assert len(_read_file_bytes_nofollow("small.json", limit_fd, max_bytes=32)) == 32
            hit_efbig = False
            try:
                _read_file_bytes_nofollow("big.json", limit_fd, max_bytes=32)
            except OSError as exc:
                hit_efbig = exc.errno == errno.EFBIG
            assert hit_efbig is True
        finally:
            os.close(limit_fd)

        for huge_side in ("dst_huge", "src_huge"):
            huge_parent = tmp_path / huge_side
            huge_legacy = huge_parent / "bandwhich-usage"
            huge_state = huge_parent / "theju-bot.bandwidth"
            huge_legacy.mkdir(parents=True, mode=0o700)
            huge_state.mkdir(parents=True, mode=0o700)
            (huge_legacy / "config.json").write_text('{"unit": "MB"}', encoding="utf-8")
            huge_blob = '{"pad": "' + ("x" * MAX_RECOVERY_STATS_BYTES) + '"}'
            if huge_side == "dst_huge":
                (huge_state / "stats.json").write_text(huge_blob, encoding="utf-8")
                (huge_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
                expected_dst_size = (huge_state / "stats.json").stat().st_size
                expected_src_size = (huge_legacy / "stats.json").stat().st_size
            else:
                (huge_state / "stats.json").write_text("", encoding="utf-8")
                (huge_legacy / "stats.json").write_text(huge_blob, encoding="utf-8")
                expected_dst_size = 0
                expected_src_size = (huge_legacy / "stats.json").stat().st_size

            for _attempt in range(2):
                rejected_efbig = False
                try:
                    init_state_dir(huge_state, huge_legacy)
                except OSError as exc:
                    rejected_efbig = exc.errno == errno.EFBIG
                assert rejected_efbig is True, huge_side
                assert not os.path.lexists(huge_state / MIGRATION_MARKER), huge_side
                assert not [p for p in huge_parent.iterdir() if p.is_dir() and ".migrate." in p.name]
                assert (huge_state / "stats.json").stat().st_size == expected_dst_size
                assert (huge_legacy / "stats.json").stat().st_size == expected_src_size

            # Once oversized condition is resolved, later startup retries and completes recovery
            if huge_side == "dst_huge":
                (huge_state / "stats.json").write_text("", encoding="utf-8")
            else:
                (huge_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
            init_state_dir(huge_state, huge_legacy)
            assert (huge_state / MIGRATION_MARKER).is_file()
            assert (huge_state / "config.json").read_text(encoding="utf-8") == '{"unit": "MB"}'
            assert json.loads((huge_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
                "2025-12-31": {"down": 100, "up": 200, "total": 300}
            }

        # Valid populated dst succeeds with separate warning when legacy stats.json exceeds 1 MiB
        valid_dst_parent = tmp_path / "valid_dst_huge_src"
        valid_dst_legacy = valid_dst_parent / "bandwhich-usage"
        valid_dst_state = valid_dst_parent / "theju-bot.bandwidth"
        valid_dst_legacy.mkdir(parents=True, mode=0o700)
        valid_dst_state.mkdir(parents=True, mode=0o700)
        (valid_dst_legacy / "config.json").write_text('{"unit": "MB"}', encoding="utf-8")
        (valid_dst_legacy / "stats.json").write_text('{"pad": "' + ("x" * MAX_RECOVERY_STATS_BYTES) + '"}', encoding="utf-8")
        (valid_dst_state / "stats.json").write_text(json.dumps(newer_payload), encoding="utf-8")
        warn_msg = init_state_dir(valid_dst_state, valid_dst_legacy)
        assert warn_msg == LEGACY_OVERSIZED_WARNING
        assert not os.path.lexists(valid_dst_state / MIGRATION_MARKER)
        assert (valid_dst_state / "config.json").read_text(encoding="utf-8") == '{"unit": "MB"}'
        assert json.loads((valid_dst_state / "stats.json").read_text(encoding="utf-8"))["today_down"] == 9999
        assert (valid_dst_legacy / "stats.json").stat().st_size > MAX_RECOVERY_STATS_BYTES

        # Both populated and zero-usage valid current snapshots succeed and surface warning when legacy >1 MiB
        zero_usage_payload = {
            "date": get_today_str(),
            "today_down": 0,
            "today_up": 0,
            "apps": {},
            "history": {},
            "status": "ok",
        }
        for case_name, initial_state in (("populated", newer_payload), ("zero_usage", zero_usage_payload)):
            huge_cli_home = tmp_path / f"huge_legacy_{case_name}_cli"
            huge_cli_omarchy = huge_cli_home / ".local" / "state" / "omarchy"
            huge_cli_legacy = huge_cli_omarchy / "bandwhich-usage"
            huge_cli_state = huge_cli_omarchy / "theju-bot.bandwidth"
            huge_cli_legacy.mkdir(parents=True, mode=0o700)
            huge_cli_state.mkdir(parents=True, mode=0o700)
            (huge_cli_legacy / "stats.json").write_text('{"pad": "' + ("x" * MAX_RECOVERY_STATS_BYTES) + '"}', encoding="utf-8")
            (huge_cli_state / "stats.json").write_text(json.dumps(initial_state), encoding="utf-8")
            huge_cli_env = os.environ.copy()
            huge_cli_env["HOME"] = str(huge_cli_home)
            expected_down = initial_state["today_down"]

            huge_status_res = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "status"],
                env=huge_cli_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert huge_status_res.returncode == 0, huge_status_res.stderr
            assert LEGACY_OVERSIZED_WARNING in huge_status_res.stderr
            huge_status_json = json.loads(huge_status_res.stdout)
            assert huge_status_json["today_down"] == expected_down
            assert LEGACY_OVERSIZED_WARNING in huge_status_json["warning"]
            assert not os.path.lexists(huge_cli_state / MIGRATION_MARKER)

            huge_daemon_proc = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "daemon"],
                env=huge_cli_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                time.sleep(0.5)
                assert huge_daemon_proc.poll() is None, huge_daemon_proc.stderr.read()
                status_during_daemon = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "status"],
                    env=huge_cli_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                assert status_during_daemon.returncode == 0, status_during_daemon.stderr
                during_json = json.loads(status_during_daemon.stdout)
                assert during_json["today_down"] >= expected_down
                assert LEGACY_OVERSIZED_WARNING in during_json["warning"]
            finally:
                huge_daemon_proc.terminate()
                _d_out, huge_d_err = huge_daemon_proc.communicate(timeout=5)
            assert LEGACY_OVERSIZED_WARNING in huge_d_err
            assert json.loads((huge_cli_state / "stats.json").read_text(encoding="utf-8"))["today_down"] >= expected_down
            assert (huge_cli_legacy / "stats.json").stat().st_size > MAX_RECOVERY_STATS_BYTES

            # Once legacy stats.json is brought under 1 MiB, next startup imports missing dates cleanly and clears warning
            (huge_cli_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
            fixed_status_res = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "status"],
                env=huge_cli_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert fixed_status_res.returncode == 0, fixed_status_res.stderr
            fixed_json = json.loads(fixed_status_res.stdout)
            assert fixed_json["today_down"] >= expected_down
            assert LEGACY_OVERSIZED_WARNING not in fixed_json["warning"]
            assert (huge_cli_state / MIGRATION_MARKER).is_file()
            assert json.loads((huge_cli_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
                "2025-12-31": {"down": 100, "up": 200, "total": 300}
            }

        # Interrupted recovery uses dedicated staging dir without deleting unrelated dotfiles, & retries cleanly
        rec_fail_parent = tmp_path / "recover_interrupted"
        rec_fail_legacy = rec_fail_parent / "bandwhich-usage"
        rec_fail_state = rec_fail_parent / "theju-bot.bandwidth"
        (rec_fail_legacy / "nested").mkdir(parents=True, mode=0o700)
        (rec_fail_state / "nested").mkdir(parents=True, mode=0o700)
        (rec_fail_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        (rec_fail_legacy / "config.json").write_text('{"unit": "MB"}', encoding="utf-8")
        (rec_fail_legacy / "nested" / "extra.json").write_text('{"nested": true}', encoding="utf-8")
        # Unrelated user dotfiles matching old broad patterns must never be deleted
        (rec_fail_state / ".stats.json.recover.keep").write_text("keep-me", encoding="utf-8")
        (rec_fail_state / "nested" / ".custom.recover.note").write_text("keep-nested", encoding="utf-8")

        rec_failed = False
        try:
            init_state_dir(rec_fail_state, rec_fail_legacy, _post_stage_hook=_simulate_failure)
        except RuntimeError:
            rec_failed = True
        assert rec_failed is True
        assert not os.path.lexists(rec_fail_state / "stats.json")
        assert not os.path.lexists(rec_fail_state / "config.json")
        assert not os.path.lexists(rec_fail_state / "nested" / "extra.json")
        assert not os.path.lexists(rec_fail_state / MIGRATION_MARKER)
        assert (rec_fail_state / ".stats.json.recover.keep").read_text(encoding="utf-8") == "keep-me"
        assert (rec_fail_state / "nested" / ".custom.recover.note").read_text(encoding="utf-8") == "keep-nested"
        assert not [p for p in rec_fail_parent.iterdir() if p.is_dir() and ".migrate." in p.name]

        init_state_dir(rec_fail_state, rec_fail_legacy)
        assert (rec_fail_state / MIGRATION_MARKER).is_file()
        assert (rec_fail_state / ".stats.json.recover.keep").read_text(encoding="utf-8") == "keep-me"
        assert (rec_fail_state / "nested" / ".custom.recover.note").read_text(encoding="utf-8") == "keep-nested"
        assert json.loads((rec_fail_state / "stats.json").read_text(encoding="utf-8"))["history"] == {
            "2025-12-31": {"down": 100, "up": 200, "total": 300}
        }
        assert (rec_fail_state / "config.json").read_text(encoding="utf-8") == '{"unit": "MB"}'
        assert (rec_fail_state / "nested" / "extra.json").read_text(encoding="utf-8") == '{"nested": true}'

        # Destination stats saved by running writer during staging are preserved across recovery
        for init_mode in ("missing_dst", "placeholder_dst"):
            race_wr_parent = tmp_path / f"recover_writer_{init_mode}"
            race_wr_legacy = race_wr_parent / "bandwhich-usage"
            race_wr_state = race_wr_parent / "theju-bot.bandwidth"
            race_wr_legacy.mkdir(parents=True, mode=0o700)
            race_wr_state.mkdir(parents=True, mode=0o700)
            (race_wr_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
            (race_wr_legacy / "config.json").write_text('{"unit": "MB"}', encoding="utf-8")
            if init_mode == "placeholder_dst":
                (race_wr_state / "stats.json").write_text("", encoding="utf-8")

            def _simulate_live_writer(_staging, state_dir_path):
                live_fd = _open_dir_nofollow(state_dir_path)
                try:
                    live_state = {
                        "date": get_today_str(),
                        "today_down": 7777,
                        "today_up": 888,
                        "apps": {"curl": {"down": 7777, "up": 888}},
                        "history": {"2026-01-05": {"down": 50, "up": 60, "total": 110}},
                    }
                    save_state(live_state, dir_fd=live_fd)
                finally:
                    os.close(live_fd)

            init_state_dir(race_wr_state, race_wr_legacy, _post_stage_hook=_simulate_live_writer)
            assert (race_wr_state / MIGRATION_MARKER).is_file()
            saved = json.loads((race_wr_state / "stats.json").read_text(encoding="utf-8"))
            assert saved["today_down"] == 7777 and saved["history"] == {
                "2026-01-05": {"down": 50, "up": 60, "total": 110},
                "2025-12-31": {"down": 100, "up": 200, "total": 300},
            }
            assert (race_wr_state / "config.json").read_text(encoding="utf-8") == '{"unit": "MB"}'

        # Cross-process writer lock coordination: external save_state holding .stats.lock before publish is preserved
        xproc_parent = tmp_path / "xproc_writer_coord"
        xproc_legacy = xproc_parent / "bandwhich-usage"
        xproc_state = xproc_parent / "theju-bot.bandwidth"
        xproc_legacy.mkdir(parents=True, mode=0o700)
        xproc_state.mkdir(parents=True, mode=0o700)
        (xproc_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        (xproc_state / "stats.json").write_text("", encoding="utf-8")

        collector_dir_for_xproc = str(Path(__file__).resolve().parent)
        writer_script = (
            "import json, os, sys, time; "
            f"sys.path.insert(0, {collector_dir_for_xproc!r}); "
            "import collector; "
            "from pathlib import Path; "
            f"dfd = collector._open_dir_nofollow(Path({str(xproc_state)!r})); "
            "lfd = collector._open_state_writer_lock(dfd); "
            "print('locked', flush=True); "
            "time.sleep(0.15); "
            "fd = os.open('.writer.tmp', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=dfd); "
            "payload = json.dumps({'date': collector.get_today_str(), 'today_down': 8888, 'today_up': 999, 'apps': {}, 'history': {'2026-01-06': {'down': 80, 'up': 90, 'total': 170}}}); "
            "os.write(fd, payload.encode('utf-8')); "
            "os.fsync(fd); "
            "os.close(fd); "
            "os.replace('.writer.tmp', 'stats.json', src_dir_fd=dfd, dst_dir_fd=dfd); "
            "os.fsync(dfd); "
            "os.close(lfd); "
            "os.close(dfd); "
            "print('saved', flush=True)"
        )
        writer_proc = None

        def _spawn_xproc_writer(_staging, _state_path):
            nonlocal writer_proc
            writer_proc = subprocess.Popen(
                [sys.executable, "-c", writer_script],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            assert writer_proc.stdout.readline().strip() == "locked"

        init_state_dir(xproc_state, xproc_legacy, _post_stage_hook=_spawn_xproc_writer)
        assert writer_proc is not None
        x_out, x_err = writer_proc.communicate(timeout=10)
        assert writer_proc.returncode == 0, x_err
        assert x_out.strip() == "saved"
        assert (xproc_state / MIGRATION_MARKER).is_file()
        xproc_saved = json.loads((xproc_state / "stats.json").read_text(encoding="utf-8"))
        assert xproc_saved["today_down"] == 8888
        assert xproc_saved["history"] == {
            "2026-01-06": {"down": 80, "up": 90, "total": 170},
            "2025-12-31": {"down": 100, "up": 200, "total": 300},
        }

        # Daemon-lock coordination: recovery is deferred while a live daemon holds daemon.lock,
        # and runs cleanly once daemon.lock is held by startup before load_state() resumes collection.
        dlock_parent = tmp_path / "daemon_lock_coord"
        dlock_legacy = dlock_parent / "bandwhich-usage"
        dlock_state = dlock_parent / "theju-bot.bandwidth"
        dlock_legacy.mkdir(parents=True, mode=0o700)
        dlock_state.mkdir(parents=True, mode=0o700)
        (dlock_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")

        dlock_fd_dir = _open_dir_nofollow(dlock_state)
        try:
            held_daemon_fd = acquire_daemon_lock(dir_fd=dlock_fd_dir)
            assert held_daemon_fd is not None
            try:
                # Simulate status startup while active daemon still holds daemon.lock
                init_state_dir(dlock_state, dlock_legacy)
                assert not os.path.lexists(dlock_state / MIGRATION_MARKER)
                assert not os.path.lexists(dlock_state / "stats.json")

                # Active daemon saves an all-zero tick on its old in-memory state before exiting
                save_state(
                    {"date": get_today_str(), "today_down": 0, "today_up": 0, "apps": {}, "history": {}},
                    dir_fd=dlock_fd_dir,
                )
            finally:
                os.close(held_daemon_fd)

            # Next daemon startup acquires daemon.lock, recovers under held lock, then loads recovered state
            new_daemon_fd = acquire_daemon_lock(dir_fd=dlock_fd_dir)
            assert new_daemon_fd is not None
            try:
                init_state_dir(dlock_state, dlock_legacy, _held_daemon_lock_fd=new_daemon_fd)
                assert (dlock_state / MIGRATION_MARKER).is_file()
                resumed_state = load_state(dir_fd=dlock_fd_dir)
                assert resumed_state["history"] == {"2025-12-31": {"down": 100, "up": 200, "total": 300}}
                assert resumed_state["apps"] == {"curl": {"down": 4242, "up": 1337}}
            finally:
                os.close(new_daemon_fd)
        finally:
            os.close(dlock_fd_dir)

        # Ordinary nonzero counters saved by old collector before exit are preserved + missing legacy dates imported
        dlock_nz_parent = tmp_path / "daemon_lock_nonzero_exit"
        dlock_nz_legacy = dlock_nz_parent / "bandwhich-usage"
        dlock_nz_state = dlock_nz_parent / "theju-bot.bandwidth"
        dlock_nz_legacy.mkdir(parents=True, mode=0o700)
        dlock_nz_state.mkdir(parents=True, mode=0o700)
        (dlock_nz_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        dlock_nz_dfd = _open_dir_nofollow(dlock_nz_state)
        try:
            old_dfd_lock = acquire_daemon_lock(dir_fd=dlock_nz_dfd)
            assert old_dfd_lock is not None
            try:
                init_state_dir(dlock_nz_state, dlock_nz_legacy)
                assert not os.path.lexists(dlock_nz_state / MIGRATION_MARKER)
                save_state(
                    {
                        "date": get_today_str(),
                        "today_down": 555,
                        "today_up": 77,
                        "apps": {"zen-bin": {"down": 555, "up": 77}},
                        "history": {},
                    },
                    dir_fd=dlock_nz_dfd,
                )
            finally:
                os.close(old_dfd_lock)

            next_dfd_lock = acquire_daemon_lock(dir_fd=dlock_nz_dfd)
            assert next_dfd_lock is not None
            try:
                init_state_dir(dlock_nz_state, dlock_nz_legacy, _held_daemon_lock_fd=next_dfd_lock)
                assert (dlock_nz_state / MIGRATION_MARKER).is_file()
                nz_state = load_state(dir_fd=dlock_nz_dfd)
                assert nz_state["today_down"] == 555 and nz_state["today_up"] == 77
                assert nz_state["apps"] == {"zen-bin": {"down": 555, "up": 77}}
                assert nz_state["history"] == {"2025-12-31": {"down": 100, "up": 200, "total": 300}}
            finally:
                os.close(next_dfd_lock)
        finally:
            os.close(dlock_nz_dfd)

        # End-to-end run_daemon CLI test when recovery was blocked by an active daemon and then restarted
        dcli_home = tmp_path / "daemon_cli_recovery"
        dcli_omarchy = dcli_home / ".local" / "state" / "omarchy"
        dcli_legacy = dcli_omarchy / "bandwhich-usage"
        dcli_state = dcli_omarchy / "theju-bot.bandwidth"
        dcli_legacy.mkdir(parents=True, mode=0o700)
        dcli_state.mkdir(parents=True, mode=0o700)
        (dcli_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        (dcli_state / "stats.json").write_text(
            json.dumps({"date": get_today_str(), "today_down": 0, "today_up": 0, "apps": {}, "history": {}}),
            encoding="utf-8",
        )
        dcli_env = os.environ.copy()
        dcli_env["HOME"] = str(dcli_home)

        dcli_dfd = _open_dir_nofollow(dcli_state)
        try:
            blocking_dlock = acquire_daemon_lock(dir_fd=dcli_dfd)
            assert blocking_dlock is not None
            try:
                cli_status_while_locked = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "status"],
                    env=dcli_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                assert cli_status_while_locked.returncode == 0, cli_status_while_locked.stderr
                assert not os.path.lexists(dcli_state / MIGRATION_MARKER)
            finally:
                os.close(blocking_dlock)
        finally:
            os.close(dcli_dfd)

        cli_daemon_proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "daemon"],
            env=dcli_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and not (dcli_state / MIGRATION_MARKER).exists():
                time.sleep(0.05)
            assert (dcli_state / MIGRATION_MARKER).is_file()
        finally:
            cli_daemon_proc.terminate()
            cli_daemon_proc.communicate(timeout=5)

        final_cli_state = json.loads((dcli_state / "stats.json").read_text(encoding="utf-8"))
        assert final_cli_state["history"] == {"2025-12-31": {"down": 100, "up": 200, "total": 300}}
        assert final_cli_state["apps"] == {"curl": {"down": 4242, "up": 1337}}

        # Cross-process concurrent migration race tests:
        # 1) Concurrent init_state_dir + ensure_state_dir_fd (daemon/status startup)
        # 2) Direct ensure_state_dir_fd while migration is staging
        for mode in ("init_and_fd", "fd_only"):
            conc_home = tmp_path / f"conc_{mode}"
            conc_omarchy = conc_home / ".local" / "state" / "omarchy"
            conc_legacy = conc_omarchy / "bandwhich-usage"
            conc_state = conc_omarchy / "theju-bot.bandwidth"
            conc_legacy.mkdir(parents=True, mode=0o700)
            (conc_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")

            racer_procs = []
            collector_dir = str(Path(__file__).resolve().parent)
            if mode == "init_and_fd":
                racer_code = (
                    "import json, os, sys; "
                    f"sys.path.insert(0, {collector_dir!r}); "
                    "import collector; "
                    "from pathlib import Path; "
                    f"s = Path({str(conc_state)!r}); "
                    f"l = Path({str(conc_legacy)!r}); "
                    "print('waiting', flush=True); "
                    "collector.init_state_dir(s, l); "
                    "fd = collector.ensure_state_dir_fd(s); "
                    "st = collector.load_state(dir_fd=fd); "
                    "os.close(fd); "
                    "print(json.dumps(st), flush=True)"
                )
            else:
                racer_code = (
                    "import json, os, sys; "
                    f"sys.path.insert(0, {collector_dir!r}); "
                    "import collector; "
                    "from pathlib import Path; "
                    f"s = Path({str(conc_state)!r}); "
                    "print('waiting', flush=True); "
                    "fd = collector.ensure_state_dir_fd(s); "
                    "st = collector.load_state(dir_fd=fd); "
                    "os.close(fd); "
                    "print(json.dumps(st), flush=True)"
                )

            def _spawn_concurrent_caller(_staging_dir, state_path):
                assert not os.path.lexists(state_path)
                proc = subprocess.Popen(
                    [sys.executable, "-c", racer_code],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                racer_procs.append(proc)
                ready_line = proc.stdout.readline().strip()
                assert ready_line == "waiting"
                time.sleep(0.15)
                assert proc.poll() is None
                assert not os.path.lexists(state_path)

            init_state_dir(conc_state, conc_legacy, _post_stage_hook=_spawn_concurrent_caller)
            assert len(racer_procs) == 1
            out, err = racer_procs[0].communicate(timeout=10)
            assert racer_procs[0].returncode == 0, err
            racer_state = json.loads(out.strip())
            assert racer_state["today_down"] == 4242
            assert racer_state["today_up"] == 1337
            assert racer_state["history"] == {"2025-12-31": {"down": 100, "up": 200, "total": 300}}
            assert stat.S_IMODE((conc_omarchy / f".{conc_state.name}.migrate.lock").stat().st_mode) == 0o600
            assert not [p for p in conc_omarchy.iterdir() if p.is_dir() and ".migrate." in p.name]

        # dir_fd runtime I/O, symlink rejection inside state dir, save_state atomicity, & corrupt quarantine
        io_state_dir = tmp_path / "io_state" / "theju-bot.bandwidth"
        dfd = ensure_state_dir_fd(io_state_dir)
        try:
            assert stat.S_IMODE(io_state_dir.stat().st_mode) == 0o700
            sample_state = {
                "date": get_today_str(),
                "today_down": 1234,
                "today_up": 567,
                "apps": {
                    "language_server": {"down": 100, "up": 50},
                    "v2raya_core": {"down": 999, "up": 999},
                    "<UNKNOWN>": {"down": 50, "up": 50},
                    "curl": {"down": 300, "up": 100},
                },
                "history": {"2026-01-01": {"down": 10, "up": 20, "total": 30}},
                "status": "ok",
                "current_up_bps": 10,
                "current_down_bps": 20,
                "current_rates": {"curl": {"up": 10, "down": 20}},
                "last_tick_time": time.time(),
            }
            save_state(sample_state, dir_fd=dfd)
            assert stat.S_IMODE((io_state_dir / "stats.json").stat().st_mode) == 0o600
            assert not [p for p in io_state_dir.iterdir() if p.name.startswith(".stats.json.tmp.")]
            loaded = load_state(dir_fd=dfd)
            assert loaded["today_down"] == 1234
            assert "v2raya_core" not in loaded["apps"]
            assert "<UNKNOWN>" not in loaded["apps"]
            assert loaded["apps"]["antigravity"] == {"down": 100, "up": 50}
            payload = build_status_payload(loaded)
            assert payload["status"] == "ok" and payload["total"] == 1801

            # Corrupt JSON and schema corruption are quarantined without losing evidence
            for corrupt_payload in ('{"date": "2026-01-01", ', '[]', '{}', '{"date": "2026-01-01", "apps": "bad"}', '{"date": "2026-01-01", "today_down": true}'):
                (io_state_dir / "stats.json").write_text(corrupt_payload, encoding="utf-8")
                recovered = load_state(dir_fd=dfd)
                assert recovered["today_down"] == 0 and recovered["apps"] == {}
                assert not (io_state_dir / "stats.json").exists()
            corrupt_files = sorted(p for p in io_state_dir.iterdir() if p.name.startswith("stats.json.corrupt."))
            assert len(corrupt_files) == 5

            # Malformed nested values passed directly to build_status_payload never crash
            fallback_payload = build_status_payload({"date": "not-a-date", "apps": {"curl": "bad"}})
            assert fallback_payload["today_down"] == 0

            # Symlinked stats.json / daemon.lock / bandwhich_err.log fail closed
            (io_state_dir / "stats.json").symlink_to(outside_file)
            symlink_load_rejected = False
            try:
                load_state(dir_fd=dfd)
            except OSError as exc:
                symlink_load_rejected = exc.errno == errno.ELOOP
            assert symlink_load_rejected is True

            (io_state_dir / "bandwhich_err.log").symlink_to(outside_file)
            symlink_err_rejected = False
            try:
                _read_err_log(dfd)
            except OSError as exc:
                symlink_err_rejected = exc.errno == errno.ELOOP
            assert symlink_err_rejected is True
            (io_state_dir / "bandwhich_err.log").unlink()

            # Popen error cleanup: verify err_f FD is never leaked
            fd_dir = Path("/proc/self/fd")
            before_fds = len(list(fd_dir.iterdir()))

            def _failing_popen(*args, **kwargs):
                raise OSError(errno.ENOENT, "mock popen failure")

            for _ in range(5):
                try:
                    _spawn_bandwhich("/usr/bin/bandwhich", dfd, popen_fn=_failing_popen)
                except OSError:
                    pass
            after_fds = len(list(fd_dir.iterdir()))
            assert after_fds == before_fds

            # Capped err_log read & bounded write
            (io_state_dir / "bandwhich_err.log").write_text("A" * (MAX_ERR_LOG_BYTES + 1024), encoding="utf-8")
            capped = _read_err_log(dfd)
            assert len(capped) == MAX_ERR_LOG_BYTES
            (io_state_dir / "bandwhich_err.log").unlink()

            written = 0
            for _ in range(10):
                written = _append_err_log_bounded(dfd, b"E" * 16384, written)
            assert written == MAX_ERR_LOG_BYTES
            assert (io_state_dir / "bandwhich_err.log").stat().st_size == MAX_ERR_LOG_BYTES

            # Bounded stdout line splitting drops oversized incomplete lines and recovers on newline
            stream_state = {"buf": b"", "discarding": False}
            assert _consume_stdout_bytes(stream_state, b"part1 ", max_line_bytes=32) == []
            assert _consume_stdout_bytes(stream_state, b"part2\nnext\n", max_line_bytes=32) == [b"part1 part2", b"next"]
            assert _consume_stdout_bytes(stream_state, b"X" * 40, max_line_bytes=32) == []
            assert stream_state["discarding"] is True and stream_state["buf"] == b""
            assert _consume_stdout_bytes(stream_state, b"more_oversized\nok\n", max_line_bytes=32) == [b"ok"]
            assert _consume_stdout_bytes(stream_state, b"Y" * 50 + b"\nafter\n", max_line_bytes=32) == [b"after"]

            # Oversized stats.json is quarantined during load_state
            (io_state_dir / "stats.json").unlink(missing_ok=True)
            (io_state_dir / "stats.json").write_bytes(b"{" + b" " * (MAX_RECOVERY_STATS_BYTES + 16))
            recovered_oversized = load_state(dir_fd=dfd)
            assert recovered_oversized["today_down"] == 0
            assert not (io_state_dir / "stats.json").exists()

            # Migration staging enforces per-file and total byte limits
            huge_parent_fd = _open_dir_nofollow(tmp_path)
            try:
                huge_src = tmp_path / "huge_legacy_src"
                huge_src.mkdir()
                (huge_src / "big.bin").write_bytes(b"Z" * (MAX_MIGRATION_FILE_BYTES + 1))
                huge_rejected = False
                try:
                    _stage_legacy_tree(huge_src, tmp_path / "huge_legacy_dst", huge_parent_fd)
                except OSError as exc:
                    huge_rejected = exc.errno == errno.EFBIG
                assert huge_rejected is True

                total_src = tmp_path / "total_legacy_src"
                total_src.mkdir()
                for idx in range(9):
                    (total_src / f"chunk_{idx}.bin").write_bytes(b"T" * MAX_MIGRATION_FILE_BYTES)
                total_rejected = False
                try:
                    _stage_legacy_tree(total_src, tmp_path / "total_legacy_dst", huge_parent_fd)
                except OSError as exc:
                    total_rejected = exc.errno == errno.EFBIG
                assert total_rejected is True
            finally:
                os.close(huge_parent_fd)

            # acquire_daemon_lock closes lock_fd when flock fails
            lock_fd1 = acquire_daemon_lock(dir_fd=dfd)
            assert lock_fd1 is not None
            before_lock_fds = len(list(fd_dir.iterdir()))
            assert acquire_daemon_lock(dir_fd=dfd) is None
            after_lock_fds = len(list(fd_dir.iterdir()))
            assert after_lock_fds == before_lock_fds
            os.close(lock_fd1)
        finally:
            os.close(dfd)

        # Trusted binary validation & check_bandwhich error propagation
        user_bin = tmp_path / "bandwhich"
        user_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(user_bin, 0o755)
        assert resolve_bandwhich_binary(candidates=(str(user_bin),)) is None  # st_uid != 0

        linked_bin = tmp_path / "linked_bandwhich"
        linked_bin.symlink_to(user_bin)

        def _mock_stat_factory(mode, uid=0):
            return lambda _p: os.stat_result((mode, 1, 1, 1, uid, 0, 100, 0, 0, 0))

        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=0)) == "/trusted/bw"
        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFREG | 0o750, uid=0)) == "/trusted/bw"
        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFREG | 0o775, uid=0)) is None
        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFREG | 0o757, uid=0)) is None
        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFLNK | 0o777, uid=0)) is None
        assert resolve_bandwhich_binary(candidates=("/trusted/bw",), stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=1000)) is None

        class _ProcRes:
            def __init__(self, returncode, stderr=""):
                self.returncode = returncode
                self.stderr = stderr

        ok_perm, et_perm, em_perm = check_bandwhich(
            probe=True,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=0),
            run_fn=lambda *a, **kw: _ProcRes(1, "Insufficient permissions"),
        )
        assert ok_perm is False and et_perm == "permission"
        assert "which bandwhich" not in em_perm
        assert "groupadd -f bandwhich" in em_perm
        assert "chown root:bandwhich /trusted/bw" in em_perm
        assert "chmod 750 /trusted/bw" in em_perm
        assert "setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' /trusted/bw" in em_perm
        assert "sudo setfacl -b /trusted/bw &&" in em_perm
        assert "|| true" not in em_perm
        assert em_perm.index("setfacl -b /trusted/bw") < em_perm.index("chmod 750 /trusted/bw") < em_perm.index("setcap ")
        assert build_status_payload({}, binary_path="/usr/bin/bandwhich")["binary_path"] == "/usr/bin/bandwhich"

        class _GrEnt:
            def __init__(self, name):
                self.gr_name = name

        def _grgid_mock(gid):
            if gid == 999:
                return _GrEnt("bandwhich")
            if gid == 100:
                return _GrEnt("users")
            if gid == 0:
                return _GrEnt("root")
            raise KeyError(gid)

        def _mock_stat_gid_factory(mode, uid=0, gid=0):
            return lambda _p: os.stat_result((mode, 1, 1, 1, uid, gid, 100, 0, 0, 0))

        def _pack_acl(entries):
            return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", tag, perm, eid) for tag, perm, eid in entries)

        # Broad grant detection: 0o755, non-bandwhich group, or POSIX ACL with caps/setuid must flag warning
        ok_broad, et_broad, em_broad = check_bandwhich(
            probe=True,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=0),
            run_fn=lambda *a, **kw: _ProcRes(0, ""),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else b"",
            grgid_fn=_grgid_mock,
        )
        assert ok_broad is True and et_broad == "warning"
        assert "sudo setfacl -b /trusted/bw &&" in em_broad
        assert "|| true" not in em_broad
        assert "chmod 750 /trusted/bw" in em_broad
        assert "setcap 'cap_sys_ptrace,cap_dac_read_search,cap_net_raw,cap_net_admin+ep' /trusted/bw" in em_broad
        assert em_broad.index("setfacl -b /trusted/bw") < em_broad.index("chmod 750 /trusted/bw") < em_broad.index("setcap ")

        ok_broad_grp, et_broad_grp, em_broad_grp = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=100),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else b"",
            grgid_fn=_grgid_mock,
        )
        assert ok_broad_grp is True and et_broad_grp == "warning" and "setcap " in em_broad_grp

        acl_user_grant = _pack_acl([(1, 7, 0xFFFFFFFF), (2, 5, 1000), (4, 5, 0xFFFFFFFF), (16, 5, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)])
        ok_broad_acl_user, et_broad_acl_user, _ = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else acl_user_grant,
            grgid_fn=_grgid_mock,
        )
        assert ok_broad_acl_user is True and et_broad_acl_user == "warning"

        acl_grp_grant = _pack_acl([(1, 7, 0xFFFFFFFF), (4, 5, 0xFFFFFFFF), (8, 5, 100), (16, 5, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)])
        ok_broad_acl_grp, et_broad_acl_grp, _ = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else acl_grp_grant,
            grgid_fn=_grgid_mock,
        )
        assert ok_broad_acl_grp is True and et_broad_acl_grp == "warning"

        acl_bw_only = _pack_acl([(1, 7, 0xFFFFFFFF), (4, 5, 0xFFFFFFFF), (8, 5, 999), (16, 5, 0xFFFFFFFF), (32, 0, 0xFFFFFFFF)])
        ok_restricted_acl, et_restricted_acl, em_restricted_acl = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else acl_bw_only,
            grgid_fn=_grgid_mock,
        )
        assert ok_restricted_acl is True and et_restricted_acl == "" and em_restricted_acl == ""

        ok_broad_ro, et_broad_ro, _ = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=0),
            xattr_fn=lambda _p, _attr: b"\x01\x00\x00\x02",
        )
        assert ok_broad_ro is True and et_broad_ro == "warning"

        ok_restricted, et_restricted, em_restricted = check_bandwhich(
            probe=True,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            run_fn=lambda *a, **kw: _ProcRes(0, ""),
            xattr_fn=lambda _p, _attr: b"\x01\x00\x00\x02",
            grgid_fn=_grgid_mock,
        )
        assert ok_restricted is True and et_restricted == "" and em_restricted == ""

        ok_suid_broad, et_suid_broad, _ = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_factory(stat.S_IFREG | 0o4755, uid=0),
            xattr_fn=lambda _p, _attr: b"",
        )
        assert ok_suid_broad is True and et_suid_broad == "warning"

        warn_payload = build_status_payload({}, ok=True, warning=em_broad, broad_capability_grant=True, binary_path="/trusted/bw")
        assert warn_payload["status"] == "warning" and warn_payload["broad_capability_grant"] is True

        ok_err, et_err, em_err = check_bandwhich(
            probe=True,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_factory(stat.S_IFREG | 0o755, uid=0),
            run_fn=lambda *a, **kw: _ProcRes(2, "fatal crash"),
        )
        assert ok_err is False and et_err == "error" and "fatal crash" in em_err

        # Non-executable restricted binary (e.g. group added in DB but session not relogged) surfaces 'permission'
        ok_eacces_ro, et_eacces_ro, em_eacces_ro = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            access_fn=lambda _p, _m: False,
            grgid_fn=_grgid_mock,
        )
        assert ok_eacces_ro is False and et_eacces_ro == "permission" and "bandwhich" in em_eacces_ro

        def _raise_eacces(*args, **kwargs):
            raise PermissionError(errno.EACCES, "Permission denied", "/trusted/bw")

        ok_eacces_probe, et_eacces_probe, em_eacces_probe = check_bandwhich(
            probe=True,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            run_fn=_raise_eacces,
            access_fn=lambda _p, _m: True,
            grgid_fn=_grgid_mock,
            grnam_fn=lambda _name: type("Gr", (), {"gr_gid": 999, "gr_mem": []})(),
        )
        assert ok_eacces_probe is False and et_eacces_probe == "permission" and "setcap" in em_eacces_probe

        # When /etc/group already contains the user and /usr/bin/bandwhich is restricted with caps,
        # EACCES surfaces 'group_reload' rather than asking to re-run setcap/chown.
        ok_reload, et_reload, em_reload = check_bandwhich(
            probe=False,
            candidates=("/trusted/bw",),
            stat_fn=_mock_stat_gid_factory(stat.S_IFREG | 0o750, uid=0, gid=999),
            xattr_fn=lambda _p, attr: b"\x01\x00\x00\x02" if attr == "security.capability" else b"",
            access_fn=lambda _p, _m: False,
            grgid_fn=_grgid_mock,
            grnam_fn=lambda _name: type("Gr", (), {"gr_gid": 999, "gr_mem": ["alice"]})(),
            getgroups_fn=lambda: [1000],
            pwuid_fn=lambda _uid: type("Pw", (), {"pw_name": "alice"})(),
        )
        assert ok_reload is False and et_reload == "group_reload" and "Reboot" in em_reload

        ok_none, et_none, _ = check_bandwhich(probe=True, candidates=(str(user_bin),))
        assert ok_none is False and et_none == "not_installed"

        # Importing collector and running status with symlinked state dir must fail closed and never touch real HOME
        isolated_home = tmp_path / "isolated_home"
        isolated_home.mkdir()
        iso_env = os.environ.copy()
        iso_env["HOME"] = str(isolated_home)
        import_res = subprocess.run(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(Path(__file__).resolve().parent)!r}); import collector"],
            env=iso_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert import_res.returncode == 0
        assert not (isolated_home / ".local").exists()

        symlinked_state_parent = isolated_home / ".local" / "state" / "omarchy"
        symlinked_state_parent.parent.mkdir(parents=True)
        symlinked_state_parent.symlink_to(outside_dir)
        fail_status = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "status"],
            env=iso_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert fail_status.returncode != 0
        assert "Refusing insecure state directory" in fail_status.stderr
        assert not (outside_dir / "theju-bot.bandwidth").exists()

        fail_daemon = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "daemon"],
            env=iso_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert fail_daemon.returncode != 0
        assert "Refusing insecure state directory" in fail_daemon.stderr
        assert not (outside_dir / "theju-bot.bandwidth").exists()

        # Unreadable legacy stats.json via CLI status/daemon fails without masking legacy state, then recovers
        cli_home = tmp_path / "cli_migration_home"
        cli_omarchy = cli_home / ".local" / "state" / "omarchy"
        cli_legacy = cli_omarchy / "bandwhich-usage"
        cli_state = cli_omarchy / "theju-bot.bandwidth"
        cli_legacy.mkdir(parents=True, mode=0o700)
        (cli_legacy / "stats.json").write_text(json.dumps(legacy_payload), encoding="utf-8")
        cli_env = os.environ.copy()
        cli_env["HOME"] = str(cli_home)
        if os.geteuid() != 0:
            os.chmod(cli_legacy / "stats.json", 0o000)
            try:
                blocked_status = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "status"],
                    env=cli_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            finally:
                os.chmod(cli_legacy / "stats.json", 0o600)
            assert blocked_status.returncode != 0
            assert not os.path.lexists(cli_state)

        recovered_status = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "status"],
            env=cli_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert recovered_status.returncode == 0, recovered_status.stderr
        cli_payload = json.loads(recovered_status.stdout)
        assert cli_payload["today_down"] == 4242 and cli_payload["today_up"] == 1337
        assert len(cli_payload["days"]) >= 2

        # _reap_process(wait_for_exit=True) preserves child's real non-zero exit code after EOF
        short_proc = subprocess.Popen(
            [sys.executable, "-c", "import sys, time; sys.stdout.close(); time.sleep(0.05); sys.exit(7)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert short_proc.stdout.read() == b""
        _reap_process(short_proc, wait_for_exit=True)
        assert short_proc.returncode == 7

        # Test _sanitize_proc_text control-char stripping, length bounding, and markup-shaped strings
        assert _sanitize_proc_text("hello\x00world\x1b[31m\n\r\t\x7f!") == "helloworld[31m!"
        assert len(_sanitize_proc_text("a" * 500)) == MAX_PROC_FIELD_LEN
        assert _sanitize_proc_text("<img src=x onerror=alert(1)>\x07") == "<img src=x onerror=alert(1)>"
        assert _sanitize_proc_text(None) == ""

        # Test _parse_cgroup_unit for systemd scopes, services, Flatpak scopes, and control chars
        assert (
            _parse_cgroup_unit("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-antigravity-196266.scope\n")
            == "app-antigravity-196266.scope"
        )
        assert _parse_cgroup_unit("0::/system.slice/NetworkManager.service\n") == "NetworkManager.service"
        assert (
            _parse_cgroup_unit("0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-flatpak-org.mozilla.firefox-12345.scope\n")
            == "org.mozilla.firefox"
        )
        assert _parse_cgroup_unit("0::/user.slice/bad\x00unit\x1f.service\n") == "badunit.service"
        assert _parse_cgroup_unit("") == ""

        # Test _collect_proc_metadata with mocked /proc, stat, readlink, and pwuid
        fake_proc = tmp_path / "fake_proc"
        (fake_proc / "101").mkdir(parents=True)
        (fake_proc / "101" / "comm").write_text("language_server\n", encoding="utf-8")
        (fake_proc / "101" / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/app.slice/app-antigravity-101.scope\n",
            encoding="utf-8",
        )
        (fake_proc / "101" / "cmdline").write_text("antigravity\x00--token=SECRET_SHOULD_NOT_LEAK\x00", encoding="utf-8")

        (fake_proc / "202").mkdir(parents=True)
        (fake_proc / "202" / "comm").write_text("language_server\n", encoding="utf-8")

        (fake_proc / "303").mkdir(parents=True)
        (fake_proc / "303" / "comm").write_text("zen-bin\n", encoding="utf-8")
        (fake_proc / "303" / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/app.slice/app-flatpak-app.zen_browser.zen-303.scope\n",
            encoding="utf-8",
        )

        (fake_proc / "404").mkdir(parents=True)
        (fake_proc / "404" / "comm").write_text("vanished\n", encoding="utf-8")

        (fake_proc / "505").mkdir(parents=True)
        (fake_proc / "505" / "comm").write_text("locked\n", encoding="utf-8")

        class _FakeStat:
            def __init__(self, uid):
                self.st_uid = uid

        class _FakePw:
            def __init__(self, name):
                self.pw_name = name

        def _fake_stat(p):
            pid_str = Path(p).name
            if pid_str in ("101", "202"):
                return _FakeStat(1000)
            if pid_str == "303":
                return _FakeStat(2000)
            if pid_str == "404":
                raise ProcessLookupError("process exited")
            if pid_str == "505":
                raise PermissionError("permission denied")
            raise FileNotFoundError(p)

        def _fake_readlink(p):
            pid_str = Path(p).parent.name
            if pid_str == "101":
                return "/opt/antigravity/language_server (deleted)"
            if pid_str == "303":
                return "/usr/bin/zen\x00<script>alert(1)</script>"
            raise OSError("unreadable")

        def _fake_pwuid(uid):
            if uid == 1000:
                return _FakePw("alice\x07")
            raise KeyError(uid)

        meta = _collect_proc_metadata(
            ["antigravity", "zen-bin", "vanished", "locked", "absent"],
            proc_root=str(fake_proc),
            stat_fn=_fake_stat,
            readlink_fn=_fake_readlink,
            pwuid_fn=_fake_pwuid,
        )
        assert meta["antigravity"] == {
            "pid": 101,
            "pid_count": 2,
            "exe": "/opt/antigravity/language_server",
            "user": "alice",
            "unit": "app-antigravity-101.scope",
        }
        assert meta["zen-bin"] == {
            "pid": 303,
            "pid_count": 1,
            "exe": "/usr/bin/zen<script>alert(1)</script>",
            "user": "2000",
            "unit": "app.zen_browser.zen",
        }
        assert meta["vanished"] == {"pid": None, "pid_count": 0, "exe": "", "user": "", "unit": ""}
        assert meta["locked"] == {"pid": 505, "pid_count": 1, "exe": "", "user": "", "unit": ""}
        assert meta["absent"] == {"pid": None, "pid_count": 0, "exe": "", "user": "", "unit": ""}
        assert "SECRET_SHOULD_NOT_LEAK" not in json.dumps(meta)

        # Test _aggregate_tick_rates + sanitize_state + build_status_payload
        tick_sample = [
            'connection: <1> <wlan0>:51000 => 142.251.155.4:443 (tcp) up/down Bps: 100/500 process: "zen-bin"',
            'connection: <1> <eth0>:51001 => 1.1.1.1:53 (udp) up/down Bps: 50/250 process: "zen-bin"',
            'connection: <1> <lo>:443 => 127.0.0.1:41567 (tcp) up/down Bps: 0/300 process: "v2raya_core"',
        ]
        agg = _aggregate_tick_rates(
            tick_sample,
            {"41567": ("antigravity", time.time())},
            proc_metadata_fn=lambda names: {
                n: meta.get(n, {"pid": None, "pid_count": 0, "exe": "", "user": "", "unit": ""})
                for n in names
            },
        )
        assert agg["zen-bin"]["up"] == 150 and agg["zen-bin"]["down"] == 750
        assert agg["zen-bin"]["connections"] == 2
        assert agg["zen-bin"]["interfaces"] == ["eth0", "wlan0"]
        assert agg["zen-bin"]["protocols"] == ["TCP", "UDP"]
        assert agg["antigravity"]["up"] == 300 and agg["antigravity"]["down"] == 0
        assert agg["antigravity"]["connections"] == 1
        assert agg["antigravity"]["interfaces"] == ["lo"]
        assert agg["antigravity"]["protocols"] == ["TCP"]

        now_ts = time.time()
        payload = build_status_payload(
            {
                "date": get_today_str(),
                "today_down": 750,
                "today_up": 450,
                "apps": {"zen-bin": {"down": 750, "up": 150}, "antigravity": {"down": 0, "up": 300}},
                "history": {},
                "current_up_bps": 450,
                "current_down_bps": 750,
                "current_rates": {
                    **agg,
                    "legacy-app": {"up": 10, "down": 20},
                },
                "last_tick_time": now_ts,
            },
            now=now_ts,
        )
        by_name = {item["name"]: item for item in payload["current_apps"]}
        assert by_name["zen-bin"]["pid"] == 303
        assert by_name["zen-bin"]["pid_count"] == 1
        assert by_name["zen-bin"]["exe"] == "/usr/bin/zen<script>alert(1)</script>"
        assert by_name["zen-bin"]["user"] == "2000"
        assert by_name["zen-bin"]["unit"] == "app.zen_browser.zen"
        assert by_name["zen-bin"]["connections"] == 2
        assert by_name["zen-bin"]["interfaces"] == ["eth0", "wlan0"]
        assert by_name["zen-bin"]["protocols"] == ["TCP", "UDP"]
        assert by_name["legacy-app"] == {
            "name": "legacy-app",
            "up_bps": 10,
            "down_bps": 20,
            "total_bps": 30,
            "exe": "",
            "pid": None,
            "pid_count": 0,
            "user": "",
            "unit": "",
            "connections": 0,
            "interfaces": [],
            "protocols": [],
        }

    print("All collector self-checks passed successfully.")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        run_self_check()
        sys.exit(0)
    elif len(sys.argv) > 1 and sys.argv[1] == "daemon":
        run_daemon()
    else:
        run_status()
