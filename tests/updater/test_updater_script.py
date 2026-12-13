"""Standalone updater script (tools/updater/updater.py): argument
validation, pre-execution hash re-verification, confirmation wait and
rollback behavior — the installer itself is never executed here."""

import argparse
import hashlib
import importlib.util
import json
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[2]
_SPEC_PATH = ROOT / "tools" / "updater" / "updater.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("updater_script", _SPEC_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def upd():
    return _load_module()


def _args(tmp_path, **over):
    ns = MagicMock()
    ns.installer = str(tmp_path / "pkg.exe")
    ns.expected_sha256 = "0" * 64
    ns.install_dir = str(tmp_path / "install")
    ns.parent_pid = 0
    ns.parent_exe = ""
    ns.from_version = "2.6.0"
    ns.target_version = "2.7.0"
    ns.wait_timeout = 1.0
    ns.confirm_timeout = 1.0
    for key, value in over.items():
        setattr(ns, key, value)
    return ns


# ── helpers ──────────────────────────────────────────────────


def test_sha256_of_file_matches_hashlib(upd, tmp_path):
    p = tmp_path / "blob.bin"
    p.write_bytes(b"x" * 5000)
    assert upd.sha256_of_file(p) == hashlib.sha256(b"x" * 5000).hexdigest()


def test_wait_for_pid_zero_is_already_exited(upd):
    assert upd.wait_for_pid(0, timeout=0.1) is True


def test_wait_for_pid_nonexistent_exits_fast(upd):
    assert upd.wait_for_pid(4_000_000, timeout=1.0) is True


def test_wait_for_confirmation_needs_the_marker_of_this_update(upd):
    from services.updater import state as st

    marker = st.success_path()
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        assert upd.wait_for_confirmation(0.05, poll=0.02, nonce="run-b") is False
        # 上一轮更新遗留的完成标记：nonce 对不上，不能算这一次已确认
        marker.write_text(json.dumps({"nonce": "run-a", "to": "2.7.0"}), encoding="utf-8")
        assert upd.wait_for_confirmation(0.1, poll=0.02, nonce="run-b") is False
        marker.write_text(json.dumps({"nonce": "run-b", "to": "2.8.0"}), encoding="utf-8")
        assert upd.wait_for_confirmation(1.0, poll=0.02, nonce="run-b") is True
    finally:
        marker.unlink(missing_ok=True)


# ── child flow ───────────────────────────────────────────────


def test_child_rejects_bad_sha_length(upd, tmp_path, monkeypatch):
    # _fatal opens a real blocking MessageBox — never allowed in tests
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)
    args = _args(tmp_path, expected_sha256="abc")
    assert upd.run_child(args) == upd.EXIT_ARGS


def test_child_rejects_missing_installer(upd, tmp_path, monkeypatch):
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)
    args = _args(tmp_path)
    assert upd.run_child(args) == upd.EXIT_ARGS


def test_child_refuses_tampered_installer_before_running_it(upd, tmp_path):
    (tmp_path / "install").mkdir(parents=True)
    pkg = tmp_path / "pkg.exe"
    pkg.write_bytes(b"tampered-content")
    args = _args(tmp_path)  # expected sha is all-zero → mismatch
    launched = []
    monkey = pytest.MonkeyPatch()
    monkey.setattr(upd.upd_installer, "run_installer", lambda cmd: launched.append(cmd) or 0)
    try:
        assert upd.run_child(args) == upd.EXIT_HASH
        assert launched == []  # installer never executed
    finally:
        monkey.undo()


def test_child_rollback_restores_old_exe_on_install_failure(upd, tmp_path):
    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    old_exe = install_dir / "2image.exe"
    old_exe.write_bytes(b"old-build")
    pkg = tmp_path / "pkg.exe"
    pkg.write_bytes(b"payload")
    sha = hashlib.sha256(b"payload").hexdigest()

    args = _args(tmp_path, parent_exe=str(old_exe))
    args.expected_sha256 = sha

    monkey = pytest.MonkeyPatch()
    relaunched = []
    monkey.setattr(upd.upd_installer, "run_installer", lambda cmd: 1)  # fail
    monkey.setattr(upd.upd_installer, "launch_detached", lambda exe, args=None: relaunched.append(Path(exe)))
    monkey.setattr(upd, "_fatal", lambda *a, **k: None)
    try:
        assert upd.run_child(args) == upd.EXIT_ROLLBACK
        assert old_exe.read_bytes() == b"old-build"
        assert relaunched == [old_exe]
    finally:
        monkey.undo()


