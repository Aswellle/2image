"""Pytest configuration and fixtures."""

import logging
import sys
import time

import pytest
import tkinter as tk

# Tcl resolves its script library per interpreter; on the Windows CI runner that
# search intermittently fails with `TclError: invalid command name
# "tcl_findLibrary"` and succeeds on the next attempt. Retry before giving up so
# a transient bootstrap failure skips instead of failing the suite.
_TK_ATTEMPTS = 3
_TK_RETRY_DELAY = 0.3


def _make_tk_root():
    """Create a withdrawn Tk root, or None when tcl/tk is unavailable."""
    last_error = None
    for attempt in range(_TK_ATTEMPTS):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            last_error = exc
            if attempt < _TK_ATTEMPTS - 1:
                time.sleep(_TK_RETRY_DELAY * (attempt + 1))
            continue
        except Exception as exc:  # non-Tcl runtime errors are not retryable
            last_error = exc
            break
        root.withdraw()
        return root
    if last_error is not None:
        print(f"tkinter root unavailable: {last_error!r}")
    return None


def _tkinter_available() -> bool:
    """Check if tcl/tk runtime is available (CI environments may not have it)."""
    root = _make_tk_root()
    if root is None:
        return False
    try:
        root.destroy()
    except tk.TclError:
        pass
    return True


# Skip marker for tests requiring a display/tcl runtime
skip_if_no_tk = pytest.mark.skipif(
    not _tkinter_available(),
    reason="tcl/tk runtime not available in this environment (headless CI)",
)


@pytest.fixture(scope="session")
def tk_session_root():
    """整个 pytest 会话共享一个 Tk root。

    Windows 上反复创建/销毁 Tk 解释器会触发 Tcl C 层崩溃
    （fatal 0x80000003 / access violation，见 CI test_thumbnail 处），
    因此测试统一复用同一个解释器；测试自身只创建/销毁自己的
    Frame / Toplevel，绝不 destroy 这个 root。
    """
    root = _make_tk_root()
    if root is None:
        pytest.skip("tcl/tk runtime not available (headless CI)")
    yield root
    try:
        root.destroy()
    except tk.TclError:
        pass


@pytest.fixture
def tk_root(tk_session_root):
    """共享 Tk root（函数级别名；勿在测试中 destroy）。"""
    return tk_session_root


@pytest.fixture
def emulate_ui_scale(monkeypatch):
    """模拟高 DPI：调用返回的函数并给出系数，如 ``emulate_ui_scale(1.5)``。

    把 ``config.fonts.F`` 里的字体点数与界面缩放系数同比放大，只影响调用之后
    新建的控件。不能靠改 ``tk scaling``：Tk 按字体描述串缓存字体对象，只要有
    控件在用就一直留着，而 ``tk scaling`` 只影响之后新建的字体。别的用例留下的
    控件（或夹具里还活着的 App）占着同一字体串时，之后新建的控件拿到的仍是
    原尺寸字体。
    """
    from config import ui_geometry
    from config.fonts import F

    real_ui_scale = ui_geometry.ui_scale

    def _apply(factor: float) -> None:
        for key, spec in list(F.items()):
            if isinstance(spec, tuple):
                family, size, *style = spec
                monkeypatch.setitem(F, key, (family, round(size * factor), *style))

        def fake_ui_scale(_root) -> float:
            return factor

        # 逐个替换所有持有原 ui_scale 的模块：config.ui_geometry 自身（scaled()
        # 内部按全局名取它）以及按名导入它的模块
        for mod in list(sys.modules.values()):
            try:
                holds_reference = getattr(mod, "ui_scale", None) is real_ui_scale
            except Exception:  # noqa: BLE001 - 惰性加载的模块在 getattr 时可能抛错
                continue
            if holds_reference:
                monkeypatch.setattr(mod, "ui_scale", fake_ui_scale)

    return _apply


@pytest.fixture
def in_memory_db():
    """Switch repository to in-memory SQLite."""
    from data import repository

    repository._set_test_db(":memory:")
    repository.init_db()
    yield
    # Cleanup handled by SQLite in-memory auto-drop


@pytest.fixture
def mock_app():
    """Minimal mock AppProtocol for sidebar/main_content tests."""

    class MockApp:
        def __init__(self):
            self.root = None  # set later
            self.cfg = {}
            self.sel_id = None
            self.cur_path = None
            self._cur_bytes = None
            self._sidebar_w = 320
            self.MAX_NICK_LEN = 20
            self._log_calls = []
            self._st_calls = []

        def _log(self, msg):
            self._log_calls.append(msg)

        def _st(self, msg, k="ok"):
            self._st_calls.append((msg, k))

        def _toast(self, msg, level="info"):
            self._st_calls.append((msg, level))

        def _refresh_hist(self, load_all=False, keep_scroll=False):
            pass

        def _refresh_tag_stats(self):
            pass

        def _load_entry(self, e):
            pass

        def _gen(self, event=None):
            pass

        def _reset_view(self):
            pass

        def _export(self):
            pass

        def _open_viewer(self):
            pass

        def _set_cmp_from_entry(self, e):
            pass

        def _display_title(self, e):
            return e.get("nickname") or e.get("prompt", "")[:20]

    return MockApp()


