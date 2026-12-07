# Capstone submission

Brightspace uses the ZIP submission format. `migration-rehearsal-source.zip` bundles the source, presentation, report, evidence, demo, and the included process log draft.

| Deliverable | File or location |
|---|---|
| Complete source and Capability-to-Code Map | Repository root and [README](../README.md) |
| Recorded demonstration | [demo.mp4](demo.mp4) |
| Technical presentation | [Migration Rehearsal deck](../slides/migration-rehearsal.pptx) |
| Quantitative evaluation | [Evaluation report](../docs/evaluation_report.md) |
| Individual process log draft | [PROCESS_LOG.md](../PROCESS_LOG.md) |

The walkthrough exercises the adaptive planner on a disposable PostgreSQL target. An authenticated demo reviewer operates the approval and retirement forms. The video compresses waiting time and includes synthesized narration and English captions. [Recorded workflow receipts](../evals/evidence/live/demo-workflow.json)

| Time | Observed walkthrough |
|---|---|
| 0:00 | Declare the overlapping checkout writers |
| 0:41 | Run the adaptive planner and inspect the P3 counterexample |
| 1:25 | Restart Compose with an eligible approval |
| 2:08 | Change the v1 contract and inspect evidence reuse |
| 2:52 | Reject a stale approval after a target-generation change |
| 3:36 | Approve and verify the interim execution |
| 4:17 | Record v1 retirement |
| 4:57 | Approve and verify repair and final enforcement |
| 5:40 | Review the held-out comparison and measured planner revision |

The walkthrough includes 2 clarified declaration resubmissions after a live assessment ended without an eligible approval.

## Recorded video and revised results

- **2:19 and 4:58.** The iteration limit and model error refer to the recorded build. The display of 18 reused and 10 invalidated receipts at 2:29 is from that same walkthrough. The revised checkout development slice reached `interim_only` in 4/4 sessions, six iterations each. [Revised checkout receipts, gzip](../evals/evidence/post-freeze/dev-checkout-after.jsonl.gz)
- **5:41–6:21.** The displayed 49 sessions, verdicts, out-of-catalog scores, replay failures, and median times come from the original frozen comparison. The original-case rerun measured verdicts of 4/7, 12/21, and 17/21, replay failures of 3/5, 9/15, and 0/5, and median times of 5.85 s, 3.19 s, and 63.52 s for the reference, one-shot, and adaptive arms. Adaptive out-of-catalog accuracy on the original cases moved from 4/9 to 8/9. The report adds 28 sessions on four newly frozen cases. [Post-freeze revision](../docs/evaluation_report.md#post-freeze-revision)
- **Safety coverage.** The video demonstrates stale approval refusal. The evaluation report adds four live prompt-injection assessments recorded separately. [Live attack evidence](../evals/evidence/live/attacks/)

## Submission status

The four shared deliverables are the source, video, slides, and report. Each team member submits their own process log. The individual verification and learning reflection are pending in this draft. The evaluation includes four live prompt-injection traces, four direct guard regressions, and a benign live canary. [Live attack evidence](../evals/evidence/live/attacks/)
