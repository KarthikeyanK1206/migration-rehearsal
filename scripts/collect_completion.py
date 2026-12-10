"""Collect redacted current-demo receipts and reconcile the approved completion spend."""
import json
from decimal import Decimal
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.config import Settings
from app.db import Database
from app.guards import Ledger
from app.store import Store
from app.identity import utcnow
out=ROOT/'evals/evidence/completion'
settings=Settings(); store=Store(Database(settings))
workflow=json.loads((out/'current-demo.json').read_text())
runs=[]
for index,url in enumerate(dict.fromkeys([workflow['run'],workflow['final_run']]),1):
    snapshot=store.run_snapshot(url.rsplit('/',1)[-1])
    (out/f'demo-run-{index}.json').write_text(json.dumps(store.redact(snapshot),indent=2,default=str)+'\n')
    runs.append({'id':snapshot['id'],'state':snapshot['state'],'verdict':snapshot['verdict']})
with store.connect() as conn:
    target=store.target(conn,'target_app')
    retirements=store.attestations(conn,'target_app')
with store.db.connect('mr_reader','target_app') as conn:
    checked=conn.execute('SELECT count(*) AS rows, count(*) FILTER(WHERE normalized_reference IS NULL) AS nulls, count(*) FILTER(WHERE normalized_reference IS DISTINCT FROM lower(btrim(reference))) AS drift FROM public.orders').fetchone()
assert checked=={'rows':settings.fixture_rows,'nulls':0,'drift':0},checked
assert target['prefix'][-1]=='P5' and target['state']=='ready'
assert all(r['state']=='done' for r in runs)
ledger=Ledger(settings.ledger_path,settings.dollar_cap).audit()
accounts={}
for r in ledger.values(): accounts[r['account']]=accounts.get(r['account'],Decimal(0))+r['amount']
start=Decimal(json.loads((out/'authorization.json').read_text())['starting_ledger_commitment_usd'])
end=sum(r['amount'] for r in ledger.values())
assert end-start <= Decimal('2')
assert all(r['outcome']!='outstanding' and not r['breach'] for r in ledger.values())
receipt={'verified_at':utcnow().isoformat(),'runs':runs,'target':target,'retirements':retirements,
         'target_verification':checked,'workflow':workflow,'ledger_start_usd':str(start),'ledger_end_usd':str(end),
         'incremental_spend_usd':str(end-start),'accounts':{k:str(v) for k,v in accounts.items()},
         'outstanding_reservations':0,'bound_breaches':0,'effective_cap_usd':str(settings.dollar_cap)}
(out/'completion-receipt.json').write_text(json.dumps(store.redact(receipt),indent=2,default=str)+'\n')
print(json.dumps({'target_verification':checked,'incremental_spend_usd':str(end-start),'completed_runs':runs}))
