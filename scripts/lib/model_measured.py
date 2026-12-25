"""The value of each validation, condition and measure of the engineering model, and the sources they read.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import json_schema  # noqa: E402
import problem_space  # noqa: E402
from model_base import (  # noqa: E402,F401
    _declared, _git, _obj, _read_json, _slug, CONTRACTS_DIR, ROOT, utc_today)
from model_changes import (  # noqa: E402,F401
    _change_id)

VALIDATIONS = 'config/validation/VAL-*.json'


def read_validations(root):
    """Validations (VAL), one file each; the state is derived later (derive_validations), never read from the file. A
    threshold_key (D-342) becomes the threshold: the key's registry value, so the number lives in one key."""
    return _thresholds(_declared(Path(root), VALIDATIONS, 'validation.v1.json', 'VAL',
                                 lambda body: [{'type': 'validates', 'target': target} for target in body['validates']]),
                       root)


VAL_OWN_FIELDS = ('measure', 'comparator', 'threshold', 'threshold_key', 'window')


def _thresholds(found, root):
    """The measured objects (VAL, NC) with each threshold_key resolved to its registry value (D-342); one with both
    or neither of threshold and threshold_key, or a key that is no number, is a problem of the object. A VAL that
    references a canonical NC (`nc`, D-354) must not duplicate measure, comparator, threshold or window."""
    for item in found:
        body = item.get('body')
        if body is None:
            continue
        try:
            if item['type'] == 'VAL' and 'nc' in body:
                duplicated = [field for field in VAL_OWN_FIELDS if field in body]
                if duplicated:
                    raise ValueError(f'references {body["nc"]} and must not duplicate {", ".join(duplicated)}')
                continue
            if 'measure' not in body or 'comparator' not in body:
                raise ValueError('carries measure and comparator when it does not reference an nc')
            if ('threshold' in body) == ('threshold_key' in body):
                raise ValueError('carries threshold or threshold_key, exactly one')
            if 'threshold_key' in body:
                body['threshold'] = registry_threshold(body['threshold_key'], root)
        except (KeyError, ValueError) as error:
            item.setdefault('problems', []).append(error.args[0])
            del item['body']
    return found


def registry_threshold(key, root):
    """The registry value of a validation's threshold_key: the root's registry, else the engine's. The registry file's
    value (its default), never the change store's: the gate reads no store, and a raise is a one-value change of the
    key's file. A key that is not a number is an error."""
    import config
    try:
        value = config.entry(key, root)['default']
    except config.ConfigError:
        try:
            value = config.entry(key)['default']
        except config.ConfigError:
            raise KeyError(f'its threshold_key {key} is not a registered parameter') from None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'its threshold_key {key} is not a number')
    return value


def _merges(root):
    """[(sha, date)] of main's first-parent merges in HEAD, newest first."""
    lines = _git(root, 'log', '--first-parent', '--merges', '--format=%H %ad', '--date=short', 'HEAD').splitlines()
    return [tuple(line.split(' ', 1)) for line in lines if ' ' in line]


def source_day(measure, root):
    """The day (YYYY-MM-DD) of the newest data in the recorded snapshot a measure with `max_age_days` reads: a run
    snapshot's newest run, or its reading when that is older; a spend's day. None with no snapshot, or for a measure
    computed where it is asked for."""
    if measure['kind'] == 'run-durations':
        import runs
        recorded = runs.read(root, measure['workflow'])
        if not recorded or not recorded['runs']:
            return None
        day_len = len('2026-01-01')
        newest = max((run['started'][:day_len] for run in recorded['runs']
                      if isinstance(run.get('started'), str) and len(run['started']) >= day_len), default='')
        return min(recorded['at'][:day_len], newest) if newest else recorded['at'][:day_len]
    if measure['kind'] in ('aws-spend', 'supplier-spend'):
        import spend
        recorded = spend.read(root) if measure['kind'] == 'aws-spend' else spend.read_supplier(root, measure['supplier'])
        return recorded['day'] if recorded else None
    return None


def aged(measure, root, today):
    """The day of a measure's recorded data when it is older than its `max_age_days`, else None."""
    from datetime import date
    day = source_day(measure, root) if 'max_age_days' in measure else None
    return day if day and (date.fromisoformat(today) - date.fromisoformat(day)).days > measure['max_age_days'] else None


