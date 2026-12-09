from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from base64 import b64encode
from hashlib import sha256, sha384
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
_SHA256_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})  ([^\r\n/\\]+)$")
VENDOR = {
    "chart.umd.min.js": (
        "https://cdn.jsdelivr.net/npm/chart.js@4.4.9/dist/chart.umd.min.js",
        "sha384-b0GXujLkk9eYYSmcSfoyZbfyElGAQnDyY0skCHSG6w3JgTMFnz11ggrTAr7seu9f",
    ),
    "alpine.min.js": (
        "https://cdn.jsdelivr.net/npm/alpinejs@3.14.9/dist/cdn.min.js",
        "sha384-9Ax3MmS9AClxJyd5/zafcXXjxmwFhZCdsT6HJoJjarvCaAkJlk5QDzjLJm+Wdx5F",
    ),
}
_SCRIPT_ORDER = [
    "/static/vendor/chart.umd.min.js", "/static/pet-art.js", "/static/pet-animator.js",
    "/static/app.js", "/static/vendor/alpine.min.js",
]
_COMPANION_SCRIPT_ORDER = [
    "/static/pet-art.js", "/static/pet-animator.js", "/static/companion.js", "/static/vendor/alpine.min.js",
]


def _matches_integrity(content: bytes, expected: str) -> bool:
    return bool(content) and "sha384-" + b64encode(sha384(content).digest()).decode("ascii") == expected


