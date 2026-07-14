# /home/nathan/janibeauty/Woocommerce/uber_carrier/tests/test_uber_webhook.py

from odoo.tests import common, tagged
import json
import logging
from datetime import datetime
import pytz

_logger = logging.getLogger(__name__)

@tagged('post_install', '-at_install')
class TestUberDirectWebhook(common.HttpCase):
    def setUp(self):
        super().setUp()
        self.Picking = self.env['stock.picking'].sudo()
        self.partner = self.env['res.partner'].create({'name': 'Test Partner for Uber'})
        self.product = self.env['product.product'].create({'name': 'Test Product (Uber)', 'type': 'consu'})
        
        # Create a currency for refund testing
        self.currency_ksh = self.env['res.currency'].create({
            'name': 'KSH',
            'symbol': 'ksh',
            'rate': 1,
            'decimal_places': 2,
            'active': True,
        })
        self.currency_ksh = self.env.ref('base.KES')

        # Create a stock.picking record for testing valid webhooks
        self.picking_with_uber_id = self.Picking.create({
            'name': 'Test Picking Uber Direct',
            'delivery_id': 'del_test_valid_id_12345',
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            'picking_type_id': self.env.ref('stock.picking_type_out').id,
            'partner_id': self.partner.id,
            'courier_lat': False,
            'courier_lng': False,
            'courier_name': False,
            'uber_delivery_workflow_state': False,
            'delivery_status': False,
            'tracking_url': False,
            'x_uber_pickup_eta': False,
            'x_uber_dropoff_eta': False,
            'x_uber_refund_id': False,
            'x_uber_total_partner_refund': 0.0,
            'x_uber_total_uber_refund': 0.0,
            'x_uber_refund_currency_id': False,
            'x_uber_refund_reason': False,
            'x_uber_refund_requested_at': False,
        })
        # Add a move line to the picking, required for validation
        self.picking_with_uber_id.move_ids_without_package.create({
            'name': 'Test Move for Uber Picking',
            'product_id': self.product.id,
            'product_uom_qty': 1,
            'product_uom': self.product.uom_id.id,
            'picking_id': self.picking_with_uber_id.id,
            'location_id': self.env.ref('stock.stock_location_stock').id,
            'location_dest_id': self.env.ref('stock.stock_location_customers').id,
        })
        self.picking_with_uber_id.action_confirm()

        # Define the webhook URL
        self.webhook_url = '/api/uber_direct/hook'

    def _send_webhook_request(self, payload, expected_http_status=200):
        """Helper to send a POST request to the webhook."""
        _logger.info(f"Sending webhook request to {self.webhook_url} with payload: {json.dumps(payload, indent=2)}")
        response = self.url_open(
            self.webhook_url,
            data=json.dumps(payload),
            headers={'Content-Type': 'application/json'},
        )
        self.assertEqual(response.status_code, expected_http_status,
                         f"Expected HTTP status {expected_http_status}, got {response.status_code} for payload: {payload}")
        response_json = json.loads(response.text)
        _logger.info(f"Webhook response: {json.dumps(response_json, indent=2)}")
        return response_json

    def test_09_webhook_refund_request(self):
        """Test webhook for 'event.refund_request' payload: Should update picking with refund details."""
        _logger.info("Running test_09_webhook_refund_request")

        # Initial state check for refund fields
        self.assertEqual(self.picking_with_uber_id.x_uber_refund_id, False)
        self.assertEqual(self.picking_with_uber_id.x_uber_total_partner_refund, 0.0)
        self.assertEqual(self.picking_with_uber_id.x_uber_total_uber_refund, 0.0)
        self.assertFalse(self.picking_with_uber_id.x_uber_refund_currency_id)
        self.assertEqual(self.picking_with_uber_id.x_uber_refund_reason, False)
        self.assertEqual(self.picking_with_uber_id.x_uber_refund_requested_at, False)

        sample_payload = {
            "created": "2023-07-06T05:09:07.173Z",
            "data": {
                "created_at": "2023-07-06T05:09:07.173Z",
                "currency_code": "KES",
                "id": "6817a070-115e-4ca9-8266-c245fe18a2d6",
                "refund_fees": [
                    {"category": "DELIVERY", "fee_code": "UBER_DELIVERY_FEE", "value": 7500},
                    {"category": "DELIVERY", "fee_code": "PARTNER_FEE", "value": 0},
                    {"category": "TAX", "fee_code": "PARTNER_TAX", "value": 0}
                ],
                "refund_order_items": [
                    {
                        "partner_refund_amount": 4000,
                        "party_at_fault": "UBER",
                        "reason": "UBER_DAMAGED_ITEM",
                        "refund_items": [{"name": "Donuts", "quantity": 1}],
                        "uber_refund_amount": 4000
                    }
                ],
                "total_partner_refund": 4000,
                "total_uber_refund": 11500
            },
            "delivery_id": self.picking_with_uber_id.delivery_id,
            "external_id": "",
            "external_store_id": "Store abc",
            "id": "evt_nyNh-zBTR-uxdQjq5kYxhg",
            "kind": "event.refund_request",
            "live_mode": True
        }

        response_json = self._send_webhook_request(sample_payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Webhook processed successfully.', response_json['message'])

        # Clear cache and re-fetch the picking to get updated values
        self.env.cache.clear()
        updated_picking = self.Picking.browse(self.picking_with_uber_id.id)

        # Assertions for the new fields
        self.assertEqual(updated_picking.x_uber_refund_id, "6817a070-115e-4ca9-8266-c245fe18a2d6")
        self.assertEqual(updated_picking.x_uber_total_partner_refund, 40.00)
        self.assertEqual(updated_picking.x_uber_total_uber_refund, 115.00)
        self.assertEqual(updated_picking.x_uber_refund_currency_id, self.currency_ksh)
        self.assertEqual(updated_picking.x_uber_refund_reason, "Fault: UBER, Reason: UBER_DAMAGED_ITEM")

        # Assert datetime field
        self.assertIsNotNone(updated_picking.x_uber_refund_requested_at)
        self.assertEqual(updated_picking.x_uber_refund_requested_at.hour, 5)
        self.assertEqual(updated_picking.x_uber_refund_requested_at.minute, 9)
        self.assertEqual(updated_picking.x_uber_refund_requested_at.second, 7)

        # Verify chatter message
        messages = updated_picking.message_ids.mapped('body')
        self.assertTrue(any("Uber Direct Refund Request" in m for m in messages))
        self.assertTrue(any("Partner Refund: 40.00 KES" in m for m in messages))
