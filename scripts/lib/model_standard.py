"""The standard in the engineering model: its rules, proposals, versions and exemptions, and the targets at the whole.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import json_schema  # noqa: E402
from model_base import (  # noqa: E402,F401
    _declared, _git, _obj, _read_json, _slug, CONTRACTS_DIR, MAIN_JUDGED, MODEL_DIR, ROOT,
    utc_today)
from model_decisions import (  # noqa: E402,F401
    _covers, independently_approved)

RULES = 'config/standard/rules/*.json'
GATE_STAGES = 'scripts/lib/gate-stages.json'
VERIFIER = 'scripts/lib/verify_commit.py'  # tower/gate: its SKIPPED names the stages the live gate does not run (D-326)


def check_file(rule):
    """The file a rule's check lives in, or None for a gate stage."""
    kind, ref = rule['check']['kind'], rule['check']['ref']
    if kind == 'function':
        return ref.split(':', 1)[0]
    if kind in ('test', 'judgment'):
        return ref.split('#', 1)[0]
    return None


def read_rules(root):
    """The rules of the standard (STD). Each is validated against contracts/model/rule.v1.json; its basis becomes
    justified-by links, and every test whose covers names the file of an executable check (a function or a test, never a
    judgment's document) verifies it (derived, never written)."""
    from gate_areas import glob_match
    root = Path(root)
    schema = _read_json(root / CONTRACTS_DIR / 'rule.v1.json')
    manifests = _covers(root)
    found = []
    for path in sorted(root.glob(RULES)):
        text = path.read_text()
        rule = _read_json(path)
        problems = [f'{problem}' for problem in json_schema.validate(schema, rule)]
        if isinstance(rule, dict) and rule.get('id') != path.stem:
            problems.append(f'its id must equal the file name {path.stem}')
        if problems:
            found.append({**_obj(f'STD:{path.stem}', 'STD', 'draft', path.relative_to(root).as_posix(), text),
                          'problems': problems})
            continue
        links = [{'type': 'justified-by', 'target': number} for number in rule.get('basis', [])]
        item = _obj(rule['id'], 'STD', rule['state'], path.relative_to(root).as_posix(), text, links)
        item['rule'] = rule
        found.append(item)
        target = check_file(rule) if rule['check']['kind'] in ('function', 'test') else None
        for script, patterns in manifests if target else []:
            if any(glob_match(target, pattern) for pattern in patterns):
                found.append({'id': f'TEST:{script}', 'type': 'TEST', 'state': 'active', 'source': script, 'claimed': True,
                              'fingerprint': None, 'links': [{'type': 'verifies', 'target': rule['id']}]})
    return found


def discovered_stops(root):
    """Every `<file>:<function>` that refuses, as scripts/rule finds them (rules.stop_patterns)."""
    import config
    import rule_registry
    return rule_registry.discovered(Path(root), config.get('rules.stop_patterns'))


def gate_stages(root):
    path = Path(root) / GATE_STAGES
    return sorted(_read_json(path).get('stages', {})) if path.is_file() else []


def skipped_stages(root):
    """The gate stages tower/gate skips: the literal SKIPPED of scripts/lib/verify_commit.py, read without importing it
    (D-326). No verifier, no skipped stage."""
    import ast
    path = Path(root) / VERIFIER
    if not path.is_file():
        return []
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'SKIPPED'
                                                for target in node.targets):
            return sorted(ast.literal_eval(node.value))
    return []


def skipped_stage_errors(found, root, skipped=None):
    """D-326: a rule marked blocking is one whose check tower/gate or the pre-push check runs, so a blocking gate-stage
    rule whose stage verify_commit skips is an error (the catalog would declare a control that does not operate): the
    rule is dormant, or the stage comes back."""
    skipped = skipped_stages(root) if skipped is None else skipped
    return [f'{item["id"]}: blocking, but tower/gate skips its stage {item["rule"]["check"]["ref"]} '
            f'({VERIFIER} SKIPPED): mark it dormant with dormant_by, or run the stage (D-326)'
            for item in sorted(found.values(), key=lambda item: item['id'])
            if item['type'] == 'STD' and 'rule' in item and item['state'] == 'blocking'
            and item['rule']['check']['kind'] == 'gate-stage' and item['rule']['check']['ref'] in skipped]


