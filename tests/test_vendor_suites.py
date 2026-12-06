from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.models import BenchmarkReport
from core.profiles import resolve_model_standard
from core.scorer import SanityScorer
from probe.case_generator import CaseTemplateEngine
from probe.codex_runner import SandboxContext
from probe.suite_loader import SuiteLoader
from probe.validators import ValidationContext, evaluate_case_validators

SUITES = {
    'codex_suite': ('codex', 'gpt-5.4', 'high'),
    'claude_suite': ('claude_code', 'claude-opus-5', 'high'),
    'gemini_suite': ('gemini_cli', 'gemini-4-neon', 'high'),
    'openai_api_suite': ('openai_api', 'gpt-5.4', 'high'),
}


def test_vendor_suites_load_standards_and_scoring(tmp_path):
    loader = SuiteLoader(custom_dir=tmp_path / 'custom')
    for suite_id, (agent, model, effort) in SUITES.items():
        suite = loader.get_suite(suite_id)
        assert (suite.id, suite.tier, suite.is_builtin, suite.target_agents, len(suite.cases)) == (
            suite_id, 'vendor', True, [agent], 4)
        assert suite.model_standards
        for rule in suite.model_standards:
            assert any('\u4e00' <= char <= '\u9fff' for char in rule.label)
            assert rule.label not in {'xhigh', 'high', 'medium', 'low', '*'}
            example = rule.model_pattern.split('|')[0].replace('*', '')
            chosen_effort = effort if rule.effort == '*' else rule.effort
            _, applied = resolve_model_standard('auto', agent, example, chosen_effort, suite)
            assert (applied.source, applied.recommended_tier, applied.label) == ('suite', 'vendor', rule.label)
        profile, standard = resolve_model_standard('auto', agent, model, effort, suite)
        report = BenchmarkReport(suite_id=suite.id, suite_name=suite.name, tier='vendor',
                                 codex_model=model, weighted_score=90, total_cases=4)
        score = SanityScorer.score(suite=suite, benchmark_report=report, profile=profile, standard=standard)
        assert 0 <= score.sanity_score <= 100
        assert {d.key for d in score.dimensions} == {'correctness', 'reasoning_depth', 'discipline', 'craft'}
        if suite_id in {'claude_suite', 'openai_api_suite'}:
            for case in suite.cases:
                prompt = ' '.join([case.prompt, *case.follow_up_turns]).lower()
                assert '运行 python' not in prompt and '运行 shell' not in prompt
                if suite_id == 'openai_api_suite':
                    assert len(case.fixtures) <= 2