def measured(body, found, root, today):
    """(value, enough) of one validation's measure; value None when there is no source or no data."""
    measure, window = body['measure'], body.get('window', {'kind': 'days', 'size': 1})
    if measure['kind'] in ('merges-per-day', 'useful-per-day'):
        from datetime import date, timedelta
        last = date.fromisoformat(today) - timedelta(days=1)
        days = {(last - timedelta(days=offset)).isoformat() for offset in range(window['size'])}
        merges = _merges(root)
        dates = [day for _, day in merges]
        counted = [(sha, day) for sha, day in merges if day in days]
        if measure['kind'] == 'useful-per-day' and counted:
            import trust_metrics
            ladder, _ = trust_metrics.load_ladder(root)
            newest = max(index for index, (_, day) in enumerate(merges) if day in days) + 1  # through the window's oldest
            useful = {merge['sha'] for merge in trust_metrics.useful_deliveries(
                root, ladder, trust_metrics.first_parent_merges(root, newest))}
            counted = [(sha, day) for sha, day in counted if sha in useful]
        return (len(counted) / window['size'], bool(dates) and min(dates) <= min(days))
    if measure['kind'] == 'trailer-rate':
        merges = _merges(root)[:window['size']]
        if not merges:
            return None, False
        marked = sum(1 for sha, _ in merges if re.search(rf'^{re.escape(measure["trailer"])}:',
                                                         _git(root, 'log', '--format=%B', f'{sha}^1..{sha}'), re.MULTILINE))
        return marked / len(merges), len(merges) >= window['size']
    if measure['kind'] == 'escape-rate':
        # the share of the window's merged changes an escape (INC, read_escapes) was introduced by: the objects, so a
        # change repaired by several fixes counts once and a fix counts against the change that let the defect through
        lines = _git(root, 'log', '--first-parent', '--merges', '--format=%H%x1f%s', 'HEAD').splitlines()
        changes = [_change_id(*line.split('\x1f', 1)) for line in lines if '\x1f' in line][:window['size']]
        if not changes:
            return None, False
        escaped = {link['target'] for item in found.values() if item['type'] == 'INC'
                   for link in item['links'] if link['type'] == 'introduced-by'}
        return sum(1 for change in changes if change in escaped) / len(changes), len(changes) >= window['size']
    if measure['kind'] == 'model-share':
        if measure['name'] == 'reflexion':
            return reflexion_share(found)['share'], True
        counted = requirements_measure(found)
        return (counted['with_verification'] / counted['active'] if counted['active'] else 0), True
    if measure['kind'] == 'incident-count':
        from datetime import date, timedelta
        start = (date.fromisoformat(today) - timedelta(days=window['size'])).isoformat()
        dates = [day for _, day in _merges(root)]
        count = len(incidents(root, measure['incident'], start, today))
        over = body.get('comparator') == 'lte' and 'threshold' in body and count > body['threshold']
        observable = _incident_source_observable(root, window['size'], today)
        return (count, over or (observable and bool(dates) and min(dates) <= start))
    if measure['kind'] == 'run-durations':
        import runs
        from datetime import date
        recorded = runs.read(root, measure['workflow'])
        if not recorded or not recorded['runs']:
            return None, False
        fresh = (date.fromisoformat(today) - date.fromisoformat(source_day(measure, root))).days <= measure['max_age_days']
        values = [run['seconds'] for run in recorded['runs']]
        return runs.percentile(values, measure['percentile']), fresh and len(values) >= measure['min_runs']
    if measure['kind'] == 'aws-spend':
        import spend
        from datetime import date
        recorded = spend.read(root)
        if not recorded:
            return None, False
        # the month to date: a reading of an earlier month or older than max_age_days is still measuring, except that a
        # reading of this month already over the ceiling stays over it until the month ends
        month = recorded['day'][:len('2026-01')] == today[:len('2026-01')]
        fresh = month and (date.fromisoformat(today) - date.fromisoformat(recorded['day'])).days <= measure['max_age_days']
        return recorded['usd'], fresh or (month and body['comparator'] == 'lte' and recorded['usd'] > body['threshold'])
    if measure['kind'] == 'supplier-spend':
        import spend
        from datetime import date
        recorded = spend.read_supplier(root, measure['supplier'])
        if not recorded:
            return None, False
        # a reading checked by hand (an invoice, D-342): it stays measuring once older than max_age_days
        return recorded['usd'], (date.fromisoformat(today) - date.fromisoformat(recorded['day'])).days <= measure['max_age_days']
    if measure['kind'] == 'all-met':
        states =[found.get(ident, {}).get('state', 'defined') for ident in measure['of']]
        missed = sum(1 for state in states if state == 'not-met')
        return (missed, True) if missed or all(state == 'met' for state in states) else (missed, False)
    if measure['kind'] == 'code-scan':
        return len(polling_left(root, measure['paths'], measure.get('exclude', []))), True
    if measure['kind'] == 'slo':  # D-348: one SLO of the registry, from its GitHub snapshot (slo_values)
        registry = _read_json(Path(root) / SLO_REGISTRY).get('properties', {}) if (Path(root) / SLO_REGISTRY).is_file() else {}
        value = slo_values(root, registry, today).get(measure['name'])
        return (value['value'], value['fresh']) if value else (None, False)
    return None, False


