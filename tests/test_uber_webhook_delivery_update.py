# my_uber_module/tests/test_uber_webhook.py

from odoo.tests import common, tagged
import json
import logging
from datetime import datetime
import pytz

_logger = logging.getLogger(__name__)

@tagged('post_install', '-at_install') # Ensures the module is installed before tests run, but not during initial install
class TestUberDirectWebhook(common.HttpCase):
    """
    Tests the Uber Direct Webhook controller to ensure correct HTTP status (200 OK)
    and JSON responses under various conditions.
    """

    def setUp(self):
        super().setUp()
        self.Picking = self.env['stock.picking'].sudo()
        self.partner = self.env['res.partner'].create({'name': 'Test Partner for Uber'})
        self.product = self.env['product.product'].create({'name': 'Test Product (Uber)', 'type': 'consu'})

        # Create a stock.picking record for testing valid webhooks
        # Make sure 'delivery_id', 'courier_lat', 'courier_lng', 'courier_name', etc.
        # fields exist on your stock.picking model.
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

    def test_01_webhook_invalid_json(self):
        """Test webhook with an invalid JSON payload: Should return 200 OK."""
        _logger.info("Running test_01_webhook_invalid_json")
        response = self.url_open(
            self.webhook_url,
            data="this is not valid json {",
            headers={'Content-Type': 'application/json'},
        )
        self.assertEqual(response.status_code, 200)
        response_json = json.loads(response.text)
        self.assertEqual(response_json['status'], 'error')
        self.assertIn('Invalid JSON payload', response_json['message'])

    def test_02_webhook_empty_payload(self):
        """Test webhook with an empty JSON payload: Should return 200 OK."""
        _logger.info("Running test_02_webhook_empty_payload")
        response_json = self._send_webhook_request({}, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Empty payload received', response_json['message'])

    def test_03_webhook_missing_delivery_id(self):
        """Test webhook with a payload missing 'delivery_id': Should return 200 OK."""
        _logger.info("Running test_03_webhook_missing_delivery_id")
        payload = {
            "kind": "event.delivery_status",
            "data": {"status": "pending"}
        }
        response_json = self._send_webhook_request(payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Missing delivery_id in payload', response_json['message'])

    def test_04_webhook_picking_not_found(self):
        """Test webhook with a 'delivery_id' that doesn't match any Odoo picking: Should return 200 OK."""
        _logger.info("Running test_04_webhook_picking_not_found")
        payload = {
            "delivery_id": "non_existent_uber_id_999",
            "kind": "event.delivery_status",
            "data": {"status": "delivered"}
        }
        response_json = self._send_webhook_request(payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Delivery Order not found in Odoo', response_json['message'])

    def test_05_webhook_unknown_event_kind(self):
        """Test webhook with an unknown 'event_kind': Should return 200 OK."""
        _logger.info("Running test_05_webhook_unknown_event_kind")
        payload = {
            "delivery_id": self.picking_with_uber_id.delivery_id,
            "kind": "event.some_new_unhandled_event",
            "data": {}
        }
        response_json = self._send_webhook_request(payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Unknown event kind', response_json['message'])
        self.assertEqual(response_json['kind'], payload['kind'])

    def test_06_webhook_delivery_status_update(self):
        """Test webhook with a valid 'event.delivery_status' payload: Should return 200 OK and update picking."""
        _logger.info("Running test_06_webhook_delivery_status_update")
        # Ensure initial state for workflow and courier info
        self.assertEqual(self.picking_with_uber_id.uber_delivery_workflow_state, False)
        self.assertEqual(self.picking_with_uber_id.courier_name, False)

        payload = {
            "delivery_id": self.picking_with_uber_id.delivery_id,
            "kind": "event.delivery_status",
            "data": {
                "status": "pickup",
                "courier_imminent": False,
                "courier": {
                    "name": "Test Courier",
                    "public_phone_info": {"formatted_phone_number": "+1234567890"},
                    "location": {"lat": 40.7128, "lng": -74.0060},
                    "vehicle_type": "car"
                },
                "fee": 1500,
                "tracking_url": "http://uber.com/track/delivery123"
            },
            "created": "2023-07-06T05:09:07.173Z"
        }
        response_json = self._send_webhook_request(payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Webhook processed successfully.', response_json['message'])

        # Verify picking was updated
        self.env.cache.clear() # Replaced invalidate_cache()
        updated_picking = self.Picking.browse(self.picking_with_uber_id.id)

        self.assertEqual(updated_picking.uber_delivery_workflow_state, 'courier_pickup_en_route')
        self.assertEqual(updated_picking.delivery_status, 'Courier Assigned - En Route to Pickup')
        self.assertEqual(updated_picking.courier_name, 'Test Courier')
        self.assertEqual(updated_picking.courier_phone, '+1234567890')
        self.assertEqual(updated_picking.courier_lat, 40.7128)
        self.assertEqual(updated_picking.courier_lng, -74.0060)
        self.assertEqual(updated_picking.tracking_url, "http://uber.com/track/delivery123")
        self.assertEqual(updated_picking.delivery_fee, 15.00)

        # Verify chatter message
        messages = updated_picking.message_ids.mapped('body')
        self.assertTrue(any("has been assigned and is <b>EN ROUTE TO PICKUP</b>" in m for m in messages))

    def test_07_webhook_courier_update(self):
        """Test webhook with a valid 'event.courier_update' payload: Should return 200 OK and update courier info/ETA."""
        _logger.info("Running test_07_webhook_courier_update")
        self.picking_with_uber_id.write({
            'courier_lat': 0.0,
            'courier_lng': 0.0,
            'courier_name': 'Old Courier',
            'x_uber_pickup_eta': False,
            'x_uber_dropoff_eta': False,
        })
        self.env.cache.clear()

        payload = {
            "delivery_id": self.picking_with_uber_id.delivery_id,
            "kind": "event.courier_update",
            "data": {
                "courier": {
                    "name": "Live Courier Updated",
                    "location": {"lat": 34.0522, "lng": -118.2437},
                    "phone_number": "+1987654321",
                    "public_phone_info": {"formatted_phone_number": "+1 (555) 987-6543"}
                },
                "tracking_url": "http://uber.com/track/live-updated",
                "pickup_eta": "2025-06-10T12:00:00.000Z",
                "dropoff_eta": "2025-06-10T12:30:00.000Z",
            },
            "created": "2025-06-10T11:00:00.000Z"
        }
        response_json = self._send_webhook_request(payload, 200)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Webhook processed successfully.', response_json['message'])

        # Verify picking was updated
        self.env.cache.clear()
        updated_picking = self.Picking.browse(self.picking_with_uber_id.id)

        self.assertEqual(updated_picking.courier_lat, 34.0522)
        self.assertEqual(updated_picking.courier_lng, -118.2437)
        self.assertEqual(updated_picking.courier_name, 'Live Courier Updated')
        self.assertEqual(updated_picking.courier_phone, '+1 (555) 987-6543')
        self.assertEqual(updated_picking.tracking_url, 'http://uber.com/track/live-updated')

        self.assertIsNotNone(updated_picking.x_uber_pickup_eta)
        self.assertIsNotNone(updated_picking.x_uber_dropoff_eta)
        self.assertEqual(updated_picking.x_uber_pickup_eta.hour, 12)
        self.assertEqual(updated_picking.x_uber_dropoff_eta.minute, 30)

        messages = updated_picking.message_ids.mapped('body')
        self.assertFalse(any("Live Courier Updated" in m or "courier_update" in m.lower() for m in messages))

    def test_08_webhook_internal_error_returns_200(self):
        """Test that an internal error during processing still returns HTTP 200 OK to Uber."""
        _logger.info("Running test_08_webhook_internal_error_returns_200")
        payload = {
            "delivery_id": self.picking_with_uber_id.delivery_id,
            "kind": "event.delivery_status",
            "data": {
                "status": 123,
                "courier": {"name": "Error Test Courier"}
            },
            "created": "2023-07-06T05:09:07.173Z"
        }
        response_json = self._send_webhook_request(payload, 200)
        print(response_json)
        self.assertEqual(response_json['status'], 'acknowledged')
        self.assertIn('Webhook processed successfully', response_json['message'])

        # Replaced invalidate_cache() with env.cache.clear()
        self.env.cache.clear()

        reloaded_picking = self.Picking.browse(self.picking_with_uber_id.id)
        self.assertEqual(reloaded_picking.uber_delivery_workflow_state, False)
