"""
tools/generate_sbom.py — Generate SPDX SBOM and build metadata
──────────────────────────────────────────────────────────────────
Called by CI during release to generate:
  - build-metadata.json (version, git SHA, Python, PyInstaller, timestamp)
  - SBOM.spdx.json (SPDX 2.3 JSON with all Python dependencies)
"""

from __future__ import annotations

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


def generate_sbom(src_dir: str = ".", out_dir: str = "dist") -> dict:
    """Generate build-metadata.json and SBOM.spdx.json."""
    src_path = Path(src_dir).resolve()
    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)

    # Read version
    version_file = src_path / "version.json"
    version = "0.0.0"
    if version_file.exists():
        version = json.loads(version_file.read_text()).get("version", version)

    # Build metadata
    build_meta = {
        "version": version,
        "git_sha": get_git_sha(),
        "git_tag": get_git_tag(),
        "python": get_python_version(),
        "pyinstaller": get_pyinstaller_version(),
        "build_time": datetime.now(timezone.utc).isoformat(),
    }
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


if __name__ == "__main__":
    generate_sbom()