INCIDENTS_SNAPSHOT = 'config/validation/incidents.json'
INCIDENT_FIELD = re.compile(r'^(kind|time): (\S+)$', re.MULTILINE)


def _incidents_snapshot(root):
    path = Path(root) / INCIDENTS_SNAPSHOT
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get('incidents'), list) else None


def _incident_source_observable(root, window_days, today):
    """Whether `incident-count` has an observable source on this checkout: a fresh observed tracked snapshot
    (config/validation/incidents.json) or a local docs/operations/incidents folder that exists and is not gitignored.
    Reading zero files from an unobserved snapshot or a missing/gitignored folder never proves zero incidents (D-350)."""
    from datetime import date
    day_len = len('2026-01-01')
    snap = _incidents_snapshot(root)
    if snap and snap.get('observed', True) is True and isinstance(snap.get('at'), str) and len(snap['at']) >= day_len:
        if (date.fromisoformat(today) - date.fromisoformat(snap['at'][:day_len])).days <= window_days:
            return True
    folder = Path(root) / 'docs/operations/incidents'
    if not folder.is_dir():
        return False
    return subprocess.run(['git', 'check-ignore', '-q', 'docs/operations/incidents'], cwd=root,
                          capture_output=True).returncode != 0


def incidents(root, kind, start, end):
    """The incident records (config/validation/incidents.json and local docs/operations/incidents) of one kind opened
    on [start, end), deduplicated by id."""
    day_len = len('2026-01-01')
    found, seen = [], set()
    snap = _incidents_snapshot(root)
    if snap:
        for entry in snap['incidents']:
            if not isinstance(entry, dict):
                continue
            ident = entry.get('id')
            if ident and entry.get('kind') == kind and start <= str(entry.get('time', ''))[:day_len] < end:
                if ident not in seen:
                    seen.add(ident)
                    found.append(ident)
    for path in sorted((Path(root) / 'docs/operations/incidents').glob('I-*.md')):
        fields = dict(INCIDENT_FIELD.findall(path.read_text().split('\n---', 1)[0]))
        if fields.get('kind') == kind and start <= fields.get('time', '')[:day_len] < end and path.stem not in seen:
            seen.add(path.stem)
            found.append(path.stem)
    return found


SHELL_SLEEP = re.compile(r'(^|[;&|(\s])sleep\s')
SHELL_OPEN = re.compile(r'\b(do)\b')
SHELL_CLOSE = re.compile(r'\b(done)\b')


def _python_sleeps(text):
    """[(line, function)] of a sleep call inside a loop, from the module's syntax tree; the function is the innermost
    one that holds the call, '<module>' outside any."""
    import ast
    if 'sleep' not in text:  # MODEL-POLLING-ONE-PASS: no call named sleep can be in it, so no parse
        return []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    functions, lines = [], set()
    # MODEL-POLLING-ONE-PASS (gate-60s): one walk of the tree, each node once, a flag for "under a while/for"; walking
    # each loop's subtree again (nested loops) cost the model 5 s of its 10 s on this checkout's 476 files.
    stack = [(tree, False)]
    while stack:
        node, looped = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.append(node)
        elif looped and isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            if name == 'sleep':
                lines.add(node.lineno)
        looped = looped or isinstance(node, (ast.While, ast.For))
        stack.extend((child, looped) for child in ast.iter_child_nodes(node))

    def holder(line):
        inside = [node for node in functions if node.lineno <= line <= node.end_lineno]
        return min(inside, key=lambda node: node.end_lineno - node.lineno).name if inside else '<module>'
    return [(line, holder(line)) for line in sorted(lines)]