def rule_findings(found, root, stops=None, stages=None):
    """Warnings of the standard: a refusal or a gate stage with no rule, a rule whose check does not exist, a rule with
    no basis (a dormant rule needs none, D-326), a rule in warning with no deadline, a dormant rule that names no
    decision that stopped its tooling (dormant_by) and a dormant_by on a rule that is not dormant."""
    root = Path(root)
    rules = [item for item in found.values() if item['type'] == 'STD' and 'rule' in item]
    refs = {(item['rule']['check']['kind'], item['rule']['check']['ref']) for item in rules}
    stops = discovered_stops(root) if stops is None else stops
    stages = gate_stages(root) if stages is None else stages
    warnings = [f'{stop}: a refusal with no rule of the standard' for stop in stops if ('function', stop) not in refs]
    warnings += [f'gate stage {stage}: a stage with no rule of the standard' for stage in stages
                 if ('gate-stage', stage) not in refs]
    for item in rules:
        rule = item['rule']
        kind, ref = rule['check']['kind'], rule['check']['ref']
        target = check_file(rule)
        if kind == 'gate-stage' and ref not in stages:
            warnings.append(f'{item["id"]}: gate stage {ref} does not exist')
        elif target and not (root / target).is_file():
            warnings.append(f'{item["id"]}: its check {ref} does not exist')
        elif kind == 'function' and not re.search(rf'^\s*def {re.escape(ref.split(":", 1)[1])}\(',
                                                  (root / target).read_text(), re.MULTILINE):
            warnings.append(f'{item["id"]}: function {ref} does not exist')
        if not rule.get('basis') and rule['state'] != 'dormant':
            warnings.append(f'{item["id"]}: no decision justifies it (basis)')
        if rule['state'] == 'dormant' and not rule.get('dormant_by'):
            warnings.append(f'{item["id"]}: dormant with no decision that stopped its tooling (dormant_by)')
        if rule.get('dormant_by') and rule['state'] != 'dormant':
            warnings.append(f'{item["id"]}: dormant_by {rule["dormant_by"]} on a rule in {rule["state"]}')
        if rule['state'] == 'warning' and not rule.get('deadline'):
            warnings.append(f'{item["id"]}: in warning with no deadline')
        if rule['state'] in ('blocking', 'warning') and kind == 'judgment':
            warnings.append(f'{item["id"]}: {rule["state"]} rule has no executable check (judgment)')
        if rule['state'] in ('blocking', 'warning') and SEED_MARKER in (rule.get('note') or ''):
            warnings.append(f'{item["id"]}: {rule["state"]} rule still carries an unreviewed seed note')
    return warnings


PRINCIPLES = 'docs/process/principles/D-069.md'
PRINCIPLE = re.compile(r'^### ([0-9]+)\. (.+)$', re.MULTILINE)
METHOD = 'docs/padrao/METODO.md'
VERSION_BASIS = {'v8': 'D-115'}  # the decision that made each version of the Padrão (docs/padrao/README.md)
SEED_MARKER = 'Seeded by scripts/model seed-rules'
SEED_NOTE = f'{SEED_MARKER} (PADRAO-DEV F1b); its statement, basis and types are to be reviewed.'


def _docstring(path, function):
    """A function's whole docstring, or ''."""
    import ast
    try:
        tree = ast.parse(Path(path).read_text())
    except (OSError, SyntaxError):
        return ''
    return next((ast.get_docstring(node) or '' for node in ast.walk(tree)
                 if isinstance(node, ast.FunctionDef) and node.name == function), '')


def _docline(path, function):
    """The first sentence of a function's docstring, or ''."""
    import ast
    try:
        tree = ast.parse(Path(path).read_text())
    except (OSError, SyntaxError):
        return ''
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            doc = (ast.get_docstring(node) or '').strip().split('\n\n', 1)[0].replace('\n', ' ')
            return doc.split('. ', 1)[0].rstrip('.') + '.' if doc else ''
    return ''


