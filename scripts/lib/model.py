"""The engineering model (PADRAO-DEV, docs/programs/padrao-dev/solucao.md): one graph of typed objects and typed links.

The metamodel is data in config/model/, one file per object type (types/), link type (links/), system (systems/) and
inventory source (inventory/), plus the conformance scale (conformance.json), each validated against its contract in
contracts/model/. The objects are read from where each system keeps them; F1a reads the ones that exist today:

  D     docs/domain/decisions/D-NNN.md (state accepted; its `proof:` file verifies it; the decisions its `supersedes:`
        names are superseded) and the older rows of docs/domain/DECISIONS.md (the state its Status cell says, the test
        files and cases its Proof cell names verify it when they all exist; row_proof)
  UNIT  units/<id>/unit.json (active; `requires` are depends-on links); a manifest a commit deleted is a retired unit
  TEST  scripts/tests/*.test.sh (active), each with the test files it runs as its parts, and the test files under
        scripts/tests/ that no script test runs (active, a test of their own)
  VERD  a script test's pass state on HEAD (derive_verdicts): the newest full-suite run on a commit HEAD contains, when
        green, for each test the gate's selection would not run again (config/validation/verdicts.json, scripts/runs)
  INC  an escape (read_escapes): each pull request a later merge's commits name in `Fixes-PR:` is INC-escape-<n>,
        resolved, introduced by CHG-<n>, fixed by the merges that name it, violating REQ-escape-under-1

  scripts/model check [--strict]   errors (exit 1) for a metamodel or object that breaks the model; warnings (a link to an
                                   object that does not exist, such as a decision proof that is gone) are counted, and
                                   are errors only with --strict
  scripts/model show <id>          one object: type, state, source, and its links out and in
  scripts/model reflexion          the dependencies between components: convergent, divergent, absent
  scripts/model view               the component view (C4 level 3) as Mermaid, generated from the model
  scripts/model seed-rules         writes config/standard/rules/<id>.json for every refusal, gate stage, D-069 principle
                                   and the method that has no rule yet (never rewrites a rule)
  scripts/model stamp [--check]    records linked target fingerprints in target_fingerprints on THREAT, REQ and ARC
                                   files so check flags suspect links when a target changes (--check refuses drift)
  scripts/model measure [--json F] the main metric (the share of active requirements whose chain is verified end to
                                   end), the requirement inventory, and each system's objects and calculated conformance,
                                   under a heading per group of systems (management, engineering: D-330), and the
                                   measurement system's share of sampled PRs with a clearly cheaper path (D-327);
                                   it reads the recorded snapshots and writes nothing, and names the measures whose
                                   data is older than their max_age_days
  scripts/model measure --refresh  first renews the day-old snapshots under config/validation from GitHub (scripts/runs):
                                   the run durations, the SLOs and the full-suite's verdicts; they are tracked files

A requirement's chain is verified when an architecture element satisfies it, a unit realizes that element, a test
verifies the requirement, and a validation validates it or the need it derives from; a link whose only validations not
met are VAL-ladder-1 or VAL-escape-under-1, measuring, holds (D-331), and so does VAL-intention-ladder-1 while
VAL-ladder-1 is measuring (D-332). A merged change implements a requirement when one of its commits' `Implements:`
trailers names it, or when the requirement names it in `implemented_by` (D-332: history the trailer rule did not reach;
CHG-initial is the initial public tree, the root commit of HEAD). An object is conformant when a
rule judges it (a rule of its type, or the findings of its system), it breaks no check, every coverage rule of its
type (`covered_by`) holds and it is in no state or condition its type calls unconformant; an object no rule judges is known, not judged, and is not conformant. A system's conformance
is the share of its objects that are conformant, rated on the scale; a system with a significant weakness (a dependency
an advisory affects) is rated below F whatever its share.
"""
import argparse
import glob as globbing
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import json_schema  # noqa: E402
import problem_space  # noqa: E402

MODEL_DIR = 'config/model'
CONTRACTS_DIR = 'contracts/model'
KINDS = {'types': 'type', 'links': 'link', 'systems': 'system', 'inventory': 'inventory'}
KEY = {'types': 'id', 'links': 'name', 'systems': 'id', 'inventory': 'id'}
DECISION_RECORDS = 'docs/domain/decisions/D-*.md'
DECISION_TABLE = 'docs/domain/DECISIONS.md'
DECISION_ROW = re.compile(r'^\| (D-[0-9]+) ', re.MULTILINE)
FRONT = re.compile(r'^---\n(.*?)\n---\n', re.DOTALL)
UNIT_MANIFESTS = 'units/*/unit.json'
RULES = 'config/standard/rules/*.json'
COVERS = 'scripts/tests/covers/*.json'
GATE_STAGES = 'scripts/lib/gate-stages.json'
VERIFIER = 'scripts/lib/verify_commit.py'  # tower/gate: its SKIPPED names the stages the live gate does not run (D-326)
TEST_GLOBS = ('scripts/tests/*.test.sh', 'scripts/tests/**/test_*.py')


class ModelError(ValueError):
    pass


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as error:
        raise ModelError(f'{path}: {error}') from None


def fingerprint(text):
    """The content fingerprint of an object's source, which a link records to tell when its target changed."""
    return hashlib.sha256(text.encode()).hexdigest()[:len('0123456789ab')]


def body_fingerprint(body, raw_text):
    """Content fingerprint of a declared JSON object excluding `target_fingerprints`, so stamping links converges in
    one pass and never invalidates incoming links from other objects (even across mutual depends-on cycles)."""
    if isinstance(body, dict):
        stripped = {key: value for key, value in body.items() if key != 'target_fingerprints'}
        return fingerprint(json.dumps(stripped, sort_keys=True, ensure_ascii=False))
    return fingerprint(raw_text)


def metamodel(root=ROOT):
    """{types, links, systems, inventory, scale, errors}: the metamodel files, each checked against its contract."""
    root = Path(root)
    found = {'errors': []}
    for folder, contract in KINDS.items():
        schema = _read_json(root / CONTRACTS_DIR / f'{contract}.v1.json')
        items = {}
        for path in sorted((root / MODEL_DIR / folder).glob('*.json')):
            name = path.relative_to(root).as_posix()
            item = _read_json(path)
            problems = json_schema.validate(schema, item)
            found['errors'] += [f'{name}: {problem}' for problem in problems]
            key = item.get(KEY[folder]) if isinstance(item, dict) else None
            if key != path.stem:
                found['errors'].append(f'{name}: its {KEY[folder]} must equal the file name {path.stem}')
            items[path.stem] = item
        found[folder] = items
    scale = _read_json(root / MODEL_DIR / 'conformance.json')
    found['errors'] += [f'{MODEL_DIR}/conformance.json: {problem}'
                        for problem in json_schema.validate(_read_json(root / CONTRACTS_DIR / 'conformance.v1.json'), scale)]
    found['scale'] = scale.get('scale', [])
    found['errors'] += cross_check(found)
    return found


def cross_check(meta):
    """What the contracts cannot state: every name a metamodel file uses exists."""
    errors = []
    types, links, systems = meta['types'], meta['links'], meta['systems']
    for name, item in types.items():
        if item.get('system') not in systems:
            errors.append(f'type {name}: system {item.get("system")} does not exist')
        states = set(item.get('states', []))
        for field in ('derived_states', 'inactive_states', 'unconformant_states', 'weakness_states'):
            extra = sorted(set(item.get(field, [])) - states)
            if extra:
                errors.append(f'type {name}: {field} {", ".join(extra)} are not states of the type')
        for field in ('unconformant_when', 'weakness_when'):
            for condition in item.get(field, []):
                if not condition:
                    errors.append(f'type {name}: a {field} condition names no field'
                                  if field == 'weakness_when' else f'type {name}: an unconformant_when condition names no field')
                extra = sorted(set(condition.get('state', [])) - states)
                if extra:
                    errors.append(f'type {name}: {field} state {", ".join(extra)} are not states of the type')
        for link_name in item.get('must_link', []):
            if link_name not in links:
                errors.append(f'type {name}: must_link {link_name} does not exist')
            elif name not in links[link_name]['from']:
                errors.append(f'type {name}: a {name} cannot hold a {link_name} link')
        for rule in item.get('covered_by', []):
            link = links.get(rule['link'])
            if link is None:
                errors.append(f'type {name}: covered_by link {rule["link"]} does not exist')
            elif rule['type'] not in link['from'] or name not in link['to']:
                errors.append(f'type {name}: link {rule["link"]} does not go from {rule["type"]} to {name}')
    for name, link in links.items():
        unknown = sorted((set(link.get('from', [])) | set(link.get('to', []))) - set(types))
        if unknown:
            errors.append(f'link {name}: types {", ".join(unknown)} do not exist')
    for name, source in meta['inventory'].items():
        unknown = sorted(set(source.get('becomes', [])) - set(types))
        if unknown:
            errors.append(f'inventory {name}: types {", ".join(unknown)} do not exist')
    homeless = sorted(set(systems) - {item.get('system') for item in types.values()})
    if homeless:
        errors.append(f'systems {", ".join(homeless)} manage no object type')
    return errors


def _obj(id, type, state, source, text, links=()):
    return {'id': id, 'type': type, 'state': state, 'source': source, 'fingerprint': fingerprint(text),
            'links': [dict(link) for link in links]}


REFUTES = re.compile(r'\brefutes (P-[0-9]+)\b')  # a decision that names the premise it refutes (D-320 refutes P-58)
SESSION_DECISION = re.compile(r'\bdecided by the session\b', re.I)  # session self-decision under D-325
RECORD_STATES = {'proposed': 'proposed', 'accepted': 'accepted', 'recorded': 'accepted',
                 'deprecated': 'deprecated', 'superseded': 'superseded'}
SELF_AUTHORITIES = ('session', 'self')
INDEPENDENT_AUTHORITIES = ('owner', 'independent')
OWNER_ONLY_SCOPES = ('money', 'people')  # D-260, D-360: the only scopes that wait on Daniel himself


def requires_daniel(scope):
    """D-360 (with D-260): Daniel intervenes only on money and other people (OWNER_ONLY_SCOPES); every other
    decision — including governance, tailoring and technical approvals — is decided by an independent approver
    (such as the Torre) without waiting on Daniel."""
    return (scope or '').strip().lower() in OWNER_ONLY_SCOPES


def decision_authority(text, fields=None):
    """Who decided a decision record or row (D-360): `self` when front matter names the same actor as `author` and
    `approver` (an author never self-approves), else explicit `authority` (`session`, `self`, `owner`, `independent`),
    else `independent` when distinct `author` and `approver` are named, else `session` when the text marks a session
    self-decision (`decided by the session`), else `owner`."""
    mapping = fields or {}
    author = mapping.get('author', '').strip().casefold()
    approver = mapping.get('approver', '').strip().casefold()
    if author and approver and author == approver:
        return 'self'
    explicit = mapping.get('authority', '').strip().lower()
    if explicit in (*SELF_AUTHORITIES, *INDEPENDENT_AUTHORITIES):
        return explicit
    if author and approver:
        return 'independent'
    return 'session' if SESSION_DECISION.search(text or '') else 'owner'


def independently_approved(decision, scope=None):
    """D-360 (supersedes D-349): whether a decision is accepted and approved independently of its author — never
    proposed, inactive, session-decided under D-325, or self-approved (`author == approver`). When `scope` is one of
    OWNER_ONLY_SCOPES (`money`, `people`), requires `owner` authority; otherwise any independent approver (`owner` or
    `independent`) is accepted without waiting on Daniel."""
    if not (bool(decision) and decision.get('type') == 'D' and decision.get('state') == 'accepted'):
        return False
    authority = decision.get('authority')
    if authority in SELF_AUTHORITIES:
        return False
    author = (decision.get('author') or '').strip().casefold()
    approver = (decision.get('approver') or '').strip().casefold()
    if author and approver and author == approver:
        return False
    if scope is not None and requires_daniel(scope):
        return authority == 'owner'
    return True


owner_approved = independently_approved


def read_decisions(root):
    objects, seen, index = [], set(), {}
    for path in sorted(Path(root).glob(DECISION_RECORDS)):
        text = path.read_text()
        head = FRONT.match(text)
        fields = dict(line.split(':', 1) for line in head.group(1).splitlines() if ':' in line) if head else {}
        number = fields.get('number', path.stem).strip()
        seen.add(number)
        state = RECORD_STATES.get(fields.get('status', '').strip().lower(), 'accepted')
        refuted = set(REFUTES.findall(text))
        assumed = [{'type': 'refutes' if ident in refuted else 'assumes', 'target': ident}
                   for ident in re.findall(r'\bP-[0-9]+\b', fields.get('premises', ''))]
        replaced = [{'type': 'supersedes', 'target': ident} for ident in re.findall(r'\bD-[0-9]+\b', fields.get('supersedes', ''))]
        item = _obj(number, 'D', state, path.relative_to(root).as_posix(), text, assumed + replaced)
        author = fields.get('author', '').strip()
        approver = fields.get('approver', '').strip()
        if author:
            item['author'] = author
        if approver:
            item['approver'] = approver
        item['authority'] = decision_authority(text, fields)
        raw_proof = fields.get('proof', '').strip()
        proof_objs = []
        if raw_proof:
            proof = row_proof(root, raw_proof, index)
            if proof['outcome'] in ('proven', 'dangling', 'outside'):
                item['proof'] = {key: proof[key] for key in ('outcome', 'missing', 'outside')}
                item['proof_cases'] = proof['cases']
                if state in ('accepted', 'proposed') and proof['outcome'] == 'proven':
                    for name in proof['files']:
                        proof_objs.append({'id': f'TEST:{name}', 'type': 'TEST', 'state': 'active', 'source': name,
                                           'claimed': True, 'fingerprint': None,
                                           'links': [{'type': 'verifies', 'target': number}]})
            else:
                bare = raw_proof.strip('`')
                proof_objs.append({'id': f'TEST:{bare}', 'type': 'TEST', 'state': 'active', 'source': bare, 'claimed': True,
                                   'fingerprint': None, 'links': [{'type': 'verifies', 'target': number}]})
        objects.append(item)
        objects.extend(proof_objs)
    table = Path(root) / DECISION_TABLE
    if table.is_file():
        for row in table_rows(table.read_text()):
            number = row['Id']
            if number in seen:
                continue
            seen.add(number)
            state = row_state(row.get('Status', ''))
            proof = row_proof(root, row.get('Proof', ''), index)
            item = _obj(number, 'D', state, DECISION_TABLE, row['line'])
            item['authority'] = decision_authority(row['line'])
            item['proof'] = {key: proof[key] for key in ('outcome', 'missing', 'outside')}
            item['proof_cases'] = proof['cases']
            objects.append(item)
            if state in ('accepted', 'proposed') and proof['outcome'] == 'proven':
                for name in proof['files']:
                    objects.append({'id': f'TEST:{name}', 'type': 'TEST', 'state': 'active', 'source': name,
                                    'claimed': True, 'fingerprint': None,
                                    'links': [{'type': 'verifies', 'target': number}]})
    # A record is written once (D-217), so it changes only by a later accepted one: a record whose `supersedes:` names
    # a decision makes that decision superseded, a record or a row alike (a proposed decision does not supersede yet,
    # and an accepted decision superseding a proposed one transitions it to superseded).
    superseded = {link['target'] for item in objects if item['type'] == 'D' and item['state'] == 'accepted'
                  for link in item['links'] if link['type'] == 'supersedes'}
    for item in objects:
        if item['type'] == 'D' and item['id'] in superseded and item['state'] in ('accepted', 'proposed'):
            item['state'] = 'superseded'
    return objects


def table_rows(text):
    """The rows of the decision tables of DECISIONS.md, each a {column: cell} by the names of its header row plus the
    whole `line` (the row's fingerprint); a column whose name starts with Proof is `Proof`. A table counts when its
    header names an Id column; a row counts when its Id is D-NNN, and one with as many cells as the first header with
    a Proof column takes that header's names. A cell never holds a pipe (decision_table.cell)."""
    rows, header, decisions = [], None, None
    lines = text.splitlines()
    for at, line in enumerate(lines):
        if not line.startswith('|'):
            header = None
            continue
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if header is None:
            following = lines[at + 1] if at + 1 < len(lines) else ''
            if 'Id' in cells and re.match(r'^\|[\s:|-]+\|?\s*$', following):
                header = ['Proof' if name.startswith('Proof') else name for name in cells]
            if header and 'Proof' in header and decisions is None:
                decisions = header
            continue
        if not header or not re.match(r'^D-[0-9]+$', cells[0]):
            continue
        # A decision row appended below another table (the Resolved questions) still has the register's columns.
        names = decisions if decisions and len(cells) == len(decisions) else header
        rows.append(dict(zip(names, cells), line=line))
    return rows


INACTIVE_ROW = {'superseded': 'superseded', 'replaced': 'superseded', 'retired': 'deprecated',
                'deprecated': 'deprecated'}
ROW_STATES = {**INACTIVE_ROW, 'proposed': 'proposed'}


def row_state(status):
    """A row's state from its Status cell: one that starts with superseded or replaced is superseded, one that starts
    with retired or deprecated is deprecated (the D type's inactive states), one that starts with proposed is proposed;
    any other status (proven, recorded, test pending, rite, implemented) is accepted."""
    word = re.match(r'\W*([a-z]+)', status.lower())
    return ROW_STATES.get(word.group(1), 'accepted') if word else 'accepted'


PROOF_FILE = re.compile(r'(?<![\w./-])((?:[\w.-]+/)*(?:test_\w+\.py|[\w-]+(?:\.[\w-]+)*\.(?:test|spec)\.(?:sh|ts|tsx|js|mjs)))'
                        r'(?![\w/-])')
PROOF_QUOTED = re.compile(r'["“]([^"”]+)["”]')
PROOF_BARE = re.compile(r'\b(test_\w+)\b')
PROOF_NAMED = re.compile(r'`((?:test|Test)\w*|[A-Z][A-Za-z0-9]*[a-z][A-Za-z0-9]*)`')
PLACEHOLDERS = ('', '-', '—', 'none', 'n/a')
SKIPPED = {'node_modules', '.git', '.toolchain', '.gate', '.next', '__pycache__'}


def proof_refs(cell):
    """[(file, [cases])] the Proof cell names: every test file (test_*.py, *.test.*, *.spec.*), each with the cases named
    after it up to the next file or semicolon: the quoted names or bare `test_...` identifiers after a `›`, and the
    backticked test names (test_…, or a CamelCase class) after it or in its parentheses. Prose between them names nothing."""
    found = list(PROOF_FILE.finditer(cell))
    refs = []
    for at, match in enumerate(found):
        end = found[at + 1].start() if at + 1 < len(found) else len(cell)
        segment = cell[match.end():end].lstrip('`').split(';', 1)[0]
        if segment.lstrip().startswith('›'):
            cases = PROOF_QUOTED.findall(segment)
            unquoted = PROOF_QUOTED.sub('', segment)
            cases += [name for name in PROOF_BARE.findall(unquoted) if name not in cases]
        else:
            cases = []
        cases += [name for name in PROOF_NAMED.findall(segment) if name not in cases]
        refs.append((match.group(1), cases))
    return refs


