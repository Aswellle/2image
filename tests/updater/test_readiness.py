"""新版本启动自检：更新完成标记不再只凭「启动了 1.2 秒」。

此前新版本在主循环跑满 1.2 秒后就写完成标记，独立更新器据此认定更新
成功并删除回滚备份。进程起来了、定时器转了一圈，并不证明窗口画出来了、
数据库读得了、接口注册表加载完了，也不证明启动过程没有界面回调抛出
未捕获异常。
"""

from __future__ import annotations

import pytest

from services.updater import readiness
from services.updater import state as st
from services.updater.version import get_current_version


class _Widget:
    def __init__(self, mapped: bool = True, children=None) -> None:
        self.mapped = mapped
        self.children = list(children or [])

    def winfo_ismapped(self) -> bool:
        return self.mapped

    def winfo_children(self) -> list:
        return list(self.children)


class _Root:
    """够用的 Tk root 替身：after() 只入队，由测试逐个触发；after_cancel() 撤销排定的那一个。"""

    def __init__(self, viewable: bool = True, widgets: int = 40) -> None:
        self._ids: dict[str, tuple[int, object, tuple]] = {}
        self.jobs: list[str] = []  # 排定中的定时器，按触发顺序
        self.viewable = viewable
        self.window_state = "normal"
        self._widgets = [_Widget() for _ in range(widgets)]

    def after(self, ms, fn=None, *args):
        job_id = f"job{len(self._ids) + 1}"
        self._ids[job_id] = (ms, fn, args)
        self.jobs.append(job_id)
        return job_id

    def after_cancel(self, job_id) -> None:
        self._ids.pop(job_id, None)
        self.jobs = [pending for pending in self.jobs if pending != job_id]

    def winfo_viewable(self) -> int:
        return 1 if self.viewable else 0

    def state(self) -> str:
        return self.window_state

    def winfo_children(self) -> list:
        return list(self._widgets)

    def run_next(self) -> None:
        assert self.jobs, "没有排定任何后续检查"
        _ms, fn, args = self._ids.pop(self.jobs.pop(0))
        fn(*args)

    def pending_delays(self) -> list[int]:
        return [self._ids[job_id][0] for job_id in self.jobs]


class _App:
    def __init__(self, cfg=None) -> None:
        self.cfg = {"pollinations_enabled": True} if cfg is None else cfg


@pytest.fixture(autouse=True)
def _database():
    from data import repository

    repository._set_test_db(":memory:")
    repository.init_db()


@pytest.fixture
def pending():
    payload = st.write_pending("0.0.1", get_current_version(), nonce="nonce-1")
    yield payload
    st.clear_pending()


def _started(root, app, health=None, **options) -> readiness.StartupGate:
    """启动自检并执行第一次轮询（入口只排定，轮询在主循环里跑）。"""
    gate = readiness.StartupGate(root, app, health or readiness.StartupHealth(), **options)
    gate.start()
    assert root.pending_delays() == [gate.poll_ms], "入口必须把自检排进主循环，不能在启动时同步跑"
    root.run_next()
    return gate


# ── 就绪检查 ──────────────────────────────────────────────────


def test_everything_up_is_ready():
    assert readiness.check_ready(_App(), _Root(), readiness.StartupHealth()) == []


def test_each_broken_signal_is_reported_by_name():
    health = readiness.StartupHealth()
    health.callback_faults = 2

    problems = readiness.check_ready(_App(cfg={}), _Root(viewable=False, widgets=0), health)

    assert "window: window not shown" in problems
    assert f"panels: main panel not laid out (mapped widgets < {readiness.MIN_MAPPED_WIDGETS})" in problems
    assert "config: config not loaded" in problems
    assert "no_ui_errors: 2 uncaught UI callback error(s)" in problems
    assert not any(problem.startswith("database") for problem in problems)


def test_a_window_the_user_minimized_right_away_is_still_shown():
    """更新后新窗口一弹出就被最小化是正常操作，不能当成「窗口没显示」而回滚。"""
    root = _Root()
    root.viewable = False  # 最小化的窗口 winfo_viewable() 为 0
    root.window_state = "iconic"

    problems = readiness.check_ready(_App(), root, readiness.StartupHealth())

    assert not any(problem.startswith("window:") for problem in problems)


def test_a_withdrawn_window_is_not_shown():
    root = _Root()
    root.viewable = False
    root.window_state = "withdrawn"

    problems = readiness.check_ready(_App(), root, readiness.StartupHealth())

    assert "window: window not shown" in problems