@pytest.fixture(autouse=True)
def isolate_real_config(tmp_path, monkeypatch):
    """安全网：任何测试的磁盘写入都重定向到临时目录。

    覆盖在 import 期绑定路径的模块全局（from-import 场景无法通过
    patch settings 本身生效）：
      - config.settings.CONFIG_FILE / APP_DIR（save_config 运行时读取）
      - data.repository.DB_FILE（SQLite 历史库）
      - services.logger.LOG_FILE（调试日志）
      - data.file_ownership.IMAGES_DIR（受管图片目录）
      - services.image_service.IMAGES_DIR / ui.viewer.IMAGES_DIR（保存与读取图片
        用的是这两份导入期绑定，新增同类绑定时须一并登记，见
        tests/test_test_isolation.py）
      - services.phrase_library._CUSTOM_FILE（自定义短语词库）
      - services.generation.budget.SPEND_FILE（付费消耗台账）

    事故背景：2026-10-04 测试曾覆写真实 ~/2image/config.json 导致
    用户配置丢失；DB/日志/词库路径此前同样未被护栏覆盖。
    """
    import config.settings as _settings

    monkeypatch.setattr(_settings, "CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.setattr(_settings, "APP_DIR", str(tmp_path))
    # 模块自身的那一份也要换掉：启动失败上报这类代码是调用时才来取路径的，
    # 不换的话测试会把带堆栈的「[启动失败]」写进用户真实的 debug.log
    monkeypatch.setattr(_settings, "IMAGES_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(_settings, "DB_FILE", str(tmp_path / "history.db"))
    monkeypatch.setattr(_settings, "HISTORY_FILE", str(tmp_path / "history.json"))
    monkeypatch.setattr(_settings, "LOG_FILE", str(tmp_path / "debug.log"))
    monkeypatch.setattr(_settings, "LEGACY_APP_DIR", str(tmp_path / "legacy"))

    import data.repository as _repo

    monkeypatch.setattr(_repo, "DB_FILE", str(tmp_path / "history.db"))

    import services.logger as _logger

    monkeypatch.setattr(_logger, "LOG_FILE", str(tmp_path / "debug.log"))

    import data.file_ownership as _ownership

    monkeypatch.setattr(_ownership, "IMAGES_DIR", str(tmp_path / "images"))

    # 保存图片走的是 image_service 自己在导入期绑定的那一份路径，不经过
    # file_ownership：只重定向后者时，端到端用例会把测试图写进真实图片目录
    import services.image_service as _image_service

    monkeypatch.setattr(_image_service, "IMAGES_DIR", str(tmp_path / "images"))

    import ui.viewer as _viewer

    monkeypatch.setattr(_viewer, "IMAGES_DIR", str(tmp_path / "images"))

    import services.phrase_library as _phrases

    monkeypatch.setattr(_phrases, "_CUSTOM_FILE", str(tmp_path / "phrase_library.json"))
    monkeypatch.setattr(_phrases, "_USAGE_FILE", str(tmp_path / "phrase_usage.json"))
    monkeypatch.setattr(_phrases, "_DESC_FILE", str(tmp_path / "phrase_desc.json"))

    import services.prompt_assistant as _pa

    monkeypatch.setattr(_pa, "_HISTORY_FILE", str(tmp_path / "prompt_history.json"))

    import services.generation.budget as _budget

    monkeypatch.setattr(_budget, "SPEND_FILE", str(tmp_path / "spend.json"))


@pytest.fixture(autouse=True)
def isolate_root_logger():
    """根 logger 的 handler 是进程级的：用例里装上的不得留给后面的用例。

    入口的标准库日志桥接就是例子——执行过 main.main() 的用例把 handler
    留在根 logger 上，后面断言「只装了一个」的用例就会数到两个。
    """
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for handler in list(root.handlers):
        if handler not in before:
            root.removeHandler(handler)


@pytest.fixture
def app(tk_root, monkeypatch):
    """构造完整 App（内存库 + mock 配置读写），yield (app, saved_cfg)。"""
    import data.repository as repo
    from config.fonts import init_fonts
    from config.settings import DEFAULT_CONFIG
    import ui.app as app_mod

    repo._set_test_db(":memory:")
    repo.init_db()
    init_fonts()
    cfg = dict(DEFAULT_CONFIG)
    cfg["show_wizard_on_start"] = False
    cfg["sidebar_width"] = 999  # 超上限，应被钳制到 SIDEBAR_MAX
    saved = {}
    monkeypatch.setattr(app_mod, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(app_mod, "save_config", lambda c: saved.update(dict(c)))
    # 共享会话 root 上以 Toplevel 承载 App，避免销毁整个解释器
    top = tk.Toplevel(tk_root)
    top.withdraw()
    a = app_mod.App(top)
    tk_root.update()
    yield a, saved
    try:
        top.destroy()  # 触发侧栏 <Destroy> 钩子 → loader shutdown
    except tk.TclError:
        pass