def _resolve(root, name, index):
    """The repository path of a test file a proof names: the path itself, the same path under apps/web (the site's
    proofs were written relative to it), or the one file of the tree that ends with it; None when none or several."""
    root = Path(root)
    for candidate in (name, f'apps/web/{name}'):
        if (root / candidate).is_file():
            return candidate
    if '\0files' not in index:
        index['\0files'] = True
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIPPED and not d.startswith('.')]
            for file in files:
                index.setdefault(file, []).append((Path(folder) / file).relative_to(root).as_posix())
    matches = [path for path in index.get(Path(name).name, []) if path == name or path.endswith(f'/{name}')]
    return matches[0] if len(matches) == 1 else None


def _has_case(sources, case):
    """Whether a test holds the case, in its own file or in a test file it runs (`sources`: [(path, text)]): a Python
    test or class by its def/class, a shell function by its definition, a test title (quoted, `…` where it was cut) by
    every piece of it in the file."""
    for path, text in sources:
        if re.match(r'^[A-Za-z_]\w*$', case):
            if path.endswith('.py'):
                found = re.search(rf'^\s*(?:async\s+)?(?:def|class)\s+{case}\b', text, re.MULTILINE)
            elif path.endswith('.sh'):
                found = re.search(rf'^\s*(?:function\s+)?{case}\s*(?:\(\s*\)|\{{)', text, re.MULTILINE)
            else:
                found = re.search(rf'\b{case}\b', text)
            if found:
                return True
            continue
        pieces = [piece.strip() for piece in re.split(r'…|\.\.\.', case) if piece.strip()]
        if pieces and all(piece in text for piece in pieces):
            return True
    return False


def _runs(root, index):
    """{script test: [test files it runs]} (test_orphans.runners), read once per index."""
    if '\0runs' not in index:
        import test_orphans
        runs = {}
        for name, wrappers in test_orphans.runners(root).items():
            for wrapper in wrappers or ():
                runs.setdefault(wrapper, []).append(name)
        index['\0runs'] = runs
    return index['\0runs']


def in_model(root, path):
    """Whether a test file is a test object of the model (read_tests): an engine test, or a site test that declares
    what it verifies (D-319)."""
    if any(globbing.fnmatch.fnmatch(path, pattern.replace('**/', '*')) for pattern in TEST_GLOBS):
        return True
    return any(Path(path).match(pattern.replace('**/', '')) or globbing.fnmatch.fnmatch(path, pattern.replace('**/', '*'))
               for pattern in SITE_TESTS) and bool(VERIFIES.search((Path(root) / path).read_text(errors='replace')))


def row_proof(root, cell, index=None):
    """What a row's Proof cell proves: {outcome, files, missing, outside, cases}. `proven` when it names at least one test file
    and every file and case it names exists and is a test of the model; `dangling` when a file or case it names does not
    exist (missing lists them as `file` or `file › case`); `outside` when they exist but a file is not a test of the
    model (a site test that declares nothing, D-319); `prose` when it names no test file; `none` when it is empty.
    Only the cell is read: nothing is inferred from elsewhere."""
    index = {} if index is None else index
    refs = proof_refs(cell)
    if not refs:
        return {'outcome': 'none' if cell.strip().strip('.').lower() in PLACEHOLDERS else 'prose', 'files': [],
                'missing': [], 'outside': [], 'cases': []}
    files, missing, outside, verified = [], [], [], []
    for name, cases in refs:
        path = _resolve(root, name, index)
        if path is None:
            missing.append(name)
            continue
        sources = [(part, (Path(root) / part).read_text(errors='replace'))
                   for part in [path, *(_runs(root, index).get(path, []) if cases else [])] if (Path(root) / part).is_file()]
        for case in cases:
            if _has_case(sources, case):
                verified.append(f'{path} › {case}')
            else:
                missing.append(f'{name} › {case}')
        (files if in_model(root, path) else outside).append(path)
    outcome = 'dangling' if missing else 'outside' if outside else 'proven'
    return {'outcome': outcome, 'files': list(dict.fromkeys(files)), 'missing': missing,
            'outside': list(dict.fromkeys(outside)), 'cases': list(dict.fromkeys(verified))}


def read_units(root):
    objects = []
    for path in sorted(Path(root).glob(UNIT_MANIFESTS)):
        text = path.read_text()
        manifest = json.loads(text)
        links = [{'type': 'depends-on', 'target': f'UNIT:{name}'} for name in sorted(manifest.get('requires') or {})]
        links += [{'type': 'realizes', 'target': element} for element in manifest.get('realizes', [])]
        objects.append(_obj(f'UNIT:{manifest["id"]}', 'UNIT', 'active', path.relative_to(root).as_posix(), text, links))
    live = {item['id'] for item in objects}
    for path, (sha, text, manifest) in sorted(retired_units(root).items()):
        if f'UNIT:{manifest["id"]}' not in live:
            live.add(f'UNIT:{manifest["id"]}')
            objects.append(_obj(f'UNIT:{manifest["id"]}', 'UNIT', 'retired', f'git:{sha}^:{path}', text))
    return objects


def retired_units(root):
    """{manifest path: (sha, text, manifest)}: each unit whose manifest a commit of HEAD deleted and the working tree no
    longer holds, read from the deleting commit's parent (the unit's retirement). A retired unit keeps its id, so the
    changes that touched its paths before it left still implement it (_changed_units); it is inactive, links nothing
    and is judged by no rule. Outside a git checkout it reads none."""
    found = {}
    listed = _git(root, 'log', '--diff-filter=D', '--format=%x1e%H', '--name-only', 'HEAD', '--', UNIT_MANIFESTS)
    for block in listed.split('\x1e')[1:]:
        sha, *paths = block.strip().split('\n')
        for path in filter(None, paths):
            if path in found or (Path(root) / path).exists():
                continue
            text = _git(root, 'show', f'{sha}^:{path}')
            try:
                manifest = json.loads(text)
            except ValueError:
                continue
            if isinstance(manifest, dict) and isinstance(manifest.get('id'), str):
                found[path] = (sha, text, manifest)
    return found


VERIFIES = re.compile(r'^\s*(?:(?:#|//|\*)\s*)?Verifies:\s*(.+)$', re.MULTILINE)
SITE_TESTS = ('apps/web/src/**/*.test.ts', 'apps/web/scripts/**/*.test.ts', 'apps/web/test/**/*.test.ts',
              'apps/web/e2e/**/*.spec.ts')


def read_tests(root):
    """Tests (TEST): every script test and test file. A test file declares what it verifies on a `Verifies:` line (a
    comment or a docstring line naming requirements, decisions or units, comma-separated: the link on the test
    itself, as OpenFastTrace tags do); a script test verifies the units whose code its covers manifest names
    (derived from the declared covers, never written twice). A test file a script test runs (test_orphans.runners,
    the reading of the gate's "gate maps" stage) is part of that script test, not a test of its own: the script test
    is what the gate selects and reports, so its object lists the file among its parts, its fingerprint covers the
    file's text and the file's `Verifies:` lines are its links. A test file no script test runs stays a test of its
    own, linked only by its own `Verifies:` lines."""
    import test_orphans
    root = Path(root)
    paths = sorted({Path(found) for pattern in TEST_GLOBS for found in globbing.glob(str(root / pattern), recursive=True)})
    run_by = {name: wrappers for name, wrappers in test_orphans.runners(root).items() if wrappers}
    texts = {}
    for path in paths:
        if path.is_file():
            texts[path.relative_to(root).as_posix()] = path.read_text(errors='replace')
    parts = {}
    for name, wrappers in sorted(run_by.items()):
        for wrapper in wrappers:
            if name in texts and wrapper in texts:
                parts.setdefault(wrapper, []).append(name)
    folded = {name for names in parts.values() for name in names}
    found = []
    for name, text in texts.items():
        if name in folded:
            continue
        mine = parts.get(name, [])
        whole = text + ''.join(f'\n{part}\n{texts[part]}' for part in mine)
        targets = [target.strip() for source in [text, *(texts[part] for part in mine)]
                   for listed in VERIFIES.findall(source) for target in listed.split(',') if target.strip()]
        item = _obj(f'TEST:{name}', 'TEST', 'active', name, whole,
                    [{'type': 'verifies', 'target': target} for target in dict.fromkeys(targets)])
        if mine:
            item['parts'] = mine
        found.append(item)
    # The site's tests count only when they declare what they verify: the site keeps its own suite (D-319).
    for pattern in SITE_TESTS:
        for path in sorted(root.glob(pattern)):
            text = path.read_text(errors='replace')
            targets = [target.strip() for listed in VERIFIES.findall(text) for target in listed.split(',') if target.strip()]
            if targets:
                found.append(_obj(f'TEST:{path.relative_to(root).as_posix()}', 'TEST', 'active', path.relative_to(root).as_posix(),
                                  text, [{'type': 'verifies', 'target': target} for target in dict.fromkeys(targets)]))
    covered = covered_units(root)
    by_id = {item['id']: item for item in found}
    for script, unit_ids in covered.items():
        item = by_id.get(f'TEST:{script}')
        if item is not None:
            item['links'] += [{'type': 'verifies', 'target': f'UNIT:{unit}'} for unit in unit_ids]
    return found


def covered_units(root):
    """{script test: [unit ids]}: the units that own a code file each covers manifest names (literal paths and globs
    over the tracked files, test files left out)."""
    from gate_areas import glob_match
    import units
    root = Path(root)
    listed = _git(root, 'ls-files')
    code = [name for name in listed.splitlines() if name.startswith(('scripts/', 'infra/', 'services/'))
            and not name.startswith('scripts/tests/')]
    if not code:
        return {}
    owner = {}
    for name in code:
        claims = units.units_of(name, root)
        if claims:
            owner[name] = claims
    result = {}
    for script, patterns in _covers(root):
        hit = set()
        for pattern in patterns:
            if pattern.startswith('scripts/tests/'):
                continue
            if any(mark in pattern for mark in '*?['):
                hit |= {unit for name, claims in owner.items() if glob_match(name, pattern) for unit in claims}
            elif pattern in owner:
                hit |= set(owner[pattern])
        if hit:
            result[script] = sorted(hit)
    return result


def _covers(root):
    """[(test script, covers patterns)] of every covers manifest."""
    found = []
    for path in sorted(Path(root).glob(COVERS)):
        manifest = _read_json(path)
        found.append((manifest['script'], [manifest['script'], *manifest.get('covers', [])]))
    return found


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


def _slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')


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


def _declared(root, pattern, contract, kind, links_of):
    """Objects of one kind read from one file each, validated against their contract."""
    root = Path(root)
    schema = _read_json(root / CONTRACTS_DIR / contract)
    found = []
    for path in sorted(root.glob(pattern)):
        text = path.read_text()
        body = _read_json(path)
        problems = list(json_schema.validate(schema, body))
        if isinstance(body, dict) and body.get('id') != path.stem:
            problems.append(f'its id must equal the file name {path.stem}')
        if problems:
            found.append({**_obj(f'{kind}:{path.stem}', kind, body.get('state', '') if isinstance(body, dict) else '',
                                 path.relative_to(root).as_posix(), text), 'problems': problems})
            continue
        stamps = body.get('target_fingerprints') or {}
        links = [{**link, **({'fingerprint': stamps[link['target']]} if link['target'] in stamps else {})}
                 for link in links_of(body)]
        item = _obj(body['id'], kind, body.get('state', 'defined'), path.relative_to(root).as_posix(), text, links)
        item['fingerprint'] = body_fingerprint(body, text)
        item['body'] = body
        found.append(item)
    return found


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


JUDGED_ENV = 'TOWER_JUDGED'  # what verify-commit judges: MAIN_JUDGED for the whole suite on main, else the base's sha
MAIN_JUDGED = 'main'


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


INTENT = 'config/intent/*.json'
REQUIREMENTS ='config/requirements/REQ-*.json'
IMPORTS = 'config/requirements/imports/*.json'


def read_intent(root):
    """Intentions (INT) and needs (NEED), one file each; a need refines intentions and serves conditions of the Goal
    Tree (D-348); a need about a solution derives from the chosen injection."""
    root = Path(root)
    schema = _read_json(root / CONTRACTS_DIR / 'intent.v1.json')
    found = []
    for path in sorted(path for path in root.glob(INTENT) if path.stem.split('-', 1)[0] in ('INT', 'NEED')):
        body = _read_json(path)
        kind = path.stem.split('-', 1)[0]
        problems = list(json_schema.validate(schema, body))
        if isinstance(body, dict) and body.get('id') != path.stem:
            problems.append(f'its id must equal the file name {path.stem}')
        links = [{'type': 'refines', 'target': target} for target in body.get('refines', [])] + [
            {'type': 'serves', 'target': target} for target in body.get('serves', [])] if not problems else []
        item = _obj(path.stem, kind, body.get('state', '') if isinstance(body, dict) else '',
                    path.relative_to(root).as_posix(), path.read_text(), links)
        item['body'] = body
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


def _requirement_links(body):
    return [*({'type': 'derives-from', 'target': target} for target in body.get('derives_from', [])),
            *({'type': 'justified-by', 'target': number} for number in body.get('basis', []))]


def source_entries(root, source):
    """{id: (statement, path)} of one inventory source: the matching line, the registry key's description, or the
    first line of the file."""
    root = Path(root)
    found = {}
    for part in source['parts']:
        for path in sorted(root.glob(part['glob'])):
            name = path.relative_to(root).as_posix()
            if part['kind'] == 'files':
                found.setdefault(name, (path.read_text().strip().split('\n', 1)[0].lstrip('# '), name))
            elif part['kind'] == 'filename':
                match = re.search(part['pattern'], path.name)
                if match:
                    found.setdefault(match.group(1), (path.read_text().strip().split('\n', 1)[0].lstrip('# '), name))
            elif part['kind'] == 'content':
                for line in path.read_text().splitlines():
                    for match in re.findall(part['pattern'], line):
                        found.setdefault(match, (line.strip().lstrip('-|* ').strip(), name))
            elif part['kind'] == 'registry':
                for key, spec in _read_json(path).get('properties', {}).items():
                    if not part.get('pattern') or re.search(part['pattern'], key):
                        found.setdefault(key, (spec.get('description', key), name))
    return found


def read_requirements(root):
    """Requirements (REQ): the files of config/requirements/, and the requirements of every inventory source an
    import file names, read where they are (one REQ per source id, its statement taken from the source)."""
    root = Path(root)
    found = _declared(root, REQUIREMENTS, 'requirement.v1.json', 'REQ', _requirement_links)
    schema = _read_json(root / CONTRACTS_DIR / 'import.v1.json')
    for path in sorted(root.glob(IMPORTS)):
        body = _read_json(path)
        problems = list(json_schema.validate(schema, body))
        source_path = root / MODEL_DIR / 'inventory' / f'{path.stem}.json'
        if body.get('id') != path.stem or not source_path.is_file():
            problems.append(f'names no inventory source {path.stem}')
        if problems:
            found.append({**_obj(f'REQ:{path.stem}', 'REQ', 'draft', path.relative_to(root).as_posix(), path.read_text()),
                          'problems': problems})
            continue
        needs = body.get('derives_from', {})
        for source_id, (statement, where) in sorted(source_entries(root, _read_json(source_path)).items()):
            need = needs.get(source_id, needs.get('*'))
            own = body.get('overrides', {}).get(source_id, {})
            retired = own.get('retired_by', body.get('retired_by'))
            impl = own.get('implemented_by', body.get('implemented_by'))
            fields = {'type': body['type'], 'statement': statement, 'state': own.get('state', body['state']),
                      'owner': body['owner'], 'source': where, **({'retired_by': retired} if retired else {}),
                      **({'derives_from': [need]} if need else {}),
                      **({'implemented_by': impl} if impl else {})}
            item = _obj(f'REQ-{path.stem}-{_slug(source_id)}', 'REQ', fields['state'], where, statement,
                        _requirement_links(fields))
            item.update(body=fields, source_id=source_id)
            found.append(item)
    return found


def requirement_findings(found):
    """Warnings of the requirements: a retired requirement with no decision that retired it, an active one that
    derives from no need."""
    warnings = []
    for item in found.values():
        body = item.get('body', {})
        if item['type'] != 'REQ' or 'type' not in body:
            continue
        if item['state'] in ('superseded', 'obsolete') and not body.get('retired_by'):
            warnings.append(f'{item["id"]}: {item["state"]} with no decision that retired it')
        if item['state'] not in ('superseded', 'obsolete') and not body.get('derives_from'):
            warnings.append(f'{item["id"]}: derives from no need')
    return warnings


def read_premises(root):
    """Premises (P), read where they are through the register's own loader (scripts/lib/premises.py, D-066): the id,
    the status as the state, the radius and the record's path as the source id the inventory counts. The body says
    whether its radius blocks (premises.blocking_radii, veto V0) and whether it is settled the way a Premises: line
    reads it (a settled status, with the literal quote D-069 item 10 asks for); what the register refuses in the record
    (an answer that does not match the status, a radius below the computed one, a broken dependents seal) is a
    problem of the object."""
    import premises
    records, errors = premises.load(Path(root))
    found = []
    for ident, record in sorted(records.items()):
        path = Path(root) / record['path']
        item = _obj(ident, 'P', record['status'], record['path'], path.read_text() if path.is_file() else ident)
        item.update(source_id=record['path'], body={
            'radius': record.get('radius'), 'statement': record.get('statement'),
            'blocking': record.get('radius') in premises.setting('blocking_radii'),
            'settled': record['status'] in premises.setting('settled_statuses') and not premises.unquoted(record)})
        problems = [error.split(': ', 1)[1] for error in errors if error.startswith(record['path'] + ': ')]
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


TRAILER_IMPLEMENTS = re.compile(r'^Implements:\s*(.+)$', re.MULTILINE)
PR_NUMBER = re.compile(r'#([0-9]+)')


def _git(root, *args):
    run = subprocess.run(['git', *args], cwd=root, capture_output=True, text=True)
    return run.stdout if run.returncode == 0 else ''


def _changed_units(root):
    """{merge sha: [UNIT:<id>]}: the units whose paths each first-parent merge's diff (against its first parent)
    touched, matched with the unit graph's own matcher (units.units_of, the manifests of the working tree); a path no
    live unit claims is matched against the paths of the retired units (retired_units). One git call for every merge;
    a tree with no valid unit map derives nothing."""
    import units
    from config import ConfigError
    listed = _git(root, 'log', '--first-parent', '--merges', '--diff-merges=first-parent', '--name-only',
                  '--format=%x1e%H', 'HEAD')
    if not listed:
        return {}
    try:
        units.manifests(root)
    except (units.UnitError, ConfigError):
        return {}
    retired = [(manifest['id'], manifest.get('paths') or []) for _, _, manifest in retired_units(root).values()]
    owners, result = {}, {}
    for block in listed.split('\x1e')[1:]:
        sha, *paths = block.split('\n')
        hit = []
        for path in filter(None, paths):
            if path not in owners:
                # a path no live unit claims was a retired unit's when that unit's manifest claimed it
                owners[path] = units.units_of(path, root) or [
                    unit for unit, globs in retired if any(isinstance(glob, str) and units.match(glob, path)
                                                           for glob in globs)]
            hit += owners[path]
        result[sha.strip()] = [f'UNIT:{unit}' for unit in sorted(set(hit))]
    return result


def _change_id(sha, subject):
    """The change id of one merge: CHG-<pull request number> its subject names, else CHG-<sha>."""
    number = PR_NUMBER.search(subject)
    return f'CHG-{number.group(1)}' if number else f'CHG-{sha[:len("0123456789ab")]}'


