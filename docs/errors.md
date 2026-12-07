# Errors and recovery

The shared envelope carries code, what, fix, retryable, recovery, context, and an optional trace_id. Recovery describes side effects as none, partial, or unknown. Forms preserve safe declaration text and clear credentials.

## Response and process codes

| Code | HTTP or exit | Cause and recovery |
|---|---|---|
| <a id="config_missing"></a>config_missing | 503 or exit 78 | Set the named local settings. For live calls, configure the funded key and a priced model, then run make up. |
| <a id="schema_mismatch"></a>schema_mismatch | 503 or exit 78 | Expected PostgreSQL 18 and the current control schema. Run make migrate for the diagnostic. |
| <a id="invalid_spec"></a>invalid_spec | 422 | Correct malformed YAML or the indicated field. |
| <a id="unsupported_spec"></a>unsupported_spec | 422 for revised inputs | Use the supported migration catalog. A new well-formed out-of-catalog request returns the unsupported verdict. |
| <a id="invalid_form"></a>invalid_form | 422 | Reload the form and correct its fields. |
| <a id="csrf_failed"></a>csrf_failed | 403 | Open the form from the local service, reload it, then retry. |
| <a id="approver_denied"></a>approver_denied | 403 | Enter the local approver token. |
| <a id="not_found"></a>not_found | 404 | Confirm the run, approval, or route. |
| <a id="target_busy"></a>target_busy | 409 | Wait for the named execution or maintenance claim. |
| <a id="work_busy"></a>work_busy | 409 | Wait for the active rehearsal, evaluation, or defense check. |
| <a id="target_drift"></a>target_drift | 409 | Reverify the prefix and fixture lineage. Recover the disposable target with make target CONFIRM=1 when necessary. |
| <a id="approval_ineligible"></a>approval_ineligible | 409 | Start a new run with verifiable intent and a ready target. |
| <a id="approval_stale"></a>approval_stale | 409 | Open the new approval from the expired request. |
| <a id="approval_consumed"></a>approval_consumed | 409 | Read the existing execution result. |
| <a id="recheck_unavailable"></a>recheck_unavailable | 503 | The approval stays pending. Check local dependencies and reload. |
| <a id="invalid_attestation"></a>invalid_attestation | 422 | Affirm the writer and supply a since-time with a UTC offset. |
| <a id="attestation_exists"></a>attestation_exists | 409 | Retire once per active truth, and revoke using its current record. |
| <a id="attestation_superseded"></a>attestation_superseded | 409 | Reload the current retirement history. |
| <a id="fixture_template_stale"></a>fixture_template_stale | 503 | Rebuild the trusted template with make fixture CONFIRM=1. A changed lineage requires a target rebuild before approval. |
| <a id="role_mismatch"></a>role_mismatch | 503 | Verify database ACLs and role ownership in the local volume. |
| <a id="dependency_unavailable"></a>dependency_unavailable | 503 | Run make doctor and inspect the local service status. |
| <a id="invalid_transition"></a>invalid_transition | 409 | Reload the current revision. |
| <a id="tool_denied"></a>tool_denied | Tool 403 | Use the supported rehearsal gateway. |
| <a id="invalid_tool_arguments"></a>invalid_tool_arguments | Tool error | Use the typed function schema. One malformed response can be corrected before the run halts. |
| <a id="sample_not_found"></a>sample_not_found | Tool 422 | Sample in this attempt and use the returned row IDs. |
| <a id="plan_not_found"></a>plan_not_found | Tool error | Propose an ordered plan before probing or finishing. |
| <a id="phase_not_found"></a>phase_not_found | Tool error | Select a phase in that proposal. |
| <a id="citation_not_citable"></a>citation_not_citable | Tool error | Use current compatible receipts or the active attestation. |
| <a id="deferral_unproven"></a>deferral_unproven | Tool error | Cite a witnessed failure of the best permitted plan. |
| <a id="budget_exhausted"></a>budget_exhausted | Run halt | Restart with valid saved evidence. Rate limiting pauses dispatch within the run deadline. |
| <a id="deadline_exceeded"></a>deadline_exceeded | Run halt | Start a new rehearsal. For execution failures, follow the receipt and fencing status. |
| <a id="cap_reached"></a>cap_reached | 409 or run halt | Review committed charges and the measured pilot allocation. |
| <a id="ledger_corrupt"></a>ledger_corrupt | 503 or run halt | Keep the ledger. Use python -m evals.cost reconcile or repair --confirm in the app container. |
| <a id="ledger_unavailable"></a>ledger_unavailable | 503 or run halt | Verify writable results storage. |
| <a id="bound_breached"></a>bound_breached | 503 or run halt | Preserve the actual debit and inspect the provider's usage receipt. |
| <a id="model_auth_failed"></a>model_auth_failed | Run halt | Configure a funded key with model access. |
| <a id="model_not_found"></a>model_not_found | Run halt | List the account's models and select a documented snapshot. |
| <a id="model_quota_exhausted"></a>model_quota_exhausted | Run halt | Check provider quota and funding. |
| <a id="model_context_too_long"></a>model_context_too_long | Run halt | Review the measured request limit and start a new run. |
| <a id="model_unavailable"></a>model_unavailable | Run halt | Retry when the provider is reachable. Ambiguous dispatched attempts retain the reserved charge. |
| <a id="model_refused"></a>model_refused | Run halt | Inspect the declaration and start a new run. |
| <a id="model_error"></a>model_error | Run halt | Check the typed call response, then start a new run. |
| <a id="pilot_required"></a>pilot_required | Exit 1 | Run a compatible priced pilot before freezing live held-out work. |
| <a id="eval_corrupt"></a>eval_corrupt | Exit 1 | Preserve the result directory and review malformed or duplicate entries. |
| <a id="eval_manifest_changed"></a>eval_manifest_changed | Exit 1 | Restore the exact frozen inputs or choose a new result directory. |
| <a id="confirmation_required"></a>confirmation_required | Exit 1 | Review the destructive effect, then use the command's explicit confirmation. |