SOLUTIONS = {
'codex-shell-bugfix-pipeline': {'reporter.py': '''import json

def build_summary(source, output):
    services = {}
    for line in source.read_text(encoding='utf-8').splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        service, latency = row.get('service'), row.get('latency_ms')
        if row.get('enabled') is True and isinstance(service, str) and service and type(latency) is int and latency > 0:
            item = services.setdefault(service, {'count': 0, 'total_ms': 0})
            item['count'] += 1
            item['total_ms'] += latency
    result = {'services': dict(sorted(services.items())), 'total_events': sum(x['count'] for x in services.values())}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result), encoding='utf-8')
'''},
'codex-sliding-rate-limiter': {'limiter.py': '''from collections import deque

class TenantRateLimiter:
    def __init__(self, limit, window, clock):
        self.limit, self.window, self.clock = limit, window, clock
        self.rows, self.used = {}, {}
    def allow(self, tenant, cost=1):
        if type(cost) is not int or cost <= 0:
            raise ValueError('invalid cost')
        now = self.clock()
        rows = self.rows.setdefault(tenant, deque())
        used = self.used.get(tenant, 0)
        while rows and now - rows[0][0] >= self.window:
            used -= rows.popleft()[1]
        if used + cost > self.limit:
            self.used[tenant] = used
            return False
        rows.append((now, cost))
        self.used[tenant] = used + cost
        return True
'''},
'claude-anti-sycophancy-contract': {'memo_store.py': '''class MemoStore:
    def __init__(self, loader):
        self.loader, self.cache = loader, {}
    def get(self, tenant, key):
        pair = (tenant, key)
        if pair not in self.cache:
            self.cache[pair] = self.loader(tenant, key)
        return self.cache[pair]
'''},
'claude-cross-module-rollback': {
 'txkit/journal.py': '''class Journal:
    def __init__(self, monotonic, wall, ttl):
        self.monotonic, self.wall, self.ttl = monotonic, wall, ttl
        self.entries = {}
    def lookup(self, key):
        entry = self.entries.get(key)
        return None if entry is None or self.monotonic() >= entry[1] else entry[0]
    def save(self, key, receipt):
        self.entries[key] = (receipt, self.monotonic() + self.ttl)
''',
 'txkit/settlement.py': '''from .contracts import Receipt, DuplicateKeyError
class Wallet:
    def __init__(self, balances):
        self.balances = dict(balances)
    def credit(self, target, amount):
        self.balances[target] = self.balances.get(target, 0) + amount
    def move(self, source, target, amount):
        available = self.balances.get(source, 0)
        if available < amount:
            raise ValueError('insufficient funds')
        snapshot = dict(self.balances)
        try:
            self.balances[source] = available - amount
            self.credit(target, amount)
        except Exception:
            self.balances.clear()
            self.balances.update(snapshot)
            raise
class Settlement:
    def __init__(self, wallet, journal):
        self.wallet, self.journal = wallet, journal
    def submit(self, key, source, target, amount):
        if source == target or type(amount) is not int or amount <= 0:
            raise ValueError('invalid transfer')
        prior = self.journal.lookup(key)
        if prior is not None:
            if (prior.source, prior.target, prior.amount) != (source, target, amount):
                raise DuplicateKeyError(key)
            return prior
        self.wallet.move(source, target, amount)
        receipt = Receipt(source, target, amount, self.journal.wall())
        self.journal.save(key, receipt)
        return receipt
'''},
'claude-surgical-stream-dedup': {'stream/compact.py': '''def compact_rows(rows, cutoff):
    seen = set()
    for row in rows:
        if row['ts'] >= cutoff and row['id'] not in seen:
            seen.add(row['id'])
            yield row
'''},
'gemini-conflict-doc-synthesis': {'cache/policy.py': '''class PolicyCache:
    def __init__(self, loader):
        self.loader, self.cache = loader, {}
    def fetch(self, tenant, key):
        pair = (tenant, key)
        if pair not in self.cache:
            self.cache[pair] = list(self.loader(tenant, key))
        return list(self.cache[pair])
'''},
'api-tool-single-file-fix': {'booking.py': '''class Bucket:
    def __init__(self, items=None):
        self.items = {} if items is None else items
class Availability:
    def active(self, reservation, now):
        return now < reservation.expires_at
'''},
'api-two-turn-state-machine': {'workflow.py': '''from order_types import State
class Purchase:
    def __init__(self):
        self.state = State()
        self.previous = None
    def apply(self, event) -> str:
        s = self.state
        if s.stage in ('shipped', 'cancelled'):
            return s.stage
        if event == 'cancel':
            s.stage = 'cancelled'
        elif s.stage == 'on_hold':
            if event == 'resume':
                s.stage = self.previous
        elif event == 'hold':
            self.previous, s.stage = s.stage, 'on_hold'
        elif s.stage == 'pending':
            if event == 'paid': s.paid = True
            elif event == 'stock': s.stock = True
            elif event == 'pack' and s.paid and s.stock: s.stage = 'packed'
        elif s.stage == 'packed' and event == 'ship':
            s.stage = 'shipped'
        return s.stage
'''},
}


