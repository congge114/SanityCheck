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


def _eval_retroactive_stream(
    events: list[list[Any]], width: int, lateness: int, keys: list[str], checkpoint: int, *, cascade: bool = True,
) -> dict[str, Any]:
    watermark = -1
    stored: dict[str, tuple[int, str, int, str | None]] = {}
    seen: set[str] = set()
    dropped_late: list[str] = []
    retracted: set[str] = set()
    boundary_accepted = 0
    duplicates = 0
    checkpoint_sums: dict[str, int] | None = None

    def current_sums() -> dict[str, int]:
        out = {key: 0 for key in keys}
        if watermark < 0:
            return out
        low = watermark - width + 1
        for eid, (ts, key, amount, _) in stored.items():
            if eid not in retracted and low <= ts <= watermark:
                out[key] += amount
        return out

    for idx, event in enumerate(events, 1):
        if event[0] == "emit":
            _, eid, ts, key, amount, dep = event
            if eid in seen:
                duplicates += 1
            else:
                seen.add(eid)
                if watermark >= 0 and ts < watermark - lateness:
                    dropped_late.append(eid)
                else:
                    if watermark >= 0 and ts == watermark - lateness:
                        boundary_accepted += 1
                    watermark = max(watermark, ts)
                    stored[eid] = (ts, key, amount, dep)
                    if dep is not None and (dep in retracted or dep not in stored):
                        retracted.add(eid)
        else:
            _, target_id = event
            if target_id in stored and target_id not in retracted:
                queue = [target_id]
                retracted.add(target_id)
                if cascade:
                    while queue:
                        cur = queue.pop()
                        for eid, (_, _, _, dep) in stored.items():
                            if dep == cur and eid not in retracted:
                                retracted.add(eid)
                                queue.append(eid)
        if idx == checkpoint:
            checkpoint_sums = current_sums()

    return {
        "final_watermark": watermark,
        "checkpoint_sums": checkpoint_sums or current_sums(),
        "final_window_sums": current_sums(),
        "dropped_late": dropped_late,
        "retracted_ids": sorted(retracted),
        "_meta": (boundary_accepted, duplicates),
    }