SHELL_FUNCTION = re.compile(r'^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)\s*\{?')


def _shell_sleeps(text):
    """[(line, function)] of a sleep inside a do ... done loop (a line count of the loop keywords, not a parser); the
    function is the last `name()` opened above it, '<script>' before any."""
    depth, found, current = 0, [], '<script>'
    for number, line in enumerate(text.splitlines(), 1):
        code = line.split('#', 1)[0]
        named = SHELL_FUNCTION.match(code)
        if named:
            current = named.group(1)
        depth += len(SHELL_OPEN.findall(code))
        if depth > 0 and SHELL_SLEEP.search(code):
            found.append((number, current))
        depth = max(0, depth - len(SHELL_CLOSE.findall(code)))
    return found


def polling_candidates(root, paths, exclude):
    """[(path, function, line)] of every sleep inside a loop in the code under `paths` (globs), less `exclude`: the
    candidates for polling a state on an interval (REQ-events-no-polling)."""
    root = Path(root)
    skipped = {path for pattern in exclude for path in root.glob(pattern)}
    found = set()
    for pattern in paths:
        for path in sorted(root.glob(pattern)):
            if path in skipped or not path.is_file() or '__pycache__' in path.parts:
                continue
            text = path.read_text(errors='replace')
            sleeps = _python_sleeps(text) if path.suffix == '.py' else _shell_sleeps(text) if (
                path.suffix == '.sh' or text.startswith('#!/usr/bin/env bash') or text.startswith('#!/bin/bash')) else []
            found |= {(path.relative_to(root).as_posix(), function, line) for line, function in sleeps}
    return sorted(found)


def polling_sites(root, paths, exclude):
    """['path:line'] of every candidate (polling_candidates)."""
    return [f'{path}:{line}' for path, _, line in polling_candidates(root, paths, exclude)]


POLLING_DECISIONS = 'config/validation/polling/POLL-*.json'
NOT_POLLING = ('backoff', 'dormant', 'test-infra', 'measurement')


def polling_decisions(root):
    """{'path::function': decision} of config/validation/polling/ (contracts/model/polling.v1.json)."""
    return {body['site']: body for body in (_read_json(path) for path in sorted(Path(root).glob(POLLING_DECISIONS)))}


def polling_left(root, paths, exclude):
    """The candidates that still count as polling: undecided, or decided external-wait (a real wait on a state)."""
    decided = polling_decisions(root)
    return [(path, function, line) for path, function, line in polling_candidates(root, paths, exclude)
            if decided.get(f'{path}::{function}', {}).get('class') not in NOT_POLLING]


def report_quantiles(root=ROOT):
    """Diagnostic report-only percentiles for run-durations validations (M4, D-337: report only, never accept)."""
    import config
    try:
        return config.get('medir.report_quantiles', root)
    except config.ConfigError:
        return config.get('medir.report_quantiles', ROOT)


def run_distribution(root, body, quantiles=None):
    """Diagnostic distribution (p50/p95/p100 and outlier count outside threshold) for a run-durations validation.
    Acceptance stays at body['measure']['percentile'] (p100, D-337)."""
    import runs
    measure = body.get('measure') or {}
    if measure.get('kind') != 'run-durations':
        return None
    recorded = runs.read(root, measure['workflow'])
    if not recorded or not recorded.get('runs'):
        return None
    values = [run['seconds'] for run in recorded['runs']]
    points = report_quantiles(root) if quantiles is None else quantiles
    threshold, comparator = body.get('threshold'), body.get('comparator', 'lte')
    outliers = 0
    if threshold is not None:
        outliers = sum(1 for value in values if (value < threshold if comparator == 'gte' else value > threshold))
    return {
        'workflow': measure['workflow'],
        'runs': len(values),
        'quantiles': {f'p{point}': runs.percentile(values, point) for point in points},
        'accepted_percentile': measure['percentile'],
        'accepted_value': runs.percentile(values, measure['percentile']),
        'comparator': comparator,
        'threshold': threshold,
        'outliers': outliers,
    }


