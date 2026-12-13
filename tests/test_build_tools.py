"""tests/test_build_tools.py — 发版链上的脚本与工作流约定。

· SBOM 生成：查不到依赖列表时必须报错，不能产出一份“看起来有效”的空清单；
  给出 --binary 时把每个发布产物的大小、SHA-256 与签名状态记进构建元数据
· 更新清单生成：产物必须通过客户端同一套校验，否则不许写出
· Inno 安装包构建：临时 .iss 脚本在编译结束后清理；向导提供简体中文与英文，
  自带的语言文件必须是上游原样
· 发版版本一致性校验：tag 与 version.json 不一致时返回非零
· CI 工作流：带写权限的发版 job 里，第三方 action 固定到具体提交
· 发布顺序：草稿传齐资产并核对之后才发布，发布后按应用内更新器的通道复核
· 代码签名：可选；构建步骤拿得到证书，最终发布的文件在上传前核对签名
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"tool_{name}", ROOT / "tools" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def sbom():
    return _load("generate_sbom")


def _pip_run(returncode: int, stdout: str):
    def _run(cmd, **kwargs):
        assert cmd[1:4] == ["-m", "pip", "list"], cmd
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr="pip is broken")

    return _run


# ── SBOM ──────────────────────────────────────────────────────


def test_sbom_lists_the_installed_packages(sbom, tmp_path, monkeypatch):
    monkeypatch.setattr(sbom, "get_git_sha", lambda: "abc123")
    monkeypatch.setattr(sbom, "get_git_tag", lambda: "v9.9.9")
    monkeypatch.setattr(sbom.subprocess, "run", _pip_run(0, json.dumps([{"name": "Pillow", "version": "10.4.0"}])))

    meta = sbom.generate_sbom(str(ROOT), str(tmp_path))

    assert meta["version"] == json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["version"]
    doc = json.loads((tmp_path / "SBOM.spdx.json").read_text(encoding="utf-8"))
    assert [p["name"] for p in doc["packages"]] == ["2image", "Pillow"]
    assert doc["packages"][1]["versionInfo"] == "10.4.0"


def test_sbom_fails_loudly_when_pip_cannot_be_queried(sbom, tmp_path, monkeypatch):
    """静默产出一份没有依赖的清单，比没有清单更糟：它看起来是有效的。"""
    monkeypatch.setattr(sbom, "get_git_sha", lambda: "abc123")
    monkeypatch.setattr(sbom, "get_git_tag", lambda: "v9.9.9")
    monkeypatch.setattr(sbom.subprocess, "run", _pip_run(1, ""))

    with pytest.raises(RuntimeError, match="pip list failed"):
        sbom.generate_sbom(str(ROOT), str(tmp_path))

    assert not (tmp_path / "SBOM.spdx.json").exists()


def test_sbom_fails_on_unparseable_pip_output(sbom, monkeypatch):
    monkeypatch.setattr(sbom.subprocess, "run", _pip_run(0, "not json at all"))

    with pytest.raises(RuntimeError, match="invalid JSON"):
        sbom.get_dependencies()


def test_sbom_namespace_is_unique_per_document(sbom, tmp_path, monkeypatch):
    """SPDX 要求每个文档的命名空间唯一：同一版本重复构建也不能相同。"""
    monkeypatch.setattr(sbom, "get_git_sha", lambda: "abc123")
    monkeypatch.setattr(sbom, "get_git_tag", lambda: "v9.9.9")
    monkeypatch.setattr(sbom.subprocess, "run", _pip_run(0, "[]"))

    sbom.generate_sbom(str(ROOT), str(tmp_path / "a"))
    sbom.generate_sbom(str(ROOT), str(tmp_path / "b"))

    ns_a = json.loads((tmp_path / "a" / "SBOM.spdx.json").read_text(encoding="utf-8"))["documentNamespace"]
    ns_b = json.loads((tmp_path / "b" / "SBOM.spdx.json").read_text(encoding="utf-8"))["documentNamespace"]
    assert ns_a != ns_b
    assert re.search(r"-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$", ns_a), ns_a


def _quiet_pip(monkeypatch, sbom) -> None:
    monkeypatch.setattr(sbom, "get_git_sha", lambda: "abc123")
    monkeypatch.setattr(sbom, "get_git_tag", lambda: "v9.9.9")
    monkeypatch.setattr(sbom.subprocess, "run", _pip_run(0, "[]"))


def test_build_metadata_records_each_released_binary_with_its_signature(sbom, tmp_path, monkeypatch):
    """发布出来的文件带不带签名、由谁签、是哪份字节：事后能从元数据里查到。"""
    _quiet_pip(monkeypatch, sbom)
    binary = tmp_path / "app.exe"
    binary.write_bytes(b"MZ-payload")
    queried = []

    def reader(path):
        queried.append(Path(path))
        return {"status": "NotSigned", "signer": None, "thumbprint": None}

    meta = sbom.generate_sbom(str(ROOT), str(tmp_path / "out"), binaries=[("app.exe", binary)], signature_reader=reader)

    assert queried == [binary]
    assert meta["artifacts"] == [
        {
            "name": "app.exe",
            "size": 10,
            "sha256": hashlib.sha256(b"MZ-payload").hexdigest(),
            "signature": {"status": "NotSigned", "signer": None, "thumbprint": None},
        }
    ]
    saved = json.loads((tmp_path / "out" / "build-metadata.json").read_text(encoding="utf-8"))
    assert saved["artifacts"] == meta["artifacts"]


def test_build_metadata_does_not_grow_an_artifacts_entry_unasked(sbom, tmp_path, monkeypatch):
    _quiet_pip(monkeypatch, sbom)

    meta = sbom.generate_sbom(str(ROOT), str(tmp_path), signature_reader=lambda path: pytest.fail("nothing to read"))

    assert "artifacts" not in meta


def test_a_released_binary_that_is_missing_is_an_error(sbom, tmp_path, monkeypatch):
    """名字对不上路径时多半是工作流写错了：元数据里不能少记一个发布文件。"""
    _quiet_pip(monkeypatch, sbom)

    with pytest.raises(RuntimeError, match=r"released binary not found: .*\(app.exe\)"):
        sbom.generate_sbom(
            str(ROOT),
            str(tmp_path / "out"),
            binaries=[("app.exe", tmp_path / "missing.exe")],
            signature_reader=lambda path: None,
        )

    assert not (tmp_path / "out" / "build-metadata.json").exists()


@pytest.mark.parametrize("value", ["app.exe", "=dist/app.exe", "app.exe=", "   "])
def test_a_binary_argument_needs_a_name_and_a_path(sbom, value):
    with pytest.raises(ValueError, match="NAME=PATH"):
        sbom.parse_binary(value)


def test_the_sbom_command_line_records_binaries_and_fails_loudly(sbom, tmp_path, monkeypatch, capsys):
    _quiet_pip(monkeypatch, sbom)
    monkeypatch.setattr(
        sbom, "signature_status", lambda path: {"status": "Unknown", "signer": None, "thumbprint": None}
    )
    binary = tmp_path / "app.exe"
    binary.write_bytes(b"MZ")

    common = ["--src-dir", str(ROOT), "--binary", f"app.exe={binary}"]

    assert sbom.main([*common, "--out-dir", str(tmp_path / "ok")]) == 0
    saved = json.loads((tmp_path / "ok" / "build-metadata.json").read_text(encoding="utf-8"))
    assert [artifact["name"] for artifact in saved["artifacts"]] == ["app.exe"]
    assert (
        sbom.main([*common, "--out-dir", str(tmp_path / "no"), "--binary", f"updater.exe={tmp_path / 'no.exe'}"]) == 1
    )
    assert "not found" in capsys.readouterr().err
    assert sbom.main(["--src-dir", str(ROOT), "--out-dir", str(tmp_path / "bad"), "--binary", "app.exe"]) == 1
    assert "NAME=PATH" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("powershell.exe") is None, reason="needs Windows PowerShell")
def test_signature_status_is_read_from_the_real_signature_query(sbom):
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"

    info = sbom.signature_status(system)

    assert info == {"status": "Valid", "signer": info["signer"], "thumbprint": info["thumbprint"]}
    assert "Microsoft" in info["signer"]
    assert re.fullmatch(r"[0-9A-F]{40}", info["thumbprint"])


# ── 更新清单 ──────────────────────────────────────────────────


def _manifest_main(monkeypatch, *argv: str) -> int:
    gum = _load("generate_update_manifest")
    monkeypatch.setattr(sys, "argv", ["generate_update_manifest", *argv])
    return gum.main()


def test_generated_manifest_passes_the_clients_own_validation(tmp_path, monkeypatch):
    """应用内更新只认 update.json：CI 生成的清单必须能被客户端原样接受。"""
    from services.updater.manifest import validate_manifest

    installer = tmp_path / "2image-setup-v9.9.9.exe"
    installer.write_bytes(b"fake installer bytes")
    out = tmp_path / "dist" / "update.json"

    rc = _manifest_main(
        monkeypatch, "--version", "9.9.9", "--tag", "v9.9.9", "--installer", str(installer), "--out", str(out)
    )

    assert rc == 0
    manifest = validate_manifest(json.loads(out.read_text(encoding="utf-8")))
    assert manifest.installer.sha256 == hashlib.sha256(b"fake installer bytes").hexdigest()
    assert manifest.installer.size == len(b"fake installer bytes")
    assert (
        manifest.installer.download_url
        == "https://github.com/Aswellle/2image/releases/download/v9.9.9/2image-setup-v9.9.9.exe"
    )


def test_manifest_is_refused_when_the_client_would_reject_it(tmp_path, monkeypatch):
    installer = tmp_path / "2image setup.exe"  # 空格：客户端的 fileName 规则不接受
    installer.write_bytes(b"x")
    out = tmp_path / "update.json"

    assert (
        _manifest_main(
            monkeypatch, "--version", "9.9.9", "--tag", "v9.9.9", "--installer", str(installer), "--out", str(out)
        )
        == 1
    )
    assert not out.exists()


def test_manifest_is_refused_without_an_installer(tmp_path, monkeypatch):
    out = tmp_path / "update.json"

    assert (
        _manifest_main(
            monkeypatch,
            "--version",
            "9.9.9",
            "--tag",
            "v9.9.9",
            "--installer",
            str(tmp_path / "missing.exe"),
            "--out",
            str(out),
        )
        == 1
    )
    assert not out.exists()


# ── Inno 安装包构建脚本 ───────────────────────────────────────


def test_installer_build_removes_its_temporary_script(tmp_path, monkeypatch):
    bii = _load("build_inno_installer")
    created = []
    real_ntf = tempfile.NamedTemporaryFile

    def tracking_ntf(*args, **kwargs):
        handle = real_ntf(*args, **kwargs)
        created.append(handle.name)
        return handle

    compiled = []
    monkeypatch.setattr(bii.tempfile, "NamedTemporaryFile", tracking_ntf)
    monkeypatch.setattr(
        bii.subprocess,
        "run",
        lambda cmd, **kwargs: compiled.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    monkeypatch.setattr(bii, "VERSION_FILE", str(tmp_path / "version.json"))

    bii.build("2image", "9.9.9", "src", str(tmp_path), "ISCC")

    assert len(created) == 1 and compiled[0] == ["ISCC", created[0]]
    assert not Path(created[0]).exists(), "编译结束后临时 .iss 不应留在临时目录"
    assert json.loads(Path(bii.VERSION_FILE).read_text(encoding="utf-8")) == {"version": "9.9.9"}


def test_installer_build_cleans_up_when_the_compiler_cannot_start(tmp_path, monkeypatch):
    bii = _load("build_inno_installer")
    created = []
    real_ntf = tempfile.NamedTemporaryFile

    def tracking_ntf(*args, **kwargs):
        handle = real_ntf(*args, **kwargs)
        created.append(handle.name)
        return handle

    def missing_compiler(cmd, **kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(bii.tempfile, "NamedTemporaryFile", tracking_ntf)
    monkeypatch.setattr(bii.subprocess, "run", missing_compiler)
    monkeypatch.setattr(bii, "VERSION_FILE", str(tmp_path / "version.json"))

    with pytest.raises(FileNotFoundError):
        bii.build("2image", "9.9.9", "src", str(tmp_path), "ISCC")

    assert not Path(created[0]).exists()


# ── 安装向导的简体中文 ────────────────────────────────────────

_LANGUAGES_DIR = ROOT / "installer" / "languages"
_UPSTREAM_SHA256 = "e0b0b350e2245f3c5e65586dfe43d574f6e7f06f2261149aba284954b3fc9a8d"


def _template() -> str:
    return (ROOT / "installer" / "template.iss").read_text(encoding="utf-8")


def test_installer_wizard_offers_chinese_and_english_and_follows_the_ui_language():
    template = _template()

    # 按 Windows 界面语言自动选；两者都不是时才显示语言选择框
    assert re.search(r"^ShowLanguageDialog=auto$", template, flags=re.MULTILINE)
    languages = re.findall(r'^Name: "([a-z]+)"; MessagesFile: "([^"]+)"$', template, flags=re.MULTILINE)
    assert [name for name, _file in languages] == ["english", "chinesesimp"]
    assert languages[0][1] == "compiler:Default.isl", "英文始终取编译器自带的"
    assert languages[1][1] == r"{LANGUAGES_DIR}\ChineseSimplified.isl"


def test_every_wizard_string_the_project_writes_exists_in_both_languages():
    template = _template()

    used = set(re.findall(r"\{cm:([A-Za-z0-9]+)", template))
    assert used, "模板里没有引用任何自定义文案"
    for language in ("english", "chinesesimp"):
        defined = set(re.findall(rf"^{language}\.([A-Za-z0-9]+)=", template, flags=re.MULTILINE))
        assert used <= defined, f"{language} 缺少文案: {sorted(used - defined)}"

    # 向导里项目自己写的用户可见文案都不能写死英文
    for line in template.splitlines():
        if re.match(r"\s*(Description|GroupDescription):", line):
            assert "{cm:" in line, line


def test_bundled_chinese_translation_is_the_unmodified_upstream_file():
    """许可证要求原样文件保留出处、改动必须标明：仓库里这一份不许被悄悄改掉。"""
    data = (_LANGUAGES_DIR / "ChineseSimplified.isl").read_bytes()

    assert hashlib.sha256(data).hexdigest() == _UPSTREAM_SHA256
    # 语言文件只该有文案：多出任何别的段都意味着它不再是上游那一份
    sections = [name.decode("ascii") for name in re.findall(rb"^\[([A-Za-z]+)\]", data, flags=re.MULTILINE)]
    assert sorted(set(sections)) == ["CustomMessages", "LangOptions", "Messages"]
    assert (_LANGUAGES_DIR / "LICENSE-InnoSetup.txt").is_file()
    assert (_LANGUAGES_DIR / "README.md").is_file()


def test_bundled_files_are_stored_byte_for_byte():
    """换行转换会让校验值随平台变化：本目录必须关闭它。"""
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8")

    assert re.search(r"^installer/languages/\* -text$", attributes, flags=re.MULTILINE)


def test_installer_build_points_the_wizard_at_the_bundled_language_file(tmp_path, monkeypatch):
    bii = _load("build_inno_installer")
    rendered = {}
    monkeypatch.setattr(bii, "render_template", lambda text, ctx: rendered.update(ctx) or text)
    monkeypatch.setattr(bii.tempfile, "NamedTemporaryFile", _tracking_tempfile([]))
    monkeypatch.setattr(
        bii.subprocess, "run", lambda cmd, **kwargs: SimpleNamespace(returncode=0, stdout="", stderr="")
    )
    monkeypatch.setattr(bii, "VERSION_FILE", str(tmp_path / "version.json"))

    bii.build("2image", "9.9.9", "src", str(tmp_path), "ISCC")

    assert (Path(rendered["LANGUAGES_DIR"]) / "ChineseSimplified.isl").is_file()


def test_template_rendering_refuses_to_return_placeholders(tmp_path):
    bii = _load("build_inno_installer")

    with pytest.raises(RuntimeError, match="MISSING_VALUE"):
        bii.render_template("Name: {APP_NAME}; File: {MISSING_VALUE}\\x.isl", {"APP_NAME": "2image"})
    assert bii.render_template('Dir: "{app}"; Desc: "{cm:LaunchProgram,2image}"', {}) == (
        'Dir: "{app}"; Desc: "{cm:LaunchProgram,2image}"'
    )


def test_installer_build_stops_before_compiling_when_the_language_file_is_missing(tmp_path, monkeypatch):
    bii = _load("build_inno_installer")
    monkeypatch.setattr(bii, "DEFAULT_LANGUAGES_DIR", str(tmp_path))
    monkeypatch.setattr(bii.subprocess, "run", lambda cmd, **kwargs: pytest.fail("缺语言文件时不该调用编译器"))
    monkeypatch.setattr(bii, "VERSION_FILE", str(tmp_path / "version.json"))

    with pytest.raises(SystemExit) as stopped:
        bii.build("2image", "9.9.9", "src", str(tmp_path), "ISCC")

    assert stopped.value.code == 2


def _tracking_tempfile(created):
    real = tempfile.NamedTemporaryFile

    def tracking(*args, **kwargs):
        handle = real(*args, **kwargs)
        created.append(handle.name)
        return handle

    return tracking


# ── 发版版本一致性 ────────────────────────────────────────────


def _verify(monkeypatch, *argv: str) -> int:
    vrv = _load("verify_release_version")
    monkeypatch.setattr(sys, "argv", ["verify_release_version", *argv])
    return vrv.main()


def test_release_gate_rejects_a_tag_that_disagrees_with_version_json(monkeypatch):
    assert _verify(monkeypatch, "--tag", "v0.0.1") == 1


def test_release_gate_rejects_a_tag_that_is_not_newer_than_published(monkeypatch):
    assert _verify(monkeypatch, "--tag", "v9.9.9", "--min-version", "v9.9.9") == 1


def test_release_gate_rejects_malformed_tags(monkeypatch):
    assert _verify(monkeypatch, "--tag", "2.13.0") == 1
    assert _verify(monkeypatch, "--tag", "v2.13.0-beta") == 1


def test_release_gate_accepts_a_consistent_tag(monkeypatch):
    version = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))["version"]
    if not (ROOT / "release-notes" / f"v{version}.md").is_file():
        pytest.skip("当前版本的发行说明尚未撰写")

    assert _verify(monkeypatch, "--tag", f"v{version}") == 0


# ── CI 工作流约定 ─────────────────────────────────────────────


def test_release_job_pins_the_third_party_action_to_a_commit():
    """发版 job 持有 contents: write；可被移动的标签不能决定运行的代码。"""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    uses = re.findall(r"^\s*(?:-\s+)?uses:\s*([^\s#]+)", workflow, flags=re.MULTILINE)

    assert uses, "未找到任何 action 引用"
    for ref in uses:
        owner, _, version = ref.partition("@")
        if owner.startswith("actions/"):
            continue  # GitHub 官方 action：跟随大版本标签
        assert re.fullmatch(r"[0-9a-f]{40}", version), f"{ref} 应固定到完整提交哈希"


def test_workflow_checks_every_native_command_in_multi_command_steps():
    """多命令步骤只看最后一个命令的退出码：生成脚本后面必须显式检查。"""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for script in ("generate_update_manifest.py", "generate_sbom.py", "codesign.py"):
        line = next(text for text in workflow.splitlines() if f"python tools/{script}" in text)
        followup = workflow.splitlines()[workflow.splitlines().index(line) + 1]
        assert "$LASTEXITCODE" in followup, f"{script} 的退出码没有被检查"


# ── 代码签名（可选）───────────────────────────────────────────


def test_the_build_step_receives_the_signing_credentials():
    """证书只存在于仓库 secrets：构建步骤不把它传进去，签名永远不会生效。"""
    block = _step_block(_workflow(), "Build EXE + Installer")

    assert "CODESIGN_PFX_BASE64: ${{ secrets.CODESIGN_PFX_BASE64 }}" in block
    assert "CODESIGN_PFX_PASSWORD: ${{ secrets.CODESIGN_PFX_PASSWORD }}" in block


def test_the_final_binaries_are_checked_for_signatures_before_anything_is_uploaded():
    names = _step_names(_workflow())
    assert names.index("Verify release assets exist") < names.index("Check that the release binaries are signed")
    assert names.index("Check that the release binaries are signed") < names.index("Upload portable EXE")
    block = _step_block(_workflow(), "Check that the release binaries are signed")

    assert "tools/codesign.py require-signed" in block
    for asset in ("2image-portable-v${v}.exe", "dist/2image_updater.exe", "2image-setup-v${v}.exe"):
        assert asset in block, asset
    # 核对只需要知道「有没有配置签名」以及要求的签发者；用不到口令
    assert "CODESIGN_EXPECTED_THUMBPRINT: ${{ vars.CODESIGN_EXPECTED_THUMBPRINT }}" in block
    assert "CODESIGN_PFX_PASSWORD" not in block


def test_build_metadata_is_asked_for_every_released_binary():
    block = _step_block(_workflow(), "Generate update manifest, checksums + SBOM")
    line = next(text for text in block.splitlines() if "generate_sbom.py" in text)

    names = re.findall(r'--binary "([^="]+)=', line)

    assert names == ["2image-portable-v${v}.exe", "2image_updater.exe", "2image-setup-v${v}.exe"]


# ── 发布顺序：先传齐资产，核对后再发布 ────────────────────────

_UPLOAD = "Upload release assets to a draft"
_CHECK = "Check release assets before publishing"
_PUBLISH = "Publish release"
_VERIFY = "Verify the published update channel"


def _workflow() -> str:
    return (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


def _step_names(workflow: str) -> list[str]:
    return re.findall(r"^      - name: (.+)$", workflow, flags=re.MULTILINE)


def _step_block(workflow: str, name: str) -> str:
    start = workflow.index(f"      - name: {name}")
    following = workflow.find("\n      - name: ", start + 1)
    return workflow[start:] if following == -1 else workflow[start:following]


def test_release_is_published_only_after_its_assets_are_uploaded_and_checked():
    names = _step_names(_workflow())

    assert names.index(_UPLOAD) < names.index(_CHECK) < names.index(_PUBLISH) < names.index(_VERIFY)


def test_release_upload_stays_a_draft_and_never_replaces_published_assets():
    """发布由后面的步骤显式完成；重跑已发布的 tag 不能就地替换资产。"""
    block = _step_block(_workflow(), _UPLOAD)

    assert re.search(r"^\s+draft: true$", block, flags=re.MULTILINE)
    assert re.search(r"^\s+fail_on_unmatched_files: true$", block, flags=re.MULTILINE)
    assert re.search(r"^\s+overwrite_files: false$", block, flags=re.MULTILINE)


def test_the_asset_check_reads_the_id_of_the_upload_step():
    """草稿还不能按 tag 查到：资产核对与发布都按上传步骤输出的 release id 定位。"""
    for name in (_CHECK, _PUBLISH):
        block = _step_block(_workflow(), name)
        assert "${{ steps.release_upload.outputs.id }}" in block, name
    assert "id: release_upload" in _step_block(_workflow(), _UPLOAD)


def test_every_release_gate_call_checks_its_exit_code():
    lines = _workflow().splitlines()
    calls = [index for index, line in enumerate(lines) if "python tools/release_gate.py" in line]

    assert len(calls) == 3
    for index in calls:
        assert "$LASTEXITCODE" in lines[index + 1]


# ── 发版闸门脚本 ──────────────────────────────────────────────


@pytest.fixture(scope="module")
def gate():
    return _load("release_gate")


def _file(tmp_path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _asset(name: str, data: bytes, **override):
    asset = {
        "name": name,
        "size": len(data),
        "state": "uploaded",
        "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
    }
    asset.update(override)
    return asset


def test_asset_gate_accepts_a_complete_matching_upload(gate, tmp_path):
    local = _file(tmp_path, "update.json", b"{}")
    release = {"draft": True, "tag_name": "untagged-abc", "assets": [_asset("update.json", b"{}")]}

    assert gate.check_assets(release, "v9.9.9", {"update.json": local}) == []


def test_asset_gate_reports_each_way_an_upload_can_be_wrong(gate, tmp_path):
    good = _file(tmp_path, "good.bin", b"good")
    corrupted = _file(tmp_path, "corrupted.bin", b"corrupt!")  # 8 字节，传上去的却只有 7 字节
    uploading = _file(tmp_path, "uploading.bin", b"0123456789")
    never = _file(tmp_path, "never.bin", b"x")
    release = {
        "draft": True,
        "tag_name": "untagged-abc",
        "assets": [
            _asset("good.bin", b"good"),
            _asset("corrupted.bin", b"corrupt", digest="sha256:" + hashlib.sha256(b"corrupt").hexdigest()),
            _asset("uploading.bin", b"0123456789", state="open"),
        ],
    }

    problems = gate.check_assets(
        release,
        "v9.9.9",
        {"good.bin": good, "corrupted.bin": corrupted, "uploading.bin": uploading, "never.bin": never},
    )

    assert problems == [
        "corrupted.bin: size on the release is 7, local file is 8",
        "corrupted.bin: sha256 on the release is "
        + hashlib.sha256(b"corrupt").hexdigest()[:12]
        + "…, local file is "
        + hashlib.sha256(b"corrupt!").hexdigest()[:12]
        + "…",
        "uploading.bin: upload state is 'open'",
        "missing on the release: never.bin",
    ]


def test_asset_gate_falls_back_to_size_when_github_gives_no_digest(gate, tmp_path):
    """旧资产没有 digest 字段：至少大小必须一致。"""
    local = _file(tmp_path, "old.bin", b"same")
    release = {
        "draft": True,
        "tag_name": "untagged-abc",
        "assets": [{"name": "old.bin", "size": 4, "state": "uploaded"}],
    }

    assert gate.check_assets(release, "v9.9.9", {"old.bin": local}) == []


def test_asset_gate_checks_the_tag_of_an_already_published_release(gate, tmp_path):
    """重跑已发布的 tag：release id 必须就是这个 tag 的那个版本。"""
    local = _file(tmp_path, "a.bin", b"a")
    expected = {"a.bin": local}

    other = {"draft": False, "tag_name": "v9.9.8", "assets": [_asset("a.bin", b"a")]}
    assert gate.check_assets(other, "v9.9.9", expected) == ["release id belongs to tag 'v9.9.8', expected 'v9.9.9'"]

    same = {"draft": False, "tag_name": "v9.9.9", "assets": [_asset("a.bin", b"a")]}
    assert gate.check_assets(same, "v9.9.9", expected) == []


def test_publish_sends_an_explicit_json_false(gate, monkeypatch):
    calls = []

    def _gh(*args, stdin=""):
        calls.append((args, stdin))
        return "{}"

    monkeypatch.setattr(gate, "run_gh", _gh)

    gate.publish_release("owner/repo", "123")

    assert calls == [(("api", "-X", "PATCH", "repos/owner/repo/releases/123", "--input", "-"), '{"draft": false}')]


def test_gate_cli_exits_non_zero_when_the_assets_are_not_ready(gate, tmp_path, monkeypatch):
    local = _file(tmp_path, "update.json", b"{}")
    monkeypatch.setattr(gate, "fetch_release", lambda repo, release_id: {"draft": True, "tag_name": "x", "assets": []})

    assert (
        gate.main(
            ["assets", "--repo", "o/r", "--release-id", "1", "--tag", "v9.9.9", "--expect", f"update.json={local}"]
        )
        == 1
    )

    monkeypatch.setattr(
        gate, "fetch_release", lambda repo, release_id: {"draft": True, "assets": [_asset("update.json", b"{}")]}
    )

    assert (
        gate.main(
            ["assets", "--repo", "o/r", "--release-id", "1", "--tag", "v9.9.9", "--expect", f"update.json={local}"]
        )
        == 0
    )


def test_asset_gate_can_read_its_expectations_from_a_file(gate, tmp_path, monkeypatch):
    """CI 从文件交期望清单：pwsh 把数组传给原生命令时会拆成多个参数。"""
    local = _file(tmp_path, "update.json", b"{}")
    expect = tmp_path / "expect.txt"
    expect.write_text(f"# 每行 NAME=PATH\n\nupdate.json={local}\n", encoding="utf-8")
    monkeypatch.setattr(
        gate,
        "fetch_release",
        lambda repo, release_id: {"draft": True, "tag_name": "x", "assets": [_asset("update.json", b"{}")]},
    )

    assert (
        gate.main(["assets", "--repo", "o/r", "--release-id", "1", "--tag", "v9.9.9", "--expect-file", str(expect)])
        == 0
    )


def test_asset_gate_reads_bom_encoded_expectation_files(gate, tmp_path):
    """Windows 工具写出的文本可能带 BOM：按 utf-8-sig 读，不能被它绊倒。"""
    local = _file(tmp_path, "update.json", b"{}")
    expect = tmp_path / "expect.txt"
    expect.write_bytes(b"\xef\xbb\xbf" + f"update.json={local}\n".encode("utf-8"))

    expected = gate._parse_expect_file(str(expect))

    assert expected == {"update.json": local}


@pytest.mark.parametrize(
    "content, message",
    [
        ("", "no assets given"),
        ("not-a-pair\n", "NAME=PATH"),
        ("missing.bin=nowhere.bin\n", "local file not found"),
    ],
)
def test_a_bad_expectation_file_is_an_error(gate, tmp_path, content, message):
    expect = tmp_path / "expect.txt"
    expect.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        gate._collect_expected([], str(expect))


def test_a_missing_expectation_file_is_an_error(gate, tmp_path):
    with pytest.raises(ValueError, match="cannot read"):
        gate._collect_expected([], str(tmp_path / "nowhere.txt"))


def test_expect_and_expect_file_must_agree(gate, tmp_path):
    first = _file(tmp_path, "first.bin", b"a")
    second = _file(tmp_path, "second.bin", b"b")
    expect = tmp_path / "expect.txt"
    expect.write_text(f"same.bin={second}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="disagree"):
        gate._collect_expected([f"same.bin={first}"], str(expect))


def test_the_asset_check_hands_its_expectations_over_in_a_file():
    """不要用 --expect $array：pwsh 会把数组拆开，argparse 只吃下第一个。"""
    block = _step_block(_workflow(), _CHECK)

    assert "--expect-file $expectFile" in block
    assert "--expect $expect" not in block


def test_gate_cli_exits_non_zero_when_publishing_fails(gate, monkeypatch):
    def _gh(*args, stdin=""):
        raise RuntimeError("gh api failed (403): Resource not accessible")

    monkeypatch.setattr(gate, "run_gh", _gh)

    assert gate.main(["publish", "--repo", "o/r", "--release-id", "1", "--tag", "v9.9.9"]) == 1


def test_gate_cli_refuses_to_expect_a_file_that_does_not_exist(gate, tmp_path):
    """期望清单里写错路径时必须失败，不能悄悄少核对一项。"""
    assert (
        gate.main(["assets", "--repo", "o/r", "--release-id", "1", "--tag", "v9.9.9", "--expect", "a.bin=nope.bin"])
        == 1
    )


def _manifest(tag="v9.9.9", data=b"installer-bytes", **override):
    payload = {
        "schemaVersion": 1,
        "channel": "stable",
        "version": tag[1:],
        "tag": tag,
        "publishedAt": "2026-12-13T00:00:00Z",
        "releaseUrl": f"https://github.com/Aswellle/2image/releases/tag/{tag}",
        "releaseNotesUrl": f"https://github.com/Aswellle/2image/releases/tag/{tag}",
        "mandatory": False,
        "minimumSupportedVersion": "0.0.0",
        "assets": {
            "windows-x64-installer": {
                "fileName": f"2image-setup-{tag}.exe",
                "downloadUrl": f"https://github.com/Aswellle/2image/releases/download/{tag}/2image-setup-{tag}.exe",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        },
    }
    for key, value in override.items():
        payload["assets"]["windows-x64-installer"][key] = value
    return payload


def _channel(manifest, installer=b"installer-bytes", missing=0):
    """假的发布通道：清单地址返回清单，安装包地址返回字节；missing = 前几次请求 404。"""
    import requests

    calls: list[tuple[str, str]] = []
    waits: list[float] = []
    state = {"left": missing}

    def _http_error(code, url):
        response = requests.Response()
        response.status_code = code
        response.url = url
        return requests.exceptions.HTTPError(f"HTTP {code}", response=response)

    def fetch(url, *, max_bytes):
        calls.append(("manifest", url))
        if state["left"] > 0:
            state["left"] -= 1
            raise _http_error(404, url)
        return json.dumps(manifest).encode()

    def download(url, *, max_bytes):
        calls.append(("installer", url))
        return hashlib.sha256(installer).hexdigest(), len(installer)

    return calls, waits, fetch, download


def _published(gate, tag, channel, local=None):
    calls, waits, fetch, download = channel
    problems = gate.verify_published(
        tag,
        local,
        manifest_url=gate.MANIFEST_URL,
        retries=3,
        backoff=0.0,
        fetch=fetch,
        download=download,
        sleep=waits.append,
    )
    return problems, calls, waits


def test_published_gate_accepts_a_channel_that_serves_the_release_as_built(gate, tmp_path):
    manifest = _manifest()
    local = _file(tmp_path, "update.json", json.dumps(manifest).encode())

    problems, calls, waits = _published(gate, "v9.9.9", _channel(manifest), local)

    assert problems == [] and waits == []
    # 清单取自应用更新器读的那个地址，安装包按清单里给出的地址下载
    assert calls[0] == ("manifest", gate.MANIFEST_URL)
    assert calls[1] == ("installer", manifest["assets"]["windows-x64-installer"]["downloadUrl"])


def test_published_gate_reads_the_same_manifest_url_the_app_uses(gate):
    from services.updater.manifest import MANIFEST_URL

    assert gate.MANIFEST_URL == MANIFEST_URL


def test_published_gate_detects_a_manifest_that_is_not_this_release(gate):
    problems, calls, _waits = _published(gate, "v9.9.10", _channel(_manifest("v9.9.9")))

    assert problems == ["published update.json describes v9.9.9, this release is v9.9.10"]
    assert [kind for kind, _url in calls] == ["manifest"], "「latest」还没切过来时不必再下载安装包"


def test_published_gate_detects_a_published_manifest_that_differs_from_the_built_one(gate, tmp_path):
    built = _manifest()
    served = _manifest(mandatory=True)
    local = _file(tmp_path, "update.json", json.dumps(built).encode())

    problems, _calls, _waits = _published(gate, "v9.9.9", _channel(served), local)

    assert problems == ["published update.json differs from the built one"]


def test_published_gate_detects_an_installer_that_does_not_match_the_manifest(gate):
    problems, _calls, _waits = _published(
        gate, "v9.9.9", _channel(_manifest(data=b"good-installer"), installer=b"evil-installer")
    )

    assert problems == [
        f"installer sha256 is {hashlib.sha256(b'evil-installer').hexdigest()[:12]}…, "
        f"update.json says {hashlib.sha256(b'good-installer').hexdigest()[:12]}…"
    ]


def test_published_gate_detects_a_truncated_installer(gate):
    problems, _calls, _waits = _published(gate, "v9.9.9", _channel(_manifest(data=b"x" * 100), installer=b"x" * 40))

    assert problems == [
        "installer size is 40, update.json says 100",
        f"installer sha256 is {hashlib.sha256(b'x' * 40).hexdigest()[:12]}…, "
        f"update.json says {hashlib.sha256(b'x' * 100).hexdigest()[:12]}…",
    ]


def test_published_gate_rejects_a_manifest_the_app_itself_would_reject(gate):
    """清单必须过客户端同一套校验：下载地址出了白名单，应用会拒绝，闸门也要拒绝。"""
    manifest = _manifest(downloadUrl="https://evil.example/2image-setup-v9.9.9.exe")

    problems, calls, _waits = _published(gate, "v9.9.9", _channel(manifest))

    assert len(problems) == 1 and problems[0].startswith(
        "published update.json is rejected by the client's own validation"
    )
    assert [kind for kind, _url in calls] == ["manifest"], "清单无效时不能去下载它指向的东西"


def test_published_gate_waits_for_just_published_links_to_resolve(gate):
    channel = _channel(_manifest(), missing=2)

    problems, calls, waits = _published(gate, "v9.9.9", channel)

    assert problems == []
    assert [kind for kind, _url in calls] == ["manifest", "manifest", "manifest", "installer"]
    assert len(waits) == 2


def test_published_gate_gives_up_when_the_manifest_never_appears(gate):
    problems, calls, waits = _published(gate, "v9.9.9", _channel(_manifest(), missing=99))

    assert len(problems) == 1 and problems[0].startswith("HTTP 404 fetching ")
    assert len(calls) == 4 and len(waits) == 3, "重试次数有上限"


def test_published_gate_does_not_retry_errors_that_will_not_fix_themselves(gate):
    import requests

    def _forbidden(url, *, max_bytes):
        response = requests.Response()
        response.status_code = 403
        response.url = url
        raise requests.exceptions.HTTPError("HTTP 403", response=response)

    problems = gate.verify_published(
        "v9.9.9",
        None,
        retries=3,
        backoff=0.0,
        fetch=_forbidden,
        download=None,
        sleep=lambda _s: pytest.fail("不该等待重试"),
    )

    assert len(problems) == 1 and "HTTP 403" in problems[0]


def test_published_gate_runs_without_a_built_manifest(gate):
    """只带 tag 也能跑：核对通道自身的一致性（清单、安装包的摘要与大小）。"""
    problems, _calls, _waits = _published(gate, "v9.9.9", _channel(_manifest()))

    assert problems == []


def _fake_session(routes, seen):
    """假的 requests.Session：按 URL 返回状态码 / Location / 响应体。"""

    class _Response:
        def __init__(self, status, headers=None, body=b""):
            self.status_code = status
            self.headers = headers or {}
            self.body = body
            self.closed = False

        def iter_content(self, _size):
            yield self.body

        def close(self):
            self.closed = True

    class _Session:
        def get(self, url, **kwargs):
            seen.append((url, kwargs))
            return _Response(*routes[url])

    return _Session


def test_downloads_refuse_a_redirect_outside_the_updater_allowlist(gate, monkeypatch):
    import requests

    seen = []
    routes = {
        "https://github.com/Aswellle/2image/releases/start": (302, {"Location": "https://evil.example/payload.exe"})
    }
    monkeypatch.setattr(requests, "Session", _fake_session(routes, seen))

    with pytest.raises(RuntimeError, match="refusing to download"):
        gate.fetch_bytes("https://github.com/Aswellle/2image/releases/start", max_bytes=100)


def test_downloads_follow_redirects_that_stay_in_the_allowlist(gate, monkeypatch):
    """资产的实际地址在 release-assets.githubusercontent.com：逐跳校验后照常跟随。"""
    import requests

    seen = []
    routes = {
        "https://github.com/Aswellle/2image/releases/a": (
            302,
            {"Location": "https://release-assets.githubusercontent.com/a"},
        ),
        "https://release-assets.githubusercontent.com/a": (200, {}, b"payload"),
    }
    monkeypatch.setattr(requests, "Session", _fake_session(routes, seen))

    assert gate.fetch_bytes("https://github.com/Aswellle/2image/releases/a", max_bytes=100) == b"payload"
    assert [url for url, _kwargs in seen] == list(routes)
    for _url, kwargs in seen:
        assert kwargs["allow_redirects"] is False and kwargs["stream"] is True
        assert kwargs["headers"]["User-Agent"], "GitHub 拒绝没有 User-Agent 的资产下载"


def test_downloads_are_capped_in_size(gate, monkeypatch):
    import requests

    routes = {"https://github.com/Aswellle/2image/releases/big": (200, {}, b"x" * 64)}
    monkeypatch.setattr(requests, "Session", _fake_session(routes, []))

    with pytest.raises(RuntimeError, match="exceeds 32 bytes"):
        gate.fetch_bytes("https://github.com/Aswellle/2image/releases/big", max_bytes=32)
