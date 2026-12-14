from __future__ import annotations

import asyncio
import json
import re
import stat
from pathlib import Path
from time import monotonic
from weakref import WeakKeyDictionary, ReferenceType, ref

import httpx

from core.config import AppSettings
from core.models import AgentId, CodexModelOption, CodexModelsResponse
from core.platform import find_cli_binary, get_subprocess_creation_kwargs, is_windows
from core.profiles import infer_effort_from_slug
from core.proxy_detect import ProxyDetector
from probe.codex_models import MODEL_ID_PATTERN, _read_local_file, discover_codex_models
from probe.codex_runner import SandboxContext, _process_command, child_job, finish_child
from probe.runners.base import _PROXY_KEYS, build_cli_proxy_env, cli_secrets, redact_secrets
from probe.runners.openai_api import api_client, api_key, api_secrets, valid_api_model

_LOCAL_MODELS = {
    "deepseek_harness": (".dsh", ("deepseek-v4-pro", "deepseek-flash", "deepseek-reasoner",
                                 "deepseek-chat", "deepseek-r1")),
    "claude_code": (".claude", ("claude-sonnet-4-6", "claude-opus-4-6", "claude-haiku-4-5")),
    "gemini_cli": (".gemini", ("gemini-2.5-pro", "gemini-2.5-flash", "gemini-3-pro-preview")),
}
_AGY_TIMEOUT = 25.0
_AGY_OUTPUT_LIMIT = 1024 * 1024
_AGY_CACHE_TTL = 60.0
_ANSI_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[0-~])")
_SPINNER = re.compile(r"^[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏◐◓◑◒|/\\-]\s+")
_AGY_CACHE: dict[tuple[str, str, str], tuple[float, tuple[tuple[str, str], ...]]] = {}
_AGY_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, ReferenceType[asyncio.Lock]] = WeakKeyDictionary()
_cache_generation = 0


def clear_agent_models_cache() -> None:
    global _cache_generation
    _cache_generation += 1
    _AGY_CACHE.clear()


def _is_agy_binary(binary: Path) -> bool:
    names = {"agy", "agy.exe", "agy.cmd", "agy.bat"} if is_windows() else {"agy"}
    if binary.name.casefold() in names:
        return True
    try:
        return binary.resolve().name.casefold() in names
    except (OSError, RuntimeError):
        return False


def _model_display_name(label: str, slug: str, secrets: tuple[str, ...]) -> str:
    clean = "".join(char for char in label if char.isprintable() or char.isspace())
    clean = " ".join(clean.split())
    return redact_secrets(clean, secrets)[:128] or slug


def _parse_agy_models(raw: str, secrets: tuple[str, ...] = ()) -> tuple[tuple[str, str], ...]:
    models: dict[str, str] = {}
    for line in _ANSI_CONTROL.sub("", raw).split("\n"):
        last = next((part.strip() for part in reversed(line.split("\r")) if part.strip()), "")
        if not last:
            continue
        last = _SPINNER.sub("", last, count=1)
        columns = last.split("\t", 1) if "\t" in last else re.split(r"\s{2,}", last, maxsplit=1)
        slug = columns[0].strip()
        if slug.endswith((".", ":")):
            continue
        if len(columns) == 1:
            if not ("-" in slug or "/" in slug):
                continue
        elif slug.casefold() in {"model", "slug", "id", "name"}:
            continue
        if not MODEL_ID_PATTERN.fullmatch(slug) or any(secret and secret in slug for secret in secrets):
            continue
        label = columns[1] if len(columns) == 2 else ""
        models.setdefault(slug, _model_display_name(label, slug, secrets))
    return tuple(models.items())


async def _discard_stdout(reader: asyncio.StreamReader) -> None:
    while await reader.read(65536):
        pass