def _measure_spec(item, found):
    body = item.get('body') or {}
    if item['type'] == 'VAL' and 'nc' in body:
        return (found.get(body['nc']) or {}).get('body') or {}
    return body


def derive_validations(found, root, today=None):
    """Sets each validation's state from its measure: met or not-met when the window holds data, measuring while it
    is short, defined while no source is wired. A VAL referencing a canonical NC (`nc`, D-354) derives its state,
    reading and diagnostic distribution from that NC."""
    today = today or utc_today()
    vals = [item for item in found.values() if item['type'] in ('VAL', 'NC') and 'body' in item]  # NC: D-348

    def order(item):
        kind = (_measure_spec(item, found).get('measure') or {}).get('kind')
        return (kind == 'all-met', kind == 'model-share', item['type'] == 'VAL' and 'nc' in item['body'])

    # direct measures -> VALs referencing direct NCs -> model-share -> VALs referencing model-share NCs -> all-met
    for item in sorted(vals, key=order):
        if item['type'] == 'VAL' and 'nc' in item['body']:
            nc = found.get(item['body']['nc'])
            if nc and nc['type'] == 'NC' and 'body' in nc:
                item['state'] = nc['state']
                item['measured'] = nc.get('measured')
                if nc['body']['measure']['kind'] == 'run-durations':
                    dist = run_distribution(root, nc['body'])
                    if dist is not None:
                        item['distribution'] = dist
            else:
                item['state'] = 'defined'
                item['measured'] = None
            continue
        value, enough = measured(item['body'], found, root, today)
        if value is None:
            item['state'] = 'defined'
        elif not enough:
            item['state'] = 'measuring'
        else:
            passes = value >= item['body']['threshold'] if item['body']['comparator'] == 'gte' else value <= item['body']['threshold']
            item['state'] = 'met' if passes else 'not-met'
        item['measured'] = value
        if item['type'] == 'VAL' and item['body']['measure']['kind'] == 'run-durations':
            dist = run_distribution(root, item['body'])
            if dist is not None:
                item['distribution'] = dist


def implemented(item, into, found):
    """Whether a merged (or deployed) change implements the requirement."""
    return any(kind == 'implements' and found.get(source, {}).get('state') in ('merged', 'deployed')
               for kind, source in into.get(item['id'], []))


def requirement_tested(item, into, found):
    """Whether the requirement is verified: a test that exists verifies it, or, for a requirement whose verification is
    a validation, a validation of its own is met. The one rule the chain, the coverage and the derived state use."""
    sources = into.get(item['id'], [])
    if any(kind == 'verifies' and found.get(source, {}).get('type') == 'TEST' and
           found[source].get('fingerprint') is not None for kind, source in sources):
        return True
    return item.get('body', {}).get('verification') == 'validation' and any(
        kind == 'validates' and found.get(source, {}).get('type') == 'VAL' and found[source]['state'] == 'met'
        for kind, source in sources)


def requirement_states(found):
    """{requirement id: derived state}: implemented when a merged change implements it, verified when it is also
    verified (requirement_tested; the verdicts on main join with the verification phase), else its declared state."""
    into = incoming(found)
    states = {}
    for item in found.values():
        if item['type'] != 'REQ' or item['state'] in ('superseded', 'obsolete'):
            continue
        done = implemented(item, into, found)
        states[item['id']] = ('verified' if done and requirement_tested(item, into, found) else
                              'implemented' if done else item['state'])
    return states


