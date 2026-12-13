#!/usr/bin/env python3
"""
tools/codesign.py — Authenticode 代码签名（可选，凭据驱动）
──────────────────────────────────────────────────────
应用内更新器只校验安装包的 SHA-256，摘要来自 HTTPS 取回的清单——它证明
「拿到的就是发布的那个文件」，不证明「是谁发布的」。代码签名补上后者。
证书只能由项目所有者提供，所以签名是可选的：凭据全部来自环境变量
（CI 用仓库 secrets），没有配置时各命令都明确报告「未配置」，构建照常
进行，产物不带签名。

  CODESIGN_PFX_BASE64     证书与私钥（PKCS#12）的 base64 文本，适合放进 CI secret
  CODESIGN_PFX_FILE       PFX 文件路径，适合本地构建（与上一项二选一）
  CODESIGN_PFX_PASSWORD   PFX 口令，没有口令时留空
  CODESIGN_TIMESTAMP_URL  RFC 3161 时间戳服务，默认 http://timestamp.digicert.com
  CODESIGN_SIGNTOOL       signtool.exe 路径；默认在 PATH 与 Windows SDK 里找
  CODESIGN_EXPECTED_THUMBPRINT  产物门禁要求的签发者证书 SHA-1 指纹（可选）；
                         不给时只要求「签名有效」

命令：
  configured             退出码 0 = 已配置，2 = 未配置
  sign FILE...           签名（SHA-256 摘要 + 时间戳），随后逐个校验：签名有效，
                         且签发者就是这次用的证书；没有凭据、签名失败、签名后
                         校验不通过、时间戳失败都返回非零
  status FILE...         打印每个文件的签名状态；未签名也返回 0
  require-signed FILE... 没有凭据时直接通过（并说明未签名）；有凭据时每个文件
                         都必须是有效签名

签名的口令通过命令行传给 signtool，构建期间在本机进程列表里可见——只在
CI 或自己的构建机上使用。工具自己的输出会把口令替换掉。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ENV_PFX_FILE = "CODESIGN_PFX_FILE"
ENV_PFX_BASE64 = "CODESIGN_PFX_BASE64"
ENV_PASSWORD = "CODESIGN_PFX_PASSWORD"
ENV_TIMESTAMP_URL = "CODESIGN_TIMESTAMP_URL"
ENV_SIGNTOOL = "CODESIGN_SIGNTOOL"
ENV_EXPECTED_THUMBPRINT = "CODESIGN_EXPECTED_THUMBPRINT"

DEFAULT_TIMESTAMP_URL = "http://timestamp.digicert.com"
EXIT_OK, EXIT_FAILED, EXIT_NOT_CONFIGURED = 0, 1, 2
SIGNTOOL_TIMEOUT_SEC = 300
POWERSHELL_TIMEOUT_SEC = 120

# Get-AuthenticodeSignature 的结果压成一行 JSON。路径经环境变量传入，避免引号问题；
# 输出强制 UTF-8，签发者名称里有中文时也不会乱码
_SIGNATURE_QUERY = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$s = Get-AuthenticodeSignature -FilePath $env:CODESIGN_TARGET
[ordered]@{
  status = [string]$s.Status
  signer = $(if ($s.SignerCertificate) { [string]$s.SignerCertificate.Subject })
  thumbprint = $(if ($s.SignerCertificate) { [string]$s.SignerCertificate.Thumbprint })
  message = [string]$s.StatusMessage
} | ConvertTo-Json -Compress
"""


class CodeSignError(RuntimeError):
    """签名配置或操作出错。"""


class NotConfigured(CodeSignError):
    """没有提供签名凭据。"""


def is_configured(env=None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get(ENV_PFX_FILE, "").strip() or env.get(ENV_PFX_BASE64, "").strip())


def signtool_path(explicit: str = "") -> str:
    """找到 signtool.exe：显式路径 → PATH → Windows SDK（版本号最大的那个）。"""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    for name in ("signtool.exe", "signtool"):
        found = shutil.which(name)
        if found:
            candidates.append(found)
            break
    kits = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Windows Kits" / "10" / "bin"
    if kits.is_dir():
        versions = [p for p in kits.iterdir() if p.is_dir() and re.fullmatch(r"\d+(?:\.\d+)+", p.name)]
        versions.sort(key=lambda p: tuple(int(part) for part in p.name.split(".")), reverse=True)
        candidates += [str(version / "x64" / "signtool.exe") for version in versions]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    raise CodeSignError("找不到 signtool.exe：请安装 Windows SDK，或用 CODESIGN_SIGNTOOL 指定路径")


