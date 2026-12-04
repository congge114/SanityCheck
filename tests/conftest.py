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
if "subtotal_cents" in prompt:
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
if mode == "multi_turn_resume" and resume:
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