def requirements_measure(found):
    """The requirements system's own measure: active requirements by type, implemented, verified, with an
    architecture element, with a test, and with passing verification on HEAD (a passing VERD for a test-verified
    requirement, or a met VAL for a validation-verified requirement)."""
    into = incoming(found)
    states = requirement_states(found)
    active = [found[id] for id in states]
    by_type = {}
    for item in active:
        kind = item.get('body', {}).get('type', '?')
        by_type[kind] = by_type.get(kind, 0) + 1
    def has(item, link, kind):
        return any(name == link and found.get(source, {}).get('type') == kind for name, source in into.get(item['id'], []))
    def has_pass_verdict(test_id):
        return any(name == 'evidences' and found.get(source, {}).get('type') == 'VERD'
                   and found[source].get('state') == 'pass' for name, source in into.get(test_id, []))
    def verified_in_head(item):
        if item.get('body', {}).get('verification') == 'validation':
            return any(name == 'validates' and found.get(source, {}).get('type') == 'VAL'
                       and found[source].get('state') == 'met' for name, source in into.get(item['id'], []))
        return any(name == 'verifies' and found.get(source, {}).get('type') == 'TEST'
                   and found[source].get('fingerprint') is not None and has_pass_verdict(source)
                   for name, source in into.get(item['id'], []))
    return {
        'active': len(active), 'by_type': dict(sorted(by_type.items())),
        'implemented': sum(1 for state in states.values() if state in ('implemented', 'verified')),
        'verified': sum(1 for state in states.values() if state == 'verified'),
        'with_element': sum(1 for item in active if has(item, 'satisfies', 'ARC')),
        'with_test': sum(1 for item in active if has(item, 'verifies', 'TEST')),
        'with_verification': sum(1 for item in active if verified_in_head(item)),
    }


def reflexion(found):
    """The reflexion model (Murphy, Notkin, Sullivan 1995) of the architecture: the dependencies the elements declare
    (depends-on between ARC) against those extracted from the units (a unit of A depends on a unit of B, A and B the
    elements they realize). {convergences, divergences, absences}: declared and present, present and not declared,
    declared and not present, each a sorted list of (from, to). Only components are its nodes: a capability (CAP-NNN)
    a unit also realizes is what the unit does, not a layer, so it declares no dependency and takes none from its
    units (they already count through the component the same unit realizes)."""
    components = {id for id, item in found.items() if item['type'] == 'ARC' and item.get('body', {}).get('kind') == 'component'}
    realized = {id: [link['target'] for link in item['links'] if link['type'] == 'realizes' and link['target'] in components]
                for id, item in found.items() if item['type'] == 'UNIT'}
    extracted = set()
    for id, item in found.items():
        if item['type'] != 'UNIT':
            continue
        for link in item['links']:
            if link['type'] == 'depends-on' and link['target'] in realized:
                extracted |= {(start, end) for start in realized[id] for end in realized[link['target']] if start != end}
    declared = {(id, link['target']) for id, item in found.items() if item['type'] == 'ARC'
                for link in item['links'] if link['type'] == 'depends-on'}
    return {'convergences': sorted(extracted & declared), 'divergences': sorted(extracted - declared),
            'absences': sorted(declared - extracted)}


def reflexion_share(found):
    model_reflexion = reflexion(found)
    counts = {name: len(pairs) for name, pairs in model_reflexion.items()}
    total = sum(counts.values())
    return {**counts, 'share': counts['convergences'] / total if total else 0}


# The four results slo.evaluate folds from the forge event log, as (registry entry, bound); their limits are the entries.
SLO_MEASURES = (('slo.gate_tier1_p95_s', 'max'), ('slo.train_queue_time_p95_s', 'max'),
                ('slo.merged_prs_per_hour_min', 'min'), ('slo.gate_failure_rate_max_percent', 'max'))
SLO_REGISTRY = 'config/registry/slo.json'
SLO_CONSUMER = 'docs/process/EVENTS.md'  # slo.breached, the event a breach emits, asks a PR there
BASE_KINDS = ('incident-count', 'code-scan')  # a count of one attribute (15939 base measure); the rest derive one
SLO_SOURCE = 'config/validation/slo.json'  # runs.SLO_FILE: GitHub's merges, merge queue waits and tower/gate runs


def slo_values(root, registry, today=None):
    """{SLO entry: its slo.py result plus `fresh`} folded from the SLOs' GitHub snapshot (runs.SLO_FILE, renewed by
    `scripts/model measure` when a day old), the limits from the root's registry over the engine's; {} with no snapshot.
    A value is fresh while the snapshot is at most runs.SLO_MAX_AGE_DAYS old and the SLO has enough samples."""
    import runs
    import slo
    from datetime import date
    recorded = runs.read_slo(root)
    if not recorded:
        return {}
    conf = slo.settings({name: entry['default'] for name, entry in registry.items() if 'default' in entry})
    age = (date.fromisoformat(today or utc_today()) - date.fromisoformat(recorded['at'][:len('2026-01-01')])).days
    return {item['slo']: {**item, 'fresh': age <= runs.SLO_MAX_AGE_DAYS and item['state'] != 'no_data'}
            for item in slo.evaluate_series(runs.slo_series(recorded), conf)}


