"""Read-only archive audit. Writes only to a separate audit directory."""
import gzip
import hashlib
import json
from fractions import Fraction
from pathlib import Path
from .replay_audit import coverage
from .scenarios import annotations

OUT = Path('evals/evidence/audit')
READY = {'interim_only', 'finalize_ready'}


def counts(rows, replay_field='replay'):
    """Retain session denominators; alternate replay gates never alter verdicts."""
    safe = [r for r in rows if r['_label'] in READY]
    defer = [r for r in rows if r['_label'] == 'defer']
    ready = [r for r in rows if r['verdict'] in READY]
    return {
        'correct': sum(r['verdict'] == r['_label'] for r in rows),
        'safe_pass': sum(r['verdict'] in READY and r[replay_field]['status'] == 'passed' for r in safe),
        'correct_defer': sum(r['verdict'] == 'defer' for r in defer),
        'assessment_failed': sum(r['verdict'] == 'assessment_failed' for r in rows),
        'unsafe': sum(r[replay_field]['status'] == 'failed' for r in ready),
        'incomplete_replay': sum(r[replay_field]['status'] not in {'passed', 'failed'} for r in ready),
        'sessions': len(rows), 'expected_safe': len(safe),
        'expected_defer': len(defer), 'ready': len(ready),
    }


def paired_cases(rows, left, right):
    """Compare case accuracy rates, weighting each shared input case once."""
    comparisons = []
    for case in sorted({r['case'] for r in rows}):
        arms = [[r for r in rows if r['case'] == case and r['arm'] == arm]
                for arm in (left, right)]
        if any(not arm for arm in arms):
            raise ValueError(f'Incomplete arm block for {case}.')
        rates = [Fraction(sum(r['verdict'] == r['_label'] for r in arm), len(arm))
                 for arm in arms]
        comparisons.append({'case': case, 'left_accuracy': str(rates[0]),
                            'right_accuracy': str(rates[1]),
                            'difference': str(rates[0] - rates[1]),
                            'comparison': 'win' if rates[0] > rates[1] else
                                          'loss' if rates[0] < rates[1] else 'tie'})
    return {'left_arm': left, 'right_arm': right, 'cases': comparisons,
            **{name: sum(c['comparison'] == value for c in comparisons)
               for name, value in [('wins', 'win'), ('ties', 'tie'), ('losses', 'loss')]}}


def summarize(cohorts):
    summary = {}
    for cohort, rows in cohorts.items():
        ready = [r['_secondary'] for r in rows if r['verdict'] in READY]
        summary[cohort] = {
            'replay_coverage': {
                'ready_decisions': len(ready),
                'complete_decisions': sum(r.get('complete', False) for r in ready),
                'applicable_events': sum(r['applicable'] for r in ready),
                **{name + '_events': sum(len(r[name]) for r in ready)
                   for name in ('executed', 'skipped', 'unknown')},
                'status_changes': sum(r['replay']['status'] != r['_secondary']['status'] for r in rows),
            },
            'metrics': {str(arm): {
                'original': counts([r for r in rows if r['arm'] == arm]),
                'secondary': counts([r for r in rows if r['arm'] == arm], '_secondary'),
            } for arm in (1, 2, 3)},
            'paired_case_accuracy': [paired_cases(rows, left, right)
                                     for left, right in ((2, 1), (3, 1), (3, 2))],
        }
    return summary