A counterexample from a valid rehearsal is a domain result. Direct CLIs use exit 78 for fatal configuration and schema mismatch. Make translates failing recipes into a non-zero Make exit. The key-free web path remains available when live settings are missing.

## Durable states

| Object | State | Terminal for this version | Next action |
|---|---|---|---|
| Run | queued, running, revalidating | No | Follow the live status. |
| Run | awaiting_approval | No | Inspect the immutable review snapshot. |
| Run | executing | No | Read confirmed operations and batches. |
| Run | completed | Yes | Read the assessment. defer and unsupported are verdicts. |
| Run | rejected | Yes | Start a new version from the declaration if needed. |
| Run | done | Yes | Inspect final invariants. Attest retirement after an interim application where applicable. |
| Run | interrupted | Yes | Start a new rehearsal to reuse valid evidence. |
| Run | failed, blocked, verification_failed | Yes | Follow the execution recovery shown. |
| Run | config_missing, budget_exhausted, deadline_exceeded, model_auth_failed, model_not_found, model_quota_exhausted, model_context_too_long, model_unavailable, model_error, model_refused, cap_reached, bound_breached, ledger_corrupt, ledger_unavailable, dependency_unavailable, fixture_template_stale, role_mismatch, target_busy, target_drift, approval_ineligible | Yes | Use the corresponding error recovery. |
| Approval | pending | No | Review and authorize or reject if eligible. A temporarily unavailable check disables the form. |
| Approval | approved | No | The atomic consume transaction advances to consumed. |
| Approval | consumed | Yes | View the existing execution. |
| Approval | rejected, stale | Yes | Read the decision or follow the independently generated replacement. |
| Execution | running | No | Observe the active claim. |
| Execution | done | Yes | Read the final verification. |
| Execution | failed, verification_failed, blocked | Yes | A proven untouched target supports a new run. Confirmed partial or uncertain work requires make target CONFIRM=1 and new consent. |
| Target | ready, executing, blocked, resetting | Lifecycle | Follow the current claim and replay-safe reset path. |

A 55P03 result includes the configured lock timeout and any blocker PIDs observed while the statement was waiting. The runtime records a confirmed receipt after the corresponding commit. An uncertainty fence preserves the distinction between known and possible effects.