_THUMBPRINT_QUERY = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$c = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($env:CODESIGN_PFX, $env:CODESIGN_PASSWORD)
$c.Thumbprint
"""


# Windows PowerShell 5.1 的模块目录。CI 上 pwsh 7 会把自己的 PSModulePath 传进
# 子进程；5.1 继承后就找不到（或加载失败）自带的 Microsoft.PowerShell.Security，
# Get-AuthenticodeSignature 只剩一条 stderr 错误，退出码照样是 0
_WINDOWS_POWERSHELL_MODULES = r"System32\WindowsPowerShell\v1.0\Modules"


def _powershell_env(shell: str, variables: dict) -> dict:
    env = {**os.environ, **variables}
    if "windowspowershell" in shell.lower():
        # Windows 的环境块里变量名通常是大写：同名不同大小写的键并存时，
        # 传给子进程后谁生效不确定，先把所有现有写法去掉再写规范名
        for name in [key for key in env if key.upper() == "PSMODULEPATH"]:
            env.pop(name)
        root = os.environ.get("SystemRoot", r"C:\Windows")
        env["PSModulePath"] = str(Path(root) / _WINDOWS_POWERSHELL_MODULES)
    return env


def _query_powershell(script: str, variables: dict) -> subprocess.CompletedProcess:
    shell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not shell:
        raise CodeSignError("找不到 powershell.exe，无法查询 Authenticode 签名")
    try:
        return subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            env=_powershell_env(shell, variables),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=POWERSHELL_TIMEOUT_SEC,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise CodeSignError(f"PowerShell 无法运行: {exc}") from exc


def _norm_thumbprint(value) -> str:
    # 先去掉分隔符再转大写：反过来会把小写的十六进制位当成杂字符删掉
    return re.sub(r"[^0-9A-Fa-f]", "", str(value or "")).upper()


def certificate_thumbprint(pfx_path, password: str = "") -> str:
    """签名证书的 SHA-1 指纹（与 Get-AuthenticodeSignature 的 Thumbprint 同一口径）。"""
    done = _query_powershell(_THUMBPRINT_QUERY, {"CODESIGN_PFX": str(pfx_path), "CODESIGN_PASSWORD": password})
    thumbprint = _norm_thumbprint(done.stdout.strip()) if done.returncode == 0 else ""
    if len(thumbprint) != 40:
        # PowerShell 的报错第一行才是原因，后面是调用栈
        lines = (done.stderr or done.stdout or "").strip().splitlines()
        detail = _redact(lines[0][:200], password) if lines else ""
        raise CodeSignError(f"打不开签名证书（PFX 损坏或口令不对）{(': ' + detail) if detail else ''}")
    return thumbprint


class _Certificate:
    """签名用的 PFX：直接用文件，或把 base64 解码到临时文件（用完即删）。"""

    def __init__(self, env: dict) -> None:
        self.env = env
        self.path: Path | None = None
        self.thumbprint = ""
        self._temporary: Path | None = None

    def __enter__(self) -> "_Certificate":
        from_file = self.env.get(ENV_PFX_FILE, "").strip()
        encoded = self.env.get(ENV_PFX_BASE64, "").strip()
        if from_file:
            self.path = Path(from_file)
            if not self.path.is_file():
                raise CodeSignError(f"{ENV_PFX_FILE} 指向的文件不存在: {from_file}")
        elif encoded:
            try:
                data = base64.b64decode("".join(encoded.split()), validate=True)
            except (ValueError, TypeError) as exc:
                raise CodeSignError(f"{ENV_PFX_BASE64} 不是合法的 base64 文本") from exc
            handle, name = tempfile.mkstemp(prefix="2image-codesign-", suffix=".pfx")
            with os.fdopen(handle, "wb") as fh:
                fh.write(data)
            self._temporary = self.path = Path(name)
        else:
            raise NotConfigured("未提供签名凭据：设置 CODESIGN_PFX_BASE64 或 CODESIGN_PFX_FILE")
        self.thumbprint = certificate_thumbprint(self.path, self.env.get(ENV_PASSWORD, ""))
        return self

    def __exit__(self, *_exc) -> None:
        if self._temporary is not None:
            # 私钥不能留在磁盘上；删不掉也不该盖掉真正的错误
            try:
                self._temporary.unlink()
            except OSError:
                pass


def signature_info(path) -> dict:
    """Authenticode 签名状态：status / signer / thumbprint / message。

    status 取 Get-AuthenticodeSignature 的枚举名：Valid、NotSigned、HashMismatch、
    UnknownError 等；查不了（没有 PowerShell、文件不存在）时是 Unknown。
    """
    try:
        done = _query_powershell(_SIGNATURE_QUERY, {"CODESIGN_TARGET": str(path)})
    except CodeSignError as exc:
        return {"status": "Unknown", "signer": None, "thumbprint": None, "message": str(exc)}
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip().splitlines()
        return {"status": "Unknown", "signer": None, "thumbprint": None, "message": detail[-1][:200] if detail else ""}
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return {"status": "Unknown", "signer": None, "thumbprint": None, "message": "无法解析签名查询结果"}
    status = str(data.get("status") or "")
    if not status:
        # 文件不存在或查询本身失败时 Get-AuthenticodeSignature 只写 stderr，
        # 退出码仍是 0；把原因带出来，别把空状态当成一次有效查询
        lines = (done.stderr or "").strip().splitlines()
        message = lines[0][:200] if lines else "签名查询没有返回状态"
        return {"status": "Unknown", "signer": None, "thumbprint": None, "message": message}
    return {
        "status": str(data.get("status") or "Unknown"),
        "signer": data.get("signer") or None,
        "thumbprint": data.get("thumbprint") or None,
        "message": str(data.get("message") or ""),
    }


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _invalid_signature(info: dict, what: str) -> CodeSignError:
    status = info.get("status")
    message = info.get("message") or ""
    return CodeSignError(f"{what} 签名校验未通过（{status}）{(': ' + message) if message else ''}")


def check_signed_by(info: dict, thumbprint: str, what: str) -> None:
    """签名必须有效，而且签发者必须就是指定的那张证书。

    只看「有没有有效签名」不够：文件里若已有别人的签名（给一个已签名的
    文件再签一次时，系统只认第一张），校验照样通过，报出来的却是别人的
    身份。
    """
    if info.get("status") != "Valid":
        raise _invalid_signature(info, what)
    actual = _norm_thumbprint(info.get("thumbprint"))
    if actual != _norm_thumbprint(thumbprint):
        raise CodeSignError(
            f"{what} 的签名者不是指定的证书：文件里是 {info.get('signer') or '未知'}"
            f"（指纹 {actual[:12] or '无'}…），应为 {_norm_thumbprint(thumbprint)[:12]}…"
        )


def sign_files(files, *, env=None, inspector=None) -> list[dict]:
    """用环境变量里的证书签名，并确认每个文件签名后校验有效、签发者就是这张证书。

    signtool 的帮助写着时间戳服务不可达时只给警告、照样签完——没有时间戳的
    签名会随证书过期一起失效，所以这里把时间戳失败也当成失败。
    """
    env = dict(os.environ if env is None else env)
    inspector = inspector or signature_info
    if not is_configured(env):
        raise NotConfigured("未提供签名凭据：设置 CODESIGN_PFX_BASE64 或 CODESIGN_PFX_FILE")
    paths = [Path(f) for f in files]
    if not paths:
        raise CodeSignError("没有给出要签名的文件")
    for path in paths:
        if not path.is_file():
            raise CodeSignError(f"要签名的文件不存在: {path}")
    password = env.get(ENV_PASSWORD, "")
    tool = signtool_path(env.get(ENV_SIGNTOOL, "").strip())
    with _Certificate(env) as certificate:
        command = [
            tool,
            "sign",
            "/fd",
            "SHA256",
            "/tr",
            env.get(ENV_TIMESTAMP_URL, "").strip() or DEFAULT_TIMESTAMP_URL,
            "/td",
            "SHA256",
            "/f",
            str(certificate.path),
        ]
        if password:
            command += ["/p", password]
        command += [str(path) for path in paths]
        try:
            done = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=SIGNTOOL_TIMEOUT_SEC,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise CodeSignError(f"signtool 无法运行: {exc}") from exc
        output = _redact(f"{done.stdout}\n{done.stderr}".strip(), password)
        expected = certificate.thumbprint
    if done.returncode != 0:
        raise CodeSignError(f"signtool 签名失败（退出码 {done.returncode}）:\n{output[-600:]}")
    if re.search(r"timestamp", output, re.IGNORECASE) and re.search(r"warning|error", output, re.IGNORECASE):
        raise CodeSignError(f"签名已写入但时间戳失败，没有时间戳的签名会随证书过期失效:\n{output[-600:]}")
    infos = []
    for path in paths:
        info = inspector(path)
        check_signed_by(info, expected, path.name)
        infos.append(info)
    return infos


def require_signed(files, *, infos=None, expected_thumbprint: str = "", env=None, inspector=None) -> list[str]:
    """产物门禁：没有配置签名凭据时抛 NotConfigured（调用方据此放行并说明未签名）。

    配置了就要求每个文件都带着有效签名；给了 expected_thumbprint（或环境变量
    CODESIGN_EXPECTED_THUMBPRINT）时还要求签发者就是那张证书。infos 是与 files
    逐项对应的签名信息，省略时逐个查询。返回失败说明，空列表 = 通过。
    """
    if not is_configured(env):
        raise NotConfigured("未提供签名凭据")
    failures = [f"{Path(f).name} 不存在，无法核对签名" for f in files if not Path(f).is_file()]
    if failures:
        return failures
    if infos is None:
        infos = [(inspector or signature_info)(Path(f)) for f in files]
    expected = _norm_thumbprint(expected_thumbprint or (env or os.environ).get(ENV_EXPECTED_THUMBPRINT, ""))
    failures = []
    for path, info in zip(files, infos):
        try:
            if expected:
                check_signed_by(info, expected, Path(path).name)
            elif info.get("status") != "Valid":
                raise _invalid_signature(info, Path(path).name)
        except CodeSignError as exc:
            failures.append(str(exc))
    return failures


def _describe(path, info: dict) -> str:
    status = info.get("status")
    if status == "Valid":
        return f"{Path(path).name}: Valid — {info.get('signer')}（SHA-1 指纹 {info.get('thumbprint')}）"
    detail = info.get("message") or ""
    return f"{Path(path).name}: {status}{(' — ' + detail) if detail else ''}"


def main(argv: list[str] | None = None) -> int:
    # 输出里有中文：控制台代码页不是 UTF-8 时也不能因为打印失败而改变退出码
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="codesign", description="Optional Authenticode code signing")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("configured", help="exit code 0 = credentials configured, 2 = not configured")
    for name in ("sign", "status", "require-signed"):
        sub = commands.add_parser(name)
        sub.add_argument("files", nargs="+", help="files to sign or inspect")
        if name == "status":
            sub.add_argument("--json", action="store_true", help="print machine-readable JSON")
    args = parser.parse_args(argv)
    as_json = getattr(args, "json", False)

    if args.command == "configured":
        if is_configured():
            print("[codesign] signing credentials are configured")
            return EXIT_OK
        print("[codesign] signing credentials are not configured")
        return EXIT_NOT_CONFIGURED

    if args.command == "sign":
        try:
            for path, info in zip(args.files, sign_files(args.files)):
                print(f"[codesign] signed: {_describe(path, info)}")
        except NotConfigured as exc:
            print(f"[codesign] {exc}", file=sys.stderr)
            return EXIT_NOT_CONFIGURED
        except CodeSignError as exc:
            print(f"[codesign] FAIL: {exc}", file=sys.stderr)
            return EXIT_FAILED
        return EXIT_OK

    infos = [signature_info(path) for path in args.files]
    if as_json:
        print(
            json.dumps({Path(path).name: info for path, info in zip(args.files, infos)}, ensure_ascii=False, indent=2)
        )
    else:
        for path, info in zip(args.files, infos):
            print(f"[codesign] {_describe(path, info)}")

    if args.command == "status":
        return EXIT_OK
    try:
        failures = require_signed(
            args.files, infos=infos, expected_thumbprint=os.environ.get(ENV_EXPECTED_THUMBPRINT, "")
        )
    except NotConfigured:
        print("[codesign] 未配置签名凭据，产物不带签名（配置 CODESIGN_PFX_BASE64 与 CODESIGN_PFX_PASSWORD 后自动签名）")
        return EXIT_OK
    for failure in failures:
        print(f"[codesign] FAIL: {failure}", file=sys.stderr)
    if failures:
        return EXIT_FAILED
    if os.environ.get(ENV_EXPECTED_THUMBPRINT, "").strip():
        print(f"[codesign] {len(infos)} 个文件都是指定证书的有效签名")
    else:
        print("[codesign] 已配置签名，所有文件都是有效签名（未设置 CODESIGN_EXPECTED_THUMBPRINT，未核对签发者）")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
