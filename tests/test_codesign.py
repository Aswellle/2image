"""tests/test_codesign.py — 可选的 Authenticode 代码签名工具（tools/codesign.py）。

真正的签名需要证书、signtool 和时间戳服务，这里不真签：换成假的 signtool
进程与假的签名查询，只核对工具自己决定的几件事——命令行怎么拼、哪些情况算
失败、口令会不会漏进输出、临时证书文件删没删。真实的 PowerShell 签名查询
只用来读系统自带文件的状态。
"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]

ENV_PFX_FILE = "CODESIGN_PFX_FILE"
ENV_PFX_BASE64 = "CODESIGN_PFX_BASE64"
THUMBPRINT = "A1B2C3D4E5F60718293A4B5C6D7E8F9012345678"
MICROSOFT_THUMBPRINT = "3B77DB29AC72AA6B5880ECB2ED5EC1EC6601D847"

needs_powershell = pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows PowerShell")


@pytest.fixture(scope="module")
def codesign():
    spec = importlib.util.spec_from_file_location("tool_codesign", ROOT / "tools" / "codesign.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _valid(thumbprint: str = THUMBPRINT, signer: str = "CN=2image test") -> dict:
    return {"status": "Valid", "signer": signer, "thumbprint": thumbprint, "message": ""}


def _unsigned() -> dict:
    return {"status": "NotSigned", "signer": None, "thumbprint": None, "message": ""}


def _option(command: list, flag: str) -> str:
    return command[command.index(flag) + 1]


def _system_binary() -> Path:
    return Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"


def _touched(tmp_path, *names) -> list[Path]:
    paths = []
    for name in names:
        path = tmp_path / name
        path.write_bytes(b"MZ")
        paths.append(path)
    return paths


@pytest.fixture
def staged(tmp_path, monkeypatch, codesign):
    """配置齐全的环境：证书能读出指纹，signtool 换成一个只记录命令行的替身。"""
    pfx = tmp_path / "signing.pfx"
    pfx.write_bytes(b"not-a-real-pfx")
    tool = tmp_path / "signtool.exe"
    tool.write_bytes(b"MZ")
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ" + b"\0" * 64)
    calls = []
    outcomes = SimpleNamespace(returncode=0, stdout="Done Adding Additional Store\nSuccessfully signed: 1\n", stderr="")

    def fake_thumbprint(path, password=""):
        assert Path(path) == pfx
        assert password == "s3cret"
        return THUMBPRINT

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(**vars(outcomes))

    monkeypatch.setattr(codesign, "certificate_thumbprint", fake_thumbprint)
    monkeypatch.setattr(codesign.subprocess, "run", fake_run)
    env = {codesign.ENV_PFX_FILE: str(pfx), codesign.ENV_PASSWORD: "s3cret", codesign.ENV_SIGNTOOL: str(tool)}
    return SimpleNamespace(env=env, pfx=pfx, tool=tool, target=target, calls=calls, outcomes=outcomes)


# ── 是否配置 ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    "env, configured",
    [
        ({}, False),
        ({ENV_PFX_BASE64: "   ", ENV_PFX_FILE: ""}, False),
        ({ENV_PFX_FILE: " cert.pfx "}, True),
        ({ENV_PFX_BASE64: "eA=="}, True),
    ],
)
def test_signing_is_off_until_a_certificate_is_configured(codesign, env, configured):
    assert codesign.is_configured(env) is configured


# ── 找 signtool ───────────────────────────────────────────────


def test_signtool_is_taken_from_the_newest_windows_sdk(tmp_path, monkeypatch, codesign):
    kits = tmp_path / "Windows Kits" / "10" / "bin"
    (kits / "10.0.26100.0" / "x64").mkdir(parents=True)
    (kits / "10.0.26100.0" / "x64" / "signtool.exe").write_bytes(b"MZ")
    (kits / "10.0.19041.0" / "x64").mkdir(parents=True)  # 旧版本目录里没有 signtool
    (kits / "arm64").mkdir()  # 不是版本号的目录不参与比较
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.setattr(codesign.shutil, "which", lambda name: None)

    assert codesign.signtool_path() == str(kits / "10.0.26100.0" / "x64" / "signtool.exe")


def test_an_explicit_signtool_path_wins_over_the_one_on_path(tmp_path, monkeypatch, codesign):
    tool = tmp_path / "custom" / "signtool.exe"
    tool.parent.mkdir()
    tool.write_bytes(b"MZ")
    monkeypatch.setattr(codesign.shutil, "which", lambda name: "/usr/bin/signtool")

    assert codesign.signtool_path(str(tool)) == str(tool)


def test_a_missing_signtool_is_reported_as_an_error(tmp_path, monkeypatch, codesign):
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path))
    monkeypatch.setattr(codesign.shutil, "which", lambda name: None)

    with pytest.raises(codesign.CodeSignError, match="找不到 signtool.exe"):
        codesign.signtool_path()


# ── 签名 ──────────────────────────────────────────────────────


def test_signing_runs_signtool_with_digest_timestamp_and_certificate(codesign, staged):
    infos = codesign.sign_files([staged.target], env=staged.env, inspector=lambda path: _valid())

    command = staged.calls[0]
    assert command[:2] == [str(staged.tool), "sign"]
    assert _option(command, "/fd") == "SHA256"
    assert _option(command, "/td") == "SHA256"
    assert _option(command, "/tr") == codesign.DEFAULT_TIMESTAMP_URL
    assert _option(command, "/f") == str(staged.pfx)
    assert _option(command, "/p") == "s3cret"
    assert command[-1] == str(staged.target)
    assert infos == [_valid()]


def test_the_timestamp_service_can_be_replaced_and_an_empty_password_is_not_passed(codesign, staged, monkeypatch):
    monkeypatch.setattr(codesign, "certificate_thumbprint", lambda path, password="": THUMBPRINT)
    env = {**staged.env, codesign.ENV_PASSWORD: "", codesign.ENV_TIMESTAMP_URL: " http://ts.internal:318 "}
    codesign.sign_files([staged.target], env=env, inspector=lambda path: _valid())

    command = staged.calls[0]
    assert _option(command, "/tr") == "http://ts.internal:318"
    assert "/p" not in command


def test_a_failing_signtool_is_an_error_and_the_password_stays_out_of_it(codesign, staged, monkeypatch):
    def failing(command, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="SignTool Error: rejected s3cret for this certificate")

    monkeypatch.setattr(codesign.subprocess, "run", failing)

    with pytest.raises(codesign.CodeSignError, match="退出码 1") as caught:
        codesign.sign_files([staged.target], env=staged.env, inspector=lambda path: _valid())
    assert "s3cret" not in str(caught.value)
    assert "rejected *** for this certificate" in str(caught.value)


def test_a_missing_timestamp_is_an_error_even_though_signtool_exits_cleanly(codesign, staged):
    """没有时间戳的签名会随证书过期一起失效。"""
    staged.outcomes.stderr = "SignTool Warning: No timestamps were available."

    with pytest.raises(codesign.CodeSignError, match="时间戳失败"):
        codesign.sign_files([staged.target], env=staged.env, inspector=lambda path: _valid())


def test_signing_fails_when_the_signature_does_not_verify(codesign, staged):
    untrusted = {
        "status": "UnknownError",
        "signer": "CN=2image test",
        "thumbprint": THUMBPRINT,
        "message": "untrusted root",
    }

    with pytest.raises(codesign.CodeSignError, match=r"签名校验未通过（UnknownError）: untrusted root"):
        codesign.sign_files([staged.target], env=staged.env, inspector=lambda path: untrusted)


def test_signing_fails_when_the_file_reports_another_signer(codesign, staged):
    """给一个已经带签名的文件再签一次，系统只认原来那张：只看「有效」会把别人的签名当成自己的。"""
    other = _valid(thumbprint=MICROSOFT_THUMBPRINT, signer="CN=Microsoft Windows")

    with pytest.raises(codesign.CodeSignError, match="签名者不是指定的证书") as caught:
        codesign.sign_files([staged.target], env=staged.env, inspector=lambda path: other)
    assert "CN=Microsoft Windows" in str(caught.value)
    assert THUMBPRINT[:12] in str(caught.value)


def test_every_file_is_checked_after_signing(codesign, staged):
    second = staged.target.with_name("second.exe")
    second.write_bytes(b"MZ")
    by_name = {staged.target.name: _valid(), second.name: _valid(thumbprint="00" * 20)}

    with pytest.raises(codesign.CodeSignError, match="second.exe"):
        codesign.sign_files([staged.target, second], env=staged.env, inspector=lambda path: by_name[Path(path).name])


def test_signing_refuses_a_missing_file_before_running_anything(codesign, staged):
    with pytest.raises(codesign.CodeSignError, match="不存在"):
        codesign.sign_files([staged.target.with_name("missing.exe")], env=staged.env, inspector=lambda path: _valid())

    assert staged.calls == []


def test_signing_without_a_certificate_says_so_instead_of_running(codesign, staged):
    with pytest.raises(codesign.NotConfigured, match="未提供签名凭据"):
        codesign.sign_files([staged.target], env={}, inspector=lambda path: _valid())

    assert staged.calls == []


def _recording_certificate(codesign, monkeypatch, seen: dict):
    def recording(path, password=""):
        seen["path"] = Path(path)
        seen["bytes"] = seen["path"].read_bytes()
        return THUMBPRINT

    monkeypatch.setattr(codesign, "certificate_thumbprint", recording)


def test_a_base64_certificate_lives_in_a_temporary_file_that_is_removed(codesign, staged, monkeypatch):
    seen = {}
    _recording_certificate(codesign, monkeypatch, seen)
    staged.outcomes.returncode = 1  # 签名失败也必须走完清理
    env = {
        codesign.ENV_PFX_BASE64: base64.b64encode(b"PKCS12-bytes").decode("ascii"),
        codesign.ENV_SIGNTOOL: str(staged.tool),
    }

    with pytest.raises(codesign.CodeSignError, match="退出码 1"):
        codesign.sign_files([staged.target], env=env, inspector=lambda path: _valid())

    assert seen["path"] != staged.pfx
    assert seen["bytes"] == b"PKCS12-bytes"
    assert not seen["path"].exists()


def test_a_base64_certificate_may_arrive_wrapped_across_lines(codesign, staged, monkeypatch):
    """从 CI secret 读出来的 base64 常带换行：解码前先去掉所有空白。"""
    payload = bytes(range(48))
    full = base64.b64encode(payload).decode("ascii")
    seen = {}
    _recording_certificate(codesign, monkeypatch, seen)
    env = {
        codesign.ENV_PFX_BASE64: "\n".join(full[index : index + 16] for index in range(0, len(full), 16)),
        codesign.ENV_SIGNTOOL: str(staged.tool),
    }

    codesign.sign_files([staged.target], env=env, inspector=lambda path: _valid())

    assert seen["bytes"] == payload


@pytest.mark.parametrize(
    "env, message",
    [
        ({ENV_PFX_BASE64: "not base64 **"}, "不是合法的 base64"),
        ({ENV_PFX_BASE64: "   "}, "未提供签名凭据"),
        ({ENV_PFX_FILE: "nowhere.pfx"}, "指向的文件不存在"),
    ],
)
def test_unusable_certificates_are_reported_before_anything_runs(codesign, staged, env, message):
    with pytest.raises(codesign.CodeSignError, match=message):
        codesign.sign_files(
            [staged.target], env={**env, codesign.ENV_SIGNTOOL: str(staged.tool)}, inspector=lambda path: _valid()
        )

    assert staged.calls == []


# ── 产物门禁 ──────────────────────────────────────────────────


def test_checking_a_signature_ignores_the_formatting_of_the_thumbprint(codesign):
    codesign.check_signed_by(_valid(thumbprint=THUMBPRINT.lower()), THUMBPRINT, "app.exe")
    codesign.check_signed_by(_valid(), " ".join(THUMBPRINT[index : index + 2] for index in range(0, 40, 2)), "app.exe")


def test_the_gate_passes_without_credentials_and_says_so(codesign):
    with pytest.raises(codesign.NotConfigured):
        codesign.require_signed(["app.exe"], env={})


def test_the_gate_requires_a_valid_signature_on_every_file(codesign, tmp_path):
    files = _touched(tmp_path, "app.exe", "setup.exe")
    configured = {codesign.ENV_PFX_BASE64: "eA=="}

    assert codesign.require_signed(files, infos=[_valid(), _valid(signer="CN=someone else")], env=configured) == []
    assert codesign.require_signed(files, infos=[_valid(), _unsigned()], env=configured) == [
        "setup.exe 签名校验未通过（NotSigned）"
    ]


def test_the_gate_can_pin_the_signing_certificate(codesign, tmp_path):
    files = _touched(tmp_path, "app.exe", "setup.exe")
    mixed = [_valid(), _valid(thumbprint=MICROSOFT_THUMBPRINT, signer="CN=Microsoft Windows")]
    configured = {codesign.ENV_PFX_BASE64: "eA=="}
    # 指定的签发者也可以放在环境变量里
    pinned = {**configured, codesign.ENV_EXPECTED_THUMBPRINT: THUMBPRINT}

    # 不指定签发者时只要求签名有效
    assert codesign.require_signed(files, infos=mixed, env=configured) == []
    assert codesign.require_signed(files, infos=mixed, env=configured, expected_thumbprint=THUMBPRINT) == [
        "setup.exe 的签名者不是指定的证书：文件里是 CN=Microsoft Windows"
        f"（指纹 {MICROSOFT_THUMBPRINT[:12]}…），应为 {THUMBPRINT[:12]}…"
    ]
    assert len(codesign.require_signed(files, infos=mixed, env=pinned)) == 1
    # 显式给出的签发者优先于环境变量
    both = [_valid(), _valid()]
    assert codesign.require_signed(files, infos=both, env=pinned) == []
    failures = codesign.require_signed(files, infos=both, env=pinned, expected_thumbprint=MICROSOFT_THUMBPRINT)

    assert [failure.split(" ")[0] for failure in failures] == ["app.exe", "setup.exe"]


def test_the_gate_fails_closed_when_the_signature_cannot_be_read(codesign, tmp_path):
    unreadable = {"status": "Unknown", "signer": None, "thumbprint": None, "message": "PowerShell 不可用"}
    files = _touched(tmp_path, "app.exe")

    failures = codesign.require_signed(files, infos=[unreadable], env={codesign.ENV_PFX_BASE64: "eA=="})

    assert failures == ["app.exe 签名校验未通过（Unknown）: PowerShell 不可用"]


def test_the_gate_reports_a_file_that_is_not_there(codesign, tmp_path):
    failures = codesign.require_signed([tmp_path / "missing.exe"], env={codesign.ENV_PFX_BASE64: "eA=="})

    assert failures == ["missing.exe 不存在，无法核对签名"]


def test_the_gate_queries_the_files_itself_when_no_statuses_are_given(codesign, monkeypatch, tmp_path):
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    queried = []
    monkeypatch.setattr(codesign, "signature_info", lambda path: queried.append(path) or _valid())

    assert codesign.require_signed([target], env={codesign.ENV_PFX_BASE64: "eA=="}) == []
    assert queried == [target]


# ── 命令行 ────────────────────────────────────────────────────


def _clear_credentials(monkeypatch, codesign):
    for name in (codesign.ENV_PFX_FILE, codesign.ENV_PFX_BASE64, codesign.ENV_EXPECTED_THUMBPRINT):
        monkeypatch.delenv(name, raising=False)


def test_the_cli_tells_whether_signing_is_configured(codesign, monkeypatch, capsys):
    _clear_credentials(monkeypatch, codesign)

    assert codesign.main(["configured"]) == codesign.EXIT_NOT_CONFIGURED
    monkeypatch.setenv(codesign.ENV_PFX_BASE64, "eA==")
    assert codesign.main(["configured"]) == codesign.EXIT_OK
    assert "configured" in capsys.readouterr().out


def test_the_cli_signs_nothing_without_credentials(codesign, monkeypatch, capsys):
    _clear_credentials(monkeypatch, codesign)

    assert codesign.main(["sign", "app.exe"]) == codesign.EXIT_NOT_CONFIGURED
    assert "未提供签名凭据" in capsys.readouterr().err


def test_the_cli_exits_nonzero_when_signing_fails(codesign, monkeypatch, staged, capsys):
    monkeypatch.setattr(codesign, "certificate_thumbprint", lambda path, password="": THUMBPRINT)
    monkeypatch.setattr(
        codesign.subprocess, "run", lambda command, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="boom")
    )
    monkeypatch.setattr(codesign, "signature_info", lambda path: _valid())
    for name, value in staged.env.items():
        monkeypatch.setenv(name, value)

    assert codesign.main(["sign", str(staged.target)]) == codesign.EXIT_FAILED
    assert "FAIL" in capsys.readouterr().err


def test_the_cli_signs_and_reports_the_signer(codesign, monkeypatch, staged, capsys):
    monkeypatch.setattr(codesign, "certificate_thumbprint", lambda path, password="": THUMBPRINT)
    monkeypatch.setattr(codesign.subprocess, "run", lambda command, **kwargs: SimpleNamespace(**vars(staged.outcomes)))
    monkeypatch.setattr(codesign, "signature_info", lambda path: _valid())
    for name, value in staged.env.items():
        monkeypatch.setenv(name, value)

    assert codesign.main(["sign", str(staged.target)]) == codesign.EXIT_OK
    assert "CN=2image test" in capsys.readouterr().out


def test_the_cli_gate_passes_unconfigured_and_fails_on_an_unsigned_file(codesign, monkeypatch, tmp_path, capsys):
    _clear_credentials(monkeypatch, codesign)
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    monkeypatch.setattr(codesign, "signature_info", lambda path: _unsigned())

    assert codesign.main(["require-signed", str(target)]) == codesign.EXIT_OK
    assert "未配置签名凭据" in capsys.readouterr().out

    monkeypatch.setenv(codesign.ENV_PFX_BASE64, "eA==")
    assert codesign.main(["require-signed", str(target)]) == codesign.EXIT_FAILED
    assert "NotSigned" in capsys.readouterr().err


def test_the_cli_gate_honours_the_pinned_certificate(codesign, monkeypatch, tmp_path, capsys):
    target = _touched(tmp_path, "app.exe")[0]
    monkeypatch.setenv(codesign.ENV_PFX_BASE64, "eA==")
    monkeypatch.setenv(codesign.ENV_EXPECTED_THUMBPRINT, THUMBPRINT)
    monkeypatch.setattr(codesign, "signature_info", lambda path: _valid())

    assert codesign.main(["require-signed", str(target)]) == codesign.EXIT_OK
    assert "指定证书" in capsys.readouterr().out


def test_the_cli_status_command_prints_json_and_never_fails(codesign, monkeypatch, tmp_path, capsys):
    _clear_credentials(monkeypatch, codesign)
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    monkeypatch.setattr(codesign, "signature_info", lambda path: _unsigned())

    assert codesign.main(["status", "--json", str(target)]) == codesign.EXIT_OK
    assert json.loads(capsys.readouterr().out) == {
        "app.exe": {"status": "NotSigned", "signer": None, "thumbprint": None, "message": ""}
    }


# ── 真实的 PowerShell 签名查询（只读，不改任何文件）───────────


@needs_powershell
@pytest.mark.parametrize("content", [b"MZ" + b"\0" * 64, b"plain text, not a program"])
def test_anything_without_a_signature_never_reports_a_valid_one(codesign, tmp_path, content):
    """测试环境里拿不到真实的未签名程序，至少守住底线：不是带签名的程序就不报 Valid，也没有签发者。"""
    target = tmp_path / "app.exe"
    target.write_bytes(content)

    info = codesign.signature_info(target)

    assert info["status"] in {"NotSigned", "UnknownError"}
    assert info["signer"] is None and info["thumbprint"] is None


@needs_powershell
def test_signature_status_of_a_file_that_is_not_there_is_unknown(codesign, tmp_path):
    info = codesign.signature_info(tmp_path / "missing.exe")

    assert info["status"] == "Unknown"


@needs_powershell
def test_signature_status_of_a_windows_system_binary(codesign):
    info = codesign.signature_info(_system_binary())

    assert info["status"] == "Valid"
    assert re.fullmatch(r"[0-9A-F]{40}", info["thumbprint"])
    assert "Microsoft" in info["signer"]


@needs_powershell
def test_the_gate_accepts_a_system_binary_only_for_its_actual_signer(codesign):
    system = _system_binary()
    configured = {codesign.ENV_PFX_BASE64: "eA=="}
    actual = codesign.signature_info(system)["thumbprint"]

    assert codesign.require_signed([system], env=configured) == []
    assert codesign.require_signed([system], env=configured, expected_thumbprint=actual) == []
    assert codesign.require_signed([system], env=configured, expected_thumbprint="00" * 20)


@needs_powershell
def test_cli_exit_code_does_not_depend_on_what_the_console_can_encode(codesign, tmp_path):
    """控制台代码页不是 UTF-8 时，给出的是明确的失败说明，而不是 traceback。"""
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    env = {**os.environ, "PYTHONIOENCODING": "ascii", codesign.ENV_PFX_BASE64: "eA=="}

    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "codesign.py"), "require-signed", str(target)],
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
        timeout=120,
    )

    assert done.returncode == codesign.EXIT_FAILED
    assert "Traceback" not in done.stderr
    assert "[codesign] FAIL:" in done.stderr


# ── 查询环境的稳健性 ────────────────────────────────────────


def test_windows_powershell_does_not_inherit_a_foreign_module_path(codesign, monkeypatch, tmp_path):
    """CI 上 pwsh 7 会把自己的模块目录传进子进程；5.1 继承后连自带的
    Microsoft.PowerShell.Security 都找不到，Get-AuthenticodeSignature 直接失败。"""
    shell = str(tmp_path / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    monkeypatch.setattr(codesign.shutil, "which", lambda name: shell)
    monkeypatch.setenv("PSModulePath", r"C:\Program Files\PowerShell\7\Modules")
    seen = {}

    def fake_run(command, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(codesign.subprocess, "run", fake_run)

    codesign._query_powershell("echo", {})

    expected = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / r"System32\WindowsPowerShell\v1.0\Modules")
    module_paths = {key for key in seen["env"] if key.upper() == "PSMODULEPATH"}
    assert module_paths == {"PSModulePath"}  # 不留下同名不同大小写的第二份
    assert seen["env"]["PSModulePath"] == expected


def test_powershell_7_keeps_the_module_path_it_was_given(codesign):
    env = codesign._powershell_env("pwsh", {})

    lowered = {key.lower(): value for key, value in env.items()}
    assert lowered.get("psmodulepath") == os.environ.get("PSModulePath")


def test_an_empty_status_reports_the_powershell_error(codesign, monkeypatch, tmp_path):
    """文件读不到时退出码仍是 0，错误只在 stderr；不能变成一个空状态的有效查询。"""
    done = SimpleNamespace(
        returncode=0,
        stdout='{"status":"","signer":{},"thumbprint":{},"message":""}',
        stderr="Get-AuthenticodeSignature : File C:" + chr(92) + "x.exe was not found.\nAt line:3 char:6\n",
    )
    monkeypatch.setattr(codesign, "_query_powershell", lambda script, variables: done)

    info = codesign.signature_info(tmp_path / "x.exe")

    assert info["status"] == "Unknown"
    assert info["signer"] is None and info["thumbprint"] is None
    assert info["message"].startswith("Get-AuthenticodeSignature : File")