class _ScriptSources(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []
        self.integrity: dict[str, str | None] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            attributes: dict[str, str | None] = {}
            for name, value in attrs:
                attributes.setdefault(name, value)
            if source := attributes.get("src"):
                source = source.strip()
                self.sources.append(source)
                self.integrity[source] = attributes.get("integrity")


def _offline_scripts(html: str) -> bool:
    parser = _ScriptSources()
    parser.feed(html)
    parser.close()
    if "cdn.jsdelivr.net" in html.casefold():
        return False
    for source in parser.sources:
        normalized = source.replace("\\", "/")
        parsed = urlsplit(normalized)
        if parsed.scheme or parsed.netloc or normalized.startswith("//"):
            return False
    return (
        [source for source in parser.sources if source in _SCRIPT_ORDER] == _SCRIPT_ORDER
        and all(parser.integrity.get(f"/static/vendor/{name}") == sri for name, (_, sri) in VENDOR.items())
    )


def _offline_companion_scripts(html: str) -> bool:
    parser = _ScriptSources()
    parser.feed(html)
    parser.close()
    if "cdn.jsdelivr.net" in html.casefold():
        return False
    for source in parser.sources:
        normalized = source.replace("\\", "/").replace("\t", "").replace("\r", "").replace("\n", "")
        parsed = urlsplit(normalized)
        if parsed.scheme or parsed.netloc or normalized.startswith("//"):
            return False
    local_scripts = [source for source in parser.sources if source in _COMPANION_SCRIPT_ORDER]
    return (
        local_scripts == _COMPANION_SCRIPT_ORDER
        and parser.integrity.get("/static/vendor/alpine.min.js") == VENDOR["alpine.min.js"][1]
    )


def check(root: Path = ROOT) -> bool:
    passed = True

    def report(ok: bool, item: str, failure: str) -> None:
        nonlocal passed
        if ok:
            print(f"PASS {item}")
        else:
            print(f"FAIL {item} - {failure}")
            passed = False

    for filename, (_, integrity) in VENDOR.items():
        relative = Path("static", "vendor", filename)
        try:
            valid = _matches_integrity((root / relative).read_bytes(), integrity)
        except OSError:
            valid = False
        report(valid, relative.as_posix(), "missing, empty, or SHA-384 mismatch (run --fetch-vendor)")

    for source in dict.fromkeys(_SCRIPT_ORDER + _COMPANION_SCRIPT_ORDER):
        if not source.startswith("/static/vendor/"):
            relative = source.lstrip("/")
            report((root / relative).is_file(), relative, "missing local script")

    try:
        offline = _offline_scripts((root / "static" / "index.html").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        offline = False
    report(offline, "static/index.html", "expected local Chart.js, pet-art.js, pet-animator.js, app.js, and Alpine.js in order with pinned vendor hashes")

    spec_path = root / "sanitycheck.spec"
    try:
        spec = spec_path.read_text(encoding="utf-8")
        compile(spec, str(spec_path), "exec")
        valid_spec = "console=False" in spec and "BUNDLE(" in spec
    except (OSError, ValueError, SyntaxError):
        valid_spec = False
    report(valid_spec, "sanitycheck.spec", "expected a valid windowed EXE and macOS BUNDLE")

    for package, module in (("pywebview", "webview"), ("PyInstaller", "PyInstaller")):
        report(importlib.util.find_spec(module) is not None, package, "install requirements-dev.txt with this interpreter")

    try:
        companion_offline = _offline_companion_scripts((root / "static" / "companion.html").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        companion_offline = False
    report(
        companion_offline, "static/companion.html",
        "expected local pet-art.js, pet-animator.js, companion.js, and pinned Alpine.js in order with no external scripts",
    )
    return passed


def fetch_vendor(root: Path = ROOT) -> None:
    import httpx

    assets: dict[str, bytes] = {}
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for filename, (url, integrity) in VENDOR.items():
            response = client.get(url)
            response.raise_for_status()
            if not _matches_integrity(response.content, integrity):
                raise ValueError(f"SHA-384 mismatch for {filename}")
            assets[filename] = response.content

    directory = root / "static" / "vendor"
    directory.mkdir(parents=True, exist_ok=True)
    for filename, content in assets.items():
        path = directory / filename
        path.write_bytes(content)
        print(f"PASS {path.relative_to(root).as_posix()} (SHA-384 verified)")


def _file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_checksum_file(path: Path) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SHA256_LINE_RE.match(line)
        if not match:
            raise ValueError(f"malformed checksum line in {path.name}: {raw_line!r}")
        digest, name = match.group(1).lower(), match.group(2)
        if Path(name).name != name:
            raise ValueError(f"invalid checksum target name in {path.name}: {name!r}")
        entries.append((digest, name))
    return entries


def write_checksums(dist_dir: Path | None = None) -> list[tuple[str, str]]:
    target_dir = dist_dir if dist_dir is not None else ROOT / "dist"
    if not target_dir.is_dir():
        raise FileNotFoundError(f"dist directory not found: {target_dir}")
    zips = sorted(path for path in target_dir.iterdir() if path.is_file() and path.suffix == ".zip")
    if not zips:
        raise FileNotFoundError(f"no .zip archives found in {target_dir}")
    zip_names = {path.name for path in zips}
    for sidecar in target_dir.glob("*.zip.sha256"):
        if sidecar.name[:-len(".sha256")] not in zip_names:
            sidecar.unlink(missing_ok=True)
    records: list[tuple[str, str]] = []
    for zip_path in zips:
        digest = _file_sha256(zip_path)
        line = f"{digest}  {zip_path.name}\n"
        (target_dir / f"{zip_path.name}.sha256").write_text(line, encoding="ascii", newline="\n")
        records.append((digest, zip_path.name))
    summary = "".join(f"{digest}  {name}\n" for digest, name in records)
    (target_dir / "SHA256SUMS.txt").write_text(summary, encoding="ascii", newline="\n")
    return records


def verify_checksums(dist_dir: Path | None = None) -> bool:
    target_dir = dist_dir if dist_dir is not None else ROOT / "dist"
    passed = True

    def report(ok: bool, item: str, failure: str) -> None:
        nonlocal passed
        if ok:
            print(f"PASS {item}")
        else:
            print(f"FAIL {item} - {failure}")
            passed = False

    if not target_dir.is_dir():
        report(False, str(target_dir), "dist directory does not exist")
        return False

    zips = sorted(path for path in target_dir.iterdir() if path.is_file() and path.suffix == ".zip")
    if not zips:
        report(False, str(target_dir), "no .zip archives found")
        return False

    actual_digests = {zip_path.name: _file_sha256(zip_path) for zip_path in zips}
    sidecars = sorted(path for path in target_dir.iterdir() if path.is_file() and path.name.endswith(".zip.sha256"))
    orphans = [p.name for p in sidecars if p.name[:-len(".sha256")] not in actual_digests]
    report(not orphans, "orphan .zip.sha256 check", f"stale sidecar(s) without matching .zip: {', '.join(orphans)}")

    sidecar_digests: dict[str, str] = {}
    for zip_name, actual in actual_digests.items():
        sidecar_path = target_dir / f"{zip_name}.sha256"
        if not sidecar_path.is_file():
            report(False, sidecar_path.name, "missing .zip.sha256 file")
            continue
        try:
            entries = _parse_checksum_file(sidecar_path)
        except (OSError, ValueError) as exc:
            report(False, sidecar_path.name, str(exc))
            continue
        ok = len(entries) == 1 and entries[0] == (actual, zip_name)
        if len(entries) == 1 and entries[0][1] == zip_name:
            sidecar_digests[zip_name] = entries[0][0]
        report(ok, sidecar_path.name, f"expected {actual}  {zip_name}, got {entries!r}")

    sums_path = target_dir / "SHA256SUMS.txt"
    if not sums_path.is_file():
        report(False, "SHA256SUMS.txt", "missing SHA256SUMS.txt")
        return False
    try:
        sum_entries = _parse_checksum_file(sums_path)
    except (OSError, ValueError) as exc:
        report(False, "SHA256SUMS.txt", str(exc))
        return False

    seen: set[str] = set()
    duplicates: list[str] = []
    missing_archives: list[str] = []
    mismatches: list[str] = []
    for digest, name in sum_entries:
        if name in seen:
            duplicates.append(name)
        seen.add(name)
        if name not in actual_digests:
            missing_archives.append(name)
        elif digest != actual_digests[name] or sidecar_digests.get(name) != digest:
            mismatches.append(name)
    unlisted = sorted(set(actual_digests) - seen)

    report(not duplicates, "SHA256SUMS.txt duplicates", f"duplicate entries: {', '.join(duplicates)}")
    report(not missing_archives, "SHA256SUMS.txt targets", f"references missing archive(s): {', '.join(missing_archives)}")
    report(not unlisted, "SHA256SUMS.txt coverage", f"unlisted archive(s) in dist: {', '.join(unlisted)}")
    report(not mismatches, "SHA256SUMS.txt digests", f"digest mismatch for: {', '.join(mismatches)}")
    return passed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or build the SanityCheck desktop app")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="run preflight checks only")
    modes.add_argument("--fetch-vendor", action="store_true", help="refresh the pinned offline JavaScript files")
    modes.add_argument("--checksums", action="store_true", help="generate and verify .zip.sha256 and SHA256SUMS.txt for dist/*.zip")
    modes.add_argument("--verify-checksums", action="store_true", help="verify .zip.sha256 and SHA256SUMS.txt against dist/*.zip")
    args = parser.parse_args(argv)

    if args.checksums:
        try:
            write_checksums(ROOT / "dist")
        except (OSError, ValueError) as exc:
            print(f"FAIL checksums - {exc}", file=sys.stderr)
            return 1
        return 0 if verify_checksums(ROOT / "dist") else 1

    if args.verify_checksums:
        return 0 if verify_checksums(ROOT / "dist") else 1

    if args.fetch_vendor:
        import httpx

        try:
            fetch_vendor(ROOT)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            print(f"FAIL vendor download - {exc}", file=sys.stderr)
            return 1
        return 0

    if not check(ROOT):
        return 1
    if args.check:
        return 0

    result = subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--clean", "--noconfirm", "sanitycheck.spec"], cwd=ROOT, check=False,
    )
    if result.returncode:
        return result.returncode
    artifact = {
        "darwin": Path("dist", "SanityCheck.app"),
        "win32": Path("dist", "SanityCheck", "SanityCheck.exe"),
    }.get(sys.platform, Path("dist", "SanityCheck", "SanityCheck"))
    if sys.platform == "win32":
        win_config = ROOT / "assets" / "SanityCheck.exe.config"
        if win_config.is_file():
            shutil.copyfile(win_config, (ROOT / artifact).with_name(win_config.name))
    print(ROOT / artifact)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