def _retroactive_window(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    keys = ["K0", "K1", "K2"]
    while True:
        width = rng.choice((4, 5))
        lateness = rng.choice((2, 3))
        names = [f"E{i:02}" for i in range(1, 13)]
        rng.shuffle(names)
        k_chain = rng.choice(keys)
        k_other = [k for k in keys if k != k_chain]
        t0 = rng.randint(10, 14)
        e0, e1, e2, e3, e4, e5, e6, e7, e8, e9, e10, e11 = names
        wm1 = t0 + 2
        wm2 = wm1 + 2
        wm3 = wm2 + 1
        events: list[list[Any]] = [
            ["emit", e0, t0, k_chain, rng.randint(5, 12), None],
            ["emit", e1, t0 + 1, k_other[0], rng.randint(4, 11), None],
            ["emit", e2, wm1, k_chain, rng.randint(6, 14), e0],
            # Exact boundary accepted: ts == wm1 - lateness
            ["emit", e3, wm1 - lateness, k_other[1], rng.randint(3, 9), None],
            # Dropped late: ts == wm1 - lateness - 1
            ["emit", e4, wm1 - lateness - 1, k_chain, rng.randint(7, 15), None],
            # Depends on dropped e4 -> immediately retracted
            ["emit", e5, wm1, k_other[0], rng.randint(5, 10), e4],
            # Duplicate of e2 with higher amount (must be ignored)
            ["emit", e2, wm1 + 1, k_chain, 99, None],
            ["emit", e6, wm2, k_other[1], rng.randint(5, 13), e2],
            ["emit", e7, wm2 - 1, k_chain, rng.randint(6, 12), None],
            # Checkpoint right here (idx=9) before cascade retraction & late boundary
            ["emit", e8, wm2, k_other[0], rng.randint(4, 11), e6],
            ["retract", e0],
            ["retract", e0],  # duplicate retract (idempotent)
            ["emit", e9, wm3, k_chain, rng.randint(5, 12), None],
            ["emit", e10, wm3 - lateness, k_other[1], rng.randint(4, 10), e1],
            ["emit", e11, wm3 - lateness - 1, k_other[0], rng.randint(8, 16), None],
        ]
        checkpoint = 9
        full = _eval_retroactive_stream(events, width, lateness, keys, checkpoint, cascade=True)
        no_cascade = _eval_retroactive_stream(events, width, lateness, keys, checkpoint, cascade=False)
        boundary_accepted, duplicates = full["_meta"]
        if (
            boundary_accepted >= 2
            and duplicates == 1
            and len(full["dropped_late"]) >= 2
            and len(full["retracted_ids"]) >= 4
            and full["final_window_sums"] != no_cascade["final_window_sums"]
            and full["checkpoint_sums"] != full["final_window_sums"]
        ):
            return {
                "rw_width": width,
                "rw_lateness": lateness,
                "rw_keys": keys,
                "rw_checkpoint": checkpoint,
                "rw_events": events,
                "final_watermark": full["final_watermark"],
                "checkpoint_sums": full["checkpoint_sums"],
                "final_window_sums": full["final_window_sums"],
                "dropped_late": full["dropped_late"],
                "retracted_ids": full["retracted_ids"],
            }


def _bitemporal_index(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    suffix = rng.randint(10, 99)
    entities = [f"acct_{suffix}_{tag}" for tag in rng.sample(["a", "b", "c", "d"], 3)]
    return {"bt_seed": rng.randint(1000, 999999), "bt_entities": entities}


def _solve_reconfig(
    services: dict[str, dict[str, Any]],
    nodes: dict[str, dict[str, int]],
    link_cost: dict[str, dict[str, int]],
    anti_affinity: list[list[str]],
    requires_before: list[list[str]],
    *,
    enforce_anti: bool = True,
    enforce_req: bool = True,
    direct_only: bool = False,
) -> tuple[int, int, list[list[str]]] | None:
    import heapq

    svc_names = sorted(services)
    idx_of = {name: i for i, name in enumerate(svc_names)}
    node_names = sorted(nodes)
    init = tuple(services[name]["init"] for name in svc_names)
    target = tuple(services[name]["target"] for name in svc_names)
    aa_pairs = [(idx_of[a], idx_of[b]) for a, b in anti_affinity]
    req_map: dict[int, list[int]] = {i: [] for i in range(len(svc_names))}
    for a, b in requires_before:
        req_map[idx_of[a]].append(idx_of[b])

    def state_valid(state: tuple[str, ...]) -> bool:
        cpu = {n: 0 for n in node_names}
        mem = {n: 0 for n in node_names}
        for i, n in enumerate(state):
            spec = services[svc_names[i]]
            if n in spec["forbid"]:
                return False
            cpu[n] += spec["cpu"]
            mem[n] += spec["mem"]
            if cpu[n] > nodes[n]["cpu"] or mem[n] > nodes[n]["mem"]:
                return False
        if enforce_anti:
            for a, b in aa_pairs:
                if state[a] == state[b]:
                    return False
        return True

    if not state_valid(init) or not state_valid(target):
        return None

    best: dict[tuple[str, ...], tuple[int, int, tuple[tuple[str, str], ...]]] = {init: (0, 0, ())}
    heap: list[tuple[int, int, tuple[tuple[str, str], ...], tuple[str, ...]]] = [(0, 0, (), init)]
    while heap:
        cost, steps, path, state = heapq.heappop(heap)
        if best.get(state) != (cost, steps, path):
            continue
        if state == target:
            return cost, steps, [[s, d] for s, d in path]
        for i, svc in enumerate(svc_names):
            src = state[i]
            spec = services[svc]
            dests = (spec["target"],) if direct_only else node_names
            for dst in dests:
                if dst == src or dst in spec["forbid"]:
                    continue
                if enforce_req and dst == spec["target"]:
                    if any(state[dep] != target[dep] for dep in req_map[i]):
                        continue
                nxt = state[:i] + (dst,) + state[i + 1:]
                if not state_valid(nxt):
                    continue
                ncost = cost + spec["move_cost"] + link_cost[src][dst]
                npath = (*path, (svc, dst))
                cand = (ncost, steps + 1, npath)
                prev = best.get(nxt)
                if prev is None or cand < prev:
                    best[nxt] = cand
                    heapq.heappush(heap, (ncost, steps + 1, npath, nxt))
    return None


def _constrained_reconfig(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    node_names = ["N0", "N1", "N2"]
    while True:
        svc_names = [f"S{i}" for i in range(4)]
        rng.shuffle(svc_names)
        s0, s1, s2, s3 = svc_names
        order_n = list(node_names)
        rng.shuffle(order_n)
        na, nb, nc = order_n
        nodes = {n: {"cpu": 6, "mem": 6} for n in node_names}
        services = {
            s0: {"cpu": 4, "mem": 4, "move_cost": rng.randint(2, 5), "forbid": [], "init": na, "target": nb},
            s1: {"cpu": 4, "mem": 3, "move_cost": rng.randint(2, 5), "forbid": [], "init": nb, "target": na},
            s2: {"cpu": 2, "mem": 2, "move_cost": rng.randint(1, 4), "forbid": [], "init": nc, "target": nb},
            s3: {"cpu": 2, "mem": 2, "move_cost": rng.randint(1, 4), "forbid": [], "init": nb, "target": nc},
        }
        link_cost = {a: {b: 0 for b in node_names} for a in node_names}
        for i, a in enumerate(node_names):
            for b in node_names[i + 1:]:
                w = rng.randint(1, 4)
                link_cost[a][b] = link_cost[b][a] = w
        anti_affinity = [sorted([s0, s1]), sorted([s1, s2])]
        requires_before = [[s2, s0], [s3, s1]]
        opt = _solve_reconfig(services, nodes, link_cost, anti_affinity, requires_before)
        if opt is None:
            continue
        cost, steps, moves = opt
        moved_counts: dict[str, int] = {}
        for svc, _ in moves:
            moved_counts[svc] = moved_counts.get(svc, 0) + 1
        direct = _solve_reconfig(services, nodes, link_cost, anti_affinity, requires_before, direct_only=True)
        no_aa = _solve_reconfig(services, nodes, link_cost, anti_affinity, requires_before, enforce_anti=False)
        no_req = _solve_reconfig(services, nodes, link_cost, anti_affinity, requires_before, enforce_req=False)
        if (
            steps >= 5
            and max(moved_counts.values()) >= 2
            and direct is None
            and (no_aa is not None and (no_aa[0], no_aa[1]) < (cost, steps))
            and (no_req is not None and (no_req[0], no_req[1]) < (cost, steps))
        ):
            return {
                "rc_nodes": nodes,
                "rc_services": dict(sorted(services.items())),
                "rc_link_cost": link_cost,
                "rc_anti_affinity": sorted(anti_affinity),
                "rc_requires_before": sorted(requires_before),
                "total_cost": cost,
                "step_count": steps,
                "moves": moves,
            }


def _branch_merge_seed(rng: random.Random, params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("Unknown generator parameter")
    prefix = rng.choice(("cfg", "env", "flag", "kv"))
    keys = [f"{prefix}_{i}" for i in rng.sample(range(1, 9), 4)]
    return {"bm_seed": rng.randint(1000, 999999), "bm_keys": keys}


GENERATOR_REGISTRY: dict[str, Callable[[random.Random, dict[str, Any]], dict[str, Any]]] = {
    "ledger_matrix_v1": _ledger,
    "dag_params_v1": _dag,
    "schedule_state_v1": _schedule_state,
    "invoice_calc_v1": _invoice_calc,
    "tiered_invoice_v1": _tiered_invoice,
    "dependency_budget_v1": _dependency_budget,
    "migration_plan_v2": _optimal_migration_recovery,
    "retroactive_window_v1": _retroactive_window,
    "bitemporal_index_v1": _bitemporal_index,
    "constrained_reconfig_v1": _constrained_reconfig,
    "branch_merge_v1": _branch_merge_seed,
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
