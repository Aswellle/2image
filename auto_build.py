#!/usr/bin/env python3
"""Build the portable executable and Windows installer."""

import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent
ICON = PROJECT_DIR / "ICON_256x256.ico"
DIST_DIR = PROJECT_DIR / "dist"
BUILD_DIR = PROJECT_DIR / "build"
INSTALLER_DIR = PROJECT_DIR / "installer"
INSTALLER_OUTPUT_DIR = INSTALLER_DIR / "Output"
VERSION_FILE = PROJECT_DIR / "version.json"
INNO_TEMPLATE = INSTALLER_DIR / "template.iss"
LANGUAGES_DIR = INSTALLER_DIR / "languages"  # 安装向导的简体中文语言文件（Inno Setup 6 不带）
ISCC_PATH = "ISCC"
APP_EXE_NAME = "2image"
APP_NAME = "2image"
INSTALLER_BASE = "2image-setup"  # installer asset: 2image-setup-v<ver>.exe


def get_version() -> str:
    try:
        version = json.loads(VERSION_FILE.read_text(encoding="utf-8"))["version"]
    except (OSError, json.JSONDecodeError, KeyError) as exc:
        raise RuntimeError(f"无法读取版本文件: {VERSION_FILE}") from exc
    if not isinstance(version, str) or not version:
        raise RuntimeError(f"版本号无效: {version!r}")
    return version


def check_build_env() -> None:
    """打印构建解释器版本，并提示会显著增大产物的非运行时依赖。

    PyInstaller 会把构建解释器可见的可选依赖一并打包；用户级
    site-packages 里若装有 numpy/cryptography 等，产物可能膨胀数倍。
    spec 已排除这些模块，但干净 venv 仍是更可靠的发版方式。
    """
    import importlib.metadata as md

    def ver(name: str) -> str | None:
        try:
            return md.version(name)
        except md.PackageNotFoundError:
            return None

    pillow = ver("Pillow") or "?"
    pyinstaller = ver("pyinstaller") or "?"
    print(f"构建环境: Python {sys.version.split()[0]}, Pillow {pillow}, PyInstaller {pyinstaller}")
    try:
        pillow_major = int(pillow.split(".")[0])
    except ValueError:
        pillow_major = 0
    if pillow_major >= 11:
        print(
            "[warn] Pillow 版本超出 requirements.txt 的 <11 约束；"
            "建议在干净 venv 中构建（pip install -r requirements.txt pyinstaller）。"
        )
    extras = [name for name in ("numpy", "cryptography", "qh3", "jh2", "bcrypt", "brotli") if ver(name)]
    if extras:
        print(f"[warn] 构建环境存在非运行时依赖: {', '.join(extras)}（spec 已排除；干净 venv 更可靠）")


def _run(command: list[str], label: str, check: bool = True) -> None:
    print(f"{label}: {' '.join(command)}")
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.stdout:
        print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)
    if result.returncode and check:
        raise RuntimeError(f"{label}失败，退出码: {result.returncode}")


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"未生成{label}: {path}")
    return path


def _clean_output_dirs() -> None:
    for directory in (DIST_DIR, BUILD_DIR, INSTALLER_OUTPUT_DIR):
        if directory.exists():
            shutil.rmtree(directory)
            print(f"已清除: {directory}")


def pyinstaller_build() -> Path:
    _clean_output_dirs()
    # SUP-001: 构建期获取字体（锁定版本+SHA256），失败仅告警（运行时回退）
    _run([sys.executable, str(PROJECT_DIR / "tools" / "fetch_fonts.py")], "获取打包字体", check=False)
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            f"--distpath={DIST_DIR}",
            f"--workpath={BUILD_DIR}",
            str(PROJECT_DIR / "main.spec"),
        ],
        "运行 PyInstaller",
    )
    return _require_file(DIST_DIR / f"{APP_EXE_NAME}.exe", "便携版可执行文件")


