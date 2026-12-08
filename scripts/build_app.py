from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from base64 import b64encode
from hashlib import sha384
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or build the SanityCheck desktop app")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="run preflight checks only")
    modes.add_argument("--fetch-vendor", action="store_true", help="refresh the pinned offline JavaScript files")
    args = parser.parse_args(argv)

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
