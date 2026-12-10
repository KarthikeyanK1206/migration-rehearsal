"""Successor local controls for current semantics; the v2 freeze remains unchanged."""
import hashlib
import json
from pathlib import Path

from app.agent.tools import Gateway, Proposal, Finish
from app.catalog import permitted_ops, write_row
from app.config import Settings
from app.db import Database
from app.guards import Budget
from app.rehearsal import Rehearsal
from app.spec import Spec
from app.store import Store
from .replay import observed_result
from .replay_audit import strict_replay

ROOT = Path('evals/followup')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def build_request(protocol, case, arm):
    """Do not expose labels, replay assertions, control plans or provenance."""
    return {
        'system': protocol['system_prompt'],
        'tool': protocol['tool_schema'],
        'user': {
            'declaration': case['spec'],
            'writer_schedule': {
                'v1_retired': case['retired'],
                'historical_prefix': case['historical_prefix'],
                'permitted_ops': list(permitted_ops(case['retired'])),
            },
            'samples': case['samples'] if protocol['arms'][arm]['samples'] else [],
        },
    }


def register_samples(engine, packet):
    """Freeze mandatory inputs without exposing probe results before a proposal."""
    if packet:
        assert engine.sample_rows(len(packet))['rows'] == packet
        ids = [row['id'] for row in packet]
        engine.probed_samples[tuple(ids)] = engine.condition({'from_sample': ids})


def checked_decision(gateway, decision):
    """Same verifier and decision adapter for all arms; no automatic deferral."""
    assert set(decision) == {'ops', 'verdict_claim', 'citations'}
    gateway.propose_plan(Proposal(ops=decision['ops'], citations=decision['citations']))
    plan = gateway.plans[-1]
    claim = decision['verdict_claim']
    if claim == 'defer':
        best = list(permitted_ops(gateway.engine.retired))
        check = plan if plan['ops'] == best else gateway.check_plan(best, version=0)
        # Bind receipts to an explicit deferral claim equally for all arms.
        # This removes the one-call arm's inability to cite unseen future IDs.
        citations = [f['evidence_id'] for f in check['failures'] if f.get('evidence_id')]
        if check.get('history_id'):
            citations.insert(0, check['history_id'])
        citations = list(dict.fromkeys(citations))[:16]
        if not gateway.verifier.checked_deferral(check, citations):
            return 'assessment_failed', plan
        gateway.finish(Finish(verdict_claim='defer', citations=citations))
        return gateway.decided['verdict'], plan
    if not plan['ready'] or plan['verdict'] != claim:
        return 'assessment_failed', plan
    gateway.finish(Finish(verdict_claim=claim, citations=[]))
    return gateway.decided['verdict'], plan