TRAILER_FIXES = re.compile(r'^Fixes-PR:\s*(.+)$', re.MULTILINE)
REVERT_COMMIT = re.compile(r'^This reverts commit ([0-9a-f]{7,40})\b', re.MULTILINE)
REVERT_PR = re.compile(r'^Revert\s+"(?:Merge pull request #(?P<merge>[0-9]+)\b|[^"]*\(#(?P<pr>[0-9]+)\))', re.MULTILINE)
ESCAPE_REQUIREMENT = 'REQ-escape-under-1'


def read_escapes(root):
    """Escapes (INC, F4d): a defect a merged change brought to main that a later merge repaired or full-suite caught.
    Derived from four sources, deduplicated per escaped change (INC-escape-<id>, violating REQ-escape-under-1):
    (1) `Fixes-PR:` trailers in a later merge's commits;
    (2) git `Revert` commits reverting an earlier merged commit or pull request;
    (3) `full-suite` red episodes on main in config/validation/verdicts.json (open while main is still red, resolved
        by the merge whose full-suite run turned green again);
    (4) post-merge entries in config/model/errata.json (an erratum not already present at the escaped change's merge).
    A Fixes-PR number no merge of HEAD carries still leaves a link to a change that does not exist (a warning of check),
    never a guessed target. `by` names the sources that found it (fixes_pr, reverts, full_suite_regressions, errata). The
    trust report (trust_metrics, indicator 2) counts these same objects: this is the one rule of what escaped."""
    import runs
    found, merge_by_sha, known_changes, commit_to_merge, merge_records = {}, {}, set(), {}, []
    for line in _git(root, 'log', '--first-parent', '--merges', '--format=%H%x1f%s', 'HEAD').splitlines():
        sha, _, subject = line.partition('\x1f')
        fixer = _change_id(sha, subject)
        merge_by_sha[sha] = fixer
        known_changes.add(fixer)
        commit_to_merge[sha] = (sha, fixer)
        raw = _git(root, 'log', '--format=%x1e%H%x1f%B', f'{sha}^1..{sha}')
        bodies = []
        for chunk in raw.split('\x1e')[1:]:
            csha, _, body = chunk.partition('\x1f')
            csha = csha.strip()
            if csha:
                commit_to_merge[csha] = (sha, fixer)
            bodies.append(body)
        merge_records.append((sha, fixer, '\n'.join(bodies)))

    def resolve_commit(token):
        if token in commit_to_merge:
            return commit_to_merge[token][1]
        matches = {owner[1] for csha, owner in commit_to_merge.items() if csha.startswith(token)}
        return next(iter(matches)) if len(matches) == 1 else None

    def record(escaped, source, by, fixer=None, state='resolved'):
        if not escaped or escaped == fixer:
            return
        key = escaped.removeprefix('CHG-')
        item = found.get(key)
        if item is None:
            links = [{'type': 'introduced-by', 'target': escaped},
                     {'type': 'violates', 'target': ESCAPE_REQUIREMENT}]
            item = found[key] = _obj(f'INC-escape-{key}', 'INC', state, source, escaped, links)
            item['body'] = {'escaped': escaped, 'fixed_by': [], 'by': []}
        elif state == 'resolved' and item['state'] == 'open':
            item['state'] = 'resolved'
        if by not in item['body']['by']:
            item['body']['by'].append(by)
        if fixer and fixer not in item['body']['fixed_by']:
            item['body']['fixed_by'].append(fixer)
            item['links'].append({'type': 'fixed-by', 'target': fixer})

    for sha, fixer, text in merge_records:
        for listed in TRAILER_FIXES.findall(text):
            for number in re.findall(r'#?([0-9]+)', listed):
                record(f'CHG-{number}', f'git:{sha}', 'fixes_pr', fixer)
        for target_sha in REVERT_COMMIT.findall(text):
            record(resolve_commit(target_sha), f'git:{sha}', 'reverts', fixer)
        for match in REVERT_PR.finditer(text):
            number = match.group('merge') or match.group('pr')
            if f'CHG-{number}' in known_changes:
                record(f'CHG-{number}', f'git:{sha}', 'reverts', fixer)

    verdicts = runs.read_verdicts(root) or {}
    episode = None
    for run in reversed(verdicts.get('runs', [])):
        sha = run.get('sha')
        if sha not in merge_by_sha:
            continue
        change = merge_by_sha[sha]
        if run.get('conclusion') == 'success':
            if episode is not None:
                record(episode[0], episode[1], 'full_suite_regressions', change, state='resolved')
                episode = None
        elif episode is None:
            episode = (change, f'{runs.VERDICTS_FILE} run {run.get("id", sha[:len("0123456789ab")])}')
    if episode is not None:
        record(episode[0], episode[1], 'full_suite_regressions', state='open')

    errata_path = Path(root) / ERRATA
    if errata_path.is_file():
        for entry in _read_json(errata_path).get('errata', []):
            ref = entry.get('commit') or entry.get('sha')
            owner = commit_to_merge.get(ref) if ref else None
            if owner is None:
                continue
            owner_sha, escaped = owner
            if ref in _git(root, 'show', f'{owner_sha}:{ERRATA}'):
                continue
            added = _git(root, 'log', '-S', ref, '--reverse', '--format=%H', '--', ERRATA).splitlines()
            fixer = next((commit_to_merge[c][1] for c in added if c in commit_to_merge and commit_to_merge[c][1] != escaped),
                         None)
            record(escaped, ERRATA, 'errata', fixer, state='resolved')
    return list(found.values())


def read_changes(root):
    """Changes (CHG): every merge on the first-parent line of HEAD, one per pull request (CHG-<number>, else
    CHG-<sha>), merged; the `Implements:` trailers of its commits become implements links (requirements, decisions
    or units, comma-separated: intent; a trailer an erratum corrects reads as corrected, read_errata), and each unit
    its diff touched becomes an implements link marked
    `source: diff` (a fact: the link type's "changes a unit"). Only a trailer or the requirement's own
    `implemented_by` (link_implemented_by, D-332) names a requirement, so a diff-derived link never implements one
    (`implemented`). The initial public tree is CHG-initial."""
    found = []
    touched = _changed_units(Path(root))
    errata = read_errata(root)
    for line in _git(root, 'log', '--first-parent', '--merges', '--format=%H%x1f%s', 'HEAD').splitlines():
        sha, _, subject = line.partition('\x1f')
        ident = _change_id(sha, subject)
        records = _git(root, 'log', '--format=%x1e%s%x1f%B', f'{sha}^1..{sha}').split('\x1e')[1:]
        bodies = ''.join(record.partition('\x1f')[2] for record in records)
        named = records[0].partition('\x1f')[2] if records else ''  # the merge's own message holds the PR title
        named += '\n'.join(record.partition('\x1f')[0] for record in records)
        targets = []
        for listed in TRAILER_IMPLEMENTS.findall(bodies):
            targets += [target.strip() for target in listed.split(',') if target.strip()]
        held = _git(root, 'log', '--format=%H', f'{sha}^1..{sha}').split()
        targets, problems = _corrected(ident, targets, [entry for one in held for entry in errata.pop(one, [])])
        links = [{'type': 'implements', 'target': target} for target in dict.fromkeys(targets)]
        links += [{'type': 'implements', 'target': unit, 'source': 'diff'} for unit in touched.get(sha, [])
                  if unit not in targets]
        item = _obj(ident, 'CHG', 'merged', f'git:{sha}', sha, links)
        item['body'] = {'sha': sha, 'subject': subject, 'names': sorted(set(PHASE_ITEM_NAME.findall(named)))}
        if problems:
            item['problems'] = problems
        found.append(item)
    # D-332: the initial public tree (the one root commit of HEAD, never a merge) is one merged change, CHG-initial;
    # a shallow clone's boundary is no root, so it reads none
    roots = _git(root, 'rev-list', '--max-parents=0', 'HEAD').split()
    if len(roots) == 1 and _git(root, 'rev-parse', '--is-shallow-repository').strip() == 'false':
        item = _obj(INITIAL_CHANGE, 'CHG', 'merged', f'git:{roots[0]}', roots[0], [])
        item['body'] = {'sha': roots[0], 'subject': _git(root, 'log', '-1', '--format=%s', roots[0]).strip()}
        found.append(item)
    return found


INITIAL_CHANGE = 'CHG-initial'
ERRATA = 'config/model/errata.json'


def read_errata(root):
    """{merge sha: [erratum]}: the corrections of an `Implements:` trailer a merged commit got wrong (config/model/errata.json,
    `{"errata": [{change, sha, was, is, why}]}`). History is never rewritten: the erratum, like git's .mailmap, says what
    the trailer should have named (`is`, or null when it should have named nothing) and why; every erratum's
    change id, sha and the target it corrects are checked against the merge (_corrected). An erratum may name the
    `commit` that carries the trailer instead of `{change, sha}`: a pull request's own commit is known before the merge
    queue writes the merge, so the correction lands with the change it corrects."""
    path = Path(root) / ERRATA
    if not path.is_file():
        return {}
    found = {}
    for entry in _read_json(path).get('errata', []):
        found.setdefault(entry.get('commit') or entry['sha'], []).append(entry)
    return found


def _corrected(ident, targets, errata):
    """(targets, problems): the trailer targets of one merge with its errata applied; an erratum that names another
    change, a target the merge's trailers do not name, or no reason is a problem of the change (an error of the model)."""
    problems = []
    for entry in errata:
        if ('commit' not in entry and entry.get('change') != ident) or entry.get('was') not in targets or \
                not str(entry.get('why', '')).strip():
            problems.append(f'erratum {entry.get("was")} -> {entry.get("is")} matches no trailer of its merge or gives no why')
            continue
        targets = [entry['is'] if target == entry['was'] else target for target in targets]
        targets = [target for target in targets if target]
    return targets, problems


def link_implemented_by(found):
    """D-332: a requirement's `implemented_by` becomes an implements link from each change it names; a change that does
    not exist or is not merged is a problem of the requirement (an error of the model)."""
    for item in list(found.values()):
        if item['type'] != 'REQ':
            continue
        for target in item.get('body', {}).get('implemented_by', []):
            change = found.get(target, {})
            if change.get('type') == 'CHG' and change.get('state') in ('merged', 'deployed'):
                change['links'].append({'type': 'implements', 'target': item['id'], 'source': 'requirement'})
            else:
                item.setdefault('problems', []).append(f'implemented_by {target}, which is not a merged change')


VALIDATIONS = 'config/validation/VAL-*.json'


def read_problem(root):
    """The problem space, leap 1 (D-348): NC, UDE, CAUSE, CONFLICT, INJ and ST of config/problem/ (problem_space)."""
    return problem_space.read(root, _declared, _thresholds)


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


def refresh_runs(found, root):
    """Before a measure (the CLI's, never check's or the gate's): each run-durations snapshot of a workflow GitHub's
    check runs hold (runs.CHECKS) is rebuilt from them when it is a day old (runs.refresh), so VAL-gate-60s /
    NC-gate-time does not go stale with no hand. Offline it keeps the recorded snapshot. The workflows whose snapshot
    was rewritten."""
    import runs
    done, seen = [], set()
    for item in found.values():
        measure = (item.get('body') or {}).get('measure') or {}
        workflow = measure.get('workflow')
        if (item['type'] not in ('VAL', 'NC') or measure.get('kind') != 'run-durations'
                or workflow not in runs.CHECKS or workflow in seen):
            continue
        seen.add(workflow)
        before = (runs.read(root, workflow) or {}).get('at')
        if (runs.refresh(root, workflow) or {}).get('at') != before:
            done.append(workflow)
    return done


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


def validation_measure(found):
    """The validation system's own measure: validations by state, needs with a validation met, and diagnostic
    run-duration distributions (report only; acceptance stays p100, D-337)."""
    into = incoming(found)
    by_state = {}
    for item in found.values():
        if item['type'] == 'VAL':
            by_state[item['state']] = by_state.get(item['state'], 0) + 1
    needs = [item for item in found.values() if item['type'] == 'NEED']
    met = sum(1 for item in needs if any(kind == 'validates' and found.get(source, {}).get('state') == 'met'
                                         for kind, source in into.get(item['id'], [])))
    distributions = {item['id']: item['distribution']
                     for item in sorted(found.values(), key=lambda item: item['id'])
                     if item['type'] == 'VAL' and item.get('distribution')}
    return {'by_state': dict(sorted(by_state.items())), 'needs': len(needs), 'needs_met': met,
            **({'distributions': distributions} if distributions else {})}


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


ARCHITECTURE = 'config/architecture/ARC-*.json'
ARCHITECTURE_IMPORTS = 'config/architecture/imports/*.json'
CAPABILITIES = 'docs/capabilities/CAP-*.md'
CAPABILITY_STATE = {'requested': 'proposed', 'approved': 'active', 'done': 'active'}
ADRS = 'docs/adr/ADR-*.md'
ADR_PROOF = re.compile(r'^Proof:\s*(.+)$', re.MULTILINE)
ADR_STATUS = re.compile(r'Status:\s*(proposed|accepted|rejected|deprecated|superseded)\b(?:\s+by\s+\[?((?:D|ADR)-[0-9]+))?', re.IGNORECASE)
ADR_STATE = {'rejected': 'deprecated'}


def read_architecture(root):
    """Architecture elements (ARC): the files of config/architecture/ (satisfies and depends-on links), and the
    capabilities of docs/capabilities/ read where they are, through config/architecture/imports/capabilities.json."""
    root = Path(root)
    found = _declared(root, ARCHITECTURE, 'architecture.v1.json', 'ARC', lambda body: [
        *({'type': 'satisfies', 'target': target} for target in body.get('satisfies', [])),
        *({'type': 'depends-on', 'target': target} for target in body.get('depends_on', []))])
    for item in found:
        item.setdefault('body', {})
    imports = root / ARCHITECTURE_IMPORTS.replace('*', 'capabilities')
    declared = _read_json(imports) if imports.is_file() else {}
    problems = list(json_schema.validate(_read_json(root / CONTRACTS_DIR / 'architecture-import.v1.json'), declared)) if declared else []
    for path in sorted(root.glob(CAPABILITIES)):
        text = path.read_text()
        number = re.match(r'(CAP-[0-9]+)', path.stem).group(1)
        status = re.search(r'^status:\s*([a-z]+)', text, re.MULTILINE)
        own = declared.get('overrides', {}).get(number, {})
        state = own.get('state', CAPABILITY_STATE.get(status.group(1) if status else '', 'proposed'))
        links = [{'type': 'satisfies', 'target': target} for target in declared.get('satisfies', {}).get(number, [])]
        item = _obj(f'ARC-cap-{number[len("CAP-"):]}', 'ARC', state, path.relative_to(root).as_posix(), text, links)
        item.update(source_id=path.relative_to(root).as_posix(),
                    body={'kind': 'capability', 'statement': text.split('\n', 1)[0].lstrip('# '),
                          **({'retired_by': own['retired_by']} if own.get('retired_by') else {})})
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


def read_adrs(root):
    """Architecture decision records as decisions (D): the state is the MADR status the record states (proposed,
    accepted, deprecated, superseded; rejected reads as deprecated); `superseded by X` becomes a supersedes link on X,
    and `deprecated by D-NNN` the decision that retired it. A `Proof:` line of the head is read as a row's Proof cell
    (row_proof): an accepted record is verified by the tests it names when every one exists (D-335)."""
    root = Path(root)
    found, index = [], {}
    for path in sorted(root.glob(ADRS)):
        text = path.read_text()
        ident = re.match(r'(ADR-[0-9]+)', path.stem).group(1)
        head = '\n'.join(text.splitlines()[:len('0123456789')])
        status = ADR_STATUS.search(head)
        state = ADR_STATE.get(status.group(1).lower(), status.group(1).lower()) if status else 'proposed'
        by = status.group(2) if status else None
        item = _obj(ident, 'D', state, path.relative_to(root).as_posix(), text)
        item['body'] = {'adr': True, **({'retired_by': by} if by and state == 'deprecated' else {})}
        found.append(item)
        cell = ADR_PROOF.search(head)
        if cell:
            proof = row_proof(root, cell.group(1), index)
            item['proof'] = {key: proof[key] for key in ('outcome', 'missing', 'outside')}
            item['proof_cases'] = proof['cases']
            if state == 'accepted' and proof['outcome'] == 'proven':
                found += [{'id': f'TEST:{name}', 'type': 'TEST', 'state': 'active', 'source': name, 'claimed': True,
                           'fingerprint': None, 'links': [{'type': 'verifies', 'target': ident}]} for name in proof['files']]
        if by and state == 'superseded':
            found.append({'id': by, 'type': 'D', 'state': 'accepted', 'source': '', 'fingerprint': None, 'claimed': True,
                          'links': [{'type': 'supersedes', 'target': ident}]})
    return found


def layer_errors(found):
    """An architecture element may declare a dependency on its own layer or a lower one (D-322), and the declared
    dependency graph between elements must be acyclic; an upward edge or a cycle (even within the same layer) is a
    defect to break, never accepted by declaring it."""
    layers = {id: item['body'].get('layer') for id, item in found.items() if item['type'] == 'ARC' and 'body' in item}
    errors = [f'{id}: depends on {link["target"]} of a higher layer ({layers[link["target"]]} > {layers[id]}); break the '
              f'dependency instead of declaring it (D-322)'
              for id in sorted(layers) for link in found[id]['links']
              if link['type'] == 'depends-on' and layers[id] is not None and layers.get(link['target']) is not None
              and layers[link['target']] > layers[id]]
    graph = {id: sorted({link['target'] for link in found[id]['links']
                         if link['type'] == 'depends-on' and link['target'] in layers})
             for id in sorted(layers)}
    cycles = set()
    for start in sorted(graph):
        stack = [(start, [start])]
        while stack:
            node, path = stack.pop()
            for nxt in graph[node]:
                if nxt == start:
                    cycles.add(tuple(path))
                elif nxt > start and nxt not in path:
                    stack.append((nxt, [*path, nxt]))
    for cycle in sorted(cycles):
        errors.append(f'{cycle[0]}: dependency cycle {" -> ".join([*cycle, cycle[0]])}; '
                      f'break the cycle instead of declaring it (D-322)')
    return errors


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


def view(found):
    """The component view (C4 level 3) of the engine as a Mermaid flowchart, generated from the model: one node per
    active component, a solid arrow for a convergent dependency, a dashed one for a divergence, a crossed one for an
    absence."""
    model_reflexion = reflexion(found)
    elements = sorted(id for id, item in found.items() if item['type'] == 'ARC' and item['state'] == 'active'
                      and item.get('body', {}).get('kind') == 'component')
    lines = ['flowchart LR']
    lines += [f'  {id.replace("-", "_")}["{found[id].get("body", {}).get("name", id)}"]' for id in elements]
    for arrow, pairs in (('-->', 'convergences'), ('-.->', 'divergences'), ('--x', 'absences')):
        lines += [f'  {start.replace("-", "_")} {arrow} {end.replace("-", "_")}' for start, end in model_reflexion[pairs]]
    return '\n'.join(lines)


