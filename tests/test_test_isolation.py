"""测试隔离的回归：用例不得读写真实的 ~/2image。

2026-10-04 测试覆写过真实配置；之后端到端用例又把几百张 64×64 的测试图写进了
真实的图片目录——隔离夹具只重定向了 file_ownership 那一份路径，
image_service 在导入时另外绑定了一份真实路径。这里从三面守住：

· 保存图片落在临时目录里
· 日志行入队时就记下目标文件，写盘线程晚于用例结束也不会写到真实日志
· 新增「导入期绑定用户数据路径」的模块时，必须同步登记隔离方式
"""

from __future__ import annotations

import ast
import io
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]

# config.settings 里指向用户数据目录的常量
_PATH_CONSTANTS = {"APP_DIR", "IMAGES_DIR", "LOG_FILE", "DB_FILE", "CONFIG_FILE"}

# (导入方模块, 常量) -> 隔离方式；不在表里的导入期绑定会让下面的用例失败
_HANDLED = {
    ("data.file_ownership", "IMAGES_DIR"): "isolate_real_config 重绑定",
    ("data.repository", "DB_FILE"): "isolate_real_config 重绑定",
    ("services.image_service", "IMAGES_DIR"): "isolate_real_config 重绑定",
    ("ui.viewer", "IMAGES_DIR"): "isolate_real_config 重绑定",
    ("services.logger", "LOG_FILE"): "isolate_real_config 重绑定",
    # 由 APP_DIR 在导入期派生的文件名，各自被重绑定
    ("services.generation.budget", "APP_DIR"): "SPEND_FILE 被重绑定",
    ("services.phrase_library", "APP_DIR"): "_CUSTOM_FILE / _USAGE_FILE / _DESC_FILE 被重绑定",
    ("services.prompt_assistant", "APP_DIR"): "_HISTORY_FILE 被重绑定",
    # 只读：菜单把它交给 os.startfile（用例里是替身）
    ("services.application.menu_controller", "APP_DIR"): "只交给 os.startfile",
    ("services.application.menu_controller", "LOG_FILE"): "只交给 os.startfile",
    # 应用内没有调用方（AsyncLogger 仅被再导出）
    ("services.logger.async_logger", "LOG_FILE"): "无调用方",
}


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(buf, format="PNG")
    return buf.getvalue()


def test_settings_path_constants_point_into_the_test_folder(tmp_path):
    """启动失败上报这类代码在调用时才从 config.settings 取路径：模块自身的那一份也必须隔离。

    曾经每跑一次测试，就往用户真实的 debug.log 里写一段带堆栈的「[启动失败]」。
    """
    import config.settings as settings

    home = str(Path.home())
    outside = {
        name: value
        for name, value in vars(settings).items()
        if name.isupper() and isinstance(value, str) and value.startswith(home)
        if not Path(value).resolve().is_relative_to(tmp_path.resolve())
    }
    assert outside == {}, outside


def test_saved_images_land_in_the_isolated_folder(tmp_path):
    from services import image_service

    assert Path(image_service.IMAGES_DIR).resolve() == (tmp_path / "images").resolve(), (
        "image_service 仍然指向真实的图片目录——先断言再保存，避免用例自己往真实目录写文件"
    )

    path = image_service.save_image_file(_png_bytes(), "isolation probe", seed=1, provider="probe")

    try:
        assert Path(path).resolve().is_relative_to(tmp_path.resolve())
    finally:
        Path(path).unlink(missing_ok=True)


def test_queued_log_lines_keep_the_file_they_were_logged_for(monkeypatch, tmp_path):
    """写盘线程是异步的：路径在用例结束后被还原，晚到的写盘不得落到真实日志。"""
    import services.logger as logger

    queued = []
    real_put = logger._QUEUE.put_nowait
    monkeypatch.setattr(
        logger._QUEUE, "put_nowait", lambda item: (queued.append(item), real_put(item))
    )  # 照常入队：写盘线程不能因为队列被换掉而死掉

    first, second = str(tmp_path / "first.log"), str(tmp_path / "second.log")
    monkeypatch.setattr(logger, "LOG_FILE", first)
    logger.log_to_file("logged while the first file was active")
    monkeypatch.setattr(logger, "LOG_FILE", second)  # 用例结束、路径还原

    assert queued == [(first, "logged while the first file was active")]


def _import_time_bindings():
    found = {}
    folders = [ROOT / name for name in ("config", "data", "services", "ui")]
    sources = [ROOT / "main.py"]
    for folder in folders:
        sources += sorted(folder.rglob("*.py"))
    for path in sources:
        rel = path.relative_to(ROOT).with_suffix("").as_posix()
        parts = rel.split("/")
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module != "config.settings":
                continue
            if node.col_offset > 0:  # 函数内的延迟导入在调用时取值
                continue
            for alias in node.names:
                if alias.name in _PATH_CONSTANTS:
                    found[(module, alias.name)] = f"{rel}:{node.lineno}"
    return found


def test_every_import_time_binding_of_a_user_data_path_is_accounted_for():
    """新增模块在导入期绑定用户数据路径时，必须在这里登记隔离方式。"""
    unhandled = {binding: where for binding, where in _import_time_bindings().items() if binding not in _HANDLED}
    assert unhandled == {}, "这些模块在导入期绑定了用户数据路径，但没有登记隔离方式：\n" + "\n".join(
        f"  {where}: from config.settings import {binding[1]}"
        for binding, where in sorted(unhandled.items(), key=lambda kv: kv[1])
    )


def test_registered_bindings_still_exist():
    """登记表不积灰：模块删掉或改成调用时取值后，表里的对应条目要一并删掉。"""
    stale = sorted(binding for binding in _HANDLED if binding not in _import_time_bindings())
    assert stale == [], stale


def test_import_time_code_does_not_use_the_app_log_channel():
    """导入期就会执行的代码不能直接调 log_to_file。

    用例的夹具在导入与收集阶段还没运行，此时 log_to_file 写的是用户真实的
    debug.log（接口模块有语法错误、注册表加载失败时就会写进去）。这类代码
    走标准库 logging：应用启动时装的桥接会把它并入调试日志。
    """
    registry = ast.parse((ROOT / "services" / "providers" / "__init__.py").read_text(encoding="utf-8"))
    used = [
        node.lineno
        for node in ast.walk(registry)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "log_to_file"
    ]
    assert used == [], f"services/providers/__init__.py 在导入期调用了 log_to_file：第 {used} 行"
