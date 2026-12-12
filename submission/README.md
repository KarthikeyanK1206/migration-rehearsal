# Capstone submission

Use **[migration-rehearsal-improved-source.zip](migration-rehearsal-improved-source.zip)** for the completed implementation, current evidence and shared deliverables. `SOURCE_MANIFEST.json` inside the archive records exact file hashes.

| Deliverable | File or location |
|---|---|
| Source and Capability-to-Code Map | [README](../README.md) and the improved source ZIP |
| Recorded demonstration, 8:18, December 10, 2026 | [demo.mp4](demo.mp4) · [English captions](demo-captions.srt) |
| Presentation, 19 slides | [Migration Rehearsal deck](../slides/migration-rehearsal.pptx) |
| Quantitative evaluation | [Evaluation report](../docs/evaluation_report.md) · [Current follow-up](../evals/evidence/completion/report.md) |
| Individual process log | [PROCESS_LOG.md](../PROCESS_LOG.md) |

The recording uses the redesigned interface, the live GPT-6 Luna planner and a disposable local PostgreSQL target. An authenticated local demo reviewer operates the approval and retirement forms, and the approver token stays masked. Waiting time is compressed, the narration is a synthesized voice, and English captions are included. The edit adds part cards, a progress tracker, and highlight boxes and cut-in zooms on the element being narrated; the footage and its values are unchanged. [Workflow receipts](../evals/evidence/completion/current-demo.json) · [Database and spend verification](../evals/evidence/completion/demo-2026-12-10-receipt.json) · [Chapters and narration](../evals/evidence/completion/demo-chapters.json)

| Time | Observed walkthrough |
|---|---|
| 0:00 | Introduction: the problem (deck slide 2), how the system works (slide 3), what the recording shows; disclosure of live recording, compressed waiting time and synthesized voice |
| 0:44 | Declare the change with a blank-to-NULL transform and two writer inputs |
| 1:01 | Part 1 · Self-correction: the verifier rejects two live plans; findings, activity log and coverage |
| 1:57 | Recorded events (queried from the control database at the end of the recording): rejected plans, refused `interim_only` claim, changed verdict `defer` |
| 2:14 | A person revises the transform, and Stage 1 becomes ready for review |
| 2:50 | Part 2 · Human approval: steps, limits, risks, tested scope and exact SQL |
| 3:19 | Part 3 · Long-term memory: restart Compose with the approval pending |
| 4:00 | Change the v1 contract: 8 probes reused, and the old approval expires |
| 4:49 | Part 4 · Guardrail: a target reset makes the approval stale (HTTP 409), then an automatic re-test |
| 5:36 | Part 5 · Approve and verify Stage 1 |
| 6:11 | Record old checkout retirement |
| 6:38 | Rehearse Stage 2 with the live planner |
| 7:10 | Approve and verify Stage 2: 50,000 rows, 0 empty, 0 outdated |
| 7:49 | Summary |

The recorded events of the first rehearsal (`run_1b88a999…`) show planning with self-correction:
- The verifier rejected plans 1 and 2 for `not_null`.
- The controller refused an `interim_only` finish as `plan_not_ready`.
- The agent then changed its verdict to `defer`, citing its failing probe.

Results of the recording and the current build:
- The final target contains 50,000 rows with no NULL or stale derived values, and the field is NOT NULL.
- Model spend for the recording was $0.0029831.
- The full suite passes 146 tests (`make test`, December 10, 2026).

The 36-session follow-up measured 6/12, 5/12 and 12/12 correct verdicts for A, B and C. It used four known synthetic families with correlated repeats. The scored study recorded no changed operation sequences. The live demo's correction is a changed verdict, and a separate development pilot demonstrated structural repair.

Historical material is retained. Historical results describe their recorded builds.
- The [December 7 video](demo-previous.mp4), its [captions](demo-previous-captions.srt) and its [receipts](../evals/evidence/completion/previous-demo.json)
- The [original video](demo-original.mp4)
- The [original 12-slide deck](../slides/migration-rehearsal-original.pptx)
- The older `migration-rehearsal-source.zip` and the original evaluation archives

In the current deck, slide 9 walks through the December 10 self-correction events, slides 15–16 cover the follow-up study and what works and what does not, and slides 17–18 cover the current build and future work.

Run `python3 scripts/package_submission.py` to rebuild the ZIP after any change.
