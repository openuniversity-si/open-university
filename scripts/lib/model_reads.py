"""The metamodel of the engineering model and the readers of the objects no other part reads.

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
    _declared, _git, _obj, _read_json, _slug, CONTRACTS_DIR, MODEL_DIR, ROOT, utc_today)
from model_decisions import (  # noqa: E402,F401
    _queue_rows)
from model_changes import (  # noqa: E402,F401
    retired_units, UNIT_MANIFESTS)
from model_measured import (  # noqa: E402,F401
    _thresholds, MEASURED_AFTER, requirement_tested)
from model_security import (  # noqa: E402,F401
    THREATS)

KINDS = {'types': 'type', 'links': 'link', 'systems': 'system', 'inventory': 'inventory'}
KEY = {'types': 'id', 'links': 'name', 'systems': 'id', 'inventory': 'id'}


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


def read_problem(root):
    """The problem space, leap 1 (D-348): NC, UDE, CAUSE, CONFLICT, INJ and ST of config/problem/ (problem_space)."""
    return problem_space.read(root, _declared, _thresholds)


ARCHITECTURE = 'config/architecture/ARC-*.json'
ARCHITECTURE_IMPORTS = 'config/architecture/imports/*.json'
CAPABILITIES = 'docs/capabilities/CAP-*.md'
CAPABILITY_STATE = {'requested': 'proposed', 'approved': 'active', 'done': 'active'}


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


def broken_by_injection(found, source, premise):
    """D-348: a conflict cloud keeps the premise under its arrow as the explanation of why its core cause persisted;
    once a chosen injection invalidates that premise and it is refuted, the cloud no longer assumes it, it records
    it (TOC: the injection breaks the assumption). Any other object that assumes a refuted premise still does."""
    return (found.get(source) or {}).get('type') == 'CONFLICT' and any(
        item['type'] == 'INJ' and item['state'] == 'chosen' and premise in (item.get('body') or {}).get('invalidates', [])
        for item in found.values())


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
STAMP_GLOBS = (THREATS, REQUIREMENTS, ARCHITECTURE)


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


PHASE_ITEM = re.compile(r'^[0-9]+\. \*\*(F[0-9]+[a-z])\b([^*]*)\*\*(.*)$', re.MULTILINE)  # a Padrão v8 phase plan item
PHASE_TITLE = re.compile(r'^# (.+)$', re.MULTILINE)
QUEUE_FILE = 'docs/programs/vazao/fila.md'  # lane.QUEUE: its active table starts with `| # |`


def _work(id, state, source, body):
    item = _obj(id, 'WORK', state, source, json.dumps(body, sort_keys=True))
    item['body'] = body
    return item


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


HISTORY = ('superseded', 'deprecated', 'rejected', 'obsolete', 'retired', 'replaced', 'archived')


def historical(item):
    """An object kept only as history (a superseded or deprecated decision, a rejected proposal, a retired test): it is
    written once (D-217), so a file or object it names that later left the tree is the record of that time, not a
    broken link to repair; check warns only for links of objects still in force."""
    return bool(item) and item.get('state') in HISTORY
# A significant weakness (ISO/IEC 33020 F: "no significant weaknesses"): while an active object is in one of these
# states its system is rated below F, however small a share it is (a dependency an advisory affects, not exempted).
WEAKNESS_STATES = {'DEP': ('vulnerable',)}
# The verdict type that would say whether a type's objects pass; while it has no object, the measure says so.
VERDICTS = {'TEST': ('VERD', 'linked to what they verify')}


def meets(condition, item):
    """Whether an object meets one `unconformant_when` or `weakness_when` condition: every field it names (`state`,
    else a field of the object's body) holds one of the condition's values."""
    body = item.get('body') or {}
    return all((item['state'] if field == 'state' else body.get(field)) in values for field, values in condition.items())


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


GROUPS = ('management', 'engineering')  # D-330: contracts/model/system.v1.json's `group`, in the order measure reports them


def system_groups(systems):
    """{group: [system names]} in GROUPS order, then a system with no group under ''; D-330."""
    order = {group: index for index, group in enumerate(GROUPS)}
    grouped = {}
    for name in sorted(systems, key=lambda name: (order.get(systems[name].get('group', ''), len(order)), name)):
        grouped.setdefault(systems[name].get('group', ''), []).append(name)
    return grouped
