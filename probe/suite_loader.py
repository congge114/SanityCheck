from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal

import yaml
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from core.models import (
    AgentId, LlmJudgeValidatorSpec,
    AstValidatorSpec, BenchmarkSuite, FormatValidatorSpec, SandboxStateValidatorSpec,
    UnitTestValidatorSpec, VisionCaptchaValidatorSpec,
)
from core.paths import get_builtin_suites_dir, get_custom_suites_dir, get_suites_dir
from probe.case_generator import CaseTemplateEngine
from probe.codex_runner import case_path_parts, safe_resolve_under_sandbox, sandbox_path_parts

_COMMON_BUILTINS = ("lite", "standard", "deep", "frontier", "ultra")
_VENDOR_BUILTINS = ("codex_suite", "claude_suite", "gemini_suite", "openai_api_suite")
_BUILTINS = (*_COMMON_BUILTINS, *_VENDOR_BUILTINS)
_RESERVED = {*_BUILTINS, "template"}
_EXTENSIONS = {".yaml", ".yml", ".json"}
_MAX_BYTES = 2 * 1024 * 1024
_ID_PATTERN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


class SuiteValidationError(ValueError):
    def __init__(self, field_errors: list[dict[str, Any]]) -> None:
        self.field_errors = field_errors
        super().__init__("; ".join(
            f"{'.'.join(map(str, item['path'])) or '<suite>'}: {item['message']}"
            for item in field_errors
        ))


def _error(path: list[str | int], message: str) -> SuiteValidationError:
    return SuiteValidationError([{"path": path, "message": message}])


