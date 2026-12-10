"""Regenerate the completion report and paired case comparisons from recorded sessions."""
import json
from fractions import Fraction
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evals.followup_report import main, OUT

main()
manifest = json.loads((OUT/'study-manifest.json').read_text())
rows = [json.loads(line) for line in (OUT/'study.jsonl').read_text().splitlines()]
assert {r['key'] for r in rows} == {r['key'] for r in manifest['schedule']}
pairs = {}
lines = ['','## Paired case comparisons','',
         'Each case receives equal weight. Repeats within a case are correlated. Differences are descriptive, not significance estimates.','']
for left,right in [('B','A'),('C','B')]:
    differences = []
    for case, definition in manifest['definitions'].items():
        rates = {}
        for arm in (left,right):
            selected = [r for r in rows if r['case']==case and r['arm']==arm]
            assert len(selected)==3
            rates[arm] = Fraction(sum(r['verdict']==definition['expected'] for r in selected),3)
        differences.append({'case':case,'difference':str(rates[left]-rates[right])})
    mean = sum(Fraction(d['difference']) for d in differences)/len(differences)
    pairs[f'{left}-{right}'] = {'case_differences':differences,'mean_difference':str(mean)}
    lines.append(f'- {left} minus {right}: mean exact-correct difference **{float(mean)*100:.2f} percentage points** across four cases.')
lines += ['', 'Development pilot 1 exposed an impossible-citation recovery path after a structurally invalid proposal. Its three outcomes and source manifest remain preserved. A regression-tested fix preceded pilot 2 and the scored freeze. Pilot 2 returned all three expected verdicts. No scored outcomes informed that fix.', '',
          'Source artifacts: [first pilot](pilot.jsonl), [revised pilot](pilot2.jsonl), [revised pilot manifest](pilot2-manifest.json), [authorization and price check](authorization.json).']
(OUT/'paired-comparisons.json').write_text(json.dumps(pairs,indent=2)+'\n')
with (OUT/'report.md').open('a') as f: f.write('\n'.join(lines)+'\n')
print('\n'.join(lines))

usage_lines = ['', '## Token usage and latency', '', '| Arm | Mean input tokens | Mean output tokens | Provider calls | Median seconds |', '|---|---:|---:|---:|---:|']
for arm in 'ABC':
    selected=[r for r in rows if r['arm']==arm]
    usage_lines.append(f'| {arm} | {sum(r["metrics"]["usage"]["input"] for r in selected)/len(selected):.1f} | {sum(r["metrics"]["usage"]["output"] for r in selected)/len(selected):.1f} | {sum(len(r["metrics"]["attempts"]) for r in selected)} | {sorted(r["seconds"] for r in selected)[5:7][0]/2+sorted(r["seconds"] for r in selected)[5:7][1]/2:.2f} |')
usage_lines += ['', 'Development pilot 2 also contains a measured operation-sequence correction: `d02_legacy_drift` first proposed only P2c/P3/P4/P5, received `invalid_plan`, and then submitted P1/P2/P2b/P2c/P3/P4/P5. It reached `finalize_ready` and passed replay. This development trace is distinct from the scored study, which recorded zero changed operation sequences.']
with (OUT/'report.md').open('a') as f: f.write('\n'.join(usage_lines)+'\n')
