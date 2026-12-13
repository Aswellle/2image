#!/usr/bin/env python3
"""
tools/release_gate.py — 发布前后的三道闸门（CI 发版 job 使用）
──────────────────────────────────────────────────────
  assets    核对版本上的资产：每个必需文件都已上传、状态为 uploaded、
            大小与本地文件一致；GitHub 给出了 digest 时再比对 SHA-256。
            期望清单用 --expect 重复给出，或写进 --expect-file（每行
            NAME=PATH）。CI 用文件：pwsh 会把数组变量展开成多个参数，
            --expect 只吃下第一个，其余变成多余的位置参数。
  publish   发布（把草稿标记为已发布）。
  published 发布后按应用内更新器的同一条通道取回 update.json 与安装包：
            清单必须通过客户端同一套校验，内容与本地构建的一致，安装包
            的 SHA-256 与大小必须与清单相符。应用里「检查更新」拿到的
            就是这两个文件——这里不符，用户更新就会失败。

发布顺序由工作流显式固定：上传（草稿）→ assets → publish → published。
资产没传齐不会发布。重跑已发布的 tag 时上传步骤不覆盖已有资产，这几道
闸门只是再核对一遍。

版本按 release id 定位（上传步骤的输出）：草稿还不能按 tag 查到。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.updater.errors import UpdateError  # noqa: E402
from services.updater.manifest import ALLOWED_DOWNLOAD_HOSTS, MANIFEST_URL, validate_manifest  # noqa: E402

GH_TIMEOUT_SEC = 120
# 刚发布时「latest」的跳转和资产链接可能还没生效：404 重试几次，其余错误直接算失败
RETRIES = 6
BACKOFF_SEC = 5.0
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_INSTALLER_BYTES = 512 * 1024 * 1024
USER_AGENT = "2image-release-gate"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


# ── gh CLI ────────────────────────────────────────────────────


def run_gh(*args: str, stdin: str = "") -> str:
    """运行 gh CLI 并返回 stdout；失败时抛 RuntimeError。"""
    done = subprocess.run(
        ["gh", *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=GH_TIMEOUT_SEC,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[:300]
        raise RuntimeError(f"gh {' '.join(args)} failed ({done.returncode}): {detail}")
    return done.stdout


def fetch_release(repo: str, release_id: str) -> dict:
    release = json.loads(run_gh("api", f"repos/{repo}/releases/{release_id}"))
    if not isinstance(release, dict):
        raise RuntimeError("release lookup did not return an object")
    return release


def publish_release(repo: str, release_id: str) -> None:
    # --input 送明确的 JSON 布尔值：草稿标记是 false 而不是字符串 "false"
    run_gh("api", "-X", "PATCH", f"repos/{repo}/releases/{release_id}", "--input", "-", stdin='{"draft": false}')


# ── 下载（与应用内更新器同一个 HTTP 栈，只允许它的下载白名单主机）────
# 用 requests 而不是 urllib：应用更新走的就是 requests + certifi 的证书链，
# 这道闸门必须在同一条网络路径上成立。重定向逐跳校验，不交给库自动跟随。


def _url_allowed(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_DOWNLOAD_HOSTS


def _check_url(url: str) -> None:
    if not _url_allowed(url):
        raise RuntimeError(f"refusing to download from {url[:100]!r}")


def open_stream(url: str, *, timeout: tuple[float, float] = (10.0, 60.0), max_hops: int = 5):
    """GET 并返回一个 200 的流式响应；调用方负责 close()。

    每一跳重定向都必须落在更新器的下载白名单主机内，其余一律拒绝。
    """
    import requests

    session = requests.Session()
    current = url
    for _hop in range(max_hops + 1):
        _check_url(current)
        resp = session.get(
            current, headers={"User-Agent": USER_AGENT}, stream=True, allow_redirects=False, timeout=timeout
        )
        if not (300 <= resp.status_code < 400):
            if resp.status_code != 200:
                resp.close()
                raise requests.exceptions.HTTPError(f"HTTP {resp.status_code}", response=resp)
            return resp
        location = resp.headers.get("Location", "")
        resp.close()
        if not location:
            raise RuntimeError(f"redirect without a Location header from {current[:80]}")
        current = urljoin(current, location)
    raise RuntimeError(f"too many redirects (>{max_hops}) from {url[:80]}")


def _read_bounded(resp, url: str, max_bytes: int, sink) -> int:
    total = 0
    try:
        for block in resp.iter_content(1024 * 1024):
            if not block:
                continue
            total += len(block)
            if total > max_bytes:
                raise RuntimeError(f"{url[:80]} exceeds {max_bytes} bytes")
            sink(block)
    finally:
        resp.close()
    return total


def fetch_bytes(url: str, *, max_bytes: int, timeout: tuple[float, float] = (10.0, 60.0)) -> bytes:
    chunks: list[bytes] = []
    _read_bounded(open_stream(url, timeout=timeout), url, max_bytes, chunks.append)
    return b"".join(chunks)


def hash_download(url: str, *, max_bytes: int, timeout: tuple[float, float] = (10.0, 120.0)) -> tuple[str, int]:
    """流式下载并返回 (sha256, 字节数)，不把安装包整个读进内存。"""
    digest = hashlib.sha256()
    total = _read_bounded(open_stream(url, timeout=timeout), url, max_bytes, digest.update)
    return digest.hexdigest(), total


# ── 闸门 ──────────────────────────────────────────────────────


def check_assets(release: dict, tag: str, expected: dict[str, Path]) -> list[str]:
    """返回问题列表；空列表 = 资产齐全且与本地文件一致。"""
    problems: list[str] = []
    if not release.get("draft"):
        # 已经发布过（重跑已发布的 tag）：确认拿到的是这个 tag 的那个版本
        if str(release.get("tag_name") or "") != tag:
            problems.append(f"release id belongs to tag {release.get('tag_name')!r}, expected {tag!r}")
    by_name = {str(asset.get("name")): asset for asset in release.get("assets", []) if isinstance(asset, dict)}
    for name, path in expected.items():
        asset = by_name.get(name)
        if asset is None:
            problems.append(f"missing on the release: {name}")
            continue
        state = asset.get("state")
        if state and state != "uploaded":
            problems.append(f"{name}: upload state is {state!r}")
        local_size = path.stat().st_size
        size = asset.get("size")
        if isinstance(size, int) and size != local_size:
            problems.append(f"{name}: size on the release is {size}, local file is {local_size}")
        digest = str(asset.get("digest") or "")
        if digest.startswith("sha256:"):
            remote = digest.split(":", 1)[1].strip().lower()
            local = sha256_of(path)
            if remote != local:
                problems.append(f"{name}: sha256 on the release is {remote[:12]}…, local file is {local[:12]}…")
    return problems


def verify_published(
    tag: str,
    manifest_path: Path | None,
    *,
    manifest_url: str = MANIFEST_URL,
    retries: int = RETRIES,
    backoff: float = BACKOFF_SEC,
    fetch=fetch_bytes,
    download=hash_download,
    sleep=time.sleep,
) -> list[str]:
    """返回问题列表；空列表 = 用户此刻通过应用更新器拿到的内容是对的。"""
    problems: list[str] = []
    local = json.loads(Path(manifest_path).read_text(encoding="utf-8")) if manifest_path else None

    def _fetched(url: str, loader) -> object:
        import requests

        for attempt in range(retries + 1):
            try:
                return loader(url)
            except requests.exceptions.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status != 404 or attempt >= retries:
                    raise
            except requests.exceptions.RequestException:
                # 连接中断、读超时、分块传输不完整：重试，到上限再算失败
                if attempt >= retries:
                    raise
            if attempt < retries:
                sleep(backoff)
        raise AssertionError("unreachable")

    try:
        raw = _fetched(manifest_url, lambda url: fetch(url, max_bytes=MAX_MANIFEST_BYTES))
        try:
            model = validate_manifest(json.loads(raw))
        except UpdateError as exc:
            return [f"published update.json is rejected by the client's own validation: {exc}"]
        if model.tag != tag:
            # 「latest」指向的还是别的版本：不必再下载安装包
            return [f"published update.json describes {model.tag}, this release is {tag}"]
        if local is not None and json.loads(raw) != local:
            problems.append("published update.json differs from the built one")
        actual_sha, actual_size = _fetched(
            model.installer.download_url, lambda url: download(url, max_bytes=MAX_INSTALLER_BYTES)
        )
        if actual_size != model.installer.size:
            problems.append(f"installer size is {actual_size}, update.json says {model.installer.size}")
        if actual_sha != model.installer.sha256:
            problems.append(f"installer sha256 is {actual_sha[:12]}…, update.json says {model.installer.sha256[:12]}…")
    except Exception as exc:  # noqa: BLE001 - 任何取回失败都是「通道不对」，转成一条可读的问题
        problems.append(_describe(exc))
    return problems


def _describe(exc: Exception) -> str:
    import requests

    if isinstance(exc, requests.exceptions.HTTPError) and exc.response is not None:
        return f"HTTP {exc.response.status_code} fetching {str(exc.response.url)[:100]}"
    return f"{type(exc).__name__}: {exc}"


# ── CLI ───────────────────────────────────────────────────────


def _parse_expect(values: list[str]) -> dict[str, Path]:
    expected: dict[str, Path] = {}
    for value in values:
        name, sep, path = value.partition("=")
        if not sep or not name.strip() or not path.strip():
            raise ValueError(f"--expect takes NAME=PATH, got {value!r}")
        local = Path(path.strip())
        if not local.is_file():
            raise ValueError(f"--expect: local file not found: {path}")
        expected[name.strip()] = local
    return expected


def _parse_expect_file(path: str) -> dict[str, Path]:
    """NAME=PATH 每行一项；空行与 # 注释忽略。"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"--expect-file: cannot read {path}: {exc}") from exc
    lines = [line.strip() for line in text.splitlines()]
    return _parse_expect([line for line in lines if line and not line.startswith("#")])


