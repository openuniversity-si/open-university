"""scripts/model (PADRAO-DEV F1a): the metamodel as data, the objects of the systems that exist, the check, the chain,
the inventory and the conformance. Hermetic: no network; the error cases run on a temporary checkout."""
# Verifies: REQ-chain-verified
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / 'scripts' / 'lib'))
import model  # noqa: E402
import copy  # noqa: E402

# MODEL-TEST-READ-ONCE (gate-60s): this checkout's objects are read once per run, not once per test (about 3 s each on a
# GitHub runner, fifteen reads in RealRepository and its neighbours): the checkout is read-only here and no test patches
# a reader, so every test still judges the objects the real readers find on it. A temporary checkout (self.root) or
# other readers read afresh; each caller gets its own copy.
_read_objects, _checkout_objects = model.objects, {}


def _objects_once(root=model.ROOT, readers=model.READERS):
    if readers is not model.READERS or Path(root).resolve() != ROOT:
        return _read_objects(root, readers)
    if 'found' not in _checkout_objects:
        _checkout_objects['found'] = _read_objects(root, readers)
    return copy.deepcopy(_checkout_objects['found'])


model.objects = _objects_once


def write(root, path, data):
    target = Path(root) / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(data if isinstance(data, str) else json.dumps(data))


class TinyModel(unittest.TestCase):
    """A metamodel of four types, two systems and three links, and objects built in memory."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-test-'))
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'contracts' / 'model', self.root / 'contracts' / 'model')
        for name, system in (('reqs', 'Requirements'), ('build', 'Build')):
            write(self.root, f'config/model/systems/{name}.json', {'id': name, 'name': system, 'processes': ['p'],
                                                                    'owner': 'administration', 'measure': 'm',
                                                                    'description': 'd'})
        types = {
            'REQ': {'system': 'reqs', 'states': ['draft', 'approved', 'obsolete'], 'inactive_states': ['obsolete'],
                    'covered_by': [{'type': 'ARC', 'link': 'satisfies'}, {'type': 'TEST', 'link': 'verifies'}]},
            'ARC': {'system': 'build', 'states': ['active'], 'covered_by': [{'type': 'UNIT', 'link': 'realizes'}]},
            'UNIT': {'system': 'build', 'states': ['active'], 'must_link': ['realizes']},
            'TEST': {'system': 'build', 'states': ['active'], 'must_link': ['verifies']},
            'VAL': {'system': 'reqs', 'states': ['defined']},
            'CHG': {'system': 'build', 'states': ['merged'], 'must_link': ['implements']},
        }
        for id, item in types.items():
            write(self.root, f'config/model/types/{id}.json', {'id': id, 'name': id.lower(), **item, 'description': 'd'})
        for name, start, end in (('satisfies', ['ARC'], ['REQ']), ('realizes', ['UNIT'], ['ARC']),
                                 ('verifies', ['TEST'], ['REQ']), ('validates', ['VAL'], ['REQ']),
                                 ('derives-from', ['REQ'], ['REQ']), ('implements', ['CHG'], ['REQ'])):
            write(self.root, f'config/model/links/{name}.json', {'name': name, 'from': start, 'to': end,
                                                                 'description': 'd'})
        write(self.root, 'config/model/conformance.json', json.loads((ROOT / 'config/model/conformance.json').read_text()))

    def meta(self):
        return model.metamodel(self.root)

    def objects(self, *items):
        return {item['id']: {'state': 'active', 'source': 'x', 'fingerprint': 'f', 'links': [], **item} for item in items}

    def test_the_tiny_metamodel_is_valid(self):
        self.assertEqual(self.meta()['errors'], [])

    def test_a_link_to_a_type_that_does_not_exist_and_a_system_with_no_type_are_errors(self):
        write(self.root, 'config/model/links/realizes.json', {'name': 'realizes', 'from': ['GHOST'], 'to': ['ARC'],
                                                              'description': 'd'})
        write(self.root, 'config/model/systems/empty.json', {'id': 'empty', 'name': 'E', 'processes': ['p'],
                                                             'owner': 'o', 'measure': 'm', 'description': 'd'})
        errors = self.meta()['errors']
        self.assertTrue(any('link realizes: types GHOST' in error for error in errors), errors)
        self.assertTrue(any('systems empty manage no object type' in error for error in errors), errors)

    def test_a_file_whose_id_is_not_its_name_and_a_file_the_contract_refuses_are_errors(self):
        write(self.root, 'config/model/types/VAL.json', {'id': 'VALIDATION', 'name': 'v', 'system': 'reqs',
                                                         'states': [], 'description': 'd'})
        errors = self.meta()['errors']
        self.assertTrue(any('must equal the file name VAL' in error for error in errors), errors)
        self.assertTrue(any('config/model/types/VAL.json: $.states' in error for error in errors), errors)

    def test_an_unknown_type_a_wrong_state_and_a_link_the_metamodel_forbids_are_errors(self):
        found = self.objects({'id': 'X-1', 'type': 'GHOST'},
                             {'id': 'REQ-1', 'type': 'REQ', 'state': 'done'},
                             {'id': 'UNIT:a', 'type': 'UNIT', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]})
        errors, warnings = model.check(self.meta(), found)
        self.assertEqual(warnings, [])
        self.assertTrue(any(error.startswith('X-1: type GHOST') for error in errors), errors)
        self.assertTrue(any(error.startswith('REQ-1: state done') for error in errors), errors)
        self.assertTrue(any(error.startswith('UNIT:a: a UNIT cannot hold a verifies link') for error in errors), errors)

    def test_a_link_to_an_object_that_does_not_exist_or_changed_is_a_warning(self):
        found = self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'approved'},
                             {'id': 'TEST:a', 'type': 'TEST', 'links': [{'type': 'verifies', 'target': 'REQ-9'},
                                                                        {'type': 'verifies', 'target': 'REQ-1',
                                                                         'fingerprint': 'old'}]})
        errors, warnings = model.check(self.meta(), found)
        self.assertEqual(errors, [])
        self.assertTrue(any('REQ-9, which does not exist' in warning for warning in warnings), warnings)
        self.assertTrue(any('REQ-1 is suspect' in warning for warning in warnings), warnings)
        found['TEST:a']['state'] = 'retired'
        errors, warnings = model.check(self.meta(), found)
        self.assertFalse(any('REQ-9' in warning for warning in warnings),
                         'a retired object is history: what it named and later left is not a broken link')

    def test_the_chain_is_verified_only_with_an_element_a_unit_a_change_a_test_and_a_validation(self):
        chain = [{'id': 'REQ-1', 'type': 'REQ', 'state': 'approved'},
                 {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'links': [{'type': 'implements', 'target': 'REQ-1'}]},
                 {'id': 'ARC-1', 'type': 'ARC', 'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                 {'id': 'UNIT:a', 'type': 'UNIT', 'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                 {'id': 'TEST:a', 'type': 'TEST', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                 {'id': 'VAL-1', 'type': 'VAL', 'state': 'met', 'links': [{'type': 'validates', 'target': 'REQ-1'}]}]
        for missing in range(len(chain)):
            if missing == 0:
                continue
            found = self.objects(*[item for index, item in enumerate(chain) if index != missing])
            self.assertFalse(model.chain_verified(found['REQ-1'], model.incoming(found), found), chain[missing]['id'])
        found = self.objects(*chain)
        self.assertTrue(model.chain_verified(found['REQ-1'], model.incoming(found), found))
        result = model.measure(self.root, self.meta(), found)
        self.assertEqual((result['chain']['verified'], result['chain']['share']), (1, 1))

    def test_an_inactive_requirement_leaves_the_chain_and_a_system_rates_its_conformant_share(self):
        found = self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'obsolete'},
                             {'id': 'UNIT:a', 'type': 'UNIT'},
                             {'id': 'TEST:a', 'type': 'TEST', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]})
        result = model.measure(self.root, self.meta(), found)
        self.assertEqual(result['chain']['active_requirements'], 0)
        build = result['systems']['build']
        self.assertEqual((build['objects'], build['conformant']), (len(['UNIT', 'TEST']), 1))
        self.assertEqual(build['level'], 'P')
        self.assertEqual(result['systems']['reqs']['level'], 'N')

    def test_an_object_no_rule_judges_is_known_not_judged_and_never_conformant(self):
        write(self.root, 'config/model/systems/know.json', {'id': 'know', 'name': 'Knowledge', 'processes': ['p'],
                                                            'owner': 'administration', 'measure': 'm', 'description': 'd'})
        write(self.root, 'config/model/types/K.json', {'id': 'K', 'name': 'known item', 'system': 'know',
                                                       'states': ['active'], 'description': 'd'})
        meta = self.meta()
        self.assertEqual(meta['errors'], [])
        self.assertFalse(model.judged(meta, 'K'))
        self.assertTrue(model.judged(meta, 'UNIT'))
        self.assertTrue(model.judged({'types': {'STD': {}}}, 'STD'), 'the findings of the standard judge its rules')
        many = len('abc')
        found = self.objects(*[{'id': f'K-{n}', 'type': 'K'} for n in range(many)],
                             {'id': 'VAL-1', 'type': 'VAL', 'state': 'defined'})
        result = model.measure(self.root, meta, found)
        known = result['systems']['know']
        self.assertEqual((known['objects'], known['conformant'], known['not_judged'], known['level']), (many, 0, many, 'N'))
        self.assertIn(f'know: N (0 of {many} conformant; {many} not judged: no rule of K; open: K-0, K-1, K-2)',
                      model.summary(result))
        self.assertEqual(result['systems']['reqs']['not_judged'], 1)

    def test_d335_a_system_closes_only_at_full_conformance_and_lists_what_keeps_it_open(self):
        most = model.closed_shown()
        many = most + len('ab')
        found = self.objects({'id': 'ARC-1', 'type': 'ARC'}, {'id': 'UNIT:a', 'type': 'UNIT',
                                                               'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                             *[{'id': f'UNIT:b{n:02}', 'type': 'UNIT'} for n in range(many)])
        result = model.measure(self.root, self.meta(), found)
        build = result['systems']['build']
        self.assertFalse(build['closed'])
        self.assertEqual(build['nonconformant'], [f'UNIT:b{n:02}' for n in range(many)])
        line = next(line for line in model.summary(result).splitlines() if line.lstrip().startswith('build:'))
        self.assertIn('open: UNIT:b00, ', line)
        self.assertIn(f'UNIT:b{most - 1:02} and {many - most} more)', line)
        self.assertNotIn(f'UNIT:b{most:02}', line)
        self.assertIn('stop (D-335): 0 of 2 system(s) closed', model.summary(result))
        one = self.objects({'id': 'ARC-1', 'type': 'ARC'}, {'id': 'UNIT:a', 'type': 'UNIT',
                                                             'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                           {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'links': []},
                           {'id': 'VERD-1', 'type': 'VERD', 'state': 'read', 'fingerprint': None})
        rated = model.rate_system(self.meta(), one, model.incoming(one), set(), 'build')
        self.assertEqual((rated['level'], rated['nonconformant'], rated['closed']), ('L', ['CHG-1'], False))
        rated = model.rate_system(self.meta(), one, model.incoming(one), set(), 'build', {'CHG-1'})
        self.assertEqual((rated['nonconformant'], rated['exempted'], rated['closed']), ([], ['CHG-1'], True),
                         'an object an exemption in force covers does not keep the system open')
        self.assertFalse(model.rate_system(self.meta(), {}, {}, set(), 'build')['closed'], 'no object, nothing closed')
        del one['VERD-1']
        self.assertFalse(model.rate_system(self.meta(), one, model.incoming(one), set(), 'build', {'CHG-1'})['closed'],
                         'while no verdict source is read, a test is not known to pass and its system stays open')

    def test_d335_a_requirement_d331_measures_after_the_stop_keeps_its_system_closable_only_while_measuring(self):
        def found(state):
            return self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'body': {'verification': 'validation'}},
                                {'id': 'ARC-1', 'type': 'ARC', 'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                                {'id': 'VAL-escape-under-1', 'type': 'VAL', 'state': state,
                                 'links': [{'type': 'validates', 'target': 'REQ-1'}]})
        measuring = found('measuring')
        unjudged = {'VAL-escape-under-1'}  # the tiny metamodel has no rule of VAL
        rated = model.rate_system(self.meta(), measuring, model.incoming(measuring), set(), 'reqs', unjudged)
        self.assertEqual((rated['conformant'], rated['measured_after'], rated['nonconformant'], rated['closed']),
                         (0, ['REQ-1'], [], True), 'the level still counts it not conformant')
        missed = found('not-met')
        rated = model.rate_system(self.meta(), missed, model.incoming(missed), set(), 'reqs', unjudged)
        self.assertEqual((rated['measured_after'], rated['nonconformant'], rated['closed']), ([], ['REQ-1'], False))
        del measuring['ARC-1']
        rated = model.rate_system(self.meta(), measuring, model.incoming(measuring), set(), 'reqs', unjudged)
        self.assertEqual(rated['nonconformant'], ['REQ-1'], 'another open rule keeps it open')

    def test_d335_only_an_exemption_in_force_that_a_decision_granted_exempts(self):
        tail = lambda **body: {'id': 'TAIL-x', 'type': 'TAIL', 'state': body.pop('state', 'active'), 'links': [],
                               'source': 'config/standard/tailoring/TAIL-x.json',
                               'body': {'exempts': 'STD-r', 'scope': 'CHG-1*', 'authorized_by': 'D-9',
                                        'valid_until': '2026-12-31', **body}}
        decision = {'id': 'D-9', 'type': 'D', 'state': 'accepted', 'links': []}
        found = self.objects(tail(), decision, {'id': 'CHG-10', 'type': 'CHG'}, {'id': 'CHG-2', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), {'CHG-10'})
        self.assertEqual(model.exempted_ids(found, '2027-01-01'), set(), 'past its validity it is not in force')
        found = self.objects(tail(state='retired'), decision, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), set(), 'an exemption that is not active')
        found = self.objects(tail(authorized_by='D-8'), decision, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), set(), 'no decision of the model granted it')
        session_dec = {**decision, 'authority': 'session'}
        found = self.objects(tail(), session_dec, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), set(), 'a session-decided record cannot exempt')
        self_dec = {**decision, 'authority': 'owner', 'author': 'lane-a', 'approver': 'lane-a'}
        found = self.objects(tail(), self_dec, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), set(), 'an author cannot self-approve an exemption')
        independent_dec = {**decision, 'authority': 'independent', 'author': 'lane-a', 'approver': 'torre'}
        found = self.objects(tail(), independent_dec, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), {'CHG-10'}, 'an independent approver can exempt')
        proposed_dec = {**decision, 'state': 'proposed'}
        found = self.objects(tail(), proposed_dec, {'id': 'CHG-10', 'type': 'CHG'})
        self.assertEqual(model.exempted_ids(found, '2026-11-19'), set(), 'a proposed decision cannot exempt')

    def test_an_object_that_meets_an_unconformant_condition_of_its_type_is_judged_and_not_conformant(self):
        write(self.root, 'config/model/types/VAL.json', {'id': 'VAL', 'name': 'val', 'system': 'reqs', 'states': ['defined'],
                                                         'unconformant_when': [{'blocking': [True], 'settled': [False]}],
                                                         'description': 'd'})
        meta = self.meta()
        self.assertEqual(meta['errors'], [])
        self.assertTrue(model.judged(meta, 'VAL'))
        cases = {'VAL-open': {'blocking': True, 'settled': False}, 'VAL-settled': {'blocking': True, 'settled': True},
                 'VAL-low': {'blocking': False, 'settled': False}}
        found = self.objects(*[{'id': id, 'type': 'VAL', 'state': 'defined', 'body': body} for id, body in cases.items()])
        into = model.incoming(found)
        self.assertEqual({id for id in cases if model.covered(meta, found[id], into, found)}, {'VAL-settled', 'VAL-low'})
        self.assertTrue(model.meets({'state': ['defined']}, found['VAL-low']), 'state is a field of every condition')
        write(self.root, 'config/model/types/VAL.json', {'id': 'VAL', 'name': 'val', 'system': 'reqs', 'states': ['defined'],
                                                         'unconformant_when': [{'state': ['gone']}, {}], 'description': 'd'})
        errors = self.meta()['errors']
        self.assertIn('type VAL: unconformant_when state gone are not states of the type', errors)
        self.assertIn('type VAL: an unconformant_when condition names no field', errors)

    def test_a_requirement_verified_by_validation_is_covered_by_its_own_met_validation_as_the_chain_says(self):
        found = self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'body': {'verification': 'validation'}},
                             {'id': 'ARC-1', 'type': 'ARC', 'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                             {'id': 'VAL-1', 'type': 'VAL', 'state': 'defined',
                              'links': [{'type': 'validates', 'target': 'REQ-1'}]})
        meta, into = self.meta(), model.incoming(found)
        self.assertFalse(model.covered(meta, found['REQ-1'], into, found))
        found['VAL-1']['state'] = 'met'
        self.assertTrue(model.covered(meta, found['REQ-1'], into, found))
        self.assertEqual(model.covered(meta, found['REQ-1'], into, found), model.requirement_tested(found['REQ-1'], into, found))
        del found['REQ-1']['body']['verification']
        self.assertFalse(model.covered(meta, found['REQ-1'], into, found), 'a test is still needed without it')

    def test_a_test_counted_without_a_verdict_source_says_what_it_counts(self):
        found = self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'approved'},
                             {'id': 'TEST:a', 'type': 'TEST', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]})
        result = model.measure(self.root, self.meta(), found)
        self.assertEqual(result['systems']['build']['verdicts_unread'],
                         {'TEST': {'verdict': 'VERD', 'means': 'linked to what they verify'}})
        line = next(line for line in model.summary(result).splitlines() if line.lstrip().startswith('build:'))
        self.assertIn('1 of 1 linked to what they verify; pass state not read: no VERD source', line)
        self.assertNotIn('conformant', line)

    def test_partial_verd_coverage_keeps_verification_open_until_all_active_tests_pass(self):
        # C6 / D-337: any(VERD) must never close verification while active tests lack a pass VERD on HEAD
        meta = self.meta()
        meta['types']['TEST']['covered_by'] = [{'type': 'VERD', 'link': 'evidences'}]
        meta['types']['VERD'] = {'id': 'VERD', 'name': 'verdict', 'system': 'build', 'states': ['pass', 'fail'],
                                 'unconformant_states': ['fail'], 'must_link': ['evidences']}
        meta['links']['evidences'] = {'name': 'evidences', 'from': ['VERD'], 'to': ['TEST']}
        found = self.objects(
            {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved'},
            {'id': 'TEST:a', 'type': 'TEST', 'source': 'scripts/tests/a.test.sh', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
            {'id': 'TEST:b', 'type': 'TEST', 'source': 'apps/web/src/b.test.ts', 'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
            {'id': 'VERD:a', 'type': 'VERD', 'state': 'pass', 'links': [{'type': 'evidences', 'target': 'TEST:a'}]})
        rated = model.rate_system(meta, found, model.incoming(found), set(), 'build')
        self.assertFalse(rated['closed'])
        self.assertEqual(rated['nonconformant'], ['TEST:b'])
        self.assertEqual(rated['verdicts_unread']['TEST']['covered'], 1)
        self.assertEqual(rated['verdicts_unread']['TEST']['total'], len(['a', 'b']))
        self.assertIn('1 of 2 TEST with pass VERD on HEAD', model.system_line(rated))
        # A failing VERD must not satisfy covered_by or close verification
        found['VERD:b'] = {'id': 'VERD:b', 'type': 'VERD', 'state': 'fail', 'source': 'x', 'fingerprint': 'f',
                           'links': [{'type': 'evidences', 'target': 'TEST:b'}]}
        self.assertFalse(model.covered(meta, found['TEST:b'], model.incoming(found), found))
        self.assertFalse(model.rate_system(meta, found, model.incoming(found), set(), 'build')['closed'])
        # 100% pass VERD closes the system
        found['VERD:b']['state'] = 'pass'
        closed = model.rate_system(meta, found, model.incoming(found), set(), 'build')
        self.assertTrue(closed['closed'])
        self.assertEqual(closed['verdicts_unread'], {})
        counted = model.verification_measure(found)
        self.assertEqual((counted['tests'], counted['engine'], counted['site'], counted['with_verd'], counted['share']),
                         (len(['a', 'b']), 1, 1, len(['a', 'b']), 1.0))

    def test_the_inventory_counts_distinct_ids_by_file_name_content_file_and_registry_key(self):
        write(self.root, 'docs/D-1.md', '| D-2 | x |\n| D-2 | again |')
        write(self.root, 'docs/D-3.md', '')
        write(self.root, 'docs/caps/A.md', '')
        write(self.root, 'reg.json', {'properties': {'a.one': {}, 'a.two': {}}})
        write(self.root, 'config/model/inventory/all.json', {
            'id': 'all', 'name': 'all', 'becomes': ['REQ'], 'description': 'd', 'parts': [
                {'kind': 'filename', 'glob': 'docs/D-*.md', 'pattern': '^(D-[0-9]+)\\.md$'},
                {'kind': 'content', 'glob': 'docs/D-1.md', 'pattern': '^\\| (D-[0-9]+) '},
                {'kind': 'files', 'glob': 'docs/caps/*.md'},
                {'kind': 'registry', 'glob': 'reg.json'}]})
        found = self.objects({'id': 'REQ-1', 'type': 'REQ', 'state': 'draft', 'source_id': 'D-3'},
                             {'id': 'D-1', 'type': 'REQ', 'state': 'draft'},
                             {'id': 'a.one', 'type': 'ARC'})
        counted = model.inventory(self.meta(), found, self.root)['all']
        self.assertEqual((counted['ids'], counted['imported']), (len(['D-1', 'D-2', 'D-3', 'A', 'a.one', 'a.two']), 2))
        self.assertEqual(counted['by_type'], {'REQ': counted['imported']})
        write(self.root, 'config/model/inventory/all.json', {
            'id': 'all', 'name': 'all', 'becomes': ['REQ'], 'description': 'd',
            'parts': [{'kind': 'registry', 'glob': 'reg.json', 'pattern': 'two$'}]})
        self.assertEqual(model.inventory(self.meta(), found, self.root)['all']['ids'], 1)

    def test_the_inventory_banner_separates_cataloged_object_types_from_requirements(self):
        write(self.root, 'docs/D-1.md', '')
        write(self.root, 'docs/R-1.md', '')
        write(self.root, 'config/model/inventory/decisions.json', {
            'id': 'decisions', 'name': 'd', 'becomes': ['D', 'REQ'], 'description': 'd',
            'parts': [{'kind': 'filename', 'glob': 'docs/D-*.md', 'pattern': '^(D-[0-9]+)\\.md$'}]})
        write(self.root, 'config/model/inventory/reqs.json', {
            'id': 'reqs', 'name': 'r', 'becomes': ['REQ'], 'description': 'r',
            'parts': [{'kind': 'filename', 'glob': 'docs/R-*.md', 'pattern': '^(R-[0-9]+)\\.md$'}]})
        found = self.objects({'id': 'D-1', 'type': 'D', 'state': 'accepted'},
                             {'id': 'REQ-1', 'type': 'REQ', 'state': 'draft', 'source_id': 'R-1'})
        result = model.measure(self.root, meta=self.meta(), found=found)
        self.assertEqual(result['inventory']['by_type'], {'D': 1, 'REQ': 1})
        self.assertEqual(result['inventory']['requirements'], 1)
        rendered = model.summary(result)
        self.assertIn('inventory: 2 of 2 cataloged id(s) are objects of the model (1 D, 1 REQ)', rendered)
        self.assertNotIn('requirement id(s)', rendered)
        self.assertIn('  decisions: 1 of 1 (1 D)', rendered)
        self.assertIn('  reqs: 1 of 1 (1 REQ)', rendered)


class Rules(unittest.TestCase):
    """The rules of the standard (STD) on a temporary checkout with the real metamodel."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-rules-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model'):
            shutil.copytree(ROOT / folder, self.root / folder)
        write(self.root, 'scripts/lib/guard.py', 'def plan_errors(body):\n    return []\n')
        write(self.root, 'scripts/tests/covers/guard.json', {'script': 'scripts/tests/guard.test.sh',
                                                             'covers': ['scripts/lib/*.py']})
        write(self.root, 'scripts/tests/covers/other.json', {'script': 'scripts/tests/other.test.sh',
                                                             'covers': ['docs/**']})
        self.rule('STD-plan', state='blocking', basis=['D-1'], check={'kind': 'function', 'ref': 'scripts/lib/guard.py:plan_errors'})

    def rule(self, id, **fields):
        body = {'id': id, 'statement': 's', 'state': 'draft', 'owner': 'administration', 'applies_to': ['CHG'],
                'check': {'kind': 'judgment', 'ref': 'docs/x.md'}, **fields}
        write(self.root, f'config/standard/rules/{id}.json', body)

    def found(self):
        items = model.read_rules(self.root)
        merged = {}
        for item in items:
            merged.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        return merged

    def test_a_rule_is_an_object_justified_by_its_decisions_and_verified_by_the_tests_whose_covers_name_its_check(self):
        found = self.found()
        self.assertEqual(found['STD-plan']['links'], [{'type': 'justified-by', 'target': 'D-1'}])
        self.assertEqual(found['TEST:scripts/tests/guard.test.sh']['links'], [{'type': 'verifies', 'target': 'STD-plan'}])
        self.assertNotIn('TEST:scripts/tests/other.test.sh', found)

    def test_a_rule_file_the_contract_refuses_is_an_error(self):
        self.rule('STD-bad', state='enforced')
        found = self.found()
        errors, _ = model.check(model.metamodel(self.root), found)
        self.assertTrue(any(error.startswith('STD:STD-bad: $.state') for error in errors), errors)

    def test_refusals_and_stages_without_a_rule_missing_checks_no_basis_and_no_deadline_are_warnings(self):
        self.rule('STD-gone', check={'kind': 'function', 'ref': 'scripts/lib/guard.py:gone_errors'}, basis=['D-1'])
        self.rule('STD-soon', state='warning', basis=['D-1'], check={'kind': 'gate-stage', 'ref': 'shellcheck'})
        warnings = model.rule_findings(self.found(), self.root,
                                       stops=['scripts/lib/guard.py:plan_errors', 'scripts/lib/guard.py:push_errors'],
                                       stages=['shellcheck', 'schema compat'])
        self.assertIn('scripts/lib/guard.py:push_errors: a refusal with no rule of the standard', warnings)
        self.assertNotIn('scripts/lib/guard.py:plan_errors: a refusal with no rule of the standard', warnings)
        self.assertIn('gate stage schema compat: a stage with no rule of the standard', warnings)
        self.assertIn('STD-gone: function scripts/lib/guard.py:gone_errors does not exist', warnings)
        self.assertIn('STD-soon: in warning with no deadline', warnings)
        self.assertFalse(any(line.startswith('STD-plan') for line in warnings), warnings)

    def test_a_judgment_rule_needs_its_document_and_a_rule_without_basis_is_reported(self):
        self.rule('STD-judge')
        warnings = model.rule_findings(self.found(), self.root, stops=[], stages=[])
        self.assertIn('STD-judge: its check docs/x.md does not exist', warnings)
        self.assertIn('STD-judge: no decision justifies it (basis)', warnings)

    def test_the_seed_has_a_rule_per_refusal_stage_principle_and_the_method_and_never_rewrites_one(self):
        write(self.root, 'scripts/lib/guard.py', 'def push_errors(push):\n    """One commit per push (D-25, D-7). More."""\n')
        write(self.root, model.PRINCIPLES, '### 1. One source of truth\n\n### 2. Contracts first\n\n## Shared contract\n### 3. Not a principle\n')
        write(self.root, model.METHOD, '# method')
        seeds = model.seeds(self.root, stops=['scripts/lib/guard.py:push_errors'], stages=['schema compat'])
        self.assertEqual(sorted(seeds), ['STD-d069-1-one-source-of-truth', 'STD-d069-2-contracts-first',
                                         'STD-gate-schema-compat', 'STD-guard-push-errors', 'STD-metodo'])
        push = seeds['STD-guard-push-errors']
        self.assertEqual((push['statement'], push['basis'], push['state']), ('One commit per push (D-25, D-7).', ['D-7', 'D-25'], 'blocking'))
        self.assertEqual(seeds['STD-d069-2-contracts-first']['check'], {'kind': 'judgment', 'ref': f'{model.PRINCIPLES}#2'})
        written = model.seed_rules(self.root, stops=['scripts/lib/guard.py:push_errors'], stages=['schema compat'])
        self.assertEqual(len(written), len(seeds))
        self.assertEqual(model.seed_rules(self.root, stops=['scripts/lib/guard.py:push_errors'], stages=['schema compat']), [])
        errors, _ = model.check(model.metamodel(self.root), self.found())
        self.assertEqual(errors, [])

    def test_the_standard_measures_its_executable_tested_justified_and_overdue_rules(self):
        self.rule('STD-judge', basis=['D-1'])
        self.rule('STD-late', state='warning', deadline='2026-01-01', check={'kind': 'gate-stage', 'ref': 'shellcheck'})
        self.rule('STD-old', state='replaced', replaced_by='STD-plan')
        found = self.found()
        found['TEST:scripts/tests/guard.test.sh']['fingerprint'] = 'f'
        counted = model.standard_measure(found, today='2026-11-16')
        self.assertEqual(counted, {'rules': len(['plan', 'judge', 'late']), 'blocking': 1, 'warning': 1, 'draft': 1,
                                   'executable': len(['plan', 'late']), 'judgment': 1, 'unreviewed': 0,
                                   'tested': 1, 'justified': len(['plan', 'judge']), 'overdue': 1, 'dormant': 0})

    def test_blocking_or_warning_rules_cannot_be_prose_judgment_or_carry_unreviewed_seed_notes(self):
        write(self.root, 'docs/x.md', '# prose\n')
        self.rule('STD-prose-blocking', state='blocking', basis=['D-1'], check={'kind': 'judgment', 'ref': 'docs/x.md'})
        self.rule('STD-seeded-blocking', state='blocking', basis=['D-1'], note=model.SEED_NOTE,
                  check={'kind': 'function', 'ref': 'scripts/lib/guard.py:plan_errors'})
        self.rule('STD-prose-draft', state='draft', basis=['D-1'], check={'kind': 'judgment', 'ref': 'docs/x.md'})
        found = self.found()
        warnings = model.rule_findings(found, self.root, stops=[], stages=[])
        self.assertIn('STD-prose-blocking: blocking rule has no executable check (judgment)', warnings)
        self.assertIn('STD-seeded-blocking: blocking rule still carries an unreviewed seed note', warnings)
        self.assertFalse(any(line.startswith('STD-prose-draft:') for line in warnings), warnings)
        counted = model.standard_measure(found, today='2026-11-16')
        self.assertEqual(counted['unreviewed'], 1)
        self.assertEqual(counted['judgment'], len(['prose-blocking', 'prose-draft']))

    def test_a_dormant_rule_counts_in_no_enforcement_measure_and_needs_no_basis_while_dormant(self):
        # D-326: dormant, named by the decision that stopped its tooling; it keeps its file, check and test
        self.rule('STD-asleep', state='dormant', dormant_by='D-314',
                  check={'kind': 'function', 'ref': 'scripts/lib/guard.py:plan_errors'})
        self.rule('STD-unnamed', state='dormant', basis=['D-1'])
        self.rule('STD-awake', state='blocking', basis=['D-1'], dormant_by='D-314')
        found = self.found()
        meta = model.metamodel(ROOT)
        errors, _ = model.check(model.metamodel(self.root), found)
        self.assertEqual([line for line in errors if 'STD-' in line], [])
        warnings = model.rule_findings(found, self.root, stops=[], stages=[])
        self.assertNotIn('STD-asleep: no decision justifies it (basis)', warnings)
        self.assertIn('STD-unnamed: dormant with no decision that stopped its tooling (dormant_by)', warnings)
        self.assertIn('STD-awake: dormant_by D-314 on a rule in blocking', warnings)
        self.assertFalse(model.is_active(meta, found['STD-asleep']))
        self.assertTrue(model.is_active(meta, found['STD-plan']))
        found['TEST:scripts/tests/guard.test.sh']['fingerprint'] = 'f'
        counted = model.standard_measure(found, today='2026-11-16')
        self.assertEqual((counted['rules'], counted['dormant']), (len(['plan', 'awake']), len(['asleep', 'unnamed'])))
        self.assertEqual(counted['tested'], len(['plan']))  # the dormant rule's test still runs, but verifies no control

    def test_a_blocking_gate_stage_rule_whose_stage_tower_gate_skips_is_an_error(self):
        # D-326: blocking means tower/gate or the pre-push check runs the check
        write(self.root, model.VERIFIER, "SKIPPED = ('pr metadata',)  # a stage the live gate does not run\n")
        self.assertEqual(model.skipped_stages(self.root), ['pr metadata'])
        self.rule('STD-gate-pr-metadata', state='blocking', basis=['D-1'],
                  check={'kind': 'gate-stage', 'ref': 'pr metadata'})
        self.rule('STD-gate-asleep', state='dormant', dormant_by='D-314',
                  check={'kind': 'gate-stage', 'ref': 'pr metadata'})
        self.rule('STD-gate-shellcheck', state='blocking', basis=['D-1'],
                  check={'kind': 'gate-stage', 'ref': 'shellcheck'})
        errors = model.skipped_stage_errors(self.found(), self.root)
        self.assertEqual([line.split(':', 1)[0] for line in errors], ['STD-gate-pr-metadata'])
        write(self.root, model.VERIFIER, 'SKIPPED = ()\n')
        self.assertEqual(model.skipped_stage_errors(self.found(), self.root), [])


