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


def _invoice_calc(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    qty_a = rng.randint(2, 5)
    qty_b = rng.randint(2, 5)
    qty_c = rng.randint(1, 4)
    price_a = rng.randint(8, 35) * 10
    price_b = rng.randint(8, 35) * 10
    price_c = rng.randint(8, 35) * 10
    discount_b = rng.randint(1, 5) * 10
    subtotal_cents = qty_a * price_a + qty_b * price_b + qty_c * price_c
    discount_cents = qty_b * discount_b
    after = subtotal_cents - discount_cents
    free_threshold = (after // 100 + rng.choice((-1, 1))) * 100
    shipping_fee = rng.randint(3, 7) * 10
    shipping_cents = 0 if after >= free_threshold else shipping_fee
    return {
        "qty_a": qty_a, "qty_b": qty_b, "qty_c": qty_c,
        "price_a": price_a, "price_b": price_b, "price_c": price_c, "discount_b": discount_b,
        "subtotal_cents": subtotal_cents, "discount_cents": discount_cents, "after": after,
        "free_threshold": free_threshold, "shipping_fee": shipping_fee, "shipping_cents": shipping_cents,
        "total_cents": after + shipping_cents,
    }


def _tiered_invoice(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    items = {
        name: {"qty": rng.randint(2, 6), "unit_cents": rng.randrange(80, 321, 10), "category": category}
        for name, category in zip("ABCD", ("core", "addon", "core", "addon"), strict=True)
    }
    subtotal = sum(item["qty"] * item["unit_cents"] for item in items.values())
    volume_discount = sum(item["qty"] * item["unit_cents"] // 10 for item in items.values()
                          if item["category"] == "core" and item["qty"] >= 4)
    after_volume = subtotal - volume_discount
    coupon_cents = rng.randrange(50, 151, 10)
    coupon_threshold = after_volume + rng.choice((-100, 0, 100))
    discount = volume_discount + (coupon_cents if after_volume >= coupon_threshold else 0)
    after_coupon = subtotal - discount
    tax_pct = rng.choice((5, 8))
    tax = after_coupon * tax_pct // 100
    return {
        "items": items, "coupon_cents": coupon_cents, "coupon_threshold": coupon_threshold, "tax_pct": tax_pct,
        "subtotal_cents": subtotal, "discount_cents": discount, "tax_cents": tax, "total_cents": after_coupon + tax,
    }


def _dependency_budget(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    names = [f"T{index}" for index in range(1, 8)]
    tasks = {
        name: {
            "cost": rng.randint(2, 7),
            "priority": rng.randint(1, 9),
            "group": f"G{rng.randint(1, 4)}",
            "requires": sorted(rng.sample(names[:index], rng.randint(0, min(index, 2)))),
            "conflicts": sorted(rng.sample(names[:index], rng.randint(0, min(index, 1)))),
        }
        for index, name in enumerate(names)
    }
    budget = remaining = rng.randint(12, 20)
    dependencies: dict[str, set[str]] = {}
    for name, task in tasks.items():
        required = set(task["requires"])
        dependencies[name] = required.union(*(dependencies[dep] for dep in required))

    active: set[str] = set()
    revoked: set[str] = set()
    order: list[str] = []
    priorities = {name: task["priority"] for name, task in tasks.items()}

    def commit_pass() -> None:
        nonlocal remaining
        for name in sorted(names, key=lambda name: (-priorities[name], name)):
            if name in active or name in revoked:
                continue
            bundle = (dependencies[name] | {name}) - active
            if bundle & revoked:
                continue
            cost = sum(tasks[item]["cost"] for item in bundle)
            if cost > remaining:
                continue
            combined = active | bundle
            if len({tasks[item]["group"] for item in combined}) != len(combined):
                continue
            if any(combined.intersection(tasks[item]["conflicts"]) for item in combined):
                continue
            active.update(bundle)
            order.extend(sorted(bundle))  # Earlier IDs always precede their dependents.
            remaining -= cost

    commit_pass()
    revoke_target = rng.choice(sorted(active) or names)
    revoked = {revoke_target} | {name for name in active if revoke_target in dependencies[name]}
    remaining += sum(tasks[name]["cost"] for name in active & revoked)
    active.difference_update(revoked)

    boost_target = rng.choice(names)
    delta, topup = rng.randint(2, 6), rng.randint(2, 7)
    if boost_target not in revoked:
        priorities[boost_target] += delta
    remaining += topup
    commit_pass()
    return {
        "dep_budget": budget, "dep_tasks": tasks,
        "dep_events": [["revoke", revoke_target], ["boost", boost_target, delta, topup]],
        "committed_order": order, "revoked_tasks": sorted(revoked),
        "spent_budget": budget + topup - remaining, "remaining_budget": remaining,
    }


def _migration_optimum(modules, budgets, cap, target):
    # Bit positions follow the DAG, while comparisons use public IDs.
    names = list(modules)
    bits = {name: 1 << i for i, name in enumerate(names)}
    closure = {}
    states = {0: (0, 0, 0, 0, 0, ())}
    for name, mod in modules.items():
        deps = 0
        for parent in mod["requires"]:
            deps |= bits[parent] | closure[parent]
        closure[name] = deps
        zone = 1 << int(mod["zone"][1:])
        conflicts = sum(bits[x] for x in mod["blocks"])
        for mask, (cost, value, zones, blocked, needed, ids) in list(states.items()):
            total = cost + mod["downtime"]
            if total > max(budgets) + cap or zones & zone or mask & conflicts or blocked & bits[name]:
                continue
            states[mask | bits[name]] = (
                total, value + mod["value"], zones | zone, blocked | conflicts,
                needed | deps, tuple(sorted((*ids, name))),
            )

    def choices(done, previous, budget, frozen=0, cooldown=True):
        for mask, (cost, value, zones, _, needed, ids) in states.items():
            if cost > budget or mask & (done | frozen) or needed & ~(done | mask):
                continue
            if cooldown and zones & states[previous][2]:
                continue
            yield mask

    def phase_a(cross):
        best = None
        for a in choices(0, 0, budgets[0]):
            ca, va, *_, ia = states[a]
            carry = min(cap, budgets[0] - ca) if cross else 0
            for b in choices(a, a, budgets[1] + carry, cooldown=cross):
                cb, vb, *_, ib = states[b]
                key = (-va - vb, ca + cb, ia, ib, a, b)
                if best is None or key < best:
                    best = key
        return best

    optimum = phase_a(True)
    _, _, first, second, a, b = optimum
    rolled = (a | b) & sum(bits[n] for n in names if n == target or closure[n] & bits[target])
    if rolled.bit_count() < 3 or phase_a(False)[:2] == optimum[:2]:
        return None

    # Reject even value-greedy ties on the primary objective.
    order = sorted(names, key=lambda n: (-modules[n]["value"], n))
    done = prev = carry = score = 0
    for budget in budgets[:2]:
        valid = set(choices(done, prev, budget + carry))
        prev = 0
        for n in order:
            candidate = prev | ((bits[n] | closure[n]) & ~done)
            if candidate in valid:
                prev = candidate
        done |= prev
        carry = min(cap, budget + carry - states[prev][0])
        score += states[prev][1]
    if score >= -optimum[0]:
        return None

    survivors = (a | b) ^ rolled
    carry = min(cap, budgets[0] - states[a][0])
    available = budgets[2] + min(cap, budgets[1] + carry - states[b][0])
    c = min(choices(survivors, b, available, rolled),
            key=lambda m: (-states[m][1], states[m][0], states[m][-1]))
    final = [modules[n] for n in names if bits[n] & (survivors | c)]
    return {
        "wave1": list(first), "wave2": list(second),
        "rolled_back": sorted(n for n in names if bits[n] & rolled),
        "wave3": list(states[c][-1]),
        "final_value": sum(m["value"] for m in final),
        "final_downtime": sum(m["downtime"] for m in final),
    }


def _optimal_migration_recovery(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    while True:
        names = [f"M{i:02}" for i in range(10)]
        rng.shuffle(names)
        if names[:4] == sorted(names[:4]):
            continue
        zones = rng.sample(range(7), 4)
        modules = {}
        for i, name in enumerate(names):
            # A four-node spine makes the highest-value direct bundle deceptively cheap.
            modules[name] = {
                "value": 35 if i == 3 else rng.randint(7, 18),
                "downtime": 2 if i < 4 else rng.randint(2, 5),
                "zone": f"Z{zones[i] if i < 4 else rng.randrange(7)}",
                "requires": names[i-1:i] if 0 < i < 4 else (
                    [rng.choice(names[:i])] if i >= 7 and rng.random() < .55 else []),
                "blocks": [rng.choice(names[:i])] if i >= 4 and rng.random() < .6 else [],
            }
        budgets = [rng.randint(5, 7), rng.randint(5, 8), rng.randint(4, 7)]
        cap = rng.randint(1, 3)
        target = rng.choice(names[:2])
        answer = _migration_optimum(modules, budgets, cap, target)
        if answer and answer["wave3"] and any(m["blocks"] for m in modules.values()):
            return {
                "mig_modules": dict(sorted(modules.items())), "mig_budgets": budgets,
                "mig_cap": cap, "mig_incident": ["rollback_freeze", target], **answer,
            }


GENERATOR_REGISTRY: dict[str, Callable[[random.Random, dict[str, Any]], dict[str, Any]]] = {
    "ledger_matrix_v1": _ledger,
    "dag_params_v1": _dag,
    "schedule_state_v1": _schedule_state,
    "invoice_calc_v1": _invoice_calc,
    "tiered_invoice_v1": _tiered_invoice,
    "dependency_budget_v1": _dependency_budget,
    "migration_plan_v2": _optimal_migration_recovery,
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
