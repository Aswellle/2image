#!/usr/bin/env python3
"""
构建 Inno Setup 安装包的工具，集成ICON和版本号管理。
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
import json

DEFAULT_TEMPLATE = os.path.join(os.path.dirname(__file__), "..", "installer", "template.iss")
DEFAULT_ICON = os.path.join(os.path.dirname(__file__), "..", "ICON_256x256.ico")
VERSION_FILE = os.path.join(os.path.dirname(__file__), "..", "version.json")
# 安装向导的简体中文语言文件随仓库自带（Inno Setup 6 不带），见 installer/languages/README.md
DEFAULT_LANGUAGES_DIR = os.path.join(os.path.dirname(__file__), "..", "installer", "languages")
CHINESE_MESSAGES = "ChineseSimplified.isl"


# 模板占位符：全大写加下划线。Inno 自己的常量都是小写（{app}、{group}）
_PLACEHOLDER = re.compile(r"\{([A-Z][A-Z0-9_]{2,})\}")


def render_template(template_text: str, ctx: dict) -> str:
    for k, v in ctx.items():
        template_text = template_text.replace(f"{{{k}}}", str(v))
    # 占位符必须全部替换：漏掉一个，编译出来的安装程序就会缺东西或直接编译失败
    leftover = sorted(set(_PLACEHOLDER.findall(template_text)))
    if leftover:
        raise RuntimeError(f"安装脚本仍有未替换的占位符: {', '.join(leftover)}")
    return template_text


def update_version(version: str):
    data = {"version": version}
    tmp = VERSION_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, VERSION_FILE)
    print(f"已记录新版本号: {version}")


def build(
    app_name: str,
    version: str,
    src_dir: str,
    out_dir: str,
    iscc_path: str,
    output_base: str = None,
    icon_path: str = None,
    languages_dir: str = None,
):
    if not icon_path:
        icon_path = DEFAULT_ICON
    if not languages_dir:
        languages_dir = DEFAULT_LANGUAGES_DIR
    # 模板的 [Languages] 引用这份文件；缺了编译器只会报一句读不到文件，这里先说清楚
    if not os.path.isfile(os.path.join(languages_dir, CHINESE_MESSAGES)):
        print(
            f"缺少安装向导的简体中文语言文件: {os.path.join(languages_dir, CHINESE_MESSAGES)}"
            "（来源与更新方法见 installer/languages/README.md）",
            file=sys.stderr,
        )
        sys.exit(2)
    icon_abspath = os.path.abspath(icon_path)
    icon_basename = os.path.basename(icon_abspath)
    template_path = DEFAULT_TEMPLATE
    with open(template_path, "r", encoding="utf-8") as f:
        template_text = f.read()
    ctx = {
        "APP_NAME": app_name,
        "APP_EXE_NAME": app_name,
        "APP_VERSION": version,
        "OUTPUT_BASE": output_base or app_name,
        "OUTPUT_DIR": os.path.abspath(out_dir).replace("\\", "\\\\"),
        "SRC_DIR": os.path.abspath(src_dir).replace("\\", "\\\\"),
        "ICON_PATH": icon_abspath.replace("\\", "\\\\"),
        "ICON_BASENAME": icon_basename,
        "LANGUAGES_DIR": os.path.abspath(languages_dir).replace("\\", "\\\\"),
    }
    rendered = render_template(template_text, ctx)
    with tempfile.NamedTemporaryFile("w", suffix=".iss", delete=False, encoding="utf-8") as f:
        iss_path = f.name
        f.write(rendered)
    try:
        print(f"生成临时 .iss：{iss_path}")
        cmd = [iscc_path, iss_path]
        print("调用 Inno Setup 编译器:", " ".join(cmd))
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True)
    finally:
        # 编译器只在构建期间需要这份脚本，读完即删，不在临时目录里堆积
        try:
            os.remove(iss_path)
        except OSError:
            pass
    print(proc.stdout)
    if proc.stderr:
        print(proc.stderr, file=sys.stderr)
    if proc.returncode != 0:
        print(f"Inno Setup 编译失败，返回码: {proc.returncode}", file=sys.stderr)
        sys.exit(proc.returncode)
    print("编译完成。输出文件位于 Inno Setup 默认输出目录（通常是 .\\Output）或 .iss 中定义的位置。")
    update_version(version)


def main():
    p = argparse.ArgumentParser(description="Build Inno Setup installer for this project")
    p.add_argument("--app-name", required=True)
    p.add_argument("--version", required=True)
    # template.iss expects the directory containing 2image.exe / 2image_updater.exe
    default_src = str(Path(__file__).resolve().parents[1] / "dist")
    p.add_argument("--src-dir", default=default_src)
    p.add_argument("--out-dir", default="dist")
    p.add_argument("--iscc-path", default="ISCC", help="Path to Inno Setup Compiler (ISCC). If in PATH, just use ISCC")
    p.add_argument(
        "--icon-path",
        default=None,
        help="Path to application icon to include (optional). Defaults to <src-dir>/ICON_256x256.ico",
    )
    p.add_argument("--output-base", default=None, help="Output base filename for the installer")
    args = p.parse_args()
    build(args.app_name, args.version, args.src_dir, args.out_dir, args.iscc_path, args.output_base, args.icon_path)


if __name__ == "__main__":
    main()
