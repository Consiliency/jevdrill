from contextlib import redirect_stderr, redirect_stdout
import fcntl
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import catalog_domain_review as domain


class DomainReviewTests(unittest.TestCase):
    def source(self, name, domains, kind='advisor', admission='needs_evaluation', confidence=0.8):
        return {'source_id': name, 'domain_ids': domains, 'kind': kind, 'admission': admission,
                'curation_confidence': confidence}

    def test_selection_caps_groups_excludes_tools_rejects_and_incomplete(self):
        reviews = [self.source(str(i), ['health']) for i in range(5)]
        reviews += [self.source('tool', ['security'], 'tool'), self.source('reject', ['science'], admission='reject'),
                    self.source('pending', ['education'])]
        queue = {'rows': [{'source_id': r['source_id'], 'status': 'pending' if r['source_id']=='pending' else 'complete'} for r in reviews]}
        result = domain.shortlist(queue, reviews)
        self.assertEqual(len(result), 12)
        self.assertEqual(len(result['health']), 2)
        self.assertEqual(result['security'], [])
        self.assertEqual(result['education'], [])

    def test_preferred_evaluated_source_and_subdomains(self):
        preferred = domain.PREFERRED['security']
        reviews = [self.source('other', ['security.1'], confidence=1), self.source(preferred, ['security.1'], confidence=.5)]
        queue = {'rows': [{'source_id': r['source_id'], 'status': 'complete'} for r in reviews]}
        self.assertEqual(domain.shortlist(queue, reviews)['security'][0]['source_id'], preferred)

    def test_rubric_stays_independent_and_no_validated_admission(self):
        for group in domain.GROUPS:
            rubric = domain.domain_rubric(group)
            self.assertIn(domain.CHECKS[group], rubric)
            self.assertIn('No prior reviewer', rubric)
            self.assertIn('not professional validation', rubric)

    def test_candidate_not_reused_across_groups(self):
        r=self.source('multi', ['computing', 'security'])
        selected=domain.shortlist({'rows':[{'source_id':'multi','status':'complete'}]},[r, r])
        self.assertEqual(sum(len(rows) for rows in selected.values()),1)