def _collect_expected(values: list[str], expect_file: str) -> dict[str, Path]:
    """合并 --expect 与 --expect-file；同名资产必须指向同一个本地文件。"""
    expected = _parse_expect(values)
    if expect_file:
        for name, local in _parse_expect_file(expect_file).items():
            if name in expected and expected[name] != local:
                raise ValueError(f"--expect and --expect-file disagree about {name!r}")
            expected[name] = local
    if not expected:
        raise ValueError("--expect/--expect-file: no assets given")
    return expected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release_gate", description="Release gates for the CI release job")
    parser.add_argument("command", choices=("assets", "publish", "published"))
    parser.add_argument("--tag", required=True, help="v2.6.1")
    parser.add_argument("--repo", default="", help="owner/name (gh api path; required for assets and publish)")
    parser.add_argument("--release-id", default="", help="release id from the upload step's output")
    parser.add_argument("--expect", action="append", default=[], metavar="NAME=PATH", help="required release asset")
    parser.add_argument(
        "--expect-file", default="", metavar="FILE", help="required assets, one NAME=PATH per line (# comments allowed)"
    )
    parser.add_argument("--manifest", default="", help="built update.json to compare against (optional)")
    parser.add_argument("--manifest-url", default=MANIFEST_URL, help=argparse.SUPPRESS)
    parser.add_argument("--retries", type=int, default=RETRIES, help=argparse.SUPPRESS)
    parser.add_argument("--backoff", type=float, default=BACKOFF_SEC, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    def _fail(problems: list[str], prefix: str) -> int:
        for problem in problems:
            print(f"[release-gate] FAIL: {prefix}: {problem}", file=sys.stderr)
        return 1

    if args.command == "assets":
        if not (args.repo and args.release_id):
            parser.error("assets requires --repo and --release-id")
        try:
            expected = _collect_expected(args.expect, args.expect_file)
            problems = check_assets(fetch_release(args.repo, args.release_id), args.tag, expected)
        except (RuntimeError, ValueError, OSError) as exc:
            problems = [f"{type(exc).__name__}: {exc}"]
        if problems:
            return _fail(problems, f"release assets of {args.tag} are not ready; nothing was published")
        print(f"[release-gate] OK: {len(expected)} release assets of {args.tag} match the built files")
        return 0

    if args.command == "publish":
        if not (args.repo and args.release_id):
            parser.error("publish requires --repo and --release-id")
        try:
            publish_release(args.repo, args.release_id)
        except (RuntimeError, OSError) as exc:
            print(f"[release-gate] FAIL: publishing {args.tag}: {exc}", file=sys.stderr)
            return 1
        print(f"[release-gate] OK: {args.tag} published")
        return 0

    manifest = Path(args.manifest) if args.manifest else None
    problems = verify_published(
        args.tag,
        manifest,
        manifest_url=args.manifest_url,
        retries=max(0, args.retries),
        backoff=max(0.0, args.backoff),
    )
    if problems:
        return _fail(problems, f"the published update channel does not match {args.tag}")
    print(f"[release-gate] OK: the published update channel serves {args.tag} as built")
    return 0


if __name__ == "__main__":
    sys.exit(main())