def seeds(root, stops=None, stages=None):
    """{rule id: rule} for every refusal, gate stage, D-069 principle and the method, the catalog's first content."""
    root = Path(root)
    stops = discovered_stops(root) if stops is None else stops
    stages = gate_stages(root) if stages is None else stages
    base = {'owner': 'administration', 'applies_to': ['CHG'], 'note': SEED_NOTE}
    found = {}
    for stop in stops:
        path, function = stop.split(':', 1)
        doc = _docline(root / path, function)
        found[f'STD-{_slug(Path(path).stem)}-{_slug(function)}'] = {
            **base, 'statement': doc or f'A change passes the refusing check {function} of {path}.',
            'state': 'blocking', 'check': {'kind': 'function', 'ref': stop},
            'basis': sorted(set(re.findall(r'\bD-[0-9]+\b', _docstring(root / path, function))),
                            key=lambda number: int(number[len('D-'):]))}
    for stage in stages:
        found[f'STD-gate-{_slug(stage)}'] = {
            **base, 'statement': f'A change passes the gate stage "{stage}" on its exact head before it merges.',
            'state': 'blocking', 'check': {'kind': 'gate-stage', 'ref': stage}, 'basis': ['D-314']}
    text = (root / PRINCIPLES).read_text() if (root / PRINCIPLES).is_file() else ''
    for number, title in PRINCIPLE.findall(text.split('\n## Shared contract', 1)[0]):
        found[f'STD-d069-{number}-{_slug(title)}'] = {
            **base, 'statement': f'{title.rstrip(".")} (D-069 principle {number}).', 'state': 'draft',
            'check': {'kind': 'judgment', 'ref': f'{PRINCIPLES}#{number}'}, 'basis': ['D-069']}
    import config
    current = config.get('coordinator.padrao_version')
    listing = root / 'docs' / 'padrao' / current / 'padrao.json'
    for rule in (_read_json(listing).get('rules', []) if listing.is_file() else []):
        found[f'STD-padrao-{rule["id"]}'] = {
            **base, 'applies_to': ['WORK'], 'state': 'draft', 'basis': [VERSION_BASIS.get(current, '')] if VERSION_BASIS.get(current) else [],
            'statement': f'The agent follows the Padrão {current} rule {rule["id"]} ({listing.parent.relative_to(root).as_posix()}/{rule["file"]}).',
            'check': {'kind': 'judgment', 'ref': f'{listing.parent.relative_to(root).as_posix()}/{rule["file"]}'}}
    if (root / METHOD).is_file():
        found['STD-metodo'] = {**base, 'applies_to': ['WORK'], 'state': 'draft', 'basis': [],
                               'statement': 'Work follows the management method: program and project by PDCA, process and '
                                            'operation by SDCA, one retrospective at every level.',
                               'check': {'kind': 'judgment', 'ref': METHOD}}
    return {id: {'id': id, **{key: rule[key] for key in ('statement', 'state', 'owner', 'applies_to', 'check', 'basis',
                                                         'note')}}
            for id, rule in found.items()}


def seed_rules(root=ROOT, stops=None, stages=None):
    """Writes the seed of every rule that has no file yet; never rewrites one. Returns the paths written."""
    written = []
    for id, rule in sorted(seeds(root, stops, stages).items()):
        path = Path(root) / RULES.replace('*', id)
        if path.exists():
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(rule, indent=2, ensure_ascii=False) + '\n')
        written.append(path.relative_to(root).as_posix())
    return written


CHALLENGES = 'docs/process/rule-challenges/RC-*.md'
CHALLENGE_STATE = {'open': 'open', 'escalated': 'open', 'changed': 'applied', 'lifted': 'applied', 'upheld': 'rejected'}  # rule_challenges.STATUSES
FIELD = re.compile(r'^- ([A-Za-z]+): (.*)$', re.MULTILINE)
PROPOSALS = 'config/standard/proposals/*.json'
VERSION_FOLDERS = 'docs/padrao/v*/padrao.json'
VERSIONS = 'config/standard/versions/*.json'
TAILORING = 'config/standard/tailoring/*.json'


def read_proposals(root):
    """Proposals to change the standard (PROP): the rule challenges where they are, and the proposal files."""
    root = Path(root)
    found = []
    for path in sorted(root.glob(CHALLENGES)):
        text = path.read_text()
        fields = {key.lower(): value.strip() for key, value in FIELD.findall(text)}
        state = CHALLENGE_STATE.get(fields.get('status', '').lower(), fields.get('status', '').lower())
        decided = fields.get('d', 'none')
        links = [{'type': 'decided-by', 'target': decided}] if re.fullmatch(r'D-[0-9]+', decided) else []
        item = _obj(f'PROP-{path.stem}', 'PROP', state, path.relative_to(root).as_posix(), text, links)
        item['body'] = {'state': state, **({'decided_by': decided} if links else {})}
        found.append(item)
    found += _declared(root, PROPOSALS, 'proposal.v1.json', 'PROP', lambda body: [
        *({'type': 'changes', 'target': target} for target in body['changes']),
        *([{'type': 'decided-by', 'target': body['decided_by']}] if body.get('decided_by') else [])])
    return found


