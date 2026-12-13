"""
services/updater/readiness.py — 新版本启动自检（更新完成标记的证据）
─────────────────────────────────────────────────────────────────
更新是否成功不能只看新版本「启动了 1.2 秒」：进程起来、定时器转了一圈，
不等于窗口画出来了、数据库读得了、接口注册表加载完了。

新版本启动后由入口启动一个 StartupGate：
  1. 轮询一组只读检查（见 CHECKS），全部通过算「就绪」；
  2. 就绪后再稳定运行一个短窗口（STABLE_WINDOW_MS），期间界面回调没有
     抛出未捕获异常；
  3. 这时才写完成标记（带检查项与耗时），独立更新器据此认定更新成功、
     删除回滚备份。

任何一项到超时仍不通过、或界面回调出了未捕获异常，都不写标记：独立
更新器等到确认超时会结束新版本、恢复旧版本。用户在自检窗口内正常关窗
不算崩溃——此刻各项检查都通过，照常确认。
"""

from __future__ import annotations

import time
from typing import Callable

from services.logger import log_to_file
from services.updater import state as upd_state
from services.updater.version import get_current_version

# 轮询间隔与「等待就绪」的上限。上限加上稳定窗口必须低于独立更新器的确认
# 超时（DEFAULT_CONFIRM_TIMEOUT_SEC），否则更新器先超时回滚。
POLL_MS = 500
READY_TIMEOUT_SEC = 60.0
# 就绪之后还要稳定运行的时长：拦下「起来之后马上出错」的版本
STABLE_WINDOW_MS = 2500
# 主窗口里至少要有这么多控件完成布局。真实界面有数百个；只看「窗口可见」
# 的话，一个空窗口也能通过
MIN_MAPPED_WIDGETS = 20


class StartupHealth:
    """启动以来的界面健康信号；由入口的异常上报器累加。"""

    __slots__ = ("callback_faults",)

    def __init__(self) -> None:
        self.callback_faults = 0

    def note_callback_exception(self) -> None:
        self.callback_faults += 1


def _check_window(app, root, health):
    # 窗口被最小化时 winfo_viewable() 为 0：更新后新窗口一弹出就被用户
    # 最小化是正常操作（窗口映射过才会进入 iconic），不能当成没显示
    if root.winfo_viewable() or root.state() == "iconic":
        return None
    return "window not shown"


def _check_panels(app, root, health):
    # 窗口显示出来了但里面是空的，同样是坏的：主界面要有成片的控件完成布局
    if _count_mapped(root) < MIN_MAPPED_WIDGETS:
        return f"main panel not laid out (mapped widgets < {MIN_MAPPED_WIDGETS})"


def _count_mapped(widget) -> int:
    total = 0
    for child in widget.winfo_children():
        if child.winfo_ismapped():
            total += 1 + _count_mapped(child)
    return total


def _check_database(app, root, health):
    from data.repository import count_entries

    if not isinstance(count_entries(), int):
        return "database not queryable"


def _check_config(app, root, health):
    cfg = getattr(app, "cfg", None)
    if not isinstance(cfg, dict) or not cfg:
        return "config not loaded"


def _check_providers(app, root, health):
    from services.providers import ALL_PROVIDERS, DEFAULT_ORDER

    if not ALL_PROVIDERS or not DEFAULT_ORDER:
        return "provider registry empty"


def _check_no_ui_errors(app, root, health):
    if health.callback_faults:
        return f"{health.callback_faults} uncaught UI callback error(s)"


# (名称, 检查)。检查返回未通过的原因，None 表示通过
CHECKS = (
    ("window", _check_window),
    ("panels", _check_panels),
    ("database", _check_database),
    ("config", _check_config),
    ("providers", _check_providers),
    ("no_ui_errors", _check_no_ui_errors),
)


def check_ready(app, root, health: StartupHealth) -> list[str]:
    """逐项检查；返回未通过项（``名称: 原因``），空列表表示已就绪。

    检查自身抛错同样算未通过：自检失效时不能默认新版本没问题。
    """
    problems: list[str] = []
    for name, check in CHECKS:
        try:
            reason = check(app, root, health)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
        if reason:
            problems.append(f"{name}: {reason}")
    return problems


