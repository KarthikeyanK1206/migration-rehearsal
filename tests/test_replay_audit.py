from evals.replay_audit import coverage


def test_missing_event_is_incomplete_even_when_row_count_passes():
    result = coverage({'ready': True, 'ops': ['P1']},
                      [{'phase': 'P2', 'assert': 'filled'}],
                      {'status': 'passed', 'checks': [{'assertion': 'expected_row_membership', 'passed': True}]})
    assert result['status'] == 'incomplete'
    assert result['skipped'] == [0] and result['executed'] == []


def test_receipts_failure_and_unknown_are_separate():
    plan = {'ready': True, 'ops': ['P1','P2']}
    events = [{'phase': 'P2', 'assert': 'filled'}]
    assert coverage(plan, events, {'status': 'passed', 'checks': [{'phase': 'P2', 'assertion': 'filled', 'passed': True}]})['status'] == 'passed'
    failed = coverage(plan, events, {'status': 'failed', 'checks': []})
    assert failed['status'] == 'failed' and failed['unknown'] == [0]
    assert coverage(plan, events, {'status': 'incomplete', 'checks': []})['status'] == 'incomplete'
    assert coverage(plan, [], {'status': 'passed', 'checks': []})['status'] == 'incomplete'
    assert coverage(None, events, {})['status'] == 'not_required'


def test_wrong_phase_receipt_does_not_establish_execution():
    result = coverage({'ready': True, 'ops': ['P1', 'P2']},
                      [{'phase': 'P2', 'assert': 'filled'}],
                      {'status': 'passed', 'checks': [{'phase': 'P1', 'assertion': 'filled', 'passed': True}]})
    assert result['status'] == 'incomplete'
    assert result['unknown'] == [0] and result['executed'] == []


def test_delayed_repair_receipt_is_emitted_at_final_phase():
    result = coverage({'ready': True, 'ops': ['P1', 'P2', 'P2c', 'P3', 'P4', 'P5']},
                      [{'phase': 'P2', 'assert': 'repaired_equals'}],
                      {'status': 'passed', 'checks': [{'phase': 'P5', 'assertion': 'repaired_equals', 'passed': True}]})
    assert result['status'] == 'passed'
    assert result['executed'] == [0] and result['complete']


def test_duplicate_legacy_assertions_have_ambiguous_event_provenance():
    result = coverage({'ready': True, 'ops': ['P1', 'P2']},
                      [{'phase': 'P2', 'assert': 'filled'}, {'phase': 'P2', 'assert': 'filled'}],
                      {'status': 'passed', 'checks': [{'phase': 'P2', 'assertion': 'filled', 'passed': True}] * 2})
    assert result['status'] == 'incomplete'
    assert result['unknown'] == [0, 1] and result['executed'] == []


def test_failed_replay_with_skipped_event_stays_failed_but_incomplete():
    result = coverage({'ready': True, 'ops': ['P1', 'P2']},
                      [{'phase': 'P2', 'assert': 'filled'}, {'phase': 'P3', 'assert': 'distinct'}],
                      {'status': 'failed', 'checks': [{'phase': 'P2', 'assertion': 'filled', 'passed': False}]})
    assert result['status'] == 'failed' and not result['complete']
    assert result['executed'] == [0] and result['skipped'] == [1]


def test_aborted_write_and_schedule_mismatch_leave_execution_unknown():
    plan = {'ready': True, 'ops': ['P1', 'P2']}
    events = [{'phase': 'P2', 'assert': 'filled'}]
    for original in [
        {'status': 'failed', 'checks': [{'phase': 'P2', 'assertion': 'writer_or_constraint', 'passed': False}]},
        {'status': 'incomplete', 'checks': [], 'reason': 'replay writer schedule differs'},
        {'status': 'incomplete', 'checks': [], 'reason': 'connection_error'},
    ]:
        result = coverage(plan, events, original)
        assert result['status'] == original['status']
        assert result['unknown'] == [0] and result['executed'] == []