def _assert_json_tree(value: Any) -> None:
    # SafeLoader allows shared and recursive aliases. Cap the expanded input before validation.
    pending = [(value, 0)]
    nodes = 0
    while pending:
        item, depth = pending.pop()
        nodes += 1
        if depth > 80 or nodes > 100_000:
            raise _error([], "Suite structure exceeds the nesting or item limit")
        if isinstance(item, dict):
            if not all(isinstance(key, str) for key in item):
                raise _error([], "Mapping keys must be strings")
            pending.extend((entry, depth + 1) for entry in item.values())
        elif isinstance(item, list):
            pending.extend((entry, depth + 1) for entry in item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise _error([], "Non-finite numbers are not valid JSON")
        elif item is not None and not isinstance(item, (str, bool, int, float)):
            raise _error([], "Suite may only contain JSON-compatible values")


def _safe_case_path(path: str, location: list[str | int], errors: list[dict[str, Any]]) -> tuple[str, ...]:
    try:
        return tuple(part.casefold() for part in case_path_parts(path))
    except ValueError as exc:
        errors.append({"path": location, "message": str(exc)})
        return ()


def _check_cases(suite: BenchmarkSuite) -> None:
    errors: list[dict[str, Any]] = []
    case_ids = set()
    for index, case in enumerate(suite.cases):
        path: list[str | int] = ["cases", index]
        if case.id in case_ids:
            errors.append({"path": [*path, "id"], "message": "Duplicate case ID"})
        case_ids.add(case.id)
        if case.generator is not None:
            try:
                CaseTemplateEngine.materialize_case(case, 0)
            except ValueError as exc:
                errors.append({"path": [*path, "generator"], "message": str(exc)})
        fixture_files = set()
        fixture_parents = set()
        for fixture_index, fixture in enumerate(case.fixtures):
            loc = [*path, "fixtures", fixture_index, "path"]
            if parts := _safe_case_path(fixture.path, loc, errors):
                parents = {parts[:size] for size in range(1, len(parts))}
                if parts in fixture_files or parts in fixture_parents or fixture_files & parents:
                    errors.append({"path": loc, "message": "Fixture paths overlap"})
                fixture_files.add(parts)
                fixture_parents.update(parents)

        spec_ids = set()
        for spec_index, spec in enumerate(case.validators):
            loc = [*path, "validators", spec_index]
            if spec.id in spec_ids:
                errors.append({"path": [*loc, "id"], "message": "Duplicate validator ID"})
            spec_ids.add(spec.id)
            config_loc = [*loc, "config"]
            match spec:
                case AstValidatorSpec() if spec.config.target_file != "__stdout__":
                    _safe_case_path(spec.config.target_file, [*config_loc, "target_file"], errors)
                case FormatValidatorSpec() if spec.config.target != "agent_message":
                    _safe_case_path(spec.config.target, [*config_loc, "target"], errors)
                case UnitTestValidatorSpec():
                    if spec.config.test_file is not None:
                        _safe_case_path(spec.config.test_file, [*config_loc, "test_file"], errors)
                case SandboxStateValidatorSpec():
                    for key in ("files_must_exist", "files_must_not_exist", "files_must_be_unchanged"):
                        for pos, target in enumerate(getattr(spec.config, key)):
                            _safe_case_path(target, [*config_loc, key, pos], errors)
                    for pos, assertion in enumerate(spec.config.file_content_assertions):
                        _safe_case_path(assertion.path, [*config_loc, "file_content_assertions", pos, "path"], errors)
                case VisionCaptchaValidatorSpec():
                    image_loc = [*config_loc, "image_path"]
                    if parts := _safe_case_path(spec.config.image_path, image_loc, errors):
                        parents = {parts[:size] for size in range(1, len(parts))}
                        if parts in fixture_files or parts in fixture_parents or fixture_files & parents:
                            errors.append({"path": image_loc, "message": "Captcha image path overlaps a case file"})
                        fixture_files.add(parts)
                        fixture_parents.update(parents)
                case LlmJudgeValidatorSpec():
                    for pos, target in enumerate(spec.config.target_files):
                        _safe_case_path(target, [*config_loc, "target_files", pos], errors)
                    ids = [item.id for item in spec.config.rubric]
                    if len(set(ids)) != len(ids):
                        errors.append({"path": [*config_loc, "rubric"], "message": "Duplicate rubric item ID"})
    if errors:
        raise SuiteValidationError(errors)


class SuiteLoader:
    def __init__(self, builtin_dir: Path | None = None, custom_dir: Path | None = None) -> None:
        self.builtin_dir = builtin_dir if builtin_dir is not None else get_builtin_suites_dir()
        self.custom_dir = custom_dir
        schema = json.loads((get_suites_dir() / "schema.json").read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        self._validator = Draft202012Validator(schema)

    def _custom_root(self) -> Path:
        root = get_custom_suites_dir() if self.custom_dir is None else self.custom_dir
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _decode(self, filename: str, content: bytes, *, custom: bool) -> BenchmarkSuite:
        if len(content) > _MAX_BYTES:
            raise _error([], "Suite exceeds the 2 MB size limit")
        suffix = Path(filename).suffix.lower()
        if suffix not in _EXTENSIONS:
            raise _error([], "Supported extensions are .yaml, .yml and .json")
        try:
            text = content.decode("utf-8-sig")
            data = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
        except (ValueError, yaml.YAMLError, RecursionError) as exc:
            raise _error([], f"Invalid {suffix} input: {exc}") from exc
        _assert_json_tree(data)
        if custom and isinstance(data, dict):
            metadata, cases = data.get("metadata"), data.get("cases")
            if isinstance(metadata, dict) and "detection_confidence" not in metadata and isinstance(cases, list):
                kinds = {spec["type"] for case in cases if isinstance(case, dict)
                         and isinstance(case.get("validators"), list) for spec in case["validators"]
                         if isinstance(spec, dict) and isinstance(spec.get("type"), str)}
                metadata["detection_confidence"] = round(min(0.95, max(0.70, 0.65 + 0.04 * len(cases)
                                                                       + 0.04 * len(kinds))), 2)

        errors = sorted(self._validator.iter_errors(data), key=lambda error: error.json_path)
        if errors:
            # A discriminator failure can hide the precise config field under oneOf.
            def most_specific(error: Any) -> list[Any]:
                if not error.context:
                    return [error]
                deepest = max(len(child.absolute_path) for child in error.context)
                return [leaf for child in error.context if len(child.absolute_path) == deepest
                        for leaf in most_specific(child)]

            raise SuiteValidationError([
                {"path": list(leaf.absolute_path), "message": leaf.message}
                for error in errors for leaf in most_specific(error)
            ])
        try:
            # Pydantic checks model-standard glob syntax and cross-field thresholds.
            # Preserve the rule index and field name in import errors.
            suite = BenchmarkSuite.model_validate(data)
        except ValidationError as exc:
            raise SuiteValidationError([
                {"path": list(error["loc"]), "message": error["msg"]}
                for error in exc.errors(include_url=False, include_input=False)
            ]) from exc
        if not _ID_PATTERN.fullmatch(suite.id):
            raise _error(["id"], "Invalid suite ID")
        try:
            sandbox_path_parts(f"{suite.id}.json")
        except ValueError as exc:
            raise _error(["id"], str(exc)) from exc
        if custom and (suite.id.casefold() in _RESERVED or suite.is_builtin or suite.tier != "custom"):
            raise _error(["id"] if suite.id.casefold() in _RESERVED else ["tier"],
                         "Custom suites must use an unreserved ID, tier custom, and is_builtin false")
        _check_cases(suite)
        return suite

    def _load_path(self, path: Path, *, custom: bool) -> BenchmarkSuite:
        try:
            path = safe_resolve_under_sandbox(path.parent, path.name)
            if not path.is_file():
                raise FileNotFoundError(path)
            with path.open("rb") as stream:
                content = stream.read(_MAX_BYTES + 1)
        except (OSError, ValueError) as exc:
            raise _error([], f"Cannot read suite {path.name!r}: {exc}") from exc
        return self._decode(path.name, content, custom=custom)

    def _custom_suites(self) -> list[tuple[Path, BenchmarkSuite]]:
        root = self._custom_root()
        seen: set[str] = set()
        result = []
        for path in sorted(root.iterdir(), key=lambda entry: entry.name.casefold()):
            if path.suffix.lower() not in _EXTENSIONS or path.name.startswith("."):
                continue
            suite = self._load_path(path, custom=True)
            key = suite.id.casefold()
            if key in seen:
                raise _error(["id"], f"Duplicate custom suite ID: {suite.id!r}")
            seen.add(key)
            result.append((path, suite))
        return result

    def list_all_suites(self, agent_id: AgentId | None = None) -> list[BenchmarkSuite]:
        suites = [*(self.get_suite(suite_id) for suite_id in _BUILTINS),
                  *(suite for _, suite in self._custom_suites())]
        if agent_id is None:
            return suites
        suites = [suite for suite in suites if not suite.target_agents or agent_id in suite.target_agents]
        return sorted(suites, key=lambda suite: agent_id not in suite.target_agents)

    def get_suite(self, suite_id: str) -> BenchmarkSuite:
        key = suite_id.casefold()
        if key in _BUILTINS:
            suite = self._load_path(self.builtin_dir / f"{key}.yaml", custom=False)
            if (suite.id != key or not suite.is_builtin
                    or (key in _COMMON_BUILTINS and suite.tier != key)
                    or (key in _VENDOR_BUILTINS and (suite.tier != "vendor" or not suite.target_agents))):
                raise _error(["id"], f"Built-in suite does not match {key!r}")
            return suite
        for _, suite in self._custom_suites():
            if suite.id.casefold() == key:
                return suite
        raise KeyError(suite_id)

    def import_suite_bytes(self, filename: str, content: bytes) -> BenchmarkSuite:
        try:
            if len(sandbox_path_parts(filename)) != 1:
                raise ValueError("Expected a file name")
        except ValueError as exc:
            raise _error(["filename"], str(exc)) from exc
        suite = self._decode(filename, content, custom=True)
        for _, existing in self._custom_suites():
            if existing.id.casefold() == suite.id.casefold():
                if existing == suite:
                    return existing
                raise _error(["id"], f"Custom suite already exists: {suite.id!r}")

        root = self._custom_root()
        target = safe_resolve_under_sandbox(root, f"{suite.id.casefold()}.json")
        temporary = None
        try:
            with NamedTemporaryFile("w", dir=root, encoding="utf-8", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(suite.model_dump_json(indent=2))
            # Publish atomically and fail if a concurrent import already claimed the ID.
            target.hardlink_to(temporary)
        except FileExistsError as exc:
            raise _error(["id"], f"Custom suite already exists: {suite.id!r}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return suite

    def delete_custom_suite(self, suite_id: str) -> None:
        if suite_id.casefold() in _RESERVED:
            raise PermissionError("Built-in suites cannot be deleted")
        for path, suite in self._custom_suites():
            if suite.id.casefold() == suite_id.casefold():
                safe_resolve_under_sandbox(path.parent, path.name).unlink()
                return
        raise KeyError(suite_id)

    def export_template(self, fmt: Literal["yaml", "json"]) -> tuple[str, str, bytes]:
        template = safe_resolve_under_sandbox(self.builtin_dir, "template.yaml")
        content = template.read_bytes()
        suite = self._decode(template.name, content, custom=False)
        if fmt == "yaml":
            return "template.yaml", "application/yaml", content
        if fmt == "json":
            return "template.json", "application/json", suite.model_dump_json(indent=2).encode("utf-8")
        raise ValueError(f"Unsupported template format: {fmt}")
