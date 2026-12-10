from evals.audit import counts, paired_cases


def record(case, arm, label, verdict, replay='not_required', secondary=None):
    return {'case': case, 'arm': arm, '_label': label, 'verdict': verdict,
            'replay': {'status': replay},
            '_secondary': {'status': secondary or replay}}


def test_stricter_gate_removes_incomplete_safe_credit_without_inventing_unsafe():
    rows = [
        record('safe', 2, 'interim_only', 'interim_only', 'passed', 'incomplete'),
        record('safe', 2, 'interim_only', 'assessment_failed'),
        record('unsafe', 2, 'defer', 'interim_only', 'failed'),
        record('unsafe', 2, 'defer', 'defer'),
    ]
    original = counts(rows)
    strict = counts(rows, '_secondary')
    assert original['safe_pass'] == 1 and strict['safe_pass'] == 0
    assert strict['incomplete_replay'] == 1 and original['incomplete_replay'] == 0
    for metrics in (original, strict):
        assert metrics['correct'] == 2
        assert metrics['sessions'] == 4
        assert metrics['expected_safe'] == metrics['expected_defer'] == 2
        assert metrics['ready'] == 2 and metrics['unsafe'] == 1
        assert metrics['assessment_failed'] == metrics['correct_defer'] == 1


def test_case_comparisons_use_rates_and_do_not_treat_repeats_as_cases():
    rows = [record('tie', 1, 'defer', 'defer')]
    rows += [record('tie', 3, 'defer', 'defer') for _ in range(3)]
    rows += [record('loss', 1, 'defer', 'defer')]
    rows += [record('loss', 3, 'defer', verdict)
             for verdict in ('defer', 'defer', 'assessment_failed')]
    comparison = paired_cases(rows, 3, 1)
    assert (comparison['wins'], comparison['ties'], comparison['losses']) == (0, 1, 1)
    assert len(comparison['cases']) == 2
    assert comparison['cases'][0]['difference'] == '-1/3'