def _measure_id(val_id, measure):
    qualifier = next((measure[key] for key in ('name', 'workflow', 'incident', 'trailer') if measure.get(key)),
                     val_id.removeprefix('VAL-'))
    return f'MEAS-{measure["kind"]}-{_slug(qualifier)}'


def _measure(id, state, source, body):
    item = _obj(id, 'MEAS', state, source, json.dumps(body, sort_keys=True))
    item['body'] = body
    return item


def read_measures(root):
    """Measures (MEAS, the Measurement system) with their ISO/IEC/IEEE 15939 metadata, read from what already defines
    them: the four SLOs of the registry (config/registry/slo.json, folded by scripts/lib/slo.py), the measure of every
    validation (config/validation/, computed by measured()) and the cheaper-path measure (D-327, the retrospective
    samples). Each body says its information need, its consumer, whether it is base or derived, its function and its
    decision criterion. A validation measure with no function wired (kind `unwired`) is proposed. An SLO is folded from
    its GitHub snapshot (slo_values) and fresh while that has its value; a validation's freshness is set by
    derive_measures."""
    root = Path(root)
    found = []
    registry = _read_json(root / SLO_REGISTRY).get('properties', {}) if (root / SLO_REGISTRY).is_file() else {}
    values = slo_values(root, registry)
    for name, bound in SLO_MEASURES:
        entry = registry.get(name)
        if entry is None:
            continue
        if entry.get('deprecated'):
            found.append(_measure(f'MEAS-{_slug(name.removeprefix("slo."))}', 'retired', SLO_REGISTRY, {
                'need': entry.get('description', ''),
                'consumer': SLO_CONSUMER if SLO_CONSUMER in entry.get('x-readers', []) else '',
                'scale': 'derived', 'function': 'scripts/lib/slo.py evaluate_series', 'unit': entry.get('x-unit', ''),
                'criterion': f'{bound} {entry.get("default")}', 'source': SLO_SOURCE, 'unread': False, 'fresh': True,
                'deprecated': True}))
            continue
        value = values.get(name)
        found.append(_measure(f'MEAS-{_slug(name.removeprefix("slo."))}', 'active', SLO_REGISTRY, {
            'need': entry.get('description', ''), 'consumer': SLO_CONSUMER if SLO_CONSUMER in entry.get('x-readers', []) else '',
            'scale': 'derived', 'function': 'scripts/lib/slo.py evaluate_series', 'unit': entry.get('x-unit', ''),
            'criterion': f'{bound} {entry.get("default")}', 'source': SLO_SOURCE, 'unread': value is None,
            **({'value': value['value'], 'state': value['state'], 'breached': value['state'] == 'breached',
                'samples': value['samples']} if value else {}),
            'fresh': bool(value) and value['fresh']}))
    seen = set()
    for path in sorted(root.glob(VALIDATIONS)) + sorted(root.glob(problem_space.FOLDER + '/NC-*.json')):  # NC: D-348
        body = _read_json(path)
        if not isinstance(body, dict) or not isinstance(body.get('measure'), dict) or 'kind' not in body['measure']:
            continue  # read_validations says what is wrong with the file
        measure = body['measure']
        id = _measure_id(body['id'], measure)
        if id in seen:
            continue
        seen.add(id)
        wired = measure['kind'] != 'unwired'
        found.append(_measure(id, 'active' if wired else 'proposed', path.relative_to(root).as_posix(), {
            'need': body.get('statement', ''), 'consumer': body.get('owner', ''),
            'scale': 'base' if measure['kind'] in BASE_KINDS else 'derived',
            'function': f'scripts/lib/model.py measured ({measure["kind"]})' if wired else '',
            'criterion': f'{body.get("comparator", "")} {body.get("threshold", "")}'.strip(), 'validation': body['id'],
            'fresh': False}))
    cheaper = cheaper_path_measure(root)
    found.append(_measure('MEAS-cheaper-path', 'active', RETRO_SAMPLES, {
        'need': 'D-327: was there a clearly cheaper path that solved it?', 'consumer': 'the retrospective (administration)',
        'scale': 'derived', 'function': 'scripts/lib/model.py cheaper_path_measure', 'unit': 'share of sampled PRs',
        'criterion': f'lt {cheaper["target"]}', 'fresh': cheaper['prs'] > 0, 'met': cheaper['met'],
        'reviewed': cheaper['reviewed']}))
    return found