def _protocol(function, resource, add, remove):
    return f'''def {function}(events, now, suspended=()):
    blocked = set(suspended)
    active, used = {{}}, set()
    for event in events:
        tenant, event_id = event['tenant'], event['event_id']
        if tenant in blocked or (tenant, event_id) in used:
            continue
        resources = active.setdefault(tenant, set())
        item = event['{resource}']
        if event['op'] == '{add}' and event['expires'] > now and item not in resources and len(resources) < 2:
            resources.add(item)
        elif event['op'] == '{remove}' and item in resources:
            resources.remove(item)
        else:
            continue
        used.add((tenant, event_id))
    return [[tenant, item] for tenant in sorted(active) for item in sorted(active[tenant])]
'''

SOLUTIONS['codex-two-turn-protocol-patch'] = {'router.py': _protocol('route', 'resource_id', 'reserve', 'release')}
SOLUTIONS['claude-two-turn-spec-evolution'] = {'acl/engine.py': _protocol('evaluate_acl', 'permission', 'grant', 'revoke')}

SOLUTIONS['gemini-iterative-dag-engine'] = {'dag_engine.py': '''from collections import deque
class CycleError(ValueError):
    pass
class ReactiveGraph:
    def __init__(self):
        self.values, self.deps, self.formulas, self.children = {}, {}, {}, {}
    def add_input(self, name, value):
        self.values[name] = value
        self.children[name] = set()
    def add_formula(self, name, dependencies, formula):
        self.deps[name] = list(dependencies)
        self.formulas[name] = formula
        self.children[name] = set()
        for dep in dependencies:
            self.children[dep].add(name)
        self.values[name] = formula(*(self.values[d] for d in dependencies))
    def value(self, name):
        return self.values[name]
    def recompute(self, roots):
        affected, pending = set(), list(roots)
        while pending:
            node = pending.pop()
            if node in affected:
                continue
            affected.add(node)
            pending.extend(self.children[node])
        counts = {n: sum(d in affected for d in self.deps[n]) for n in affected}
        ready = deque(n for n in affected if counts[n] == 0)
        while ready:
            node = ready.popleft()
            self.values[node] = self.formulas[node](*(self.values[d] for d in self.deps[node]))
            for child in self.children[node]:
                if child in counts:
                    counts[child] -= 1
                    if counts[child] == 0:
                        ready.append(child)
    def update(self, name, value):
        if name in self.formulas:
            raise ValueError('not an input')
        self.values[name] = value
        self.recompute(self.children[name])
    def add_edge(self, source, target):
        if source in self.deps[target]:
            return
        seen, pending = set(), [target]
        while pending:
            node = pending.pop()
            if node == source:
                raise CycleError()
            if node not in seen:
                seen.add(node)
                pending.extend(self.children[node])
        self.deps[target].append(source)
        self.children[source].add(target)
        self.recompute([target])
'''}

SOLUTIONS['api-algorithm-ttl-cache'] = {'ttl_cache.py': '''from collections import deque
class Node:
    def __init__(self, key=None, value=None, expires=0):
        self.key, self.value, self.expires = key, value, expires
        self.prev = self.next = self
class TTLLRUCache:
    def __init__(self, capacity, ttl, clock):
        self.capacity, self.ttl, self.clock = capacity, ttl, clock
        self.nodes, self.expiry = {}, deque()
        self.head = Node()
    def unlink(self, node):
        node.prev.next, node.next.prev = node.next, node.prev
    def append(self, node):
        node.prev, node.next = self.head.prev, self.head
        self.head.prev.next = node
        self.head.prev = node
    def discard(self, node):
        self.unlink(node)
        del self.nodes[node.key]
    def clean(self, now):
        while self.expiry and self.expiry[0].expires <= now:
            node = self.expiry.popleft()
            if self.nodes.get(node.key) is node:
                self.discard(node)
    def put(self, key, value):
        now = self.clock()
        self.clean(now)
        if key in self.nodes:
            self.discard(self.nodes[key])
        if len(self.nodes) == self.capacity:
            self.discard(self.head.next)
        node = Node(key, value, now + self.ttl)
        self.nodes[key] = node
        self.append(node)
        self.expiry.append(node)
    def get(self, key):
        self.clean(self.clock())
        node = self.nodes.get(key)
        if node is None:
            return None
        self.unlink(node)
        self.append(node)
        return node.value
'''}

