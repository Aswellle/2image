"""tests/test_build_tools.py — 发版链上的脚本与工作流约定。

· SBOM 生成：查不到依赖列表时必须报错，不能产出一份“看起来有效”的空清单
· 更新清单生成：产物必须通过客户端同一套校验，否则不许写出
· Inno 安装包构建：临时 .iss 脚本在编译结束后清理
· 发版版本一致性校验：tag 与 version.json 不一致时返回非零
· CI 工作流：带写权限的发版 job 里，第三方 action 固定到具体提交
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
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
    for script in ("generate_update_manifest.py", "generate_sbom.py"):
        line = next(text for text in workflow.splitlines() if f"python tools/{script}" in text)
        followup = workflow.splitlines()[workflow.splitlines().index(line) + 1]
        assert "$LASTEXITCODE" in followup, f"{script} 的退出码没有被检查"