def cli_couplings(found, root=ROOT):
    """Cross-component subprocess CLI dependencies (`scripts/<cmd>` via unit_map.cli_requires): pairs, those not
    declared on the source component, and those pointing to a higher layer (D-322)."""
    import unit_map
    import units
    from config import ConfigError
    root = Path(root)
    empty = {'pairs': [], 'undeclared': [], 'upward': []}
    if not (root / 'units').is_dir() or not (root / 'config/registry/units.json').is_file():
        return empty
    try:
        cli_deps = unit_map.cli_requires(root, unit_map.Code(root, log=''))
    except (units.UnitError, ConfigError):
        return empty
    components = {id: item['body'].get('layer') for id, item in found.items()
                  if item['type'] == 'ARC' and item.get('body', {}).get('kind') == 'component'}
    realized = {id.removeprefix('UNIT:'): [link['target'] for link in item['links']
                                           if link['type'] == 'realizes' and link['target'] in components]
                for id, item in found.items() if item['type'] == 'UNIT'}
    declared = {(id, link['target']) for id, item in found.items() if item['type'] == 'ARC'
                for link in item['links'] if link['type'] == 'depends-on'}
    pairs = set()
    for src_unit, targets in cli_deps.items():
        for dst_unit in targets:
            pairs |= {(src, dst) for src in realized.get(src_unit, ())
                      for dst in realized.get(dst_unit, ()) if src != dst}
    upward = sorted((src, dst) for src, dst in pairs
                    if components.get(src) is not None and components.get(dst) is not None
                    and components[dst] > components[src])
    return {'pairs': sorted(pairs), 'undeclared': sorted(pairs - declared), 'upward': upward}


def architecture_measure(found, root=ROOT):
    """The architecture system's own measure: active elements by kind, those that satisfy a requirement, those a
    unit realizes, the units that realize an element, active contracts, CLI couplings, and the ADRs by state."""
    into = incoming(found)
    elements = [item for item in found.values() if item['type'] == 'ARC' and item['state'] in ('proposed', 'active')]
    contracts = [item for item in found.values() if item['type'] == 'CON' and item['state'] in ('proposed', 'active')]
    by_kind = {}
    for item in elements:
        kind = item.get('body', {}).get('kind', '?')
        by_kind[kind] = by_kind.get(kind, 0) + 1
    units = [item for item in found.values() if item['type'] == 'UNIT' and item['state'] == 'active']
    adrs = {}
    for item in found.values():
        if item.get('body', {}).get('adr'):
            adrs[item['state']] = adrs.get(item['state'], 0) + 1
    return {
        'elements': len(elements), 'by_kind': dict(sorted(by_kind.items())),
        'satisfying': sum(1 for item in elements if any(link['type'] == 'satisfies' for link in item['links'])),
        'realized': sum(1 for item in elements if any(kind == 'realizes' for kind, _ in into.get(item['id'], []))),
        'units_realizing': sum(1 for item in units if any(link['type'] == 'realizes' for link in item['links'])),
        'units': len(units), 'contracts': len(contracts), 'adrs': dict(sorted(adrs.items())),
        'reflexion': reflexion_share(found),
        'cli': cli_couplings(found, root),
    }


def reflexion_share(found):
    model_reflexion = reflexion(found)
    counts = {name: len(pairs) for name, pairs in model_reflexion.items()}
    total = sum(counts.values())
    return {**counts, 'share': counts['convergences'] / total if total else 0}


def decisions_measure(found, root=ROOT):
    """The decisions system's own measure: decisions by state, the accepted ones proven by a test with a passing VERD
    on HEAD (`proven`), those linked to an existing test (`with_test`), those naming an existing case (`with_case`), the
    decision records edited after the commit that wrote them (an accepted decision changes by a new one that supersedes
    it), and the accepted rows of DECISIONS.md by what their Proof cell proves (row_proof), when there are any."""
    into = incoming(found)
    decisions = [item for item in found.values() if item['type'] == 'D' and item.get('fingerprint') is not None]
    by_state = {}
    for item in decisions:
        by_state[item['state']] = by_state.get(item['state'], 0) + 1
    accepted = [item for item in decisions if item['state'] == 'accepted']

    def has_pass_verd(test_id):
        return any(kind == 'evidences' and found.get(source, {}).get('type') == 'VERD'
                   and found[source].get('state') == 'pass' and found[source].get('fingerprint') is not None
                   for kind, source in into.get(test_id, []))

    def verifying_tests(item):
        return [source for kind, source in into.get(item['id'], [])
                if kind == 'verifies' and found.get(source, {}).get('fingerprint') is not None]

    with_test = sum(1 for item in accepted if verifying_tests(item))
    proven = sum(1 for item in accepted if any(has_pass_verd(test_id) for test_id in verifying_tests(item)))
    with_case = sum(1 for item in accepted
                    if item.get('proof_cases') and (item.get('proof') or {}).get('outcome') == 'proven')
    edited = 0
    for path in sorted(Path(root).glob(DECISION_RECORDS)):
        commits = _git(root, 'log', '--format=%H', '--', path.relative_to(root).as_posix()).split()
        edited += len(commits) > 1
    rows = {}
    for item in accepted:
        if ('proof' in item and not item.get('body', {}).get('adr')
                and not item.get('source', '').startswith('docs/domain/decisions/')):
            rows[item['proof']['outcome']] = rows.get(item['proof']['outcome'], 0) + 1
    return {'by_state': dict(sorted(by_state.items())), 'accepted': len(accepted), 'proven': proven,
            'with_test': with_test, 'with_case': with_case, 'edited_records': edited,
            **({'table_proofs': dict(sorted(rows.items()))} if rows else {})}


def knowledge_measure(found, radius='high'):
    """The knowledge system's own measure: the premises, the high-blast ones not confirmed or validated, the refuted
    ones still assumed by an active object, and the lessons by state."""
    into = incoming(found)
    settled = ('confirmed', 'validated')
    premises_found = [item for item in found.values() if item['type'] == 'P']
    lessons_found = [item for item in found.values() if item['type'] == 'LESSON']
    return {
        'premises': len(premises_found),
        'high_unsettled': sum(1 for item in premises_found if item['body'].get('radius') == radius
                              and item['state'] not in settled + ('refuted',)),
        'refuted_assumed': sum(1 for item in premises_found if item['state'] == 'refuted'
                               and any(kind == 'assumes' and not broken_by_injection(found, source, item['id'])
                                       for kind, source in into.get(item['id'], []))),
        'lessons': len(lessons_found),
        'lessons_open': sum(1 for item in lessons_found if item['state'] == 'open'),
        'lessons_applied': sum(1 for item in lessons_found if item['state'] == 'applied'),
        'lessons_retired': sum(1 for item in lessons_found if item['state'] == 'retired'),
    }


def broken_by_injection(found, source, premise):
    """D-348: a conflict cloud keeps the premise under its arrow as the explanation of why its core cause persisted;
    once a chosen injection invalidates that premise and it is refuted, the cloud no longer assumes it, it records
    it (TOC: the injection breaks the assumption). Any other object that assumes a refuted premise still does."""
    return (found.get(source) or {}).get('type') == 'CONFLICT' and any(
        item['type'] == 'INJ' and item['state'] == 'chosen' and premise in (item.get('body') or {}).get('invalidates', [])
        for item in found.values())


def read_suppliers(root):
    """Suppliers (SUP), one file each (config/supply/suppliers/, PADRAO-DEV F7c)."""
    return _declared(Path(root), 'config/supply/suppliers/SUP-*.json', 'supplier.v1.json', 'SUP', lambda body: [])


def read_dependencies(root):
    """Third-party components (DEP), derived from the files that pin them (scripts/lib/supply.py): a lockfile, a pip
    file, the toolchain manifest, a workflow. Supplied-by its supplier; state vulnerable while an advisory affects it."""
    import supply
    ecosystems, tools = supply.suppliers_of(root)
    snapshot = supply.read_snapshot(root) or {'advisories': []}
    granted, today = supply.exemptions(root), utc_today()
    hit = {(advisory.get('ecosystem', 'npm'), advisory['package'], version) for advisory in snapshot['advisories']
           if supply.advisory_state(advisory, granted.get(advisory['id']), today) == 'affecting'
           for version in advisory['versions']}
    found = []
    for entry in supply.dependencies(root):
        ident = supply.dep_id(entry['ecosystem'], entry['name'], entry['version'])
        owner = supply.supplier(entry, ecosystems, tools)
        state = 'vulnerable' if (entry['ecosystem'], entry['name'], entry['version']) in hit else (
            'in-use' if entry['pinned'] else 'unpinned')
        item = _obj(ident, 'DEP', state, entry['sources'][0], json.dumps(entry, sort_keys=True),
                    [{'type': 'supplied-by', 'target': owner}] if owner else [])
        item['body'] = entry
        found.append(item)
    return found


def read_advisories(root):
    """Advisories (ADV) of the audit snapshot (config/supply/advisories.json): affecting, or exempted while an exemption
    with a reason and a deadline holds; each affects the DEPs of its package and versions."""
    import supply
    snapshot = supply.read_snapshot(root)
    if snapshot is None:
        return []
    granted, today = supply.exemptions(root), utc_today()
    found = []
    for advisory in snapshot['advisories']:
        ecosystem = advisory.get('ecosystem', 'npm')
        links = [{'type': 'affects', 'target': supply.dep_id(ecosystem, advisory['package'], version)}
                 for version in advisory['versions']]
        exempt = granted.get(advisory['id']) or {}
        links += [{'type': 'authorized-by', 'target': exempt['authorized_by']}] if exempt.get('authorized_by') else []
        item = _obj(advisory['id'], 'ADV', supply.advisory_state(advisory, exempt, today),
                    supply.SNAPSHOT, json.dumps(advisory, sort_keys=True), links)
        item['body'] = advisory
        found.append(item)
    return found


SUPPLIER_INACTIVE = {'SUP': ('retired',), 'DEP': ('removed',), 'REQ': ('superseded', 'obsolete')}


def supply_findings(found):
    """Warnings of the suppliers (SUP, D-320, D-335, D-362): an active account with neither an active `budget`
    requirement nor an owner-approved `no_budget_by` decision (scope='money'), one carrying both, and an active
    registry or platform that supplies nothing (no component or data store is supplied by it): retire it."""
    def live(id):
        item = found.get(id, {})
        return item.get('fingerprint') is not None and item['state'] not in SUPPLIER_INACTIVE.get(item['type'], ())
    supplied = {link['target'] for item in found.values() if item['type'] in ('DEP', 'DATA') and live(item['id'])
                for link in item['links'] if link['type'] == 'supplied-by'}
    warnings = []
    for item in found.values():
        body = item.get('body', {})
        if item['type'] != 'SUP' or 'kind' not in body or item['state'] != 'active':
            continue
        if body['kind'] == 'account':
            budget, exempt = body.get('budget'), body.get('no_budget_by')
            if budget and exempt:
                warnings.append(f'{item["id"]}: carries both budget {budget} and no_budget_by {exempt}')
            elif exempt:
                if not independently_approved(found.get(exempt), scope='money'):
                    warnings.append(f'{item["id"]}: its no_budget_by {exempt} is not an owner-approved accepted decision')
            elif not budget:
                warnings.append(f'{item["id"]}: an account with no budget requirement its spend is measured against')
            elif not (found.get(budget, {}).get('type') == 'REQ' and live(budget)):
                warnings.append(f'{item["id"]}: its budget {budget} is no active requirement')
        if body['kind'] != 'account' and item['id'] not in supplied:
            warnings.append(f'{item["id"]}: a {body["kind"]} nothing is supplied by; retire it')
    return warnings


def registered(body):
    """Whether a store of personal data records its processing: every personal field in a `processing` entry (each
    with purpose, legal basis and retention), or one purpose, legal basis and retention for the whole store."""
    if body.get('processing'):
        covered = {field for entry in body['processing'] for field in entry['fields']}
        return set(body.get('personal_fields', [])) <= covered
    return all(body.get(field) for field in ('purpose', 'legal_basis', 'retention'))


def data_state(body, today, max_days):
    """A data store's state: unregistered (personal data without purpose, legal basis and retention) first, then
    unprotected (no backup), regenerable, unverified (no restore verified within max_days) or protected."""
    from datetime import date
    if body['personal'] and not registered(body):
        return 'unregistered'
    method = body['backup']['method']
    if method == 'none':
        return 'unprotected'
    if method == 'regenerable':
        return 'regenerable'
    verified = body['backup'].get('last_restore_verified')
    if not verified or (date.fromisoformat(today) - date.fromisoformat(verified)).days > max_days:
        return 'unverified'
    return 'protected'


def read_data(root):
    """Data stores (DATA, the Operation system), one file each (config/operation/data/); the state is derived."""
    import config
    found = _declared(Path(root), 'config/operation/data/DATA-*.json', 'data.v1.json', 'DATA',
                      lambda body: [{'type': 'supplied-by', 'target': body['supplier']}] if body.get('supplier') else [])
    today, max_days = utc_today(), config.get('operation.restore_max_days', ROOT)
    for item in found:
        if 'body' in item:
            item['state'] = data_state(item['body'], today, max_days)
    return found


def request_state(body, today):
    if body.get('answered'):
        return 'answered' if body['answered'] <= body['due'] else 'answered-late'
    return 'overdue' if today > body['due'] else 'open'


def read_requests(root):
    """Data subject requests (REQUEST, the Operation system), one file each (config/operation/requests/)."""
    found = _declared(Path(root), 'config/operation/requests/REQUEST-*.json', 'request.v1.json', 'REQUEST',
                      lambda body: [{'type': 'concerns', 'target': target} for target in body.get('data', [])])
    today = utc_today()
    for item in found:
        if 'body' in item:
            item['state'] = request_state(item['body'], today)
    return found


def read_risks(root):
    """Security risks (RISK, the Segurança system), one file each (config/security/risks/); the state is the risk
    process's own record: an owner's acceptance is a decision, never derived."""
    return _declared(Path(root), 'config/security/risks/RISK-*.json', 'risk.v1.json', 'RISK',
                     lambda body: [{'type': 'threatens', 'target': asset} for asset in body['assets']])


OPERATION_RELATIONS = 'scripts/lib/operation_relations.json'
INERT_STD_STATES = ('dormant', 'draft', 'replaced')
INERT_REQ_STATES = ('draft', 'superseded', 'obsolete')
INERT_DATA_STATES = ('unregistered', 'unprotected', 'unverified')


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


def _called_in_ast(tree, name, excluded=()):
    """Whether an AST calls `name` (as Name or Attribute) outside any excluded function definition."""
    import ast
    excluded_set = set(excluded)

    def walk(node):
        if node in excluded_set:
            return False
        if isinstance(node, ast.Call):
            callee = node.func
            if (isinstance(callee, ast.Name) and callee.id == name) or (
                    isinstance(callee, ast.Attribute) and callee.attr == name):
                return True
        return any(walk(child) for child in ast.iter_child_nodes(node))

    return walk(tree)


def function_check_issue(rule, root):
    """D-352: reason a function-checked STD rule is absent or unexercised in `root`, else None.
    Verifies both that `<file>:<fn>` is defined (`def <fn>`) and that live non-test code calls `<fn>`
    outside its own definition."""
    if root is None:
        return None
    check_ = (rule or {}).get('check') or {}
    if check_.get('kind') != 'function':
        return None
    ref = check_.get('ref', '')
    if ':' not in ref:
        return f'function check ref {ref!r} is malformed'
    rel_path, fn_name = ref.split(':', 1)
    root_path = Path(root)
    target = root_path / rel_path
    if not target.is_file():
        return f'function {ref} is not present (file missing)'
    import ast
    try:
        tree = ast.parse(target.read_text())
    except (OSError, SyntaxError):
        return f'function {ref} is unreadable'
    defs = [node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == fn_name]
    if not defs:
        return f'function {ref} is not present'
    if _called_in_ast(tree, fn_name, defs):
        return None
    lib_dir = root_path / 'scripts' / 'lib'
    if lib_dir.is_dir():
        for other in sorted(lib_dir.glob('*.py')):
            if other.resolve() == target.resolve():
                continue
            try:
                other_tree = ast.parse(other.read_text())
            except (OSError, SyntaxError):
                continue
            if _called_in_ast(other_tree, fn_name):
                return None
    return f'function {ref} is not exercised in live code'


def control_target_issue(target, found, unexercised=frozenset(), root=None):
    """Reason a CTRL implemented_by target is inert (missing, inactive, non-executable, absent or unexercised), else None."""
    if not isinstance(found, dict):
        return None if target in found else 'does not exist'
    item = found.get(target)
    if item is None or item.get('fingerprint') is None:
        return 'does not exist'
    kind, state = item['type'], item.get('state')
    if kind == 'STD':
        if state in INERT_STD_STATES:
            return f'rule is {state}'
        if (item.get('rule') or {}).get('check', {}).get('kind') == 'judgment':
            return 'rule check is judgment (not executable)'
        if target in unexercised:
            return 'rule is not exercised in the live flow'
        issue = function_check_issue(item.get('rule'), root)
        if issue is not None:
            return issue
    elif kind == 'TEST' and state != 'active':
        return f'test is {state}'
    elif kind == 'REQ' and state in INERT_REQ_STATES:
        return f'requirement is {state}'
    elif kind == 'CHK' and state != 'required':
        return f'check is {state}, not required'
    elif kind == 'DATA' and state in INERT_DATA_STATES:
        return f'data store is {state}'
    return None


def control_state(body, found, unexercised=frozenset(), root=None):
    """not-applicable with its reason; gap when coverage is omitted or nothing active implements it; partial when
    coverage is partial or any implemented_by target is inert; implemented only with explicit full coverage and
    every implemented_by target active, present and exercised."""
    if not body['applicable']:
        return 'not-applicable'
    coverage = body.get('coverage')
    if coverage not in ('full', 'partial'):
        return 'gap'
    targets = body.get('implemented_by', [])
    issues = [control_target_issue(target, found, unexercised, root) for target in targets]
    if not any(issue is None for issue in issues):
        return 'gap'
    if coverage == 'full' and any(issue is not None for issue in issues):
        return 'partial'
    return 'implemented' if coverage == 'full' else 'partial'


def read_controls(root):
    """Security controls (CTRL), one file each (config/security/controls/), with their applicability; the state is
    derived once every object is known (derive_controls)."""
    return _declared(Path(root), 'config/security/controls/CTRL-*.json', 'control.v1.json', 'CTRL',
                     lambda body: [{'type': 'implemented-by', 'target': target} for target in body.get('implemented_by', [])])


def derive_controls(found, root=None):
    unexercised = unexercised_rules(found, root)
    for item in found.values():
        if item['type'] == 'CTRL' and 'body' in item:
            item['state'] = control_state(item['body'], found, unexercised, root)


def security_findings(found, root=None, today=None):
    """Warnings of the Segurança system: applicable controls without explicit coverage or citing inert
    (dormant, draft, replaced, judgment, missing or unexercised) controls, and active risks missing or past review_by
    or treated/accepted without residual_accepted_by."""
    today = today or utc_today()
    unexercised = unexercised_rules(found, root)
    warnings = []
    for item in sorted(found.values(), key=lambda entry: entry['id']):
        body = item.get('body', {})
        if item['type'] == 'CTRL' and body.get('applicable'):
            if body.get('coverage') not in ('full', 'partial'):
                warnings.append(f'{item["id"]}: applicable control omits explicit coverage (full or partial)')
            for target in body.get('implemented_by', []):
                issue = control_target_issue(target, found, unexercised, root)
                if issue is not None:
                    warnings.append(f'{item["id"]}: implemented_by {target} is inert ({issue})')
        elif item['type'] == 'RISK' and item.get('state') != 'closed' and body:
            review_by = body.get('review_by')
            if not review_by:
                warnings.append(f'{item["id"]}: active risk has no review_by date')
            elif review_by < today:
                warnings.append(f'{item["id"]}: review_by {review_by} has passed')
            if item['state'] in ('treated', 'accepted') and not (body.get('residual_accepted_by') or '').strip():
                warnings.append(f'{item["id"]}: {item["state"]} risk has no residual_accepted_by')
    return warnings