def test_child_waits_for_confirmation_and_cleans_up(upd, tmp_path):
    from services.updater import state as st

    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    old_exe = install_dir / "2image.exe"
    old_exe.write_bytes(b"old-build")
    pkg = tmp_path / "pkg.exe"
    pkg.write_bytes(b"payload")
    sha = hashlib.sha256(b"payload").hexdigest()

    args = _args(tmp_path, parent_exe=str(old_exe))
    args.expected_sha256 = sha
    args.confirm_timeout = 2.0

    new_proc = MagicMock()
    new_proc.poll = lambda: None  # 新版本一直在运行

    def fake_launch(exe, cmd_args=None):
        # 新版本启动后确认更新器写下的 pending 标记（沿用同一个 nonce）
        assert st.confirm_pending_update("2.7.0") is True
        return new_proc

    monkey = pytest.MonkeyPatch()
    killed = []
    monkey.setattr(upd.upd_installer, "run_installer", lambda cmd: 0)
    monkey.setattr(upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: fake_launch(exe, cmd_args))
    try:
        assert upd.run_child(args) == upd.EXIT_OK
        assert st.read_pending() is None  # cleaned up
        assert not st.success_path().exists()
        assert killed == []
    finally:
        monkey.undo()


def test_child_rolls_back_when_new_build_never_confirms(upd, tmp_path):
    from services.updater import state as st

    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    old_exe = install_dir / "2image.exe"
    old_exe.write_bytes(b"old-build")
    pkg = tmp_path / "pkg.exe"
    pkg.write_bytes(b"payload")
    args = _args(tmp_path, parent_exe=str(old_exe))
    args.expected_sha256 = hashlib.sha256(b"payload").hexdigest()
    args.confirm_timeout = 0.3

    new_proc = MagicMock()
    new_proc.poll = lambda: None  # 卡住的新版本：进程还在，但始终不确认
    new_proc.kill = lambda: None
    new_proc.wait = lambda timeout=None: 0

    monkey = pytest.MonkeyPatch()
    relaunched = []
    monkey.setattr(upd.upd_installer, "run_installer", lambda cmd: 0)
    monkey.setattr(upd.upd_installer, "launch_detached", lambda exe, args=None: relaunched.append(Path(exe)))
    monkey.setattr(upd, "_fatal", lambda *a, **k: None)
    # pretend the installer produced the new exe but it never confirmed
    monkey.setattr(upd.upd_installer, "APP_EXE_NAME", "2image.exe")
    try:
        (install_dir / "2image.exe").write_bytes(b"old-build")  # unchanged
        rc = upd.run_child(args)
        assert rc == upd.EXIT_ROLLBACK
        # call 1: launch the (never-confirming) new build; call 2: the
        # rollback relaunching the restored old exe
        assert relaunched == [old_exe, old_exe]
        assert st.read_pending() is None  # 回滚后确认标记不能留给下一次启动
        assert not st.success_path().exists()
    finally:
        monkey.undo()


# ── confirmation must belong to the running update ────────────


def _installed_tree(tmp_path):
    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    old_exe = install_dir / "2image.exe"
    old_exe.write_bytes(b"old-build")
    pkg = tmp_path / "pkg.exe"
    pkg.write_bytes(b"payload")
    args = _args(tmp_path, parent_exe=str(old_exe))
    args.expected_sha256 = hashlib.sha256(b"payload").hexdigest()
    return install_dir, old_exe, pkg, args


def _hung_build():
    proc = MagicMock()
    proc.poll = lambda: None
    proc.kill = lambda: None
    proc.wait = lambda timeout=None: 0
    return proc