def test_an_empty_window_is_not_a_main_panel():
    """窗口可见但里面几乎没控件：只看「窗口可见」的话，一个空窗口也能通过。"""
    problems = readiness.check_ready(_App(), _Root(widgets=3), readiness.StartupHealth())

    assert [problem for problem in problems if problem.startswith("panels:")] == [
        f"panels: main panel not laid out (mapped widgets < {readiness.MIN_MAPPED_WIDGETS})"
    ]


def test_widgets_nested_in_containers_count_as_laid_out():
    body = _Widget(children=[_Widget() for _ in range(readiness.MIN_MAPPED_WIDGETS + 5)])
    root = _Root(widgets=0)
    root._widgets = [_Widget(), body]

    assert readiness.check_ready(_App(), root, readiness.StartupHealth()) == []


def test_widgets_inside_an_unmapped_container_do_not_count():
    hidden = _Widget(mapped=False, children=[_Widget() for _ in range(readiness.MIN_MAPPED_WIDGETS + 5)])
    root = _Root(widgets=0)
    root._widgets = [hidden]

    problems = readiness.check_ready(_App(), root, readiness.StartupHealth())

    assert any(problem.startswith("panels:") for problem in problems)


def test_a_check_that_itself_fails_counts_as_not_ready():
    def _gone():
        raise RuntimeError("tk gone")

    root = _Root()
    root.winfo_viewable = _gone

    assert readiness.check_ready(_App(), root, readiness.StartupHealth()) == ["window: RuntimeError: tk gone"]


def test_the_provider_registry_check_reads_the_real_registry(monkeypatch):
    import services.providers as registry

    monkeypatch.setattr(registry, "ALL_PROVIDERS", {})
    monkeypatch.setattr(registry, "DEFAULT_ORDER", [])

    problems = readiness.check_ready(_App(), _Root(), readiness.StartupHealth())

    assert "providers: provider registry empty" in problems


def test_an_empty_database_is_still_ready():
    """自检查的是「数据库能查询」，不是「里面有记录」。全新安装同样该通过。"""
    from data import repository

    assert repository.count_entries() == 0
    assert readiness.check_ready(_App(), _Root(), readiness.StartupHealth()) == []


# ── 就绪之后还要稳定运行一个短窗口 ────────────────────────────


def test_confirmation_waits_for_the_stable_window(pending):
    root, app, health = _Root(), _App(), readiness.StartupHealth()

    _started(root, app, health)

    assert st.is_confirmed("nonce-1") is False, "刚就绪就写标记，等于没有稳定窗口"
    assert root.pending_delays() == [readiness.STABLE_WINDOW_MS]
    root.run_next()

    assert st.is_confirmed("nonce-1") is True
    marker = st.read_success()
    assert marker["checks"] == [name for name, _check in readiness.CHECKS]
    assert marker["stableWindowMs"] == readiness.STABLE_WINDOW_MS
    assert marker["startupMs"] >= 0
    assert marker["onExit"] is False
    assert root.jobs == [], "确认之后还在轮询"


def test_polling_continues_until_the_window_is_mapped(pending):
    root, app, health = _Root(viewable=False), _App(), readiness.StartupHealth()

    _started(root, app, health, poll_ms=50)
    assert st.is_confirmed("nonce-1") is False
    assert root.pending_delays() == [50]

    root.viewable = True
    root.run_next()
    assert root.pending_delays() == [readiness.STABLE_WINDOW_MS]
    root.run_next()
    assert st.is_confirmed("nonce-1") is True


def test_a_callback_error_during_the_stable_window_means_no_confirmation(pending):
    root, app, health = _Root(), _App(), readiness.StartupHealth()

    _started(root, app, health)
    health.note_callback_exception()  # 稳定窗口内某个界面回调抛了未捕获异常
    root.run_next()

    assert st.is_confirmed("nonce-1") is False
    assert root.jobs == []


def test_a_callback_error_seen_before_the_first_poll_stops_the_gate_at_once(pending):
    root, app, health = _Root(), _App(), readiness.StartupHealth()
    health.note_callback_exception()

    _started(root, app, health)

    assert st.is_confirmed("nonce-1") is False
    assert root.jobs == [], "界面已经出错就不必再等：独立更新器会回滚"


