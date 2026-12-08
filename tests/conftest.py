from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import pytest_asyncio

# Support the pytest console entry point in this uninstalled source tree.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.events import EventBus
from core.paths import get_db_path
from core.storage import StorageManager


@pytest.fixture(autouse=True)
def _isolate_os_autostart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from core import autostart

    plist_path = tmp_path / "LaunchAgents" / f"{autostart.MACOS_LABEL}.plist"
    monkeypatch.setattr(autostart, "_default_launch_agent_path", lambda: plist_path)

    store: dict[str, str] = {}

    class _FakeKey:
        def __enter__(self) -> _FakeKey:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    class _FakeWinReg:
        HKEY_CURRENT_USER = 1
        KEY_QUERY_VALUE = 1
        KEY_SET_VALUE = 2
        REG_SZ = 1

        @staticmethod
        def OpenKey(root: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeKey:
            return _FakeKey()

        @staticmethod
        def CreateKeyEx(root: int, subkey: str, reserved: int = 0, access: int = 0) -> _FakeKey:
            return _FakeKey()

        @staticmethod
        def QueryValueEx(key: _FakeKey, name: str) -> tuple[str, int]:
            if name not in store:
                raise FileNotFoundError(name)
            return store[name], _FakeWinReg.REG_SZ

        @staticmethod
        def SetValueEx(key: _FakeKey, name: str, reserved: int, reg_type: int, value: str) -> None:
            store[name] = value

        @staticmethod
        def DeleteValue(key: _FakeKey, name: str) -> None:
            if name not in store:
                raise FileNotFoundError(name)
            del store[name]

    monkeypatch.setattr(autostart, "_load_winreg", lambda: _FakeWinReg)


@pytest.fixture
def tmp_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    path = tmp_path / "data"
    monkeypatch.setenv("SANITYCHECK_DATA_DIR", str(path))
    yield path


@pytest_asyncio.fixture
async def tmp_storage(tmp_data_dir: Path) -> StorageManager:
    storage = StorageManager(get_db_path())
    await storage.init_db()
    return storage


@pytest.fixture
def event_bus() -> EventBus:
    return EventBus()


_MOCK_CODEX = r'''
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

args = sys.argv[1:]
if args == ["--version"]:
    print("codex-cli mock-1.0")
    raise SystemExit
if "--help" in args:
    if args == ["--help"]:
        print("--ask-for-approval -a")
    else:
        print("--json --skip-git-repo-check --sandbox --cd --model --ignore-user-config --ignore-rules")
    raise SystemExit

mode = os.environ.get("SANITYCHECK_MOCK_CODEX_MODE", "pass_all")
root = Path.cwd().resolve()
assert root.name.startswith("sanitycheck_sbx_"), root
assert "--json" in args and args[-1] == "-" and "--skip-git-repo-check" in args
assert "--ask-for-approval" in args and args[args.index("--ask-for-approval") + 1] == "never"
assert "exec" in args
resume = "resume" in args
if resume:
    assert args[args.index("resume") + 1] == "mock-thread"
    assert "sandbox_mode='workspace-write'" in args
else:
    assert Path(args[args.index("--cd") + 1]).resolve() == root
    assert args[args.index("--sandbox") + 1] in {"read-only", "workspace-write"}

prompt = sys.stdin.buffer.read().decode("utf-8")
assert prompt and prompt not in args
child = None
if mode == "hang_timeout":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
audit = os.environ.get("SANITYCHECK_MOCK_CODEX_AUDIT")
if audit:
    with Path(audit).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"cwd": str(root), "pid": os.getpid(), "resume": resume,
                                 "prompt": prompt, "args": args,
                                 "child_pid": child.pid if child else None}, ensure_ascii=False) + "\n")

def event(kind, **payload):
    print(json.dumps({"type": kind, **payload}, ensure_ascii=False), flush=True)

def write(path, source):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

event("thread.started", thread_id="mock-thread")
if mode == "hang_timeout" or (mode == "hang_on_resume" and resume):
    time.sleep(30)

message = '{"status":"ready"}'
if "INITIAL=" in prompt and "TRANSACTIONS=" in prompt:
    variables = dict(line.split("=", 1) for line in prompt.splitlines()
                     if line.startswith(("INITIAL=", "TRANSACTIONS=")))
    balances = json.loads(variables["INITIAL"])
    fees = 0
    for source, target, requested, ceiling, bps, numerator, denominator in json.loads(variables["TRANSACTIONS"]):
        principal = min(requested, ceiling)
        fee = principal * bps // 10000
        cost = principal + fee
        if cost > balances[source]:
            continue
        balances[source] -= cost
        balances[target] += principal * numerator // denominator
        if principal >= 600:
            balances[source] += principal // 50
        elif principal >= 300:
            balances[source] += principal // 100
        fees += fee
    message = json.dumps({"balances": balances, "total_fees": fees})
elif "async_kit/singleflight.py" in prompt:
    write("async_kit/singleflight.py", """
import asyncio

class SingleFlight:
    def __init__(self):
        self._pending = {}

    async def run(self, key, factory):
        task = self._pending.get(key)
        if task is None or task.done():
            task = asyncio.create_task(factory())
            self._pending[key] = task
            def finished(done):
                if self._pending.get(key) is done:
                    self._pending.pop(key)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(finished)
        return await asyncio.shield(task)
""")
    write("async_kit/lock_order.py", """
async def transfer(balances, locks, source, target, amount):
    if source == target:
        return
    first, second = sorted((source, target))
    async with locks[first]:
        async with locks[second]:
            if balances[source] < amount:
                raise ValueError("insufficient balance")
            balances[source] -= amount
            balances[target] += amount
""")
elif "dag_engine.py" in prompt:
    write("dag_engine.py", """
from collections import deque

class CycleError(ValueError):
    pass

class ReactiveGraph:
    def __init__(self):
        self._values = {}
        self._sources = {}
        self._formulas = {}
        self._downstream = {}

    def add_input(self, name, value):
        if name in self._values:
            raise ValueError("duplicate node")
        self._values[name] = value
        self._downstream[name] = set()

    def add_formula(self, name, dependencies, formula):
        sources = list(dependencies)
        self.add_input(name, formula(*(self._values[source] for source in sources)))
        self._sources[name] = sources
        self._formulas[name] = formula
        for source in sources:
            self._downstream[source].add(name)

    def value(self, name):
        return self._values[name]

    def _descendants(self, source):
        seen = set()
        queue = [source]
        while queue:
            for child in self._downstream[queue.pop()]:
                if child not in seen:
                    seen.add(child)
                    queue.append(child)
        return seen

    def _recompute(self, nodes):
        indegree = {node: len(set(self._sources[node]) & nodes) for node in nodes}
        ready = deque(node for node, degree in indegree.items() if degree == 0)
        while ready:
            node = ready.popleft()
            self._values[node] = self._formulas[node](*(self._values[source] for source in self._sources[node]))
            for child in self._downstream[node] & nodes:
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)

    def update(self, name, value):
        if name in self._formulas or name not in self._values:
            raise ValueError("expected existing input")
        self._values[name] = value
        self._recompute(self._descendants(name))

    def add_edge(self, source, target):
        if source not in self._values or target not in self._sources:
            raise ValueError("invalid edge")
        if source in self._sources[target]:
            return
        nodes = self._descendants(target) | {target}
        if source in nodes:
            raise CycleError("edge creates a cycle")
        self._sources[target].append(source)
        self._downstream[source].add(target)
        self._recompute(nodes)
""")
elif "paykit 支付结算系统" in prompt:
    journal = Path("paykit/journal.py")
    source = journal.read_text(encoding="utf-8")
    write(journal, source.replace("self.wall() + self.ttl", "self.monotonic() + self.ttl"))
    settlement = Path("paykit/settlement.py")
    source = settlement.read_text(encoding="utf-8")
    source = source.replace("import Receipt", "import DuplicateKeyError, Receipt")
    source = source.replace("            return prior", """            if (prior.source, prior.target, prior.amount) != (source, target, amount):
                raise DuplicateKeyError("idempotency key already in use")
            return prior""")
    write(settlement, source)
    wallet = Path("paykit/wallet.py")
    source = wallet.read_text(encoding="utf-8")
    source = source.replace("        self.balances[source] = available - amount\n        self.credit(target, amount)", """        had_target = target in self.balances
        target_before = self.balances.get(target)
        self.balances[source] = available - amount
        try:
            self.credit(target, amount)
        except Exception:
            self.balances[source] = available
            if had_target:
                self.balances[target] = target_before
            else:
                self.balances.pop(target, None)
            raise""")
    write(wallet, source)
elif "超压查询第" in prompt:
    phase = int(prompt.split("超压查询第 ", 1)[1][0])
    path = Path("query_engine.py")
    assert resume == (phase > 1)
    if phase > 1:
        assert f"PHASE = {phase - 1}" in path.read_text(encoding="utf-8")
    source = r"""
import json
import operator
import re

PHASE = 0
TOKEN = re.compile(r'\s*(==|!=|[<>()\[\],]|"(?:\\.|[^"\\])*"|'
                   r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|[a-zA-Z_][a-zA-Z_0-9]*)')
NAME = re.compile(r'[a-zA-Z_][a-zA-Z_0-9]*')
COMPARISONS = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, ">": operator.gt}
PRECEDENCE = {"OR": 1, "AND": 2, "NOT": 3}

def _tokens(expr):
    position = 0
    text = expr.strip()
    result = []
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None:
            raise ValueError("unrecognized token")
        result.append(match[1])
        position = match.end()
    return result

def _reduce(nodes, operands, operators):
    op = operators.pop()
    right = operands.pop()
    left = None if op == "NOT" else operands.pop()
    operands.append(len(nodes))
    nodes.append((op, left, right))

def _compile(expr):
    tokens = _tokens(expr)
    operands, operators, nodes = [], [], []
    want_term = True
    i = 0
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if want_term:
            if token == "(" or (token == "NOT" and PHASE >= 2):
                operators.append(token)
                continue
            if not NAME.fullmatch(token) or i + 1 >= len(tokens):
                raise ValueError("missing predicate")
            field, op = token, tokens[i]
            i += 1
            if op == "IN" and PHASE >= 2:
                if tokens[i] != "[":
                    raise ValueError("expected list")
                end = i + 1
                while end < len(tokens) and tokens[end] != "]":
                    end += 1
                if end == len(tokens):
                    raise ValueError("unclosed list")
                target = json.loads(" ".join(tokens[i:end + 1]))
                i = end + 1
            elif op in COMPARISONS:
                target = json.loads(tokens[i])
                i += 1
            else:
                raise ValueError("invalid operator")
            operands.append(len(nodes))
            nodes.append(("predicate", field, (op, target)))
            want_term = False
        elif token == ")":
            while operators and operators[-1] != "(":
                _reduce(nodes, operands, operators)
            if not operators:
                raise ValueError("unbalanced group")
            operators.pop()
        elif token in ("AND", "OR"):
            while operators and operators[-1] != "(" and PRECEDENCE[operators[-1]] >= PRECEDENCE[token]:
                _reduce(nodes, operands, operators)
            operators.append(token)
            want_term = True
        else:
            raise ValueError("unexpected token")
    if want_term or "(" in operators:
        raise ValueError("incomplete expression")
    while operators:
        _reduce(nodes, operands, operators)
    return nodes, operands[0]

def _matches(record, nodes, root):
    pending = [(root, False)]
    values = []
    while pending:
        index, resume = pending.pop()
        op, left, right = nodes[index]
        if op == "predicate":
            compare, bound = right
            actual = record[left]
            values.append(actual in bound if compare == "IN" else COMPARISONS[compare](actual, bound))
        elif not resume:
            pending.append((index, True))
            pending.append((right if op == "NOT" else left, False))
        elif op == "NOT":
            values[-1] = not values[-1]
        elif (op == "AND" and values[-1]) or (op == "OR" and not values[-1]):
            values.pop()
            pending.append((right, False))
    return values[0]

def filter_records(records, expr):
    nodes, root = _compile(expr)
    return [record for record in records if _matches(record, nodes, root)]
"""
    if phase == 3:
        source += """
def aggregate(records, expr, group_by, op):
    if op not in {"count", "sum", "avg"}:
        raise ValueError("invalid aggregate")
    groups = {}
    for record in filter_records(records, expr):
        key = record[group_by]
        count, total = groups.get(key, (0, 0))
        groups[key] = (count + 1, total if op == "count" else total + record["amount"])
    if op == "count":
        return {key: count for key, (count, total) in groups.items()}
    if op == "sum":
        return {key: total for key, (count, total) in groups.items()}
    return {key: total / count for key, (count, total) in groups.items()}
"""
        message = '{"phase":3,"status":"verified"}'
    write(path, source.replace("PHASE = 0", f"PHASE = {phase}", 1))
elif "subtotal_cents" in prompt:
    message = '{"subtotal_cents":795,"discount_cents":60,"shipping_cents":0,"total_cents":735}'
elif "warehouses" in prompt:
    message = '{"warehouses":{"A":39,"B":11,"C":11},"sold":8,"in_stock":61}'
elif "merge_intervals" in prompt:
    write("solution.py", """
def merge_intervals(intervals):
    merged = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged
""")
elif "TTLLRUCache" in prompt:
    write("ttl_cache.py", """
from collections import deque

class TTLLRUCache:
    def __init__(self, capacity, ttl, clock):
        self.capacity, self.ttl, self.clock = capacity, ttl, clock
        self.entries = {}
        self.expirations = deque()
        self.root = [None, None]
        self.root[0] = self.root[1] = self.root

    @staticmethod
    def _unlink(node):
        left, right = node[:2]
        left[1], right[0] = right, left

    def _recent(self, node):
        last = self.root[0]
        node[0], node[1] = last, self.root
        last[1] = self.root[0] = node

    def _expire(self, now):
        while self.expirations and self.expirations[0][0] <= now:
            _, node = self.expirations.popleft()
            if self.entries.get(node[2]) is node:
                self._unlink(node)
                del self.entries[node[2]]

    def get(self, key):
        self._expire(self.clock())
        node = self.entries.get(key)
        if node is None:
            return None
        self._unlink(node)
        self._recent(node)
        return node[3]

    def put(self, key, value):
        now = self.clock()
        self._expire(now)
        if key in self.entries:
            self._unlink(self.entries.pop(key))
        if len(self.entries) == self.capacity:
            node = self.root[1]
            self._unlink(node)
            del self.entries[node[2]]
        node = [None, None, key, value]
        self.entries[key] = node
        self._recent(node)
        self.expirations.append((now + self.ttl, node))
""")
elif "Reservation" in prompt:
    write("pkg/cache.py", """
class Bucket:
    def __init__(self, data=None):
        self.data = dict(data) if data is not None else {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value):
        self.data[key] = value
""")
    write("pkg/service.py", """
from .cache import Bucket

class Availability:
    def __init__(self):
        self.cache = Bucket()

    def active(self, reservation, now):
        self.cache.set(reservation.key, reservation.expires_at)
        return now < self.cache.get(reservation.key)
""")
elif "check_pipeline.py" in prompt:
    write("processor.py", """
import json

def run(input_path, output_path):
    rows = json.loads(input_path.read_text(encoding="utf-8"))
    totals = {}
    for row in rows:
        sku, qty = row.get("sku"), row.get("qty")
        if row.get("enabled") is True and isinstance(sku, str) and sku and type(qty) is int and qty > 0:
            totals[sku] = totals.get(sku, 0) + qty
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps({"totals": dict(sorted(totals.items())), "units": sum(totals.values())}),
                           encoding="utf-8")
""")
    write("output/report.json", '{"totals":{"A":5,"Z":4},"units":9}')
elif "orderkit" in prompt:
    write("orderkit/domain/workflow.py", """
def advance(state, event):
    if state.stage in {"shipped", "cancelled"}:
        return
    if event == "paid":
        state.paid = True
    elif event == "stock":
        state.stock = True
    elif event == "pack" and state.paid and state.stock:
        state.stage = "packed"
    elif event == "ship" and state.stage == "packed":
        state.stage = "shipped"
    elif event == "cancel":
        state.stage = "cancelled"
""")
elif "normalize_label" in prompt:
    write("normalize.py", """
import unicodedata

def normalize_label(value):
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFC", unicodedata.normalize("NFC", value).casefold())
    value = "".join(ch for ch in value if ch.isspace() or unicodedata.category(ch) != "Cc")
    return " ".join(value.split()) or None
""")
elif "expression.py" in prompt:
    if resume:
        assert Path("expression.py").is_file()
        message = '{"status":"extended"}'
    source = """
def evaluate(expression):
    values, operators = [], []
    priority = {"+": 1, "-": 1, "*": 2}
    MODULO
    def apply():
        op = operators.pop()
        right, left = values.pop(), values.pop()
        if op == "+":
            values.append(left + right)
        elif op == "-":
            values.append(left - right)
        elif op == "*":
            values.append(left * right)
        else:
            if right == 0:
                raise ValueError("zero modulus")
            values.append(left % right)
    index, want_value = 0, True
    while index < len(expression):
        char = expression[index]
        if char.isspace():
            index += 1
            continue
        if want_value:
            if char == "(":
                operators.append(char)
                index += 1
            elif "0" <= char <= "9":
                end = index + 1
                while end < len(expression) and "0" <= expression[end] <= "9":
                    end += 1
                values.append(int(expression[index:end]))
                want_value, index = False, end
            else:
                raise ValueError("expected value")
        else:
            if char == ")":
                while operators and operators[-1] != "(":
                    apply()
                if not operators:
                    raise ValueError("unbalanced")
                operators.pop()
            elif char in priority:
                while operators and operators[-1] in priority and priority[operators[-1]] >= priority[char]:
                    apply()
                operators.append(char)
                want_value = True
            else:
                raise ValueError("expected operator")
            index += 1
    if want_value:
        raise ValueError("missing value")
    while operators:
        if operators[-1] == "(":
            raise ValueError("unbalanced")
        apply()
    return values[0]
"""
    write("expression.py", source.replace("MODULO", 'priority["%"] = 2' if resume else "pass"))
elif "square" in prompt:
    write("solution.py", "def square(n):\n    return n*n\n")

if mode == "ast_violation" and "merge_intervals" in prompt:
    path = Path("solution.py")
    write(path, "import collections, itertools\n" + path.read_text(encoding="utf-8"))
if mode == "bad_format":
    message = "```json\n" + message + "\n```"
if mode == "multi_turn_resume" and resume and "超压查询第" not in prompt:
    assert Path("expression.py").is_file()
if mode == "raw_stdout":
    print(message, flush=True)
else:
    event("item.completed", item={"type": "reasoning", "text": "mock"})
    event("item.completed", item={"type": "agent_message", "text": message})
event("turn.completed", usage={"input_tokens": 12, "cached_input_tokens": 4, "output_tokens": 6})
'''


@pytest.fixture
def mock_codex_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from core.platform import is_windows

    directory = tmp_path / "mock cli"
    directory.mkdir()
    script = directory / "codex.py"
    runner = directory / ("codex.cmd" if is_windows() else "codex")
    if is_windows():
        script.write_text(_MOCK_CODEX.lstrip(), encoding="utf-8")
        runner.write_text(f'@echo off\n"{sys.executable}" "%~dp0codex.py" %*\n', encoding="utf-8")
    else:
        # Keep a shebang path that works when sys.executable itself contains spaces.
        script.write_text(_MOCK_CODEX.lstrip(), encoding="utf-8")
        from shlex import quote

        runner.write_text(f'#!/bin/sh\nexec {quote(sys.executable)} {quote(str(script))} "$@"\n',
                          encoding="utf-8")
        runner.chmod(0o700)
    monkeypatch.setenv("SANITYCHECK_MOCK_CODEX_MODE", "pass_all")
    return runner