def pyinstaller_updater_build() -> Path:
    """Build the standalone update runner into dist/ so the Inno Setup
    installer bundles it (template.iss picks it up from SRC_DIR)."""
    _run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            f"--distpath={DIST_DIR}",
            f"--workpath={BUILD_DIR / 'updater'}",
            str(PROJECT_DIR / "tools" / "updater" / "updater.spec"),
        ],
        "运行 PyInstaller（独立更新器）",
    )
    return _require_file(DIST_DIR / "2image_updater.exe", "独立更新器")


# 模板占位符：全大写加下划线。Inno 自己的常量都是小写（{app}、{group}）
_PLACEHOLDER = re.compile(r"\{([A-Z][A-Z0-9_]{2,})\}")


def assert_fully_rendered(script: str) -> None:
    """占位符必须全部替换：漏掉一个，编译出来的安装程序就会缺东西或直接编译失败。"""
    leftover = sorted(set(_PLACEHOLDER.findall(script)))
    if leftover:
        raise RuntimeError(f"安装脚本仍有未替换的占位符: {', '.join(leftover)}")


def render_installer_script(version: str) -> str:
    template = INNO_TEMPLATE.read_text(encoding="utf-8")
    values = {
        "APP_NAME": APP_NAME,
        "APP_VERSION": version,
        "APP_EXE_NAME": APP_EXE_NAME,
        "OUTPUT_BASE": f"{INSTALLER_BASE}-v{version}",
        "OUTPUT_DIR": str(INSTALLER_OUTPUT_DIR),
        "SRC_DIR": str(DIST_DIR),
        "ICON_PATH": str(ICON),
        "ICON_BASENAME": ICON.name,
        "LANGUAGES_DIR": str(LANGUAGES_DIR),
    }
    for key, value in values.items():
        template = template.replace(f"{{{key}}}", value)
    assert_fully_rendered(template)
    return template


def write_installer_script(version: str) -> Path:
    script = INSTALLER_DIR / f"auto_{version}.iss"
    script.write_text(render_installer_script(version), encoding="utf-8")
    return script


def inno_setup_build(version: str) -> Path:
    script = write_installer_script(version)
    _run([ISCC_PATH, str(script)], "运行 Inno Setup")
    return _require_file(
        INSTALLER_OUTPUT_DIR / f"{INSTALLER_BASE}-v{version}.exe",
        "Windows 安装程序",
    )


def _load_codesign():
    """按文件路径加载 tools/codesign.py：不依赖 sys.path 里有没有同名的包。"""
    spec = importlib.util.spec_from_file_location("codesign", PROJECT_DIR / "tools" / "codesign.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sign_artifacts(stage: str, files: list[Path]) -> bool:
    """有签名凭据才签名，签名后由工具逐个核对签发者；返回这次有没有签。

    签名失败必须中止构建：请求了签名却照样产出未签名的安装程序，比没有
    签名功能更糟——发版的人会以为签过了。
    """
    codesign = _load_codesign()
    if not codesign.is_configured():
        print(f"[codesign] 未配置签名凭据，{stage}不带签名（设置 CODESIGN_PFX_BASE64 或 CODESIGN_PFX_FILE 后自动签名）")
        return False
    try:
        infos = codesign.sign_files(files)
    except codesign.CodeSignError as exc:
        raise RuntimeError(f"{stage}代码签名失败：{exc}") from exc
    for path, info in zip(files, infos):
        print(f"[codesign] 已签名 {path.name}: {info.get('signer')}（SHA-1 指纹 {info.get('thumbprint')}）")
    return True


def main() -> None:
    check_build_env()
    version = get_version()
    portable_exe = pyinstaller_build()
    updater_exe = pyinstaller_updater_build()
    # 安装程序把这两个可执行文件原样打包进去：先签好它们，再编译安装程序
    sign_artifacts("便携版与独立更新器", [portable_exe, updater_exe])
    installer_exe = inno_setup_build(version)
    sign_artifacts("安装程序", [installer_exe])
    print("全部打包流程完成！")
    print(f"便携版: {portable_exe}")
    print(f"独立更新器: {updater_exe}")
    print(f"安装版: {installer_exe}")


if __name__ == "__main__":
    main()