def derive_measures(found, root, today=None):
    """After the validations are derived: each validation or NC is measured by its measure, which is fresh while it
    holds a value (any state but defined) whose recorded source is not older than the measure's max_age_days (aged; an
    old one says its day in `stale_since`). A VAL referencing a canonical NC (`nc`, D-354) shares that NC's measure."""
    for item in found.values():
        validation = (item.get('body') or {}).get('validation') if item['type'] == 'MEAS' else None
        if validation in found:
            old = aged((found[validation].get('body') or {}).get('measure') or {}, root, today or utc_today())
            item['body']['fresh'] = found[validation]['state'] != 'defined' and old is None
            if old:
                item['body']['stale_since'] = old
            found[validation]['links'].append({'type': 'measured-by', 'target': item['id']})
            for other in found.values():
                if other['type'] == 'VAL' and (other.get('body') or {}).get('nc') == validation:
                    other['links'].append({'type': 'measured-by', 'target': item['id']})


def incoming(found):
    """{target id: [(link type, source id)]}."""
    into = {}
    for id, item in found.items():
        for link in item['links']:
            into.setdefault(link['target'], []).append((link['type'], id))
    return into


# D-331: these validations are measured after the program's stop criterion; while one is measuring (never while it
# is not met) a requirement whose only open link is that validation counts as verified end to end.
MEASURED_AFTER = ('VAL-ladder-1', 'VAL-escape-under-1', 'VAL-intention-ladder-1')


def snapshot_lag(root):
    """{snapshot name: first-parent merges on main strictly newer than snapshot['at']} for the GitHub validation
    snapshots present under `root` (M3: exposes snapshot lag even offline)."""
    import runs
    snaps = {'slo': runs.read_slo(root), 'verdicts': runs.read_verdicts(root),
             **{name: runs.read(root, name) for name in sorted(runs.CHECKS)}}
    return {name: runs.merges_since(root, snap['at']) for name, snap in sorted(snaps.items())
            if isinstance(snap, dict) and snap.get('at')}


RETRO_SAMPLES = 'docs/programs/*/retro-sample-*.json'
CHEAPER_TARGET = 0.10  # D-327: under 10 %, reviewed after three retrospectives


def cheaper_path_measure(root=ROOT):
    """The measurement system's D-327 measure (management group, D-330): over the PRs the retrospectives sample
    (docs/programs/<program>/retro-sample-<n>.json, contracts/model/retro-sample.v1.json), the share whose answer to
    "was there a clearly cheaper path that solved it?" is yes; share None when there is no sample yet. A sample that
    breaks its contract or names a reviewer equal to author_session is a problem, counted as a model error and left
    out of the share; samples without an independent `reviewer` are counted in `unreviewed` (M5)."""
    root = Path(root)
    schema = _read_json(root / CONTRACTS_DIR / 'retro-sample.v1.json')
    samples, problems = [], []
    for path in sorted(root.glob(RETRO_SAMPLES)):
        body = _read_json(path)
        broken = list(json_schema.validate(schema, body))
        if isinstance(body, dict) and body.get('id') != path.stem:
            broken.append(f'its id must equal the file name {path.stem}')
        if isinstance(body, dict):
            reviewer = (body.get('reviewer') or '').strip()
            author = (body.get('author_session') or '').strip()
            if reviewer and author and reviewer.casefold() == author.casefold():
                broken.append('reviewer must be independent of author_session')
        if broken:
            problems += [f'{path.relative_to(root).as_posix()}: {problem}' for problem in broken]
            continue
        samples.append(body)
    prs = [pr for body in samples for pr in body['prs']]
    cheaper = sum(1 for pr in prs if pr['cheaper'])
    unreviewed = sum(1 for body in samples if not (body.get('reviewer') or '').strip())
    share = cheaper / len(prs) if prs else None
    return {'samples': len(samples), 'prs': len(prs), 'cheaper': cheaper, 'share': share, 'target': CHEAPER_TARGET,
            'met': None if share is None else share < CHEAPER_TARGET,
            'unreviewed': unreviewed, 'reviewed': None if not samples else unreviewed == 0, 'problems': problems}
