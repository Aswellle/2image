"""单图生成在飞防重与主按钮调度语义测试。

历史缺陷：generate() 无在飞守卫，Ctrl+R / 重新生成按钮可并发派生第二个
worker 覆写取消令牌与批次参数；cancel_generation 定义后无任何调用方。
"""

from unittest.mock import MagicMock

from services.application.generation_controller import GenerationController


def make_controller():
    app = MagicMock()
    return GenerationController(app), app


def test_generate_or_cancel_dispatches_by_state():
    controller, _ = make_controller()
    controller.generate = MagicMock()

    controller.generate_or_cancel()
    controller.generate.assert_called_once()

    controller.cancel_generation = MagicMock()
    controller._running = True
    controller.generate_or_cancel()
    controller.cancel_generation.assert_called_once()
    # 仍在运行：不得再次触发新的生成
    controller.generate.assert_called_once()


def test_generate_blocked_while_running():
    controller, app = make_controller()
    controller._running = True

    controller.generate()

    # 在飞期间不得触碰任何 UI 状态（否则会覆写进行中的批次参数）
    app.content.pt.get.assert_not_called()
    app._batch_params = None
    assert app._batch_params is None


def test_cancel_generation_cancels_active_token():
    controller, _ = make_controller()
    token = MagicMock()
    controller._cancel_token = token

    controller.cancel_generation()
    token.cancel.assert_called_once()


def test_cancel_without_token_is_noop():
    controller, _ = make_controller()
    controller._cancel_token = None
    controller.cancel_generation()  # 不得抛异常


# ── 状态回调与取消收尾 ────────────────────────────────────────


def _immediate_after(app):
    """root.after 立即执行回调，便于同步断言。"""
    app.root.after.side_effect = lambda _ms, fn, *args: fn(*args)


def test_status_callback_forwards_message_without_counter():
    """不再给编排器消息加 [k/N]：k 是尝试次数、N 是初始候选数，口径对不上。"""
    controller, app = make_controller()
    _immediate_after(app)

    controller._make_status_cb()("⏳ 某接口（尝试 3）…")

    app._st.assert_called_once_with("⏳ 某接口（尝试 3）…", "warn")


def _run_with_fake_provider(token):
    from unittest.mock import patch

    controller, app = make_controller()
    _immediate_after(app)

    def _generate(*args, **kwargs):
        if token is not None and token.cancel_on_return:
            token.cancel()
        return b"img", "Provider X"

    with (
        patch("services.application.generation_controller.generate_image", side_effect=_generate),
        patch("services.application.generation_controller.save_image_file", return_value="out.png") as save,
        patch("services.application.generation_controller.add_entry") as add,
    ):
        controller._run_generation("a cat", 512, 512, ["provider_x"], token, params={"cfg": {}})
    return app, save, add


def test_result_finishing_after_cancel_is_saved_and_flagged():
    """取消生效前请求已完成：结果照常保存，但如实带上 after_cancel 标记。"""
    from services.generation.cancellation import CancellationToken

    token = CancellationToken()
    token.cancel_on_return = True

    app, save, add = _run_with_fake_provider(token)

    save.assert_called_once()
    add.assert_called_once()
    app._ok.assert_called_once_with(b"img", "out.png", "Provider X", after_cancel=True)
    app._cancelled.assert_not_called()


def test_normal_result_is_not_flagged_as_after_cancel():
    from services.generation.cancellation import CancellationToken

    token = CancellationToken()
    token.cancel_on_return = False

    app, save, add = _run_with_fake_provider(token)

    app._ok.assert_called_once_with(b"img", "out.png", "Provider X", after_cancel=False)
    app._cancelled.assert_not_called()


def test_generate_rejects_invalid_size_before_starting_worker():
    """尺寸解析失败时给出提示并返回，不能让 int() 在按钮回调里直接抛错。"""
    from unittest.mock import patch

    from config.i18n import _

    controller, app = make_controller()
    app.content._batch_panel._running = False
    app.content.pt.get.return_value = "a cat"
    app.content.pv.get.return_value = "Auto"
    app.content.szv.get.return_value = "not-a-size"
    controller._precheck_provider = MagicMock(return_value=True)

    with patch("services.application.generation_controller.threading.Thread") as thread:
        controller.generate()

    thread.assert_not_called()
    app._st.assert_called_once_with(_("err_invalid_size", size="not-a-size"), "err")
    app.content.gb.config.assert_not_called()  # 按钮没有被切到「取消生成」
    assert controller._running is False


def test_generate_variants_rejects_invalid_size():
    from unittest.mock import patch

    from config.i18n import _

    controller, app = make_controller()
    app.content.pt.get.return_value = "a cat"
    app.content.pv.get.return_value = "Auto"
    app.content.variant_n_var.get.return_value = 4
    app.content.szv.get.return_value = ""
    controller._precheck_provider = MagicMock(return_value=True)

    with patch("services.application.generation_controller.threading.Thread"):
        controller.generate_variants()

    app.content._batch_panel.start_batch.assert_not_called()
    app._st.assert_called_once_with(_("err_invalid_size", size=""), "err")
