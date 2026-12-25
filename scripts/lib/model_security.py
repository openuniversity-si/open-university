"""Security and supply in the engineering model: risks, threat models, controls, vulnerabilities, suppliers and components.

A part of scripts/lib/model.py (D-367), which names everything here again: import `model`, not this module."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from model_base import (  # noqa: E402,F401
    _declared, _obj, ROOT, utc_today)
from model_decisions import (  # noqa: E402,F401
    independently_approved)
from model_standard import (  # noqa: E402,F401
    unexercised_rules)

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


def read_risks(root):
    """Security risks (RISK, the Segurança system), one file each (config/security/risks/); the state is the risk
    process's own record: an owner's acceptance is a decision, never derived."""
    return _declared(Path(root), 'config/security/risks/RISK-*.json', 'risk.v1.json', 'RISK',
                     lambda body: [{'type': 'threatens', 'target': asset} for asset in body['assets']])
INERT_STD_STATES = ('dormant', 'draft', 'replaced')
INERT_REQ_STATES = ('draft', 'superseded', 'obsolete')
INERT_DATA_STATES = ('unregistered', 'unprotected', 'unverified')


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


def read_threats(root):
    """Threat models (THREAT), one file each (config/security/threats/): reviewed once a review date is recorded."""
    found = _declared(Path(root), THREATS, 'threat.v1.json', 'THREAT',
                      lambda body: [{'type': 'models', 'target': body['models']}])
    for item in found:
        if 'body' in item:
            item['state'] = 'reviewed' if item['body'].get('reviewed') else 'written'
    return found
