from __future__ import annotations

import json
import random
import re
import secrets
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from core.models import BenchmarkCase, FormatValidatorSpec, UnitTestValidatorSpec

MAX_SEED = 2_147_483_647
_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z_0-9]*)\s*\}\}")


def resolve_seed(seed: int | None = None) -> int:
    if seed is None:
        return secrets.randbelow(MAX_SEED)
    if type(seed) is not int or not 0 <= seed <= MAX_SEED:
        raise ValueError(f"Seed must be an integer between 0 and {MAX_SEED}")
    return seed


def _int_param(params: dict[str, Any], name: str, default: int, lower: int, upper: int) -> int:
    if params.keys() - {name}:
        raise ValueError("Unknown generator parameter")
    value = params.get(name, default)
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name} must be an integer between {lower} and {upper}")
    return value


def _ledger(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    count = _int_param(params, "transaction_count", rng.randint(6, 8), 6, 8)
    accounts = ("A", "B", "C", "D")
    initial = {account: rng.randint(500, 1900) for account in accounts}
    balances = initial.copy()
    transactions = []
    fees = 0
    for _ in range(count):
        source, target = rng.sample(accounts, 2)
        amount, limit = rng.randint(120, 1700), rng.randint(250, 1350)
        bps = rng.randint(80, 550)
        numerator, denominator = rng.choice(((3, 4), (5, 4), (7, 6), (11, 9), (13, 10)))
        transactions.append([source, target, amount, limit, bps, numerator, denominator])
        principal = min(amount, limit)
        fee = principal * bps // 10_000
        if balances[source] >= principal + fee:
            cashback_pct = 2 if principal >= 600 else 1 if principal >= 300 else 0
            balances[source] += principal * cashback_pct // 100 - principal - fee
            balances[target] += principal * numerator // denominator
            fees += fee
    return {
        "initial_balances": initial, "transactions": transactions,
        **{f"balance_{account}": balance for account, balance in balances.items()}, "total_fees": fees,
    }


def _dag(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    length = _int_param(params, "stream_length", 6, 2, 12)
    modulus = rng.randrange(97, 4094, 2)
    return {
        "dag_prefix": "node_" + "".join(rng.choices("abcdefghijklmnopqrstuvwxyz", k=5)),
        "dag_modulus": modulus,
        "dag_weights": rng.sample(range(2, 70), 3),
        "dag_updates": [[[rng.randrange(3), rng.randrange(-modulus, modulus * 2)] for _ in range(length)]
                        for _ in range(50)],
    }


def _schedule_state(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    count = _int_param(params, "task_count", rng.randint(6, 8), 6, 8)
    capacity = rng.randint(4, 8)
    names = [f"J{number}" for number in rng.sample(range(100, 10_000), count)]
    tasks = {}
    for index, name in enumerate(names):
        dependencies = (
            [names[0]] if index == 2 else [names[2]] if index == 3 else
            rng.sample([names[j] for j in (0, 1, *range(4, index))], rng.randint(1, 2)) if index >= 4 else []
        )
        tasks[name] = {
            "priority": 9 if index == 0 else rng.randint(1, 8),
            "resources": rng.randint(1, capacity - 1),
            "ticks": rng.randint(3, 5) if index == 0 else rng.randint(1, 4),
            "dependencies": dependencies,
        }
    events = [[1, "preempt", names[0]], [2, "cancel", names[2]]]
    remaining = {name: task["ticks"] for name, task in tasks.items()}
    running: set[str] = set()
    completed: list[str] = []
    cancelled: set[str] = set()
    peak = tick = 0
    priority_order = sorted(tasks, key=lambda name: (-tasks[name]["priority"], name))
    while remaining:
        paused: set[str] = set()
        for when, operation, target in events:
            if when != tick or target not in remaining:
                continue
            if operation == "preempt":
                if target in running:
                    running.remove(target)
                    remaining[target] = tasks[target]["ticks"]
                    paused.add(target)
            else:
                cancelled.add(target)
                # Dependencies point only to tasks declared earlier, so one pass propagates cancellation.
                for name, task in tasks.items():
                    if name in remaining and cancelled.intersection(task["dependencies"]):
                        cancelled.add(name)
                for name in cancelled:
                    remaining.pop(name, None)
                    running.discard(name)

        usage = sum(tasks[name]["resources"] for name in running)
        done = set(completed)
        for name in priority_order:
            task = tasks[name]
            if (name in remaining and name not in running and name not in paused
                    and done.issuperset(task["dependencies"]) and usage + task["resources"] <= capacity):
                running.add(name)
                usage += task["resources"]
        peak = max(peak, usage)
        for name in sorted(running):
            remaining[name] -= 1
            if remaining[name] == 0:
                running.remove(name)
                del remaining[name]
                completed.append(name)
        tick += 1
    return {
        "schedule_capacity": capacity, "schedule_tasks": tasks, "schedule_events": events,
        "completed_order": completed, "cancelled_tasks": sorted(cancelled), "resource_peak": peak,
    }


GENERATOR_REGISTRY: dict[str, Callable[[random.Random, dict[str, Any]], dict[str, Any]]] = {
    "ledger_matrix_v1": _ledger,
    "dag_params_v1": _dag,
    "schedule_state_v1": _schedule_state,
}


class CaseTemplateEngine:
    @staticmethod
    def materialize_case(case: BenchmarkCase, seed: int) -> tuple[BenchmarkCase, dict[str, Any]]:
        result = case.model_copy(deep=True)
        if case.generator is None:
            return result, {}
        generator = GENERATOR_REGISTRY.get(case.generator.kind)
        if generator is None:
            raise ValueError(f"Unknown case generator: {case.generator.kind}")
        variables = generator(random.Random(f"{resolve_seed(seed)}:{case.id}"), case.generator.params)

        def lookup(name: str) -> Any:
            if name not in variables:
                raise ValueError(f"Unknown case template variable: {name}")
            return variables[name]

        def replace_text(text: str) -> str:
            def substitute(match: re.Match[str]) -> str:
                value = lookup(match[1])
                return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            return _PLACEHOLDER.sub(substitute, text)

        def replace_json(value: Any) -> Any:
            if isinstance(value, str):
                exact = _PLACEHOLDER.fullmatch(value)
                return deepcopy(lookup(exact[1])) if exact else replace_text(value)
            if isinstance(value, list):
                return [replace_json(item) for item in value]
            if isinstance(value, dict):
                rendered = {}
                for key, item in value.items():
                    output_key = replace_text(key)
                    if output_key in rendered:
                        raise ValueError(f"Duplicate rendered schema key: {output_key}")
                    rendered[output_key] = replace_json(item)
                return rendered
            return value

        result.prompt = replace_text(result.prompt)
        result.follow_up_turns = [replace_text(text) for text in result.follow_up_turns]
        for fixture in result.fixtures:
            fixture.content = replace_text(fixture.content)
        for spec in result.validators:
            if isinstance(spec, UnitTestValidatorSpec) and spec.config.test_code is not None:
                spec.config.test_code = replace_text(spec.config.test_code)
            if isinstance(spec, FormatValidatorSpec) and spec.config.json_schema is not None:
                spec.config.json_schema = replace_json(spec.config.json_schema)
        return result, variables
