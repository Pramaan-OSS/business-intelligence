"""Durable signed deliveries: recover by reading, never by sending again."""
import hashlib
import json
import uuid

import frappe
from frappe import _

from insights.pramaan import PramaanError, get_client, signed_webhook_inputs

OPEN_STATES = ['Prepared', 'Pending', 'Uncertain']


def _persist(doc, **values):
    if values:
        frappe.db.set_value(doc.doctype, doc.name, values, update_modified=False)
        doc.update(values)
    # The intent and outcome must survive a caller's rollback after an outside effect.
    frappe.db.commit()


def deliver(alert, payload):
    settings = frappe.get_single('Insights Settings')
    policy = settings.get('webhook_signing_policy_ref')
    if not policy or not settings.workflow_webhook_url:
        frappe.throw(_('Set up the signed webhook address and signing policy in Settings first.'))
    alert_key = alert.name or ('unsaved-' + uuid.uuid4().hex)
    window = str(alert.get('last_execution') or 'initial')
    key = hashlib.sha256((alert_key + ':' + window).encode()).hexdigest()
    with frappe.cache.lock('signed-webhook:' + hashlib.sha256(alert_key.encode()).hexdigest(), timeout=90):
        previous = frappe.db.get_value('Insights Webhook Delivery', {'event_key': key}, ['state', 'name'], as_dict=True)
        if previous:
            if previous.state == 'Pending':
                previous.state = check_delivery(previous.name)
            if previous.state == 'Accepted':
                return {'state': 'Accepted'}
            frappe.throw(_('This delivery already has a recorded outcome. Check it in Alert delivery settings; it will not be sent again.'))
        for pending in frappe.get_all('Insights Webhook Delivery', filters={'alert': alert_key, 'state': 'Pending'}, pluck='name'):
            check_delivery(pending)
        if frappe.db.exists('Insights Webhook Delivery', {'alert': alert_key, 'state': ['in', OPEN_STATES]}):
            frappe.throw(_('A previous delivery needs checking in Alert delivery settings before another can be sent.'))
        # Freeze dates, decimals and other local query values into a JSON object.
        payload = json.loads(frappe.as_json(payload))
        event_id = 'event-' + uuid.uuid4().hex
        inputs = signed_webhook_inputs(settings.workflow_webhook_url, payload, policy, event_id)
        doc = frappe.get_doc({
            'doctype': 'Insights Webhook Delivery', 'event_key': key, 'event_id': event_id,
            'alert': alert_key, 'receiver_url': inputs['url'], 'policy_ref': policy,
            'payload': json.dumps(payload, ensure_ascii=False), 'state': 'Prepared',
        }).insert(ignore_permissions=True)
        _persist(doc)
        try:
            result = get_client().run('workflow.webhook.signed-call', inputs, idempotency_key=event_id)
        except PramaanError as error:
            definite = not error.uncertain and error.code in {'request_rejected', 'not_available_yet', 'connection_required', 'missing_api_key'}
            _persist(doc, state='Refused' if definite else 'Uncertain')
            raise
        if result.get('job_id'):
            _persist(doc, state='Pending', job_ref=result['job_id'])
        elif result.get('status') == 'accepted' and result.get('eventId') == event_id:
            _persist(doc, state='Accepted')
        else:
            _persist(doc, state='Uncertain')
            raise PramaanError('invalid_response', uncertain=True)
        return {'state': doc.state}


def check_delivery(name):
    with frappe.cache.lock('signed-webhook-status:' + name, timeout=30):
        doc = frappe.get_doc('Insights Webhook Delivery', name)
        if not doc.job_ref or doc.state not in OPEN_STATES:
            return doc.state
        try:
            result = get_client().job(doc.job_ref)
        except PramaanError:
            # A failed read cannot prove whether the receiver accepted the event.
            _persist(doc, state='Uncertain')
            return doc.state
        if result.get('status') == 'done':
            accepted = result.get('result') or {}
            _persist(doc, state='Accepted' if accepted.get('status') == 'accepted' and accepted.get('eventId') == doc.event_id else 'Uncertain')
        elif result.get('status') in {'failed', 'cancelled'}:
            _persist(doc, state='Uncertain')
        elif result.get('status') != 'running':
            _persist(doc, state='Uncertain')
        return doc.state