def vuln_state(body, today, deadlines):
    """verified, fixed, accepted while a decision accepts it with a reason until a date not yet passed (D-336), overdue
    past the bug bar's deadline, else open. Only fixed, verified and accepted are conformant: the deadline is the alarm
    that a fix is late, not a licence to stay open."""
    from datetime import date, timedelta
    if body.get('fixed'):
        return 'verified' if body.get('verified_by') else 'fixed'
    if body.get('accepted_until', '') >= today and body.get('reason') and body.get('accepted_by'):
        return 'accepted'
    due = date.fromisoformat(body['found']) + timedelta(days=deadlines[body['severity']])
    return 'overdue' if date.fromisoformat(today) > due else 'open'


def read_vulns(root):
    """Vulnerabilities of the repository's own code (VULN), one file each (config/security/vulns/)."""
    import config
    found = _declared(Path(root), 'config/security/vulns/VULN-*.json', 'vuln.v1.json', 'VULN',
                      lambda body: [{'type': 'threatens', 'target': target} for target in body['in']]
                      + ([{'type': 'authorized-by', 'target': body['accepted_by']}] if body.get('accepted_by') else []))
    today = utc_today()
    deadlines = {'critical': config.get('security.vuln_critical_days', ROOT), 'high': config.get('security.vuln_high_days', ROOT),
                 'moderate': config.get('security.vuln_moderate_days', ROOT), 'low': config.get('security.vuln_low_days', ROOT)}
    for item in found:
        if 'body' in item:
            item['state'] = vuln_state(item['body'], today, deadlines)
    return found


THREATS = 'config/security/threats/THREAT-*.json'
STAMP_GLOBS = (THREATS, REQUIREMENTS, ARCHITECTURE)


def read_threats(root):
    """Threat models (THREAT), one file each (config/security/threats/): reviewed once a review date is recorded."""
    found = _declared(Path(root), THREATS, 'threat.v1.json', 'THREAT',
                      lambda body: [{'type': 'models', 'target': body['models']}])
    for item in found:
        if 'body' in item:
            item['state'] = 'reviewed' if item['body'].get('reviewed') else 'written'
    return found


def stamp(root=ROOT, check_only=False, found=None):
    """Record each linked target's current fingerprint in `target_fingerprints` on THREAT, REQ, and ARC JSON files.
    Returns the sorted relative paths of files updated (or needing an update when check_only=True). Converges in one
    pass because body_fingerprint excludes `target_fingerprints`."""
    root = Path(root)
    found = found if found is not None else objects(root)
    changed = []
    for pattern in STAMP_GLOBS:
        for path in sorted(root.glob(pattern)):
            rel = path.relative_to(root).as_posix()
            body = _read_json(path)
            if not isinstance(body, dict) or not isinstance(body.get('id'), str):
                continue
            item = found.get(body['id'])
            if item is None:
                continue
            stamps = {}
            for link in item.get('links', ()):
                target = found.get(link['target'])
                if target is not None and target.get('fingerprint') is not None:
                    stamps[link['target']] = target['fingerprint']
            stamps = dict(sorted(stamps.items()))
            current = body.get('target_fingerprints')
            if stamps:
                if current == stamps:
                    continue
                updated = {**body, 'target_fingerprints': stamps}
            else:
                if 'target_fingerprints' not in body:
                    continue
                updated = {key: value for key, value in body.items() if key != 'target_fingerprints'}
            changed.append(rel)
            if not check_only:
                path.write_text(json.dumps(updated, indent=len('  '), ensure_ascii=False) + '\n')
    return changed


def read_checks(root):
    """Checks the merge queue requires (CHK, the Configuration system), derived from the workflows and the rulesets
    (scripts/lib/queue_checks.py): staged, installed or required. What queue_checks refuses of a check (required with no
    installed job that runs it, an installed workflow that differs from its staged copy) is a problem of that check."""
    import queue_checks
    refusals = queue_checks.check(root)
    found = []
    for entry in queue_checks.checks(root):
        source = (f'{queue_checks.INSTALLED}/{entry["workflow"]}' if entry['installed'] else
                  f'{queue_checks.STAGED}/{entry["workflow"]}' if entry['workflow'] else entry['required_by'])
        item = _obj(queue_checks.check_id(entry['name']), 'CHK', entry['state'], source, json.dumps(entry, sort_keys=True))
        item['body'] = entry
        mine = (f'check {entry["name"]}: ',) + ((f'{queue_checks.INSTALLED}/{entry["workflow"]}: ',)
                                                 if entry['workflow'] else ())
        problems = [error.split(': ', 1)[1] for error in refusals if error.startswith(mine)]
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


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


PHASE_ITEM = re.compile(r'^[0-9]+\. \*\*(F[0-9]+[a-z])\b([^*]*)\*\*(.*)$', re.MULTILINE)  # a Padrão v8 phase plan item
PHASE_TITLE = re.compile(r'^# (.+)$', re.MULTILINE)
PHASE_ITEM_NAME = re.compile(r'\b(F[0-9]+[a-z])\b')
QUEUE_FILE = 'docs/programs/vazao/fila.md'  # lane.QUEUE: its active table starts with `| # |`


def _work(id, state, source, body):
    item = _obj(id, 'WORK', state, source, json.dumps(body, sort_keys=True))
    item['body'] = body
    return item


def _queue_rows(text):
    """[(unit, scope)] of the queue's active table (the one whose header starts with `| # |`; lane.queue_rows)."""
    rows, header = [], None
    for line in text.splitlines():
        if line.startswith('| # |'):
            header = [cell.strip() for cell in line.strip('|').split('|')]
            continue
        if header is None:
            continue
        if not line.startswith('|'):
            break
        cells = [cell.strip() for cell in line.strip('|').split('|')]
        if cells and cells[0] and not set(cells[0]) <= {'-'}:
            rows.append((cells[0], dict(zip(header, cells))))
    return rows


def read_work(root):
    """Work items (WORK, the Work system), read from what already plans the work: every program folder under
    coordinator.programs_dir (the template excluded), the units of its plan (the coordinator.plan_fence block of
    plan.md), the numbered items of its phases (`N. **F7e, ...**`, Padrão v8) and the open rows of the queue
    (docs/programs/vazao/fila.md). Each body says what the item delivers (a unit's done criteria, an item's text, a row's
    scope). A unit is delivered when its plan records its PR; a phase item when a merge on HEAD names it
    (derive_work); the rest are queued. A plan that does not parse is a problem of its program."""
    import config
    root = Path(root)
    folder = root / config.get('coordinator.programs_dir')
    template, plan_file, fence = (config.get(f'coordinator.{key}') for key in ('template_dir', 'plan_file', 'plan_fence'))
    archive_schema_path = root / CONTRACTS_DIR / 'program-archive.v1.json'
    archive_schema = _read_json(archive_schema_path) if archive_schema_path.is_file() else None
    found = []
    for program in sorted(path for path in folder.iterdir() if path.is_dir() and path.name != template) if folder.is_dir() else ():
        items, problems = [], []
        plan = program / plan_file
        if plan.is_file():
            block = re.search(r'^```' + re.escape(fence) + r'[ \t]*\n(.*?)^```[ \t]*$', plan.read_text(), re.M | re.S)
            try:
                units = json.loads(block.group(1))['units'] if block else []
            except (ValueError, KeyError, TypeError) as error:
                units, problems = [], [f'{plan.name}: its {fence} block does not parse ({error})']
            for unit in units if isinstance(units, list) else ():
                if not isinstance(unit, dict) or 'id' not in unit:
                    continue
                items.append(_work(f'WORK-{program.name}-{unit["id"]}', 'delivered' if unit.get('pr') else 'queued',
                                   plan.relative_to(root).as_posix(),
                                   {'program': program.name, 'kind': 'unit', 'title': unit.get('title', ''),
                                    'delivers': bool(unit.get('done')), 'pr': unit.get('pr')}))
        for phase in sorted((program / 'phases').glob('*.md')):
            text = phase.read_text()
            listed = PHASE_ITEM.findall(text)
            for short, named, rest in listed:
                said = ' '.join(part.strip(' ,:') for part in (named, rest) if part.strip(' ,:'))
                items.append(_work(f'WORK-{program.name}-{short}', 'queued', phase.relative_to(root).as_posix(),
                                   {'program': program.name, 'kind': 'phase-item', 'short': short,
                                    'delivers': bool(said), 'text': said}))
            if not listed:  # a phase that lists no items is one item itself, its title what it delivers
                title = PHASE_TITLE.search(text)
                items.append(_work(f'WORK-{program.name}-{phase.stem}', 'queued', phase.relative_to(root).as_posix(),
                                   {'program': program.name, 'kind': 'phase', 'delivers': bool(title),
                                    'text': title.group(1) if title else ''}))
        queue = root / QUEUE_FILE
        if queue.parent == program and queue.is_file():
            for unit, row in _queue_rows(queue.read_text()):
                items.append(_work(f'WORK-{program.name}-{unit}', 'queued', QUEUE_FILE,
                                   {'program': program.name, 'kind': 'queue-row',
                                    'delivers': bool(row.get('Escopo (arquivos)') or row.get('Valor'))}))
        archived = None
        archive_path = program / 'archived.json'
        if archive_path.is_file():
            try:
                archive_body = _read_json(archive_path)
            except ValueError as error:
                problems.append(f'{archive_path.name}: does not parse ({error})')
                archive_body = None
            if archive_body is not None:
                broken = list(json_schema.validate(archive_schema, archive_body)) if archive_schema else []
                if broken:
                    problems += [f'{archive_path.name}: {problem}' for problem in broken]
                else:
                    archived = archive_body
                    for child in items:
                        child['body']['archived'] = True
                        if child['state'] != 'delivered':
                            child['state'] = 'archived'
        program_body = {'program': program.name, 'kind': 'program', 'delivers': bool(items)}
        if archived is not None:
            program_body['archived'] = True
            program_body['archived_by'] = archived['archived_by']
        program_item = _work(f'WORK-program-{program.name}', 'archived' if archived is not None else 'queued',
                             program.relative_to(root).as_posix(), program_body)
        if problems:
            program_item['problems'] = problems
        found += [program_item, *items]
    return found


def derive_work(found):
    """A merge that names a phase item (its PR title or a commit subject, `F7d`) tracks it, and the item is delivered;
    a name two programs share links nothing. A program is delivered when every item is, in progress when some are; an
    archived program stays archived."""
    phase_items = {}
    for id, item in found.items():
        if item['type'] == 'WORK' and (item.get('body') or {}).get('kind') == 'phase-item':
            phase_items.setdefault(item['body']['short'], []).append(id)
    for id, item in found.items():
        if item['type'] != 'CHG':
            continue
        for name in (item.get('body') or {}).get('names', []):
            if len(phase_items.get(name, [])) == 1:
                item['links'].append({'type': 'tracks', 'target': phase_items[name][0]})
                found[phase_items[name][0]]['state'] = 'delivered'
    programs = {}
    for item in found.values():
        if item['type'] == 'WORK' and item['body']['kind'] != 'program':
            programs.setdefault(item['body']['program'], []).append(item['state'] == 'delivered')
    for item in found.values():
        if item['type'] == 'WORK' and item['body']['kind'] == 'program':
            if item['body'].get('archived'):
                item['state'] = 'archived'
                continue
            done = programs.get(item['body']['program'], [])
            item['state'] = 'delivered' if done and all(done) else 'in-progress' if any(done) else 'queued'


TOOLCHAIN_MANIFEST = 'scripts/cloud/toolchain.json'
REGISTRY_AGGREGATES = 'config/registry/*.json'
SHA256_HEX = re.compile(r'^[0-9a-f]{64}$')
CONTRACTS_GLOB = 'contracts/**/*.json'
LESSON_STATE = {'proposed': 'open', 'applied': 'applied', 'retired': 'retired'}


def read_configs(root):
    """Configuration items (CFG, the Configuration system): toolchain pins in scripts/cloud/toolchain.json (checked for
    valid SHA-256 digests) and registry owner aggregates in config/registry/*.json (checked for shape, ownership and
    regeneration drift against split key files via generate_registry.assemble)."""
    import generate_registry
    root = Path(root)
    found = []
    manifest_path = root / TOOLCHAIN_MANIFEST
    if manifest_path.is_file():
        text = manifest_path.read_text(encoding='utf-8')
        try:
            manifest = json.loads(text)
            if not isinstance(manifest, dict):
                raise ValueError('manifest must be a JSON object')
        except (ValueError, OSError) as error:
            item = _obj('CFG-toolchain', 'CFG', 'active', TOOLCHAIN_MANIFEST, text)
            item['body'] = {'kind': 'toolchain-pin', 'owner': 'engine-env', 'owned': True, 'drifted': False, 'valid': False}
            item['problems'] = [f'unreadable toolchain manifest ({error})']
            found.append(item)
            manifest = {}
        for tool, spec in sorted(manifest.items()):
            problems = []
            sha_map = spec.get('sha256') if isinstance(spec, dict) else None
            if not isinstance(sha_map, dict) or not sha_map:
                problems.append('missing sha256 checksum table')
                versions = []
            else:
                versions = sorted(sha_map)
                for version, arches in sorted(sha_map.items()):
                    if not isinstance(arches, dict) or not arches:
                        problems.append(f'version {version} has no architecture checksums')
                        continue
                    for arch, digest in sorted(arches.items()):
                        if not isinstance(digest, str) or not SHA256_HEX.match(digest):
                            problems.append(f'version {version} ({arch}) has invalid sha256 digest')
            item = _obj(f'CFG-toolchain-{_slug(tool)}', 'CFG', 'active', TOOLCHAIN_MANIFEST,
                        json.dumps({tool: spec}, sort_keys=True))
            item['body'] = {'kind': 'toolchain-pin', 'owner': 'engine-env', 'owned': True,
                            'drifted': False, 'valid': not problems, 'versions': versions}
            if problems:
                item['problems'] = problems
            found.append(item)
    for path in sorted(root.glob(REGISTRY_AGGREGATES)):
        if not path.is_file():
            continue
        owner = path.stem
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding='utf-8')
        problems, drifted = [], False
        try:
            doc = json.loads(text)
            if not isinstance(doc, dict):
                raise ValueError('aggregate must be a JSON object')
        except ValueError as error:
            doc = {}
            problems.append(f'not valid JSON ({error})')
        declared_owner = doc.get('x-owner') if isinstance(doc.get('x-owner'), str) else ''
        if doc and doc.get('$id') != rel:
            problems.append(f'$id is {doc.get("$id")!r}, not {rel!r}')
        if doc and declared_owner != owner:
            problems.append(f'x-owner is {declared_owner!r}, not {owner!r}')
        props = doc.get('properties') if isinstance(doc.get('properties'), dict) else {}
        if doc and not isinstance(doc.get('properties'), dict):
            problems.append('properties must be an object')
        for key, spec in sorted(props.items()):
            if not isinstance(spec, dict) or not str(spec.get('description', '')).strip():
                problems.append(f'{key} has no description')
        split_header = root / 'config' / 'registry' / owner / generate_registry.HEADER
        if split_header.is_file():
            try:
                expected = generate_registry.assemble(root, owner)
                if text != expected:
                    drifted = True
                    problems.append(f'differs from its key files; run scripts/generate registry')
            except (generate_registry.RegistrySplitError, ValueError, OSError) as error:
                drifted = True
                problems.append(f'cannot assemble from key files ({error})')
        state = ('deprecated' if props and all(isinstance(spec, dict) and spec.get('deprecated') is True
                                               for spec in props.values()) else 'active')
        item = _obj(f'CFG-registry-{owner}', 'CFG', state, rel, text)
        item['body'] = {'kind': 'registry-owner', 'owner': declared_owner, 'owned': bool(declared_owner),
                        'keys': len(props), 'drifted': drifted, 'valid': not problems}
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


def read_contracts(root):
    """Contracts (CON, the Architecture system): every versioned JSON Schema under contracts/, validated with
    schema_compat.check_shape for dialect, $id path identity, naming and schema validity."""
    import schema_compat
    root = Path(root)
    folder = root / 'contracts'
    if not folder.is_dir():
        return []
    cfg_root = root if (root / 'config/registry/contracts.json').is_file() else ROOT
    found = []
    for path in sorted(root.glob(CONTRACTS_GLOB)):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding='utf-8')
        versioned = bool(schema_compat.VERSION.match(rel))
        problems = []
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as error:
            if not versioned:
                continue
            doc = None
            problems.append(f'not JSON ({error.msg})')
        if doc is not None:
            if not isinstance(doc, dict) or (not versioned and '$schema' not in doc):
                continue  # non-schema manifest/lock file (e.g. contracts/events/schemas.lock.json)
            problems += [err.removeprefix(f'{rel}: ') for err in schema_compat.check_shape(cfg_root, rel, doc)]
        state = 'deprecated' if isinstance(doc, dict) and doc.get('deprecated') is True else 'active'
        slug = _slug(rel.removeprefix('contracts/').removesuffix('.json'))
        item = _obj(f'CON-{slug}', 'CON', state, rel, text)
        item['body'] = {'kind': 'schema', 'owner': doc.get('x-owner', '') if isinstance(doc, dict) else '',
                        'version': doc.get('x-schema-version') if isinstance(doc, dict) else None,
                        'valid': not problems}
        if problems:
            item['problems'] = problems
        found.append(item)
    return found


def link_contracts(found, root):
    """Link each live unit to the contracts (CON) whose file path its manifest claims (`provides`)."""
    import units
    from config import ConfigError
    root = Path(root)
    if not (root / 'units').is_dir():
        return
    try:
        units.manifests(root)
    except (units.UnitError, ConfigError):
        return
    for item in found.values():
        if item['type'] != 'CON':
            continue
        for unit_id in units.units_of(item['source'], root):
            holder = found.get(f'UNIT:{unit_id}')
            if holder is not None and holder['state'] == 'active':
                link = {'type': 'provides', 'target': item['id']}
                if link not in holder['links']:
                    holder['links'].append(link)


