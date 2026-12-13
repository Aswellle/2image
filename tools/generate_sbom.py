"""
tools/generate_sbom.py — Generate SPDX SBOM and build metadata
──────────────────────────────────────────────────────────────────
Called by CI during release to generate:
  - build-metadata.json (version, git SHA, Python, PyInstaller, timestamp;
    with --binary: each released binary's size, SHA-256 and signature status)
  - SBOM.spdx.json (SPDX 2.3 JSON with all Python dependencies)
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


def get_git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=os.path.dirname(__file__), text=True).strip()
    except Exception:
        return "unknown"


def get_git_tag() -> str:
    try:
        return subprocess.check_output(
            ["git", "describe", "--tags", "--always"], cwd=os.path.dirname(__file__), text=True
        ).strip()
    except Exception:
        return "unknown"


def get_python_version() -> str:
    return sys.version.split()[0]


def get_pyinstaller_version() -> str:
    try:
        import PyInstaller

        return PyInstaller.__version__
    except Exception:
        return "unknown"


def get_dependencies() -> list[dict]:
    """Get installed pip packages as SPDX packages.

    Raises RuntimeError when pip cannot be queried: an SBOM that silently
    lists no dependencies still looks like a valid file and is worth nothing.
    """
    result = subprocess.run([sys.executable, "-m", "pip", "list", "--format=json"], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"pip list failed (exit {result.returncode}): {result.stderr.strip()[:200]}")
    try:
        packages = json.loads(result.stdout)
    except ValueError as exc:
        raise RuntimeError(f"pip list returned invalid JSON: {exc}") from exc
    return [
        {
            "SPDXID": f"SPDXRef-Package-{p['name']}",
            "name": p["name"],
            "versionInfo": p["version"],
            "downloadLocation": "https://pypi.org/project/" + p["name"],
        }
        for p in packages
    ]


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_binary(value: str) -> tuple[str, Path]:
    """--binary takes NAME=PATH: the released file name and where it is now."""
    name, sep, path = value.partition("=")
    if not sep or not name.strip() or not path.strip():
        raise ValueError(f"--binary 需要 NAME=PATH 的形式，收到: {value!r}")
    return name.strip(), Path(path.strip())


def signature_status(path: Path) -> dict:
    """Authenticode state of one binary, read by tools/codesign.py.

    That file is loaded by path: tools/ is not a package, so a plain import
    only works when the script itself was the entry point.
    """
    spec = importlib.util.spec_from_file_location("codesign", Path(__file__).with_name("codesign.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    info = module.signature_info(path)
    return {"status": info["status"], "signer": info["signer"], "thumbprint": info["thumbprint"]}


def artifact_record(name: str, path: Path, signature_reader) -> dict:
    return {
        "name": name,
        "size": path.stat().st_size,
        "sha256": sha256_of(path),
        "signature": signature_reader(path),
    }


def generate_sbom(
    src_dir: str = ".",
    out_dir: str = "dist",
    binaries: list[tuple[str, Path]] | tuple = (),
    signature_reader=None,
) -> dict:
    """Generate build-metadata.json and SBOM.spdx.json."""
    src_path = Path(src_dir).resolve()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    signature_reader = signature_reader or signature_status

    # Read version
    version_file = src_path / "version.json"
    version = "0.0.0"
    if version_file.exists():
        version = json.loads(version_file.read_text()).get("version", version)

    for name, path in binaries:
        if not path.is_file():
            raise RuntimeError(f"released binary not found: {path} ({name})")

    # Build metadata
    build_meta = {
        "version": version,
        "git_sha": get_git_sha(),
        "git_tag": get_git_tag(),
        "python": get_python_version(),
        "pyinstaller": get_pyinstaller_version(),
        "build_time": datetime.now(timezone.utc).isoformat(),
    }
    if binaries:
        # 证书是否存在取决于仓库配置：如实记下每个产物带不带签名、由谁签的
        build_meta["artifacts"] = [artifact_record(name, Path(path), signature_reader) for name, path in binaries]
    meta_path = out_path / "build-metadata.json"
    meta_path.write_text(json.dumps(build_meta, indent=2), encoding="utf-8")

    # SPDX SBOM
    sbom = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"2image-{version}",
        # SPDX 要求每个文档的命名空间唯一：同一版本重复构建也要不同
        "documentNamespace": f"https://spdx.org/spdxdocs/2image-{version}-{uuid.uuid4()}",
        "creationInfo": {
            "created": datetime.now(timezone.utc).isoformat(),
            "creators": [
                "Tool: 2image-build",
                f"Person: build@{os.environ.get('COMPUTERNAME', 'ci')}",
            ],
        },
        "packages": [
            {
                "SPDXID": "SPDXRef-RootPackage",
                "name": "2image",
                "versionInfo": version,
                "downloadLocation": "https://github.com/Aswellle/2image",
                "filesAnalyzed": False,
            },
        ]
        + get_dependencies(),
        "relationships": [],
    }
    sbom_path = out_path / "SBOM.spdx.json"
    sbom_path.write_text(json.dumps(sbom, indent=2), encoding="utf-8")

    print(f"Generated: {meta_path}")
    print(f"Generated: {sbom_path}")
    return build_meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate build-metadata.json and SBOM.spdx.json")
    parser.add_argument("--src-dir", default=".")
    parser.add_argument("--out-dir", default="dist")
    parser.add_argument(
        "--binary",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="a released binary to record (size, SHA-256, signature status); repeatable",
    )
    args = parser.parse_args(argv)
    try:
        binaries = [parse_binary(value) for value in args.binary]
        generate_sbom(args.src_dir, args.out_dir, binaries=binaries)
    except (RuntimeError, ValueError) as exc:
        print(f"generate_sbom: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
