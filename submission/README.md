# Capstone submission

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

The four shared deliverables are the source, video, slides, and report. Each team member submits their own process log. The individual verification and learning reflection are pending in this draft. The evaluation includes four live prompt-injection traces, four direct guard regressions, and a benign live canary. [Live attack evidence](../evals/evidence/live/attacks/)
