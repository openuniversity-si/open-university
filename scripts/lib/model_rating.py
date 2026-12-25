"""The conformance of the engineering model: what is judged, covered and weak, each system's level and its own counts.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_base import (  # noqa: E402,F401
    _git, _read_json, ROOT, utc_today)
from model_decisions import (  # noqa: E402,F401
    DECISION_RECORDS)
from model_measured import (  # noqa: E402,F401
    implemented, incoming, reflexion_share, requirement_tested, SLO_SOURCE, snapshot_lag)
from model_standard import (  # noqa: E402,F401
    active_tailoring, SEED_MARKER)
from model_reads import (  # noqa: E402,F401
    _only_measured_after, broken_by_injection, cli_couplings, covered, deferred, meets,
    VERDICTS, WEAKNESS_STATES)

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


def is_active(meta, item):
    return item['state'] not in meta['types'].get(item['type'], {}).get('inactive_states', [])


# Types check() judges through the findings of their own system, not through a rule of the type (rule_findings judges a
# rule of the standard; management_findings a proposal, an exemption and the version in effect; supply_findings a
# supplier).
JUDGED_BY_FINDINGS = {'STD': 'rule_findings', 'PROP': 'management_findings', 'TAIL': 'management_findings',
                      'VER': 'management_findings', 'SUP': 'supply_findings'}


def judged(meta, type_id):
    """Whether any rule judges the objects of a type: a rule of the type (`must_link`, `covered_by`,
    `unconformant_states`, `unconformant_when`) or the findings of its system. An object no rule judges is known, not judged (ISO/IEC 33020
    N: little or no evidence of achievement), and is never counted conformant."""
    kind = meta['types'].get(type_id, {})
    return (any(kind.get(key) for key in ('must_link', 'covered_by', 'unconformant_states', 'unconformant_when'))
            or type_id in JUDGED_BY_FINDINGS)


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


def exempted_ids(found, today):
    """D-335, D-360: the objects an exemption in force covers (config/standard/tailoring, TAIL): an active exemption not
    past its validity, granted by an independently approved accepted decision (`authorized_by`), covers every object
    whose id or source its `scope` matches (a glob)."""
    from fnmatch import fnmatchcase
    approved, _ = active_tailoring(found, today)
    return {id for id, item in found.items() for tail in approved
            if fnmatchcase(id, tail['body']['scope']) or fnmatchcase(item.get('source', ''), tail['body']['scope'])}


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
    # D-367: the level is that of the worst object type, so a type of many sound objects (the components of a lockfile)
    # never hides one with open objects (the risks and threat models beside them); `conformant` still counts them all
    shares = {}
    for item in mine:
        shares.setdefault(item['type'], []).append(item['id'] in passing)
    worst = min(shares, key=lambda kind: (sum(shares[kind]) / len(shares[kind]), kind)) if shares else None
    catalog_level = rate(sum(shares[worst]) / len(shares[worst]) if worst else 0, meta['scale'])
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


def assess_systems(meta, found, into, flagged, root, today=None):
    """{system: rating}: the conformance of each system on HEAD, a result of the measure and not an object of the model
    (D-367): an object per system rated the ratings again, and could close only after every other system had."""
    exempt = exempted_ids(found, today or utc_today())
    return {name: rate_system(meta, found, into, flagged, name, exempt) for name in sorted(meta['systems'])}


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