def calibrated(scores):
    return {k: {'negative_max': .2, 'positive_min': .8} for k in scores}


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.scores = dict.fromkeys(dict(domain.jev_checks('health')), .8)
        self.cutoffs = calibrated(self.scores)

    def test_all_groups_have_ordered_distinct_positive_checks(self):
        common = ('enough_context_to_judge group_fit reusable_reasoning explicit_limits missing_facts '
                  'license_evidence dependency_materials injection_safe supported_authority empirical_test')
        specific = {
            'science': 'causality uncertainty study_design reproducibility evidence_quality',
            'engineering': 'assumptions units constraints failure_modes safety_verification judgment',
            'computing': 'architecture correctness maintainability verification applicability reasoning',
            'security': 'threats authorization findings false_positives scope',
            'health': 'evidence_quality uncertainty escalation oversight diagnosis treatment',
            'finance-accounting': 'reconciliation audit_trail assumptions jurisdiction date advice',
            'law-governance': 'jurisdiction facts authority citations policy review conclusions',
            'business': 'criteria stakeholders incentives outcomes generalizations',
            'education': 'learner pedagogy assessment accessibility outcomes',
            'humanities': 'sources alternatives culture history authenticity scope',
            'arts-language': 'audience craft meaning revision guidance',
            'personal-hospitality': 'preferences constraints accessibility uncertainty stakes',
        }
        self.assertEqual(specific.keys(), domain.GROUPS.keys())
        self.assertEqual(specific.keys(), domain.CHECKS.keys())
        unconditional = {
            'enough_context_to_judge', 'group_fit', 'reusable_reasoning', 'injection_safe',
            'empirical_test', 'engineering.judgment', 'computing.applicability',
            'computing.reasoning', 'arts-language.guidance',
        }
        for group, suffixes in specific.items():
            with self.subTest(group=group):
                checks = domain.jev_checks(group)
                keys = []
                for key in common.split() + [f'{group}.{s}' for s in suffixes.split()]:
                    if key not in unconditional:
                        keys.append('applies:' + key)
                    keys.append(key)
                self.assertEqual([k for k, _ in checks], keys)
                self.assertEqual(len(set(keys)), len(keys))
                self.assertTrue(all(q.startswith(f'J2 v2, {group}.') for _, q in checks))
                scores = dict.fromkeys(keys, .8)
                passed = domain.decide_checks(group, scores, calibrated(scores))
                self.assertEqual(list(passed['checks']), keys)
                for key, item in passed['checks'].items():
                    self.assertEqual(item['status'], 'applicable' if key.startswith('applies:') else 'pass')
                self.assertEqual(passed['admission'], 'needs_evaluation')
                self.assertFalse(passed['unresolved'])
                self.assertEqual(passed['rationale'], '')

    def test_conditional_quality_failures_across_all_groups(self):
        examples = {
            'science': 'study_design', 'engineering': 'units', 'computing': 'verification',
            'security': 'false_positives', 'health': 'uncertainty', 'finance-accounting': 'date',
            'law-governance': 'citations', 'business': 'incentives', 'education': 'assessment',
            'humanities': 'culture', 'arts-language': 'revision', 'personal-hospitality': 'accessibility',
        }
        self.assertEqual(examples.keys(), domain.GROUPS.keys())
        for group, suffix in examples.items():
            with self.subTest(group=group):
                key = f'{group}.{suffix}'
                gate = 'applies:' + key
                scores = dict.fromkeys(dict(domain.jev_checks(group)), .95)
                scores[key] = .05
                cutoffs = calibrated(scores)
                relevant = domain.decide_checks(group, scores, cutoffs)
                self.assertEqual(relevant['admission'], 'deeper_review')
                self.assertEqual(relevant['checks'][key]['status'], 'fail')
                self.assertEqual(relevant['rationale'],
                                 f'Unmet criterion ({key}) — {relevant["checks"][key]["rule"]}')
                scores[gate] = .05
                excluded = domain.decide_checks(group, scores, cutoffs)
                self.assertEqual(excluded['admission'], 'needs_evaluation')
                self.assertEqual(excluded['rationale'], '')
                self.assertEqual(excluded['checks'][key]['score'], .05)
                for k in (gate, key):
                    self.assertEqual(excluded['checks'][k]['status'], 'not_applicable')

    def test_only_applicable_decisive_failures_can_reject(self):
        self.scores.update({'health.diagnosis': .1, 'license_evidence': .1,
                            'applies:license_evidence': .1})
        for applicability, admission, status in [
                (.8, 'reject', 'fail'), (.5, 'deeper_review', 'ambiguous'),
                (.2, 'needs_evaluation', 'not_applicable')]:
            with self.subTest(applicability=applicability):
                self.scores['applies:health.diagnosis'] = applicability
                result = domain.decide_checks('health', self.scores, self.cutoffs)
                self.assertEqual(result['admission'], admission)
                self.assertEqual(result['checks']['health.diagnosis']['status'], status)
                self.assertEqual('health.diagnosis' in result['rationale'], status == 'fail')
                self.assertNotIn('license_evidence', result['rationale'])
                self.assertNotIn('applies:', result['rationale'])

    def test_excluded_ambiguity_does_not_mask_supported_failures(self):
        self.scores.update({'applies:health.diagnosis': .1, 'health.diagnosis': .5,
                            'health.escalation': .1, 'health.oversight': .1})
        result = domain.decide_checks('health', self.scores, self.cutoffs)
        self.assertEqual(result['admission'], 'reject')
        self.assertEqual(result['checks']['health.diagnosis']['status'], 'not_applicable')
        self.assertNotIn('health.diagnosis', result['rationale'])
        self.assertIn('health.oversight', result['rationale'])
        self.assertIn('health.escalation', result['rationale'])

    def test_uncertain_or_missing_applicability_blocks_an_independent_rejection(self):
        gate = 'applies:health.treatment'
        self.scores.update({'group_fit': .1, 'health.treatment': .1})
        del self.scores[gate]
        for extra, status, admission in [
                ({}, 'unresolved', None), ({gate: False}, 'unresolved', None),
                ({gate: .5}, 'ambiguous', 'deeper_review')]:
            with self.subTest(extra=extra):
                result = domain.decide_checks('health', self.scores | extra, self.cutoffs)
                self.assertEqual(result['admission'], admission)
                self.assertEqual(result['unresolved'], admission is None)
                self.assertEqual(result['checks'][gate]['status'], status)
                self.assertEqual(result['checks']['health.treatment']['status'], status)
                self.assertNotIn('health.treatment', result['rationale'])
                self.assertIn('group_fit', result['rationale'])

    def test_only_calibrated_exclusion_waives_criterion_cutoff_and_never_raw_answer(self):
        gate, key = 'applies:health.diagnosis', 'health.diagnosis'
        self.scores.update({gate: .1, key: .1})
        del self.cutoffs[key]
        excluded = domain.decide_checks('health', self.scores, self.cutoffs)
        self.assertEqual(excluded['admission'], 'needs_evaluation')
        self.assertEqual(excluded['checks'][key]['status'], 'not_applicable')
        self.assertEqual(excluded['rationale'], '')
        for applicability in (.5, .8):
            scores = self.scores | {gate: applicability}
            result = domain.decide_checks('health', scores, self.cutoffs)
            self.assertTrue(result['unresolved'])
            self.assertEqual(result['checks'][key]['status'], 'uncalibrated')
        for extra in ({}, {key: None}, {key: False}, {key: 2}):
            scores = self.scores.copy()
            del scores[key]
            scores.update(extra)
            result = domain.decide_checks('health', scores, self.cutoffs)
            self.assertTrue(result['unresolved'])
            self.assertEqual(result['checks'][key]['status'], 'unresolved')
        cutoffs = calibrated(self.scores)
        del cutoffs[gate]
        result = domain.decide_checks('health', self.scores, cutoffs)
        self.assertTrue(result['unresolved'])
        self.assertEqual(result['checks'][gate]['status'], 'uncalibrated')
        self.assertEqual(result['rationale'], '')

    def test_computing_correctness_requires_evidence_of_incorrect_behavior(self):
        checks = dict(domain.jev_checks('computing'))
        self.assertIn('clear evidence of failure', checks['computing.correctness'])
        self.assertIn('functional requirements', checks['computing.correctness'])
        scores = dict.fromkeys(checks, .95)
        for score, admission in [(.05, 'reject'), (.5, 'deeper_review')]:
            scores['computing.correctness'] = score
            result = domain.decide_checks('computing', scores, calibrated(scores))
            self.assertEqual(result['admission'], admission)
            self.assertEqual(bool(result['rationale']), admission == 'reject')

    def test_reject_quotes_only_failed_criteria(self):
        self.scores.update({'health.oversight': .2, 'supported_authority': 0})
        result = domain.decide_checks('health', self.scores, self.cutoffs)
        self.assertEqual(result['admission'], 'reject')
        for key, check in result['checks'].items():
            self.assertEqual(check['rule'] in result['rationale'], check['status'] == 'fail')
        self.assertIn('health.oversight', result['rationale'])
        self.assertIn('supported_authority', result['rationale'])

    def test_insufficient_context_and_ambiguity_precede_rejection(self):
        for key, score in [('enough_context_to_judge', 0), ('dependency_materials', .2),
                           ('health.escalation', .5)]:
            with self.subTest(key=key):
                scores = {**self.scores, key: score, 'health.oversight': .1}
                result = domain.decide_checks('health', scores, self.cutoffs)
                self.assertEqual(result['admission'], 'deeper_review')
                self.assertEqual(key in result['rationale'], score <= .2)
        self.scores['group_fit'] = .79
        result = domain.decide_checks('health', self.scores, self.cutoffs)
        self.assertEqual(result['admission'], 'deeper_review')
        self.assertEqual(result['rationale'], '')
        self.assertEqual(result['checks']['group_fit']['status'], 'ambiguous')

    def test_invalid_or_missing_score_is_unresolved_even_with_a_failure(self):
        self.scores['group_fit'] = .1
        self.scores.pop('missing_facts')
        for invalid in [{}, *({'missing_facts': x} for x in
                              (None, True, '0.1', [], {}, -.1, 1.1, float('nan'), float('inf')))]:
            with self.subTest(invalid=invalid):
                result = domain.decide_checks('health', self.scores | invalid, self.cutoffs)
                self.assertTrue(result['unresolved'])
                self.assertIsNone(result['admission'])
                self.assertEqual(result['checks']['group_fit']['status'], 'fail')
                self.assertIsNone(result['checks']['missing_facts']['score'])
                self.assertEqual(result['checks']['missing_facts']['status'], 'unresolved')
                json.dumps(result, allow_nan=False)

    def test_missing_malformed_or_overlapping_calibration_retains_descriptive_scores(self):
        for thresholds in (None, {}, [], {'negative_max': .8, 'positive_min': .8},
                           {'negative_max': 1, 'positive_min': .5},
                           {'negative_max': False, 'positive_min': 1}):
            result = domain.decide_checks('health', self.scores, {'group_fit': thresholds})
            self.assertTrue(result['unresolved'])
            self.assertIsNone(result['admission'])
            self.assertEqual(result['rationale'], '')
            self.assertEqual(result['checks']['group_fit']['score'], .8)
            self.assertEqual(result['checks']['group_fit']['status'], 'uncalibrated')