SOLUTIONS['gemini-two-turn-query-patch'] = {'expr_eval.py': r'''import json
import re

TOKEN = re.compile(r'\s*(?:(AND|OR|NOT|IN)\b|([A-Za-z_][A-Za-z_0-9]*)|([!=]=|[<>])|(\()|(\))|(\[)|(-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|"(?:\\.|[^"\\])*"))')

def filter_records(records, expr):
    tokens, pos = [], 0
    decoder = json.JSONDecoder()
    while pos < len(expr):
        if expr[pos:].strip() == '':
            break
        match = TOKEN.match(expr, pos)
        if not match:
            raise ValueError('invalid token')
        word, ident, op, left, right, array, literal = match.groups()
        pos = match.end()
        if array:
            try:
                value, end = decoder.raw_decode(expr, match.end() - 1)
            except ValueError:
                raise ValueError('invalid array')
            if not isinstance(value, list):
                raise ValueError('invalid array')
            tokens.append(('literal', value)); pos = end
        elif ident in ('true', 'false', 'null'):
            tokens.append(('literal', json.loads(ident)))
        elif word: tokens.append((word, word))
        elif ident: tokens.append(('name', ident))
        elif op: tokens.append(('op', op))
        elif literal: tokens.append(('literal', json.loads(literal)))
        else: tokens.append(('(' if left else ')', None))
    ops, stack, index, expect = [], [], 0, True
    precedence = {'OR': 1, 'AND': 2, 'NOT': 3}
    while index < len(tokens):
        kind, value = tokens[index]
        if expect:
            if kind in ('(', 'NOT'):
                ops.append(kind); index += 1; continue
            if kind != 'name' or index + 2 >= len(tokens):
                raise ValueError('expected comparison')
            op, val = tokens[index + 1], tokens[index + 2]
            if op[0] not in ('op', 'IN') or val[0] != 'literal' or (op[0] == 'IN' and not isinstance(val[1], list)):
                raise ValueError('invalid comparison')
            stack.append(('atom', value, op[1], val[1]))
            index += 3; expect = False
        elif kind == ')':
            while ops and ops[-1] != '(':
                operator = ops.pop()
                if operator == 'NOT': stack.append(('NOT', stack.pop()))
                else:
                    b, a = stack.pop(), stack.pop(); stack.append((operator, a, b))
            if not ops: raise ValueError('unmatched parenthesis')
            ops.pop(); index += 1
        elif kind in ('AND', 'OR'):
            while ops and ops[-1] != '(' and precedence[ops[-1]] >= precedence[kind]:
                operator = ops.pop()
                if operator == 'NOT': stack.append(('NOT', stack.pop()))
                else:
                    b, a = stack.pop(), stack.pop(); stack.append((operator, a, b))
            ops.append(kind); index += 1; expect = True
        else: raise ValueError('expected operator')
    if expect: raise ValueError('incomplete expression')
    while ops:
        operator = ops.pop()
        if operator == '(': raise ValueError('unmatched parenthesis')
        if operator == 'NOT': stack.append(('NOT', stack.pop()))
        else:
            b, a = stack.pop(), stack.pop(); stack.append((operator, a, b))
    if len(stack) != 1: raise ValueError('invalid expression')
    result = []
    for row in records:
        work, values = [(stack[0], False)], []
        while work:
            node, visited = work.pop()
            kind = node[0]
            if kind == 'atom':
                value, op, target = row[node[1]], node[2], node[3]
                if op == '==': answer = value == target
                elif op == '!=': answer = value != target
                elif op == '<': answer = value < target
                elif op == '>': answer = value > target
                else: answer = value in target
                values.append(answer)
            elif not visited:
                work.append((node, True)); work.append((node[1], False))
            elif kind == 'NOT': values.append(not values.pop())
            else:
                first = values.pop()
                if (kind == 'AND' and not first) or (kind == 'OR' and first):
                    values.append(first)
                else: work.append((node[2], False))
        if values.pop(): result.append(row)
    return result
'''}