def read_versions(root):
    """Versions of the standard (VER): every docs/padrao/v<N>/ folder (the one coordinator.padrao_version names is
    effective, the older ones superseded, a newer one a draft) and the version files. The effective or draft
    version of a folder contains the rules its padrao.json lists; a version file with `contains: catalog` contains
    every rule of the catalog that is not replaced."""
    import config
    root = Path(root)
    current = config.get('coordinator.padrao_version')
    number = lambda name: int(name.lstrip('v') or 0)
    rules = {item['id']: item for item in read_rules(root) if item['type'] == 'STD' and 'rule' in item}
    found = []
    for path in sorted(root.glob(VERSION_FOLDERS), key=lambda found_path: number(found_path.parent.name)):
        name = path.parent.name
        state = 'effective' if name == current else 'superseded' if number(name) < number(current) else 'draft'
        listed = [rule['id'] for rule in _read_json(path).get('rules', [])]
        links = [{'type': 'contains', 'target': f'STD-padrao-{id}'} for id in listed] if state != 'superseded' else []
        found.append(_obj(f'VER-{name}', 'VER', state, path.relative_to(root).as_posix(), path.read_text(), links))
    def contained(body):
        links = [{'type': 'contains', 'target': id} for id, item in sorted(rules.items()) if item['state'] != 'replaced']
        return links + ([{'type': 'supersedes', 'target': body['supersedes']}] if body.get('supersedes') else [])
    return found + _declared(root, VERSIONS, 'version.v1.json', 'VER', contained)


def read_tailoring(root):
    return _declared(root, TAILORING, 'tailoring.v1.json', 'TAIL', lambda body: [
        {'type': 'exempts', 'target': body['exempts']}, {'type': 'authorized-by', 'target': body['authorized_by']}])


def active_tailoring(found, today):
    """Active, in-date TAIL exemptions split into (approved, unapproved) by independently_approved(authorized_by) (D-360)."""
    approved, unapproved = [], []
    for item in sorted(found.values(), key=lambda entry: entry['id']):
        body = item.get('body', {})
        if item['type'] != 'TAIL' or item['state'] != 'active' or body.get('valid_until', '') < today:
            continue
        (approved if independently_approved(found.get(body.get('authorized_by'))) else unapproved).append(item)
    return approved, unapproved


def lapsed_tailoring(found, today):
    """The TAIL exemptions still marked active whose validity passed and whose decision was independently approved: what
    D-365 treats as a finding of main. One never approved, self-approved or revoked is not here: it exempts nothing."""
    return [item for item in sorted(found.values(), key=lambda entry: entry['id'])
            if item['type'] == 'TAIL' and item['state'] == 'active' and item['body'].get('valid_until', '') < today
            and independently_approved(found.get(item['body'].get('authorized_by')))]


def lapse_line(item):
    body = item['body']
    return (f'{item["id"]}: the exemption of {body["scope"]} from {body["exempts"]} ({body["authorized_by"]}) expired on '
            f'{body["valid_until"]}')


def lapse_findings(found, root, today=None, judged=None):
    """(errors, warnings) of the exemptions that expired (D-365). On main (judged MAIN_JUDGED) each is an error: the
    full-suite goes red and raises the alert. Against a base (a pull request, the merge queue) one is an error only when
    the change touches its record or what it exempts; otherwise, and with nothing judged, a warning that names it."""
    today = today or utc_today()
    lapsed = lapsed_tailoring(found, today)
    if judged == MAIN_JUDGED:
        return [f'{lapse_line(item)}; meet the target, or renew it with an independent approval (D-360)' for item in lapsed], []
    if not lapsed:
        return [], []
    slacks = []
    target_errors(found, root, today, slacks)
    changed = set(_git(root, 'diff', '--name-only', f'{judged}...HEAD').split()) if judged else set()
    if judged and not _git(root, 'merge-base', judged, 'HEAD').strip():  # a base it cannot read excuses nothing
        return [f'{lapse_line(item)}, and the base {judged} cannot be read' for item in lapsed], []
    errors, warnings = [], []
    for item in lapsed:
        own = {item['source'], *(source for id, source, _ in slacks if id == item['id'])}
        if changed & own:
            errors.append(f'{lapse_line(item)}, and this change touches {", ".join(sorted(changed & own))}')
        else:
            warnings.append(f'{lapse_line(item)}; main reports it (D-365), this change does not touch it')
    return errors, warnings