class StartupGate:
    """新版本的启动自检：就绪 → 稳定运行一个短窗口 → 写完成标记。

    ``root``/``app`` 按属性鸭子类型使用（after / winfo_viewable /
    winfo_ismapped / cfg / content），本模块不依赖 tkinter。
    """

    def __init__(
        self,
        root,
        app,
        health: StartupHealth,
        *,
        timeout: float = READY_TIMEOUT_SEC,
        poll_ms: int = POLL_MS,
        stable_ms: int = STABLE_WINDOW_MS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root = root
        self.app = app
        self.health = health
        self.timeout = float(timeout)
        self.poll_ms = int(poll_ms)
        self.stable_ms = int(stable_ms)
        self._clock = clock
        self._started = clock()
        self._armed = False  # 已确认有更新在等这个版本确认
        self._finished = False  # 已确认或已放弃：不再轮询
        self._pending_after = None  # 排定中的那一个定时器

    def _schedule(self, delay_ms: int, step: Callable[[], None]) -> None:
        self._pending_after = self.root.after(delay_ms, step)

    def _drop_scheduled(self) -> None:
        if self._pending_after is not None:
            try:
                self.root.after_cancel(self._pending_after)
            except Exception:
                pass  # 定时器已经触发过，或者窗口已经没了
            self._pending_after = None

    def start(self) -> None:
        """在主循环里排定第一次自检；没有更新在等确认时，第一次轮询即结束。"""
        self._schedule(self.poll_ms, self._poll)

    def _poll(self) -> None:
        if self._finished:
            return
        self._pending_after = None
        if not self._armed:
            self._armed = True
            # 独立更新器留下的运行时副本由下一次启动清掉，与有没有更新在进行无关
            upd_state.purge_runtime_dirs()
            pending = upd_state.read_pending()
            if not pending or str(pending.get("to")) != get_current_version():
                self._finished = True
                return
        problems = self.check()
        if not problems:
            self._schedule(self.stable_ms, self._stable_tick)
            return
        if self.health.callback_faults or self._clock() - self._started >= self.timeout:
            self._give_up(problems)
            return
        self._schedule(self.poll_ms, self._poll)

    def _stable_tick(self) -> None:
        if self._finished:
            return
        self._pending_after = None
        problems = self.check()
        if problems:
            self._give_up(problems)
        else:
            self._confirm(on_exit=False)

    def check(self) -> list[str]:
        return check_ready(self.app, self.root, self.health)

    def confirm_on_exit(self) -> None:
        """用户在自检窗口内正常关闭了主窗口：不是崩溃。

        此刻各项检查都通过，这个版本就是可用的，照常写完成标记——否则
        独立更新器会把「进程退出」当成失败，回滚一个其实没问题的版本。
        """
        if self._finished:
            return
        if not self.check():
            self._confirm(on_exit=True)

    def _confirm(self, *, on_exit: bool) -> None:
        self._finished = True
        self._drop_scheduled()
        version = get_current_version()
        evidence = {
            "checks": [name for name, _check in CHECKS],
            "startupMs": int(max(0.0, self._clock() - self._started) * 1000),
            "stableWindowMs": self.stable_ms,
            "onExit": on_exit,
        }
        if upd_state.confirm_pending_update(version, evidence=evidence):
            how = "用户正常关窗时确认" if on_exit else f"稳定运行 {self.stable_ms / 1000:.1f}s"
            log_to_file(
                f"[更新] 新版本 v{version} 启动自检通过（{'/'.join(evidence['checks'])}），{how}，已写入完成标记"
            )

    def _give_up(self, problems: list[str]) -> None:
        self._finished = True
        self._drop_scheduled()
        detail = "; ".join(problems)
        upd_state.append_update_log(f"new build v{get_current_version()} did not confirm itself: {detail}")
        log_to_file(f"[更新] 新版本 v{get_current_version()} 启动自检未通过，不写完成标记：{detail}")
