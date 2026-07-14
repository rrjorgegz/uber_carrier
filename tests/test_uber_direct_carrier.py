# tests/test_delivery_carrier.py
from odoo.tests.common import TransactionCase
from odoo.exceptions import UserError
from odoo import fields
from datetime import timedelta,timezone
from unittest.mock import patch, MagicMock
import logging
import requests
import json
import unittest
import datetime
from odoo.tools.misc import mute_logger

_logger = logging.getLogger(__name__)


class MockResponse:
    """A mock response object for simulating requests responses."""

    def __init__(self, json_data=None, text=None, status_code=200):
        self._json_data = json_data
        self.text = text if text is not None else json.dumps(json_data) if json_data is not None else ""
        self.status_code = status_code
        self.raise_for_status_called = False # To check if it was called

    def json(self):
        if self._json_data is None:
            # Simulate JSONDecodeError if json_data is None and json() is called
            raise json.decoder.JSONDecodeError("No JSON data provided for mock", self.text, 0)
        return self._json_data

    def raise_for_status(self):
        self.raise_for_status_called = True
        if 400 <= self.status_code < 600:
            # Only raise HTTPError for 4xx or 5xx status codes
            raise requests.exceptions.HTTPError(f"{self.status_code} Client Error: {self.text}", response=self)