class TargetsFull(unittest.TestCase):
    """D-337 on a temporary checkout: a limit below the whole with no exemption in force is an error of the model."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-targets-'))
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'contracts' / 'model', self.root / 'contracts' / 'model')
        write(self.root, 'config/model/conformance.json', json.loads((ROOT / 'config/model/conformance.json').read_text()))
        self.top = json.loads((ROOT / 'contracts/model/validation.v1.json').read_text())[
            'properties']['measure']['properties']['percentile']['maximum']
        val_gate = json.loads((ROOT / 'config/validation/VAL-gate-60s.json').read_text())
        self.gate = json.loads((ROOT / 'config/problem' / f'{val_gate["nc"]}.json').read_text())  # seconds, at the whole
        self.half = 1 / len('ab')

    def val(self, id, **body):
        return {id: {'id': id, 'type': 'VAL', 'state': 'defined', 'source': f'config/validation/{id}.json', 'links': [],
                     'body': {'id': id, 'measure': {'kind': 'model-share', 'name': 'reflexion'}, 'comparator': 'gte',
                              'threshold': 1, **body}}}

    def key(self, name, default, **schema):
        write(self.root, f'config/registry/{name.split(".", 1)[0]}/{name}.json', {'type': 'number', 'default': default,
                                                                                 **schema})

    def tail(self, scope, decision=None, **body):
        body = {'id': 'TAIL-x', 'exempts': model.TARGETS_RULE, 'scope': scope, 'reason': 'r', 'owner': 'administration',
                'authorized_by': 'D-337', 'valid_until': '2026-12-31', 'state': 'active', **body}
        dec = ({'id': 'D-337', 'type': 'D', 'state': 'accepted', 'authority': 'owner', 'links': []}
               if decision is None else decision)
        out = {'TAIL-x': {'id': 'TAIL-x', 'type': 'TAIL', 'state': body['state'], 'source': 'x', 'links': [],
                          'body': body}}
        if dec:
            out[dec['id']] = dec
        return out

    def errors(self, found):
        return model.target_errors(found, self.root, '2026-11-19')

    def test_a_threshold_below_1_on_a_share_in_a_config_validation_fails_and_the_whole_passes(self):
        errors = self.errors(self.val('VAL-share', threshold=1 - self.half))
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith('VAL-share: its share model-share gte 0.5 accepts less than the whole'),
                        errors)
        self.assertIn('D-337, STD-targets-full', errors[0])
        self.assertEqual(self.errors(self.val('VAL-share')), [])

    def test_a_failure_share_accepted_above_0_fails_and_none_passes(self):
        escape = {'measure': {'kind': 'escape-rate'}, 'comparator': 'lte'}
        self.assertEqual(len(self.errors(self.val('VAL-escape', **escape, threshold=self.half))), 1)
        self.assertEqual(self.errors(self.val('VAL-escape', **escape, threshold=0)), [])

    def test_a_run_durations_percentile_below_the_whole_fails_and_its_seconds_are_not_judged(self):
        sample = {key: self.gate[key] for key in ('measure', 'comparator', 'threshold')}
        self.assertEqual(self.errors(self.val('VAL-gate', **sample)), [], 'seconds at the whole sample pass')
        sample['measure'] = {**sample['measure'], 'percentile': self.top - 1}
        errors = self.errors(self.val('VAL-gate', **sample))
        self.assertEqual(len(errors), 1)
        self.assertIn(f'its percentile {self.top - 1}', errors[0])
        spend = {'measure': {'kind': 'aws-spend', 'max_age_days': 1}, 'comparator': 'lte', 'threshold': self.top}
        self.assertEqual(self.errors(self.val('VAL-spend', **spend)), [], 'dollars are not a share')

    def test_a_registry_percentile_a_failure_share_a_tolerance_and_the_flake_excuse_short_of_the_whole_fail(self):
        self.key('slo.percentile', self.top - 1, maximum=self.top)
        self.key('slo.gate_failure_rate_max_percent', 1, maximum=self.top)
        self.key('budgets.regression_tolerance_percent', 1)
        write(self.root, 'config/registry/gate-flake/gate-flake.enabled.json', {'type': 'boolean', 'default': True})
        self.key('slo.train_queue_time_p95_s', self.top)  # seconds: not a share
        self.key('medir.quantiles', [self.half])  # a report-only scale
        errors = self.errors({})
        self.assertEqual(sorted(line.split(':', 1)[0] for line in errors),
                         ['budgets.regression_tolerance_percent', 'gate-flake.enabled', 'slo.gate_failure_rate_max_percent',
                          'slo.percentile'], errors)
        self.key('slo.percentile', self.top, maximum=self.top)
        self.key('slo.gate_failure_rate_max_percent', 0, maximum=self.top)
        self.key('budgets.regression_tolerance_percent', 0)
        write(self.root, 'config/registry/gate-flake/gate-flake.enabled.json', {'type': 'boolean', 'default': False})
        self.assertEqual(self.errors({}), [])

    def test_an_acceptance_that_names_a_conformance_level_fails(self):
        write(self.root, 'config/programs/x.json', {'accept_level': 'L'})
        errors = self.errors({})
        self.assertEqual(len(errors), 1)
        self.assertIn('accept_level L, a conformance level instead of full conformance', errors[0])

    def test_only_an_exemption_in_force_with_an_owner_lets_a_slack_stand(self):
        self.key('slo.percentile', self.top - 1, maximum=self.top)
        self.assertEqual(self.errors(self.tail('slo.percentile')), [])
        self.assertEqual(self.errors(self.tail('config/registry/slo/*')), [], 'a scope is a glob of the path too')
        for late in ({'valid_until': '2026-11-18'}, {'state': 'expired'}, {'owner': ''}, {'exempts': 'STD-other'}):
            self.assertEqual(len(self.errors(self.tail('slo.percentile', **late))), 1, late)
        for bad in ({}, {'id': 'D-337', 'type': 'D', 'state': 'accepted', 'authority': 'session', 'links': []},
                    {'id': 'D-337', 'type': 'D', 'state': 'accepted', 'authority': 'self', 'links': []},
                    {'id': 'D-337', 'type': 'D', 'state': 'accepted', 'authority': 'owner',
                     'author': 'lane-1', 'approver': 'lane-1', 'links': []},
                    {'id': 'D-337', 'type': 'D', 'state': 'proposed', 'authority': 'owner', 'links': []}):
            self.assertEqual(len(self.errors(self.tail('slo.percentile', decision=bad))), 1, bad)
        independent = {'id': 'D-337', 'type': 'D', 'state': 'accepted', 'authority': 'independent',
                       'author': 'lane-1', 'approver': 'torre', 'links': []}
        self.assertEqual(self.errors(self.tail('slo.percentile', decision=independent)), [])

    def test_this_checkout_holds_every_target_at_the_whole_or_exempted(self):
        found = model.objects(ROOT)
        self.assertEqual(model.target_errors(found, ROOT, lapsed=[]), [])
        # D-365: an exemption that expired fails the suite of main, or the change that touches it, never another change
        self.assertEqual(model.lapse_findings(found, ROOT, judged=os.environ.get(model.JUDGED_ENV))[0], [])
        self.assertEqual(found[model.TARGETS_RULE]['state'], 'blocking')

    def test_an_expired_exemption_fails_main_and_only_warns_a_change_that_does_not_touch_it(self):
        def git(*args):
            return subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', *args], cwd=self.root, check=True,
                                  capture_output=True, text=True).stdout.strip()

        def commit(message):
            git('add', '-A')
            git('commit', '-q', '-m', message)
            return git('rev-parse', 'HEAD')
        day, late = '2026-12-25', '2026-12-19'
        self.key('slo.percentile', self.top - 1, maximum=self.top)
        found = self.tail('slo.percentile', valid_until=late)
        git('init', '-q', '-b', 'main')
        base = commit('base')
        write(self.root, 'other.txt', 'x')
        commit('an unrelated change')
        self.assertEqual(model.target_errors(found, self.root, day, []), [])  # the expired one is judged apart
        errors, warnings = model.lapse_findings(found, self.root, day, base)
        self.assertEqual((errors, len(warnings)), ([], 1))
        for part in ('TAIL-x', 'slo.percentile', 'D-337', late):  # its id, scope, decision and date
            self.assertIn(part, warnings[0])
        self.assertEqual(len(model.lapse_findings(found, self.root, day)[1]), 1)  # nothing judged: a warning too
        errors, warnings = model.lapse_findings(found, self.root, day, model.MAIN_JUDGED)
        self.assertEqual((len(errors), warnings), (1, []))
        self.assertIn('EXPIRED exemption TAIL-x', '\n'.join(self.expired_lines(found, day)))
        self.assertEqual(len(model.lapse_findings(found, self.root, day, 'no-such-ref')[0]), 1)
        self.key('slo.percentile', self.top - 1 - 1, maximum=self.top)
        commit('loosens what it exempted')
        self.assertEqual(len(model.lapse_findings(found, self.root, day, base)[0]), 1)
        for bad in ({'state': 'revoked'}, {'decision': {'id': 'D-337', 'type': 'D', 'state': 'accepted',
                                                         'authority': 'session', 'links': []}}):
            refused = self.tail('slo.percentile', **{'valid_until': late, **bad})
            self.assertEqual(len(model.target_errors(refused, self.root, day, [])), 1, bad)  # refused as before

    def test_the_gate_names_main_and_the_base_as_the_model_reads_them(self):
        import verify_commit
        self.assertEqual(verify_commit.JUDGED_ENV, model.JUDGED_ENV)
        self.assertEqual(verify_commit.judged({}, 'abc', True), {model.JUDGED_ENV: model.MAIN_JUDGED})
        self.assertEqual(verify_commit.judged({}, 'abc', False), {model.JUDGED_ENV: 'abc'})

    def expired_lines(self, found, day):
        return [f'EXPIRED exemption {tail["id"]}' for tail in model.management_measure(found, day)['expired_exemptions']]


class StandardManagement(unittest.TestCase):
    """Proposals, versions and exemptions of the standard on a temporary checkout with the real metamodel."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-management-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model'):
            shutil.copytree(ROOT / folder, self.root / folder)
        import config
        current = config.get('coordinator.padrao_version')
        self.current = current
        older, newer = f'v{int(current[1:]) - 1}', f'v{int(current[1:]) + 1}'
        for name in (older, current, newer):
            write(self.root, f'docs/padrao/{name}/padrao.json', {'rules': [{'id': 'save-often', 'file': 'save-often.md'}]})
        self.older, self.newer = older, newer
        write(self.root, 'docs/process/rule-challenges/RC-001.md', '# RC-001\n- Status: changed\n- D: D-9\n')
        write(self.root, 'docs/process/rule-challenges/RC-002.md', '# RC-002\n- Status: open\n- D: none\n')
        write(self.root, 'config/standard/rules/STD-padrao-save-often.json', {
            'id': 'STD-padrao-save-often', 'statement': 's', 'state': 'draft', 'owner': 'administration',
            'applies_to': ['WORK'], 'check': {'kind': 'judgment', 'ref': 'docs/x.md'}})

    def found(self):
        merged = {}
        for reader in (model.read_rules, model.read_proposals, model.read_versions, model.read_tailoring):
            for item in reader(self.root):
                merged.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        return merged

    def test_a_rule_challenge_is_a_proposal_whose_status_and_decision_are_read_where_it_is(self):
        found = self.found()
        self.assertEqual((found['PROP-RC-001']['state'], found['PROP-RC-001']['links']),
                         ('applied', [{'type': 'decided-by', 'target': 'D-9'}]))
        self.assertEqual((found['PROP-RC-002']['state'], found['PROP-RC-002']['links']), ('open', []))

    def test_every_status_a_rule_challenge_may_have_maps_to_a_proposal_state(self):
        import rule_challenges
        self.assertEqual(set(model.CHALLENGE_STATE), set(rule_challenges.STATUSES))
        self.assertEqual(model.CHALLENGE_STATE['upheld'], 'rejected')
        self.assertEqual(model.CHALLENGE_STATE['lifted'], 'applied')

    def test_the_version_the_coordinator_names_is_effective_the_older_superseded_the_newer_a_draft(self):
        found = self.found()
        states = {id: item['state'] for id, item in found.items() if item['type'] == 'VER'}
        self.assertEqual(states, {f'VER-{self.older}': 'superseded', f'VER-{self.current}': 'effective',
                                  f'VER-{self.newer}': 'draft'})
        self.assertEqual(found[f'VER-{self.current}']['links'], [{'type': 'contains', 'target': 'STD-padrao-save-often'}])
        self.assertEqual(found[f'VER-{self.older}']['links'], [])

    def test_a_version_file_contains_the_whole_catalog_and_an_exemption_links_its_rule_and_decision(self):
        write(self.root, 'config/standard/versions/VER-v99.json', {'id': 'VER-v99', 'state': 'draft', 'statement': 's',
                                                                  'contains': 'catalog', 'supersedes': f'VER-{self.current}'})
        write(self.root, 'config/standard/tailoring/TAIL-x.json', {
            'id': 'TAIL-x', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-x/**', 'reason': 'r',
            'authorized_by': 'D-9', 'valid_until': '2026-01-01', 'state': 'active'})
        found = self.found()
        self.assertEqual(found['VER-v99']['links'], [{'type': 'contains', 'target': 'STD-padrao-save-often'},
                                                     {'type': 'supersedes', 'target': f'VER-{self.current}'}])
        self.assertEqual(found['TAIL-x']['links'], [{'type': 'exempts', 'target': 'STD-padrao-save-often'},
                                                    {'type': 'authorized-by', 'target': 'D-9'}])
        _, warnings = model.management_findings(found, '2026-11-16')
        self.assertIn('TAIL-x: active past its validity 2026-01-01', warnings)

    def test_an_exemption_may_name_its_owner_and_an_empty_owner_is_refused(self):
        body = {'id': 'TAIL-x', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-x/**', 'reason': 'r',
                'owner': 'administration', 'authorized_by': 'D-9', 'valid_until': '2026-01-01', 'state': 'active'}
        write(self.root, 'config/standard/tailoring/TAIL-x.json', body)
        self.assertEqual(self.found()['TAIL-x']['body']['owner'], 'administration')
        write(self.root, 'config/standard/tailoring/TAIL-x.json', {**body, 'owner': ''})
        self.assertTrue(self.found()['TAIL:TAIL-x']['problems'])

    def test_open_proposals_with_no_deadline_or_past_it_and_two_effective_versions_are_reported(self):
        write(self.root, 'config/standard/proposals/PROP-late.json', {
            'id': 'PROP-late', 'statement': 's', 'state': 'open', 'owner': 'administration',
            'changes': ['STD-padrao-save-often'], 'deadline': '2026-01-01'})
        write(self.root, 'config/standard/proposals/PROP-done.json', {
            'id': 'PROP-done', 'statement': 's', 'state': 'applied', 'owner': 'administration',
            'changes': ['STD-padrao-save-often']})
        found = self.found()
        errors, warnings = model.management_findings(found, '2026-11-16')
        self.assertEqual(errors, [])
        self.assertIn('PROP-RC-002: an open proposal with no deadline', warnings)
        self.assertIn('PROP-late: past its deadline 2026-01-01', warnings)
        self.assertIn('PROP-done: applied with no decision', warnings)
        counted = model.management_measure(found, '2026-11-16')
        self.assertEqual((counted['proposals'], counted['open'], counted['undated'], counted['overdue'], counted['closed']),
                         (len(['RC-001', 'RC-002', 'late', 'done']), len(['RC-002', 'late']), 1, 1, len(['RC-001', 'done'])))
        found['VER-v99'] = {**found[f'VER-{self.current}'], 'id': 'VER-v99'}
        errors, _ = model.management_findings(found, '2026-11-16')
        self.assertEqual(len(errors), 1)

    def test_unapproved_active_exemption_warns_and_is_reported_separately_from_owner_approved(self):
        write(self.root, 'config/standard/tailoring/TAIL-owner.json', {
            'id': 'TAIL-owner', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-a/**', 'reason': 'r',
            'owner': 'administration', 'authorized_by': 'D-10', 'valid_until': '2026-12-31', 'state': 'active'})
        write(self.root, 'config/standard/tailoring/TAIL-indep.json', {
            'id': 'TAIL-indep', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-c/**', 'reason': 'r',
            'owner': 'administration', 'authorized_by': 'D-12', 'valid_until': '2026-12-31', 'state': 'active'})
        write(self.root, 'config/standard/tailoring/TAIL-self.json', {
            'id': 'TAIL-self', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-b/**', 'reason': 'r',
            'owner': 'administration', 'authorized_by': 'D-11', 'valid_until': '2026-12-31', 'state': 'active'})
        write(self.root, 'config/standard/tailoring/TAIL-same-actor.json', {
            'id': 'TAIL-same-actor', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-d/**', 'reason': 'r',
            'owner': 'administration', 'authorized_by': 'D-13', 'valid_until': '2026-12-31', 'state': 'active'})
        write(self.root, 'config/standard/tailoring/TAIL-revoked.json', {
            'id': 'TAIL-revoked', 'exempts': 'STD-padrao-save-often', 'scope': 'units/engine-e/**', 'reason': 'r',
            'owner': 'administration', 'authorized_by': 'D-11', 'valid_until': '2026-12-31', 'state': 'revoked'})
        found = self.found()
        found['D-10'] = {'id': 'D-10', 'type': 'D', 'state': 'accepted', 'authority': 'owner', 'links': []}
        found['D-11'] = {'id': 'D-11', 'type': 'D', 'state': 'accepted', 'authority': 'session', 'links': []}
        found['D-12'] = {'id': 'D-12', 'type': 'D', 'state': 'accepted', 'authority': 'independent',
                         'author': 'lane-1', 'approver': 'torre', 'links': []}
        found['D-13'] = {'id': 'D-13', 'type': 'D', 'state': 'accepted', 'authority': 'owner',
                         'author': 'lane-1', 'approver': 'lane-1', 'links': []}
        _, warnings = model.management_findings(found, '2026-11-19')
        self.assertTrue(any('TAIL-self: active exemption without independent approval (D-11: session-decided' in w for w in warnings), warnings)
        self.assertTrue(any('TAIL-same-actor: active exemption without independent approval (D-13: self-approved' in w for w in warnings), warnings)
        for clean in ('TAIL-owner:', 'TAIL-indep:', 'TAIL-revoked:'):
            self.assertFalse(any(w.startswith(clean) for w in warnings), warnings)
        counted = model.management_measure(found, '2026-11-19')
        approved_ids = ('TAIL-indep', 'TAIL-owner')
        unapproved_ids = ('TAIL-same-actor', 'TAIL-self')
        self.assertEqual((counted['exemptions'], counted['unapproved_exemptions']), (len(approved_ids), len(unapproved_ids)))
        self.assertEqual([(item['id'], item['approved'], item['valid_until']) for item in counted['active_exemptions']],
                         [('TAIL-indep', True, '2026-12-31'), ('TAIL-owner', True, '2026-12-31'),
                          ('TAIL-same-actor', False, '2026-12-31'), ('TAIL-self', False, '2026-12-31')])


class Requirements(unittest.TestCase):
    """Intentions, needs and requirements on a temporary checkout with the real metamodel."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-requirements-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model'):
            shutil.copytree(ROOT / folder, self.root / folder)
        for path in (self.root / 'config/model/inventory').glob('*.json'):
            path.unlink()
        write(self.root, 'config/intent/INT-ladder.json', {'id': 'INT-ladder', 'statement': '1,000 PRs a day',
                                                            'state': 'active', 'owner': 'Daniel', 'source': 'docs/SEMENTE.md#3'})
        write(self.root, 'config/intent/NEED-throughput.json', {'id': 'NEED-throughput', 'statement': 'many PRs',
                                                                'state': 'proposed', 'owner': 'Daniel',
                                                                'refines': ['INT-ladder'], 'source': 'x'})
        write(self.root, 'docs/CONTRACT.md', '- **INV-A1** Every course has one owner.\n- **G-B2** A batch is whole.\n')
        write(self.root, 'config/model/inventory/contract.json', {
            'id': 'contract', 'name': 'c', 'becomes': ['REQ'], 'description': 'd',
            'parts': [{'kind': 'content', 'glob': 'docs/CONTRACT.md', 'pattern': '\\b((?:INV|G)-[A-Z0-9-]+)'}]})
        write(self.root, 'config/registry/slo.json', {'properties': {'slo.gate_p95_s': {'description': 'The gate p95.'},
                                                                     'slo.producer': {'description': 'A name.'}}})
        write(self.root, 'config/model/inventory/slo.json', {
            'id': 'slo', 'name': 's', 'becomes': ['REQ'], 'description': 'd',
            'parts': [{'kind': 'registry', 'glob': 'config/registry/slo.json', 'pattern': '_p95_s$'}]})

    def found(self, *readers):
        merged = {}
        for reader in readers or (model.read_intent, model.read_requirements):
            for item in reader(self.root):
                merged.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        return merged

    def test_intentions_and_needs_are_objects_and_a_need_refines_its_intention(self):
        found = self.found()
        self.assertEqual((found['INT-ladder']['type'], found['NEED-throughput']['type']), ('INT', 'NEED'))
        self.assertEqual(found['NEED-throughput']['links'], [{'type': 'refines', 'target': 'INT-ladder'}])

    def test_an_import_reads_a_sources_requirements_where_they_are_with_the_batch_state(self):
        write(self.root, 'config/requirements/imports/contract.json', {'id': 'contract', 'type': 'product',
                                                                       'state': 'obsolete', 'owner': 'Daniel',
                                                                       'retired_by': 'D-111'})
        write(self.root, 'config/requirements/imports/slo.json', {'id': 'slo', 'type': 'quality', 'state': 'approved',
                                                                  'owner': 'administration',
                                                                  'derives_from': {'*': 'NEED-throughput'},
                                                                  'overrides': {'slo.gate_p95_s': {'state': 'superseded',
                                                                                                    'retired_by': 'D-314'}}})
        found = self.found()
        req = found['REQ-contract-inv-a1']
        self.assertEqual((req['state'], req['source_id'], req['source']), ('obsolete', 'INV-A1', 'docs/CONTRACT.md'))
        self.assertIn('Every course has one owner', req['body']['statement'])
        self.assertIn('REQ-contract-g-b2', found)
        self.assertEqual(found['REQ-slo-slo-gate-p95-s']['links'], [{'type': 'derives-from', 'target': 'NEED-throughput'}])
        self.assertEqual((found['REQ-slo-slo-gate-p95-s']['state'], found['REQ-slo-slo-gate-p95-s']['body']['retired_by']),
                         ('superseded', 'D-314'))
        self.assertNotIn('REQ-slo-slo-producer', found)
        self.assertEqual(model.requirement_findings(found), [])

    def test_an_import_override_carries_implemented_by_into_its_requirement(self):
        # D-332: an import's overrides.<id> may name the merged change that implements that requirement
        write(self.root, 'config/requirements/imports/slo.json', {
            'id': 'slo', 'type': 'quality', 'state': 'approved', 'owner': 'administration',
            'derives_from': {'*': 'NEED-throughput'},
            'overrides': {'slo.gate_p95_s': {'state': 'approved', 'implemented_by': ['CHG-initial']}}})
        found = self.found()
        self.assertEqual(found['REQ-slo-slo-gate-p95-s']['body']['implemented_by'], ['CHG-initial'])
        self.assertNotIn('problems', found['REQ-slo-slo-gate-p95-s'])

    def test_a_batch_import_implemented_by_applies_to_its_requirements(self):
        write(self.root, 'config/requirements/imports/contract.json', {
            'id': 'contract', 'type': 'product', 'state': 'approved', 'owner': 'Daniel',
            'derives_from': {'*': 'NEED-throughput'}, 'implemented_by': ['CHG-161']})
        found = self.found()
        self.assertEqual(found['REQ-contract-inv-a1']['body']['implemented_by'], ['CHG-161'])
        self.assertEqual(found['REQ-contract-g-b2']['body']['implemented_by'], ['CHG-161'])
        self.assertNotIn('problems', found['REQ-contract-inv-a1'])

    def test_active_requirements_without_test_links_stay_honestly_unverified_and_pass_check(self):
        write(self.root, 'config/requirements/imports/contract.json', {
            'id': 'contract', 'type': 'product', 'state': 'approved', 'owner': 'Daniel',
            'derives_from': {'*': 'NEED-throughput'}, 'implemented_by': ['CHG-161']})
        write(self.root, 'config/architecture/ARC-web.json', {
            'id': 'ARC-web', 'kind': 'component', 'name': 'Site', 'statement': 'Site', 'state': 'active',
            'owner': 'Daniel', 'satisfies': ['REQ-contract-inv-a1', 'REQ-contract-g-b2'], 'depends_on': [], 'layer': 1})
        found = self.found(model.read_intent, model.read_requirements, model.read_architecture)
        found['CHG-161'] = {'id': 'CHG-161', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'c', 'links': []}
        model.link_implemented_by(found)
        meta = model.metamodel(self.root)
        errors, _ = model.check(meta, found)
        self.assertEqual(errors, [])
        states = model.requirement_states(found)
        self.assertEqual(states['REQ-contract-inv-a1'], 'implemented')
        self.assertEqual(states['REQ-contract-g-b2'], 'implemented')
        into = model.incoming(found)
        self.assertFalse(model.covered(meta, found['REQ-contract-inv-a1'], into, found))
        self.assertFalse(model.covered(meta, found['REQ-contract-g-b2'], into, found))

    def test_a_decision_record_with_status_proposed_stays_proposed(self):
        write(self.root, 'docs/domain/decisions/D-999.md',
              '---\nnumber: D-999\nstatus: proposed\ntime: 22/11 13:47 BRT\npremises: none\n'
              'proof: scripts/tests/test_model.py\n---\nPending owner decision.\n')
        found = {item['id']: item for item in model.read_decisions(self.root)}
        self.assertEqual(found['D-999']['state'], 'proposed')
        self.assertEqual(model.row_state('proposed'), 'proposed')

    def test_a_requirement_file_links_its_need_and_decision_and_gaps_are_warnings(self):
        write(self.root, 'config/requirements/REQ-gate-60s.json', {
            'id': 'REQ-gate-60s', 'type': 'constraint', 'statement': 'The gate answers in 60 s.', 'state': 'approved',
            'owner': 'Daniel', 'derives_from': ['NEED-throughput'], 'basis': ['D-314'], 'source': 'x'})
        write(self.root, 'config/requirements/REQ-alone.json', {
            'id': 'REQ-alone', 'type': 'quality', 'statement': 's', 'state': 'approved', 'owner': 'o', 'source': 'x'})
        write(self.root, 'config/requirements/REQ-old.json', {
            'id': 'REQ-old', 'type': 'quality', 'statement': 's', 'state': 'obsolete', 'owner': 'o', 'source': 'x'})
        write(self.root, 'config/requirements/imports/nowhere.json', {'id': 'nowhere', 'type': 'quality',
                                                                      'state': 'approved', 'owner': 'o'})
        found = self.found()
        self.assertEqual(found['REQ-gate-60s']['links'], [{'type': 'derives-from', 'target': 'NEED-throughput'},
                                                          {'type': 'justified-by', 'target': 'D-314'}])
        warnings = model.requirement_findings(found)
        self.assertIn('REQ-alone: derives from no need', warnings)
        self.assertIn('REQ-old: obsolete with no decision that retired it', warnings)
        errors, _ = model.check(model.metamodel(self.root), found)
        self.assertTrue(any(error.startswith('REQ:nowhere: names no inventory source') for error in errors), errors)


class Changes(unittest.TestCase):
    """Changes read from the merges of a temporary git repository."""

    def setUp(self):
        import subprocess
        self.root = Path(tempfile.mkdtemp(prefix='model-changes-'))
        self.addCleanup(shutil.rmtree, self.root)
        def git(*args):
            subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', *args], cwd=self.root, check=True,
                           capture_output=True)
        self.git = git
        git('init', '-q', '-b', 'main')
        write(self.root, 'a.txt', 'a')
        git('add', '.')
        git('commit', '-q', '-m', 'start')
        git('checkout', '-q', '-b', 'work')
        write(self.root, 'b.txt', 'b')
        git('add', '.')
        git('commit', '-q', '-m', 'work: b\n\nImplements: REQ-a, UNIT:x')
        git('checkout', '-q', 'main')
        git('merge', '-q', '--no-ff', 'work', '-m', 'Merge pull request #5 from org/work')

    def test_a_merge_is_a_change_and_its_commits_implements_trailers_are_links(self):
        found = {item['id']: item for item in model.read_changes(self.root)}
        self.assertEqual(list(found), ['CHG-5', 'CHG-initial'], 'the root commit is the initial tree (D-332)')
        self.assertEqual(found['CHG-5']['state'], 'merged')
        self.assertEqual(found['CHG-5']['links'], [{'type': 'implements', 'target': 'REQ-a'},
                                                   {'type': 'implements', 'target': 'UNIT:x'}])

    def merge(self, number, message):
        self.git('checkout', '-q', '-b', f'b{number}')
        write(self.root, f'f{number}.txt', str(number))
        self.git('add', '.')
        self.git('commit', '-q', '-m', message)
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', f'b{number}', '-m', f'Merge pull request #{number} from org/b{number}')

    def test_a_fixes_pr_trailer_is_an_escape_introduced_by_the_change_it_names_and_fixed_by_its_own(self):
        self.merge(6, 'fix: a\n\nFixes-PR: #5')
        self.merge(7, 'fix: a again, and an unknown one\n\nFixes-PR: 5, 99, 7')
        self.merge(8, 'docs: n')
        found = {item['id']: item for item in model.read_escapes(self.root)}
        self.assertEqual(sorted(found), ['INC-escape-5', 'INC-escape-99'], 'one escape per escaped change; none of itself')
        self.assertEqual(found['INC-escape-5']['state'], 'resolved')
        self.assertEqual(found['INC-escape-5']['links'], [
            {'type': 'introduced-by', 'target': 'CHG-5'}, {'type': 'violates', 'target': 'REQ-escape-under-1'},
            {'type': 'fixed-by', 'target': 'CHG-7'}, {'type': 'fixed-by', 'target': 'CHG-6'}])
        self.assertEqual(found['INC-escape-99']['body'], {'escaped': 'CHG-99', 'fixed_by': ['CHG-7'], 'by': ['fixes_pr']})

    def test_escapes_are_also_derived_from_full_suite_failures_reverts_and_post_merge_errata(self):
        import runs
        import subprocess
        def rev(ref):
            return subprocess.run(['git', 'rev-parse', ref], cwd=self.root, capture_output=True, text=True, check=True).stdout.strip()
        sha5 = rev('HEAD')
        commit5 = rev('HEAD^2')
        six, seven, eight = (int(digit) for digit in '678')
        self.merge(six, 'feat: six')
        sha6 = rev('HEAD')
        self.merge(seven, f'Revert "five"\n\nThis reverts commit {commit5}.')
        sha7 = rev('HEAD')
        self.merge(eight, 'fix: eight')
        sha8 = rev('HEAD')
        # full-suite failure episode on CHG-6 resolved by CHG-8 (CHG-7 stays inside the same red episode)
        write(self.root, runs.VERDICTS_FILE, {'check': 'full-suite', 'at': '2026-01-01T00:00:00Z', 'runs': [
            {'sha': sha8, 'id': len('abcd'), 'conclusion': 'success', 'completed': '2026-01-01T00:04:00Z'},
            {'sha': sha7, 'id': len('abc'), 'conclusion': 'failure', 'completed': '2026-01-01T00:03:00Z'},
            {'sha': sha6, 'id': len('ab'), 'conclusion': 'failure', 'completed': '2026-01-01T00:02:00Z'},
            {'sha': sha5, 'id': 1, 'conclusion': 'success', 'completed': '2026-01-01T00:01:00Z'}]})
        # post-merge erratum correcting CHG-5 after merge (plus a same-PR erratum that must not count as an escape)
        self.git('checkout', '-q', '-b', 'b9')
        write(self.root, 'f9.txt', 'nine')
        self.git('add', 'f9.txt')
        self.git('commit', '-q', '-m', 'feat: nine\n\nImplements: REQ-wrong')
        commit9 = rev('HEAD')
        write(self.root, model.ERRATA, {'errata': [
            {'change': 'CHG-5', 'sha': sha5, 'was': 'REQ-a', 'is': None, 'why': 'post-merge fix'},
            {'commit': commit9, 'was': 'REQ-wrong', 'is': None, 'why': 'same-pr fix'}]})
        self.git('add', model.ERRATA)
        self.git('commit', '-q', '-m', 'errata: fix five and nine')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', 'b9', '-m', 'Merge pull request #9 from org/b9')
        found = {item['id']: item for item in model.read_escapes(self.root)}
        self.assertEqual(sorted(found), ['INC-escape-5', 'INC-escape-6'], 'same-PR erratum on CHG-9 is no escape')
        self.assertEqual(found['INC-escape-5']['state'], 'resolved')
        self.assertEqual(found['INC-escape-5']['body']['fixed_by'], ['CHG-7', 'CHG-9'])
        self.assertEqual((found['INC-escape-6']['state'], found['INC-escape-6']['body']['fixed_by']),
                         ('resolved', ['CHG-8']))
        # an unfixed full-suite failure on HEAD produces an open incident (nonconformant under INC.json)
        sha9 = rev('HEAD')
        write(self.root, runs.VERDICTS_FILE, {'check': 'full-suite', 'at': '2026-01-01T00:00:00Z', 'runs': [
            {'sha': sha9, 'id': len('abcde'), 'conclusion': 'failure', 'completed': '2026-01-01T00:05:00Z'},
            {'sha': sha8, 'id': len('abcd'), 'conclusion': 'success', 'completed': '2026-01-01T00:04:00Z'}]})
        open_found = {item['id']: item for item in model.read_escapes(self.root)}
        self.assertEqual((open_found['INC-escape-9']['state'], open_found['INC-escape-9']['body']['fixed_by']),
                         ('open', []))
        meta = model.metamodel()
        self.assertTrue(model.judged(meta, 'INC'))
        req = {'id': model.ESCAPE_REQUIREMENT, 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': []}
        graph = {**open_found, req['id']: req}
        into = model.incoming(graph)
        self.assertTrue(model.covered(meta, graph['INC-escape-5'], into, graph), 'resolved linked escape is conformant')
        self.assertFalse(model.covered(meta, graph['INC-escape-9'], into, graph), 'open escape stays nonconformant')

    def test_the_escape_rate_is_the_share_of_the_windows_changes_an_escape_was_introduced_by(self):
        self.merge(6, 'fix: a\n\nFixes-PR: 5')
        self.merge(7, 'fix: a again\n\nFixes-PR: 5')
        found = {item['id']: item for item in model.read_escapes(self.root)}
        body = {'measure': {'kind': 'escape-rate'}, 'window': {'kind': 'merges', 'size': len('abc')}}
        self.assertEqual(model.measured(body, found, self.root, '2026-01-01'), (1 / len('abc'), True),
                         'CHG-5 counts once, the fixes count nothing')
        body['window']['size'] = len('ab')
        self.assertEqual(model.measured(body, found, self.root, '2026-01-01'), (0, True), 'CHG-5 is out of the window')
        body['window']['size'] = len('abcd')
        self.assertEqual(model.measured(body, found, self.root, '2026-01-01')[1], False, 'short of merges: measuring')

    def test_the_units_a_merges_diff_touched_are_implements_links_from_the_diff_that_implement_no_requirement(self):
        import units
        shutil.copytree(ROOT / 'config/registry', self.root / 'config/registry')
        (self.root / 'contracts/units').mkdir(parents=True)
        shutil.copy(ROOT / 'contracts/units/unit.v1.json', self.root / 'contracts/units/unit.v1.json')
        write(self.root, 'units/x/unit.json', {'id': 'x', 'purpose': 'p', 'cell': 'engine', 'owner': 'engine-lane',
                                               'paths': ['src/x/**'], 'requires': {}})
        write(self.root, 'units/y/unit.json', {'id': 'y', 'purpose': 'p', 'cell': 'engine', 'owner': 'engine-lane',
                                               'paths': ['src/y/**'], 'requires': {}})
        units.reset()
        self.addCleanup(units.reset)
        self.git('add', 'units')
        self.git('commit', '-q', '-m', 'units')
        for number, branch, path, message in ((6, 'code', 'src/x/a.py', 'code: x\n\nImplements: REQ-c'),
                                              (7, 'both', 'src/y/b.py', 'both: y\n\nImplements: UNIT:y'),
                                              (8, 'docs', 'docs/n.md', 'docs: n')):
            self.git('checkout', '-q', '-b', branch)
            write(self.root, path, 'v')
            self.git('add', path)
            self.git('commit', '-q', '-m', message)
            self.git('checkout', '-q', 'main')
            self.git('merge', '-q', '--no-ff', branch, '-m', f'Merge pull request #{number} from org/{branch}')
        found = {item['id']: item for item in model.read_changes(self.root)}
        self.assertEqual(found['CHG-6']['links'], [{'type': 'implements', 'target': 'REQ-c'},
                                                   {'type': 'implements', 'target': 'UNIT:x', 'source': 'diff'}])
        self.assertEqual(found['CHG-7']['links'], [{'type': 'implements', 'target': 'UNIT:y'}], 'a trailer names it')
        self.assertEqual(found['CHG-8']['links'], [], 'a docs-only merge changes no unit')
        self.assertEqual(found['CHG-5']['links'], [{'type': 'implements', 'target': 'REQ-a'},
                                                   {'type': 'implements', 'target': 'UNIT:x'}], 'no unit path touched')
        found['REQ-x'] = {'id': 'REQ-x', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                          'body': {'type': 'quality'}}
        found['UNIT:x'] = {'id': 'UNIT:x', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f', 'links': []}
        into = model.incoming(found)
        self.assertFalse(model.implemented(found['REQ-x'], into, found), 'a diff-derived unit link implements no REQ')

    def test_a_script_tests_pass_state_on_head_is_read_from_the_newest_full_suite_run_on_a_commit_head_contains(self):
        import runs
        import subprocess
        def head():
            return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.root, capture_output=True, text=True).stdout.strip()
        judged = head()
        self.merge(6, 'six')
        tests = {f'TEST:scripts/tests/{name}.test.sh': {'id': f'TEST:scripts/tests/{name}.test.sh', 'type': 'TEST',
                                                        'state': 'active', 'source': f'scripts/tests/{name}.test.sh',
                                                        'fingerprint': 'f', 'links': []} for name in ('a', 'b')}
        asked = []
        def select(paths):
            asked.append(paths)
            return ['scripts/tests/b.test.sh']
        def verdicts(*conclusions, select=select):
            shas = [head(), judged, 'f' * len(judged)]
            write(self.root, runs.VERDICTS_FILE, {'check': 'full-suite', 'at': '2026-01-01T00:00:00Z', 'runs': [
                {'sha': sha, 'id': index, 'conclusion': conclusion, 'completed': '2026-01-01T00:00:00Z'}
                for index, (sha, conclusion) in enumerate(zip(shas, conclusions)) if conclusion]})
            found = copy.deepcopy(tests)
            model.derive_verdicts(found, self.root, select=select)
            return {id: (item['state'], item['body']['sha'], item['links']) for id, item in found.items() if item['type'] == 'VERD'}
        self.assertEqual(verdicts('success'), {
            f'VERD:scripts/tests/{name}.test.sh': ('pass', head(), [{'type': 'evidences', 'target': f'TEST:scripts/tests/{name}.test.sh'}])
            for name in ('a', 'b')}, 'a green run on HEAD itself: every script test passes, nothing is selected again')
        self.assertEqual(asked, [])
        self.assertEqual(list(verdicts(None, 'success')), ['VERD:scripts/tests/a.test.sh'],
                         'a green run on an older commit: the tests the diff to HEAD selects again have no verdict')
        self.assertEqual(asked, [['f6.txt']])
        self.assertEqual(verdicts(None, 'failure'), {}, 'the newest run is red: it names no red test')
        self.assertEqual(verdicts('failure', 'success'), {}, 'an older green run is no evidence past a newer red one')
        self.assertEqual(verdicts(None, None, 'success'), {}, 'a run on a commit HEAD does not contain is not read')
        found = {**copy.deepcopy(tests), 'VERD:x': {'id': 'VERD:x', 'type': 'VERD', 'state': 'pass', 'fingerprint': 'v',
                                                    'links': [{'type': 'evidences', 'target': 'TEST:scripts/tests/a.test.sh'}]}}
        meta, into = model.metamodel(), model.incoming(found)
        self.assertTrue(model.covered(meta, found['VERD:x'], into, found))
        found['VERD:x']['state'] = 'fail'
        self.assertFalse(model.covered(meta, found['VERD:x'], into, found), 'a red verdict is not conformant')
        self.assertIn('VERD', {kind for kind in meta['types'] if model.judged(meta, kind)})

    def test_web_check_runs_evidence_unchanged_site_unit_tests_never_e2e_or_dirty_web(self):
        import runs
        import subprocess
        def head():
            return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.root, capture_output=True, text=True).stdout.strip()
        web_tests = {
            'TEST:apps/web/src/a.test.ts': {'id': 'TEST:apps/web/src/a.test.ts', 'type': 'TEST', 'state': 'active',
                                            'source': 'apps/web/src/a.test.ts', 'fingerprint': 'f', 'links': []},
            'TEST:apps/web/e2e/a11y.spec.ts': {'id': 'TEST:apps/web/e2e/a11y.spec.ts', 'type': 'TEST', 'state': 'active',
                                               'source': 'apps/web/e2e/a11y.spec.ts', 'fingerprint': 'f', 'links': []}}
        before = head()
        write(self.root, runs.VERDICTS_FILE, {'check': 'full-suite', 'web_check': 'web', 'at': '2026-01-01T00:00:00Z',
                                              'runs': [], 'web_runs': [
                                                  {'sha': before, 'id': 1, 'conclusion': 'success', 'completed': '2026-01-01T00:00:00Z'}]})
        found = copy.deepcopy(web_tests)
        model.derive_verdicts(found, self.root, select=lambda paths: [])
        self.assertEqual([id for id, item in found.items() if item['type'] == 'VERD'], ['VERD:apps/web/src/a.test.ts'],
                         'web.yml runs pnpm test/test:int (.test.ts), never Playwright e2e (.spec.ts)')
        # Touching apps/web invalidates the older green web run
        write(self.root, 'apps/web/src/page.ts', 'export const x = 1;\n')
        self.git('add', 'apps/web/src/page.ts')
        self.git('commit', '-q', '-m', 'web: edit')
        dirty = copy.deepcopy(web_tests)
        model.derive_verdicts(dirty, self.root, select=lambda paths: [])
        self.assertEqual([id for id, item in dirty.items() if item['type'] == 'VERD'], [])
        # A red web run gives no verdict
        write(self.root, runs.VERDICTS_FILE, {'check': 'full-suite', 'web_check': 'web', 'at': '2026-01-01T00:00:00Z',
                                              'runs': [], 'web_runs': [
                                                  {'sha': head(), 'id': 0, 'conclusion': 'failure', 'completed': '2026-01-01T00:00:00Z'}]})
        red = copy.deepcopy(web_tests)
        model.derive_verdicts(red, self.root, select=lambda paths: [])
        self.assertEqual([id for id, item in red.items() if item['type'] == 'VERD'], [])

    def test_a_shallow_clone_is_refused_with_the_fix_named_not_judged(self):
        import subprocess
        model.full_history(self.root)
        clone = self.root.parent / (self.root.name + '-shallow')
        self.addCleanup(shutil.rmtree, clone, True)
        subprocess.run(['git', 'clone', '-q', '--depth', '1', f'file://{self.root}', str(clone)], check=True)
        with self.assertRaisesRegex(model.ModelError, 'fetch --unshallow'):
            model.full_history(clone)

    def test_an_erratum_corrects_a_wrong_implements_trailer_and_one_that_matches_nothing_is_an_error(self):
        import subprocess
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=self.root, capture_output=True, text=True).stdout.strip()
        def read(*errata):
            write(self.root, model.ERRATA, {'errata': [{'change': 'CHG-5', 'sha': sha, 'why': 'a typo', **entry}
                                                       for entry in errata]})
            return {item['id']: item for item in model.read_changes(self.root)}['CHG-5']
        dropped = read({'was': 'REQ-a', 'is': None})
        self.assertEqual((dropped['links'], dropped.get('problems')), ([{'type': 'implements', 'target': 'UNIT:x'}], None))
        renamed = read({'was': 'REQ-a', 'is': 'REQ-b'})
        self.assertEqual(renamed['links'][0], {'type': 'implements', 'target': 'REQ-b'})
        for wrong in ({'was': 'REQ-none', 'is': None}, {'was': 'REQ-a', 'is': None, 'why': ' '},
                      {'was': 'REQ-a', 'is': None, 'change': 'CHG-9'}):
            stale = read(wrong)
            self.assertEqual(len(stale['problems']), 1, wrong)
            self.assertIn({'type': 'implements', 'target': 'REQ-a'}, stale['links'], 'a wrong erratum corrects nothing')
        meta, found = model.metamodel(), {'CHG-5': stale}
        self.assertTrue(any(line.startswith('CHG-5: erratum') for line in model.check(meta, found)[0]))
        commit = subprocess.run(['git', 'rev-parse', 'HEAD^2'], cwd=self.root, capture_output=True, text=True).stdout.strip()
        write(self.root, model.ERRATA, {'errata': [{'commit': commit, 'was': 'REQ-a', 'is': None, 'why': 'a typo'}]})
        held = {item['id']: item for item in model.read_changes(self.root)}['CHG-5']
        self.assertEqual((held['links'], held.get('problems')), ([{'type': 'implements', 'target': 'UNIT:x'}], None),
                         'an erratum by the commit that carries the trailer corrects whichever merge holds it')

    def test_a_retired_unit_is_read_from_the_commit_that_deleted_it_and_its_earlier_changes_still_implement_it(self):
        import units
        shutil.copytree(ROOT / 'config/registry', self.root / 'config/registry')
        (self.root / 'contracts/units').mkdir(parents=True)
        shutil.copy(ROOT / 'contracts/units/unit.v1.json', self.root / 'contracts/units/unit.v1.json')
        gone = {'id': 'gone', 'purpose': 'p', 'cell': 'engine', 'owner': 'engine-lane', 'paths': ['src/gone/**'],
                'requires': {}}
        write(self.root, 'units/x/unit.json', {'id': 'x', 'purpose': 'p', 'cell': 'engine', 'owner': 'engine-lane',
                                               'paths': ['src/x/**'], 'requires': {}})
        write(self.root, 'units/gone/unit.json', gone)
        units.reset()
        self.addCleanup(units.reset)
        self.git('add', 'units')
        self.git('commit', '-q', '-m', 'units')
        self.git('checkout', '-q', '-b', 'old')
        write(self.root, 'src/gone/a.py', 'v')
        self.git('add', 'src')
        self.git('commit', '-q', '-m', 'old: gone')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', 'old', '-m', 'Merge pull request #6 from org/old')
        self.git('rm', '-q', '-r', 'units/gone', 'src/gone')
        self.git('commit', '-q', '-m', 'retire gone')
        units.reset()
        read = {item['id']: item for item in model.read_units(self.root)}
        self.assertEqual((read['UNIT:gone']['state'], read['UNIT:gone']['links']), ('retired', []))
        self.assertEqual(read['UNIT:x']['state'], 'active')
        self.assertTrue(read['UNIT:gone']['source'].endswith('^:units/gone/unit.json'))
        found = {item['id']: item for item in model.read_changes(self.root)}
        self.assertEqual(found['CHG-6']['links'], [{'type': 'implements', 'target': 'UNIT:gone', 'source': 'diff'}])
        meta = model.metamodel()
        self.assertFalse(model.is_active(meta, read['UNIT:gone']), 'a retired unit is counted by no system')
        restored = {**gone, 'purpose': 'back'}
        write(self.root, 'units/gone/unit.json', restored)
        self.assertEqual([item['state'] for item in model.read_units(self.root) if item['id'] == 'UNIT:gone'], ['active'],
                         'a manifest the tree holds again is the live unit, never a second, retired one')

    def test_a_requirement_is_implemented_by_a_merged_change_and_verified_when_a_test_also_verifies_it(self):
        found = {item['id']: item for item in model.read_changes(self.root)}
        found['REQ-a'] = {'id': 'REQ-a', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                          'body': {'type': 'quality'}}
        found['REQ-b'] = {'id': 'REQ-b', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                          'body': {'type': 'constraint'}}
        self.assertEqual(model.requirement_states(found), {'REQ-a': 'implemented', 'REQ-b': 'approved'})
        found['TEST:t'] = {'id': 'TEST:t', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                           'links': [{'type': 'verifies', 'target': 'REQ-a'}]}
        self.assertEqual(model.requirement_states(found)['REQ-a'], 'verified')
        counted = model.requirements_measure(found)
        self.assertEqual((counted['active'], counted['implemented'], counted['verified'], counted['with_test']), (len(['REQ-a', 'REQ-b']), 1, 1, 1))
        self.assertEqual(counted['by_type'], {'constraint': 1, 'quality': 1})

    def test_with_verification_requires_a_passing_verdict_or_met_validation(self):
        found = {
            'REQ-test': {'id': 'REQ-test', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                         'body': {'type': 'quality'}},
            'REQ-val': {'id': 'REQ-val', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                        'body': {'type': 'quality', 'verification': 'validation'}},
            'TEST:t': {'id': 'TEST:t', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                       'links': [{'type': 'verifies', 'target': 'REQ-test'}]},
            'TEST:v': {'id': 'TEST:v', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                       'links': [{'type': 'verifies', 'target': 'REQ-val'}]},
            'VERD:v': {'id': 'VERD:v', 'type': 'VERD', 'state': 'pass', 'fingerprint': 'f',
                       'links': [{'type': 'evidences', 'target': 'TEST:v'}]},
            'VAL-v': {'id': 'VAL-v', 'type': 'VAL', 'state': 'not-met', 'fingerprint': 'f',
                      'links': [{'type': 'validates', 'target': 'REQ-val'}],
                      'body': {'measure': {'kind': 'code-scan', 'paths': ['none/**']}, 'comparator': 'lte', 'threshold': 0}},
        }
        # TEST without VERD and validation-verified REQ with not-met VAL (even with a unit test VERD) count 0
        self.assertEqual(model.requirements_measure(found)['with_verification'], 0)
        found['VERD:t'] = {'id': 'VERD:t', 'type': 'VERD', 'state': 'fail', 'fingerprint': 'f',
                           'links': [{'type': 'evidences', 'target': 'TEST:t'}]}
        self.assertEqual(model.requirements_measure(found)['with_verification'], 0, 'red VERD does not count')
        found['VERD:t']['state'] = 'pass'
        self.assertEqual(model.requirements_measure(found)['with_verification'], 1, 'passing VERD counts REQ-test')
        # NC-requirements-tested (alphabetically before VAL-v) derives after VAL-v so it sees VAL-v met
        found['NC-requirements-tested'] = {
            'id': 'NC-requirements-tested', 'type': 'NC', 'state': 'defined', 'fingerprint': 'f', 'links': [],
            'body': {'measure': {'kind': 'model-share', 'name': 'requirements-tested'}, 'comparator': 'gte', 'threshold': 1}}
        model.derive_validations(found, self.root, self.git_today())
        self.assertEqual((found['VAL-v']['state'], found['NC-requirements-tested']['state'],
                          found['NC-requirements-tested']['measured']), ('met', 'met', 1.0))

    def test_the_decisions_measure_counts_states_proofs_and_records_edited_after_they_were_written(self):
        write(self.root, 'docs/domain/decisions/D-1.md', 'one')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'D-1')
        write(self.root, 'docs/domain/decisions/D-1.md', 'one, edited')
        write(self.root, 'docs/domain/decisions/D-2.md', 'two')
        self.git('add', '.')
        self.git('commit', '-q', '-m', 'edit D-1, write D-2')
        found = {'D-1': {'id': 'D-1', 'type': 'D', 'state': 'accepted', 'fingerprint': 'f', 'links': [],
                         'proof': {'outcome': 'proven', 'missing': [], 'outside': []},
                         'proof_cases': ['scripts/tests/t.test.sh › test_a']},
                 'D-2': {'id': 'D-2', 'type': 'D', 'state': 'superseded', 'fingerprint': 'f', 'links': []},
                 'D-3': {'id': 'D-3', 'type': 'D', 'state': 'proposed', 'fingerprint': 'f', 'links': []},
                 'TEST:t': {'id': 'TEST:t', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'verifies', 'target': 'D-1'}]}}
        # Without a passing VERD on HEAD, D-1 has a test and a case but is not counted as proven.
        counted = model.decisions_measure(found, self.root)
        self.assertEqual(counted, {'by_state': {'accepted': 1, 'proposed': 1, 'superseded': 1}, 'accepted': 1,
                                   'proven': 0, 'with_test': 1, 'with_case': 1, 'edited_records': 1,
                                   'table_proofs': {'proven': 1}})
        found['VERD:t'] = {'id': 'VERD:t', 'type': 'VERD', 'state': 'pass', 'fingerprint': 'f',
                           'links': [{'type': 'evidences', 'target': 'TEST:t'}]}
        counted = model.decisions_measure(found, self.root)
        self.assertEqual((counted['proven'], counted['with_test'], counted['with_case']), (1, 1, 1))
        found['D-1']['proof'] = {'outcome': 'dangling', 'missing': ['t'], 'outside': []}
        self.assertEqual(model.decisions_measure(found, self.root)['table_proofs'], {'dangling': 1})
        self.assertEqual(model.decisions_measure(found, self.root)['with_case'], 0)

    def test_a_validation_state_is_derived_from_its_measure_never_written(self):
        def val(id, measure, comparator, threshold, window=None):
            body = {'id': id, 'statement': 's', 'validates': ['NEED-x'], 'owner': 'o', 'measure': measure,
                    'comparator': comparator, 'threshold': threshold, **({'window': window} if window else {})}
            return {'id': id, 'type': 'VAL', 'state': 'defined', 'fingerprint': 'f', 'links': [], 'body': body}
        today = self.git_today()
        found = {item['id']: item for item in (
            val('VAL-pace', {'kind': 'merges-per-day'}, 'gte', 1, {'kind': 'days', 'size': 1}),
            val('VAL-fast', {'kind': 'merges-per-day'}, 'gte', len(['a', 'b']), {'kind': 'days', 'size': 1}),
            val('VAL-fix', {'kind': 'trailer-rate', 'trailer': 'Fixes-PR'}, 'lte', 0, {'kind': 'merges', 'size': 1}),
            val('VAL-long', {'kind': 'trailer-rate', 'trailer': 'Fixes-PR'}, 'lte', 0, {'kind': 'merges', 'size': len('long')}),
            val('VAL-none', {'kind': 'unwired', 'source': 'x'}, 'lte', 0))}
        model.derive_validations(found, self.root, today)
        self.assertEqual({id: item['state'] for id, item in found.items()},
                         {'VAL-pace': 'met', 'VAL-fast': 'not-met', 'VAL-fix': 'met', 'VAL-long': 'measuring',
                          'VAL-none': 'defined'})

    def test_an_incident_count_reads_the_records_of_its_kind_inside_the_window(self):
        today = self.git_today()
        write(self.root, 'docs/operations/incidents/I-1.md', f'---\nid: I-1\nkind: owner-stop\ntime: {today}T00:00:00Z\n---\n')
        write(self.root, 'docs/operations/incidents/I-2.md', f'---\nid: I-2\nkind: owner-stop\ntime: {self.git_day()}T00:00:00Z\n---\n')
        write(self.root, 'docs/operations/incidents/I-3.md', f'---\nid: I-3\nkind: gate-red\ntime: {self.git_day()}T00:00:00Z\n---\n')
        body = {'measure': {'kind': 'incident-count', 'incident': 'owner-stop'}, 'window': {'kind': 'days', 'size': 1}}
        self.assertEqual(model.measured(body, {}, self.root, today), (1, True))
        body['window']['size'] = len('long')
        self.assertEqual(model.measured(body, {}, self.root, today)[1], False)

    def test_an_incident_count_never_claims_met_from_a_missing_or_gitignored_folder(self):
        today, day = self.git_today(), self.git_day()
        body = {'measure': {'kind': 'incident-count', 'incident': 'owner-stop'}, 'window': {'kind': 'days', 'size': 1},
                'comparator': 'lte', 'threshold': 0}
        # missing folder with full window: stays measuring, never false-green (0 <= 0)
        self.assertEqual(model.measured(body, {}, self.root, today), (0, False))
        # gitignored empty folder: still stays measuring
        write(self.root, '.gitignore', '/docs/operations/\n')
        (self.root / 'docs/operations/incidents').mkdir(parents=True, exist_ok=True)
        self.assertEqual(model.measured(body, {}, self.root, today), (0, False))
        # unobserved empty snapshot (D-350) never claims met, with or without a timestamp
        write(self.root, model.INCIDENTS_SNAPSHOT, {'at': None, 'observed': False, 'incidents': []})
        self.assertEqual(model.measured(body, {}, self.root, today), (0, False))
        write(self.root, model.INCIDENTS_SNAPSHOT, {'at': f'{today}T00:00:00Z', 'observed': False, 'incidents': []})
        self.assertEqual(model.measured(body, {}, self.root, today), (0, False))
        # fresh observed tracked snapshot with 0 incidents makes the window observable and met
        write(self.root, model.INCIDENTS_SNAPSHOT, {'at': f'{today}T00:00:00Z', 'observed': True, 'incidents': []})
        self.assertEqual(model.measured(body, {}, self.root, today), (0, True))
        # stale snapshot cannot confirm 0 incidents
        write(self.root, model.INCIDENTS_SNAPSHOT, {'at': '2020-01-01T00:00:00Z', 'observed': True, 'incidents': []})
        self.assertEqual(model.measured(body, {}, self.root, today), (0, False))
        # incident in snapshot + same id in local folder is deduplicated and immediately fails threshold
        write(self.root, model.INCIDENTS_SNAPSHOT, {'at': f'{today}T00:00:00Z', 'observed': True, 'incidents': [
            {'id': 'I-dup', 'kind': 'owner-stop', 'time': f'{day}T00:00:00Z', 'status': 'open'}]})
        write(self.root, 'docs/operations/incidents/I-dup.md', f'---\nid: I-dup\nkind: owner-stop\ntime: {day}T00:00:00Z\n---\n')
        self.assertEqual(model.measured(body, {}, self.root, today), (1, True))

    def test_a_code_scan_finds_a_sleep_inside_a_loop_and_not_one_outside(self):
        write(self.root, 'lib/poll.py', 'import time\nwhile True:\n    time.sleep(1)\ntime.sleep(1)\n')
        write(self.root, 'lib/poll.sh', '#!/usr/bin/env bash\nsleep 1\nuntil ready; do\n  sleep 2\ndone\n')
        write(self.root, 'lib/tests/t.py', 'import time\nwhile True:\n    time.sleep(1)\n')
        self.assertEqual(model.polling_sites(self.root, ['lib/**/*'], ['lib/tests/**/*']), ['lib/poll.py:3', 'lib/poll.sh:4'])

    def test_a_composite_validation_is_met_only_when_all_of_its_validations_are(self):
        def val(id, measure, comparator='lte', threshold=0):
            body = {'id': id, 'statement': 's', 'validates': ['NEED-x'], 'owner': 'o', 'measure': measure,
                    'comparator': comparator, 'threshold': threshold, 'window': {'kind': 'days', 'size': 1}}
            return {'id': id, 'type': 'VAL', 'state': 'defined', 'fingerprint': 'f', 'links': [], 'body': body}
        today = self.git_today()
        found = {item['id']: item for item in (
            val('VAL-all', {'kind': 'all-met', 'of': ['VAL-pace', 'VAL-none']}),
            val('VAL-pace', {'kind': 'merges-per-day'}, 'gte', 1),
            val('VAL-none', {'kind': 'unwired', 'source': 'x'}))}
        model.derive_validations(found, self.root, today)
        self.assertEqual(found['VAL-all']['state'], 'measuring')
        found['VAL-none']['body']['measure'] = {'kind': 'merges-per-day'}
        model.derive_validations(found, self.root, today)
        self.assertEqual(found['VAL-all']['state'], 'not-met')
        found['VAL-none']['body']['comparator'] = 'gte'
        model.derive_validations(found, self.root, today)
        self.assertEqual(found['VAL-all']['state'], 'met')

    def git_day(self):
        import subprocess
        return subprocess.run(['git', 'log', '-1', '--format=%ad', '--date=short'], cwd=self.root, capture_output=True,
                              text=True, check=True).stdout.strip()

    def git_today(self):
        from datetime import date, timedelta
        import subprocess
        day = subprocess.run(['git', 'log', '-1', '--format=%ad', '--date=short'], cwd=self.root, capture_output=True,
                             text=True, check=True).stdout.strip()
        return (date.fromisoformat(day) + timedelta(days=1)).isoformat()

    def test_a_requirements_chain_needs_a_validation_that_is_met(self):
        chain = {'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': []},
                 'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                           'links': [{'type': 'implements', 'target': 'REQ-1'}]},
                 'ARC-1': {'id': 'ARC-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                           'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                 'UNIT:a': {'id': 'UNIT:a', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                 'TEST:a': {'id': 'TEST:a', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                 'VAL-1': {'id': 'VAL-1', 'type': 'VAL', 'state': 'not-met', 'fingerprint': 'f',
                           'links': [{'type': 'validates', 'target': 'REQ-1'}]}}
        self.assertFalse(model.chain_verified(chain['REQ-1'], model.incoming(chain), chain))
        chain['VAL-1']['state'] = 'met'
        self.assertTrue(model.chain_verified(chain['REQ-1'], model.incoming(chain), chain))

    def test_a_runtime_requirement_is_verified_by_its_own_validation_met_in_place_of_a_test(self):
        chain = {'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': [],
                           'body': {'verification': 'validation'}},
                 'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                           'links': [{'type': 'implements', 'target': 'REQ-1'}]},
                 'ARC-1': {'id': 'ARC-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                           'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                 'UNIT:a': {'id': 'UNIT:a', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                 'VAL-1': {'id': 'VAL-1', 'type': 'VAL', 'state': 'not-met', 'fingerprint': 'f',
                           'links': [{'type': 'validates', 'target': 'REQ-1'}]}}
        self.assertFalse(model.chain_verified(chain['REQ-1'], model.incoming(chain), chain))
        chain['VAL-1']['state'] = 'met'
        self.assertTrue(model.chain_verified(chain['REQ-1'], model.incoming(chain), chain))
        del chain['REQ-1']['body']['verification']
        self.assertFalse(model.chain_verified(chain['REQ-1'], model.incoming(chain), chain))

    def test_a_link_whose_only_open_validation_is_measured_after_the_stop_holds_while_it_is_measuring(self):
        # D-331: VAL-ladder-1 and VAL-escape-under-1 count in no stop condition while measuring, never while not met
        def chain(validations, verification=None):
            found = {'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f',
                               'links': [{'type': 'derives-from', 'target': 'NEED-1'}],
                               'body': {'verification': verification} if verification else {}},
                     'NEED-1': {'id': 'NEED-1', 'type': 'NEED', 'state': 'active', 'fingerprint': 'f', 'links': []},
                     'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                               'links': [{'type': 'implements', 'target': 'REQ-1'}]},
                     'ARC-1': {'id': 'ARC-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                               'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                     'UNIT:a': {'id': 'UNIT:a', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                                'links': [{'type': 'realizes', 'target': 'ARC-1'}]}}
            if not verification:
                found['TEST:a'] = {'id': 'TEST:a', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                                   'links': [{'type': 'verifies', 'target': 'REQ-1'}]}
            for ident, (state, target) in validations.items():
                found[ident] = {'id': ident, 'type': 'VAL', 'state': state, 'fingerprint': 'f',
                                'links': [{'type': 'validates', 'target': target}]}
            return model.chain_verified(found['REQ-1'], model.incoming(found), found)
        self.assertTrue(chain({'VAL-escape-under-1': ('measuring', 'NEED-1')}))
        self.assertTrue(chain({'VAL-ladder-1': ('measuring', 'NEED-1'), 'VAL-2': ('met', 'REQ-1')}))
        self.assertFalse(chain({'VAL-escape-under-1': ('not-met', 'NEED-1')}), 'never while it is not met')
        self.assertFalse(chain({'VAL-2': ('measuring', 'NEED-1')}), 'only the two of D-331')
        self.assertFalse(chain({'VAL-ladder-1': ('measuring', 'NEED-1'), 'VAL-2': ('not-met', 'REQ-1')}),
                         'another validation not met keeps the link open')
        self.assertTrue(chain({'VAL-escape-under-1': ('measuring', 'REQ-1')}, verification='validation'))
        self.assertFalse(chain({'VAL-escape-under-1': ('defined', 'REQ-1')}, verification='validation'))

    def test_the_intention_ladder_waits_on_the_ladder_while_it_is_measuring_and_counts_once_it_is_not(self):
        # D-332: VAL-intention-ladder-1 is every ladder validation met at once, so it cannot be met while VAL-ladder-1 is
        # measuring; it joins MEASURED_AFTER and waits on VAL-ladder-1, never on its own state
        def chain(intention, ladder=None, ladder_validates='NEED-1'):
            found = {'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f',
                               'links': [{'type': 'derives-from', 'target': 'NEED-1'}], 'body': {}},
                     'NEED-1': {'id': 'NEED-1', 'type': 'NEED', 'state': 'active', 'fingerprint': 'f', 'links': []},
                     'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                               'links': [{'type': 'implements', 'target': 'REQ-1'}]},
                     'ARC-1': {'id': 'ARC-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                               'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                     'UNIT:a': {'id': 'UNIT:a', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                                'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                     'TEST:a': {'id': 'TEST:a', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                                'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                     'VAL-intention-ladder-1': {'id': 'VAL-intention-ladder-1', 'type': 'VAL', 'state': intention,
                                                'fingerprint': 'f', 'links': [{'type': 'validates', 'target': 'NEED-1'}]}}
            if ladder:
                found['VAL-ladder-1'] = {'id': 'VAL-ladder-1', 'type': 'VAL', 'state': ladder, 'fingerprint': 'f',
                                         'links': [{'type': 'validates', 'target': ladder_validates}]}
            return model.chain_verified(found['REQ-1'], model.incoming(found), found)
        self.assertIn('VAL-intention-ladder-1', model.MEASURED_AFTER)
        self.assertTrue(chain('not-met', 'measuring'))
        self.assertTrue(chain('not-met', 'measuring', ladder_validates='NEED-2'),
                        'it waits on the ladder even when the ladder validates another need')
        self.assertFalse(chain('not-met', 'met', ladder_validates='NEED-2'), 'once the ladder is met, the intention counts')
        self.assertFalse(chain('not-met', 'not-met'))
        self.assertFalse(chain('not-met'), 'no ladder measuring, nothing to wait on')
        self.assertTrue(chain('met', 'met'))

    def test_the_initial_tree_is_a_merged_change_and_implemented_by_is_an_implements_link_from_a_merged_one(self):
        # D-332: a requirement names the merged change that implements it when no trailer does; CHG-initial is the root
        shutil.copytree(ROOT / 'contracts/model', self.root / 'contracts/model')
        shutil.copytree(ROOT / 'config/model', self.root / 'config/model')
        def req(ident, changes):
            write(self.root, f'config/requirements/{ident}.json', {
                'id': ident, 'type': 'quality', 'statement': 's', 'state': 'approved', 'owner': 'o', 'source': 'x',
                'implemented_by': changes})
        req('REQ-old', ['CHG-initial', 'CHG-5'])
        req('REQ-gone', ['CHG-9'])
        found = model.objects(self.root, readers=(model.read_requirements, model.read_changes))
        self.assertEqual((found['CHG-initial']['state'], found['CHG-initial']['body']['subject']), ('merged', 'start'))
        self.assertIn({'type': 'implements', 'target': 'REQ-old', 'source': 'requirement'}, found['CHG-initial']['links'])
        self.assertIn({'type': 'implements', 'target': 'REQ-old', 'source': 'requirement'}, found['CHG-5']['links'])
        into = model.incoming(found)
        self.assertTrue(model.implemented(found['REQ-old'], into, found))
        self.assertFalse(model.implemented(found['REQ-gone'], into, found))
        self.assertEqual(found['REQ-gone']['problems'], ['implemented_by CHG-9, which is not a merged change'])
        errors, _ = model.check(model.metamodel(self.root), found)
        self.assertIn('REQ-gone: implemented_by CHG-9, which is not a merged change', errors)
        self.assertFalse([error for error in errors if error.startswith('REQ-old')], errors)
        req('REQ-bad', ['PR-5'])
        found = model.objects(self.root, readers=(model.read_requirements, model.read_changes))
        self.assertTrue(any('implemented_by' in problem for problem in found['REQ:REQ-bad']['problems']),
                        'the contract names a change by CHG-<number> or CHG-initial')

    def test_a_shallow_clone_reads_no_initial_tree(self):
        import subprocess
        for branch in ('wa', 'wb'):
            self.git('checkout', '-q', '-b', branch)
            write(self.root, f'{branch}.txt', 'c')
            self.git('add', '.')
            self.git('commit', '-q', '-m', branch)
            self.git('checkout', '-q', 'main')
            self.git('merge', '-q', '--no-ff', branch, '-m', f'Merge branch {branch}')
        shallow = Path(tempfile.mkdtemp(prefix='model-shallow-'))
        self.addCleanup(shutil.rmtree, shallow)
        subprocess.run(['git', 'clone', '-q', '--depth', '2', f'file://{self.root}', str(shallow)], check=True,
                       capture_output=True)
        self.assertNotIn('CHG-initial', {item['id'] for item in model.read_changes(shallow)})

    def test_a_verified_requirement_that_no_merged_change_implements_is_not_verified_end_to_end(self):
        chain = {'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'fingerprint': 'f', 'links': []},
                 'ARC-1': {'id': 'ARC-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                           'links': [{'type': 'satisfies', 'target': 'REQ-1'}]},
                 'UNIT:a': {'id': 'UNIT:a', 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'realizes', 'target': 'ARC-1'}]},
                 'TEST:a': {'id': 'TEST:a', 'type': 'TEST', 'state': 'active', 'fingerprint': 'f',
                            'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                 'VAL-1': {'id': 'VAL-1', 'type': 'VAL', 'state': 'met', 'fingerprint': 'f',
                           'links': [{'type': 'validates', 'target': 'REQ-1'}]},
                 'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'open', 'fingerprint': 'f',
                           'links': [{'type': 'implements', 'target': 'REQ-1'}]}}
        into = model.incoming(chain)
        self.assertFalse(model.implemented(chain['REQ-1'], into, chain))
        self.assertFalse(model.chain_verified(chain['REQ-1'], into, chain), 'verified but not implemented')
        chain['CHG-1']['state'] = 'merged'
        self.assertTrue(model.chain_verified(chain['REQ-1'], into, chain))
        self.assertEqual(model.requirement_states(chain)['REQ-1'], 'verified')

    def test_a_directory_that_is_not_a_repository_has_no_changes(self):
        other = Path(tempfile.mkdtemp(prefix='model-nogit-'))
        self.addCleanup(shutil.rmtree, other)
        self.assertEqual(model.read_changes(other), [])


class Supply(unittest.TestCase):
    """The Fornecimento system read from a temporary checkout: a lockfile, a supplier and an audit snapshot."""

    PACKAGES = [f'pkg-{letter}' for letter in 'abcdefghijklmnopqrst']

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-supply-'))
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'contracts' / 'model', self.root / 'contracts' / 'model')
        shutil.copytree(ROOT / 'config' / 'model', self.root / 'config' / 'model')
        lock = "lockfileVersion: '9.0'\n\npackages:\n\n" + ''.join(
            f'  {name}@1.0.0:\n    resolution: {{integrity: sha512-{name}}}\n\n' for name in self.PACKAGES)
        write(self.root, 'pnpm-lock.yaml', lock)
        write(self.root, 'config/supply/suppliers/SUP-npm.json', {'id': 'SUP-npm', 'name': 'npm', 'state': 'active',
                                                                  'owner': 'engine-lane', 'kind': 'registry',
                                                                  'ecosystems': ['npm']})
        write(self.root, 'config/supply/advisories.json', {'advisories': [
            {'id': 'ADV-ghsa-aaaa', 'package': 'pkg-a', 'versions': ['1.0.0'], 'severity': 'low', 'patched': '>=2.0.0'}]})

    def measure(self):
        readers = (model.read_suppliers, model.read_dependencies, model.read_advisories)
        return model.measure(self.root, model.metamodel(self.root), model.objects(self.root, readers))['systems']['supply']

    def test_an_advisory_affecting_a_component_in_use_keeps_both_unconformant_and_the_system_below_f(self):
        found = model.objects(self.root, (model.read_suppliers, model.read_dependencies, model.read_advisories))
        meta, into = model.metamodel(self.root), model.incoming(found)
        for id in ('ADV-ghsa-aaaa', 'DEP:npm:pkg-a@1.0.0'):
            self.assertFalse(model.covered(meta, found[id], into, found), id)
        supply = self.measure()
        self.assertEqual(model.rate(supply['share'], meta['scale']), 'F', 'the share alone would rate it F')
        self.assertEqual((supply['weaknesses'], supply['level']), (1, 'L'))
        write(self.root, 'config/supply/exemptions/ADV-ghsa-aaaa.json', {'reason': 'r', 'deadline': '2099-01-01'})
        self.assertEqual(self.measure()['level'], 'L', 'D-336: an exemption no decision accepts leaves the advisory affecting')
        write(self.root, 'config/supply/exemptions/ADV-ghsa-aaaa.json', {'reason': 'r', 'deadline': '2099-01-01', 'authorized_by': 'D-9'})
        supply = self.measure()
        self.assertEqual((supply['weaknesses'], supply['level']), (0, 'F'))
        write(self.root, 'config/supply/exemptions/ADV-ghsa-aaaa.json', {'reason': 'r', 'deadline': '2000-01-01', 'authorized_by': 'D-9'})
        self.assertEqual(self.measure()['level'], 'L', 'an exemption past its deadline is not in force')


class KnowledgeAndConfiguration(unittest.TestCase):
    """The rules of P (D-066) and CHK (PADRAO-DEV F7) on a temporary checkout: a premise register and the queue's
    workflows and ruleset, judged by the type files of this checkout."""

    def setUp(self):
        import premises
        self.premises = premises
        self.root = Path(tempfile.mkdtemp(prefix='model-rules-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model', 'contracts/premises'):
            shutil.copytree(ROOT / folder, self.root / folder)

    def premise(self, ident, status, radius, quote='Sim.', evidence=None, reasons=()):
        answer = None if status in self.premises.setting('open_statuses') else {
            'by': 'Daniel', 'at': None, 'value': status, 'quote': quote, 'where': None, 'evidence': evidence,
            'translation': None}
        slug = ident.lower()
        record = {'id': ident, 'slug': slug, 'statement': f'{ident} holds.', 'kind': 'process', 'scope': 'global',
                  'source': {'who': 'orchestrator', 'where': 'plan', 'quote': None, 'at': None}, 'status': status,
                  'radius': radius, 'blast': {'reasons': list(reasons), 'if_wrong': 'The plan changes.'},
                  'validate': {'kind': 'question', 'how': 'Ask.'}, 'answer': answer,
                  'dependents': self.premises.sealed([], []), 'supersedes': []}
        folder = self.premises.register_dir(self.root)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (slug + self.premises.setting('record_suffix'))
        path.write_text(self.premises.dump(record, self.premises.schema(self.root)))
        return path

    def conformant(self, readers):
        meta = model.metamodel(self.root)
        found = model.objects(self.root, readers)
        errors, warnings = model.check(meta, found)
        flagged = {line.split(':', 1)[0] for line in errors + warnings}
        into = model.incoming(found)
        return {id for id, item in found.items() if id not in flagged and model.covered(meta, item, into, found)}, found

    def test_a_blocking_premise_is_conformant_only_settled_and_a_record_the_register_refuses_never_is(self):
        self.premise('P-01', 'inferred', 'high', reasons=['decision:D-1'])
        self.premise('P-02', 'confirmed', 'high', reasons=['decision:D-1'])
        self.premise('P-03', 'confirmed', 'high', quote=None, reasons=['decision:D-1'])
        self.premise('P-04', 'inferred', 'low')
        self.premise('P-05', 'validated', 'low')
        good, found = self.conformant((model.read_premises,))
        self.assertEqual(found['P-03']['problems'][0].split(' needs ')[0], 'status confirmed')
        self.assertFalse(found['P-03']['body']['settled'], 'a confirmed premise with no literal quote is not settled')
        self.assertEqual(good, {'P-02', 'P-04'})
        self.assertIn('answer.evidence', ' '.join(found['P-05']['problems']))

    def test_a_check_is_conformant_only_required_with_an_installed_workflow_that_is_its_staged_copy(self):
        job = 'on: pull_request\njobs:\n  {0}:\n    name: {0}\n'
        for name in ('web', 'lint', 'gate'):
            write(self.root, f'services/runner/github/{name}.yml', job.format(name))
        for name in ('web', 'lint'):
            write(self.root, f'.github/workflows/{name}.yml', job.format(name))
        write(self.root, '.github/workflows/gate.yml', job.format('gate') + '    steps: []\n')
        write(self.root, '.github/rulesets/main.json', {'rules': [{'type': 'required_status_checks', 'parameters': {
            'required_status_checks': [{'context': name} for name in ('web', 'gate', 'ghost')]}}]})
        good, found = self.conformant((model.read_checks,))
        self.assertEqual(good, {'CHK-web'})
        self.assertEqual(found['CHK-lint']['state'], 'installed')
        self.assertIn('differs from its staged copy', found['CHK-gate']['problems'][0])
        self.assertIn('no installed workflow runs it', found['CHK-ghost']['problems'][0])


class Architecture(unittest.TestCase):
    """Architecture elements, capabilities, ADRs and the units that realize elements, on a temporary checkout."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-architecture-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model'):
            shutil.copytree(ROOT / folder, self.root / folder)
        write(self.root, 'config/architecture/ARC-gate.json', {
            'id': 'ARC-gate', 'kind': 'component', 'name': 'The gate', 'statement': 's', 'state': 'active',
            'owner': 'capacity', 'satisfies': ['REQ-gate-60s'], 'depends_on': ['ARC-config']})
        write(self.root, 'docs/capabilities/CAP-001-publish.md', '# CAP-001 — Publish\nstatus: approved 2026-10-22\n')
        write(self.root, 'docs/capabilities/CAP-012-defect.md', '# CAP-012 — Defects\nstatus: requested\n')
        write(self.root, 'config/architecture/imports/capabilities.json', {
            'id': 'capabilities', 'owner': 'administration', 'satisfies': {'CAP-012': ['REQ-escape-under-1']},
            'overrides': {'CAP-001': {'state': 'deprecated', 'retired_by': 'D-111'}}})
        write(self.root, 'docs/adr/ADR-24-no-actions.md', '# ADR-24\n\nStatus: superseded by D-314 (the gate runs on GitHub).\n')
        write(self.root, 'docs/adr/ADR-28-local.md', '# ADR-28\n\nDate: 2026-10-18 · Status: accepted, extends ADR-24.\n')
        write(self.root, 'docs/adr/ADR-11-player.md', '# ADR-11\n\nStatus: deprecated by D-111 (the product left).\n')
        write(self.root, 'docs/adr/ADR-06-spike.md', '# ADR-06\n\nNo status line.\n')

    def found(self):
        merged = {}
        for reader in (model.read_architecture, model.read_adrs):
            for item in reader(self.root):
                merged.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        return merged

    def test_an_element_links_the_requirements_it_satisfies_and_the_elements_it_depends_on(self):
        self.assertEqual(self.found()['ARC-gate']['links'], [{'type': 'satisfies', 'target': 'REQ-gate-60s'},
                                                             {'type': 'depends-on', 'target': 'ARC-config'}])

    def test_stamp_populates_target_fingerprints_in_one_pass_and_flags_changed_targets_as_suspect(self):
        write(self.root, 'config/intent/NEED-speed.json', {
            'id': 'NEED-speed', 'statement': 'fast', 'state': 'active', 'owner': 'o', 'source': 's'})
        write(self.root, 'config/requirements/REQ-gate-60s.json', {
            'id': 'REQ-gate-60s', 'type': 'constraint', 'statement': 'under 60 s', 'state': 'approved',
            'owner': 'o', 'source': 's', 'derives_from': ['NEED-speed']})
        write(self.root, 'config/architecture/ARC-config.json', {
            'id': 'ARC-config', 'kind': 'component', 'name': 'Config', 'statement': 'config', 'state': 'active',
            'owner': 'o', 'depends_on': [], 'layer': 0})
        write(self.root, 'config/architecture/ARC-gate.json', {
            'id': 'ARC-gate', 'kind': 'component', 'name': 'The gate', 'statement': 's', 'state': 'active',
            'owner': 'capacity', 'satisfies': ['REQ-gate-60s'], 'depends_on': ['ARC-config'], 'layer': 1})
        write(self.root, 'config/architecture/ARC-delivery.json', {
            'id': 'ARC-delivery', 'kind': 'component', 'name': 'Delivery', 'statement': 'delivery', 'state': 'active',
            'owner': 'o', 'depends_on': ['ARC-gate'], 'layer': 1})
        write(self.root, 'config/security/threats/THREAT-gate.json', {
            'id': 'THREAT-gate', 'models': 'ARC-gate', 'assets': ['a'], 'boundaries': [],
            'threats': [{'stride': 'tampering', 'statement': 's'}], 'reviewed': '2026-11-19'})
        readers = (model.read_intent, model.read_requirements, model.read_architecture, model.read_threats)
        def load():
            return model.objects(self.root, readers=readers)
        # Multi-hop DAG (THREAT -> ARC-gate, ARC-delivery -> ARC-gate -> ARC-config, REQ -> NEED) converges in one pass.
        before = load()
        self.assertTrue(model.stamp(self.root, check_only=True, found=before))
        stamped = model.stamp(self.root, found=before)
        self.assertEqual(stamped, [
            'config/security/threats/THREAT-gate.json',
            'config/requirements/REQ-gate-60s.json',
            'config/architecture/ARC-delivery.json',
            'config/architecture/ARC-gate.json',
        ])
        after = load()
        self.assertEqual(model.stamp(self.root, check_only=True, found=after), [])
        meta = model.metamodel(ROOT)
        errors, warnings = model.check(meta, after)
        self.assertEqual(errors, [])
        self.assertEqual([line for line in warnings if 'is suspect' in line], [])
        self.assertTrue(all(link.get('fingerprint') for link in after['THREAT-gate']['links']))
        self.assertTrue(all(link.get('fingerprint') for link in after['REQ-gate-60s']['links']))
        self.assertTrue(all(link.get('fingerprint') for link in after['ARC-delivery']['links']))
        self.assertTrue(all(link.get('fingerprint') for link in after['ARC-gate']['links']))
        # Changing ARC-gate invalidates THREAT-gate and ARC-delivery links as suspect.
        gate_body = json.loads((self.root / 'config/architecture/ARC-gate.json').read_text())
        gate_body['statement'] = 'changed responsibility'
        write(self.root, 'config/architecture/ARC-gate.json', gate_body)
        drifted = load()
        _, drifted_warnings = model.check(meta, drifted)
        self.assertIn('THREAT-gate: models ARC-gate is suspect (the target changed)', drifted_warnings)
        self.assertIn('ARC-delivery: depends-on ARC-gate is suspect (the target changed)', drifted_warnings)
        self.assertEqual(model.stamp(self.root, check_only=True, found=drifted), [
            'config/security/threats/THREAT-gate.json',
            'config/architecture/ARC-delivery.json',
        ])

    def test_a_capability_is_an_element_read_where_it_is_with_its_status_and_the_import_overrides(self):
        found = self.found()
        self.assertEqual((found['ARC-cap-001']['state'], found['ARC-cap-001']['body']['retired_by']), ('deprecated', 'D-111'))
        self.assertEqual(found['ARC-cap-012']['state'], 'proposed')
        self.assertEqual(found['ARC-cap-012']['links'], [{'type': 'satisfies', 'target': 'REQ-escape-under-1'}])
        self.assertEqual(found['ARC-cap-012']['source_id'], 'docs/capabilities/CAP-012-defect.md')

    def test_an_adr_is_a_decision_with_the_status_it_states_and_its_successor_supersedes_it(self):
        found = self.found()
        self.assertEqual({id: found[id]['state'] for id in ('ADR-24', 'ADR-28', 'ADR-11', 'ADR-06')},
                         {'ADR-24': 'superseded', 'ADR-28': 'accepted', 'ADR-11': 'deprecated', 'ADR-06': 'proposed'})
        self.assertEqual(found['D-314']['links'], [{'type': 'supersedes', 'target': 'ADR-24'}])
        self.assertEqual(found['ADR-11']['body']['retired_by'], 'D-111')

    def test_an_accepted_adr_is_verified_by_the_tests_its_proof_line_names_when_they_all_exist(self):
        # D-335: an ADR carries its proof as a row does, in a Proof: line of its head (row_proof)
        write(self.root, 'scripts/tests/test_alpha.py', 'class Alpha(unittest.TestCase):\n    def test_holds(self):\n        pass\n')
        write(self.root, 'docs/adr/ADR-40-kept.md', '# ADR-40\n\nStatus: accepted.\nProof: `scripts/tests/test_alpha.py` › "test_holds"\n')
        write(self.root, 'docs/adr/ADR-41-gone.md', '# ADR-41\n\nStatus: accepted.\nProof: `scripts/tests/test_gone.py`\n')
        items = model.read_adrs(self.root)
        verifies = {link['target'] for item in items if item['type'] == 'TEST' for link in item['links']}
        self.assertEqual(verifies, {'ADR-40'})
        adrs = {item['id']: item for item in items if item['type'] == 'D'}
        self.assertEqual((adrs['ADR-40']['proof']['outcome'], adrs['ADR-41']['proof']['missing']),
                         ('proven', ['scripts/tests/test_gone.py']))
        self.assertNotIn('proof', adrs['ADR-28'])
        counted = model.decisions_measure({item['id']: item for item in items}, root=self.root)
        self.assertNotIn('table_proofs', counted)

    def test_a_unit_realizes_the_elements_its_manifest_names_and_the_measure_counts_them(self):
        write(self.root, 'units/engine-gate/unit.json', {'id': 'engine-gate', 'requires': {}, 'realizes': ['ARC-gate']})
        found = {item['id']: item for item in model.read_units(self.root)}
        self.assertIn({'type': 'realizes', 'target': 'ARC-gate'}, found['UNIT:engine-gate']['links'])
        found.update(self.found())
        counted = model.architecture_measure(found)
        self.assertEqual((counted['satisfying'], counted['realized'], counted['units_realizing']), (len(['gate', 'cap-012']), 1, 1))
        self.assertEqual(counted['by_kind'], {'capability': 1, 'component': 1})

    def test_the_reflexion_model_tells_convergent_divergent_and_absent_dependencies_and_the_view_draws_them(self):
        def element(id, *deps):
            return {'id': id, 'type': 'ARC', 'state': 'active', 'fingerprint': 'f', 'body': {'kind': 'component', 'name': id},
                    'links': [{'type': 'depends-on', 'target': dep} for dep in deps]}
        def unit(id, realizes, *deps):
            return {'id': id, 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                    'links': [{'type': 'realizes', 'target': realizes}, *({'type': 'depends-on', 'target': dep} for dep in deps)]}
        found = {item['id']: item for item in (
            element('ARC-a', 'ARC-b', 'ARC-c'), element('ARC-b'), element('ARC-c'),
            unit('UNIT:a', 'ARC-a', 'UNIT:b'), unit('UNIT:b', 'ARC-b', 'UNIT:c'), unit('UNIT:c', 'ARC-c'),
            unit('UNIT:a2', 'ARC-a', 'UNIT:a'))}
        self.assertEqual(model.reflexion(found), {'convergences': [('ARC-a', 'ARC-b')], 'divergences': [('ARC-b', 'ARC-c')],
                                                  'absences': [('ARC-a', 'ARC-c')]})
        # A capability a unit also realizes is no node: it adds no dependency to or from its units' components.
        capability = {'id': 'ARC-cap-1', 'type': 'ARC', 'state': 'active', 'fingerprint': 'f',
                      'body': {'kind': 'capability', 'name': 'cap'}, 'links': []}
        both = {**unit('UNIT:c', 'ARC-c'), 'links': [{'type': 'realizes', 'target': 'ARC-c'}, {'type': 'realizes', 'target': 'ARC-cap-1'}]}
        self.assertEqual(model.reflexion({**found, 'ARC-cap-1': capability, 'UNIT:c': both}), model.reflexion(found))
        self.assertEqual(model.reflexion_share(found)['share'], 1 / len(['conv', 'div', 'abs']))
        drawn = model.view(found)
        self.assertIn('ARC_a --> ARC_b', drawn)
        self.assertIn('ARC_b -.-> ARC_c', drawn)
        self.assertIn('ARC_a --x ARC_c', drawn)

    def test_changeability_needs_every_dependency_convergent_so_one_divergence_fails_it(self):
        """D-336 (1): VAL-changeability requires the whole reflexion convergent; one divergence among many fails it."""
        val = json.loads((ROOT / 'config/validation/VAL-changeability.json').read_text())
        self.assertEqual(val['nc'], 'NC-reflexion')
        body = json.loads((ROOT / 'config/problem/NC-reflexion.json').read_text())
        self.assertEqual((body['measure'], body['comparator'], body['threshold']), ({'kind': 'model-share', 'name': 'reflexion'}, 'gte', 1.0))
        def element(id, *deps):
            return {'id': id, 'type': 'ARC', 'state': 'active', 'fingerprint': 'f', 'body': {'kind': 'component', 'name': id},
                    'links': [{'type': 'depends-on', 'target': dep} for dep in deps]}
        def unit(id, realizes, *deps):
            return {'id': id, 'type': 'UNIT', 'state': 'active', 'fingerprint': 'f',
                    'links': [{'type': 'realizes', 'target': realizes}, *({'type': 'depends-on', 'target': dep} for dep in deps)]}
        found = {item['id']: item for item in (element('ARC-a', 'ARC-b'), element('ARC-b'), element('ARC-c'),
                                               unit('UNIT:a', 'ARC-a', 'UNIT:b'), unit('UNIT:b', 'ARC-b'), unit('UNIT:c', 'ARC-c'))}
        self.assertEqual(model.measured(body, found, ROOT, '2026-11-19'), (1.0, True))
        found['UNIT:b'] = unit('UNIT:b', 'ARC-b', 'UNIT:c')  # undeclared: ARC-b -> ARC-c
        value, _ = model.measured(body, found, ROOT, '2026-11-19')
        self.assertLess(value, body['threshold'])

    def test_a_test_file_declares_what_it_verifies_on_a_verifies_line(self):
        root = Path(tempfile.mkdtemp(prefix='model-verifies-'))
        self.addCleanup(shutil.rmtree, root)
        write(root, 'scripts/tests/test_a.py', '"""A test.\n\nVerifies: REQ-a, D-1\n"""\n# Verifies: REQ-a, UNIT:x\n')
        write(root, 'scripts/tests/b.test.sh', '#!/bin/sh\n')
        found = {item['id']: item for item in model.read_tests(root)}
        self.assertEqual(found['TEST:scripts/tests/test_a.py']['links'], [{'type': 'verifies', 'target': 'REQ-a'},
                                                                           {'type': 'verifies', 'target': 'D-1'},
                                                                           {'type': 'verifies', 'target': 'UNIT:x'}])
        self.assertEqual(found['TEST:scripts/tests/b.test.sh']['links'], [])

    def test_a_script_test_verifies_the_units_whose_code_its_covers_names(self):
        found = {item['id']: item for item in model.read_tests(ROOT)}
        self.assertIn({'type': 'verifies', 'target': 'UNIT:engine-model'}, found['TEST:scripts/tests/model.test.sh']['links'])

    def test_this_checkouts_test_files_are_parts_of_the_script_tests_that_run_them(self):
        found = {item['id']: item for item in model.read_tests(ROOT)}
        self.assertNotIn('TEST:scripts/tests/test_model.py', found)
        self.assertIn('scripts/tests/test_model.py', found['TEST:scripts/tests/model.test.sh']['parts'])
        self.assertIn({'type': 'verifies', 'target': 'REQ-chain-verified'}, found['TEST:scripts/tests/model.test.sh']['links'])


ORPHANS_REGISTRY = ('contracts/config/registry.v1.json', 'contracts/events/config.changed.v1.json',
                    'config/registry/config.json', 'config/registry/test-orphans.json')


class FoldedTests(unittest.TestCase):
    """A test file a script test runs is part of that script test (the unit the gate selects and reports), not a
    test object of its own; a test file no script test runs stays one."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-folded-'))
        self.addCleanup(shutil.rmtree, self.root)
        for name in ORPHANS_REGISTRY:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        write(self.root, 'scripts/tests/a.test.sh', 'exec python3 "$root"/scripts/tests/test_a*.py\n')
        write(self.root, 'scripts/tests/test_a.py', '# Verifies: D-1\n')
        write(self.root, 'scripts/tests/test_a_more.py', 'pass\n')
        write(self.root, 'scripts/tests/s1.test.sh', 'X_SHARD=1 python3 "$root"/scripts/tests/test_shared.py\n')
        write(self.root, 'scripts/tests/s2.test.sh', 'X_SHARD=2 python3 "$root"/scripts/tests/test_shared.py\n')
        write(self.root, 'scripts/tests/test_shared.py', 'pass\n')
        write(self.root, 'scripts/tests/test_zed.py', 'pass\n')

    def read(self):
        return {item['id']: item for item in model.read_tests(self.root)}

    def test_a_test_file_a_script_test_runs_is_one_of_its_parts_and_its_verifies_lines_are_the_script_tests_links(self):
        found = self.read()
        runner = found['TEST:scripts/tests/a.test.sh']
        self.assertEqual(runner['parts'], ['scripts/tests/test_a.py', 'scripts/tests/test_a_more.py'])
        self.assertEqual(runner['links'], [{'type': 'verifies', 'target': 'D-1'}])
        self.assertNotIn('TEST:scripts/tests/test_a.py', found)
        self.assertNotIn('TEST:scripts/tests/test_a_more.py', found)

    def test_a_test_file_no_script_test_runs_stays_a_test_of_its_own_with_no_link(self):
        found = self.read()
        self.assertEqual(found['TEST:scripts/tests/test_zed.py']['links'], [])
        self.assertNotIn('parts', found['TEST:scripts/tests/test_zed.py'])
        self.assertEqual(sorted(found), ['TEST:scripts/tests/a.test.sh', 'TEST:scripts/tests/s1.test.sh',
                                         'TEST:scripts/tests/s2.test.sh', 'TEST:scripts/tests/test_zed.py'])

    def test_a_file_each_shard_runs_is_a_part_of_every_shard_and_gives_none_a_link_it_does_not_hold(self):
        found = self.read()
        for shard in ('s1', 's2'):
            self.assertEqual(found[f'TEST:scripts/tests/{shard}.test.sh']['parts'], ['scripts/tests/test_shared.py'])
            self.assertEqual(found[f'TEST:scripts/tests/{shard}.test.sh']['links'], [])

    def test_the_script_tests_fingerprint_moves_when_a_part_changes(self):
        before = self.read()['TEST:scripts/tests/a.test.sh']['fingerprint']
        write(self.root, 'scripts/tests/test_a_more.py', 'pass  # changed\n')
        self.assertNotEqual(self.read()['TEST:scripts/tests/a.test.sh']['fingerprint'], before)

    def test_a_link_to_a_part_moves_to_its_script_test_and_a_gone_file_stays_claimed(self):
        found = {item['id']: item for item in model.read_tests(self.root)}
        found['TEST:scripts/tests/test_a_more.py'] = {
            'id': 'TEST:scripts/tests/test_a_more.py', 'type': 'TEST', 'state': 'active', 'claimed': True,
            'source': 'scripts/tests/test_a_more.py', 'fingerprint': None, 'links': [{'type': 'verifies', 'target': 'D-2'}]}
        found['TEST:scripts/tests/test_gone.py'] = {
            'id': 'TEST:scripts/tests/test_gone.py', 'type': 'TEST', 'state': 'active', 'claimed': True,
            'source': 'scripts/tests/test_gone.py', 'fingerprint': None, 'links': [{'type': 'verifies', 'target': 'D-3'}]}
        found['CTRL-x'] = {'id': 'CTRL-x', 'type': 'CTRL', 'state': 'met', 'fingerprint': 'f',
                           'links': [{'type': 'implemented-by', 'target': 'TEST:scripts/tests/test_shared.py'}]}
        model.fold_parts(found)
        self.assertNotIn('TEST:scripts/tests/test_a_more.py', found)
        self.assertIn({'type': 'verifies', 'target': 'D-2'}, found['TEST:scripts/tests/a.test.sh']['links'])
        self.assertIn('TEST:scripts/tests/test_gone.py', found)
        self.assertEqual(found['CTRL-x']['links'], [{'type': 'implemented-by', 'target': 'TEST:scripts/tests/s1.test.sh'},
                                                    {'type': 'implemented-by', 'target': 'TEST:scripts/tests/s2.test.sh'}])


class Layers(unittest.TestCase):
    def test_a_dependency_on_a_higher_layer_is_refused_and_one_on_the_same_or_lower_is_not(self):
        def arc(id, layer, *targets):
            return {'id': id, 'type': 'ARC', 'state': 'active', 'fingerprint': 'f', 'body': {'layer': layer},
                    'links': [{'type': 'depends-on', 'target': target} for target in targets]}
        found = {item['id']: item for item in (arc('ARC-low', 0), arc('ARC-mid', 1, 'ARC-low', 'ARC-same'),
                                               arc('ARC-same', 1), arc('ARC-up', 0, 'ARC-mid'))}
        errors = model.layer_errors(found)
        self.assertEqual(len(errors), 1)
        self.assertIn('ARC-up: depends on ARC-mid of a higher layer', errors[0])

    def test_same_layer_and_multi_node_dependency_cycles_are_refused(self):
        def arc(id, layer, *targets):
            return {'id': id, 'type': 'ARC', 'state': 'active', 'fingerprint': 'f', 'body': {'layer': layer},
                    'links': [{'type': 'depends-on', 'target': target} for target in targets]}
        same_layer = {item['id']: item for item in (arc('ARC-a', 0, 'ARC-b'), arc('ARC-b', 0, 'ARC-a'))}
        errors = model.layer_errors(same_layer)
        self.assertEqual(errors, ['ARC-a: dependency cycle ARC-a -> ARC-b -> ARC-a; '
                                  'break the cycle instead of declaring it (D-322)'])
        three_node = {item['id']: item for item in (arc('ARC-x', 1, 'ARC-y'), arc('ARC-y', 1, 'ARC-z'),
                                                    arc('ARC-z', 1, 'ARC-x'))}
        self.assertEqual(model.layer_errors(three_node),
                         ['ARC-x: dependency cycle ARC-x -> ARC-y -> ARC-z -> ARC-x; '
                          'break the cycle instead of declaring it (D-322)'])
        self_loop = {'ARC-self': arc('ARC-self', 0, 'ARC-self')}
        self.assertEqual(model.layer_errors(self_loop),
                         ['ARC-self: dependency cycle ARC-self -> ARC-self; '
                          'break the cycle instead of declaring it (D-322)'])


class PhantomTypes(unittest.TestCase):
    """CFG, CON, and LESSON have real readers and conformance rules (audit finding A6)."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-phantom-'))
        self.addCleanup(shutil.rmtree, self.root)
        for folder in ('contracts/model', 'config/model', 'contracts/lessons'):
            shutil.copytree(ROOT / folder, self.root / folder)

    def test_cfg_reads_toolchain_pins_and_registry_aggregates_and_flags_drift_and_bad_checksums(self):
        import generate_registry
        import json_schema
        good_sha = 'a' * len('0123456789abcdef' * len('abcd'))
        write(self.root, 'scripts/cloud/toolchain.json', {
            'python': {'sha256': {'3.12.15': {'x86_64': good_sha}}},
            'ruff': {'sha256': {'0.16.9': {'x86_64': 'not-a-sha'}}},
        })
        write(self.root, 'config/registry/demo/_owner.json', {
            '$schema': json_schema.DIALECT,
            '$id': 'config/registry/demo.json', 'x-owner': 'demo', 'type': 'object',
        })
        write(self.root, 'config/registry/demo/demo.flag.json', {
            'type': 'boolean', 'default': True, 'description': 'A demo flag.', 'x-unit': 'flag', 'x-readers': [],
        })
        expected = generate_registry.assemble(self.root, 'demo')
        write(self.root, 'config/registry/demo.json', expected)
        items = {item['id']: item for item in model.read_configs(self.root)}
        self.assertTrue(items['CFG-toolchain-python']['body']['valid'])
        self.assertFalse(items['CFG-toolchain-ruff']['body']['valid'])
        self.assertIn('problems', items['CFG-toolchain-ruff'])
        self.assertTrue(items['CFG-registry-demo']['body']['valid'])
        self.assertFalse(items['CFG-registry-demo']['body']['drifted'])
        # Introduce drift in the aggregate against its split key file
        write(self.root, 'config/registry/demo.json', expected.replace('true', 'false'))
        drifted = {item['id']: item for item in model.read_configs(self.root)}
        self.assertTrue(drifted['CFG-registry-demo']['body']['drifted'])
        self.assertFalse(drifted['CFG-registry-demo']['body']['valid'])
        meta = model.metamodel(self.root)
        self.assertTrue(model.judged(meta, 'CFG'))
        errors, _ = model.check(meta, drifted)
        self.assertTrue(any(err.startswith('CFG-registry-demo:') for err in errors), errors)
        self.assertTrue(any(err.startswith('CFG-toolchain-ruff:') for err in errors), errors)

    def test_con_reads_versioned_contracts_and_flags_invalid_schema_or_id(self):
        import json_schema
        write(self.root, 'contracts/events/schemas.lock.json', {'schemas': {}})
        write(self.root, 'contracts/demo/ok.v1.json', {
            '$schema': json_schema.DIALECT,
            '$id': 'contracts/demo/ok.v1.json', 'type': 'object', 'properties': {'a': {'type': 'string'}},
        })
        write(self.root, 'contracts/demo/bad.v1.json', {
            '$schema': json_schema.DIALECT,
            '$id': 'contracts/demo/wrong.v1.json', 'type': 'object',
        })
        items = {item['id']: item for item in model.read_contracts(self.root)}
        self.assertIn('CON-demo-ok-v1', items)
        self.assertTrue(items['CON-demo-ok-v1']['body']['valid'])
        self.assertFalse(items['CON-demo-bad-v1']['body']['valid'])
        self.assertIn('problems', items['CON-demo-bad-v1'])
        self.assertFalse(any('schemas-lock' in ident for ident in items))
        meta = model.metamodel(self.root)
        self.assertTrue(model.judged(meta, 'CON'))
        errors, _ = model.check(meta, items)
        self.assertTrue(any(err.startswith('CON-demo-bad-v1:') for err in errors), errors)

    def test_lesson_reads_records_and_flags_corrupt_audit_trail(self):
        sample = next((ROOT / 'docs/process/lessons').glob('*.yml'))
        audit = sample.with_name(sample.stem + '.audit.jsonl')
        (self.root / 'docs/process/lessons').mkdir(parents=True, exist_ok=True)
        shutil.copy(sample, self.root / 'docs/process/lessons' / sample.name)
        shutil.copy(audit, self.root / 'docs/process/lessons' / audit.name)
        items = {item['id']: item for item in model.read_lessons(self.root)}
        self.assertEqual(len(items), 1)
        item = next(iter(items.values()))
        self.assertEqual(item['state'], 'open')
        self.assertTrue(item['body']['valid'])
        self.assertTrue(item['body']['owned'])
        self.assertTrue(item['body']['actionable'])
        # Corrupt the audit chain digest
        broken_audit = self.root / 'docs/process/lessons' / audit.name
        entry = json.loads(broken_audit.read_text().splitlines()[0])
        entry['digest'] = '0' * len(entry['digest'])
        broken_audit.write_text(json.dumps(entry, sort_keys=True) + '\n')
        corrupt = {obj['id']: obj for obj in model.read_lessons(self.root)}
        bad = next(iter(corrupt.values()))
        self.assertFalse(bad['body']['valid'])
        self.assertIn('problems', bad)
        meta = model.metamodel(self.root)
        self.assertTrue(model.judged(meta, 'LESSON'))
        errors, _ = model.check(meta, corrupt)
        self.assertTrue(any(err.startswith(f'{bad["id"]}:') for err in errors), errors)


class RealRepository(unittest.TestCase):
    def test_a_site_test_counts_only_when_it_declares_what_it_verifies_and_a_typescript_comment_declares_it(self):
        tests = {item['id']: item for item in model.read_tests(ROOT)}
        perf = tests['TEST:apps/web/scripts/lib/perf-budget-home.test.ts']
        self.assertEqual(perf['links'], [{'type': 'verifies', 'target': 'REQ-web-home-perf-budget'}])
        self.assertFalse([name for name in tests if name.startswith('TEST:apps/web/') and not tests[name]['links']])

    def test_the_local_check_refuses_what_the_model_would_refuse_after_the_merge(self):
        import local_checks
        meta = model.metamodel(ROOT)
        found = {id: {'type': kind} for id, kind in (('REQ-a', 'REQ'), ('UNIT:a', 'UNIT'), ('D-1', 'D'), ('VAL-a', 'VAL'))}
        log = '\x1eabc\x1fsubject\n\nImplements: REQ-a, UNIT:a, D-1\n\x1edef\x1fother\n\nImplements: VAL-a, UNIT:gone\n'
        errors = model.trailer_errors(meta, found, log)
        self.assertEqual([error.split(',')[0] for error in errors],
                         ['commit def: Implements: VAL-a', 'commit def: Implements: UNIT:gone'])
        ctx = local_checks.Context(ROOT)
        ctx._changed = ['apps/web/a.ts']
        with mock.patch.object(model, 'objects', side_effect=AssertionError('a push of the site alone is not judged')):
            self.assertEqual(model.local_check(ctx), [])
        ctx._changed = ['scripts/model']
        self.assertEqual(model.local_check(ctx), [])

    def test_the_metamodel_of_this_checkout_is_valid_and_has_a_type_for_every_system(self):
        meta = model.metamodel(ROOT)
        self.assertEqual(meta['errors'], [])
        self.assertEqual({kind['system'] for kind in meta['types'].values()}, set(meta['systems']))

    def test_every_object_of_this_checkout_fits_the_metamodel(self):
        meta = model.metamodel(ROOT)
        found = model.objects(ROOT)
        errors, _ = model.check(meta, found)
        self.assertEqual(errors, [])
        for kind in ('CFG', 'CON', 'LESSON'):
            self.assertTrue(model.judged(meta, kind), kind)
            self.assertTrue(any(item['type'] == kind for item in found.values()), kind)

    def test_a_decision_proof_becomes_a_verifies_link_on_the_test_and_a_gone_proof_a_warning(self):
        found = model.objects(ROOT)
        record = next(path for path in sorted(Path(ROOT).glob(model.DECISION_RECORDS))
                      if found.get(path.stem, {}).get('state') == 'accepted')
        number = record.stem
        raw_proof = model.FRONT.match(record.read_text()).group(1).split('proof:', 1)[1].split('\n', 1)[0].strip()
        refs = model.proof_refs(raw_proof)
        proof = refs[0][0] if refs else raw_proof.strip('`')
        # A proof that names a test file a script test runs is a link on that script test (its part).
        holders = {f'TEST:{proof}'} | {item['id'] for item in found.values() if proof in item.get('parts', ())}
        self.assertTrue(holders & {source for kind, source in model.incoming(found).get(number, []) if kind == 'verifies'})
        _, warnings = model.check(model.metamodel(ROOT), found)
        gone = [item for item in found.values() if item.get('claimed') and item['fingerprint'] is None
                and not all(model.historical(found.get(link['target'])) for link in item['links'])]  # history: no warning
        self.assertEqual(len([line for line in warnings if 'no such file exists' in line]), len(gone))

    def test_the_measure_counts_every_inventory_source_and_rates_every_system(self):
        result = model.measure(ROOT)
        meta = model.metamodel(ROOT)
        self.assertEqual(set(result['inventory']['sources']), set(meta['inventory']))
        self.assertTrue(all(item['ids'] for item in result['inventory']['sources'].values()))
        self.assertEqual(result['requirements']['by_type'].get('product'),
                         len(model.source_entries(ROOT, meta['inventory']['contract'])))
        self.assertNotIn('REQ-slo-budgets-budgets-pr-commits-max', model.objects(ROOT))
        self.assertNotIn('REQ-slo-budgets-budgets-pr-commits-min', model.objects(ROOT))
        d356 = model.objects(ROOT)['D-356']
        self.assertEqual((d356['state'], d356['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(d356))
        levels = {level['level'] for level in meta['scale']}
        self.assertTrue(all(item['level'] in levels for item in result['systems'].values()))
        self.assertEqual(set(result['systems']), set(meta['systems']))
        self.assertIn('chain:', model.summary(result))
        self.assertIn(('ARC-delivery', 'ARC-measurement'), result['architecture']['cli']['upward'])
        self.assertIn('cli couplings:', model.summary(result))
        in_force = result['standard_management']['exemptions'] or result['standard_management']['unapproved_exemptions']
        self.assertEqual('exemptions (TAIL):' in model.summary(result), bool(in_force))

    def test_d356_scope_accepted_contract_active_and_slo_budgets_excludes_commit_counts(self):
        found = model.objects(ROOT)
        meta = model.metamodel(ROOT)
        d356 = found['D-356']
        self.assertEqual((d356['state'], d356['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(d356))
        self.assertNotIn('REQ-slo-budgets-budgets-pr-commits-max', found)
        self.assertNotIn('REQ-slo-budgets-budgets-pr-commits-min', found)
        self.assertEqual(found['CFG-registry-budgets']['state'], 'active')
        budgets = json.loads((ROOT / 'config/registry/budgets.json').read_text())['properties']
        self.assertIn('budgets.pr_commits_max', budgets)
        self.assertIn('budgets.pr_commits_min', budgets)
        contract_ids = {f'REQ-contract-{model._slug(source_id)}'
                        for source_id in model.source_entries(ROOT, meta['inventory']['contract'])}
        self.assertTrue(contract_ids)
        satisfied = {link['target'] for link in found['ARC-web']['links'] if link['type'] == 'satisfies'}
        for ident in contract_ids:
            self.assertEqual(found[ident]['state'], 'approved')
            self.assertEqual(found[ident]['body']['type'], 'product')
            self.assertIn(ident, satisfied)

    def test_session_decided_exemptions_do_not_close_security_in_this_checkout(self):
        found = model.objects(ROOT)
        self.assertEqual(found['D-337']['authority'], 'owner')
        self.assertEqual(found['D-343']['authority'], 'session')
        self.assertEqual(found['D-344']['authority'], 'session')
        revoked_tails = ('TAIL-site-csp-inline', 'TAIL-gate-fork-workflow', 'TAIL-ssdf-pw2-gate')
        ended_tails = ('TAIL-targets-budget-tolerance', 'TAIL-targets-flake-excuse', 'TAIL-targets-web-coverage')
        for tail_id in revoked_tails:
            self.assertEqual(found[tail_id]['state'], 'revoked', tail_id)
        for tail_id in ended_tails:  # their targets are at the whole now; test_this_checkout_holds_every_target proves it
            self.assertEqual(found[tail_id]['state'], 'expired', tail_id)
        exempt = model.exempted_ids(found, model.utc_today())
        open_targets = ('CTRL-ssdf-pw.2', 'CTRL-ssdf-pw.9', 'THREAT-gate')
        for ident in open_targets:
            self.assertNotIn(ident, exempt)
        self.assertEqual(found['D-349']['state'], 'superseded')
        self.assertFalse(model.independently_approved(found['D-349']))
        self.assertEqual((found['D-360']['state'], found['D-360']['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(found['D-360']))
        self.assertEqual(found['P-59']['state'], 'to-validate')
        result = model.measure(ROOT, found=found)
        self.assertFalse(result['systems']['security']['closed'])
        self.assertFalse(result['systems']['knowledge']['closed'])
        for ident in open_targets:
            self.assertIn(ident, result['systems']['security']['nonconformant'])
        self.assertEqual(result['standard_management']['exemptions'], 0)
        self.assertEqual(result['standard_management']['unapproved_exemptions'], 0)
        text = model.summary(result)
        for tail_id in revoked_tails + ended_tails:
            self.assertNotIn(tail_id, text)

    def test_the_systems_split_into_a_management_and_an_engineering_group_reported_apart(self):
        # D-330: management holds intent, work, decisions and measurement; every other system is engineering
        meta = model.metamodel(ROOT)
        self.assertEqual(meta['errors'], [])
        groups = {name: system.get('group') for name, system in meta['systems'].items()}
        self.assertEqual([name for name, group in groups.items() if group not in model.GROUPS], [])
        self.assertEqual(sorted(name for name, group in groups.items() if group == 'management'),
                         ['decisions', 'intent', 'measurement', 'problem', 'work'])
        self.assertEqual(sorted(name for name, group in groups.items() if group == 'engineering'),
                         sorted(set(groups) - {'decisions', 'intent', 'measurement', 'problem', 'work'}))
        result = model.measure(ROOT, meta=meta)
        self.assertEqual(list(result['groups']), ['management', 'engineering'])
        self.assertEqual({group: sorted(item['systems']) for group, item in result['groups'].items()},
                         {group: sorted(name for name in groups if groups[name] == group) for group in model.GROUPS})
        for item in result['groups'].values():
            self.assertEqual(sum(item['levels'].values()), len(item['systems']))
        text = model.summary(result).splitlines()
        heading = {line.strip().split(' ', 1)[0]: at for at, line in enumerate(text) if line.startswith('  ')
                   and not line.startswith('    ') and line.strip().split(' ', 1)[0] in model.GROUPS}
        self.assertLess(heading['management'], heading['engineering'])
        self.assertIn('    intent: ', '\n'.join(text[heading['management']:heading['engineering']]))
        self.assertIn('    standard: ', '\n'.join(text[heading['engineering']:]))

    def test_the_rules_whose_tooling_d314_stopped_are_dormant_and_the_ones_tower_gate_runs_are_not(self):
        # D-326, checked against the live flow: D-329 brought `pr metadata` back to tower/gate, so the lane and the
        # decision-wait refusals it runs stay blocking; the Origin adapter, the box's retro store, the CO1 program
        # check, the stopped runner service and the stopped merge train run only in Origin-era tooling
        found = model.objects(ROOT)
        dormant = sorted(id for id, item in found.items() if item['type'] == 'STD' and item['state'] == 'dormant')
        self.assertEqual(dormant, [
            'STD-forge-origin-refuse-remote',
            'STD-program-plan-block',
            'STD-retro-shape-errors',
            'STD-service-credentials-refused-sentence',
            'STD-service-runner-refused',
            'STD-train-ownership-refusals',
            'STD-train-refused',
        ])
        self.assertTrue(all(found[id]['rule']['dormant_by'] == 'D-314' for id in dormant))
        for id in ('STD-structure-lane-errors', 'STD-decision-wait-errors'):
            self.assertEqual(found[id]['state'], 'blocking', id)
        self.assertEqual(model.skipped_stage_errors(found, ROOT), [])
        counted = model.standard_measure(found, today='2026-11-22')
        self.assertEqual(counted['unreviewed'], 0)
        self.assertEqual(counted['dormant'], len(dormant))
        managed = model.management_measure(found, today='2026-11-22')
        self.assertEqual(managed['effective'], ['VER-v9'])
        self.assertEqual(found['VER-v8']['state'], 'superseded')

    def test_system_metadata_uses_english_names_unique_acquisition_owner_and_current_intent_model(self):
        meta = model.metamodel(ROOT)
        systems = meta['systems']
        self.assertEqual(systems['security']['name'], 'Security')
        self.assertEqual(systems['supply']['name'], 'Supply')
        self.assertNotIn('15288/12207 acquisition', systems['configuration']['processes'])
        self.assertIn('15288/12207 acquisition', systems['supply']['processes'])
        self.assertIn('D-348', systems['intent']['description'])
        self.assertNotIn('D-347', systems['intent']['measure'])
        self.assertNotIn('objective', systems['intent']['measure'].lower())

    def test_every_refusal_and_gate_stage_of_this_checkout_has_a_rule(self):
        warnings = model.rule_findings(model.objects(ROOT), ROOT)
        self.assertEqual([line for line in warnings if 'with no rule of the standard' in line], [])

    def test_every_premise_of_the_register_is_an_object_and_a_decision_assumes_the_premises_it_names(self):
        import premises
        records, _ = premises.load(ROOT)
        found = model.objects(ROOT)
        self.assertEqual({id for id, item in found.items() if item['type'] == 'P'}, set(records))
        assuming = next(item for item in found.values() if item['type'] == 'D'
                        and any(link['type'] == 'assumes' for link in item['links']))
        target = next(link['target'] for link in assuming['links'] if link['type'] == 'assumes')
        self.assertEqual(found[target]['type'], 'P')
        counted = model.knowledge_measure(found)
        self.assertEqual(counted['premises'], len(records))
        high = [record for record in records.values() if record['radius'] == 'high'
                and record['status'] not in ('confirmed', 'validated', 'refuted')]
        self.assertEqual(counted['high_unsettled'], len(high))

    def test_a_decision_that_says_it_refutes_a_premise_it_names_refutes_it_and_is_not_counted_as_assuming_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / Path(model.DECISION_RECORDS).parent
            folder.mkdir(parents=True)
            (folder / 'D-901.md').write_text('---\nnumber: D-901\npremises: P-1, P-2\n---\nThis refutes P-1 by measure.\n')
            links = next(item for item in model.read_decisions(tmp) if item['id'] == 'D-901')['links']
        self.assertEqual(links, [{'type': 'refutes', 'target': 'P-1'}, {'type': 'assumes', 'target': 'P-2'}])
        found = {'P-1': {'id': 'P-1', 'type': 'P', 'state': 'refuted', 'body': {}, 'links': []},
                 'P-2': {'id': 'P-2', 'type': 'P', 'state': 'refuted', 'body': {}, 'links': []},
                 'D-901': {'id': 'D-901', 'type': 'D', 'state': 'accepted', 'body': '', 'links': links}}
        self.assertEqual(model.knowledge_measure(found)['refuted_assumed'], 1)
        self.assertEqual(model.knowledge_measure(model.objects(ROOT))['refuted_assumed'], 0)

    def test_show_names_an_object_with_its_links_out_and_in(self):
        text = model.show('UNIT:engine-model', ROOT)
        self.assertIn('UNIT:engine-model  UNIT  active  units/engine-model/unit.json', text)
        self.assertIn('-> depends-on UNIT:engine-config', text)
        with self.assertRaises(model.ModelError):
            model.show('UNIT:no-such-unit', ROOT)


class DecisionTable(unittest.TestCase):
    """The rows of DECISIONS.md: the state their Status cell says, their text as the fingerprint, and a verifies link
    only from the test files and cases their Proof cell names when every one exists."""

    HEADER = '| Id | Date | Decision | Invariant | Proof (test) | Status |\n|---|---|---|---|---|---|\n'

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-table-'))
        self.addCleanup(shutil.rmtree, self.root)
        write(self.root, 'scripts/tests/test_alpha.py', 'class Alpha(unittest.TestCase):\n    def test_holds(self):\n        pass\n')
        write(self.root, 'scripts/tests/beta.test.sh', 'test_runs() {\n  true\n}\n')

    def rows(self, *rows):
        write(self.root, model.DECISION_TABLE, '# Register\n\n' + self.HEADER + ''.join(f'{row}\n' for row in rows))
        found, tests = model.read_decisions(self.root), {}
        for item in found:
            if item['type'] == 'TEST':
                tests.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        return {item['id']: item for item in found if item['type'] == 'D'}, tests

    def test_a_superseded_retired_or_replaced_status_is_an_inactive_state_and_any_other_is_accepted(self):
        decisions, _ = self.rows('| D-1 | d | x | - | prose | superseded by D-3 (V3) |',
                                 '| D-2 | d | x | - | prose | retired with the site (D-105) |',
                                 '| D-3 | d | x | - | prose | replaced by D-4 |',
                                 '| D-4 | d | x | - | prose | Deprecated |',
                                 '| D-5 | d | x | - | prose | proven (step 3 replaced the allowance) |',
                                 '| D-6 | d | x | - | prose | recorded |')
        self.assertEqual({id: item['state'] for id, item in decisions.items()},
                         {'D-1': 'superseded', 'D-2': 'deprecated', 'D-3': 'superseded', 'D-4': 'deprecated',
                          'D-5': 'accepted', 'D-6': 'accepted'})

    def test_proposed_records_and_rows_stay_proposed_and_do_not_supersede_accepted_decisions(self):
        decisions, _ = self.rows('| D-1 | d | x | - | prose | proposed |')
        self.assertEqual(decisions['D-1']['state'], 'proposed')
        folder = self.root / Path(model.DECISION_RECORDS).parent
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'D-900.md').write_text('---\nnumber: D-900\npremises: none\n---\nOwner rule.\n')
        (folder / 'D-901.md').write_text('---\nnumber: D-901\npremises: none\nstatus: proposed\nsupersedes: D-900\n---\n'
                                         'Proposed change (decided by the session under D-325).\n')
        by_id = {item['id']: item for item in model.read_decisions(self.root) if item['type'] == 'D'}
        self.assertEqual((by_id['D-900']['state'], by_id['D-900']['authority']), ('accepted', 'owner'))
        self.assertEqual((by_id['D-901']['state'], by_id['D-901']['authority']), ('proposed', 'session'))
        self.assertEqual(set(model.metamodel(ROOT)['types']['D']['inactive_states']), {'deprecated', 'superseded'})

    def test_d360_independent_approver_no_self_approval_and_daniel_only_for_money_and_people(self):
        """D-360 amendment (supersedes D-349): an author never approves own work, an independent approver decides
        without waiting on Daniel, an accepted decision supersedes a proposed one, and only money/people wait on Daniel."""
        import config
        folder = self.root / Path(model.DECISION_RECORDS).parent
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'D-910.md').write_text('---\nnumber: D-910\npremises: none\nstatus: proposed\n---\nDraft rule.\n')
        (folder / 'D-911.md').write_text('---\nnumber: D-911\npremises: none\nauthority: owner\nsupersedes: D-910\n---\n'
                                         'Torre por delegacao do Daniel 22/11/2026.\n')
        (folder / 'D-912.md').write_text('---\nnumber: D-912\npremises: none\nauthor: lane-a\napprover: torre\n---\n'
                                         'Independent approval of tailoring.\n')
        (folder / 'D-913.md').write_text('---\nnumber: D-913\npremises: none\nauthority: owner\nauthor: lane-a\n'
                                         'approver: lane-a\n---\nAttempted self-approval.\n')
        by_id = {item['id']: item for item in model.read_decisions(self.root) if item['type'] == 'D'}
        self.assertEqual(by_id['D-910']['state'], 'superseded', 'accepted D-911 supersedes proposed D-910')
        self.assertFalse(model.independently_approved(by_id['D-910']))
        self.assertEqual((by_id['D-911']['state'], by_id['D-911']['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(by_id['D-911']))
        self.assertEqual((by_id['D-912']['state'], by_id['D-912']['authority']), ('accepted', 'independent'))
        self.assertTrue(model.independently_approved(by_id['D-912']))
        self.assertTrue(model.independently_approved(by_id['D-912'], scope='tailoring'))
        self.assertTrue(model.independently_approved(by_id['D-912'], scope='security'))
        self.assertEqual(by_id['D-913']['authority'], 'self')
        self.assertFalse(model.independently_approved(by_id['D-913']))
        self.assertFalse(model.independently_approved(by_id['D-913'], scope='tailoring'))
        for owner_scope in ('money', 'people'):
            self.assertTrue(model.requires_daniel(owner_scope), owner_scope)
            self.assertFalse(model.independently_approved(by_id['D-912'], scope=owner_scope), owner_scope)
            self.assertTrue(model.independently_approved(by_id['D-911'], scope=owner_scope), owner_scope)
            self.assertFalse(model.independently_approved(by_id['D-913'], scope=owner_scope), owner_scope)
        for non_owner_scope in ('tailoring', 'security', 'governance', 'decisions'):
            self.assertFalse(model.requires_daniel(non_owner_scope), non_owner_scope)
        self.assertEqual(set(model.OWNER_ONLY_SCOPES), set(config.get('regime.exception_kept', ROOT)))

    def test_a_record_that_names_what_it_supersedes_makes_those_records_and_rows_superseded(self):
        # D-335: a record is written once, so an accepted record changes state only by a later record's supersedes:
        write(self.root, 'docs/domain/decisions/D-7.md', '---\nnumber: D-7\ntime: t\npremises: none\nproof: x\n---\nold\n')
        write(self.root, 'docs/domain/decisions/D-8.md', '---\nnumber: D-8\ntime: t\npremises: none\nproof: x\n---\nkept\n')
        write(self.root, 'docs/domain/decisions/D-9.md',
              '---\nnumber: D-9\ntime: t\npremises: none\nsupersedes: D-7, D-1\nproof: x\n---\nnew\n')
        decisions, _ = self.rows('| D-1 | d | x | - | prose | recorded |', '| D-2 | d | x | - | prose | retired (D-9) |')
        self.assertEqual({id: item['state'] for id, item in decisions.items()},
                         {'D-1': 'superseded', 'D-2': 'deprecated', 'D-7': 'superseded', 'D-8': 'accepted', 'D-9': 'accepted'})
        self.assertEqual([link for link in decisions['D-9']['links'] if link['type'] == 'supersedes'],
                         [{'type': 'supersedes', 'target': 'D-7'}, {'type': 'supersedes', 'target': 'D-1'}])

    def test_a_proof_whose_file_and_cases_exist_links_the_test(self):
        decisions, tests = self.rows(
            '| D-1 | d | x | - | `scripts/tests/test_alpha.py` › "test_holds" and `Alpha`; `beta.test.sh` (`test_runs`) | recorded |',
            '| D-2 | d | x | - | `scripts/tests/test_alpha.py` (the reading, the refusal) | proven |')
        self.assertEqual(decisions['D-1']['proof']['outcome'], 'proven')
        self.assertIn({'type': 'verifies', 'target': 'D-1'}, tests['TEST:scripts/tests/test_alpha.py']['links'])
        self.assertIn({'type': 'verifies', 'target': 'D-1'}, tests['TEST:scripts/tests/beta.test.sh']['links'])
        self.assertIn({'type': 'verifies', 'target': 'D-2'}, tests['TEST:scripts/tests/test_alpha.py']['links'])

    def test_a_missing_case_or_file_leaves_the_decision_unproven_and_listed(self):
        decisions, tests = self.rows(
            '| D-1 | d | x | - | `scripts/tests/test_alpha.py` › "test_holds", "test_gone" | proven |',
            '| D-2 | d | x | - | `scripts/tests/test_alpha.py` (`test_holds`); `scripts/tests/test_gone.py` | proven |')
        self.assertEqual(decisions['D-1']['proof'], {'outcome': 'dangling', 'outside': [],
                                                     'missing': ['scripts/tests/test_alpha.py › test_gone']})
        self.assertEqual(decisions['D-2']['proof']['missing'], ['scripts/tests/test_gone.py'])
        self.assertEqual(tests, {})
        _, warnings = model.check(model.metamodel(ROOT), {**decisions, **tests})
        self.assertIn(f'D-2: its proof names scripts/tests/test_gone.py, which does not exist ({model.DECISION_TABLE})',
                      warnings)

    def test_a_prose_proof_or_an_empty_one_links_nothing(self):
        decisions, tests = self.rows('| D-1 | d | x | - | ADR-24; `scripts/gate-local` checks for it | recorded |',
                                     '| D-2 | d | x | - | test pending: each wave carries its tests | test pending |',
                                     '| D-3 | d | x | - | — | recorded |')
        self.assertEqual([decisions[id]['proof']['outcome'] for id in ('D-1', 'D-2', 'D-3')], ['prose', 'prose', 'none'])
        self.assertEqual(tests, {})

    def test_the_fingerprint_is_the_row_so_a_changed_row_is_detected(self):
        before, _ = self.rows('| D-1 | d | x | - | prose | recorded |', '| D-2 | d | y | - | prose | recorded |')
        after, _ = self.rows('| D-1 | d | x, amended | - | prose | recorded |', '| D-2 | d | y | - | prose | recorded |')
        self.assertNotEqual(before['D-1']['fingerprint'], after['D-1']['fingerprint'])
        self.assertEqual(before['D-2']['fingerprint'], after['D-2']['fingerprint'])

    def test_a_decision_row_below_another_table_keeps_the_register_columns(self):
        write(self.root, model.DECISION_TABLE, self.HEADER + '| D-1 | d | x | - | prose | recorded |\n\n## Questions\n\n'
              '| Id | Question | Decision | Implemented in |\n|---|---|---|---|\n| Q1 | q | D-1 | S1 |\n'
              '| D-2 | d | x | - | `scripts/tests/test_alpha.py` | superseded by D-1 |\n')
        decisions = {item['id']: item for item in model.read_decisions(self.root) if item['type'] == 'D'}
        self.assertEqual(sorted(decisions), ['D-1', 'D-2'])
        self.assertEqual(decisions['D-2']['state'], 'superseded')
        self.assertEqual(decisions['D-2']['proof']['outcome'], 'proven')

    def test_a_record_supports_proposed_status_and_file_case_proofs(self):
        write(self.root, 'docs/domain/decisions/D-10.md',
              '---\nnumber: D-10\ntime: t\npremises: none\nproof: scripts/tests/test_alpha.py › "test_holds"\n---\naccepted\n')
        write(self.root, 'docs/domain/decisions/D-11.md',
              '---\nnumber: D-11\ntime: t\npremises: none\nstatus: proposed\nsupersedes: D-10\n'
              'proof: scripts/tests/test_alpha.py › test_holds\n---\nproposed\n')
        write(self.root, 'docs/domain/decisions/D-12.md',
              '---\nnumber: D-12\ntime: t\npremises: none\nproof: scripts/tests/test_alpha.py › "test_missing"\n---\nmissing case\n')
        write(self.root, 'docs/domain/decisions/D-13.md',
              '---\nnumber: D-13\ntime: t\npremises: none\nproof: scripts/tests/test_gone.py\n---\nsuperseded old\n')
        write(self.root, 'docs/domain/decisions/D-14.md',
              '---\nnumber: D-14\ntime: t\npremises: none\nsupersedes: D-13\nproof: scripts/tests/test_alpha.py\n---\nnewer\n')
        items = model.read_decisions(self.root)
        decisions = {item['id']: item for item in items if item['type'] == 'D'}
        tests = {}
        for item in items:
            if item['type'] == 'TEST':
                tests.setdefault(item['id'], {**item, 'links': []})['links'] += item['links']
        # Proposed D-11 stays proposed and does NOT supersede accepted D-10; accepted D-14 supersedes D-13.
        self.assertEqual(decisions['D-10']['state'], 'accepted')
        self.assertEqual(decisions['D-11']['state'], 'proposed')
        self.assertEqual(decisions['D-13']['state'], 'superseded')
        self.assertEqual(decisions['D-10']['proof']['outcome'], 'proven')
        self.assertEqual(decisions['D-10']['proof_cases'], ['scripts/tests/test_alpha.py › test_holds'])
        self.assertEqual(decisions['D-11']['proof_cases'], ['scripts/tests/test_alpha.py › test_holds'])
        self.assertEqual(decisions['D-12']['proof'], {'outcome': 'dangling', 'outside': [],
                                                      'missing': ['scripts/tests/test_alpha.py › test_missing']})
        targets = {link['target'] for link in tests['TEST:scripts/tests/test_alpha.py']['links']}
        self.assertEqual(targets, {'D-10', 'D-11', 'D-14'})
        # Active D-12 warns on missing case; historical superseded D-13 does not warn on gone file.
        _, warnings = model.check(model.metamodel(ROOT), {**decisions, **tests})
        self.assertIn('D-12: its proof names scripts/tests/test_alpha.py › test_missing, which does not exist '
                      '(docs/domain/decisions/D-12.md)', warnings)
        self.assertFalse([line for line in warnings if line.startswith('D-13:')])
        # Proposed row in DECISIONS.md also maps to proposed state.
        table_decisions, _ = self.rows('| D-20 | d | x | - | `scripts/tests/test_alpha.py` | proposed |')
        self.assertEqual(table_decisions['D-20']['state'], 'proposed')

    def test_real_register_marks_d011_superseded_and_d319_proven(self):
        decisions = {item['id']: item for item in model.read_decisions(ROOT) if item['type'] == 'D'}
        self.assertEqual(decisions['D-011']['state'], 'superseded')
        self.assertEqual(decisions['D-319']['state'], 'accepted')
        self.assertEqual(decisions['D-319']['proof']['outcome'], 'proven')


class CheaperPath(unittest.TestCase):
    """D-327: the retrospective samples merged PRs and the measurement system reads the share with a cheaper path."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-cheaper-'))
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'contracts' / 'model', self.root / 'contracts' / 'model')

    def sample(self, name, answers, **extra):
        prs = [{'number': index + 1, 'title': f't{index}', 'cheaper': answer, 'why': 'w'}
               for index, answer in enumerate(answers)]
        write(self.root, f'docs/programs/p/{name}.json',
              {'id': name, 'program': 'p', 'date': '2026-11-19', 'base': 'abc1234', 'prs': prs, **extra})

    def test_with_no_sample_the_measure_reports_no_sample(self):
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['prs'], found['share'], found['met']), (0, None, None))
        self.assertIn('no sample', model.cheaper_path_line(found))

    def test_the_share_of_yes_over_every_sampled_pr_against_the_target_under_10_percent(self):
        self.sample('retro-sample-1', [True] + [False] * 9)
        self.sample('retro-sample-2', [False] * 10)
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['samples'], found['prs'], found['cheaper']), (2, 20, 1))
        self.assertAlmostEqual(found['share'], 0.05)
        self.assertTrue(found['met'])
        self.sample('retro-sample-2', [True, False])
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['share'], found['met']), (2 / 12, False))
        self.assertIn('2 of 12 sampled PR(s)', model.cheaper_path_line(found))

    def test_a_sample_that_breaks_its_contract_is_a_problem_left_out_of_the_share(self):
        self.sample('retro-sample-1', [False], extra='x')
        self.sample('retro-sample-2', [True], id='retro-sample-9')
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['samples'], found['share']), (0, None))
        self.assertEqual(len([line for line in found['problems'] if 'retro-sample-1' in line]), 1)
        self.assertTrue(any('its id must equal the file name retro-sample-2' in line for line in found['problems']))

    def test_the_tree_samples_ten_prs_per_retrospective_and_the_measure_reports_it(self):
        found = model.cheaper_path_measure(ROOT)
        self.assertEqual(found['problems'], [])
        self.assertGreaterEqual(found['samples'], 1)
        for path in sorted(ROOT.glob(model.RETRO_SAMPLES)):
            self.assertEqual(len(json.loads(path.read_text())['prs']), 10, path)
        self.assertIn('measurement: cheaper path (D-327)', model.summary(model.measure(ROOT)))

    def test_independent_reviewer_is_required_and_self_or_unreviewed_samples_are_flagged(self):
        # M5: reviewer == author_session is a model error; missing reviewer marks unreviewed/weakness
        meta = model.metamodel(ROOT)
        self.sample('retro-sample-1', [False], reviewer='session-a', author_session='session-a')
        found = model.cheaper_path_measure(self.root)
        self.assertEqual(found['samples'], 0)
        self.assertTrue(any('reviewer must be independent of author_session' in line for line in found['problems']))
        self.sample('retro-sample-1', [False])
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['unreviewed'], found['reviewed'], found['met']), (1, False, True))
        self.assertIn('1 unreviewed/self-assessed', model.cheaper_path_line(found))
        meas = {item['id']: item for item in model.read_measures(self.root)}['MEAS-cheaper-path']
        self.assertTrue(model.is_weakness(meta, meas), 'unreviewed sample is an operational weakness')
        self.sample('retro-sample-1', [False], reviewer='auditor-b', author_session='session-a')
        found = model.cheaper_path_measure(self.root)
        self.assertEqual((found['unreviewed'], found['reviewed'], found['met'], found['problems']), (0, True, True, []))
        self.assertNotIn('unreviewed', model.cheaper_path_line(found))
        meas = {item['id']: item for item in model.read_measures(self.root)}['MEAS-cheaper-path']
        self.assertFalse(model.is_weakness(meta, meas), 'independently reviewed met sample clears weakness')

    def test_construction_measure_separates_explicit_implements_from_diff_only_changes(self):
        found = {
            'CHG-1': {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                      'links': [{'type': 'implements', 'target': 'UNIT:a'},
                                {'type': 'implements', 'target': 'UNIT:b', 'source': 'diff'}]},
            'CHG-2': {'id': 'CHG-2', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                      'links': [{'type': 'implements', 'target': 'UNIT:a', 'source': 'diff'}]},
            'CHG-3': {'id': 'CHG-3', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f',
                      'links': [{'type': 'implements', 'target': 'REQ-a', 'source': 'requirement'}]},
            'CHG-4': {'id': 'CHG-4', 'type': 'CHG', 'state': 'merged', 'fingerprint': 'f', 'links': []},
            'CHG-5': {'id': 'CHG-5', 'type': 'CHG', 'state': 'reverted', 'fingerprint': 'f', 'links': []},
        }
        counted = model.construction_measure(found)
        self.assertEqual((counted['changes'], counted['explicit'], counted['diff_only'], counted['unlinked']),
                         (len(['1', '2', '3', '4']), len(['1', '3']), 1, 1))
        self.assertAlmostEqual(counted['explicit_share'], len(['1', '3']) / len(['1', '2', '3', '4']))
        real = model.measure(ROOT)
        self.assertEqual(real['construction']['explicit'] + real['construction']['diff_only']
                         + real['construction']['unlinked'], real['construction']['changes'])
        self.assertGreater(real['construction']['diff_only'], 0)
        self.assertGreater(real['construction']['explicit'], 0)
        self.assertIn('reviewed', real['measurement']['cheaper_path'])
        self.assertIn('construction: ', model.summary(real))