def test_stale_success_marker_cannot_confirm_a_new_update(upd, tmp_path, monkeypatch):
    """上一轮遗留的完成标记不能让这一次被瞬间判定为成功。"""
    from services.updater import state as st

    _install_dir, old_exe, _pkg, args = _installed_tree(tmp_path)
    st.success_path().parent.mkdir(parents=True, exist_ok=True)
    st.success_path().write_text(json.dumps({"nonce": "left-over", "to": "2.6.5"}), encoding="utf-8")
    args.confirm_timeout = 0.3

    relaunched = []
    monkeypatch.setattr(upd.upd_installer, "run_installer", lambda cmd: 0)
    monkeypatch.setattr(
        upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: relaunched.append(Path(exe)) or _hung_build()
    )
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)

    rc = upd.run_child(args)

    assert rc == upd.EXIT_ROLLBACK
    assert old_exe.read_bytes() == b"old-build"
    # 第一次启动的是没确认的新版本，回滚后再启动旧版本（同一个 exe 路径）
    assert relaunched == [old_exe, old_exe]
    # 回滚备份还在：没有被当成“更新成功”清掉
    assert st.backup_dir("2.6.0").joinpath("2image.exe").is_file()
    assert st.read_pending() is None and not st.success_path().exists()


def test_new_build_that_exits_before_confirming_rolls_back_at_once(upd, tmp_path, monkeypatch):
    """新版本启动即退出时不干等确认超时。"""
    _install_dir, old_exe, _pkg, args = _installed_tree(tmp_path)
    args.confirm_timeout = 30.0
    crashed = MagicMock()
    crashed.poll = lambda: 1
    crashed.returncode = 1

    relaunched = []
    monkeypatch.setattr(upd.upd_installer, "run_installer", lambda cmd: 0)
    monkeypatch.setattr(
        upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: relaunched.append(Path(exe)) or crashed
    )
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)

    started = time.monotonic()
    rc = upd.run_child(args)

    assert rc == upd.EXIT_ROLLBACK
    assert time.monotonic() - started < 10
    assert old_exe.read_bytes() == b"old-build"


def test_rollback_ends_the_whole_process_tree(upd, monkeypatch):
    """单文件程序有引导进程和应用进程两层：回滚必须连同子进程一起结束。"""
    proc = MagicMock()
    proc.pid = 4242
    proc.poll = lambda: None  # still running
    commands = []
    monkeypatch.setattr(upd.subprocess, "run", lambda cmd, **kwargs: commands.append(cmd))

    upd._kill_tree(proc)

    assert commands == [["taskkill", "/PID", "4242", "/T", "/F"]]
    proc.kill.assert_called_once()


def test_kill_tree_leaves_the_pid_of_an_exited_build_alone(upd, monkeypatch):
    """引导进程已经退出：它的 PID 可能已被系统分给别的程序，不能再按这个 PID 结束进程树。"""
    proc = MagicMock()
    proc.pid = 4242
    proc.poll = lambda: 1

    def _boom(cmd, **kwargs):
        raise AssertionError(f"taskkill ran on the pid of an exited process: {cmd}")

    monkeypatch.setattr(upd.subprocess, "run", _boom)

    upd._kill_tree(proc)

    proc.kill.assert_called_once()


def test_kill_tree_falls_back_to_the_launcher_without_a_pid(upd, monkeypatch):
    def _boom(cmd, **kwargs):
        raise AssertionError("taskkill must not run without a usable pid")

    monkeypatch.setattr(upd.subprocess, "run", _boom)
    proc = MagicMock()
    proc.pid = None  # 拿不到进程号：退回到只结束引导进程
    upd._kill_tree(proc)
    proc.kill.assert_called_once()


# ── abort paths after the app has exited ──────────────────────


