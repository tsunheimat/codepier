"""Interpret the same RCH test receipt on the Runner and the Hub."""
from __future__ import annotations

import re


def _launch_failure(output, workspace):
    # RCH emits bracketed incidents and JSON reason_code fields. An unknown
    # incident takes precedence over ambiguous phrases in the accompanying text.
    detail = output.lower() if isinstance(output, str) else ''
    incident = re.search(r'\brch-i\d{3}\b', detail)
    if incident:
        return {'rch-i001': 'worker_unavailable', 'rch-i003': 'insufficient_capacity'}.get(
            incident.group(), 'uncertain')
    if workspace == 'shared' and 'shared workspace mapping' in detail:
        return 'source_unshared'
    if 'insufficient slots' in detail or 'no free slots' in detail:
        return 'insufficient_capacity'
    if any(phrase in detail for phrase in ('no eligible worker', 'no admissible worker', 'no worker', 'worker unavailable')):
        return 'worker_unavailable'
    return 'uncertain'


def rch_test_status(data):
    """Require the client and the acknowledged build to succeed independently."""
    job = data.get('rch')
    job = job if isinstance(job, dict) else {}
    identity = job.get('identity')
    build = identity.get('remote_build_id') if isinstance(identity, dict) else None
    has_build = type(build) is int and build > 0
    client, remote = data.get('exit_code'), job.get('exit_code')
    uncertain = (not has_build or job.get('terminal_acknowledged') is not True
                 or type(remote) is not int or bool(data.get('remote_execution_uncertain')))
    if uncertain:
        outcome = 'uncertain'
        # A diagnostic without a build can explain a refusal, but cannot
        # release a source hold. Never classify a test's own output as a refusal.
        if not has_build and type(client) is int and client != 0:
            outcome = _launch_failure(data.get('output'), data.get('rch_workspace'))
    elif (type(client) is int and client == remote == 0
          and not data.get('timed_out') and not data.get('cancelled')):
        outcome = 'passed'
    else:
        outcome = 'failed'
    return {'command_ok': outcome == 'passed', 'rch_outcome': outcome, 'remote_execution_uncertain': uncertain}