def test_a_window_that_never_shows_never_confirms(pending):
    root, app, health = _Root(viewable=False), _App(), readiness.StartupHealth()

    _started(root, app, health, timeout=0.0)

    assert st.is_confirmed("nonce-1") is False
    assert root.jobs == [], "等到超时就放弃，不再轮询"


def test_still_not_ready_when_the_deadline_passes_gives_up(pending):
    root, app, health = _Root(viewable=False), _App(), readiness.StartupHealth()
    now = [100.0]

    _started(root, app, health, timeout=30.0, poll_ms=500, clock=lambda: now[0])
    assert root.pending_delays() == [500]

    now[0] = 130.0
    root.run_next()
    assert root.jobs == []
    assert st.is_confirmed("nonce-1") is False


def test_the_readiness_deadline_leaves_the_updater_time_to_roll_back():
    assert readiness.READY_TIMEOUT_SEC + readiness.STABLE_WINDOW_MS / 1000 < st.DEFAULT_CONFIRM_TIMEOUT_SEC


# ── 自检窗口内正常关窗 ────────────────────────────────────────


def test_a_normal_close_during_the_window_confirms_a_ready_build(pending):
    root, app, health = _Root(), _App(), readiness.StartupHealth()
    gate = _started(root, app, health)

    gate.confirm_on_exit()  # 用户看到窗口后正常关闭，不是崩溃

    assert st.is_confirmed("nonce-1") is True
    assert st.read_success()["onExit"] is True
    assert root.jobs == []


def test_a_normal_close_does_not_confirm_a_build_that_was_not_ready(pending):
    root, app, health = _Root(viewable=False), _App(), readiness.StartupHealth()
    gate = _started(root, app, health)

    gate.confirm_on_exit()

    assert st.is_confirmed("nonce-1") is False


def test_closing_after_the_gate_gave_up_does_not_resurrect_the_marker(pending):
    root, app, health = _Root(), _App(), readiness.StartupHealth()
    gate = _started(root, app, health)

    health.note_callback_exception()
    root.run_next()
    gate.confirm_on_exit()

    assert st.is_confirmed("nonce-1") is False


# ── 没有更新在进行 ────────────────────────────────────────────


def test_without_a_pending_update_the_gate_stops_after_the_first_poll():
    root, app, health = _Root(), _App(), readiness.StartupHealth()

    _started(root, app, health)

    assert root.jobs == []
    assert st.read_success() is None


def test_a_pending_update_for_another_version_is_not_ours():
    st.write_pending("0.0.1", "9.9.9", nonce="nonce-2")
    try:
        root, app, health = _Root(), _App(), readiness.StartupHealth()

        _started(root, app, health)

        assert root.jobs == []
        assert st.read_success() is None
    finally:
        st.clear_pending()


def test_the_gate_also_purges_stale_updater_runtimes_without_a_pending_update(tmp_path, monkeypatch):
    """独立更新器的运行时副本由下一次启动清掉——这与有没有更新在进行无关。"""
    runtime = tmp_path / "updates" / "runtime"
    (runtime / "stale-copy").mkdir(parents=True)
    monkeypatch.setattr(st, "runtime_root", lambda: runtime)
    root, app, health = _Root(), _App(), readiness.StartupHealth()

    _started(root, app, health)

    assert not (runtime / "stale-copy").exists()


# ── 标记里带上证据 ────────────────────────────────────────────


def test_confirmation_marker_carries_the_evidence():
    st.write_pending("0.0.1", get_current_version(), nonce="nonce-3")
    try:
        assert st.confirm_pending_update(get_current_version(), evidence={"checks": ["window"], "startupMs": 12})

        marker = st.read_success()
        assert marker["checks"] == ["window"]
        assert marker["startupMs"] == 12
        assert marker["nonce"] == "nonce-3"
    finally:
        st.clear_pending()


def test_evidence_cannot_rewrite_which_update_is_being_confirmed():
    """标记的 nonce 是更新器认领这一次更新的唯一凭据，证据不能覆盖它。"""
    st.write_pending("0.0.1", get_current_version(), nonce="nonce-4")
    try:
        st.confirm_pending_update(get_current_version(), evidence={"nonce": "someone-elses", "to": "9.9.9"})

        marker = st.read_success()
        assert marker["nonce"] == "nonce-4"
        assert marker["to"] == get_current_version()
        assert st.is_confirmed("someone-elses") is False
    finally:
        st.clear_pending()