def read_lessons(root):
    """Lessons (LESSON, the Knowledge system): every record under docs/process/lessons/*.yml, validated through
    scripts/lib/lessons.py (schema, vocabulary and hash-chained audit trail)."""
    import lessons
    root = Path(root)
    folder = lessons.register_dir(root)
    if not folder.is_dir():
        return []
    records, errors = lessons.load(root)
    suffix = lessons.setting('record_suffix')
    reg_dir = lessons.setting('register_dir')
    found, seen_paths = [], set()
    for ident, record in sorted(records.items()):
        rel = f'{reg_dir}/{record["slug"]}{suffix}'
        seen_paths.add(rel)
        path = root / rel
        text = path.read_text(encoding='utf-8') if path.is_file() else ident
        problems = [err.split(': ', 1)[1] if ': ' in err else err for err in errors
                    if err.startswith(f'{rel}: ') or err.startswith(f'{rel} trail ')]
        state = LESSON_STATE.get(record.get('status', ''), record.get('status', ''))
        item = _obj(ident, 'LESSON', state, rel, text)
        item['body'] = {
            'kind': record.get('kind', ''), 'class': record.get('class', ''),
            'owner': record.get('owner', ''), 'owned': bool(str(record.get('owner', '')).strip()),
            'actionable': bool(str(record.get('change', '')).strip()),
            'valid': not problems, 'trail_entries': len(record.get('trail', ())),
            'applied': bool(record.get('applied')),
        }
        if problems:
            item['problems'] = problems
        found.append(item)
    for path in sorted(folder.glob('*' + suffix)):
        rel = path.relative_to(root).as_posix()
        if rel in seen_paths:
            continue
        text = path.read_text(encoding='utf-8', errors='replace')
        problems = [err.split(': ', 1)[1] if ': ' in err else err for err in errors
                    if err.startswith(f'{rel}: ') or err.startswith(f'{rel} trail ') or rel in err]
        item = _obj(f'LESSON:{path.stem}', 'LESSON', 'open', rel, text)
        item['body'] = {'kind': '', 'class': '', 'owner': '', 'owned': False, 'actionable': False,
                        'valid': False, 'trail_entries': 0, 'applied': False}
        item['problems'] = problems or ['failed to load lesson record']
        found.append(item)
    return found


READERS = (read_decisions, read_units, read_tests, read_rules, read_proposals, read_versions, read_tailoring,
           read_intent, read_problem, read_requirements, read_premises, read_lessons, read_changes, read_escapes,
           read_architecture, read_contracts, read_adrs, read_validations, read_suppliers, read_dependencies,
           read_advisories, read_checks, read_configs, read_data, read_requests,
           read_risks, read_controls, read_vulns, read_threats, read_measures, read_work)


def derive_verdicts(found, root, select=None):
    """Verdicts (VERD): the pass state of each script test and site unit/integration test on HEAD, from the recorded
    check runs of main's merges (runs.VERDICTS_FILE, renewed where scripts/model measures; the gate reads the snapshot,
    never the network). For engine script tests (`*.test.sh`), the newest full-suite run on a commit HEAD contains
    judged every script test there; when green, a test the gate's selection would not run again keeps its pass verdict.
    For site tests (`apps/web/**/*.test.ts`, excluding Playwright `e2e/*.spec.ts` which web.yml does not run), the
    newest `web` check run on a merge touching apps/web that HEAD contains, when green and with no diff under apps/web
    to HEAD, evidences each site `.test.ts` test. A red newest run gives no verdict."""
    import runs
    recorded = runs.read_verdicts(root) or {}
    made = []

    def newest_ancestor(items):
        return next((item for item in items
                     if subprocess.run(['git', 'merge-base', '--is-ancestor', item['sha'], 'HEAD'], cwd=root,
                                       capture_output=True).returncode == 0), None)

    green = newest_ancestor(recorded.get('runs', []))
    if green is not None and green.get('conclusion') == 'success':
        paths = _git(root, 'diff', '--name-only', green['sha'], 'HEAD').split()
        if select is None:
            import gate_script_tests
            mapping = gate_script_tests.load(root)
            select = lambda changed: gate_script_tests.select(changed, mapping)[0]  # noqa: E731
        again = set(select(paths)) if paths else set()
        for id, item in sorted(found.items()):
            script = item['source'] if item['type'] == 'TEST' else ''
            if not script.endswith('.test.sh') or script in again or item.get('fingerprint') is None:
                continue
            body = {'sha': green['sha'], 'check': recorded.get('check', runs.VERDICTS_CHECK), 'run': green['id'],
                    'completed': green['completed'], 'test': id}
            verdict = _obj(f'VERD:{script}', 'VERD', 'pass', f'{runs.VERDICTS_FILE} run {green["id"]}',
                           json.dumps(body, sort_keys=True), [{'type': 'evidences', 'target': id}])
            verdict['body'] = body
            made.append(verdict)
    web_green = newest_ancestor(recorded.get('web_runs', []))
    if web_green is not None and web_green.get('conclusion') == 'success':
        web_changed = _git(root, 'diff', '--name-only', web_green['sha'], 'HEAD', '--', runs.WEB_PATH).split()
        if not web_changed:
            web_prefix = f'{runs.WEB_PATH}/'
            for id, item in sorted(found.items()):
                source = item['source'] if item['type'] == 'TEST' else ''
                if not source.startswith(web_prefix) or not source.endswith('.test.ts') or item.get('fingerprint') is None:
                    continue
                body = {'sha': web_green['sha'], 'check': recorded.get('web_check', runs.WEB_CHECK), 'run': web_green['id'],
                        'completed': web_green['completed'], 'test': id}
                verdict = _obj(f'VERD:{source}', 'VERD', 'pass', f'{runs.VERDICTS_FILE} run {web_green["id"]}',
                               json.dumps(body, sort_keys=True), [{'type': 'evidences', 'target': id}])
                verdict['body'] = body
                made.append(verdict)
    found.update({item['id']: item for item in made})
    return made


STABILIZES_LINE = re.compile(r'^Stabilizes:[ \t]*(.+?)[ \t]*$', re.M)


def _flake_test_id(name):
    cleaned = str(name or '').strip()
    if not cleaned:
        return ''
    return cleaned if cleaned.startswith('TEST:') else f'TEST:{cleaned}'


def _is_ancestor(root, ancestor, descendant='HEAD'):
    if not ancestor:
        return False
    return subprocess.run(['git', 'merge-base', '--is-ancestor', ancestor, descendant], cwd=root,
                          capture_output=True).returncode == 0


def _stabilized_after(root, sha):
    """Test ids named on `Stabilizes:` lines in commits strictly after `sha` up to HEAD (quarantine.py convention)."""
    if not sha or not _is_ancestor(root, sha, 'HEAD'):
        return set()
    body = _git(root, 'log', '--format=%B', f'{sha}..HEAD')
    return {_flake_test_id(item) for line in STABILIZES_LINE.findall(body)
            for item in line.split(',') if item.strip()}


def _flake_fixed(tid, info, fixed_entries, root, stabilized_cache):
    """Whether a recorded VERIFY-ALONE flake for `tid` was fixed at or after its latest occurrence."""
    last_at, last_sha = info['last_at'], info['last_sha']
    for entry in fixed_entries:
        if isinstance(entry, str):
            if _flake_test_id(entry) == tid:
                return True
            continue
        if not isinstance(entry, dict) or _flake_test_id(entry.get('test')) != tid:
            continue
        fix_at = str(entry.get('at') or '')
        fix_sha = str(entry.get('sha') or '')
        if fix_at and last_at:
            if fix_at >= last_at:
                return True
        elif fix_sha:
            if _is_ancestor(root, fix_sha, 'HEAD') and (
                    not last_sha or (fix_sha != last_sha and _is_ancestor(root, last_sha, fix_sha))):
                return True
        else:
            return True
    if last_sha:
        if last_sha not in stabilized_cache:
            stabilized_cache[last_sha] = _stabilized_after(root, last_sha)
        if tid in stabilized_cache[last_sha]:
            return True
    return False


def derive_flakes(found, root):
    """D-355, D-351: read structured VERIFY-ALONE flake telemetry from config/validation/runs/flakes.json and flag
    every active TEST with an unresolved flake as `body['flaky'] = True` (a significant operational weakness of
    verification via TEST.weakness_when) until the test is fixed (`fixed` entry at/after the flake or a subsequent
    `Stabilizes:` commit on HEAD) or placed in quarantine (`quarantined` list -> `state = 'quarantined'`)."""
    import runs
    recorded = runs.read_flakes(root)
    if not isinstance(recorded, dict):
        return []
    quarantined = set()
    for entry in recorded.get('quarantined') or []:
        tid = _flake_test_id(entry.get('test') if isinstance(entry, dict) else entry)
        if tid:
            quarantined.add(tid)
    sightings = {}
    for run_entry in recorded.get('runs') or []:
        if not isinstance(run_entry, dict):
            continue
        names = []
        for key in ('flakes', 'alone'):
            val = run_entry.get(key)
            if isinstance(val, list):
                names.extend(str(item) for item in val if item)
            elif isinstance(val, str) and val:
                names.append(val)
        at = str(run_entry.get('at') or '')
        sha = str(run_entry.get('sha') or '')
        for name in dict.fromkeys(names):
            tid = _flake_test_id(name)
            if not tid:
                continue
            current = sightings.setdefault(tid, {'count': 0, 'last_at': '', 'last_sha': ''})
            current['count'] += 1
            if at >= current['last_at']:
                current['last_at'] = at
                if sha:
                    current['last_sha'] = sha
            elif not current['last_sha'] and sha:
                current['last_sha'] = sha
    fixed_entries = list(recorded.get('fixed') or []) + list(recorded.get('stabilized') or [])
    stabilized_cache = {}
    flaky_ids = []
    for tid in sorted(quarantined | set(sightings)):
        item = found.get(tid)
        if (item is None or item.get('type') != 'TEST' or item.get('state') == 'retired'
                or item.get('fingerprint') is None):
            continue
        body = item.setdefault('body', {})
        if tid in quarantined:
            item['state'] = 'quarantined'
            body['quarantined'] = True
            body['flaky'] = False
            if tid in sightings:
                body['flake_count'] = sightings[tid]['count']
                body['last_flake_at'] = sightings[tid]['last_at']
                body['last_flake_sha'] = sightings[tid]['last_sha']
            continue
        info = sightings[tid]
        body['flake_count'] = info['count']
        body['last_flake_at'] = info['last_at']
        body['last_flake_sha'] = info['last_sha']
        if _flake_fixed(tid, info, fixed_entries, root, stabilized_cache):
            body['flaky'] = False
        else:
            body['flaky'] = True
            flaky_ids.append(tid)
    return flaky_ids


def objects(root=ROOT, readers=READERS):
    """Every object the readers find, by id. A decision's proof becomes a link on the test it names; a proof that names
    no test file stays as a test object of its own, claimed but without a source, so the link to it can be judged."""
    found = {}
    for reader in readers:
        for item in reader(root):
            current = found.get(item['id'])
            if current is None:
                found[item['id']] = item
            elif current.get('claimed') and not item.get('claimed'):
                found[item['id']] = {**item, 'links': current['links'] + item['links']}
            else:
                current['links'] += item['links']
    fold_parts(found)
    if read_tests in readers:
        derive_verdicts(found, root)
        derive_flakes(found, root)
    if read_requirements in readers and read_changes in readers:
        link_implemented_by(found)
    if read_units in readers and read_contracts in readers:
        link_contracts(found, root)
    if read_validations in readers or read_problem in readers:
        derive_validations(found, root)
    if read_problem in readers:
        problem_space.attach(found, root, _declared)
        problem_space.derive(found)
    if read_controls in readers:
        derive_controls(found, root)
    if read_measures in readers:
        derive_measures(found, root)
    if read_work in readers:
        derive_work(found)
    return found


def fold_parts(found):
    """A link to a test file a script test runs (a decision's proof, a control's implemented-by) is a link to that
    script test: the file is one of its parts (read_tests), not an object of its own. The claimed object the link made
    is dropped and its links move to every script test that runs the file; a link that targets the file is retargeted."""
    owners = {}
    for item in found.values():
        for part in item.get('parts', ()):
            owners.setdefault(f'TEST:{part}', []).append(item['id'])
    if not owners:
        return
    for id in [id for id in owners if id in found and found[id].get('claimed') and found[id].get('fingerprint') is None]:
        claimed = found.pop(id)
        for owner in owners[id]:
            found[owner]['links'] += [dict(link) for link in claimed['links']]
    for item in found.values():
        if any(link['target'] in owners for link in item['links']):
            item['links'] = [{**link, 'target': owner} for link in item['links']
                             for owner in owners.get(link['target'], [link['target']])]


def check(meta, found, root=None, today=None, base=None, pr_body=None, pr_title=None):
    """(errors, warnings) of the objects against the metamodel; with `root`, also the warnings of the standard and the
    SEMENTE §6 intention lock (hard error when `base` is given, pending warning otherwise)."""
    errors, warnings = [], []
    if root is not None:
        import intention_lock
        warnings += rule_findings(found, root)
        errors += skipped_stage_errors(found, root)
        warnings += requirement_findings(found)
        warnings += supply_findings(found)
        warnings += security_findings(found, root, today or utc_today())
        managed_errors, managed_warnings = management_findings(found, today or utc_today())
        errors += managed_errors
        warnings += managed_warnings
        errors += target_errors(found, root, today, [])
        late_errors, late_warnings = lapse_findings(found, root, today, base)
        errors += late_errors
        warnings += late_warnings
        errors += intention_lock.check_intent_objects(found, root)
        if base is not None:
            errors += intention_lock.intention_lock_errors(root, base, body=pr_body, title=pr_title)
        else:
            warnings += intention_lock.pending_lock_warnings(root)
    errors += layer_errors(found)
    errors += problem_space.problem_errors(found)
    for id, item in sorted(found.items()):
        kind = meta['types'].get(item['type'])
        if kind is None:
            errors.append(f'{id}: type {item["type"]} does not exist')
            continue
        errors += [f'{id}: {problem}' for problem in item.get('problems', [])]
        if item['state'] not in kind['states']:
            errors.append(f'{id}: state {item["state"]} is not a state of {item["type"]}')
        if not historical(item):
            for missing in (item.get('proof') or {}).get('missing', []):
                warnings.append(f'{id}: its proof names {missing}, which does not exist ({item["source"]})')
        if item.get('claimed') and item.get('fingerprint') is None and \
                not all(historical(found.get(link['target'])) for link in item['links']):
            warnings.append(f'{id}: named by a link but no such file exists ({", ".join(link["target"] for link in item["links"])})')
        for link in item['links']:
            rule = meta['links'].get(link['type'])
            if rule is None:
                errors.append(f'{id}: link type {link["type"]} does not exist')
                continue
            if item['type'] not in rule['from']:
                errors.append(f'{id}: a {item["type"]} cannot hold a {link["type"]} link')
            target = found.get(link['target'])
            if target is None:
                if not historical(item):
                    warnings.append(f'{id}: {link["type"]} {link["target"]}, which does not exist')
                continue
            if target['type'] not in rule['to']:
                errors.append(f'{id}: {link["type"]} cannot point to a {target["type"]} ({link["target"]})')
            if link.get('fingerprint') and link['fingerprint'] != target['fingerprint']:
                warnings.append(f'{id}: {link["type"]} {link["target"]} is suspect (the target changed)')
    return errors, warnings


def trailer_errors(meta, found, log):
    """The `Implements:` targets of the commits in `log` (\x1e before each, its sha and \x1f before its message) that the
    model would refuse once they merge: a target that does not exist, or of a type a change cannot implement."""
    allowed, errors = meta['links']['implements']['to'], []
    for record in log.split('\x1e')[1:]:
        sha, _, message = record.partition('\x1f')
        for listed in TRAILER_IMPLEMENTS.findall(message):
            for target in filter(None, (name.strip() for name in listed.split(','))):
                kind = found[target]['type'] if target in found else None
                if kind not in allowed:
                    errors.append(f'commit {sha}: Implements: {target}, ' + (
                        f'a {kind}; a change implements {", ".join(allowed)}' if kind else 'which does not exist in the model'))
    return errors


def local_check(ctx):
    """The model's local check (local-checks.checks, handler `model:local_check`): before a push, what the gate refuses in
    test_model and test_queue_checks: the errors of `check` on this tree, an installed workflow that differs from its
    staged copy, and the Implements trailers of the pushed commits. A push of the site alone is not judged."""
    import queue_checks
    root = ctx.root
    if not (root / MODEL_DIR).is_dir() or all(name.startswith('apps/') for name in ctx.changed()):
        return []
    meta, found, base = metamodel(root), objects(root), ctx.base()
    errors = [*meta['errors'], *check(meta, found, root)[0], *queue_checks.check(root)]
    return errors + (trailer_errors(meta, found, _git(root, 'log', '--format=%x1e%h%x1f%B', f'{base}..HEAD')) if base else [])


HISTORY = ('superseded', 'deprecated', 'rejected', 'obsolete', 'retired', 'replaced', 'archived')


def historical(item):
    """An object kept only as history (a superseded or deprecated decision, a rejected proposal, a retired test): it is
    written once (D-217), so a file or object it names that later left the tree is the record of that time, not a
    broken link to repair; check warns only for links of objects still in force."""
    return bool(item) and item.get('state') in HISTORY


def incoming(found):
    """{target id: [(link type, source id)]}."""
    into = {}
    for id, item in found.items():
        for link in item['links']:
            into.setdefault(link['target'], []).append((link['type'], id))
    return into


def is_active(meta, item):
    return item['state'] not in meta['types'].get(item['type'], {}).get('inactive_states', [])


# Types check() judges through the findings of their own system, not through a rule of the type (rule_findings judges a
# rule of the standard; management_findings a proposal, an exemption and the version in effect; supply_findings a
# supplier).
JUDGED_BY_FINDINGS = {'STD': 'rule_findings', 'PROP': 'management_findings', 'TAIL': 'management_findings',
                      'VER': 'management_findings', 'SUP': 'supply_findings'}
# A significant weakness (ISO/IEC 33020 F: "no significant weaknesses"): while an active object is in one of these
# states its system is rated below F, however small a share it is (a dependency an advisory affects, not exempted).
WEAKNESS_STATES = {'DEP': ('vulnerable',)}
# The verdict type that would say whether a type's objects pass; while it has no object, the measure says so.
VERDICTS = {'TEST': ('VERD', 'linked to what they verify')}


def judged(meta, type_id):
    """Whether any rule judges the objects of a type: a rule of the type (`must_link`, `covered_by`,
    `unconformant_states`, `unconformant_when`) or the findings of its system. An object no rule judges is known, not judged (ISO/IEC 33020
    N: little or no evidence of achievement), and is never counted conformant."""
    kind = meta['types'].get(type_id, {})
    return (any(kind.get(key) for key in ('must_link', 'covered_by', 'unconformant_states', 'unconformant_when'))
            or type_id in JUDGED_BY_FINDINGS)


def meets(condition, item):
    """Whether an object meets one `unconformant_when` or `weakness_when` condition: every field it names (`state`,
    else a field of the object's body) holds one of the condition's values."""
    body = item.get('body') or {}
    return all((item['state'] if field == 'state' else body.get(field)) in values for field, values in condition.items())


def is_weakness(meta, item):
    """Whether an active object carries a significant operational weakness (ISO/IEC 33020 F: 'no significant
    weaknesses'): its state is in `weakness_states` (or WEAKNESS_STATES) or its body/state meets `weakness_when`.
    Separate from catalog conformance (covered): a wired, fresh object whose target is missed or breached keeps its
    system below F and open."""
    kind = meta['types'].get(item['type'], {})
    states = kind.get('weakness_states', WEAKNESS_STATES.get(item['type'], ()))
    if item['state'] in states:
        return True
    return any(meets(condition, item) for condition in kind.get('weakness_when', ()))


