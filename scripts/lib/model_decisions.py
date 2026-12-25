"""Decisions (D) and tests (TEST) of the engineering model: who may approve, and what proves a decision.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import glob as globbing
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_base import (  # noqa: E402,F401
    _git, _obj, _read_json, FRONT)

DECISION_RECORDS = 'docs/domain/decisions/D-*.md'
DECISION_TABLE = 'docs/domain/DECISIONS.md'
DECISION_ROW = re.compile(r'^\| (D-[0-9]+) ', re.MULTILINE)
COVERS = 'scripts/tests/covers/*.json'
TEST_GLOBS = ('scripts/tests/*.test.sh', 'scripts/tests/**/test_*.py')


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
ADRS = 'docs/adr/ADR-*.md'
ADR_PROOF = re.compile(r'^Proof:\s*(.+)$', re.MULTILINE)
ADR_STATUS = re.compile(r'Status:\s*(proposed|accepted|rejected|deprecated|superseded)\b(?:\s+by\s+\[?((?:D|ADR)-[0-9]+))?', re.IGNORECASE)
ADR_STATE = {'rejected': 'deprecated'}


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