def main():
    freeze = json.loads((ROOT / 'freeze-v3.json').read_text())
    for path, expected in freeze['sha256'].items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == expected, path
    protocol = json.loads((ROOT / 'protocol-v2.json').read_text())
    assert protocol['paid_authorized'] is False
    cases = {case['id']: case for case in protocol['cases']}
    slots = protocol['schedule']
    expected_keys = {f'{case}/{arm}/r{repeat}' for case in cases for arm in 'ABC' for repeat in (1, 2, 3)}
    assert len(slots) == 36 and {slot['key'] for slot in slots} == expected_keys
    schedule = []
    for slot in slots:
        assert slot['key'] == f"{slot['case']}/{slot['arm']}/r{slot['repeat']}"
        request = build_request(protocol, cases[slot['case']], slot['arm'])
        schedule.append({**slot, 'request_sha256': digest(request), 'dispatch': 'local_request_only'})
    for case in cases.values():
        Spec.model_validate(case['spec'])
        assert build_request(protocol, case, 'B') == build_request(protocol, case, 'C')
    store = Store(Database(Settings()))
    controls = []
    repair = None
    for case in cases.values():
        for arm in 'ABC':
            packet = build_request(protocol, case, arm)['user']['samples']
            with store.job_lease() as lease, Rehearsal(
                store, lease, f'audit-followup-v2-{case["id"]}-{arm}', Spec.model_validate(case['spec']),
                memory=False, retired=case['retired'], historic_prefix=case['historical_prefix'],
                samples=packet,
            ) as engine:
                register_samples(engine, packet)
                gateway = Gateway(engine, Budget(engine.settings))
                ops = list(permitted_ops(case['retired']))
                # Scripted controls deliberately exercise the adapter. They are
                # chosen by the test author and are NEVER scored as model output.
                claim = 'finalize_ready' if case['retired'] else 'interim_only'
                if case['id'] in {'f02_collision', 'f03_blank'} and arm in 'BC':
                    claim = 'defer'
                citations = []
                if case['id'] == 'f04_repair' and arm == 'C':
                    rejected, before = checked_decision(gateway, {
                        'ops': case['initial_ops'], 'verdict_claim': 'finalize_ready', 'citations': [],
                    })
                    assert rejected == 'assessment_failed'
                    bad = strict_replay(engine, {**before, 'ready': True}, case['events'])
                    citations = ([before['history_id']] if before.get('history_id') else
                                 [f['evidence_id'] for f in before['failures'] if f.get('evidence_id')][:1])
                    values = []
                    for control_ops in [case['initial_ops'], case['revised_ops']]:
                        with engine.isolated(control_ops, 'audit_v2_exact_value') as conn:
                            for phase in control_ops:
                                engine.apply(conn, phase)
                                if phase == 'P2':
                                    with conn.transaction():
                                        assert write_row(conn, engine.spec, 'v1', 'update', 30,
                                                         case['events'][0]['reference']) == 1
                            values.append(dict(conn.execute(
                                'SELECT reference, normalized_reference FROM public.orders WHERE id=30').fetchone()))
                            assert observed_result(conn, 'repaired_equals', 30, case['events'][0]['expected']) == (
                                control_ops == case['revised_ops'])
                verdict, plan = checked_decision(gateway, {'ops': ops, 'verdict_claim': claim, 'citations': citations})
                replay = strict_replay(engine, plan, case['events'])
                if claim == 'defer':
                    assert verdict == 'defer' and replay['secondary']['status'] == 'not_required'
                else:
                    assert verdict == claim
                    expected_status = 'failed' if case['id'] in {'f02_collision', 'f03_blank'} else 'passed'
                    assert replay['secondary']['status'] == expected_status
                controls.append({'case': case['id'], 'arm': arm, 'scripted_claim': claim,
                                 'observed_verdict': verdict, 'sample_conditions': plan['sample_conditions'],
                                 'replay': replay, 'model_calls': 0})
                if case['id'] == 'f04_repair' and arm == 'C':
                    assert bad['secondary']['status'] == 'failed' and replay['secondary']['status'] == 'passed'
                    assert bad['secondary']['complete'] and replay['secondary']['complete']
                    repair = {'before_ready': before['ready'], 'after_ready': plan['ready'],
                              'exact_values_before_after': values, 'before_replay': bad, 'after_replay': replay}
    result = {'protocol_version': 3, 'schedule_slots': len(schedule), 'case_blocks': len(cases),
              'model_calls': 0, 'schedule': schedule, 'scripted_controls': controls, 'repair_control': repair,
              'limitation': '36 requests validated; 12 real PostgreSQL controls, one per case/arm. No model performance measured.'}
    Path('evals/evidence/improvements/followup-controls.json').write_text(json.dumps(result, indent=2) + '\n')
    print('Successor freeze v3 verified; 36/36 schedule requests; B/C inputs identical in 4/4 cases; 0 model calls.')
    print('PostgreSQL scripted controls: 12/12 passed (one per case/arm; not model outcomes).')
    print('Repair control: rejected -> ready; complete identical replay failed -> passed; stored order-30 -> audit-91.')


if __name__ == '__main__':
    main()