def management_findings(found, today):
    """Warnings of the standard's management: an open proposal with no deadline or past it, a decided or applied
    proposal with no decision, an active exemption past its validity or without independent approval (D-360); an error
    for more than one effective version."""
    warnings, errors = [], []
    for item in found.values():
        body = item.get('body', {})
        if item['type'] == 'PROP' and item['state'] in ('open', 'warning'):
            if not body.get('deadline'):
                warnings.append(f'{item["id"]}: an open proposal with no deadline')
            elif body['deadline'] < today:
                warnings.append(f'{item["id"]}: past its deadline {body["deadline"]}')
        if item['type'] == 'PROP' and item['state'] in ('decided', 'applied') and not body.get('decided_by'):
            warnings.append(f'{item["id"]}: {item["state"]} with no decision')
        if item['type'] == 'TAIL' and item['state'] == 'active':
            auth = body.get('authorized_by')
            decision = found.get(auth)
            approved = independently_approved(decision)
            if body.get('valid_until', today) < today and not approved:  # an approved one: lapse_findings (D-365)
                warnings.append(f'{item["id"]}: active past its validity {body["valid_until"]}')
            elif not approved:
                why = ('no such decision' if decision is None else
                       f'state {decision["state"]}' if decision.get('state') != 'accepted' else
                       'session-decided, not independently approved' if decision.get('authority') == 'session' else
                       'self-approved by author, not independently approved')
                warnings.append(f'{item["id"]}: active exemption without independent approval ({auth}: {why})')
    effective = sorted(id for id, item in found.items() if item['type'] == 'VER' and item['state'] == 'effective')
    if len(effective) > 1:
        errors.append(f'{", ".join(effective)}: more than one effective version of the standard')
    return errors, warnings


TARGETS_RULE = 'STD-targets-full'  # D-337: the target is always the whole
SHARE_MEASURES = ('trailer-rate', 'escape-rate', 'model-share')  # the validation measures that are a share, 0 to 1
# D-337: the registry keys that accept against a share, by name, and the bound the whole puts on each: `whole`, the
# key's maximum (a percentile, a coverage minimum); `none`, no part (a failure share, a tolerance); `off`, a flag that
# excuses a failure stays false. Report-only scales (*quantiles, eta_quantile, the conformance levels) are not listed.
TARGET_KEYS = ((re.compile(r'percentile'), 'whole'), (re.compile(r'coverage\w*_min|min\w*_coverage'), 'whole'),
               (re.compile(r'(fail|failure|error|escape)\w*_(rate|share)'), 'none'),
               (re.compile(r'tolerance_(percent|ratio|share)'), 'none'), (re.compile(r'^gate-flake\.enabled$'), 'off'))
LEVEL_FIELD = re.compile(r'"(\w*level\w*)"\s*:\s*"([A-Z])"')
REGISTRY_KEYS = 'config/registry/*/*.json'


def target_exempt(found, today):
    """The scopes of the exemptions from STD-targets-full in force: active, inside their validity, with an owner,
    and authorized by an independently approved accepted decision (D-360)."""
    approved, _ = active_tailoring(found, today)
    return [item['body']['scope'] for item in approved
            if item['body'].get('exempts') == TARGETS_RULE and item['body'].get('owner')]


