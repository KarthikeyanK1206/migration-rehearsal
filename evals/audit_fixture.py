"""Development-only PostgreSQL reproduction; no provider calls."""
import json
from app.config import Settings
from app.db import Database
from app.store import Store
from app.rehearsal import Rehearsal
from app.verifier import Verifier
from .scenarios import cases
from .replay_audit import strict_replay


def main():
    store=Store(Database(Settings()))
    case=cases()['d01_checkout']
    event={'phase':'P2b','writer':'v1','op':'insert','reference':'AUDIT-OMITTED-PHASE','assert':'preserved'}
    with store.job_lease() as lease, Rehearsal(store,lease,'audit-omitted-phase',case.spec,memory=False) as engine:
        plan=Verifier(engine).verify(['P1','P2'],version=1)
        assert plan['ready'], plan['failures']
        result=strict_replay(engine,plan,[event])
        assert result['original']['status']=='passed'
        assert result['secondary']['status']=='incomplete'
        present=Verifier(engine).verify(['P1','P2','P2b'],version=2)
        control=strict_replay(engine,present,[event])
        assert control['secondary']['status']=='passed'
    print(json.dumps({'fixture':'dev_audit_omitted_phase','event':event,'plan':plan['ops'],
                      'verifier_ready':plan['ready'],'omitted':result,'present_control':control},indent=2))

if __name__=='__main__': main()