def covered(meta, item, into, found, tested=None):
    """Whether every coverage rule (`covered_by`) and every required outgoing link (`must_link`) of the type holds, and
    the object is in no unconformant state or condition (`unconformant_states`, `unconformant_when`). A
    requirement's test rule is requirement_tested, the rule the chain uses (a met validation of its own counts when its
    verification is a validation), unless `tested` says how it stands."""
    if item['state'] in meta['types'][item['type']].get('unconformant_states', []):
        return False
    if any(meets(condition, item) for condition in meta['types'][item['type']].get('unconformant_when', [])):
        return False
    held = {link['type'] for link in item['links'] if found.get(link['target'], {}).get('fingerprint') is not None}
    if set(meta['types'][item['type']].get('must_link', [])) - held:
        return False
    for rule in meta['types'][item['type']].get('covered_by', []):
        if item['type'] == 'REQ' and (rule['type'], rule['link']) == ('TEST', 'verifies'):
            if not (requirement_tested(item, into, found) if tested is None else tested):
                return False
            continue
        if (rule['type'], rule['link']) == ('VERD', 'evidences'):
            if not any(kind == 'evidences' and found.get(source, {}).get('type') == 'VERD'
                       and found[source].get('state') == 'pass' and found[source].get('fingerprint') is not None
                       for kind, source in into.get(item['id'], [])):
                return False
            continue
        if not any(kind == rule['link'] and found.get(source, {}).get('type') == rule['type'] and
                   found[source].get('fingerprint') is not None
                   for kind, source in into.get(item['id'], [])):
            return False
    return True


# D-331: these validations are measured after the program's stop criterion; while one is measuring (never while it
# is not met) a requirement whose only open link is that validation counts as verified end to end.
MEASURED_AFTER = ('VAL-ladder-1', 'VAL-escape-under-1', 'VAL-intention-ladder-1')
# D-332: a validation of MEASURED_AFTER named here waits on the one it names instead of its own state:
# VAL-intention-ladder-1 is all of the ladder's validations met at once, so it cannot be met while VAL-ladder-1 is
# measuring, and it counts (met or not) once VAL-ladder-1 is no longer measuring.
WAITS_ON = {'VAL-intention-ladder-1': 'VAL-ladder-1'}


def _waiting(source, found):
    """Whether a validation is one of MEASURED_AFTER still waiting: measuring, or, for one of WAITS_ON, not met while
    the validation it waits on is measuring."""
    if source not in MEASURED_AFTER:
        return False
    if source in WAITS_ON:
        return found[source]['state'] != 'met' and found.get(WAITS_ON[source], {}).get('state') == 'measuring'
    return found[source]['state'] == 'measuring'


def _only_measured_after(validations, found):
    """Whether every validation of the list is met or one of MEASURED_AFTER that is waiting, and one of them is."""
    waiting = [source for source in validations if _waiting(source, found)]
    return bool(waiting) and all(found[source]['state'] == 'met' or source in waiting for source in validations)


def chain_verified(item, into, found):
    """A requirement's chain: element satisfies it, a unit realizes the element, a merged change implements it, it is
    verified (requirement_tested), a validation validates it or the need it derives from. D-331: a validation link
    (or, for a requirement verified by validation, the verification link) whose only validations not met are of
    MEASURED_AFTER and measuring holds."""
    def sources(target, link, kind):
        return [source for name, source in into.get(target, []) if name == link and found.get(source, {}).get('type') == kind]
    elements = sources(item['id'], 'satisfies', 'ARC')
    realized = any(sources(element, 'realizes', 'UNIT') for element in elements)
    own = sources(item['id'], 'validates', 'VAL')
    tested = requirement_tested(item, into, found) or (
        item.get('body', {}).get('verification') == 'validation' and _only_measured_after(own, found))
    needs = [link['target'] for link in item['links'] if link['type'] == 'derives-from']
    validations = list(dict.fromkeys(source for target in [item['id'], *needs]
                                     for source in sources(target, 'validates', 'VAL')))
    validated = any(found[source]['state'] == 'met' for source in validations) or _only_measured_after(validations, found)
    return bool(elements) and realized and implemented(item, into, found) and tested and validated


def inventory(meta, found, root=ROOT):
    """{source: {name, ids, imported, by_type}}: the distinct ids each source holds, how many of them are objects of
    the model of a type the source may become, and the breakdown per object type (the object's id, or the source id it
    was imported from)."""
    root = Path(root)
    result = {}
    for name, source in sorted(meta['inventory'].items()):
        by_kind = {}
        for kind in sorted(set(source['becomes'])):
            by_kind[kind] = {key for item in found.values() if item['type'] == kind
                             for key in (item['id'], item.get('source_id')) if key}
        imported_ids = {key for keys in by_kind.values() for key in keys}
        ids = set()
        for part in source['parts']:
            paths = sorted(root.glob(part['glob']))
            if part['kind'] == 'files':
                ids |= {path.relative_to(root).as_posix() for path in paths}
            elif part['kind'] == 'filename':
                ids |= {match.group(1) for path in paths if (match := re.search(part['pattern'], path.name))}
            elif part['kind'] == 'content':
                ids |= {match for path in paths for match in re.findall(part['pattern'], path.read_text(), re.MULTILINE)}
            elif part['kind'] == 'registry':
                ids |= {key for path in paths for key in _read_json(path).get('properties', {})
                        if not part.get('pattern') or re.search(part['pattern'], key)}
        typed = {kind: len(ids & keys) for kind, keys in by_kind.items() if ids & keys}
        result[name] = {'name': source['name'], 'ids': len(ids), 'imported': len(ids & imported_ids), 'by_type': typed}
    return result


def rate(share, scale):
    for level in scale:
        if share <= level['up_to']:
            return level['level']
    return scale[-1]['level'] if scale else ''


def standard_measure(found, today):
    """The standard's own measure: its rules, those with an executable check, with a test that verifies them, with a
    decision that justifies them, and those in warning past their deadline (dates as YYYY-MM-DD). A dormant rule (D-326)
    counts in none of them, only in `dormant`."""
    into = incoming(found)
    rules = [item for item in found.values() if item['type'] == 'STD' and 'rule' in item
             and item['state'] not in ('replaced', 'dormant')]
    def tested(item):
        return any(kind == 'verifies' and found.get(source, {}).get('fingerprint') is not None
                   for kind, source in into.get(item['id'], []))
    return {
        'rules': len(rules),
        'blocking': sum(1 for item in rules if item['state'] == 'blocking'),
        'warning': sum(1 for item in rules if item['state'] == 'warning'),
        'draft': sum(1 for item in rules if item['state'] == 'draft'),
        'executable': sum(1 for item in rules if item['rule']['check']['kind'] != 'judgment'),
        'judgment': sum(1 for item in rules if item['rule']['check']['kind'] == 'judgment'),
        'unreviewed': sum(1 for item in rules if SEED_MARKER in (item['rule'].get('note') or '')),
        'tested': sum(1 for item in rules if tested(item)),
        'justified': sum(1 for item in rules if item['rule'].get('basis')),
        'overdue': sum(1 for item in rules if item['state'] == 'warning' and item['rule'].get('deadline', today) < today),
        'dormant': sum(1 for item in found.values() if item['type'] == 'STD' and 'rule' in item
                       and item['state'] == 'dormant'),
    }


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


def snapshot_lag(root):
    """{snapshot name: first-parent merges on main strictly newer than snapshot['at']} for the GitHub validation
    snapshots present under `root` (M3: exposes snapshot lag even offline)."""
    import runs
    snaps = {'slo': runs.read_slo(root), 'verdicts': runs.read_verdicts(root),
             **{name: runs.read(root, name) for name in sorted(runs.CHECKS)}}
    return {name: runs.merges_since(root, snap['at']) for name, snap in sorted(snaps.items())
            if isinstance(snap, dict) and snap.get('at')}


def measures_measure(found, root=None):
    """The measurement system's own counts: its active measures, those with a value on HEAD, those proposed (no
    function wired), those whose source HEAD does not hold (an SLO with no GitHub snapshot), and snapshot lag vs.
    main."""
    measures = [item for item in found.values() if item['type'] == 'MEAS' and item['state'] != 'retired']
    lag = snapshot_lag(root) if root is not None else {}
    stale = {item['id']: item['body']['stale_since'] for item in sorted(measures, key=lambda item: item['id'])
             if item['body'].get('stale_since')}
    return {'measures': len(measures), 'fresh': sum(1 for item in measures if item['body']['fresh']),
            'proposed': sum(1 for item in measures if item['state'] == 'proposed'),
            'unread': sum(1 for item in measures if item['body'].get('unread')),
            'slos': {item['id']: {key: item['body'][key] for key in ('value', 'criterion', 'state', 'samples')}
                     for item in sorted(measures, key=lambda item: item['id'])
                     if item['body'].get('source') == SLO_SOURCE and 'value' in item['body']},
            **({'stale': stale} if stale else {}), **({'snapshot_lag': lag} if lag else {})}


def construction_measure(found):
    """The construction system's change traceability breakdown (M5): active changes with explicit intent links
    (Implements: trailer or requirement implemented_by) vs. diff-only links (`source: diff`) vs. unlinked."""
    changes = [item for item in found.values() if item['type'] == 'CHG' and item['state'] != 'reverted']
    explicit, diff_only, unlinked = 0, 0, 0
    for item in changes:
        impl = [link for link in item['links'] if link['type'] == 'implements']
        if not impl:
            unlinked += 1
        elif any(link.get('source') != 'diff' for link in impl):
            explicit += 1
        else:
            diff_only += 1
    total = len(changes)
    return {'changes': total, 'explicit': explicit, 'diff_only': diff_only, 'unlinked': unlinked,
            'explicit_share': explicit / total if total else 0}


def work_measure(found):
    """The work system's own counts: active vs archived programs and items, active items by state, and items a merge on
    HEAD tracks."""
    work = [item for item in found.values() if item['type'] == 'WORK']
    programs = [item for item in work if item['body']['kind'] == 'program']
    items = [item for item in work if item['body']['kind'] != 'program']
    active_programs = [item for item in programs if item['state'] != 'archived']
    archived_programs = [item for item in programs if item['state'] == 'archived']
    active_items = [item for item in items if not item['body'].get('archived')]
    archived_items = [item for item in items if item['body'].get('archived')]
    by_state = {}
    for item in active_items:
        by_state[item['state']] = by_state.get(item['state'], 0) + 1
    tracked = {link['target'] for item in found.values() if item['type'] == 'CHG' for link in item['links']
               if link['type'] == 'tracks'}
    return {'programs': len(active_programs), 'archived_programs': len(archived_programs),
            'items': len(active_items), 'archived_items': len(archived_items),
            'by_state': dict(sorted(by_state.items())), 'tracked': len(tracked)}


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


def cheaper_path_line(item):
    """The summary line of cheaper_path_measure."""
    head = 'measurement: cheaper path (D-327): '
    if item['share'] is None:
        return head + f'no sample (target under {item["target"]:.0%})'
    note = f' ({item["unreviewed"]} unreviewed/self-assessed)' if item.get('unreviewed') else ''
    return head + (f'{item["cheaper"]} of {item["prs"]} sampled PR(s) in {item["samples"]} retrospective(s) had a '
                   f'clearly cheaper path ({item["share"]:.0%}), target under {item["target"]:.0%}: '
                   f'{"met" if item["met"] else "not met"}{note}')


def utc_today():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).date().isoformat()


def exempted_ids(found, today):
    """D-335, D-360: the objects an exemption in force covers (config/standard/tailoring, TAIL): an active exemption not
    past its validity, granted by an independently approved accepted decision (`authorized_by`), covers every object
    whose id or source its `scope` matches (a glob)."""
    from fnmatch import fnmatchcase
    approved, _ = active_tailoring(found, today)
    return {id for id, item in found.items() for tail in approved
            if fnmatchcase(id, tail['body']['scope']) or fnmatchcase(item.get('source', ''), tail['body']['scope'])}


def closed_shown():
    """D-335: how many non-conformant ids a system lists before it gives only the count (coordinator.stop_open_shown)."""
    import config
    return config.get('coordinator.stop_open_shown', ROOT)


def deferred(meta, item, into, found):
    """D-331 for D-335's closing: a requirement verified by validation whose only open rule is its verification, while
    its own validations not met are of MEASURED_AFTER and waiting, counts for the stop criterion; its level does not."""
    if item['type'] != 'REQ' or item.get('body', {}).get('verification') != 'validation':
        return False
    own = [source for kind, source in into.get(item['id'], [])
           if kind == 'validates' and found.get(source, {}).get('type') == 'VAL']
    return _only_measured_after(own, found) and covered(meta, item, into, found, tested=True)


def rate_system(meta, found, into, flagged, name, exempt=frozenset()):
    """One system's conformance, separating catalog integrity from operational readiness: its active objects, those a
    rule judges and pass every catalog rule, the catalog share and level (`catalog_level`), the significant operational
    weaknesses (`weaknesses`, `weakness_ids`, from `weakness_states`/`weakness_when`, keeping the system's `level`
    below F and `operational_ready` false), the types no rule judges and the verdict types not read; D-335: the objects
    that are not conformant, those an exemption in force covers, the requirements D-331 measures after the stop
    (deferred), and whether the system is closed (every other object conformant, no significant operational weakness
    and no verdict left unread)."""
    kinds = {type_id for type_id, kind in meta['types'].items() if kind['system'] == name}
    mine = [item for item in found.values() if item['type'] in kinds and is_active(meta, item)
            and item.get('fingerprint') is not None]
    unjudged = sorted({item['type'] for item in mine if not judged(meta, item['type'])})
    passing = {item['id'] for item in mine if judged(meta, item['type']) and item['id'] not in flagged
               and covered(meta, item, into, found)}
    good = len(passing)
    share = good / len(mine) if mine else 0
    catalog_level = rate(share, meta['scale'])
    level = catalog_level
    weak_ids = sorted(item['id'] for item in mine if is_weakness(meta, item))
    weak = len(weak_ids)
    levels = [step['level'] for step in meta['scale']]
    if weak and level == levels[-1] and len(levels) > 1:
        level = levels[levels.index(level) - 1]
    unread = {}
    for type_id in sorted(kinds & set(VERDICTS)):
        verdict_type, means = VERDICTS[type_id]
        if not any(item['type'] == verdict_type for item in found.values()):
            unread[type_id] = {'verdict': verdict_type, 'means': means}
            continue
        typed = [item for item in mine if item['type'] == type_id]
        if typed:
            evidenced = sum(1 for item in typed if any(
                kind == 'evidences' and found.get(source, {}).get('type') == verdict_type
                and found[source].get('state') == 'pass' and found[source].get('fingerprint') is not None
                for kind, source in into.get(item['id'], [])))
            if evidenced < len(typed):
                unread[type_id] = {'verdict': verdict_type, 'means': means, 'covered': evidenced, 'total': len(typed)}
    failing = sorted(item['id'] for item in mine if item['id'] not in passing)
    later = sorted(item['id'] for item in mine if item['id'] in failing and item['id'] not in flagged
                   and item['id'] not in exempt and deferred(meta, item, into, found))
    open_ids = [id for id in failing if id not in exempt and id not in later]
    operational_ready = bool(mine) and not weak and not unread
    return {'group': meta['systems'][name].get('group', ''), 'objects': len(mine), 'conformant': good,
            'share': share, 'catalog_level': catalog_level, 'level': level,
            'not_judged': sum(1 for item in mine if item['type'] in unjudged), 'unjudged_types': unjudged,
            'weaknesses': weak, 'weakness_ids': weak_ids, 'operational_ready': operational_ready,
            'verdicts_unread': unread,
            'nonconformant': open_ids, 'exempted': sorted(set(failing) & set(exempt)), 'measured_after': later,
            'closed': bool(mine) and not open_ids and not weak and not unread}


def assessment(name, rated, sha):
    """The conformance assessment (ASSESS) of one system on a sha, calculated from its rating: it rests on evidence
    when at least one of the system's objects is judged by a rule (ISO/IEC 33020 N: little or no evidence otherwise),
    and `ready` says whether the assessed system is operationally closed (both catalog-complete and free of significant
    operational weaknesses)."""
    body = {'system': name, 'sha': sha, 'level': rated['level'],
            'catalog_level': rated.get('catalog_level', rated['level']), 'share': rated['share'],
            'objects': rated['objects'], 'weaknesses': rated.get('weaknesses', 0),
            'evidence': rated['objects'] - rated['not_judged'] > 0, 'ready': bool(rated.get('closed', False))}
    item = _obj(f'ASSESS-{name}', 'ASSESS', 'calculated', 'scripts/model measure', json.dumps(body, sort_keys=True))
    item['body'] = body
    return item


def assess_systems(meta, found, into, flagged, root, today=None):
    """{system: rating} and the found objects with one assessment per system on HEAD. The systems that manage the
    assessment type (conformance) are rated after the others are assessed, and their own assessment last, so the
    conformance system's level is the share of systems assessed on evidence."""
    sha = _git(root, 'rev-parse', 'HEAD').strip()
    assessors = {meta['types']['ASSESS']['system']} if 'ASSESS' in meta['types'] else set()
    exempt = exempted_ids(found, today or utc_today())
    systems = {name: rate_system(meta, found, into, flagged, name, exempt) for name in sorted(meta['systems'])}
    found = {**found, **{f'ASSESS-{name}': assessment(name, systems[name], sha) for name in systems
                         if name not in assessors}}
    for name in sorted(assessors):
        systems[name] = rate_system(meta, found, into, flagged, name, exempt)
        found[f'ASSESS-{name}'] = assessment(name, systems[name], sha)
    for name in sorted(assessors):
        systems[name] = rate_system(meta, found, into, flagged, name, exempt)
    return systems, found


def verification_measure(found, root=None):
    """The verification system's own counts: active tests (engine vs. site), how many carry a pass VERD on HEAD,
    and the freshness of scripts/tests/traced-covers.json when present."""
    into = incoming(found)
    tests = [item for item in found.values() if item['type'] == 'TEST' and item['state'] != 'retired'
             and item.get('fingerprint') is not None]
    def passed(item):
        return any(kind == 'evidences' and found.get(source, {}).get('type') == 'VERD'
                   and found[source].get('state') == 'pass' and found[source].get('fingerprint') is not None
                   for kind, source in into.get(item['id'], []))
    engine = [item for item in tests if item['source'].endswith('.test.sh')]
    site = [item for item in tests if item['source'].startswith('apps/web/')]
    with_verd = sum(1 for item in tests if passed(item))
    traced = None
    if root is not None:
        import script_covers
        try:
            traced = script_covers.traced_health(root)
        except (OSError, ValueError, script_covers.ScriptTestMapError):
            traced = None
    flaky = sorted(item['id'] for item in tests if (item.get('body') or {}).get('flaky'))
    quarantined = sorted(item['id'] for item in tests if item['state'] == 'quarantined')
    return {'tests': len(tests), 'engine': len(engine), 'site': len(site), 'with_verd': with_verd,
            'engine_with_verd': sum(1 for item in engine if passed(item)),
            'site_with_verd': sum(1 for item in site if passed(item)),
            'share': with_verd / len(tests) if tests else 0,
            'flaky': len(flaky), 'flaky_tests': flaky, 'quarantined': len(quarantined),
            **({'traced': traced} if traced is not None else {})}