def test_backup_failure_aborts_before_the_installer_runs(upd, tmp_path, monkeypatch):
    """没有回滚备份就不安装；应用已退出，所以把旧版本重新打开。"""
    _install_dir, old_exe, _pkg, args = _installed_tree(tmp_path)

    events = []
    monkeypatch.setattr(upd.upd_state, "backup_file", lambda src, version: None)  # 磁盘已满 / 无权限
    monkeypatch.setattr(upd.upd_installer, "run_installer", lambda cmd: events.append("installer") or 0)
    monkeypatch.setattr(upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: events.append(Path(exe)))
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)

    assert upd.run_child(args) == upd.EXIT_INSTALL
    assert events == [old_exe]
    assert old_exe.read_bytes() == b"old-build"


def test_tampered_package_relaunches_the_previous_build(upd, tmp_path, monkeypatch):
    install_dir = tmp_path / "install"
    install_dir.mkdir(parents=True)
    old_exe = install_dir / "2image.exe"
    old_exe.write_bytes(b"old-build")
    (tmp_path / "pkg.exe").write_bytes(b"tampered-content")
    args = _args(tmp_path, parent_exe=str(old_exe))  # expected sha is all-zero → mismatch

    relaunched = []
    monkeypatch.setattr(upd.upd_installer, "run_installer", lambda cmd: 0)
    monkeypatch.setattr(upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: relaunched.append(Path(exe)))
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)

    assert upd.run_child(args) == upd.EXIT_HASH
    assert relaunched == [old_exe]


# ── logs ──────────────────────────────────────────────────────


def test_installer_log_does_not_overwrite_the_audit_log(upd, tmp_path, monkeypatch):
    """Inno 的 /LOG= 会覆盖目标文件：安装前写下的审计记录必须还在。"""
    from services.updater import state as st

    _install_dir, _old_exe, _pkg, args = _installed_tree(tmp_path)
    args.confirm_timeout = 0.2

    def inno_like_run(cmd):
        log_file = next(a.split("=", 1)[1] for a in cmd if a.startswith("/LOG="))
        Path(log_file).write_text("Inno Setup log line\n", encoding="utf-8")
        return 0

    monkeypatch.setattr(upd.upd_installer, "run_installer", inno_like_run)
    monkeypatch.setattr(upd.upd_installer, "launch_detached", lambda exe, cmd_args=None: _hung_build())
    monkeypatch.setattr(upd, "_fatal", lambda *a, **k: None)

    upd.run_child(args)

    assert st.installer_log_path() != st.log_path()
    assert "updater child started" in st.log_path().read_text(encoding="utf-8")
    assert "Inno Setup log line" in st.installer_log_path().read_text(encoding="utf-8")


def test_main_runs_in_place_with_parsed_args_when_the_runtime_copy_fails(upd, monkeypatch, tmp_path):
    """运行时副本复制失败时就地执行：参数必须先解析成参数对象。

    此前把命令行列表直接传给了 run_child，取 args.from_version 时抛
    AttributeError；更新器在独立进程里崩溃，而应用已经退出，用户面前
    什么都没有。
    """
    seen = {}

    def _run_child(args):
        seen["args"] = args
        return upd.EXIT_ROLLBACK

    def _copy_fails(*_args, **_kwargs):
        raise OSError("disk full")

    logged = []
    monkeypatch.setattr(upd, "run_child", _run_child)
    monkeypatch.setattr(upd.sys, "frozen", True, raising=False)
    monkeypatch.setattr(upd.upd_state, "runtime_root", lambda: tmp_path / "runtime")
    monkeypatch.setattr(upd.shutil, "copy2", _copy_fails)
    monkeypatch.setattr(upd.upd_state, "append_update_log", logged.append)
    monkeypatch.setattr(upd.upd_installer, "launch_detached", lambda *_a, **_k: pytest.fail("复制失败后不应再拉起副本"))

    code = upd.main(
        [
            "--installer",
            "pkg.exe",
            "--expected-sha256",
            "0" * 64,
            "--install-dir",
            "install",
            "--from-version",
            "2.6.0",
            "--target-version",
            "2.7.0",
        ]
    )

    assert code == upd.EXIT_ROLLBACK
    args = seen["args"]
    assert isinstance(args, argparse.Namespace), "传给 run_child 的不是解析后的参数对象"
    assert args.runtime is True and args.from_version == "2.6.0" and args.installer == "pkg.exe"
    assert any("running in place" in line for line in logged)
