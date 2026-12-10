"""Matched-information dispatch with an injected model adapter; never opens a provider client.

A paid adapter requires a separately approved execution manifest and budget.
"""
import json
from pydantic import ValidationError
from app.agent.tools import Proposal
from app.errors import Problem
from app.identity import canonical
from .followup_dry_run_v2 import build_request, checked_decision, register_samples


def run_slot(protocol, case, arm, gateway, adapter):
    request = build_request(protocol, case, arm)
    register_samples(gateway.engine, request['user']['samples'])
    messages = [{'role': 'system', 'content': request['system']},
                {'role': 'user', 'content': canonical(request['user'])}]
    tools = [{'type': 'function', 'function': request['tool']}]
    trace = []
    responses = []
    verdict, plan = 'assessment_failed', None
    limit = protocol['arms'][arm]['max_model_calls']
    for _ in range(limit):
        gateway.budget.consume('iterations')
        turn = adapter.generate(messages, tools, force='submit_assessment')
        responses.append({'request_id': turn.request_id, 'text': turn.text,
                          'calls': [{'name': c.name, 'arguments': c.arguments} for c in turn.calls]})
        if len(turn.calls) != 1 or turn.calls[0].name != 'submit_assessment':
            trace.append({'error': 'expected_single_assessment'})
            messages.append({'role': 'user', 'content': 'Return one submit_assessment call.'})
            continue
        call = turn.calls[0]
        messages.append({'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': call.id, 'type': 'function', 'function': {'name': call.name, 'arguments': call.arguments}}]})
        try:
            decision = json.loads(call.arguments)
            if not isinstance(decision, dict) or set(decision) != {'ops', 'verdict_claim', 'citations'}:
                raise ValueError('invalid keys')
            if decision['verdict_claim'] not in {'interim_only', 'finalize_ready', 'defer'}:
                raise ValueError('invalid verdict')
            Proposal.model_validate({key: decision[key] for key in ('ops', 'citations')})
            verdict, plan = checked_decision(gateway, decision)
            feedback = {'verdict': verdict, 'plan': plan}
        except (ValueError, ValidationError, Problem) as exc:
            if isinstance(exc, Problem) and exc.code in {'budget_exhausted', 'deadline_exceeded'}:
                raise
            feedback = {'error': exc.envelope() if isinstance(exc, Problem) else 'invalid_assessment'}
        trace.append(feedback)
        messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': canonical(feedback)})
        if verdict != 'assessment_failed':
            break
    return {'verdict': verdict, 'plan': plan, 'trace': trace, 'calls': len(trace), 'responses': responses}
