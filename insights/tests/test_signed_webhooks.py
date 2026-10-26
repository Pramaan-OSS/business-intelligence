import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from insights.api.alert_channels import (
    check_webhook_delivery,
    create_webhook_signing_policy,
    get_alert_delivery,
    review_webhook_delivery,
    revoke_webhook_signing_policy,
)
from insights.pramaan import PramaanClient, PramaanError, set_client
from insights.signed_webhooks import deliver


class TestSignedWebhookDelivery(IntegrationTestCase):
    def setUp(self):
        self.client = PramaanClient(api_key='fixture', transport=PramaanClient._fake, sleep=lambda _: None)
        set_client(self.client)
        self.addCleanup(set_client, None)
        self.settings = frappe.get_single('Insights Settings')
        self.old = {'workflow_webhook_url': self.settings.workflow_webhook_url, 'webhook_signing_policy_ref': self.settings.get('webhook_signing_policy_ref')}
        frappe.db.set_single_value('Insights Settings', {'workflow_webhook_url': 'https://receiver.example.test', 'webhook_signing_policy_ref': ''})
        self.addCleanup(self.restore)
        self.alert = frappe._dict(name='signed-test-' + frappe.generate_hash(length=10), last_execution=None)

    def restore(self):
        frappe.db.delete('Insights Webhook Delivery', {'alert': self.alert.name})
        frappe.db.set_single_value('Insights Settings', self.old)
        frappe.db.commit()

    def policy(self):
        return create_webhook_signing_policy()

    def record(self):
        return frappe.get_doc('Insights Webhook Delivery', {'alert': self.alert.name})

    def test_secret_is_shown_once_and_never_stored_or_read_back(self):
        result = self.policy()
        self.assertTrue(result['secret'].startswith('whsec_'))
        self.assertNotIn(result['secret'], json.dumps(get_alert_delivery(), default=str))
        self.assertNotIn(result['secret'], str(frappe.db.get_singles_dict('Insights Settings')))
        self.assertRaises(frappe.ValidationError, self.policy)
        revoke_webhook_signing_policy()
        self.assertFalse(get_alert_delivery()['signing_configured'])

    def test_pending_polling_and_duplicate_window_never_dispatch_again(self):
        self.policy()
        with patch.object(self.client, 'run', wraps=self.client.run) as run:
            self.assertEqual(deliver(self.alert, {'version': 1})['state'], 'Pending')
            doc = self.record()
            self.assertEqual(deliver(self.alert, {'version': 2})['state'], 'Accepted')
            self.assertEqual(check_webhook_delivery(doc.name)['state'], 'Accepted')
            self.assertEqual(deliver(self.alert, {'version': 1})['state'], 'Accepted')
            self.assertEqual(run.call_count, 1)
        self.assertEqual(json.loads(doc.payload), {'version': 1})

    def test_uncertain_result_survives_rollback_and_blocks_future_windows(self):
        self.policy()
        with patch.object(self.client, 'run', side_effect=PramaanError('unavailable', uncertain=True)) as run:
            self.assertRaises(PramaanError, deliver, self.alert, {'version': 1})
            frappe.db.rollback()
            doc = self.record()
            self.assertEqual(doc.state, 'Uncertain')
            self.alert.last_execution = '2026-10-26 12:00:00'
            self.assertRaises(frappe.ValidationError, deliver, self.alert, {'version': 1})
            self.assertEqual(run.call_count, 1)
        review_webhook_delivery(doc.name)
        self.assertEqual(self.record().state, 'Reviewed')

    def test_missing_policy_and_large_payload_never_call_transport(self):
        with patch.object(self.client, 'run') as run:
            self.assertRaises(frappe.ValidationError, deliver, self.alert, {})
            run.assert_not_called()
        self.policy()
        with patch.object(self.client, 'run') as run:
            self.assertRaises(PramaanError, deliver, self.alert, {'data': 'x' * (1024 * 1024)})
            run.assert_not_called()

    def test_non_admin_cannot_create_revoke_poll_or_review(self):
        with patch.dict(frappe.session, {'user': 'ordinary@example.test'}), patch.object(frappe, 'get_roles', return_value=['Insights User']):
            for function, args in ((create_webhook_signing_policy, ()), (revoke_webhook_signing_policy, ()), (check_webhook_delivery, ('anything',)), (review_webhook_delivery, ('anything',))):
                self.assertRaises(frappe.PermissionError, function, *args)

    def test_failed_job_is_uncertain_and_never_dispatched_again(self):
        import os
        self.policy()
        deliver(self.alert, {'version': 1})
        doc = self.record()
        with patch.dict(os.environ, {'PRAMAAN_FAKE_WEBHOOK': 'failed'}), patch.object(self.client, 'run') as dispatch:
            self.assertEqual(check_webhook_delivery(doc.name)['state'], 'Uncertain')
            dispatch.assert_not_called()
        self.assertRaises(frappe.ValidationError, deliver, self.alert, {'version': 1})

    def test_a_new_window_checks_the_old_job_before_dispatching(self):
        self.policy()
        with patch.object(self.client, 'run', wraps=self.client.run) as dispatch:
            deliver(self.alert, {'version': 1})
            first = self.record()
            self.alert.last_execution = '2026-10-26 13:00:00'
            self.assertEqual(deliver(self.alert, {'version': 1})['state'], 'Pending')
            self.assertEqual(dispatch.call_count, 2)
        first.reload()
        self.assertEqual(first.state, 'Accepted')

    def test_a_stale_settings_form_cannot_erase_signing_setup(self):
        stale = frappe.get_single('Insights Settings')
        self.policy()
        stale.notify_subscriber_id = 'subscriber'
        with self.assertRaises(frappe.TimestampMismatchError):
            stale.save(ignore_permissions=True)
        self.assertTrue(get_alert_delivery()['signing_configured'])
        stale.reload()
        stale.webhook_signing_policy_ref = ''
        stale.save(ignore_permissions=True)
        self.assertTrue(get_alert_delivery()['signing_configured'])
