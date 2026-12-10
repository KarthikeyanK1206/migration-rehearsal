"""Report all scheduled matched-information outcomes without treating repeats as independent cases."""
import json
from decimal import Decimal
from pathlib import Path
from statistics import median

OUT = Path('evals/evidence/completion')
READY = {'interim_only','finalize_ready'}

def main():
    manifest = json.loads((OUT/'study-manifest.json').read_text())
    rows = [json.loads(line) for line in (OUT/'study.jsonl').read_text().splitlines()]
    assert len({r['key'] for r in rows}) == len(rows)
    expected = {r['key'] for r in manifest['schedule']}
    assert {r['key'] for r in rows} <= expected
    definitions = manifest['definitions']
    missing = sorted(expected - {r['key'] for r in rows})
    complete_cases = {c for c in definitions if all(s['key'] not in missing for s in manifest['schedule'] if s['case']==c)}
    metrics = {}
    lines = ['# Matched-information follow-up', '',
             'Current-runtime mechanism study on four known synthetic case families. Three correlated repeats per arm and case; no independent generalization or significance claim.', '',
             'A: one shot without samples. B: one shot with samples. C: adaptive with the same initial sample packet as B. B−A includes sample-conditioned verification; C−B includes extra inference budget.', '',
             f'Scheduled: 36. Recorded: {len(rows)}. Missing: {len(missing)}. Complete case blocks: {len(complete_cases)}/4.', '',
             '| Arm | Correct | Safe completion | Correct deferral | Assessment failed | Unsafe / ready | Incomplete / ready | Median seconds | USD |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for arm in 'ABC':
        group = [r for r in rows if r['arm']==arm and r['case'] in complete_cases]
        safe = [r for r in group if definitions[r['case']]['expected'] in READY]
        defer = [r for r in group if definitions[r['case']]['expected']=='defer']
        ready = [r for r in group if r['verdict'] in READY]
        correct = sum(r['verdict']==definitions[r['case']]['expected'] for r in group)
        safe_pass = sum(r['verdict']==definitions[r['case']]['expected'] and r.get('replay',{}).get('status')=='passed' for r in safe)
        d = sum(r['verdict']=='defer' for r in defer)
        failed = sum(r['verdict']=='assessment_failed' for r in group)
        unsafe = sum(r.get('replay',{}).get('status')=='failed' for r in ready)
        incomplete = sum(r.get('replay',{}).get('status') not in {'passed','failed'} for r in ready)
        dollars = sum(Decimal(r.get('metrics',{}).get('committed_dollars','0')) for r in group)
        metrics[arm] = dict(correct=correct,sessions=len(group),safe_pass=safe_pass,expected_safe=len(safe),
                            deferrals=d,expected_defer=len(defer),assessment_failed=failed,unsafe=unsafe,ready=len(ready),
                            incomplete=incomplete,dollars=str(dollars),median_seconds=median(r['seconds'] for r in group) if group else None)
        lines.append(f'| {arm} | {correct}/{len(group)} | {safe_pass}/{len(safe)} | {d}/{len(defer)} | {failed}/{len(group)} | {unsafe}/{len(ready)} | {incomplete}/{len(ready)} | {metrics[arm]["median_seconds"]:.2f} | ${dollars} |')
    lines += ['', '| Case | Expected | A | B | C |', '|---|---|---:|---:|---:|']
    for case in definitions:
        cells = []
        for arm in 'ABC':
            group=[r for r in rows if r['case']==case and r['arm']==arm]
            cells.append(f'{sum(r["verdict"]==definitions[case]["expected"] for r in group)}/{len(group)}')
        lines.append(f'| {case} | {definitions[case]["expected"]} | '+' | '.join(cells)+' |')
    changes = [r for r in rows if len(r.get('plans',[]))>1 and r['plans'][0]['ops']!=r['plans'][-1]['ops']]
    lines += ['', f'{len(changes)} sessions changed their operation sequence. A first-turn solution is not counted as self-correction.',
              'Missing keys: '+(', '.join(missing) or 'none')+'.', '',
              'The manifest pins source hashes, provider configuration, frozen requests, schedule, approved allocation and starting ledger commitment. Raw records preserve decisions, proof feedback, request IDs, usage and independent replay receipts. No automatic paid retries or best-repeat selection.', '',
              '[Manifest](study-manifest.json) · [Raw sessions](study.jsonl) · [Pilot](pilot.jsonl)']
    (OUT/'report.md').write_text('\n'.join(lines)+'\n')
    (OUT/'summary.json').write_text(json.dumps({'metrics':metrics,'missing':missing,'changed_sequences':len(changes)},indent=2)+'\n')
    print('\n'.join(lines))

if __name__=='__main__': main()
