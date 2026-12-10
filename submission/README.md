# Capstone submission

Use **[migration-rehearsal-improved-source.zip](migration-rehearsal-improved-source.zip)** for the completed implementation, current evidence and updated shared deliverables. `SOURCE_MANIFEST.json` inside the archive records exact file hashes. The individual process log remains a draft, as requested, pending your separate personal reflection.

| Deliverable | File or location |
|---|---|
| Source and Capability-to-Code Map | [README](../README.md) and the improved source ZIP |
| Current recorded demonstration, 6:26 | [demo.mp4](demo.mp4) · [English captions](demo-captions.srt) |
| Updated presentation, 15 slides | [Migration Rehearsal deck](../slides/migration-rehearsal.pptx) |
| Quantitative evaluation | [Evaluation report](../docs/evaluation_report.md) · [Current follow-up](../evals/evidence/completion/report.md) |
| Individual process log, awaiting your input | [PROCESS_LOG.md](../PROCESS_LOG.md) |

The new recording uses the current implementation and live model on a disposable PostgreSQL target. An authenticated local demo reviewer operates approval and retirement forms. Waiting time is compressed; narration is synthesized and English captions are included. No clarified declaration resubmissions were needed. [Workflow receipts](../evals/evidence/completion/current-demo.json) · [Final database and spend verification](../evals/evidence/completion/completion-receipt.json)

| Time | Observed walkthrough |
|---|---|
| 0:00 | Declare overlapping checkout writers and a required writer input |
| 0:41 | Inspect the live proposal and P3 counterexample |
| 1:25 | Restart Compose with a pending approval |
| 2:08 | Change the v1 contract and inspect scoped evidence reuse |
| 2:52 | Reject a stale approval after a target-generation change |
| 3:36 | Approve and verify interim execution |
| 4:17 | Record v1 retirement |
| 4:57 | Approve and verify final enforcement |
| 5:40 | Review the matched-information follow-up and its limitations |

The final target contains 50,000 rows with no NULL or stale derived values. The full suite passed 47 tests. The 36-session follow-up measured 6/12, 5/12 and 12/12 correct verdicts for A, B and C. It used four known synthetic families with correlated repeats. The scored study recorded no changed operation sequences; a separate development pilot demonstrated structural repair. The report and video make that distinction explicit.

Historical material is retained: [original video](demo-original.mp4), [original 12-slide deck](../slides/migration-rehearsal-original.pptx), the older `migration-rehearsal-source.zip`, and the original evaluation archives. Historical results describe their recorded builds. Slides 1–12 retain the original study; slides 13–15 explain the current improvements and follow-up.

All shared deliverables are complete. Add your personal verification and learning reflection to `PROCESS_LOG.md` separately, then run `python3 scripts/package_submission.py` to refresh the ZIP before submission.
