"""tests/test_about_dialog_flow.py — 「关于」窗口更新状态机的交互回归。

· 下载完成后仍可点「检查更新」，不会触发非法状态迁移
· 应用移交更新器期间，检查与安装入口一并禁用
· 下载阶段的意外异常按「下载失败」提示，而不是「未知错误」
· 安装前复核更新包：被移走或改动的包不会被执行
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from unittest.mock import Mock

from config.i18n import _
from services.updater import UpdateState
from services.updater.errors import UpdateErrorCode
from ui import about_dialog
from ui.about_dialog import AboutDialog

PACKAGE = b"verified update package"
OTHER = b"something replaced the package after it was verified"


def _open(app) -> AboutDialog:
    a, _saved = app
    return AboutDialog(a)


def _drive(dlg: AboutDialog, *states: UpdateState) -> None:
    if dlg._flow.state is UpdateState.IDLE:
        dlg._transition(UpdateState.CHECKING)
    for state in states:
        dlg._transition(state)


def _to_ready(dlg: AboutDialog, tmp_path, content: bytes = PACKAGE):
    pkg = tmp_path / "2image-setup-v9.9.9.exe"
    pkg.write_bytes(content)
    _drive(
        dlg,
        UpdateState.UPDATE_AVAILABLE,
        UpdateState.DOWNLOADING,
        UpdateState.VERIFYING,
        UpdateState.READY_TO_INSTALL,
    )
    dlg._package_path = pkg
    dlg._manifest = SimpleNamespace(
        tag="v9.9.9",
        version="9.9.9",
        published_at="",
        installer=SimpleNamespace(size=len(PACKAGE), sha256=hashlib.sha256(PACKAGE).hexdigest()),
    )
    return pkg


# ── 状态机 ↔ 控件 ────────────────────────────────────────────


def test_check_can_be_pressed_after_the_download_finished(app, tmp_path, monkeypatch):
    """下载完成后「检查更新」仍是可点的：不能抛非法状态迁移。"""
    dlg = _open(app)
    try:
        _to_ready(dlg, tmp_path)
        assert str(dlg._check_btn["state"]) == "normal"
        monkeypatch.setattr(dlg, "_check_worker", lambda: None)  # 不发起真实网络请求

        dlg.start_check()

        assert dlg._flow.state is UpdateState.CHECKING
    finally:
        dlg._on_close()


def test_recheck_leaves_the_verified_package_usable(app, tmp_path, monkeypatch):
    """重新检查后清单未变：再点安装直接复用已下载的包，状态回到可安装。"""
    dlg = _open(app)
    try:
        _to_ready(dlg, tmp_path)
        monkeypatch.setattr(dlg, "_check_worker", lambda: None)
        dlg.start_check()
        dlg._check_done(dlg._manifest)

        assert dlg._flow.state is UpdateState.UPDATE_AVAILABLE
        assert dlg._package_path.is_file()
        assert str(dlg._install_btn["state"]) == "normal"
    finally:
        dlg._on_close()


def test_controls_are_locked_while_the_app_hands_over_to_the_updater(app, tmp_path):
    dlg = _open(app)
    try:
        _to_ready(dlg, tmp_path)
        _drive(dlg, UpdateState.WAITING_APP_EXIT, UpdateState.INSTALLING)

        assert str(dlg._check_btn["state"]) == "disabled"
        assert str(dlg._install_btn["state"]) == "disabled"
    finally:
        dlg._on_close()


# ── 失败提示 ──────────────────────────────────────────────────


def test_unexpected_download_error_is_reported_as_a_download_failure(app):
    dlg = _open(app)
    try:
        _drive(dlg, UpdateState.UPDATE_AVAILABLE, UpdateState.DOWNLOADING)

        dlg._download_failed(UpdateErrorCode.DOWNLOAD_FAILED, "OSError")

        text = dlg._status_lbl.cget("text")
        assert _("upd_err_download") in text
        assert _("upd_err_unknown") not in text
    finally:
        dlg._on_close()


# ── 安装前复核更新包 ──────────────────────────────────────────


def _frozen_install(dlg: AboutDialog, monkeypatch) -> tuple[Mock, Mock]:
    launch, popen = Mock(), Mock()
    monkeypatch.setattr(about_dialog._installer, "launch_detached", launch)
    monkeypatch.setattr(about_dialog.subprocess, "Popen", popen)
    monkeypatch.setattr(about_dialog._installer, "detect_install_mode", lambda: True)
    monkeypatch.setattr(about_dialog.sys, "frozen", True, raising=False)
    monkeypatch.setattr(about_dialog.messagebox, "askyesno", Mock(return_value=True))
    monkeypatch.setattr(about_dialog.messagebox, "showwarning", Mock())
    dlg.root = Mock()  # 真实流程会在 400ms 后销毁主窗口
    return launch, popen


def test_install_refuses_a_package_that_disappeared(app, tmp_path, monkeypatch):
    dlg = _open(app)
    try:
        pkg = _to_ready(dlg, tmp_path)
        launch, popen = _frozen_install(dlg, monkeypatch)
        pkg.unlink()

        dlg._begin_install()

        assert launch.call_count == 0 and popen.call_count == 0
        assert dlg._flow.state is UpdateState.UPDATE_AVAILABLE  # 可以重新下载
        assert dlg._status_lbl.cget("text") == _("about_package_changed")
    finally:
        dlg._on_close()


def test_install_refuses_a_package_that_was_modified(app, tmp_path, monkeypatch):
    """没有独立更新器时安装包会被直接运行，应用侧的复核是唯一一道门。"""
    dlg = _open(app)
    try:
        pkg = _to_ready(dlg, tmp_path)
        launch, popen = _frozen_install(dlg, monkeypatch)
        pkg.write_bytes(OTHER)  # 校验之后被替换

        dlg._begin_install()

        assert launch.call_count == 0 and popen.call_count == 0
        assert dlg._flow.state is UpdateState.UPDATE_AVAILABLE
    finally:
        dlg._on_close()


def test_intact_package_is_handed_to_the_installer(app, tmp_path, monkeypatch):
    dlg = _open(app)
    try:
        pkg = _to_ready(dlg, tmp_path)
        _launch, popen = _frozen_install(dlg, monkeypatch)

        dlg._begin_install()

        assert popen.call_count == 1
        cmd = popen.call_args.args[0]
        assert cmd[0] == str(pkg) and "/VERYSILENT" in cmd
        assert dlg._flow.state is UpdateState.INSTALLING
    finally:
        dlg._on_close()