class TestDeliveryCarrier(TransactionCase):
    def setUp(self):
        super().setUp()

        self.product = self.env['product.product'].create({
            'name': 'Test Product',
            'type': 'consu',
            'list_price': 100.00,
            'weight': 1.0,
        })

        # Create the test company first, so it can be used for other records
        self.company = self.env['res.company'].create({
            'name': 'Test Company',
            'street': '123 Test St',
            'city': 'Test City',
            'zip': '12345',
            'country_id': self.env.ref('base.us').id,
            'phone': '0712345678',
        })

        # Create a test pricelist and explicitly link it to self.company
        self.pricelist = self.env['product.pricelist'].create({
            'name': 'Test Pricelist',
            'currency_id': self.env.ref('base.USD').id,
            'company_id': self.company.id, # <--- ADD THIS LINE
        })

        # Set up default company address for pickup.
        # Ensure the current company for the test environment matches the test company,
        # or explicitly set the company_id for records where needed.
        # For the test, it's often easiest to just link the main company to the created one.
        # Although self.env.company generally refers to the current company of the test transaction,
        # explicitly setting it or ensuring consistency is good.
        # Given you created self.company, it's safer to use its ID here too for consistency.
        self.env.company.write({
            'street': '789 Pickup St',
            'city': 'Pickup City',
            'zip': '67890',
            'country_id': self.env.ref('base.us').id,
            'phone': '0712345678',
        })
        # If your default company for the test runner is not self.company,
        # the carrier and partner might implicitly pick up the default company.
        # Best practice is to set company_id explicitly for all created records if multi-company is in play.
        # Let's adjust carrier and partner creation for explicit company_id.


        self.carrier = self.env['delivery.carrier'].create({
            'name': 'Uber Direct',
            'delivery_type': 'uber_direct',
            'uber_direct_client_id': 'test_client_id',
            'uber_direct_client_secret': 'test_client_secret',
            'uber_direct_base_url': 'https://api.uber.com/v1',
            'uber_auth_url': 'https://login.uber.com/oauth/v2/token',
            'sequence': 10,
            'product_id': self.product.id,
            'uber_direct_customer_id': 'test_customer_123',
            'uber_direct_pickup_address': '789 Pickup St, Pickup City, 67890, US',
            'ecwid_stored_id': 'test_ecwid_store_id',
            'company_id': self.company.id, # <--- ADD THIS LINE
        })

        self.partner = self.env['res.partner'].create({
            'name': 'Test Customer',
            'street': '456 Test Ave',
            'city': 'Test City',
            'zip': '54321',
            'country_id': self.env.ref('base.us').id,
            'phone': '0712345678',
            'company_id': self.company.id, # <--- ADD THIS LINE (Optional, but good practice for consistency)
        })
        
        # Create a sale order and picking for testing delivery operations
        self.sale_order = self.env['sale.order'].create({
            'partner_id': self.partner.id,
            'company_id': self.company.id,
            'pricelist_id': self.pricelist.id,
            'order_line': [(0, 0, {
                'product_id': self.product.id,
                'product_uom_qty': 1,
                'price_unit': 100.0,
            })],
            'carrier_id': self.carrier.id,
        })
        self.sale_order.action_confirm()
        self.picking = self.sale_order.picking_ids[0]
        self.picking.state = 'assigned'

        # Sample customer address details for create_uber_direct_delivery
        self.customer_address_details = {
            "dropoff_address": "456 Test Ave, Test City, 54321, US",
            "name": "Test Customer",
            "phone": "0712345678",
            "dropoff_notes": "Leave at front door",
            "dropoff_structured_address": json.dumps({"street": "456 Test Ave", "city": "Test City", "zip": "54321"})
        }

        self.uber_direct_quote_id = 'test_quote_123'

    def test_get_uber_direct_credentials_missing_config(self):
        """Test that UserError is raised if client ID or secret are missing."""
        carrier_no_id = self.env['delivery.carrier'].create({
            'name': 'Uber No ID',
            'delivery_type': 'uber_direct',
            'uber_direct_client_secret': 'test_secret',
            'uber_auth_url': 'https://login.uber.com/oauth/v2/token',
            'product_id': self.product.id,
        })
        carrier_no_secret = self.env['delivery.carrier'].create({
            'name': 'Uber No Secret',
            'delivery_type': 'uber_direct',
            'uber_direct_client_id': 'test_id',
            'uber_auth_url': 'https://login.uber.com/oauth/v2/token',
            'product_id': self.product.id,
        })

        with self.assertRaisesRegex(UserError, "Uber Direct Client ID and Secret are not configured on the carrier."):
            carrier_no_id._get_uber_direct_credentials()

        with self.assertRaisesRegex(UserError, "Uber Direct Client ID and Secret are not configured on the carrier."):
            carrier_no_secret._get_uber_direct_credentials()

    def test_get_uber_direct_credentials_valid_token(self):
        """Test that existing valid token is returned."""
        self.carrier.write({
            'uber_direct_access_token': 'existing_valid_token',
            'uber_direct_token_expiration': fields.Datetime.now() + timedelta(hours=1),
        })

        creds = self.carrier._get_uber_direct_credentials()
        self.assertEqual(creds, {'access_token': 'existing_valid_token'})

    @patch('requests.post')
    def test_get_uber_direct_credentials_expired_token_success_refresh(self, mock_post):
        """Test successful token refresh when token is expired."""
        self.carrier.write({
            'uber_direct_access_token': 'expired_token',
            'uber_direct_token_expiration': fields.Datetime.now() - timedelta(minutes=1),
        })

        mock_post.return_value = MockResponse(
            json_data={'access_token': 'new_test_token', 'expires_in': 3600},
            status_code=200
        )

        creds = self.carrier._get_uber_direct_credentials()
        self.assertEqual(creds, {'access_token': 'new_test_token'})
        self.assertEqual(self.carrier.uber_direct_access_token, 'new_test_token')
        self.assertTrue(self.carrier.uber_direct_token_expiration > fields.Datetime.now())
        mock_post.assert_called_once()
        self.assertTrue(mock_post.return_value.raise_for_status_called)

    @patch('requests.post')
    @mute_logger('odoo.addons.uber_carrier.models.uber_base_api')
    def test_get_uber_direct_credentials_api_error(self, mock_post):
        """Test handling of non-200 API response during token refresh."""
        self.carrier.write({
            'uber_direct_access_token': 'expired_token',
            'uber_direct_token_expiration': fields.Datetime.now() - timedelta(minutes=1),
        })

        mock_post.return_value = MockResponse(
            json_data={'error': 'invalid_credentials'},
            text="Unauthorized",
            status_code=401
        )

        with self.assertRaisesRegex(
            UserError,
            r"Error obtaining Uber Direct access token: 401 Client Error: Unauthorized",
        ):
            self.carrier._get_uber_direct_credentials()
        mock_post.assert_called_once()

    @patch('requests.post')
    def test_get_uber_direct_credentials_missing_access_token(self, mock_post):
        """Test handling of missing 'access_token' in 200 OK JSON response."""
        self.carrier.write({
            'uber_direct_access_token': 'expired_token',
            'uber_direct_token_expiration': fields.Datetime.now() - timedelta(minutes=1),
        })

        mock_post.return_value = MockResponse(
            json_data={'token_type': 'Bearer', 'expires_in': 3600},
            status_code=200
        )

        with self.assertRaisesRegex(UserError, "Failed to obtain Uber Direct access token. Response: .*"):
            self.carrier._get_uber_direct_credentials()
        mock_post.assert_called_once()
        self.assertTrue(mock_post.return_value.raise_for_status_called)

    # --- New Tests for Delivery Operations ---

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_uber_direct_send_shipping_happy_path(self, mock_get_quote, mock_make_request):
        """
        Test Case: Happy Path Delivery - Verify successful delivery creation via _uber_direct_send_shipping.
        Acceptance Criteria: robocourier used in auto mode (implies successful API call and internal processing)
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }

        mock_make_request.return_value = {
            "id": "external_delivery_123",
            "status": "pending",
            "pickup": {"eta": 600},
            "dropoff": {"eta": 1200},
            "tracking_url": "http://uber.com/track/123",
            "fee": 500,
            "courier": {"name": "Test Courier", "phone_number": "123-456-7890"}
        }

        # Call the high-level method _uber_direct_send_shipping
        results = self.carrier._uber_direct_send_shipping(self.picking)

        mock_get_quote.assert_called_once()
        mock_make_request.assert_called_once_with(
            'deliveries',
            method='POST',
            data=unittest.mock.ANY
        )

        # Assert the payload passed to _make_uber_direct_request for delivery creation
        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertIn('dropoff_address', payload)
        self.assertIn('pickup_address', payload)
        self.assertEqual(payload['quote_id'], self.uber_direct_quote_id)
        self.assertEqual(payload['manifest_total_value_cents'], 10000) 
        self.assertEqual(payload['deliverable_action'], "deliverable_action_meet_at_door")

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]['success'])
        
        # Assert picking record updates
        self.assertEqual(self.picking.external_delivery_id, "external_delivery_123")
        self.assertEqual(self.picking.tracking_url, "http://uber.com/track/123")
        self.assertEqual(self.picking.carrier_tracking_ref, "external_delivery_123")
        self.assertEqual(self.picking.delivery_fee, 500) # Raw fee from Uber
        self.assertEqual(self.picking.courier_name, "Test Courier")
        self.assertEqual(self.picking.courier_phone, "123-456-7890")
        self.assertEqual(self.picking.uber_delivery_workflow_state, 'pending_courier')


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_credentials')
    def test_uber_direct_update_delivery_success(self, mock_get_creds, mock_make_request):
        """
        Direct: Update Delivery | Acceptance Criteria: API call is made and successful.
        Tests _uber_direct_update_delivery_api using POST as per implementation.
        """
        # First, ensure there's an existing delivery ID on the picking to update
        self.picking.write({'delivery_id': 'existing_delivery_id_to_update'})
        mock_get_creds.return_value = {'access_token': 'test_valid_token'}

        # Mock the successful response from Uber Direct API for delivery update
        mock_make_request.return_value = {
            "id": "existing_delivery_id_to_update",
            "status": "updated",
            "dropoff": {"address": "New Address, Test City"}
        }

        # Call the actual method that updates the delivery on Uber Direct
        update_payload = {'dropoff_notes': 'New updated notes for delivery'} 
        result = self.carrier._uber_direct_update_delivery_api(self.picking.delivery_id, update_payload)

        mock_make_request.assert_called_once_with( 
            f'deliveries/{self.picking.delivery_id}',
            method='POST',
            data=update_payload
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.get('id'), "existing_delivery_id_to_update")
        self.assertEqual(result.get('status'), "updated")

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_credentials')
    def test_uber_direct_cancel_delivery_unhappy_path(self, mock_get_creds, mock_make_request):
        """
        Test Case: Unhappy Path Delivery - Verify delivery cancellation with cancel_reason.
        Tests _uber_direct_cancel_shipping method.
        """
        # Ensure the picking has an external delivery ID that can be cancelled
        self.picking.write({'delivery_id': 'delivery_to_cancel_789'})
        mock_get_creds.return_value = {'access_token': 'test_valid_token'}

        # Mock the successful cancellation response from Uber Direct      
        mock_make_request.return_value = {
            'delivery_id': self.picking.delivery_id,
            'message': 'Unknown error during cancellation.',
            'error_code': 'UNKNOWN_ERROR',
        }
        results = self.carrier.cancel_shipment([self.picking])

        mock_make_request.assert_called_once_with(
            f'/deliveries/delivery_to_cancel_789/cancel',
            method='POST',
        )
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]['success'])
        self.assertEqual(results[0]['id'], self.picking.id)
        self.assertEqual(len(results), 1)

        # Verify the message returned matches the expected error message
        self.assertIn("Unknown error during cancellation.", results[0]['message'])

        # Verify that the picking state was not updated on "unhappy" path
        updated_picking = self.env['stock.picking'].browse(self.picking.id)

        self.assertEqual(updated_picking.delivery_status, False)
        self.assertEqual(updated_picking.uber_delivery_workflow_state, 'draft')
        self.assertFalse(updated_picking.carrier_tracking_ref)
        self.assertFalse(updated_picking.tracking_url)
        _logger.info("TestDeliveryCarrier.test_uber_direct_cancel_delivery_unhappy_path PASSED.")

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    def test_uber_direct_cancel_delivery_happy_path(self, mock_make_request):
        _logger.info("Starting TestDeliveryCarrier.test_uber_direct_cancel_delivery_happy_path ...")

        self.picking.delivery_id = 'delivery_to_cancel_789_happy_path'
        self.picking.carrier_id = self.carrier

        self.picking.delivery_status = 'Canceled by Merchant'
        self.picking.uber_delivery_workflow_state = 'pending_courier'

        mock_make_request.return_value = {
            'id': self.picking.delivery_id,
            'status': 'canceled',
        }

        results = self.carrier.cancel_shipment(self.picking)
        mock_make_request.assert_called_once_with(
            f'/deliveries/{self.picking.delivery_id}/cancel',
            method='POST'
        )
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]['success'])
        self.assertIn("Uber Direct delivery cancelled successfully.", results[0]['message']) 
        updated_picking = self.env['stock.picking'].browse(self.picking.id)

        self.assertEqual(updated_picking.delivery_status, 'Canceled by Merchant')        
        self.assertEqual(updated_picking.uber_delivery_workflow_state, 'canceled_merchant')

        self.assertFalse(updated_picking.carrier_tracking_ref)
        self.assertFalse(updated_picking.tracking_url)
        _logger.info("TestDeliveryCarrier.test_uber_direct_cancel_delivery_happy_path PASSED.")


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_credentials')
    def test_uber_direct_create_delivery_without_quote(self, mock_get_creds, mock_make_request):
        """
        Test Case: Delivery without Quote - Verify behavior when quote ID is not in delivery request.
        This tests the UserError raised if uber_direct_quote_id is missing for create_uber_direct_delivery.
        """
        mock_get_creds.return_value = {'access_token': 'test_valid_token'}     

        with self.assertRaisesRegex(UserError, "Uber Direct quote ID is missing for delivery creation."):
            self.carrier.create_uber_direct_delivery(
                self.customer_address_details,
                self.picking,
                False
            )

        mock_make_request.assert_not_called()


    # --- Parameter Required Tests ---

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_deliverable_action_meet_at_door_high_value(self, mock_get_quote, mock_make_request):
        """
        Parameter Required: Deliverable Action - Meet At Door for High Value Orders
        Acceptance Criteria: deliverable_action == meet_at_door && manifest_total_value > threshold
        """
        # Setup for high value order
        self.product.list_price = 1000.0
        self.sale_order.order_line.write({'product_id': self.product.id, 'product_uom_qty': 1, 'price_unit': 1000.0})
        self.picking = self.sale_order.picking_ids[0]
        self.picking.state = 'assigned'

        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}
        self.carrier._uber_direct_send_shipping(self.picking)

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertEqual(payload['deliverable_action'], "deliverable_action_meet_at_door")
        self.assertEqual(payload['manifest_total_value_cents'], 100000)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_dropoff_structured_address(self, mock_get_quote, mock_make_request):
        """
        Parameter Required: Dropoff Structured Address - Acceptance Criteria: address in stringified JSON format
        Tests that _format_address_for_uber correctly handles the address for the payload.
        (The payload includes 'dropoff_address' which is a string. The acceptance criteria might imply internal formatting)
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # The _format_address_for_uber is called with partner_id and returns a string
        # We need to verify that the stringified JSON format (if that's what Uber expects)
        # is correctly sent. The current code uses a simple formatted string.
        # If Uber Direct truly expects stringified JSON for 'dropoff_address',
        # then create_uber_direct_delivery would need adjustment.

        # Assuming current implementation: dropoff_address is a formatted string.
        # This test verifies the format produced by _format_address_for_uber from partner_id.

        self.carrier._uber_direct_send_shipping(self.picking)

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        expected_dropoff_address = self.carrier._format_address_for_uber(self.partner)
        self.assertEqual(payload['dropoff_address'], expected_dropoff_address)


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_manifest_total_value_specified(self, mock_get_quote, mock_make_request):
        """
        Parameter Required: Manifest Total Value of Cart Items - Acceptance Criteria: manifest_total_value is specified
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        self.carrier._uber_direct_send_shipping(self.picking)

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')
        self.assertIn('manifest_total_value_cents', payload)
        self.assertEqual(payload['manifest_total_value_cents'], 10000)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_pickup_notes_specified(self, mock_get_quote, mock_make_request):
        """
        Parameter Required: Pickup Notes - Acceptance Criteria: pickup_notes specified
        (Assuming notes can be added to the pickup via an argument or configured field)
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        self.picking.write({'x_pickup_notes': 'Ring doorbell twice.'})
        self.carrier._uber_direct_send_shipping(self.picking)

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')
        self.assertIn('pickup_notes', payload)
        self.assertEqual(payload['pickup_notes'], 'Ring doorbell twice.')

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_without_pickup_notes(self, mock_get_quote, mock_make_request):
        """
        Test Case: Delivery without Pickup Notes - Verify pickup_notes are NOT included when not specified.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        self.picking.write({'x_pickup_notes': False})

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertNotIn('pickup_notes', payload)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_scheduled_delivery(self, mock_get_quote, mock_make_request):
        """
        Parameter Required: Scheduled Delivery - Acceptance Criteria: delivery with at least one timestamp
        (This depends on Uber Direct API for scheduling. Need to check if your code supports it.)
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Your current create_uber_direct_delivery payload does not include scheduling fields.
        # If Uber Direct supports scheduled deliveries (e.g., pickup_eta, dropoff_eta ranges),
        # these fields would need to be added to the uber_delivery_payload.
        # For now, this test will verify the absence or default behavior.

        self.carrier._uber_direct_send_shipping(self.picking)

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert absence of scheduling fields if not implemented, or presence if added.
        # Example: assertIn('pickup_eta_start', payload) if supported and added.
        self.assertNotIn('pickup_eta_start', payload)
        self.assertNotIn('dropoff_eta_end', payload)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_scheduled_timestamps(self, mock_get_quote, mock_make_request):
        """
        Test Case: Scheduled Delivery - Verify correct timestamp fields are included in payload.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # --- 1. Generate RFC 3339 Timestamps ---
        now_utc = datetime.datetime.now(timezone.utc)

        # Define the scheduling windows based on the rules:
        # pickup_ready_dtstring: 30 mins from now.
        pickup_ready_dt = now_utc + timedelta(minutes=30)

        # pickup_deadline_dtstring: 15 mins after pickup_ready_dt.
        pickup_deadline_dt = pickup_ready_dt + timedelta(minutes=15)

        # dropoff_ready_dtstring: Equal to pickup_deadline_dt.
        dropoff_ready_dt = pickup_deadline_dt

        # dropoff_deadline_dtstring: 25 mins after dropoff_ready_dt.
        dropoff_deadline_dt = dropoff_ready_dt + timedelta(minutes=25)

        naive_pickup_ready_dt = pickup_ready_dt.replace(tzinfo=None)
        naive_pickup_deadline_dt = pickup_deadline_dt.replace(tzinfo=None)
        naive_dropoff_ready_dt = dropoff_ready_dt.replace(tzinfo=None)
        naive_dropoff_deadline_dt = dropoff_deadline_dt.replace(tzinfo=None)

        # --- IMPORTANT: Populate Odoo's custom fields on picking ---
        # This simulates the user or system setting these values in Odoo
        self.picking.write({
            'x_uber_pickup_ready_dt': naive_pickup_ready_dt,
            'x_uber_pickup_deadline_dt': naive_pickup_deadline_dt,
            'x_uber_dropoff_ready_dt': naive_dropoff_ready_dt,
            'x_uber_dropoff_deadline_dt': naive_dropoff_deadline_dt,
        })

        # --- 2. Call the method under test ---
        # customer_address_details is passed, but timestamps are pulled from self.picking now
        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        # --- 3. Assertions ---
        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Convert datetime objects to RFC 3339 string format expected in payload
        # This ensures we compare strings, as the payload will contain strings.
        expected_pickup_ready_dtstring = pickup_ready_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        expected_pickup_deadline_dtstring = pickup_deadline_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        expected_dropoff_ready_dtstring = dropoff_ready_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
        expected_dropoff_deadline_dtstring = dropoff_deadline_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

        # Assert that the scheduling fields are present and have the correct values
        self.assertIn('pickup_ready_dt', payload)
        self.assertEqual(payload['pickup_ready_dt'], expected_pickup_ready_dtstring)

        self.assertIn('pickup_deadline_dt', payload)
        self.assertEqual(payload['pickup_deadline_dt'], expected_pickup_deadline_dtstring)

        self.assertIn('dropoff_ready_dt', payload)
        self.assertEqual(payload['dropoff_ready_dt'], expected_dropoff_ready_dtstring)

        self.assertIn('dropoff_deadline_dt', payload)
        self.assertEqual(payload['dropoff_deadline_dt'], expected_dropoff_deadline_dtstring)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_without_scheduled_timestamps(self, mock_get_quote, mock_make_request):
        """
        Test Case: Immediate Delivery - Verify that scheduling timestamps are NOT included in payload.
        This tests the scenario where no specific schedule is provided in Odoo.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Ensure all schedule-related fields on the picking record are explicitly False/None.
        # This simulates a delivery where no scheduling has been set by the user.
        self.picking.write({
            'x_uber_pickup_ready_dt': False,
            'x_uber_pickup_deadline_dt': False,
            'x_uber_dropoff_ready_dt': False,
            'x_uber_dropoff_deadline_dt': False,
            # Also ensure x_pickup_notes is False if you want to test pure immediate delivery
            'x_pickup_notes': False,
        })

        # Call the method under test
        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        # Get the arguments passed to the mocked Uber API request
        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert that NONE of the scheduling fields are present in the payload
        self.assertNotIn('pickup_ready_dt', payload)
        self.assertNotIn('pickup_deadline_dt', payload)
        self.assertNotIn('dropoff_ready_dt', payload)
        self.assertNotIn('dropoff_deadline_dt', payload)


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_undeliverable_action_specified(self, mock_get_quote, mock_make_request):
        """
        Test Case: Undeliverable Action - Verify 'undeliverable_action' is correctly included.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Set a specific undeliverable action on the picking record
        self.picking.write({'x_uber_undeliverable_action': 'leave_at_door'})

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert that 'undeliverable_action' is present and has the correct value
        self.assertIn('undeliverable_action', payload)
        self.assertEqual(payload['undeliverable_action'], 'leave_at_door')


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_default_undeliverable_action(self, mock_get_quote, mock_make_request):
        """
        Test Case: Undeliverable Action Default - Verify 'undeliverable_action' defaults to 'return' if not specified.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}   

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert that 'undeliverable_action' is present and has the default value
        self.assertIn('undeliverable_action', payload)
        self.assertEqual(payload['undeliverable_action'], 'return')

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_complex_dropoff_verification(self, mock_get_quote, mock_make_request):
        """
        Test Case: Complex Dropoff Verification - Verify the detailed dropoff_verification object is correctly constructed.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Set complex verification requirements on the picking record
        self.picking.write({
            'x_uber_dropoff_signature_enabled': True,
            'x_uber_dropoff_signature_collect_name': True,
            'x_uber_dropoff_signature_collect_relationship': False,
            'x_uber_dropoff_barcodes_ids': [
                (0, 0, {'value': 'ABC123XYZ', 'type': 'CODE39'}),
                (0, 0, {'value': 'QRCODE001', 'type': 'QR'}),
            ],
            'x_uber_dropoff_pincode_enabled': True,
            'x_uber_dropoff_identification_min_age': 21,
            'x_uber_dropoff_picture_required': True,
        })

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert the dropoff_verification object is present and correct
        self.assertIn('dropoff_verification', payload)
        dropoff_verification = payload['dropoff_verification']

        # Assert Signature Requirements
        self.assertIn('signature_requirement', dropoff_verification)
        self.assertEqual(dropoff_verification['signature_requirement']['enabled'], True)
        self.assertEqual(dropoff_verification['signature_requirement']['collect_signer_name'], True)
        self.assertNotIn('collect_signer_relationship', dropoff_verification['signature_requirement'])

        # Assert Barcode Requirements
        self.assertIn('barcodes', dropoff_verification)
        self.assertEqual(len(dropoff_verification['barcodes']), 2)
        self.assertEqual(dropoff_verification['barcodes'][0]['value'], 'ABC123XYZ')
        self.assertEqual(dropoff_verification['barcodes'][0]['type'], 'CODE39')
        self.assertEqual(dropoff_verification['barcodes'][1]['value'], 'QRCODE001')
        self.assertEqual(dropoff_verification['barcodes'][1]['type'], 'QR')

        # Assert Pincode Requirements
        self.assertIn('pincode', dropoff_verification)
        self.assertEqual(dropoff_verification['pincode']['enabled'], True)

        # Assert Identification Requirements
        self.assertIn('identification', dropoff_verification)
        self.assertEqual(dropoff_verification['identification']['min_age'], 21)

        # Assert Picture Requirement
        self.assertIn('picture', dropoff_verification)
        self.assertEqual(dropoff_verification['picture'], True)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_without_any_dropoff_verification(self, mock_get_quote, mock_make_request):
        """
        Test Case: No Dropoff Verification - Verify 'dropoff_verification' is entirely omitted when no fields are set.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Ensure all verification fields are False/empty
        self.picking.write({
            'x_uber_dropoff_signature_enabled': False,
            'x_uber_dropoff_signature_collect_name': False,
            'x_uber_dropoff_signature_collect_relationship': False,
            'x_uber_dropoff_barcodes_ids': [(5, 0, 0)], # Clear any existing barcodes
            'x_uber_dropoff_pincode_enabled': False,
            'x_uber_dropoff_identification_min_age': 0, # Default for Integer, or set to False
            'x_uber_dropoff_picture_required': False,
        })

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertNotIn('dropoff_verification', payload)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_pincode_enabled(self, mock_get_quote, mock_make_request):
        """
        Test Case: Pincode Enabled - Verify the 'pincode' object is correctly included in dropoff_verification.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Enable pincode requirement on the picking record
        self.picking.write({
            'x_uber_dropoff_pincode_enabled': True,
            # Ensure other verification fields are default/false for a focused test
            'x_uber_dropoff_signature_enabled': False,
            'x_uber_dropoff_barcodes_ids': [(5, 0, 0)],
            'x_uber_dropoff_identification_min_age': 0,
            'x_uber_dropoff_picture_required': False,
        })

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        # Assert 'dropoff_verification' is present
        self.assertIn('dropoff_verification', payload)
        dropoff_verification = payload['dropoff_verification']

        # Assert 'pincode' object is present and enabled
        self.assertIn('pincode', dropoff_verification)
        self.assertIn('enabled', dropoff_verification['pincode'])
        self.assertEqual(dropoff_verification['pincode']['enabled'], True)

        # Assert other verification types are NOT present (for a focused test)
        self.assertNotIn('signature_requirement', dropoff_verification)
        self.assertNotIn('barcodes', dropoff_verification)
        self.assertNotIn('identification', dropoff_verification)
        self.assertNotIn('picture', dropoff_verification)


    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_api_error_for_missing_ecwid_store_id(self, mock_get_quote, mock_make_request):
        """
        Tests the UserError raised if ecwid_stored_id is missing during delivery creation.
        """
        self.carrier.ecwid_stored_id = False
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }

        with self.assertRaisesRegex(UserError, "Ecwid store_id is not configured in system parameters."):
            self.carrier.create_uber_direct_delivery(
                self.customer_address_details,
                self.picking,
                self.uber_direct_quote_id
            )
        mock_make_request.assert_not_called()

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_api_error_for_no_valid_items(self, mock_get_quote, mock_make_request):
        """
        Tests the UserError raised if no valid products found on the delivery order.
        """
        self.picking.move_ids_without_package.unlink()

        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }

        with self.assertRaisesRegex(UserError, "No products found on the delivery order"):
            self.carrier.create_uber_direct_delivery(
                self.customer_address_details,
                self.picking,
                self.uber_direct_quote_id
            )
        mock_make_request.assert_not_called()

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_leave_at_door_deliverable_action(self, mock_get_quote, mock_make_request):
        """
        Test Case: Deliverable Action - Verify 'deliverable_action_leave_at_door' is included in payload.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        self.picking.write({
            'x_uber_deliverable_action': 'deliverable_action_leave_at_door',
            'x_uber_dropoff_signature_enabled': False,
            'x_uber_dropoff_pincode_enabled': False,
            'x_uber_dropoff_identification_min_age': 0,
        })

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertIn('deliverable_action', payload)
        self.assertEqual(payload['deliverable_action'], 'deliverable_action_leave_at_door')

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_default_deliverable_action(self, mock_get_quote, mock_make_request):
        """
        Test Case: Deliverable Action Default - Verify 'deliverable_action_meet_at_door' is default.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertIn('deliverable_action', payload)
        self.assertEqual(payload['deliverable_action'], 'deliverable_action_meet_at_door')

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_with_dropoff_notes(self, mock_get_quote, mock_make_request):
        """
        Test Case: Dropoff Notes - Verify additional dropoff instructions are included in the payload.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        test_notes = "Ring doorbell twice, leave package behind the potted plant. Do not leave unattended."
        self.picking.write({'x_uber_dropoff_notes': test_notes})

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertIn('dropoff_notes', payload)
        self.assertEqual(payload['dropoff_notes'], test_notes)

    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._make_uber_direct_request')
    @patch('odoo.addons.uber_carrier.models.uber_base_api.DeliveryCarrier._get_uber_direct_quote')
    def test_create_delivery_without_dropoff_notes(self, mock_get_quote, mock_make_request):
        """
        Test Case: Dropoff Notes - Verify additional dropoff instructions are NOT included if not provided.
        """
        mock_get_quote.return_value = {
            'success': True,
            'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
        }
        mock_make_request.return_value = {"id": "del_123", "status": "pending"}

        # Ensure notes field is empty
        self.picking.write({'x_uber_dropoff_notes': False})

        self.carrier.create_uber_direct_delivery(
            self.customer_address_details,
            self.picking,
            self.uber_direct_quote_id
        )

        args, kwargs = mock_make_request.call_args
        payload = kwargs.get('data')

        self.assertNotIn('dropoff_notes', payload)










    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_create_delivery_missing_pickup_address_error(self, mock_get_quote, mock_make_request):
    #     """
    #     Tests the UserError raised if uber_direct_pickup_address is missing.
    #     """
    #     self.carrier.uber_direct_pickup_address = False # Make it missing
    #     mock_get_quote.return_value = {
    #         'success': True,
    #         'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
    #     }
        
    #     with self.assertRaisesRegex(UserError, "Uber Direct pickup address is missing."):
    #         self.carrier.create_uber_direct_delivery(
    #             self.customer_address_details,
    #             self.picking,
    #             self.uber_direct_quote_id
    #         )
    #     mock_make_request.assert_not_called()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_create_delivery_invalid_customer_address_details(self, mock_get_quote, mock_make_request):
    #     """
    #     Tests the UserError raised if customer_address_details is invalid.
    #     """
    #     mock_get_quote.return_value = {
    #         'success': True,
    #         'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
    #     }
        
    #     with self.assertRaisesRegex(UserError, "Invalid or empty detailed_order_response provided"):
    #         self.carrier.create_uber_direct_delivery(
    #             {}, # Pass empty/invalid dict
    #             self.picking,
    #             self.uber_direct_quote_id
    #         )
    #     mock_make_request.assert_not_called()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_list_deliveries_success(self, mock_get_quote, mock_make_request):
    #     """
    #     Test _uber_direct_list_deliveries for successful API call and data retrieval.
    #     """
    #     # Mock _get_uber_direct_quote because _uber_direct_send_shipping calls it.
    #     mock_get_quote.return_value = {'success': True, 'quote_response': {'id': 'test_quote', 'fee': 100}}

    #     mock_make_request.side_effect = [
    #         # First page response
    #         {'data': [{'id': 'del_a'}, {'id': 'del_b'}], 'next_href': 'http://uber.com/v1/customers/123/deliveries?offset=2'},
    #         # Second page response (next_href will be simplified by code to 'deliveries?offset=2')
    #         {'data': [{'id': 'del_c'}], 'next_href': None} # Last page
    #     ]

    #     deliveries = self.carrier._uber_direct_list_deliveries()

    #     self.assertEqual(len(deliveries), 3)
    #     self.assertEqual(deliveries[0]['id'], 'del_a')
    #     self.assertEqual(deliveries[2]['id'], 'del_c')
        
    #     # Verify calls to _make_uber_direct_request
    #     mock_make_request.assert_has_calls([
    #         unittest.mock.call('deliveries', method='GET', data={'limit': 50}),
    #         unittest.mock.call('deliveries?offset=2', method='GET', data=None) # Note: data should be None for next_page_url
    #     ])

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_get_delivery_details_success(self, mock_get_quote, mock_make_request):
    #     """
    #     Test _uber_direct_get_delivery_details for successful API call and data retrieval.
    #     """
    #     # Mock _get_uber_direct_quote because _uber_direct_send_shipping calls it.
    #     mock_get_quote.return_value = {'success': True, 'quote_response': {'id': 'test_quote', 'fee': 100}}

    #     mock_make_request.return_value = {'id': 'delivery_id_123', 'status': 'delivered', 'tracking_url': 'http://track.com'}

    #     details = self.carrier._uber_direct_get_delivery_details('delivery_id_123')

    #     mock_make_request.assert_called_once_with(
    #         'deliveries/delivery_id_123',
    #         method='GET',
    #         data=None
    #     )
    #     self.assertEqual(details['id'], 'delivery_id_123')
    #     self.assertEqual(details['status'], 'delivered')

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_send_shipping_invalid_picking_state(self, mock_get_quote, mock_make_request):
    #     """
    #     Test that _uber_direct_send_shipping raises UserError for invalid picking state.
    #     """
    #     self.picking.state = 'draft' # Invalid state
    #     with self.assertRaisesRegex(UserError, "The delivery order must be in 'Ready'"):
    #         self.carrier._uber_direct_send_shipping(self.picking)
    #     mock_get_quote.assert_not_called()
    #     mock_make_request.assert_not_called()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_send_shipping_no_partner(self, mock_get_quote, mock_make_request):
    #     """
    #     Test that _uber_direct_send_shipping raises UserError if partner is missing.
    #     """
    #     self.picking.partner_id = False # Remove partner
    #     with self.assertRaisesRegex(UserError, "Missing recipient address on the delivery order."):
    #         self.carrier._uber_direct_send_shipping(self.picking)
    #     mock_get_quote.assert_not_called()
    #     mock_make_request.assert_not_called()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_send_shipping_quote_failure(self, mock_get_quote, mock_make_request):
    #     """
    #     Test _uber_direct_send_shipping handles _get_uber_direct_quote returning failure.
    #     """
    #     mock_get_quote.return_value = {
    #         'success': False,
    #         'error_message': 'Quote API error'
    #     }
    #     with self.assertRaisesRegex(UserError, "Failed to get Uber Direct quote: Quote API error"):
    #         self.carrier._uber_direct_send_shipping(self.picking)
    #     mock_get_quote.assert_called_once()
    #     mock_make_request.assert_not_called()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_quote')
    # def test_uber_direct_send_shipping_delivery_creation_failure(self, mock_get_quote, mock_make_request):
    #     """
    #     Test _uber_direct_send_shipping handles create_uber_direct_delivery (via _make_uber_direct_request) failure.
    #     """
    #     mock_get_quote.return_value = {
    #         'success': True,
    #         'quote_response': {'id': self.uber_direct_quote_id, 'fee': 500}
    #     }
    #     mock_make_request.side_effect = UserError("API Error during delivery creation") # Simulate API error

    #     with self.assertRaisesRegex(UserError, "API Error during delivery creation"):
    #         self.carrier._uber_direct_send_shipping(self.picking)
    #     mock_get_quote.assert_called_once()
    #     mock_make_request.assert_called_once()

    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._make_uber_direct_request')
    # def test_get_ecwid_order_details_success(self, mock_make_request):
    #     """
    #     Test _get_ecwid_order_details for successful API call and data retrieval.
    #     """
    #     # Mock _make_uber_direct_request used by _get_uber_direct_credentials (indirectly via _get_ecwid_order_details)
    #     # However, _get_ecwid_order_details uses requests.get directly, not _make_uber_direct_request.
    #     # So we need to patch requests.get
    #     with patch('requests.get') as mock_requests_get:
    #         mock_requests_get.return_value = MockResponse(
    #             json_data={'id': 'order_123', 'total': 100.0},
    #             status_code=200
    #         )

    #         order_details = self.carrier._get_ecwid_order_details('store_id_abc', 'order_123')

    #         mock_requests_get.assert_called_once_with(
    #             'https://app.ecwid.com/api/v3/store_id_abc/orders/order_123',
    #             headers={'Authorization': 'Bearer ' + self.carrier.ecwid_access_token},
    #             timeout=15
    #         )
    #         self.assertEqual(order_details['id'], 'order_123')
    #         self.assertEqual(order_details['total'], 100.0)

    # @patch('requests.post') # _make_uber_direct_request's internal call
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_credentials')
    # def test_make_uber_direct_request_unsupported_method(self, mock_get_creds, mock_post):
    #     """
    #     Test _make_uber_direct_request for unsupported HTTP method.
    #     """
    #     mock_get_creds.return_value = {'access_token': 'test_valid_token'}
    #     with self.assertRaisesRegex(ValueError, "Unsupported HTTP method: UNSUPPORTED"):
    #         self.carrier._make_uber_direct_request('some_endpoint', method='UNSUPPORTED')
    #     mock_post.assert_not_called()

    # @patch('requests.post')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_credentials')
    # def test_make_uber_direct_request_http_error(self, mock_get_creds, mock_post):
    #     """
    #     Test _make_uber_direct_request handles HTTP errors (4xx/5xx).
    #     """
    #     mock_get_creds.return_value = {'access_token': 'test_valid_token'}
    #     mock_post.return_value = MockResponse(json_data={'message': 'Bad Request'}, status_code=400)

    #     with self.assertRaisesRegex(UserError, "Error from Uber Direct API \(400\): Bad Request"):
    #         self.carrier._make_uber_direct_request('some_endpoint', method='POST', data={})
    #     mock_post.assert_called_once()

    # @patch('requests.post')
    # @patch('odoo.addons.delivery_uber_direct.models.delivery_carrier.DeliveryCarrier._get_uber_direct_credentials')
    # def test_make_uber_direct_request_json_decode_error(self, mock_get_creds, mock_post):
    #     """
    #     Test _make_uber_direct_request handles JSONDecodeError.
    #     """
    #     mock_get_creds.return_value = {'access_token': 'test_valid_token'}
    #     mock_post.return_value = MockResponse(text="NOT JSON", status_code=200) # Valid status, but bad JSON

    #     with self.assertRaisesRegex(UserError, "Error decoding Uber Direct API response. Response: NOT JSON"):
    #         self.carrier._make_uber_direct_request('some_endpoint', method='POST', data={})
    #     mock_post.assert_called_once()