async def _fetch_agy_models(binary: Path, env: dict[str, str]) -> str:
    async with SandboxContext() as sandbox:
        launch = asyncio.create_task(asyncio.create_subprocess_exec(
            *_process_command(binary, ["models"]), cwd=sandbox.sandbox_dir, env=env,
            stdin=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, **get_subprocess_creation_kwargs(),
        ))
        proc = None
        close_job = lambda: None
        completed = False
        try:
            async with asyncio.timeout(_AGY_TIMEOUT):
                proc = await asyncio.shield(launch)
                if proc.returncode is None:
                    try:
                        close_job = child_job(proc)
                    except OSError:
                        if proc.returncode is None:
                            raise
                assert proc.stdout is not None
                output = bytearray()
                while chunk := await proc.stdout.read(min(65536, _AGY_OUTPUT_LIMIT + 1 - len(output))):
                    output.extend(chunk)
                    if len(output) > _AGY_OUTPUT_LIMIT:
                        raise ValueError("Antigravity model catalog exceeds the output limit")
                if await proc.wait():
                    raise ValueError("Antigravity model catalog command failed")
                completed = True
                return output.decode("utf-8", errors="replace")
        finally:
            if proc is None:
                # A cancelled launch can still create a child before the transport is ready.
                launched, = await asyncio.gather(launch, return_exceptions=True)
                if not isinstance(launched, BaseException):
                    proc = launched
            if proc is not None:
                # Keep draining while killing the process so a full stdout pipe cannot
                # prevent asyncio from observing subprocess termination.
                drain = asyncio.create_task(_discard_stdout(proc.stdout)) if not completed and proc.stdout else None
                cleanup = asyncio.create_task(finish_child(proc, close_job, stop=not completed))
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    await cleanup
                    raise
                finally:
                    if drain is not None:
                        drain.cancel()
                        await asyncio.gather(drain, return_exceptions=True)


async def _cached_agy_models(
    binary: Path, override: str, detected_proxy: str, env: dict[str, str], secrets: tuple[str, ...],
) -> tuple[tuple[str, str], ...]:
    loop = asyncio.get_running_loop()
    lock_ref = _AGY_LOCKS.get(loop)
    lock = lock_ref() if lock_ref else None
    if lock is None:
        lock = asyncio.Lock()
        _AGY_LOCKS[loop] = ref(lock)
    key = (str(binary), override, detected_proxy)
    async with lock:
        if (cached := _AGY_CACHE.get(key)) is not None and monotonic() < cached[0]:
            return cached[1]
        _AGY_CACHE.pop(key, None)
        generation = _cache_generation
        models = _parse_agy_models(await _fetch_agy_models(binary, env), secrets)
        if models and generation == _cache_generation:
            _AGY_CACHE[key] = (monotonic() + _AGY_CACHE_TTL, models)
        return models


_DSH_FIELD = lambda key: re.compile(rf"""^[ \t]*{key}:[ \t]*(['"]?)([^\s'"]+)\1[ \t]*(?:#.*)?$""", re.M)
_DSH_MODEL_RE = _DSH_FIELD("model")
_DSH_PROVIDER_RE = _DSH_FIELD("provider")


def read_dsh_default_model_config() -> tuple[str | None, str | None, bool]:
    directory = Path.home() / ".dsh"
    sources = (
        (directory,),
        (directory, directory / "profiles", directory / "profiles" / "headless"),
        (directory, directory / "profiles", directory / "profiles" / "desktop"),
    )
    available = False
    provider: str | None = None
    secrets = cli_secrets()
    for parents in sources:
        try:
            for parent in parents:
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise OSError("Model settings directory is a link or not a directory")
            patch = parents[-1] / "cordis.patch.yml"
            info = patch.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            raw = _read_local_file(patch, max_bytes=2 * 1024 * 1024)
            available = True
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            prov_match = _DSH_PROVIDER_RE.search(raw)
            if prov_match and MODEL_ID_PATTERN.fullmatch(cand_prov := prov_match[2]) and not any(
                secret in cand_prov for secret in secrets
            ):
                provider = cand_prov
            match = _DSH_MODEL_RE.search(raw)
            if match and MODEL_ID_PATTERN.fullmatch(model := match[2]) and not model.startswith("sk-") and not any(
                secret in model for secret in secrets
            ):
                return model, provider, True
        except (OSError, ValueError, RuntimeError):
            continue
    return None, provider, available