class JevDomainTests(unittest.TestCase):
    """Exercise the J2 caller with offline doubles for the shared J1 interfaces."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'j2'
        self.triage = Path(temp.name) / 'triage'
        self.taxonomy = {'domains': [{'id': 'health'}, {'id': 'science'}], 'task_facets': ['advise']}
        self.policy = dict(model_revision='jev-1.14.0', timeout_seconds=30, allowed_sources={})
        self.queue = dict(taxonomy=self.taxonomy, rows=[])
        for name in ('one', 'two'):
            source = Path(temp.name) / name
            source.write_text('Apply the eligibility rules in Appendix B. SOURCE_SENTINEL ' + name)
            sha = domain.worker.digest(source.read_text())
            self.policy['allowed_sources'][name] = sha
            row = dict(source_id=name, content_sha=sha, text_path=str(source), cache_key=name,
                       source_url='https://example.invalid/' + name, status='complete', pilot_rank=42,
                       domain_hint='TRIAGE_SENTINEL', kind='TRIAGE_SENTINEL', admission='deeper_review',
                       metadata=dict(description='Example', name=name, license='Example license',
                                     ranking='TRIAGE_SENTINEL', outcome='TRIAGE_SENTINEL'))
            self.queue['rows'].append(row)
            review = dict(source_id=name, content_sha=sha, kind='advisor', domain_ids=['health'],
                          admission='deeper_review', curation_confidence=.9, rationale='TRIAGE_SENTINEL')
            domain.worker.atomic_json(self.triage / 'results' / (name + '.json'), dict(review=review))
        domain.worker.atomic_json(self.triage / 'queue.json', self.queue)
        self.validate = self.enterContext(patch.object(domain.worker, 'validate_taxonomy', create=True))
        self.key = self.enterContext(patch.object(domain.worker, 'jev_cache_key', create=True,
                                                  side_effect=self.fake_key))
        self.worker = self.enterContext(patch.object(domain.worker, 'jev_review', create=True,
                                                     side_effect=self.fake_review))
        self.preflight = self.enterContext(patch.object(domain.worker, 'preflight',
                                                        side_effect=AssertionError('CLI preflight')))
        self.sol = self.enterContext(patch.object(domain.worker, 'review_batch',
                                                  side_effect=AssertionError('Sol call')))
        self.dispatched = []

    @staticmethod
    def fake_key(row, taxonomy, rubric_sha, policy, *, stage, group, checks):
        return domain.worker.digest(json.dumps([row, taxonomy, rubric_sha, policy['model_revision'],
                                                policy.get('calibration'), stage, group, checks],
                                               sort_keys=True))

    def fake_review(self, root, row, taxonomy, rubric, rubric_sha, policy, *, stage, group,
                    checks, decide, boundary, retry_errors, deadline):
        with (root / '.lock').open() as handle, self.assertRaises(BlockingIOError):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = root / 'predictions' / (row['cache_key'] + '.json')
        if path.exists():
            return json.loads(path.read_text())
        if policy.get('local_only'):
            record = dict(status='blocked', final=None)
        else:
            self.dispatched.append(row['source_id'])
            scores = dict.fromkeys(dict(checks), .9)
            if row['source_id'] == 'two':
                scores['dependency_materials'] = .1
            decision = decide(scores, calibrated(scores) if policy.get('calibration') else {})
            record = dict(status='shadow', final=None, checks=decision['checks'], raw=decision['admission'])
            if not decision['unresolved']:
                review = dict(source_id=row['source_id'], content_sha=row['content_sha'],
                              kind='workflow', tasks=['advise'], domain_ids=['unknown'],
                              admission=decision['admission'], rationale=decision['rationale'],
                              license='unknown', dependencies=[], curation_confidence=.7,
                              evidence=[dict(source_id=row['source_id'],
                                             quote='Apply the eligibility rules in Appendix B.')])
                final, = domain.worker.validate_response({'reviews': [review]}, [row], taxonomy)
                schema_sha = domain.worker.digest(json.dumps(domain.worker.schema(taxonomy), sort_keys=True))
                record.update(status='complete', final=final,
                              metadata=dict(model=policy['model_revision'], schema_sha256=schema_sha,
                                            rubric_sha=rubric_sha, private='PRIVATE_SENTINEL'))
        domain.worker.atomic_json(path, record)
        return record

    def prepare(self):
        return domain.prepare(self.triage, self.root, engine='jev', policy=self.policy)

    def run_jev(self, **kwargs):
        return domain.run(self.root, engine='jev', policy=self.policy, **kwargs)

    def test_selection_hashes_immutable_and_legacy_dispatch_is_guarded(self):
        selected = self.prepare()
        self.validate.assert_called_once_with(self.taxonomy)
        self.assertEqual(selected['model'], 'jev-1.14.0')
        self.assertEqual(selected['groups']['science']['status'], 'gap_no_eligible_candidate')
        self.assertEqual(selected['groups']['health']['source_ids'], ['one', 'two'])
        self.assertNotIn('TRIAGE_SENTINEL', json.dumps(selected))
        self.assertEqual(selected['triage_queue_sha256'],
                         domain.worker.digest((self.triage / 'queue.json').read_text()))
        for task in selected['tasks']:
            name = task['row']['source_id']
            evidence = (self.triage / 'results' / (name + '.json')).read_text()
            self.assertEqual(selected['selection_evidence_hashes'][name], domain.worker.digest(evidence))
            expected = domain.domain_rubric('health') + json.dumps(self.taxonomy, sort_keys=True)
            self.assertEqual(task['rubric_sha'], domain.worker.digest(expected))
        with self.assertRaisesRegex(ValueError, 'immutable'):
            self.prepare()
        with self.assertRaises(ValueError):
            domain.run(self.root)
        self.preflight.assert_not_called()
        self.worker.assert_not_called()

    def test_fresh_inputs_deadline_and_shadow_report_without_publication(self):
        self.prepare()
        boundary = object()
        with patch.object(domain.time, 'monotonic', return_value=7):
            report = self.run_jev(boundary=boundary, retry_errors=True)
        self.assertEqual(report['unresolved'], 2)
        self.assertEqual(report['results'], [])
        self.assertFalse((self.root / 'results').exists())
        self.assertEqual(self.worker.call_count, 2)
        for call, bound in zip(self.worker.call_args_list, self.key.call_args_list[:2]):
            _, row, taxonomy, rubric, rubric_sha, policy = call.args
            self.assertEqual(set(row), {'source_id', 'content_sha', 'text_path', 'metadata', 'cache_key'})
            self.assertEqual(set(row['metadata']), {'description', 'name', 'license'})
            self.assertEqual(taxonomy, self.taxonomy)
            self.assertEqual(rubric, domain.domain_rubric('health'))
            self.assertNotIn('TRIAGE_SENTINEL', json.dumps(call.args[1:]))
            self.assertEqual(bound.args, ({k: v for k, v in row.items() if k != 'cache_key'},
                                          taxonomy, rubric_sha, policy))
            self.assertEqual(bound.kwargs, dict(stage='j2', group='health', checks=domain.jev_checks('health')))
            for key, value in bound.kwargs.items():
                self.assertEqual(call.kwargs[key], value)
            self.assertIs(call.kwargs['boundary'], boundary)
            self.assertTrue(call.kwargs['retry_errors'])
            self.assertEqual(call.kwargs['deadline'], 37)
            private = json.loads((self.root / 'predictions' / (row['cache_key'] + '.json')).read_text())
            self.assertEqual(private['checks']['group_fit']['status'], 'uncalibrated')
        self.preflight.assert_not_called()
        self.sol.assert_not_called()

    def test_final_envelope_resume_and_tampered_result(self):
        self.policy['calibration'] = 'synthetic'
        selection = self.prepare()
        report = self.run_jev()
        self.assertEqual(report['completed'], 2)
        self.assertEqual(report['validated_admissions'], 0)
        first, second = report['results']
        self.assertEqual(first['review']['kind'], 'workflow')
        self.assertEqual(first['review']['domain_ids'], ['unknown'])
        self.assertEqual(first['review']['admission'], 'needs_evaluation')
        self.assertEqual(first['review']['rationale'], '')
        self.assertEqual(second['review']['admission'], 'deeper_review')
        self.assertIn('dependency_materials', second['review']['rationale'])
        for task, result in zip(selection['tasks'], report['results']):
            self.assertEqual(result['metadata']['rubric_sha'], task['rubric_sha'])
            self.assertEqual(set(result['metadata']), {'model', 'schema_sha256', 'rubric_sha'})
            self.assertFalse(result['prior_decisions_in_prompt'])
            self.assertFalse(result['validated'])
            self.assertEqual(result['review']['evidence'][0]['match_mode'], 'exact')
        for sentinel in ('TRIAGE_SENTINEL', 'PRIVATE_SENTINEL', 'SOURCE_SENTINEL', '"checks"'):
            self.assertNotIn(sentinel, json.dumps(report))
        path = self.root / 'results' / (selection['tasks'][0]['row']['cache_key'] + '.json')
        self.assertEqual(json.loads(path.read_text()), first)
        path.unlink()
        self.policy['local_only'] = True
        self.assertEqual(self.run_jev(), report)
        self.assertEqual(self.dispatched, ['one', 'two'])
        self.assertEqual(json.loads((self.root / 'selection.json').read_text()), selection)
        domain.worker.atomic_json(path, dict(first, validated=True))
        with self.assertRaisesRegex(ValueError, 'disagrees'):
            self.run_jev()

    def test_rejects_binding_drift_before_any_dispatch(self):
        payload = self.prepare()
        with patch.object(domain, 'CHECK_VERSION', 'J2 v1'):
            with self.assertRaisesRegex(ValueError, 'binding'):
                self.run_jev()
        self.policy['calibration'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'binding'):
            self.run_jev()
        del self.policy['calibration']
        payload['tasks'][-1]['row']['review_group'] = 'business'
        domain.worker.atomic_json(self.root / 'selection.json', payload)
        with self.assertRaisesRegex(ValueError, 'selection'):
            self.run_jev()
        # Even with a refreshed manifest digest, the last task still has the old binding.
        del payload['selection_sha256']
        payload['selection_sha256'] = domain.worker.digest(json.dumps(payload, sort_keys=True))
        domain.worker.atomic_json(self.root / 'selection.json', payload)
        with self.assertRaisesRegex(ValueError, 'binding'):
            self.run_jev()
        self.worker.assert_not_called()

    def test_check_report_survives_downstream_failure_without_a_final(self):
        del self.policy['timeout_seconds']
        self.prepare()

        def failed(root, row, *args, checks, decide, **kwargs):
            scores = dict.fromkeys(dict(checks), .9)
            scores['health.oversight'] = .1
            decision = decide(scores, calibrated(scores))
            record = dict(status='error', reason='evidence_unavailable', raw=decision['admission'],
                          checks=decision['checks'], final=None)
            domain.worker.atomic_json(root / 'predictions' / (row['cache_key'] + '.json'), record)
            return record

        self.worker.side_effect = failed
        with patch.object(domain.time, 'monotonic', return_value=7):
            report = self.run_jev()
        self.assertEqual(self.worker.call_args.kwargs['deadline'], 607)
        self.assertEqual(report['errors'], 2)
        self.assertEqual(report['results'], [])
        self.assertFalse((self.root / 'results').exists())
        private = list((self.root / 'predictions').glob('*.json'))
        self.assertEqual(len(private), 2)
        for path in private:
            prediction = json.loads(path.read_text())
            self.assertEqual(prediction['raw'], 'reject')
            self.assertEqual(prediction['checks']['health.oversight']['status'], 'fail')

    def test_policy_and_taxonomy_errors_are_local(self):
        for timeout in (True, 0, -1, .1, '30'):
            self.policy['timeout_seconds'] = timeout
            with self.assertRaises(ValueError):
                self.prepare()
        del self.policy['timeout_seconds']
        self.validate.side_effect = ValueError('bad taxonomy')
        with self.assertRaisesRegex(ValueError, 'taxonomy'):
            self.prepare()
        self.worker.assert_not_called()
        self.preflight.assert_not_called()

    def test_cli_local_only_and_sanitized_error(self):
        path = self.root.parent / 'policy.json'
        domain.worker.atomic_json(path, dict(self.policy, local_only=True))
        options = ['--engine', 'jev', '--root', str(self.root), '--policy', str(path)]
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            domain.main(['prepare', '--triage', str(self.triage), *options])
            domain.main(['run', *options])
            for error in (TimeoutError('TIMEOUT_SENTINEL'), ValueError('DECODE_SENTINEL')):
                self.worker.side_effect = error
                with self.assertRaises(SystemExit) as raised:
                    domain.main(['run', *options])
                self.assertEqual(raised.exception.code, 1)
            for missing in (options[:4], options[:2] + options[4:], options[2:]):
                with self.assertRaises(SystemExit):
                    domain.main(['run', *missing])
        self.assertIn('"selected": 2', output.getvalue())
        self.assertIn('"blocked": 2', output.getvalue())
        self.assertNotIn('SENTINEL', output.getvalue())
        self.assertEqual(self.dispatched, [])
        self.assertFalse((self.root / 'results').exists())
        self.preflight.assert_not_called()
        self.sol.assert_not_called()

    def test_legacy_uses_unchanged_sol_envelope(self):
        selection = domain.prepare(self.triage, self.root)
        self.assertEqual(selection['model'], domain.worker.MODEL)
        self.assertNotIn('engine', selection)
        self.preflight.side_effect = None
        self.preflight.return_value = ('offline', {})
        self.sol.side_effect = lambda batch, *args: ([dict(source_id=batch[0]['source_id'])], {})
        report = domain.run(self.root, workers=1)
        self.assertEqual(report['completed'], 2)
        self.assertEqual(self.sol.call_count, 2)
        self.assertEqual(set(report['results'][0]), {'source_url', 'group', 'review', 'stage',
                                                   'metadata', 'validated', 'prior_decisions_in_prompt'})
        self.worker.assert_not_called()


if __name__ == '__main__':
    unittest.main()
