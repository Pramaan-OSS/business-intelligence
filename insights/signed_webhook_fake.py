"""Offline signed webhook fixtures; no network transport."""
import json
import os
from urllib.parse import urlparse

IDS = {'workflow.webhook.signing-policy.create', 'workflow.webhook.signing-policy.delete', 'workflow.webhook.signed-call'}


def adoption_transport(method, url, headers, body):
    path = urlparse(url).path
    capability = path.rsplit('/', 1)[-1]
    job = method == 'GET' and '/v1/jobs/signed-fixture-' in path
    if capability not in IDS and not job:
        return None
    json.dumps(body)
    mode = os.environ.get('PRAMAAN_FAKE_WEBHOOK', 'success')
    if mode == 'unavailable':
        return 404, {'error': {'code': 'not_found'}}
    if mode == 'refused':
        return 400, {'error': {'code': 'invalid_request'}}
    if mode == 'uncertain':
        return 502, {'error': {'code': 'delivery_uncertain'}}
    if job:
        event = capability.removeprefix('signed-fixture-')
        if mode == 'pending':
            return 200, {'job_id': capability, 'status': 'running'}
        if mode == 'failed':
            return 200, {'job_id': capability, 'status': 'failed'}
        return 200, {'job_id': capability, 'status': 'done', 'result': {'eventId': event, 'status': 'accepted', 'receivedAt': '2026-10-26T00:00:00Z'}}
    if capability.endswith('.create'):
        return 200, {'ref': 'ref_01K00000000000000000000000', 'secret': 'whsec_' + 'A' * 43 + '='}
    if capability.endswith('.delete'):
        return 200, {'deleted': True}
    return 202, {'job_id': 'signed-fixture-' + body['eventId'], 'status': 'running'}