def _local_models(agent_id: AgentId) -> CodexModelsResponse:
    folder, candidates = _LOCAL_MODELS[agent_id]
    if agent_id == "deepseek_harness":
        current, _, available = read_dsh_default_model_config()
        names = dict.fromkeys((current, *candidates) if current else candidates)
        return CodexModelsResponse(
            current_model=current, source_available=available,
            models=[CodexModelOption(slug=name, display_name=name, is_current=name == current) for name in names],
        )
    current = None
    available = False
    directory = Path.home() / folder
    sources = [(directory,)]
    if agent_id == "gemini_cli":
        sources.append((directory, directory / "antigravity-cli"))
    for parents in sources:
        try:
            for parent in parents:
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                    raise OSError("Model settings directory is a link or not a directory")
            config = json.loads(_read_local_file(parents[-1] / "settings.json", max_bytes=2 * 1024 * 1024))
            if not isinstance(config, dict):
                continue
            available = True
            model = config.get("model")
            if agent_id == "gemini_cli" and isinstance(model, dict):
                model = model.get("name")
            if isinstance(model, str) and MODEL_ID_PATTERN.fullmatch(model):
                current = model
                break
        except (OSError, ValueError, RuntimeError):
            continue
    names = dict.fromkeys((current, *candidates) if current else candidates)
    return CodexModelsResponse(
        current_model=current, source_available=available,
        models=[CodexModelOption(slug=name, display_name=name, is_current=name == current) for name in names],
    )


async def _gemini_models(settings: AppSettings) -> CodexModelsResponse:
    local = await asyncio.to_thread(_local_models, "gemini_cli")
    override = (settings.proxy_override or "").strip()
    secrets = tuple(sorted({
        value for value in (*cli_secrets(settings.openai_api_key_env, settings.judge_api_key_env), *api_secrets(settings),
                            override, settings.openai_api_base_url, settings.judge_base_url,
                            settings.judge_api_key) if value
    }, key=len, reverse=True))

    try:
        binary = await asyncio.to_thread(find_cli_binary, ("gemini", "agy"), settings.gemini_binary)
        if binary is None or not _is_agy_binary(binary):
            return _merge_gemini_models(local, (), secrets)
        env, detected_proxy, proxy_secrets = await asyncio.to_thread(build_cli_proxy_env, settings.proxy_override)
        secrets = tuple(sorted(set(secrets).union(proxy_secrets), key=len, reverse=True))
        rows = await _cached_agy_models(binary, override, detected_proxy, env, secrets)
    except (OSError, TimeoutError, ValueError):
        rows = ()
    return _merge_gemini_models(local, rows, secrets)


def _merge_gemini_models(
    local: CodexModelsResponse, rows: tuple[tuple[str, str], ...], secrets: tuple[str, ...],
) -> CodexModelsResponse:
    def safe(slug: str) -> bool:
        return not any(secret in slug for secret in secrets)

    current = local.current_model
    if current and not safe(current):
        current = None
    models = {slug: _model_display_name(label, slug, secrets) for slug, label in rows if safe(slug)}
    if not models:
        if current == local.current_model and all(safe(option.slug) for option in local.models):
            return local
        return local.model_copy(update={
            "current_model": current, "models": [option for option in local.models if safe(option.slug)],
        })
    if current and current not in models:
        models = {current: current, **models}
    return CodexModelsResponse(
        current_model=current, source_available=True,
        models=[CodexModelOption(
            slug=slug, display_name=label, is_current=slug == current, default_reasoning_level=infer_effort_from_slug(slug),
        ) for slug, label in models.items()],
    )


async def discover_agent_models(agent_id: AgentId, settings: AppSettings) -> CodexModelsResponse:
    if agent_id == "codex":
        return await asyncio.to_thread(discover_codex_models, settings.codex_model)
    if agent_id == "gemini_cli":
        return await _gemini_models(settings)
    if agent_id != "openai_api":
        return await asyncio.to_thread(_local_models, agent_id)
    key = api_key(settings)
    if not key:
        return CodexModelsResponse()
    secrets = api_secrets(settings)
    try:
        async with asyncio.timeout(5):
            async with await api_client(settings, key, timeout=5) as client:
                response = await client.get("models")
                response.raise_for_status()
                items = response.json().get("data")
        if not isinstance(items, list):
            return CodexModelsResponse()
        model_ids = dict.fromkeys(
            name for item in items if isinstance(item, dict) and isinstance(name := item.get("id"), str)
            and valid_api_model(name) and not any(secret in name for secret in secrets)
        )
        return CodexModelsResponse(
            source_available=True, models=[CodexModelOption(slug=name, display_name=name) for name in model_ids],
        )
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, AttributeError, TimeoutError, RecursionError):
        return CodexModelsResponse()