def measure(root=ROOT, meta=None, found=None, today=None):
    meta = meta or metamodel(root)
    found = found if found is not None else objects(root)
    errors, warnings = check(meta, found, root, today)
    flagged = {line.split(':', 1)[0] for line in errors + warnings}
    into = incoming(found)
    requirements = [item for item in found.values() if item['type'] == 'REQ' and is_active(meta, item)]
    verified = sum(1 for item in requirements if chain_verified(item, into, found))
    systems, found = assess_systems(meta, found, into, flagged, root, today)
    sources = inventory(meta, found, root)
    stock_types = {}
    for item in sources.values():
        for kind, count in item['by_type'].items():
            stock_types[kind] = stock_types.get(kind, 0) + count
    stock_types = dict(sorted(stock_types.items()))
    cheaper_path = cheaper_path_measure(root)
    return {
        'chain': {'active_requirements': len(requirements), 'verified': verified,
                  'share': verified / len(requirements) if requirements else 0},
        'inventory': {'sources': sources, 'ids': sum(item['ids'] for item in sources.values()),
                      'imported': sum(item['imported'] for item in sources.values()),
                      'by_type': stock_types, 'requirements': stock_types.get('REQ', 0)},
        'systems': systems,
        'groups': {group: {'systems': names, 'levels': {step['level']: count for step in reversed(meta['scale'])
                                                        if (count := sum(1 for name in names
                                                                         if systems[name]['level'] == step['level']))}}
                   for group, names in system_groups(systems).items()},
        'scoreboard': {
            'systems': len(systems),
            'catalog_full': sorted(name for name, item in systems.items()
                                   if item['objects'] and not item['nonconformant'] and not item['verdicts_unread']),
            'operational_ready': sorted(name for name, item in systems.items() if item['operational_ready']),
            'closed': sorted(name for name, item in systems.items() if item['closed']),
            'weaknesses': {name: item['weakness_ids'] for name, item in sorted(systems.items()) if item['weakness_ids']},
        },
        'stop': {'systems': len(systems), 'closed': sorted(name for name, item in systems.items() if item['closed'])},
        'standard': standard_measure(found, today or utc_today()),
        'standard_management': management_measure(found, today or utc_today()),
        'knowledge': knowledge_measure(found),
        'requirements': requirements_measure(found),
        'architecture': architecture_measure(found, root),
        'construction': construction_measure(found),
        'decisions': decisions_measure(found, root),
        'validation': validation_measure(found),
        'verification': verification_measure(found, root),
        'measurement': {'cheaper_path': cheaper_path, **measures_measure(found, root)},
        'work': work_measure(found),
        'objects': len(found),
        'errors': len(meta['errors']) + len(errors) + len(cheaper_path['problems']),
        'warnings': len(warnings),
    }


def show(id, root=ROOT):
    found = objects(root)
    item = found.get(id)
    if item is None:
        raise ModelError(f'{id}: no such object')
    lines = [f'{item["id"]}  {item["type"]}  {item["state"]}  {item["source"]}']
    lines += [f'  part {part}' for part in item.get('parts', ())]
    lines += [f'  -> {link["type"]} {link["target"]}' for link in item['links']]
    lines += [f'  <- {kind} {source}' for kind, source in sorted(incoming(found).get(id, []))]
    return '\n'.join(lines)


GROUPS = ('management', 'engineering')  # D-330: contracts/model/system.v1.json's `group`, in the order measure reports them


def system_groups(systems):
    """{group: [system names]} in GROUPS order, then a system with no group under ''; D-330."""
    order = {group: index for index, group in enumerate(GROUPS)}
    grouped = {}
    for name in sorted(systems, key=lambda name: (order.get(systems[name].get('group', ''), len(order)), name)):
        grouped.setdefault(systems[name].get('group', ''), []).append(name)
    return grouped


def system_line(item):
    """What a system's count means: conformant, or, for a type whose verdicts are not read, what is counted; the
    objects no rule judges; the significant weaknesses that keep it below F."""
    counted = 'conformant'
    partial = []
    for type_id, unread in item.get('verdicts_unread', {}).items():
        if 'covered' in unread:
            partial.append(f'{unread["covered"]} of {unread["total"]} {type_id} with pass {unread["verdict"]} on HEAD')
        else:
            counted = f'{unread["means"]}; pass state not read: no {unread["verdict"]} source'
    parts = [f'{item["conformant"]} of {item["objects"]} {counted}', *partial]
    if item.get('not_judged'):
        parts.append(f'{item["not_judged"]} not judged: no rule of {", ".join(item["unjudged_types"])}')
    if item.get('weaknesses'):
        weak_ids = item.get('weakness_ids', [])
        most = closed_shown()
        shown = ', '.join(weak_ids[:most]) + (f' and {len(weak_ids) - most} more' if len(weak_ids) > most else '')
        catalog = item.get('catalog_level', item['level'])
        detail = f': {shown}' if weak_ids else ''
        parts.append(f'{item["weaknesses"]} significant weakness(es) ({catalog} catalog, below F){detail}')
    if item.get('exempted'):
        parts.append(f'{len(item["exempted"])} exempted by a decision')
    if item.get('measured_after'):
        parts.append(f'{", ".join(item["measured_after"])} measured after the stop (D-331)')
    if 'closed' in item:  # D-335
        failing, most = item['nonconformant'], closed_shown()
        shown = ', '.join(failing[:most]) + (f' and {len(failing) - most} more' if len(failing) > most else '')
        parts.append('closed' if item['closed'] else 'open' + (f': {shown}' if failing else ''))
    return '; '.join(parts)


def summary(found):
    chain, stock = found['chain'], found['inventory']
    typed = ', '.join(f'{count} {kind}' for kind, count in stock.get('by_type', {}).items())
    lines = [
        f'chain: {chain["verified"]} of {chain["active_requirements"]} active requirement(s) verified end to end '
        f'({chain["share"]:.0%})',
        f'inventory: {stock["imported"]} of {stock["ids"]} cataloged id(s) are objects of the model'
        + (f' ({typed})' if typed else ''),
    ]
    lines += [f'  {name}: {item["imported"]} of {item["ids"]}'
              + (f' ({", ".join(f"{count} {kind}" for kind, count in item.get("by_type", {}).items())})'
                 if item.get('by_type') else '')
              for name, item in stock['sources'].items()]
    lines.append(f'systems ({found["objects"]} object(s)):')
    for group, item in found['groups'].items():  # D-330: each group's levels apart
        counted = ', '.join(f'{count} {level}' for level, count in item['levels'].items())
        lines.append(f'  {group or "no group"} ({len(item["systems"])} system(s): {counted}):')
        lines += [f'    {name}: {found["systems"][name]["level"]} ({system_line(found["systems"][name])})'
                  for name in item['systems']]
    if 'scoreboard' in found:
        board = found['scoreboard']
        lines.append(
            f'scoreboard: catalog {len(board["catalog_full"])} of {board["systems"]} full; '
            f'operational {len(board["operational_ready"])} of {board["systems"]} ready; '
            f'closed {len(board["closed"])} of {board["systems"]}'
        )
    if 'stop' in found:  # D-331, D-335: the program's stop counts the systems closed, not the systems at F
        lines.append(f'stop (D-335): {len(found["stop"]["closed"])} of {found["stop"]["systems"]} system(s) closed')
    managed = found['standard_management']
    for tail in managed.get('expired_exemptions', []):  # D-365: reported on main until the target is met or it is renewed
        lines.append(f'EXPIRED exemption {tail["id"]}: {tail["scope"]} ({tail["authorized_by"]}), since {tail["valid_until"]}')
    active_tails = managed.get('active_exemptions', [])
    if active_tails:
        lines.append(f'exemptions (TAIL): {managed["exemptions"]} independently approved, '
                     f'{managed.get("unapproved_exemptions", 0)} unapproved (not in force):')
        for tail in active_tails:
            tag = 'approved' if tail['approved'] else 'UNAPPROVED'
            lines.append(f'  {tail["id"]}: [{tag}] {tail["exempts"]} on {tail["scope"]} '
                         f'by {tail["authorized_by"]} until {tail["valid_until"]}')
    rules = found['standard']
    lines.append(f'standard: {rules["rules"]} rule(s) ({rules["blocking"]} blocking, {rules["warning"]} warning, '
                 f'{rules["draft"]} draft; {rules["executable"]} executable, {rules["judgment"]} judgment, '
                 f'{rules["unreviewed"]} unreviewed), {rules["tested"]} verified by a test, '
                 f'{rules["justified"]} justified by a decision, {rules["overdue"]} in warning past '
                 f'their deadline; {rules["dormant"]} dormant (D-326)')
    lines.append(f'standard management: {managed["proposals"]} proposal(s), {managed["open"]} open ({managed["undated"]} '
                 f'with no deadline, {managed["overdue"]} past it), {managed["closed"]} closed; {managed["exemptions"]} '
                 f'independently approved exemption(s) in force ({managed.get("unapproved_exemptions", 0)} unapproved); '
                 f'effective version {", ".join(managed["effective"]) or "none"}')
    wanted = found['requirements']
    lines.append(f'requirements: {wanted["active"]} active ({", ".join(f"{count} {kind}" for kind, count in wanted["by_type"].items())}); '
                 f'{wanted["implemented"]} implemented, {wanted["verified"]} verified, {wanted["with_element"]} with an '
                 f'architecture element, {wanted["with_test"]} with a test')
    built = found['architecture']
    lines.append(f'architecture: {built["elements"]} active element(s) ({", ".join(f"{count} {kind}" for kind, count in built["by_kind"].items())}), '
                 f'{built.get("contracts", 0)} contract(s); '
                 f'{built["satisfying"]} satisfy a requirement, {built["realized"]} realized by a unit; {built["units_realizing"]} '
                 f'of {built["units"]} units realize an element; ADRs {", ".join(f"{count} {state}" for state, count in built["adrs"].items())}')
    mirror = built['reflexion']
    lines.append(f'reflexion: {mirror["share"]:.0%} conformant ({mirror["convergences"]} convergent, {mirror["divergences"]} '
                 f'divergent, {mirror["absences"]} absent dependencies between components)')
    cli = built.get('cli') or {}
    if cli.get('pairs'):
        up = ', '.join(f'{src} -> {dst}' for src, dst in cli.get('upward', []))
        lines.append(f'cli couplings: {len(cli["pairs"])} cross-component ({len(cli.get("undeclared", []))} undeclared, '
                     f'{len(cli.get("upward", []))} upward' + (f': {up}' if up else '') + ')')
    if 'construction' in found:
        built_chg = found['construction']
        diff_share = built_chg['diff_only'] / built_chg['changes'] if built_chg['changes'] else 0
        lines.append(f'construction: {built_chg["changes"]} change(s): {built_chg["explicit"]} explicit Implements: '
                     f'({built_chg["explicit_share"]:.0%}), {built_chg["diff_only"]} diff-only ({diff_share:.0%}), '
                     f'{built_chg["unlinked"]} unlinked')
    decided = found['decisions']
    lines.append(f'decisions: {", ".join(f"{count} {state}" for state, count in decided["by_state"].items())}; '
                 f'{decided["proven"]} of {decided["accepted"]} accepted proven by pass VERD '
                 f'({decided["with_test"]} with a test, {decided["with_case"]} naming a case); {decided["edited_records"]} '
                 f'record(s) edited after they were written'
                 + (f'; table rows by proof: {", ".join(f"{count} {kind}" for kind, count in decided["table_proofs"].items())}'
                    if decided.get('table_proofs') else ''))
    proved = found['validation']
    lines.append(f'validation: {", ".join(f"{count} {state}" for state, count in proved["by_state"].items()) or "none"}; '
                 f'{proved["needs_met"]} of {proved["needs"]} needs with a validation met')
    if proved.get('distributions'):
        parts = []
        for ident, dist in proved['distributions'].items():
            sign = '>=' if dist['comparator'] == 'gte' else '<='
            points = ' '.join(f'{label}={value:g}s' for label, value in dist['quantiles'].items() if value is not None)
            threshold = f'{dist["threshold"]:g}s' if dist['threshold'] is not None else '?'
            parts.append(f'{ident} {points} ({dist["outliers"]}/{dist["runs"]} outside {sign}{threshold})')
        lines.append('validation: run-durations (report only; accepted at p100, D-337): ' + ', '.join(parts))
    if 'verification' in found:
        verified = found['verification']
        traced_note = ''
        traced = verified.get('traced')
        if traced and traced.get('base'):
            parts = []
            if traced.get('merges_behind') is not None:
                parts.append(f'{traced["merges_behind"]} merge(s) behind HEAD')
            if traced.get('untraced_tests'):
                parts.append(f'{len(traced["untraced_tests"])} untraced new test(s)')
            if traced.get('gone_files') or traced.get('gone_tests'):
                parts.append(f'{len(traced["gone_files"]) + len(traced["gone_tests"])} missing path(s)')
            traced_note = f'; traced-covers base {traced["base"]}' + (f' ({", ".join(parts)})' if parts else '')
        flake_note = ''
        if verified.get('flaky') or verified.get('quarantined'):
            flake_note = f'; {verified.get("flaky", 0)} flaky weakness(es), {verified.get("quarantined", 0)} quarantined'
        lines.append(f'verification: {verified["tests"]} active test(s) ({verified["engine"]} engine, {verified["site"]} site); '
                     f'{verified["with_verd"]} of {verified["tests"]} with pass VERD on HEAD ({verified["share"]:.0%}: '
                     f'{verified["engine_with_verd"]}/{verified["engine"]} engine, '
                     f'{verified["site_with_verd"]}/{verified["site"]} site){flake_note}{traced_note}')
    known = found['knowledge']
    lines.append(f'knowledge: {known["premises"]} premise(s), {known["high_unsettled"]} high-blast not confirmed, '
                 f'{known["refuted_assumed"]} refuted and still assumed; '
                 f'{known.get("lessons", 0)} lesson(s) ({known.get("lessons_open", 0)} open, '
                 f'{known.get("lessons_applied", 0)} applied, {known.get("lessons_retired", 0)} retired)')
    counted = found['measurement']
    lines.append(f'measurement: {counted["measures"]} measure(s), {counted["fresh"]} fresh on HEAD, {counted["proposed"]} '
                 f'proposed (no function wired), {counted["unread"]} whose source HEAD does not hold')
    if counted.get('stale'):
        lines.append('measurement: data older than its max_age_days: ' + ', '.join(
            f'{id.removeprefix("MEAS-")} (of {day})' for id, day in counted['stale'].items()))
    if counted.get('slos'):
        lines.append('measurement: SLOs from GitHub: ' + ', '.join(
            f'{id.removeprefix("MEAS-")} {item["value"]} ({item["criterion"]}, {item["state"]}, {item["samples"]} sample(s))'
            for id, item in counted['slos'].items()))
    if counted.get('snapshot_lag') and any(counted['snapshot_lag'].values()):
        lines.append('measurement: snapshot lag vs. main: ' + ', '.join(
            f'{name} {lag} merge(s)' for name, lag in counted['snapshot_lag'].items()))
    lines.append(cheaper_path_line(found['measurement']['cheaper_path']))
    planned = found['work']
    archived_p = f' ({planned["archived_programs"]} archived)' if planned.get('archived_programs') else ''
    archived_i = f' ({planned["archived_items"]} archived)' if planned.get('archived_items') else ''
    lines.append(f'work: {planned["programs"]} active program(s){archived_p}, {planned["items"]} item(s){archived_i}: '
                 f'{", ".join(f"{count} {state}" for state, count in planned["by_state"].items()) or "none"}; '
                 f'{planned["tracked"]} tracked by a merge on HEAD')
    lines += [f'  ERROR {problem}' for problem in found['measurement']['cheaper_path']['problems']]
    lines.append(f'check: {found["errors"]} error(s), {found["warnings"]} warning(s)')
    return '\n'.join(lines)


def full_history(root):
    """A shallow clone reads only the merges inside its depth: CHG-initial and the older changes a requirement's
    implemented_by names would read as missing, so check and measure would report errors of the clone, not of the
    model. They refuse it and name the fix instead (the gate's checkouts fetch the whole history)."""
    if _git(root, 'rev-parse', '--is-shallow-repository').strip() == 'true':
        raise ModelError('a shallow clone holds only part of the merges, so the changes (CHG) and the links read from '
                         'them would be wrong; run git fetch --unshallow and try again')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='scripts/model', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    checked = commands.add_parser('check')
    checked.add_argument('--strict', action='store_true')
    checked.add_argument('--base', help='enforce the SEMENTE §6 intention lock against this base ref')
    checked.add_argument('--pr-body', type=Path, help='PR body file holding an Intention-Change: authorization line')
    checked.add_argument('--pr-title', help='PR title (must start with intencao: when locked intention changes)')
    commands.add_parser('view', help='print the component view (C4) as Mermaid, generated from the model')
    commands.add_parser('reflexion', help='list the convergent, divergent and absent dependencies between components')
    shown = commands.add_parser('show')
    shown.add_argument('id')
    commands.add_parser('seed-rules', help='write the seed rule of every refusal, gate stage, D-069 principle and the method')
    stamped = commands.add_parser('stamp', help='stamp target_fingerprints on THREAT, REQ and ARC records')
    stamped.add_argument('--check', action='store_true', help='exit 1 when any record is unstamped or stale without writing')
    measured = commands.add_parser('measure')
    measured.add_argument('--refresh', action='store_true', help='first renew the recorded snapshots under config/validation '
                          'from GitHub when they are a day old (writes tracked files); without it measure writes nothing')
    measured.add_argument('--json')
    args = parser.parse_args(argv)
    try:
        if args.command == 'seed-rules':
            written = seed_rules()
            print(f'seed-rules: {len(written)} rule file(s) written')
            return 0
        if args.command == 'stamp':
            full_history(ROOT)
            changed = stamp(ROOT, check_only=args.check)
            if args.check:
                for path in changed:
                    print(f'STAMP {path}')
                print(f'model stamp --check: {len(changed)} file(s) need stamping')
                return 1 if changed else 0
            for path in changed:
                print(f'stamped {path}')
            print(f'model stamp: {len(changed)} file(s) stamped')
            return 0
        if args.command == 'view':
            print(view(objects()))
            return 0
        if args.command == 'reflexion':
            found = objects()
            for name, pairs in reflexion(found).items():
                print(f'{name} ({len(pairs)}):')
                print('\n'.join(f'  {start} -> {end}' for start, end in pairs))
            for name, pairs in cli_couplings(found).items():
                if name in ('undeclared', 'upward'):
                    print(f'cli_{name} ({len(pairs)}):')
                    if pairs:
                        print('\n'.join(f'  {start} -> {end}' for start, end in pairs))
            return 0
        if args.command == 'show':
            print(show(args.id))
            return 0
        full_history(ROOT)
        meta = metamodel()
        if args.command == 'measure' and args.refresh:
            import runs
            runs.slo_refresh(ROOT)  # a day-old SLO snapshot is rebuilt before objects() folds it; offline it is kept
            runs.verdicts_refresh(ROOT)  # so is the full-suite's verdicts snapshot (derive_verdicts)
        found = objects()
        if args.command == 'check':
            pr_body = args.pr_body.read_text(encoding='utf-8') if args.pr_body else None
            errors, warnings = check(meta, found, ROOT, base=args.base, pr_body=pr_body, pr_title=args.pr_title)
            errors = meta['errors'] + errors
            for line in errors:
                print(f'ERROR {line}')
            for line in warnings:
                print(f'WARN {line}')
            print(f'model check: {len(found)} object(s), {len(errors)} error(s), {len(warnings)} warning(s)')
            return 1 if errors or (args.strict and warnings) else 0
        if args.refresh and refresh_runs(found, ROOT):
            derive_validations(found, ROOT)  # the states objects() derived read the snapshot before it was renewed
        result = measure(meta=meta, found=found)
        if args.json:
            Path(args.json).write_text(json.dumps(result, indent=1) + '\n')
        print(summary(result))
        return 1 if result['errors'] else 0
    except ModelError as error:
        print(f'model: {error}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
