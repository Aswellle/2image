import re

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