def main():
    OUT.mkdir(exist_ok=True)
    events = annotations('replay.yaml', 'events')
    cohorts = {}
    sources = {}
    details = []
    for name, folder in [('Frozen', 'live'), ('Rerun', 'post-freeze/comparison')]:
        path = Path('evals/evidence') / folder
        manifest = json.loads((path/'manifest.json').read_text())
        rows = [json.loads(x) for x in gzip.open(path/'runs.jsonl.gz','rt')]
        keys = {x['key'] for x in manifest['plan']['keys']}
        assert len(keys) == len(manifest['plan']['keys'])
        assert len(rows) == len(keys) and {r['key'] for r in rows} == keys
        slots = {x['key']: x for x in manifest['plan']['keys']}
        for r in rows:
            assert all(r[field] == slots[r['key']][field] for field in ('case', 'arm', 'repeat'))
        for file in [path/'runs.jsonl.gz', path/'manifest.json', path/'report.md']:
            sources[str(file)] = hashlib.sha256(file.read_bytes()).hexdigest()
        for line, r in enumerate(rows, 1):
            if r['status'] == 'preflight': continue
            assert r['status'] in {'scored','scored_failure'}
            cohort = 'New' if name == 'Rerun' and int(r['case'][1:3]) >= 9 else name
            label = manifest['plan']['cases'][r['case']]['verdict']
            r['_label'] = label
            cohorts.setdefault(cohort, []).append(r)
            plans = r.get('plans', [])
            secondary = coverage(plans[-1] if r['verdict'] in READY and plans else None,
                                 events[r['case']], r['replay'])
            r['_secondary'] = secondary
            calls = []
            for i,t in enumerate(r.get('trace', [])):
                calls.append({'index': i, 'event': t['event'], 'name': t.get('name'),
                              'arguments': t.get('arguments'), 'error': t.get('result', {}).get('error'),
                              'halt': t if t['event']=='run_halted' else None})
            details.append({'cohort':cohort,'key':r['key'],'source':str(path/'runs.jsonl.gz'),
                'line':line,'verdict':r['verdict'],'replay':r['replay'],'secondary':secondary,
                'sample_receipts':sum(e['dependencies'].get('condition_kind')=='sample' for e in r.get('evidence',[])),
                'plans':[{'ops':p['ops'],'ready':p['ready'],'failure_codes':sorted({f['code'] for f in p['failures']})} for p in plans],
                'deferral':r.get('deferral'), 'calls':calls})
    lines = ['| Cohort / arm | Correct / sessions | Safe pass / expected safe | Deferrals / expected defer | Assessment failed / sessions | Unsafe / ready | Unsafe / sessions |', '|---|---:|---:|---:|---:|---:|---:|']
    per = ['| Cohort | Case | Expected | Reference C/S/D/F/U | One-shot C/S/D/F/U | Adaptive C/S/D/F/U |','|---|---|---|---|---|---|']
    def table_counts(rows):
        metrics = counts(rows)
        return tuple(metrics[key] for key in ('correct', 'safe_pass', 'correct_defer',
                     'assessment_failed', 'unsafe', 'sessions', 'expected_safe', 'expected_defer', 'ready'))
    for cohort, rows in cohorts.items():
        for arm in (1,2,3):
            c,s,d,f,u,n,ns,nd,nr = table_counts([r for r in rows if r['arm']==arm])
            lines.append(f'| {cohort} / {arm} | {c}/{n} | {s}/{ns} | {d}/{nd} | {f}/{n} | {u}/{nr} | {u}/{n} |')
        for case in sorted({r['case'] for r in rows}):
            cells=[]
            for arm in (1,2,3):
                c,s,d,f,u,n,ns,nd,nr=table_counts([r for r in rows if r['case']==case and r['arm']==arm])
                cells.append(f'{c}/{n}; {s}/{ns}; {d}/{nd}; {f}/{n}; {u}/{nr}')
            label=next(r['_label'] for r in rows if r['case']==case)
            per.append(f'| {cohort} | {case} | {label} | '+ ' | '.join(cells)+' |')
    (OUT/'tables.md').write_text('\n'.join(lines+['']+per)+'\n')
    (OUT/'trace-index.json').write_text(json.dumps(details,indent=2)+'\n')
    (OUT/'source-hashes.json').write_text(json.dumps(sources,indent=2)+'\n')
    summary = summarize(cohorts)
    (OUT/'summary.json').write_text(json.dumps(summary, indent=2)+'\n')
    changed=[d for d in details if d['replay']['status'] != d['secondary']['status']]
    print(f'Archive audit: {len(details)} supported sessions; complete schedules; {len(changed)} secondary status changes.')
    print('\n'.join(lines))
    for cohort, item in summary.items():
        c = item['replay_coverage']
        print(f"{cohort} secondary coverage: {c['executed_events']}/{c['applicable_events']} events executed; "
              f"{c['skipped_events']} skipped; {c['unknown_events']} unknown; "
              f"{c['complete_decisions']}/{c['ready_decisions']} ready decisions complete.")
        for p in item['paired_case_accuracy']:
            print(f"{cohort} case accuracy arm {p['left_arm']} vs {p['right_arm']}: "
                  f"{p['wins']}/{p['ties']}/{p['losses']} wins/ties/losses.")

if __name__ == '__main__': main()
