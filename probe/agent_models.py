from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path

import httpx

from core.config import AppSettings
from core.models import AgentId, CodexModelOption, CodexModelsResponse
from probe.codex_models import MODEL_ID_PATTERN, _read_local_file, discover_codex_models
from probe.runners.openai_api import api_client, api_key, api_secrets, valid_api_model

_LOCAL_MODELS = {
    "claude_code": (".claude", ("claude-sonnet-4-6", "claude-opus-4-6", "claude-haiku-4-5")),
    "gemini_cli": (".gemini", ("gemini-2.5-pro", "gemini-2.5-flash", "gemini-3-pro-preview")),
}


def _local_models(agent_id: AgentId) -> CodexModelsResponse:
    folder, candidates = _LOCAL_MODELS[agent_id]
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


async def discover_agent_models(agent_id: AgentId, settings: AppSettings) -> CodexModelsResponse:
    if agent_id == "codex":
        return await asyncio.to_thread(discover_codex_models, settings.codex_model)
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
