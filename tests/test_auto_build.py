import re
from pathlib import Path

import pytest

import auto_build


def test_installer_template_renders_versioned_paths_and_shortcut():
    version = auto_build.get_version()
    script = auto_build.render_installer_script(version)

    assert f"AppVersion={version}" in script
    assert f"OutputBaseFilename=2image-setup-v{version}" in script
    assert f'OutputDir="{auto_build.INSTALLER_OUTPUT_DIR}"' in script
    assert '2image.exe"; DestDir: "{app}"; Flags: ignoreversion' in script
    assert '2image_updater.exe"; DestDir: "{app}"' in script
    assert 'Name: "{userdesktop}\\2image"' in script
    assert "Tasks: desktopicon" in script
    # 模板里的每一个占位符都必须被替换，不只是下面点名的两个：模板新增占位符
    # 而这里漏填时，CI 打出来的安装程序会带着字面量占位符去编译
    placeholders = set(re.findall(r"\{([A-Z][A-Z0-9_]{2,})\}", auto_build.INNO_TEMPLATE.read_text(encoding="utf-8")))
    assert len(placeholders) >= 9
    for name in placeholders:
        assert "{" + name + "}" not in script, name


def test_installer_script_points_the_wizard_at_the_bundled_language_file():
    """CI 用的是这个渲染入口：简体中文语言文件必须在这里就解析成真实路径。"""
    script = auto_build.render_installer_script(auto_build.get_version())

    expected = f'MessagesFile: "{auto_build.LANGUAGES_DIR}\\ChineseSimplified.isl"'
    assert expected in script
    assert (auto_build.LANGUAGES_DIR / "ChineseSimplified.isl").is_file()


def test_render_refuses_to_return_a_script_with_placeholders_left_behind():
    import pytest

    with pytest.raises(RuntimeError, match="LANGUAGES_DIR"):
        auto_build.assert_fully_rendered('MessagesFile: "{LANGUAGES_DIR}\\x.isl"')
    # Inno 自己的常量（小写）和带参数的 {cm:...} 不是占位符
    auto_build.assert_fully_rendered('Filename: "{app}\\2image.exe"; Description: "{cm:LaunchProgram,2image}"')


def test_fixed_appid_keeps_legacy_install_identity():
    """The rename to 2image must NOT fork the install instance: the
    AppId stays pinned to the value derived from the old AppName."""
    script = auto_build.render_installer_script(auto_build.get_version())
    assert "AppId=text2image_pro" in script
    assert "AppName=2image" in script


# ── 代码签名 ──────────────────────────────────────────────────


class _SigningTool:
    """auto_build 只用到这三个名字；它与真实工具是否一致由下一个测试盯着。"""

    CodeSignError = type("CodeSignError", (RuntimeError,), {})

    def __init__(self, configured: bool = True, failing_call: int | None = None) -> None:
        self.configured = configured
        self.failing_call = failing_call
        self.batches: list[list[str]] = []

    def is_configured(self) -> bool:
        return self.configured

    def sign_files(self, files):
        self.batches.append([Path(path).name for path in files])
        if self.failing_call == len(self.batches):
            raise self.CodeSignError("signtool 签名失败（退出码 1）")
        return [{"signer": "CN=2image test", "thumbprint": "AB" * 20} for _ in files]


def _build_with(monkeypatch, tmp_path, tool) -> list[str]:
    """把真实的打包步骤都换成记录器，返回它们被调用的顺序。"""
    order = []
    names = {
        "pyinstaller": "2image.exe",
        "pyinstaller-updater": "2image_updater.exe",
        "inno": "2image-setup-v9.9.9.exe",
    }
    for name in names.values():
        (tmp_path / name).write_bytes(b"MZ")

    def step(name):
        order.append(name)
        return tmp_path / names[name]

    real_sign = tool.sign_files

    def recording_sign(files):
        order.append("sign:" + ",".join(Path(path).name for path in files))
        return real_sign(files)

    monkeypatch.setattr(tool, "sign_files", recording_sign)
    monkeypatch.setattr(auto_build, "_load_codesign", lambda: tool)
    monkeypatch.setattr(auto_build, "check_build_env", lambda: None)
    monkeypatch.setattr(auto_build, "get_version", lambda: "9.9.9")
    monkeypatch.setattr(auto_build, "pyinstaller_build", lambda: step("pyinstaller"))
    monkeypatch.setattr(auto_build, "pyinstaller_updater_build", lambda: step("pyinstaller-updater"))
    monkeypatch.setattr(auto_build, "inno_setup_build", lambda version: step("inno"))
    return order


def test_the_executables_are_signed_before_the_installer_is_compiled(monkeypatch, tmp_path):
    """安装程序把两个可执行文件原样打包进去：它们必须先签好；安装程序编译完再签自己。"""
    order = _build_with(monkeypatch, tmp_path, _SigningTool())

    auto_build.main()

    assert order == [
        "pyinstaller",
        "pyinstaller-updater",
        "sign:2image.exe,2image_updater.exe",
        "inno",
        "sign:2image-setup-v9.9.9.exe",
    ]


def test_the_build_signs_nothing_when_no_certificate_is_configured(monkeypatch, tmp_path):
    order = _build_with(monkeypatch, tmp_path, _SigningTool(configured=False))

    auto_build.main()

    assert order == ["pyinstaller", "pyinstaller-updater", "inno"]


def test_a_failed_signature_stops_the_build_before_the_installer_is_compiled(monkeypatch, tmp_path):
    """请求了签名却照样产出未签名的安装程序，比没有签名功能更糟。"""
    order = _build_with(monkeypatch, tmp_path, _SigningTool(failing_call=1))

    with pytest.raises(RuntimeError, match="代码签名失败：signtool 签名失败"):
        auto_build.main()

    assert order == ["pyinstaller", "pyinstaller-updater", "sign:2image.exe,2image_updater.exe"]


def test_a_failed_installer_signature_still_fails_the_build(monkeypatch, tmp_path):
    order = _build_with(monkeypatch, tmp_path, _SigningTool(failing_call=2))

    with pytest.raises(RuntimeError, match="安装程序代码签名失败"):
        auto_build.main()

    assert order[-1] == "sign:2image-setup-v9.9.9.exe"


def test_the_signing_stage_uses_the_names_the_real_tool_exports():
    real = auto_build._load_codesign()

    assert callable(real.is_configured) and callable(real.sign_files)
    assert issubclass(real.CodeSignError, RuntimeError)