def target_errors(found, root, today=None, lapsed=None):
    """D-337: a limit below the whole with no exemption in force is an error. A validation on a share accepted below
    it (gte under 1, lte over 0) or a run-durations validation on a percentile under the maximum; a registry key of
    TARGET_KEYS short of its bound; an acceptance that names a conformance level (ISO/IEC 33020's N, P, L or F only
    report). An exemption is a TAIL of the rule whose scope matches the object's id, key or path. With a list `lapsed`, a
    limit that only an expired exemption covers is added to it as (exemption, source, line), not to the errors:
    lapse_findings judges it (D-365)."""
    from fnmatch import fnmatchcase
    root, today = Path(root), today or utc_today()
    scopes = target_exempt(found, today)
    late = [(item['id'], item['body']['scope']) for item in lapsed_tailoring(found, today)
            if item['body'].get('exempts') == TARGETS_RULE and item['body'].get('owner')] if lapsed is not None else []
    found_errors = []

    def short_of(names, what):
        if any(fnmatchcase(name, scope) for name in names for scope in scopes):
            return
        line = (f'{names[0]}: {what} accepts less than the whole with no exemption in force '
                f'(D-337, {TARGETS_RULE}); set it to the whole or record a tailoring with its reason and owner')
        covered = [id for id, scope in late if any(fnmatchcase(name, scope) for name in names)]
        if covered:
            lapsed.extend((id, names[-1], line) for id in covered)
        else:
            found_errors.append(line)

    contract = _read_json(root / CONTRACTS_DIR / 'validation.v1.json')
    top = contract['properties']['measure']['properties']['percentile']['maximum']
    for id, item in sorted(found.items()):
        body = item.get('body') or {}
        if item['type'] not in ('VAL', 'NC') or 'measure' not in body:
            continue
        measure, comparator, threshold = body['measure'], body['comparator'], body['threshold']
        if measure['kind'] in SHARE_MEASURES and (threshold < 1 if comparator == 'gte' else threshold > 0):
            short_of([id, item['source']], f'its share {measure["kind"]} {comparator} {threshold}')
        if measure.get('percentile', top) < top:
            short_of([id, item['source']], f'its percentile {measure["percentile"]}')
    for path in sorted(root.glob(REGISTRY_KEYS)):
        if path.name.startswith('_'):
            continue
        key, entry, source = path.stem, _read_json(path), path.relative_to(root).as_posix()
        value = entry.get('default')
        for pattern, bound in TARGET_KEYS:
            if not pattern.search(key) or isinstance(value, (list, dict, str)):
                continue
            whole = entry.get('maximum', 1 if entry.get('x-unit') in ('ratio', 'fraction') else None)
            short = ((whole is None or value < whole) if bound == 'whole' else
                     value > 0 if bound == 'none' else value is True)
            if short:
                short_of([key, source], f'{value} ({bound} is its bound)')
    levels = {step['level'] for step in _read_json(root / MODEL_DIR / 'conformance.json').get('scale', [])}
    for path in sorted(root.glob('config/**/*.json')):
        source = path.relative_to(root).as_posix()
        if source == f'{MODEL_DIR}/conformance.json':
            continue
        for field, level in LEVEL_FIELD.findall(path.read_text()):
            if level in levels:
                short_of([source], f'{field} {level}, a conformance level instead of full conformance,')
    return found_errors


OPERATION_RELATIONS = 'scripts/lib/operation_relations.json'


def unexercised_rules(found, root):
    """Ids of STD rules whose function check lives in a module marked `not exercised` in operation_relations.json."""
    if root is None:
        return set()
    path = Path(root) / OPERATION_RELATIONS
    if not path.is_file():
        return set()
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return set()
    notes = [note for op in doc.get('operations', []) for note in op.get('unknowns', [])
             if isinstance(note, str) and note.lower().startswith('not exercised')]
    if not notes:
        return set()
    found_ids = set()
    for item in found.values():
        if item['type'] != 'STD' or 'rule' not in item:
            continue
        check_ = item['rule'].get('check') or {}
        if check_.get('kind') != 'function':
            continue
        target = check_file(item['rule'])
        if not target:
            continue
        stem = Path(target).stem
        if any(re.search(rf'\b{re.escape(stem)}\b', note) for note in notes):
            found_ids.add(item['id'])
    return found_ids


def management_measure(found, today):
    """The standard management's own measure: its proposals by state, those open with no deadline or past it, the
    independently approved and unapproved active exemptions (with scope, decision and expiry), and the version in
    effect."""
    proposals = [item for item in found.values() if item['type'] == 'PROP']
    open_ones = [item for item in proposals if item['state'] in ('open', 'warning')]
    approved, unapproved = active_tailoring(found, today)

    def detail(item, is_approved):
        body = item['body']
        return {'id': item['id'], 'exempts': body.get('exempts'), 'scope': body.get('scope'),
                'authorized_by': body.get('authorized_by'), 'valid_until': body.get('valid_until'),
                'owner': body.get('owner'), 'approved': is_approved}

    return {
        'proposals': len(proposals),
        'open': len(open_ones),
        'closed': sum(1 for item in proposals if item['state'] in ('decided', 'applied', 'rejected')),
        'undated': sum(1 for item in open_ones if not item.get('body', {}).get('deadline')),
        'overdue': sum(1 for item in open_ones if item.get('body', {}).get('deadline', today) < today),
        'exemptions': len(approved),
        'unapproved_exemptions': len(unapproved),
        'expired_exemptions': [detail(item, True) for item in lapsed_tailoring(found, today)],
        'active_exemptions': [detail(item, True) for item in approved] + [detail(item, False) for item in unapproved],
        'effective': sorted(id for id, item in found.items() if item['type'] == 'VER' and item['state'] == 'effective'),
    }