class SupportSystems(unittest.TestCase):
    """F7e: the measures (MEAS), the work items (WORK) and the assessments (ASSESS) read from data that exists."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='model-support-'))
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(ROOT / 'contracts' / 'model', self.root / 'contracts' / 'model')
        self.meta = model.metamodel(ROOT)

    def conformant(self, item, found):
        return model.covered(self.meta, item, model.incoming(found), found)

    def test_measures_come_from_the_slo_registry_the_validations_and_the_cheaper_path(self):
        slo_props = json.loads((ROOT / model.SLO_REGISTRY).read_text())['properties']
        retired_default = slo_props['slo.gate_tier1_p95_s']['default']
        queue_default = slo_props['slo.train_queue_time_p95_s']['default']
        pace_default = slo_props['slo.merged_prs_per_hour_min']['default']
        write(self.root, model.SLO_REGISTRY, {'properties': {
            'slo.gate_tier1_p95_s': {'default': retired_default, 'description': 'retired', 'x-unit': 's',
                                     'deprecated': True,
                                     'x-readers': ['docs/domain/decisions/D-351.md', 'scripts/lib/model.py']},
            'slo.train_queue_time_p95_s': {'default': queue_default, 'description': 'need', 'x-unit': 's',
                                           'x-readers': ['scripts/lib/slo.py', model.SLO_CONSUMER]},
            'slo.merged_prs_per_hour_min': {'default': pace_default, 'description': 'need',
                                            'x-readers': ['scripts/lib/slo.py']}}})
        write(self.root, 'config/validation/VAL-a.json', {'id': 'VAL-a', 'statement': 's', 'owner': 'capacity',
                                                          'measure': {'kind': 'run-durations', 'workflow': 'deploy'},
                                                          'comparator': 'lte', 'threshold': 1})
        write(self.root, 'config/validation/VAL-b.json', {'id': 'VAL-b', 'statement': 's', 'owner': 'efficiency',
                                                          'measure': {'kind': 'unwired', 'source': 'x'},
                                                          'comparator': 'lte', 'threshold': 200})
        found = {item['id']: item for item in model.read_measures(self.root)}
        self.assertEqual(sorted(found), ['MEAS-cheaper-path', 'MEAS-gate-tier1-p95-s', 'MEAS-merged-prs-per-hour-min',
                                         'MEAS-run-durations-deploy', 'MEAS-train-queue-time-p95-s', 'MEAS-unwired-b'])
        self.assertEqual(found['MEAS-gate-tier1-p95-s']['state'], 'retired')
        self.assertFalse(model.is_active(self.meta, found['MEAS-gate-tier1-p95-s']))
        self.assertEqual(found['MEAS-unwired-b']['state'], 'proposed')
        self.assertEqual(found['MEAS-merged-prs-per-hour-min']['body']['consumer'], '')
        self.assertEqual(found['MEAS-train-queue-time-p95-s']['body']['criterion'], f'max {queue_default}')
        self.assertEqual(found['MEAS-run-durations-deploy']['body']['scale'], 'derived')
        found['VAL-a'] = {'id': 'VAL-a', 'type': 'VAL', 'state': 'met', 'links': [], 'fingerprint': 'f'}
        found['VAL-b'] = {'id': 'VAL-b', 'type': 'VAL', 'state': 'defined', 'links': [], 'fingerprint': 'f'}
        model.derive_measures(found, self.root)
        self.assertEqual(found['VAL-a']['links'], [{'type': 'measured-by', 'target': 'MEAS-run-durations-deploy'}])
        judged = {id: self.conformant(item, found) for id, item in found.items()
                  if item['type'] == 'MEAS' and model.is_active(self.meta, item)}
        # wired, with a need, a consumer, a criterion and a value on HEAD; an SLO with no GitHub snapshot has no value
        self.assertEqual(judged, {'MEAS-cheaper-path': False, 'MEAS-merged-prs-per-hour-min': False,
                                  'MEAS-run-durations-deploy': True, 'MEAS-train-queue-time-p95-s': False,
                                  'MEAS-unwired-b': False})
        self.assertEqual(model.measures_measure(found)['measures'], len(judged))
        CheaperPath.sample(self, 'retro-sample-1', [False])
        fresh = {item['id']: item for item in model.read_measures(self.root)}['MEAS-cheaper-path']
        self.assertTrue(self.conformant(fresh, {fresh['id']: fresh}))

    def test_work_items_come_from_the_plans_the_phases_and_the_queue(self):
        units = [{'id': 'U1', 'done': ['x'], 'pr': 7}, {'id': 'U2', 'done': []}]
        write(self.root, 'docs/programs/p/plan.md', '# p\n\n```json program.v1\n' + json.dumps({'units': units}) + '\n```\n')
        write(self.root, 'docs/programs/p/phases/F1.md', '## Plano\n1. **F1a** (esta PR): a.\n2. **F1b, the b:** b.\n')
        write(self.root, 'docs/programs/q/phases/F2.md', '# q — F2: the target\n\nNo items.\n')
        write(self.root, 'docs/programs/r/plan.md', '```json program.v1\n{"units": \n```\n')
        write(self.root, model.QUEUE_FILE, '| # | Unidade | Valor | Escopo (arquivos) |\n|---|---|---|---|\n'
                                           '| F9 | u | v | scripts/x |\n\nafter\n')
        write(self.root, 'docs/programs/_template/plan.md', 'template')
        found = {item['id']: item for item in model.read_work(self.root)}
        self.assertEqual(sorted(found), ['WORK-p-F1a', 'WORK-p-F1b', 'WORK-p-U1', 'WORK-p-U2', 'WORK-program-p',
                                         'WORK-program-q', 'WORK-program-r', 'WORK-program-vazao', 'WORK-q-F2',
                                         'WORK-vazao-F9'])
        self.assertEqual(found['WORK-p-F1b']['body']['text'], 'the b b.')
        self.assertEqual((found['WORK-p-U1']['state'], found['WORK-p-U2']['state']), ('delivered', 'queued'))
        self.assertIn('does not parse', found['WORK-program-r']['problems'][0])
        found['CHG-1'] = {'id': 'CHG-1', 'type': 'CHG', 'state': 'merged', 'links': [], 'fingerprint': 'f',
                          'body': {'names': ['F1a', 'F7z']}}
        model.derive_work(found)
        self.assertEqual(found['CHG-1']['links'], [{'type': 'tracks', 'target': 'WORK-p-F1a'}])
        self.assertEqual((found['WORK-p-F1a']['state'], found['WORK-p-F1b']['state']), ('delivered', 'queued'))
        self.assertEqual((found['WORK-program-p']['state'], found['WORK-program-q']['state']), ('in-progress', 'queued'))
        judged = {id: self.conformant(item, found) for id, item in found.items() if item['type'] == 'WORK'}
        self.assertEqual([id for id, ok in sorted(judged.items()) if not ok], ['WORK-p-U2', 'WORK-program-r'])

    def test_archived_programs_leave_active_work_counts_and_invalid_archive_is_a_problem(self):
        write(self.root, 'docs/programs/old/plan.md', '```json program.v1\n' + json.dumps({
            'units': [{'id': 'A1', 'done': ['x'], 'pr': 1}, {'id': 'A2', 'done': ['y']}]}) + '\n```\n')
        write(self.root, 'docs/programs/old/archived.json', {
            'archived_by': 'D-314', 'archived_at': '2026-11-22', 'reason': 'Origin-era program retired.'})
        write(self.root, 'docs/programs/live/phases/F1.md', '## Plano\n1. **F1a:** live item.\n')
        write(self.root, 'docs/programs/bad/phases/F1.md', '## Plano\n1. **B1a:** bad archive.\n')
        write(self.root, 'docs/programs/bad/archived.json', {'archived_by': 'not-a-decision'})
        found = {item['id']: item for item in model.read_work(self.root)}
        model.derive_work(found)
        self.assertEqual(found['WORK-program-old']['state'], 'archived')
        self.assertEqual(found['WORK-old-A1']['state'], 'delivered')
        self.assertEqual(found['WORK-old-A2']['state'], 'archived')
        self.assertEqual(found['WORK-program-live']['state'], 'queued')
        self.assertTrue(found['WORK-program-bad'].get('problems'))
        meta = model.metamodel(ROOT)
        self.assertFalse(model.is_active(meta, found['WORK-program-old']))
        self.assertFalse(model.is_active(meta, found['WORK-old-A2']))
        counted = model.work_measure(found)
        self.assertEqual((counted['programs'], counted['archived_programs']), (len(['live', 'bad']), len(['old'])))
        self.assertEqual((counted['items'], counted['archived_items']), (len(['F1a', 'B1a']), len(['A1', 'A2'])))

    def test_an_assessment_rests_on_evidence_only_when_a_rule_judges_an_object_of_its_system(self):
        rated = {'level': 'N', 'share': 0, 'objects': 3, 'not_judged': 3}
        empty = model.assessment('s', rated, 'abc')
        self.assertEqual((empty['id'], empty['state'], empty['body']['evidence']), ('ASSESS-s', 'calculated', False))
        self.assertFalse(self.conformant(empty, {empty['id']: empty}))
        judged = model.assessment('s', {**rated, 'not_judged': 1}, 'abc')
        self.assertTrue(self.conformant(judged, {judged['id']: judged}))

    def test_the_tree_reads_the_three_systems_and_assesses_every_system_on_head(self):
        found = model.measure(ROOT)
        systems = found['systems']
        for name in ('measurement', 'work', 'conformance'):
            self.assertGreater(systems[name]['objects'], 0, name)
            self.assertEqual(systems[name]['not_judged'], 0, name)
        self.assertEqual(systems['conformance']['objects'], len(systems))
        self.assertEqual(found['measurement']['unread'], 0)  # the active SLOs read their GitHub snapshot (runs.SLO_FILE)
        slo_props = json.loads((ROOT / model.SLO_REGISTRY).read_text())['properties']
        active_slos = [name for name, _ in model.SLO_MEASURES if not slo_props.get(name, {}).get('deprecated')]
        self.assertEqual(len(found['measurement']['slos']), len(active_slos))
        self.assertNotIn('MEAS-gate-tier1-p95-s', found['measurement']['slos'])
        self.assertNotIn('MEAS-gate-tier1-p95-s', found['systems']['measurement']['weakness_ids'])
        self.assertEqual(model.objects(ROOT)['MEAS-gate-tier1-p95-s']['state'], 'retired')
        self.assertGreater(found['measurement']['fresh'], 0)
        self.assertIn('slo', found['measurement']['snapshot_lag'])
        self.assertIn('work: ', model.summary(found))
        self.assertEqual(found['work']['programs'], 1)
        self.assertEqual(found['work']['archived_programs'], len(list((ROOT / 'docs/programs').glob('*/archived.json'))))

    def test_operational_weaknesses_keep_systems_below_f_and_open_apart_from_catalog_integrity(self):
        # C1: catalog conformance stays intact while not-met VAL/NC, breached SLOs, unmet cheaper-path,
        # and unclosed assessments block F and closed: true
        meta = model.metamodel(ROOT)
        found = {
            'VAL-ok': {'id': 'VAL-ok', 'type': 'VAL', 'state': 'met', 'fingerprint': 'f', 'links': []},
            'VAL-miss': {'id': 'VAL-miss', 'type': 'VAL', 'state': 'not-met', 'fingerprint': 'f', 'links': []},
            'NC-miss': {'id': 'NC-miss', 'type': 'NC', 'state': 'not-met', 'fingerprint': 'f',
                        'body': {'untracked': False}, 'links': [{'type': 'necessary-for', 'target': 'INT-1'}]},
            'INT-1': {'id': 'INT-1', 'type': 'INT', 'state': 'active', 'fingerprint': 'f', 'links': []},
            'MEAS-slo': {'id': 'MEAS-slo', 'type': 'MEAS', 'state': 'active', 'fingerprint': 'f',
                         'body': {'need': 'n', 'consumer': 'c', 'criterion': 'max 0', 'fresh': True, 'breached': True},
                         'links': []},
            'MEAS-cheap': {'id': 'MEAS-cheap', 'type': 'MEAS', 'state': 'active', 'fingerprint': 'f',
                           'body': {'need': 'n', 'consumer': 'c', 'criterion': 'lt 0.1', 'fresh': True, 'met': False},
                           'links': []},
        }
        into = model.incoming(found)
        for name, expected in (('validation', ['VAL-miss']), ('problem', ['NC-miss']),
                               ('measurement', ['MEAS-cheap', 'MEAS-slo'])):
            rated = model.rate_system(meta, found, into, set(), name)
            self.assertEqual((rated['catalog_level'], rated['level'], rated['operational_ready'], rated['closed']),
                             ('F', 'L', False, False), name)
            self.assertEqual(rated['weakness_ids'], expected, name)
            self.assertIn('catalog, below F', model.system_line(rated))
        # Fixing operational states restores F, operational_ready, and closed
        found['VAL-miss']['state'] = 'met'
        found['MEAS-slo']['body']['breached'] = False
        found['MEAS-cheap']['body']['met'] = True
        for name in ('validation', 'measurement'):
            rated = model.rate_system(meta, found, into, set(), name)
            self.assertEqual((rated['level'], rated['operational_ready'], rated['closed'], rated['weakness_ids']),
                             ('F', True, True, []), name)
        # ASSESS reflects readiness of assessed systems
        open_assess = model.assessment('validation', {'level': 'L', 'catalog_level': 'F', 'share': 1, 'objects': 1,
                                                      'not_judged': 0, 'weaknesses': 1, 'closed': False}, 'abc')
        self.assertTrue(model.is_weakness(meta, open_assess))
        self.assertTrue(model.covered(meta, open_assess, {}, {'ASSESS-validation': open_assess}))
        closed_assess = model.assessment('validation', {'level': 'F', 'catalog_level': 'F', 'share': 1, 'objects': 1,
                                                        'not_judged': 0, 'weaknesses': 0, 'closed': True}, 'abc')
        self.assertFalse(model.is_weakness(meta, closed_assess))

    def test_cross_check_validates_weakness_states_and_weakness_when(self):
        shutil.copytree(ROOT / 'config/model', self.root / 'config/model')
        write(self.root, 'config/model/types/VAL.json', {
            'id': 'VAL', 'name': 'val', 'system': 'validation', 'states': ['defined', 'met'],
            'weakness_states': ['ghost'], 'weakness_when': [{'state': ['gone']}, {}], 'description': 'd'})
        errors = model.metamodel(self.root)['errors']
        self.assertIn('type VAL: weakness_states ghost are not states of the type', errors)
        self.assertIn('type VAL: a weakness_when condition names no field', errors)
        self.assertIn('type VAL: weakness_when state gone are not states of the type', errors)

    def test_a_measure_whose_recorded_data_is_past_its_age_is_not_fresh_and_says_its_day(self):
        measure = json.loads((ROOT / 'config/problem/NC-deploy-1s.json').read_text())['measure']  # max_age_days: a week
        write(self.root, f'config/validation/runs/{measure["workflow"]}.json', {
            'workflow': measure['workflow'], 'source': 's', 'at': '2026-12-20T00:00:00Z',
            'runs': [{'id': 1, 'event': 'swap', 'conclusion': 'success', 'started': '2026-11-18T02:00:00Z', 'seconds': 1}]})
        self.assertEqual(model.source_day(measure, self.root), '2026-11-18')  # the newest run, not the day it was read
        self.assertIsNone(model.aged(measure, self.root, '2026-11-25'))
        self.assertEqual(model.aged(measure, self.root, '2026-11-26'), '2026-11-18')
        self.assertIsNone(model.aged({'kind': 'code-scan', 'paths': []}, self.root, '2026-11-26'))  # computed when asked
        for today, fresh in (('2026-11-25', True), ('2026-12-25', False)):
            found = {'VAL-a': {'id': 'VAL-a', 'type': 'VAL', 'state': 'measuring', 'links': [], 'body': {'measure': measure}},
                     'MEAS-a': {'id': 'MEAS-a', 'type': 'MEAS', 'state': 'active', 'links': [],
                                'body': {'validation': 'VAL-a', 'fresh': False}}}
            model.derive_measures(found, self.root, today)
            self.assertEqual((found['MEAS-a']['body']['fresh'], found['MEAS-a']['body'].get('stale_since')),
                             (fresh, None if fresh else '2026-11-18'), today)
        counted = model.measures_measure(found)
        self.assertEqual((counted['fresh'], counted['stale']), (0, {'MEAS-a': '2026-11-18'}))

    def test_measure_renews_the_tracked_snapshots_only_when_asked(self):
        import runs
        for argv, asked in ((['model', 'measure'], 0), (['model', 'measure', '--refresh'], 1)):
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(model, 'full_history'), \
                    mock.patch.object(model, 'objects', return_value={}), \
                    mock.patch.object(model, 'measure', return_value={'errors': []}), \
                    mock.patch.object(model, 'summary', return_value=''), \
                    mock.patch.object(model, 'refresh_runs', return_value=[]) as durations, \
                    mock.patch.object(runs, 'slo_refresh') as slo, mock.patch.object(runs, 'verdicts_refresh') as verdicts, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(model.main(), 0)
            self.assertEqual([each.call_count for each in (durations, slo, verdicts)], [asked, asked, asked], argv)

    def test_this_checkouts_scoreboard_separates_catalog_from_operational_readiness(self):
        # Hermetic scoreboard check: inject operational weaknesses vs. clean operational states (independent of clock/live runs).
        full_meta = model.metamodel(ROOT)
        scoped = ('intent', 'validation', 'measurement', 'problem', 'conformance')
        meta = {**full_meta, 'systems': {name: full_meta['systems'][name] for name in scoped}}
        base = {
            'INT-1': {'id': 'INT-1', 'type': 'INT', 'state': 'active', 'fingerprint': 'f', 'links': []},
            'VAL-ok': {'id': 'VAL-ok', 'type': 'VAL', 'state': 'met', 'fingerprint': 'f', 'links': []},
            'NC-ok': {'id': 'NC-ok', 'type': 'NC', 'state': 'met', 'fingerprint': 'f',
                      'body': {'untracked': False}, 'links': [{'type': 'necessary-for', 'target': 'INT-1'}]},
            'MEAS-slo': {'id': 'MEAS-slo', 'type': 'MEAS', 'state': 'active', 'fingerprint': 'f',
                         'body': {'need': 'n', 'consumer': 'c', 'criterion': 'max 0', 'fresh': True, 'breached': False},
                         'links': []},
            'MEAS-cheap': {'id': 'MEAS-cheap', 'type': 'MEAS', 'state': 'active', 'fingerprint': 'f',
                           'body': {'need': 'n', 'consumer': 'c', 'criterion': 'lt 0.1', 'fresh': True,
                                    'met': True, 'reviewed': True},
                           'links': []},
        }
        healthy, _ = model.assess_systems(meta, base, model.incoming(base), set(), self.root, today='2026-11-22')
        for name in ('validation', 'measurement', 'problem', 'conformance'):
            self.assertEqual((healthy[name]['catalog_level'], healthy[name]['level'],
                              healthy[name]['operational_ready'], healthy[name]['closed']), ('F', 'F', True, True), name)
        weak_found = copy.deepcopy(base)
        weak_found['VAL-ok']['state'] = 'not-met'
        weak_found['NC-ok']['state'] = 'not-met'
        weak_found['MEAS-slo']['body']['breached'] = True
        weak_found['MEAS-cheap']['body']['reviewed'] = False
        degraded, assessed = model.assess_systems(meta, weak_found, model.incoming(weak_found), set(), self.root,
                                                  today='2026-11-22')
        for name in ('validation', 'measurement', 'problem', 'conformance'):
            self.assertEqual((degraded[name]['catalog_level'], degraded[name]['level'],
                              degraded[name]['operational_ready'], degraded[name]['closed']),
                             ('F', 'L', False, False), name)
            self.assertGreater(degraded[name]['weaknesses'], 0, name)
        self.assertFalse(assessed['ASSESS-validation']['body']['ready'])

        # Structural scoreboard invariants on this checkout, valid regardless of clock or live snapshot freshness.
        found = model.measure(ROOT)
        board = found['scoreboard']
        self.assertIn('scoreboard: catalog ', model.summary(found))
        self.assertEqual(board['systems'], len(found['systems']))
        self.assertEqual(board['closed'], sorted(set(board['catalog_full']) & set(board['operational_ready'])))
        for name, system in found['systems'].items():
            if system['weaknesses'] > 0:
                self.assertNotEqual(system['level'], 'F', name)
                self.assertFalse(system['operational_ready'], name)
                self.assertFalse(system['closed'], name)
                self.assertIn(name, board['weaknesses'])
                self.assertNotIn(name, board['operational_ready'])
                self.assertNotIn(name, board['closed'])
            if system['closed']:
                self.assertEqual(system['weaknesses'], 0, name)
                self.assertTrue(system['operational_ready'], name)
                self.assertIn(name, board['catalog_full'])
                self.assertIn(name, board['operational_ready'])

    def test_run_durations_report_diagnostic_quantiles_and_outliers_while_accepting_p100(self):
        # M4 / D-337: external percentiles report alongside p100 acceptance without loosening the target.
        points = model.report_quantiles(ROOT)
        top = max(points)
        sample_values = list(points) + [top + top]
        write(self.root, 'config/validation/runs/sample-gate.json', {
            'workflow': 'sample-gate', 'source': 'fixture', 'at': '2026-11-22T00:00:00Z',
            'runs': [{'seconds': value} for value in sample_values]})
        sample_body = {'measure': {'kind': 'run-durations', 'workflow': 'sample-gate', 'percentile': top},
                       'comparator': 'lte', 'threshold': points[0]}
        sample_dist = model.run_distribution(self.root, sample_body, quantiles=points)
        self.assertEqual(sample_dist['quantiles'],
                         {f'p{points[0]}': points[1], f'p{points[1]}': top + top, f'p{top}': top + top})
        self.assertEqual((sample_dist['accepted_percentile'], sample_dist['accepted_value'], sample_dist['outliers']),
                         (top, top + top, len(sample_values) - 1))
        found = model.measure(ROOT)
        dists = found['validation']['distributions']
        self.assertIn('VAL-deploy-1s', dists)
        self.assertIn('VAL-gate-60s', dists)
        quantiles = [f'p{point}' for point in model.report_quantiles(ROOT)]
        for ident in ('VAL-deploy-1s', 'VAL-gate-60s'):
            dist = dists[ident]
            self.assertEqual(list(dist['quantiles']), quantiles)
            self.assertEqual(dist['accepted_percentile'], max(model.report_quantiles(ROOT)))
            self.assertEqual(dist['accepted_value'], dist['quantiles'][quantiles[-1]])
            self.assertGreaterEqual(dist['outliers'], 0)
            self.assertLessEqual(dist['outliers'], dist['runs'])
        text = model.summary(found)
        self.assertIn('validation: run-durations (report only; accepted at p100, D-337):', text)
        self.assertIn('VAL-deploy-1s', text)
        self.assertIn('VAL-gate-60s', text)

    def test_d351_decides_operational_scoreboard_and_prop_is_decided(self):
        # C1 / M3 / D-351: D-351 is recorded with owner authority and decides PROP-operational-scoreboard.
        found = model.objects(ROOT)
        decision = found['D-351']
        self.assertEqual((decision['state'], decision['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(decision))
        prop = found['PROP-operational-scoreboard']
        self.assertEqual((prop['state'], prop['body'].get('decided_by')), ('decided', 'D-351'))
        self.assertIn({'type': 'decided-by', 'target': 'D-351'}, prop['links'])

    def test_verify_alone_flakes_count_as_verification_operational_weakness_until_fixed_or_quarantined(self):
        """D-355, D-351: a VERIFY-ALONE flake keeps verification below F and open on the operational scoreboard until
        the test is fixed (fixed record >= flake time or subsequent Stabilizes: commit) or placed in quarantine."""
        import runs
        import subprocess
        import trust_metrics
        import verify_commit
        meta = model.metamodel(ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git_run(*args):
                return subprocess.run(['git', '-c', 'user.email=t@t', '-c', 'user.name=t', *args], cwd=root,
                                      check=True, capture_output=True, text=True).stdout.strip()

            git_run('init', '-q', '-b', 'main')
            write(root, 'scripts/tests/alpha.test.sh', '# Verifies: REQ-1\necho ok\n')
            write(root, 'scripts/tests/beta.test.sh', '# Verifies: REQ-1\necho ok\n')
            git_run('add', '.')
            git_run('commit', '-q', '-m', 'add alpha and beta tests')
            flake_sha = git_run('rev-parse', 'HEAD')

            def evaluate():
                found = {
                    'REQ-1': {'id': 'REQ-1', 'type': 'REQ', 'state': 'approved', 'source': 'req', 'fingerprint': 'r',
                              'links': []},
                    'TEST:scripts/tests/alpha.test.sh': {
                        'id': 'TEST:scripts/tests/alpha.test.sh', 'type': 'TEST', 'state': 'active',
                        'source': 'scripts/tests/alpha.test.sh', 'fingerprint': 'a',
                        'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                    'TEST:scripts/tests/beta.test.sh': {
                        'id': 'TEST:scripts/tests/beta.test.sh', 'type': 'TEST', 'state': 'active',
                        'source': 'scripts/tests/beta.test.sh', 'fingerprint': 'b',
                        'links': [{'type': 'verifies', 'target': 'REQ-1'}]},
                    'VERD:scripts/tests/alpha.test.sh': {
                        'id': 'VERD:scripts/tests/alpha.test.sh', 'type': 'VERD', 'state': 'pass',
                        'source': 'verdicts', 'fingerprint': 'va',
                        'links': [{'type': 'evidences', 'target': 'TEST:scripts/tests/alpha.test.sh'}]},
                    'VERD:scripts/tests/beta.test.sh': {
                        'id': 'VERD:scripts/tests/beta.test.sh', 'type': 'VERD', 'state': 'pass',
                        'source': 'verdicts', 'fingerprint': 'vb',
                        'links': [{'type': 'evidences', 'target': 'TEST:scripts/tests/beta.test.sh'}]},
                }
                model.derive_flakes(found, root)
                into = model.incoming(found)
                rated = model.rate_system(meta, found, into, set(), 'verification')
                counted = model.verification_measure(found)
                errors, _ = model.check(meta, found)
                return found, rated, counted, errors

            # Clean baseline: 100% pass VERD and no flakes -> F, operationally ready, closed.
            _, clean, counted, errors = evaluate()
            self.assertEqual((clean['level'], clean['operational_ready'], clean['closed'], clean['weakness_ids']),
                             ('F', True, True, []))
            self.assertEqual((counted['flaky'], counted['quarantined'], errors), (0, 0, []))

            # Record a VERIFY-ALONE flake emitted by verify_commit.flake_entry -> operational weakness on verification.
            entry = verify_commit.flake_entry(flake_sha, flake_sha,
                                              {'flakes': ['scripts/tests/alpha.test.sh'], 'flake_rate': 1 / (1 + 1)})
            entry['at'] = '2026-11-22T10:00:00Z'
            runs.record_flakes(root, [entry], now=runs.stamp('2026-11-22T10:00:00Z'))
            found, flaky, counted, errors = evaluate()
            self.assertTrue(found['TEST:scripts/tests/alpha.test.sh']['body']['flaky'])
            self.assertEqual((flaky['catalog_level'], flaky['level'], flaky['operational_ready'], flaky['closed']),
                             ('F', 'L', False, False))
            self.assertEqual(flaky['weakness_ids'], ['TEST:scripts/tests/alpha.test.sh'])
            self.assertEqual((counted['flaky'], counted['flaky_tests'], errors),
                             (1, ['TEST:scripts/tests/alpha.test.sh'], []))
            # Same flakes.json wires trust_metrics indicator 3 directly.
            ladder, _ = trust_metrics.load_ladder(ROOT)
            write(root, 'config/validation/slo.json', {
                'at': '2026-11-22T10:00:00Z',
                'verdicts': [{'pr': 1, 'sha': flake_sha, 'at': '2026-11-22T10:00:00Z', 'passed': True}],
            })
            ind3 = trust_metrics.measure_first_pass_yield(root, ladder)
            self.assertTrue(ind3['flake_source_wired'])
            self.assertEqual((ind3['state'], ind3['flake_events']), ('not-met', 1))

            # Quarantining alpha transitions it to state: quarantined and lifts the unresolved flake weakness.
            runs.record_flakes(root, [], quarantined=['scripts/tests/alpha.test.sh'],
                               now=runs.stamp('2026-11-22T11:00:00Z'))
            found, quar, counted, errors = evaluate()
            self.assertEqual(found['TEST:scripts/tests/alpha.test.sh']['state'], 'quarantined')
            self.assertEqual((quar['level'], quar['operational_ready'], quar['closed'], quar['weakness_ids']),
                             ('F', True, True, []))
            self.assertEqual((counted['flaky'], counted['quarantined'], errors), (0, 1, []))

            # Leaving quarantine without a fix restores the weakness; a fixed record >= flake time clears it.
            runs.record_flakes(root, [], quarantined=[], fixed=[], now=runs.stamp('2026-11-22T11:30:00Z'))
            _, reopened, _, _ = evaluate()
            self.assertEqual(reopened['weakness_ids'], ['TEST:scripts/tests/alpha.test.sh'])
            runs.record_flakes(root, [], quarantined=[],
                               fixed=[{'test': 'scripts/tests/alpha.test.sh', 'at': '2026-11-22T12:00:00Z'}],
                               now=runs.stamp('2026-11-22T12:00:00Z'))
            _, fixed_state, _, _ = evaluate()
            self.assertEqual((fixed_state['level'], fixed_state['closed'], fixed_state['weakness_ids']),
                             ('F', True, []))

            # A newer flake after a prior fix re-opens the operational weakness; a Stabilizes: commit clears it.
            later = verify_commit.flake_entry(flake_sha, flake_sha,
                                              {'flakes': ['scripts/tests/alpha.test.sh'], 'flake_rate': 1 / (1 + 1)})
            later['at'] = '2026-11-22T13:00:00Z'
            runs.record_flakes(root, [later], now=runs.stamp('2026-11-22T13:00:00Z'))
            _, reflaked, _, _ = evaluate()
            self.assertEqual((reflaked['level'], reflaked['closed'], reflaked['weakness_ids']),
                             ('L', False, ['TEST:scripts/tests/alpha.test.sh']))
            write(root, 'scripts/tests/alpha.test.sh', '# Verifies: REQ-1\n# stabilized\necho ok\n')
            git_run('add', '.')
            git_run('commit', '-q', '-m', 'stabilize alpha\n\nStabilizes: scripts/tests/alpha.test.sh')
            _, stabilized, _, _ = evaluate()
            self.assertEqual((stabilized['level'], stabilized['closed'], stabilized['weakness_ids']),
                             ('F', True, []))

    def test_d355_is_accepted_with_owner_authority_in_live_repository(self):
        found = model.objects(ROOT, (model.read_decisions, model.read_tests))
        decision = found['D-355']
        self.assertEqual((decision['state'], decision['authority']), ('accepted', 'owner'))
        self.assertTrue(model.independently_approved(decision))
        self.assertEqual((decision.get('proof') or {}).get('outcome'), 'proven')
        self.assertTrue(decision.get('proof_cases'))


if __name__ == '__main__':
    unittest.main()
