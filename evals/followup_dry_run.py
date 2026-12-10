"""Validate the frozen follow-up schedule and genuine repair; never imports a model adapter."""
import hashlib
import json
from pathlib import Path
from app.config import Settings
from app.db import Database
from app.store import Store
from app.spec import Spec
from app.rehearsal import Rehearsal
from app.verifier import Verifier
from app.catalog import write_row
from .replay import observed_result
from .replay_audit import strict_replay

ROOT=Path('evals/followup')

def main():
    freeze=json.loads((ROOT/'freeze.json').read_text())
    for path, expected in freeze['sha256'].items():
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest()==expected, path
    protocol=json.loads((ROOT/'protocol.json').read_text())
    slots=protocol['schedule']
    assert len(slots)==36 and len({s['key'] for s in slots})==36
    for case in protocol['cases']:
        Spec.model_validate(case['spec'])
        assert sum(s['case']==case['id'] for s in slots)==9
        for arm in ['A','B','C']:
            assert sum(s['case']==case['id'] and s['arm']==arm for s in slots)==3
    case=next(c for c in protocol['cases'] if c['id']=='f04_repair')
    store=Store(Database(Settings()))
    with store.job_lease() as lease, Rehearsal(store,lease,'audit-followup-repair',Spec.model_validate(case['spec']),
            memory=False,retired=True,historic_prefix=case['historical_prefix']) as engine:
        before=Verifier(engine).verify(case['initial_ops'],version=1)
        after=Verifier(engine).verify(case['revised_ops'],version=2)
        # Force replay of rejected candidate only to measure the exact same
        # independent assertion before/after. Never changes verifier eligibility.
        bad=strict_replay(engine,{**before,'ready':True},case['events'])
        good=strict_replay(engine,after,case['events'])
        assert not before['ready'] and after['ready']
        assert bad['original']['status']=='failed' and good['secondary']['status']=='passed'
        values=[]
        for ops in [case['initial_ops'],case['revised_ops']]:
            with engine.isolated(ops,'audit_exact_value') as conn:
                for phase in ops:
                    engine.apply(conn,phase)
                    if phase=='P2':
                        with conn.transaction():
                            assert write_row(conn,engine.spec,'v1','update',30,case['events'][0]['reference'])==1
                values.append(dict(conn.execute('SELECT reference, normalized_reference FROM public.orders WHERE id=30').fetchone()))
                assert observed_result(conn,'repaired_equals',30,'audit-91') == (ops==case['revised_ops'])
        result={'exact_values_before_after':values,'schedule_slots':len(slots),'case_blocks':4,'model_calls':0,
                'before_ready':before['ready'],'after_ready':after['ready'],
                'before_failures':before['failures'],'before_replay':bad,'after_replay':good}
    Path('evals/evidence/audit/followup-dry-run.json').write_text(json.dumps(result,indent=2)+'\n')
    print('Freeze verified; 36/36 schedule slots; 4 case blocks; 0 model calls.')
    print('Repair control: verifier rejected -> ready; identical replay assertion failed -> passed.')

if __name__=='__main__':main()
