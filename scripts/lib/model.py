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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_base import (  # noqa: E402,F401
    _declared, _git, _obj, _read_json, _slug, body_fingerprint, CONTRACTS_DIR, fingerprint,
    FRONT, JUDGED_ENV, MAIN_JUDGED, MODEL_DIR, ModelError, ROOT, utc_today)
from model_decisions import (  # noqa: E402,F401
    _covers, _has_case, _queue_rows, _resolve, _runs, ADR_PROOF, ADR_STATE, ADR_STATUS,
    ADRS, covered_units, COVERS, decision_authority, DECISION_RECORDS, DECISION_ROW, DECISION_TABLE, in_model,
    INACTIVE_ROW, INDEPENDENT_AUTHORITIES, independently_approved, owner_approved, OWNER_ONLY_SCOPES, PLACEHOLDERS,
    PROOF_BARE, PROOF_FILE, PROOF_NAMED, PROOF_QUOTED, proof_refs, read_adrs, read_decisions, read_tests,
    RECORD_STATES, REFUTES, requires_daniel, row_proof, row_state, ROW_STATES, SELF_AUTHORITIES, SESSION_DECISION,
    SITE_TESTS, SKIPPED, table_rows, TEST_GLOBS, VERIFIES)
from model_changes import (  # noqa: E402,F401
    _change_id, _changed_units, _corrected, ERRATA, ESCAPE_REQUIREMENT, INITIAL_CHANGE,
    PHASE_ITEM_NAME, PR_NUMBER, read_changes, read_errata, read_escapes, retired_units, REVERT_COMMIT, REVERT_PR,
    TRAILER_FIXES, TRAILER_IMPLEMENTS, UNIT_MANIFESTS)
from model_measured import (  # noqa: E402,F401
    _incident_source_observable, _incidents_snapshot, _measure, _measure_id, _measure_spec,
    _merges, _python_sleeps, _shell_sleeps, _thresholds, aged, BASE_KINDS, cheaper_path_measure, CHEAPER_TARGET,
    derive_measures, derive_validations, implemented, INCIDENT_FIELD, incidents, INCIDENTS_SNAPSHOT, incoming,
    measured, MEASURED_AFTER, NOT_POLLING, polling_candidates, POLLING_DECISIONS, polling_decisions, polling_left,
    polling_sites, read_measures, read_validations, reflexion, reflexion_share, registry_threshold, report_quantiles,
    requirement_states, requirement_tested, requirements_measure, RETRO_SAMPLES, run_distribution, SHELL_CLOSE,
    SHELL_FUNCTION, SHELL_OPEN, SHELL_SLEEP, SLO_CONSUMER, SLO_MEASURES, SLO_REGISTRY, SLO_SOURCE, slo_values,
    snapshot_lag, source_day, VAL_OWN_FIELDS, VALIDATIONS)
from model_standard import (  # noqa: E402,F401
    _docline, _docstring, active_tailoring, CHALLENGE_STATE, CHALLENGES, check_file,
    discovered_stops, FIELD, GATE_STAGES, gate_stages, lapse_findings, lapse_line, lapsed_tailoring, LEVEL_FIELD,
    management_findings, management_measure, METHOD, OPERATION_RELATIONS, PRINCIPLE, PRINCIPLES, PROPOSALS,
    read_proposals, read_rules, read_tailoring, read_versions, REGISTRY_KEYS, rule_findings, RULES, SEED_MARKER,
    SEED_NOTE, seed_rules, seeds, SHARE_MEASURES, skipped_stage_errors, skipped_stages, TAILORING, target_errors,
    target_exempt, TARGET_KEYS, TARGETS_RULE, unexercised_rules, VERIFIER, VERSION_BASIS, VERSION_FOLDERS, VERSIONS)
from model_security import (  # noqa: E402,F401
    _called_in_ast, control_state, control_target_issue, derive_controls,
    function_check_issue, INERT_DATA_STATES, INERT_REQ_STATES, INERT_STD_STATES, read_advisories, read_controls,
    read_dependencies, read_risks, read_suppliers, read_threats, read_vulns, security_findings, SUPPLIER_INACTIVE,
    supply_findings, THREATS, vuln_state)
from model_reads import (  # noqa: E402,F401
    _flake_fixed, _flake_test_id, _is_ancestor, _only_measured_after, _requirement_links,
    _stabilized_after, _waiting, _work, ARCHITECTURE, ARCHITECTURE_IMPORTS, broken_by_injection, CAPABILITIES,
    CAPABILITY_STATE, cli_couplings, closed_shown, CONTRACTS_GLOB, covered, cross_check, data_state, deferred,
    derive_flakes, derive_verdicts, derive_work, fold_parts, GROUPS, historical, HISTORY, IMPORTS, INTENT, KEY,
    KINDS, layer_errors, LESSON_STATE, link_contracts, meets, metamodel, PHASE_ITEM, PHASE_TITLE, QUEUE_FILE,
    read_architecture, read_checks, read_configs, read_contracts, read_data, read_intent, read_lessons,
    read_premises, read_problem, read_requests, read_requirements, read_units, read_work, registered,
    REGISTRY_AGGREGATES, request_state, requirement_findings, REQUIREMENTS, SHA256_HEX, source_entries,
    STABILIZES_LINE, STAMP_GLOBS, system_groups, TOOLCHAIN_MANIFEST, VERDICTS, WAITS_ON, WEAKNESS_STATES)
from model_rating import (  # noqa: E402,F401
    architecture_measure, assess_systems, chain_verified, construction_measure,
    decisions_measure, exempted_ids, inventory, is_active, is_weakness, judged, JUDGED_BY_FINDINGS,
    knowledge_measure, link_implemented_by, measures_measure, rate, rate_system, standard_measure,
    validation_measure, verification_measure, work_measure)
from model_report import (  # noqa: E402,F401
    cheaper_path_line, system_line, view)


import json_schema  # noqa: E402
import problem_space  # noqa: E402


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


READERS = (read_decisions, read_units, read_tests, read_rules, read_proposals, read_versions, read_tailoring,
           read_intent, read_problem, read_requirements, read_premises, read_lessons, read_changes, read_escapes,
           read_architecture, read_contracts, read_adrs, read_validations, read_suppliers, read_dependencies,
           read_advisories, read_checks, read_configs, read_data, read_requests,
           read_risks, read_controls, read_vulns, read_threats, read_measures, read_work)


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


def measure(root=ROOT, meta=None, found=None, today=None):
    meta = meta or metamodel(root)
    found = found if found is not None else objects(root)
    errors, warnings = check(meta, found, root, today)
    flagged = {line.split(':', 1)[0] for line in errors + warnings}
    into = incoming(found)
    requirements = [item for item in found.values() if item['type'] == 'REQ' and is_active(meta, item)]
    verified = sum(1 for item in requirements if chain_verified(item, into, found))
    systems = assess_systems(meta, found, into, flagged, root, today)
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
