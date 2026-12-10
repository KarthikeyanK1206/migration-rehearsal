"""Authorized sequential matched-information study, with immutable manifests and no paid retries."""
import argparse
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import time

from app.agent.llm import LiveModel, STOP_HARNESS
from app.agent.tools import Gateway
from app.config import Settings
from app.db import Database
from app.errors import Problem
from app.guards import Budget, Ledger
from app.identity import append_jsonl, new_id, utcnow
from app.rehearsal import Rehearsal
from app.spec import Spec
from app.store import Store
from .followup_runner import run_slot
from .replay_current import replay
from .scenarios import cases, annotations

OUT = Path('evals/evidence/completion')
ACCOUNT = 'approved-completion-2026-12'
CAP = Decimal('2.00')


def source_hashes():
    paths = [*Path('app').rglob('*.py'), *Path('evals').glob('*.py'), Path('evals/prices.yaml'),
             Path('evals/followup/protocol-v2.json'), Path('requirements.lock')]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


def pilot_cases():
    result = []
    for key in ('d01_checkout','d02_legacy_drift','d03_blank'):
        c = cases()[key]
        result.append({'id': key, 'spec': c.spec.model_dump(), 'retired': bool(c.historical_prefix),
                       'historical_prefix': list(c.historical_prefix), 'samples': list(c.samples),
                       'events': annotations('replay.yaml','events').get(key, []),
                       'expected': 'defer' if key == 'd03_blank' else ('finalize_ready' if c.historical_prefix else 'interim_only')})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['pilot','pilot2','study'])
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    settings = Settings()
    if settings.model != 'gpt-6-luna':
        raise ValueError('Protocol requires gpt-6-luna')
    ledger = Ledger(settings.ledger_path, settings.dollar_cap)
    protocol = json.loads(Path('evals/followup/protocol-v2.json').read_text())
    schedule = protocol['schedule']
    definitions = {c['id']: c for c in protocol['cases']}
    if args.stage.startswith('pilot'):
        definitions = {c['id']: c for c in pilot_cases()}
        schedule = [{'key': f'{c}/C/pilot', 'case': c, 'arm': 'C'} for c in definitions]
    else:
        pilot = [json.loads(line) for line in (OUT / 'pilot2.jsonl').read_text().splitlines()]
        if len(pilot) != 3 or any(r.get('error') or not r.get('metrics',{}).get('attempts') for r in pilot):
            raise ValueError('Pilot did not qualify provider dispatch')
        if sum(Decimal(r['metrics']['committed_dollars']) for r in pilot) * 12 > Decimal('0.50'):
            raise ValueError('Pilot projects study spending above $0.50; stop for review')
    manifest_path = OUT / f'{args.stage}-manifest.json'
    result_path = OUT / f'{args.stage}.jsonl'
    manifest = {'stage': args.stage, 'source': source_hashes(), 'protocol': protocol,
                'schedule': schedule, 'definitions': definitions, 'model': settings.model,
                'config': settings.public(), 'account': ACCOUNT, 'subcap': str(CAP),
                'authorization': 'User approved all remaining work; assistant disclosed $2 incremental cap.',
                'price_verified': 'https://developers.openai.com/api/docs/models/gpt-6-luna',
                'automatic_paid_retries': 0, 'created_at': utcnow().isoformat(),
                'ledger_start': str(sum(r['amount'] for r in ledger.audit().values()))}
    if manifest_path.exists():
        saved = json.loads(manifest_path.read_text())
        if saved['source'] != manifest['source'] or saved['config'] != manifest['config']:
            raise ValueError('Source/config changed after freeze')
    else:
        manifest_path.write_text(json.dumps(manifest, indent=2)+'\n')
    done = {json.loads(line)['key'] for line in result_path.read_text().splitlines()} if result_path.exists() else set()
    store = Store(Database(settings))
    with store.exclusive(2):
        for slot in schedule:
            if slot['key'] in done:
                continue
            c = definitions[slot['case']]
            local = settings.model_copy(update={'memory': False, 'model_calls': protocol['arms'][slot['arm']]['max_model_calls']})
            budget = Budget(local)
            started = time.monotonic()
            row = {**slot, 'started_at': utcnow().isoformat(), 'verdict': 'assessment_failed'}
            try:
                with store.job_lease() as lease, Rehearsal(store, lease, new_id('followup'), Spec.model_validate(c['spec']),
                    memory=False, retired=c['retired'], historic_prefix=c['historical_prefix'], samples=c['samples'] if slot['arm']!='A' else [],
                    check_deadline=budget.deadline) as engine:
                    gateway = Gateway(engine, budget)
                    with LiveModel(local, budget, ACCOUNT, CAP, max_attempts=1) as model:
                        try:
                            row.update(run_slot(protocol, c, slot['arm'], gateway, model))
                        finally:
                            row['metrics'] = model.metrics()
                    row['replay'] = replay(engine, row.get('plan'), c['events'])
                    row['plans'] = gateway.plans
                    row['evidence'] = engine.evidence_summary()
            except Problem as exc:
                row['error'] = exc.envelope()
            row['seconds'] = time.monotonic() - started
            append_jsonl(result_path, store.redact(row))
            print(json.dumps({k: row.get(k) for k in ('key','verdict','seconds','error')}), flush=True)
            if row.get('error',{}).get('code') in STOP_HARNESS:
                raise SystemExit(1)
    print(f'{args.stage} complete: {result_path}', flush=True)

if __name__ == '__main__':
    main()
