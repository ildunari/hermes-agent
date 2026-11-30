"""psutil leg of the foreign-holder scan: a descriptor-less process is quiet, not a scan failure."""

import os
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest

from persistence.sqlite._state import holders as holders_module
from tests.waiting import wait_until

_PSUTIL_2116 = "proc_pidinfo(PROC_PIDLISTFDS) 2/2 syscall failed"


class _Proc:
    def __init__(self, pid, open_files=None, error=None):
        self.pid = pid
        self.info = {"pid": pid}
        self._files = open_files or []
        self._error = error

    def open_files(self):
        if self._error is not None:
            raise self._error
        return self._files


def _watched(db_path):
    real = os.path.realpath(str(db_path))
    return {holders_module.canonical_sqlite_path(real + s) for s in ("", "-wal", "-shm")}


def _scan(monkeypatch, tmp_path, processes, *, kernel_says_empty):
    db_path = tmp_path / "state.db"
    db_path.touch()
    monkeypatch.setattr(holders_module.psutil, "process_iter", lambda attrs=None: list(processes))
    monkeypatch.setattr(holders_module, "_darwin_has_no_descriptors", lambda pid: kernel_says_empty)
    return db_path, holders_module._psutil_foreign_holders(_watched(db_path))


def test_descriptor_less_process_does_not_block_and_real_holder_still_found(monkeypatch, tmp_path):
    db_path = tmp_path / "state.db"
    holder = _Proc(4242, open_files=[SimpleNamespace(path=str(db_path) + "-wal")])
    empty = _Proc(4343, error=RuntimeError(_PSUTIL_2116))
    _, holders = _scan(monkeypatch, tmp_path, [empty, holder], kernel_says_empty=True)
    assert holders == [(4242, str(db_path) + "-wal")]


def test_descriptor_less_process_alone_is_an_all_clear(monkeypatch, tmp_path):
    _, holders = _scan(monkeypatch, tmp_path, [_Proc(4343, error=RuntimeError(_PSUTIL_2116))],
                       kernel_says_empty=True)
    assert holders == []


def test_unexplained_runtime_error_still_fails_closed(monkeypatch, tmp_path):
    _, holders = _scan(monkeypatch, tmp_path, [_Proc(4343, error=RuntimeError(_PSUTIL_2116))],
                       kernel_says_empty=False)
    assert len(holders) == 1
    pid, target = holders[0]
    assert pid == -1 and target.startswith("open-file scan failed:")


@pytest.mark.parametrize("error", [psutil.AccessDenied(4343), psutil.NoSuchProcess(4343),
                                   psutil.ZombieProcess(4343)])
def test_uninspectable_processes_keep_process_iter_semantics(monkeypatch, tmp_path, error):
    _, holders = _scan(monkeypatch, tmp_path, [_Proc(4343, error=error)], kernel_says_empty=False)
    assert holders == []


@pytest.mark.platforms("macos")
def test_live_descriptor_less_process_does_not_fail_the_scan(tmp_path, monkeypatch):
    """The real psutil #2116 shape: a live process with every descriptor closed."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import os, time; os.closerange(0, 65536); time.sleep(30)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        def _raises_2116():
            try:
                psutil.Process(child.pid).open_files()
            except RuntimeError:
                return True
            return False

        try:
            wait_until(_raises_2116, timeout=10, what="psutil #2116 on a descriptor-less child")
        except AssertionError:
            pytest.skip("psutil no longer raises #2116 for a descriptor-less process")
        db_path = tmp_path / "state.db"
        db_path.touch()
        # Real psutil and libproc, limited to the child: a host-wide scan would read every
        # other process's open files, which the suite's real-home guard rightly forbids.
        psutil.process_iter.cache_clear()
        monkeypatch.setattr(psutil, "pids", lambda: [child.pid])
        holders = holders_module.foreign_state_db_holders(db_path)
        assert holders == [], holders
    finally:
        psutil.process_iter.cache_clear()
        child.kill()
        child.wait()