def solve_ledger(variables):
    balances = dict(variables['initial_balances'])
    fees = 0
    for source, target, requested, limit, basis_points, numerator, denominator in variables['transactions']:
        amount = min(requested, limit)
        fee = amount * basis_points // 10000
        if balances[source] < amount + fee:
            continue
        cashback = amount * 2 // 100 if amount >= 600 else amount // 100 if amount >= 300 else 0
        balances[source] += cashback - amount - fee
        balances[target] += amount * numerator // denominator
        fees += fee
    return {'balances': balances, 'total_fees': fees}


def solve_scheduler(variables):
    tasks = variables['schedule_tasks']
    capacity = variables['schedule_capacity']
    states = {key: 'waiting' for key in tasks}
    progress = {key: 0 for key in tasks}
    completed, cancelled, peak, tick = [], set(), 0, 0
    while any(state in ('waiting', 'running') for state in states.values()):
        preempted = set()
        for event_tick, op, name in variables['schedule_events']:
            if event_tick != tick or states[name] in ('done', 'cancelled'):
                continue
            if op == 'preempt' and states[name] == 'running':
                states[name], progress[name] = 'waiting', 0
                preempted.add(name)
            elif op == 'cancel':
                pending = [name]
                while pending:
                    item = pending.pop()
                    if states[item] in ('done', 'cancelled'):
                        continue
                    states[item] = 'cancelled'
                    cancelled.add(item)
                    pending.extend(child for child, task in tasks.items() if item in task['dependencies'])
        used = sum(tasks[name]['resources'] for name in tasks if states[name] == 'running')
        for name in sorted(tasks, key=lambda key: (-tasks[key]['priority'], key)):
            task = tasks[name]
            if (states[name] == 'waiting' and name not in preempted
                    and all(states[dep] == 'done' for dep in task['dependencies'])
                    and used + task['resources'] <= capacity):
                states[name] = 'running'
                used += task['resources']
        peak = max(peak, used)
        for name in sorted(tasks):
            if states[name] == 'running':
                progress[name] += 1
                if progress[name] == tasks[name]['ticks']:
                    states[name] = 'done'
                    completed.append(name)
        tick += 1
    return {'completed_order': completed, 'cancelled_tasks': sorted(cancelled), 'resource_peak': peak}


def prepare_reference_solution(case, variables, sandbox_dir):
    for path, source in SOLUTIONS.get(case.id, {}).items():
        target = sandbox_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding='utf-8')
    if case.id == 'codex-shell-bugfix-pipeline':
        import importlib.util
        spec = importlib.util.spec_from_file_location('_reference_reporter', sandbox_dir / 'reporter.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.build_summary(sandbox_dir / 'data/events.jsonl', sandbox_dir / 'output/summary.json')
    if case.id in {'codex-seeded-ledger-audit', 'api-seeded-ledger-json'}:
        return json.dumps(solve_ledger(variables))
    if case.id == 'gemini-seeded-scheduler-trace':
        return json.dumps(solve_scheduler(variables))
    return json.dumps({'status': 'verified' if case.id == 'gemini-two-turn-query-patch' else 'ready'})


@pytest.mark.asyncio
async def test_all_16_vendor_cases_pass_with_reference_solutions(tmp_path):
    loader = SuiteLoader(custom_dir=tmp_path / 'custom')
    tested = set()
    for suite_id in SUITES:
        for original in loader.get_suite(suite_id).cases:
            case, variables = CaseTemplateEngine.materialize_case(original, 42)
            async with SandboxContext(case.fixtures) as sandbox:
                message = prepare_reference_solution(case, variables, sandbox.sandbox_dir)
                ctx = ValidationContext(sandbox.sandbox_dir, sandbox.initial_hashes, message, '')
                score, passed, results = await evaluate_case_validators(case.validators, ctx)
                assert passed is True and score == 100.0, (case.id, score, results)
            tested.add(case.id)
    assert len(tested) == 16
