"""Changes (CHG) and escapes (INC) of the engineering model, read from main's merges, and the errata of their trailers.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_base import (  # noqa: E402,F401
    _git, _obj, _read_json)

UNIT_MANIFESTS = 'units/*/unit.json'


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


TRAILER_IMPLEMENTS = re.compile(r'^Implements:\s*(.+)$', re.MULTILINE)
PR_NUMBER = re.compile(r'#([0-9]+)')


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
PHASE_ITEM_NAME = re.compile(r'\b(F[0-9]+[a-z])\b')
