# -*- coding: utf-8 -*-
from odoo.http import request, Controller, Response
import base64
import json
import os
import logging
import secrets
from odoo import http
import re
from odoo.tools.misc import file_path
from odoo.exceptions import UserError
from markupsafe import Markup
from datetime import datetime
import pytz


_logger = logging.getLogger(__name__)


try:
    from dateutil import parser
except ImportError:
    parser = None
    _logger.warning("Python 'dateutil' library not found. Install it for robust datetime parsing: pip install python-dateutil")


class EcwidUberDirectController(Controller):

    @http.route('/api/uber_direct/quote', type='http', auth='public', methods=['POST'], csrf=False)
    def handle_ecwid_shipping_webhook(self):
        """
        Handles incoming POST requests from Ecwid for shipping rate calculation.
        This endpoint expects a JSON payload.
        """
        _logger.info("Received Ecwid shipping webhook request.")

        try:
            data = json.loads(request.httprequest.data.decode('utf-8'))      

            _logger.info("Ecwid webhook payload: %s", json.dumps(data, indent=2))

            # --- Start: Ecwid Address Validation in Controller ---
            cart_data = data.get('cart', {})
            shipping_address_ecwid = cart_data.get('shippingAddress', {})

            if not shipping_address_ecwid:
                _logger.info("Ecwid Quote (Uber): No shipping address provided. Returning empty options.")
                return Response(json.dumps({"shippingOptions": []}), headers={'Content-Type': 'application/json'}, status=200)

            required_fields = ['street', 'city']
            missing_fields = [f for f in required_fields if not shipping_address_ecwid.get(f)]

            if missing_fields:
                _logger.info(
                    "Ecwid Quote (Uber): Address incomplete in controller. Missing: %s. Returning empty options.",
                    ', '.join(missing_fields)
                )
                return Response(json.dumps({"shippingOptions": []}), headers={'Content-Type': 'application/json'}, status=200)
            # --- End: Ecwid Address Validation in Controller ---

            uber_carrier = request.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)

            if not uber_carrier:
                error_message = "Uber Direct delivery carrier is not configured in Odoo."
                _logger.warning(error_message)
                return Response(
                    json.dumps({"error": {"message": error_message}}),
                    headers={'Content-Type': 'application/json'},
                    status=400
                )

            # Call the carrier's helper method to get the Uber Direct quote
            quote_result = uber_carrier._get_ecwdi_direct_quote(
                shipping_address_ecwid

            )

            # Construct the response for Ecwid
            response_payload = {}
            status_code = 200

            if not quote_result['success']:
                _logger.info("Uber Direct quote failed. Reason: %s", quote_result.get('error_message'))
                response_payload = {"shippingOptions": []}
                status_code = 200
            else:

                # business_hours = {
                #         "MON": [["09:00", "17:00"]],
                #         "TUE": [["09:00", "17:00"]],
                #         "WED": [["09:00", "17:00"]],
                #         "THU": [["09:00", "17:00"]],
                #         "FRI": [["09:00", "17:00"]]
                #         }

                # "businessHours": business_hours,
                # "scheduled": True,
                # "fulfilmentType": "DELIVERY"

                response_payload = {
                    "shippingOptions": [{
                        "rate": quote_result['quote_response']['fee'],
                        "description": f"""Pickup duration time is:  {quote_result['quote_response']['duration']} Mins, Delivery ID:  {quote_result['quote_response']['id']}""",
                        "transitDays": "1",
                        "title": "Uber Delivery Fee",
                        "fulfillmentTimeInMinutes": quote_result['quote_response']['pickup_duration']                   

                        }
                    ]
                }

            return Response(
                json.dumps(response_payload),
                headers={'Content-Type': 'application/json'},
                status=status_code
            )

        except json.JSONDecodeError:
            _logger.exception("Invalid JSON data received in Ecwid webhook")
            return Response(
                json.dumps({'error': {'message': 'Invalid JSON data in request.'}}),
                headers={'Content-Type': 'application/json'},
                status=400
            )
        except Exception as e:
            _logger.exception("Error processing Ecwid webhook request")
            return Response(
                json.dumps({'error': {'message': f'An internal server error occurred: {str(e)}'}}),
                headers={'Content-Type': 'application/json'},
                status=500
            )


class ShopifyUberDirectController(Controller):
    """
    Shopify CarrierService endpoint for Uber Direct calculated rates.

    Response format:
      {"rates": [{"service_name": "...", "service_code": "...", "total_price": "1234", "currency": "KES"}]}

    Optional Basic Auth via system parameters:
      - uber_carrier.shopify_rates_basic_user
      - uber_carrier.shopify_rates_basic_password
    """

    def _check_basic_auth(self):
        ICP = request.env['ir.config_parameter'].sudo()
        expected_user = (ICP.get_param('uber_carrier.shopify_rates_basic_user') or '').strip()
        expected_pass = (ICP.get_param('uber_carrier.shopify_rates_basic_password') or '').strip()
        if not expected_user or not expected_pass:
            return True

        auth_header = request.httprequest.headers.get('Authorization') or ''
        if not auth_header.startswith('Basic '):
            return False

        encoded = auth_header.split(' ', 1)[1].strip()
        try:
            decoded = base64.b64decode(encoded).decode('utf-8')
        except Exception:
            return False

        if ':' not in decoded:
            return False
        username, password = decoded.split(':', 1)
        return secrets.compare_digest(username, expected_user) and secrets.compare_digest(password, expected_pass)

    def _shopify_destination_to_ecwid_address(self, destination):
        destination = destination or {}
        street = destination.get('address1') or destination.get('address') or ''
        city = destination.get('city') or ''
        postal_code = destination.get('postal_code') or destination.get('zip') or destination.get('postalCode') or ''
        country_code = destination.get('country_code') or destination.get('countryCode') or ''
        province_code = destination.get('province_code') or destination.get('stateOrProvinceCode') or ''
        phone = destination.get('phone') or ''

        return {
            'street': street,
            'city': city,
            'postalCode': postal_code,
            'countryCode': country_code,
            'stateOrProvinceCode': province_code,
            'phone': phone,
        }

    def _to_minor_units(self, amount):
        try:
            return str(int(round(float(amount) * 100)))
        except Exception:
            return "0"

    @http.route('/api/shopify/uber_direct/rates', type='http', auth='public', methods=['POST'], csrf=False)
    def handle_shopify_carrier_service(self, **kwargs):
        _logger.info("Received Shopify CarrierService request for Uber Direct rates.")

        if not self._check_basic_auth():
            _logger.warning("Shopify rates request rejected (Uber): Basic Auth failed.")
            return Response(
                json.dumps({'error': {'message': 'Unauthorized'}}),
                headers={'Content-Type': 'application/json'},
                status=401
            )

        try:
            data = json.loads(request.httprequest.data.decode('utf-8') or '{}')
            _logger.info("Shopify rates payload (Uber): %s", json.dumps(data, indent=2))

            rate = data.get('rate') or data.get('rates') or {}
            destination = rate.get('destination') or data.get('destination') or {}

            ecwid_address = self._shopify_destination_to_ecwid_address(destination)
            if not ecwid_address.get('street') or not ecwid_address.get('city'):
                _logger.info("Shopify rates (Uber): destination incomplete. Returning empty rates.")
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            # --- Free Delivery for Nairobi ---
            city = (ecwid_address.get('city') or '').lower().strip()
            line_items = rate.get('items') or rate.get('line_items') or data.get('items') or data.get('line_items') or []
            order_total = sum(
                float(item.get('price', 0)) * int(item.get('quantity', 1))
                for item in line_items
            )
            FREE_DELIVERY_THRESHOLD = 500000  # KSh 5000 in minor units (cents)
            qualifies_free_delivery = 'nairobi' in city and order_total >= FREE_DELIVERY_THRESHOLD
            _logger.info(
                "Free delivery check (Uber): city=%s, order_total=%s, qualifies=%s",
                city, order_total, qualifies_free_delivery
            )
            # --- End Free Delivery Check ---

            uber_carrier = request.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)
            if not uber_carrier:
                _logger.warning("Shopify rates (Uber): Uber Direct delivery carrier not configured in Odoo.")
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            quote_result = uber_carrier._get_ecwdi_direct_quote(ecwid_address)
            currency = (rate.get('currency') or data.get('currency') or 'KES').strip() or 'KES'

            if not quote_result.get('success'):
                _logger.info("Shopify rates (Uber): quote failed (%s). Returning empty rates.", quote_result.get('error_message'))
                return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)

            fee = quote_result.get('quote_response', {}).get('fee', 0.0)
            price_minor = self._to_minor_units(fee)

            duration = quote_result.get('quote_response', {}).get('duration')
            pickup_duration = quote_result.get('quote_response', {}).get('pickup_duration')
            description_parts = []
            if duration is not None:
                description_parts.append(f"Duration: {duration} mins")
            if pickup_duration is not None:
                description_parts.append(f"Pickup ETA: {pickup_duration} mins")
            description = " | ".join(description_parts) if description_parts else "Uber Direct delivery"

            return Response(
                json.dumps({
                    "rates": [{
                        "service_name": "Uber Delivery Fee",
                        "service_code": "UBER_DIRECT",
                        "total_price": price_minor,
                        "currency": currency,
                        "description": description,
                    }] + ([{
                        "service_name": "Free Delivery via Uber Direct (Nairobi Only)",
                        "service_code": "FREE_DELIVERY_NAIROBI_UBER",
                        "total_price": "0",
                        "currency": currency,
                        "description": "Free delivery via Uber Direct for orders KSh5,000 and above within Nairobi.",
                    }] if qualifies_free_delivery else [])
                }),
                headers={'Content-Type': 'application/json'},
                status=200
            )

        except json.JSONDecodeError:
            _logger.exception("Shopify rates (Uber): invalid JSON received.")
            return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)
        except Exception as e:
            _logger.exception("Shopify rates (Uber): internal error: %s", e)
            return Response(json.dumps({"rates": []}), headers={'Content-Type': 'application/json'}, status=200)


class UberDirectWebhookController(http.Controller):

    def _map_uber_status_to_odoo(self, uber_status, courier_imminent):
        """Maps Uber's delivery status to a human-readable Odoo status string."""
        # Ensure uber_status is a string before calling string methods
        uber_status_str = str(uber_status) 

        if uber_status_str == 'pending':
            return "Pending Courier Assignment"
        elif uber_status_str == 'pickup':
            if courier_imminent:
                return "Courier Arriving at Pickup (1 min away)"
            else:
                return "Courier Assigned - En Route to Pickup"
        elif uber_status_str == 'pickup_complete':
            return "Pickup Complete - En Route to Dropoff"
        elif uber_status_str == 'dropoff':
            if courier_imminent:
                return "Courier Arriving at Dropoff (1 min away)"
            else:
                return "Courier En Route to Dropoff"
        elif uber_status_str == 'delivered':
            return "Delivered"
        elif uber_status_str == 'canceled':
            return "Canceled by Uber Direct"
        elif uber_status_str == 'returned':
            return "Returned to Sender"
        else:
            return f"Uber: {uber_status_str.replace('_', ' ').title()}"

    def _map_uber_status_to_ecwid_fulfillment(self, uber_status):
        """Maps Uber's delivery status to the ecwid_fulfillment_status selection."""
        uber_status_str = str(uber_status)

        if uber_status_str == 'pending':
            return 'AWAITING_PROCESSING'
        elif uber_status_str == 'pickup':
            return 'OUT_FOR_DELIVERY'
        elif uber_status_str == 'pickup_complete':
            return 'OUT_FOR_DELIVERY'
        elif uber_status_str == 'dropoff':
            return 'OUT_FOR_DELIVERY'
        elif uber_status_str == 'delivered':
            return 'DELIVERED'
        elif uber_status_str == 'canceled':
            return 'WILL_NOT_DELIVER'
        elif uber_status_str == 'returned':
            return 'RETURNED'
        else:
            return False

    @http.route('/api/uber_direct/hook', type='http', auth='public', methods=['POST'], csrf=False, cors="*")
    def uber_direct_delivery_webhook(self, **kwargs):
        _logger.info("Uber Direct Delivery Webhook received.")

        try:
            delivery_payload = json.loads(request.httprequest.data.decode('utf-8'))
        except json.JSONDecodeError:
            _logger.warning("Uber Direct Webhook: Invalid JSON payload received.")
            # Return 200 for invalid JSON to prevent re-delivery attempts from webhook source
            return Response(json.dumps({'status': 'error', 'message': 'Invalid JSON payload received and logged.'}), content_type='application/json', status=200)

        if not delivery_payload:
            _logger.warning("Uber Direct Webhook: Empty payload received.")
            return Response(json.dumps({'status': 'acknowledged', 'message': 'Empty payload received and logged.'}), content_type='application/json', status=200)

        _logger.info("Uber Direct Webhook Payload: %s", json.dumps(delivery_payload, indent=2))

        uber_delivery_id_from_webhook = delivery_payload.get('delivery_id')
        event_kind = delivery_payload.get('kind')
        data = delivery_payload.get('data', {})

        if not uber_delivery_id_from_webhook:
            _logger.warning("Uber Direct Webhook: 'delivery_id' not found in payload for event kind '%s'.", event_kind)
            return Response(json.dumps({'status': 'acknowledged', 'message': 'Missing delivery_id in payload, logged.'}), content_type='application/json', status=200)

        Picking = request.env['stock.picking'].sudo()
        picking = Picking.search([('delivery_id', '=', uber_delivery_id_from_webhook)], limit=1)

        if not picking:
            _logger.warning("Uber Direct Webhook: No stock.picking found with delivery_id = '%s' for event kind '%s'.", uber_delivery_id_from_webhook, event_kind)
            return Response(json.dumps({'status': 'acknowledged', 'message': 'Delivery Order not found in Odoo, logged.'}), content_type='application/json', status=200)

        try:
            update_vals = {}
            courier_info = data.get('courier', {})
            courier_location = courier_info.get('location', {})
            courier_name = courier_info.get('name', 'A courier')
            if courier_info:
                update_vals.update({
                    'courier_name': courier_info.get('name'),
                    'courier_phone': courier_info.get('public_phone_info', {}).get('formatted_phone_number') or courier_info.get('phone_number'),
                    'courier_lat': courier_location.get('lat'),
                    'courier_lng': courier_location.get('lng'),
                    'courier_vehicle_color': courier_info.get('vehicle_color'),
                    'courier_vehicle_make': courier_info.get('vehicle_make'),
                    'courier_vehicle_model': courier_info.get('vehicle_model'),
                    'courier_license_plate': courier_info.get('vehicle_license_plate'),
                    'courier_vehicle_type': courier_info.get('vehicle_type'),

                })

            courier_imminent_status = data.get('courier_imminent')
            if courier_imminent_status is not None:
                update_vals['courier_imminent'] = courier_imminent_status

            tracking_url = data.get('tracking_url')
            if tracking_url:
                update_vals['tracking_url'] = tracking_url

            if event_kind == 'event.delivery_status':
                _logger.info("Uber Direct Webhook: Processing delivery_status event for picking %s.", picking.name)

                uber_status = data.get('status')

                if uber_status:
                    # _map_uber_status_to_odoo handles the type conversion internally now
                    mapped_char_status = self._map_uber_status_to_odoo(uber_status, courier_imminent_status)
                    update_vals['delivery_status'] = mapped_char_status

                    if picking.sale_id:
                        sale_order_update_vals = {}
                        mapped_ecwid_fulfillment_status_so = self._map_uber_status_to_ecwid_fulfillment(uber_status)
                        if mapped_ecwid_fulfillment_status_so:
                            sale_order_update_vals['ecwid_fulfillment_status'] = mapped_ecwid_fulfillment_status_so
                            picking.sale_id.with_context(tracking_disable=True).write(sale_order_update_vals)
                            _logger.info(f"Uber Direct Webhook: Successfully updated Sale Order '{picking.sale_id.name}' (ID: {picking.sale_id.id}) ecwid_fulfillment_status to '{mapped_ecwid_fulfillment_status_so}'.")

                if uber_status == 'pending':
                    update_vals['uber_delivery_workflow_state'] = 'pending_courier'
                elif uber_status == 'pickup':
                    if courier_imminent_status:
                        update_vals['uber_delivery_workflow_state'] = 'courier_pickup_imminent'
                    else:
                        update_vals['uber_delivery_workflow_state'] = 'courier_pickup_en_route'
                elif uber_status == 'pickup_complete':
                    update_vals['uber_delivery_workflow_state'] = 'pickup_complete'
                elif uber_status == 'dropoff':
                    if courier_imminent_status:
                        update_vals['uber_delivery_workflow_state'] = 'courier_dropoff_imminent'
                    else:
                        update_vals['uber_delivery_workflow_state'] = 'courier_dropoff_en_route'
                elif uber_status == 'delivered':
                    update_vals['uber_delivery_workflow_state'] = 'delivered'
                elif uber_status == 'canceled':
                    update_vals['uber_delivery_workflow_state'] = 'canceled_uber'
                elif uber_status == 'returned':
                    update_vals['uber_delivery_workflow_state'] = 'returned'

                uber_fee_raw = data.get('fee')
                if uber_fee_raw is not None:
                    update_vals['delivery_fee'] = uber_fee_raw / 100.0

                message_body = None
                if uber_status == 'pending':
                    message_body = Markup(f"Uber Direct delivery <b>{uber_delivery_id_from_webhook}</b> for Picking <b>{picking.name}</b> has been created and is <b>PENDING COURIER ASSIGNMENT</b>.")
                elif uber_status == 'pickup':
                    if courier_imminent_status:
                        message_body = Markup(f"{courier_name} is <b>ARRIVING AT PICKUP LOCATION</b> for Picking <b>{picking.name}</b>.")
                    else:
                        message_body = Markup(f"{courier_name} has been assigned and is <b>EN ROUTE TO PICKUP</b> for Picking <b>{picking.name}</b>.")
                elif uber_status == 'pickup_complete':
                    message_body = Markup(f"Items for Picking <b>{picking.name}</b> have been <b>PICKED UP</b> by {courier_name}. Now en route to dropoff.")
                elif uber_status == 'dropoff':
                    if courier_imminent_status:
                        message_body = Markup(f"{courier_name} is <b>ARRIVING AT DROPOFF LOCATION</b> for Picking <b>{picking.name}</b>.")
                    else:
                        message_body = Markup(f"{courier_name} is <b>EN ROUTE TO DROPOFF</b> for Picking <b>{picking.name}</b>.")
                elif uber_status == 'delivered':
                    message_body = Markup(f"Uber Direct delivery <b>{uber_delivery_id_from_webhook}</b> for Picking <b>{picking.name}</b> has been <b>SUCCESSFULLY DELIVERED</b>.")
                    # Also post to the associated Sales Order if it exists
                    if picking.sale_id:
                        picking.sale_id.message_post(
                            body=Markup(f"Associated delivery <b>{picking.name}</b> (Uber Direct ID: {uber_delivery_id_from_webhook}) is now <b>DELIVERED</b>."))
                        _logger.info(f"Sales Order {picking.sale_id.name} status updated to 'DELIVERED'.")
                elif uber_status == 'canceled':
                    message_body = Markup(f"Uber Direct delivery <b>{uber_delivery_id_from_webhook}</b> for Picking <b>{picking.name}</b> has been <b>CANCELED</b> by Uber Direct.")
                elif uber_status == 'returned':
                    message_body = Markup(f"Uber Direct delivery <b>{uber_delivery_id_from_webhook}</b> for Picking <b>{picking.name}</b> has been <b>RETURNED TO SENDER</b> by Uber Direct.")

                # Post the generated message to the picking's chatter
                if message_body:
                    picking.message_post(body=message_body)
                    _logger.info(f"Posted message to Picking {picking.name} for status: {uber_status}.")

            elif event_kind == 'event.courier_update':
                _logger.info(f"Uber Direct Webhook: Processing courier_update event for picking {picking.name}.")
                courier_data = data.get('courier', {})

                # Parse ETA fields
                pickup_eta_str = data.get('pickup_eta')
                dropoff_eta_str = data.get('dropoff_eta')

                pickup_eta_dt = False
                dropoff_eta_dt = False

                # Convert UTC ISO string to Odoo compatible Datetime object
                if pickup_eta_str:
                    try:
                        parsed_dt = None
                        if parser:
                            parsed_dt = parser.isoparse(pickup_eta_str)
                        else:
                            parsed_dt = datetime.fromisoformat(pickup_eta_str.replace('Z', '+00:00'))

                        if parsed_dt.tzinfo is not None:
                            pickup_eta_dt = parsed_dt.astimezone(pytz.utc).replace(tzinfo=None)
                        else:
                            pickup_eta_dt = parsed_dt

                    except ValueError as e:
                        _logger.warning(f"Uber Direct Webhook: Failed to parse pickup_eta '{pickup_eta_str}': {e}")
                        pickup_eta_dt = False

                if dropoff_eta_str:
                    try:
                        parsed_dt = None
                        if parser:
                            parsed_dt = parser.isoparse(dropoff_eta_str)
                        else:
                            parsed_dt = datetime.fromisoformat(dropoff_eta_str.replace('Z', '+00:00'))

                        if parsed_dt.tzinfo is not None:
                            dropoff_eta_dt = parsed_dt.astimezone(pytz.utc).replace(tzinfo=None)
                        else:
                            dropoff_eta_dt = parsed_dt

                    except ValueError as e:
                        _logger.warning(f"Uber Direct Webhook: Failed to parse dropoff_eta '{dropoff_eta_str}': {e}")
                        dropoff_eta_dt = False

                if courier_data:
                    update_vals.update({
                        'courier_name': courier_data.get('name'),
                        'courier_phone': courier_data.get('public_phone_info', {}).get('formatted_phone_number') or courier_data.get('phone_number'),
                        'courier_lat': courier_data.get('location', {}).get('lat'),
                        'courier_lng': courier_data.get('location', {}).get('lng'),
                        'courier_imminent': data.get('courier_imminent', False),
                        'tracking_url': data.get('tracking_url'),
                        'x_uber_pickup_eta': pickup_eta_dt,
                        'x_uber_dropoff_eta': dropoff_eta_dt,
                    })

            elif event_kind == 'event.refund_request':
                _logger.info(f"Uber Direct Webhook: Processing refund_request event for picking {picking.name}.")

                refund_data = data

                # Extract main refund details
                uber_refund_id = refund_data.get('id')
                currency_code = refund_data.get('currency_code')
                total_partner_refund_cents = refund_data.get('total_partner_refund', 0)
                total_uber_refund_cents = refund_data.get('total_uber_refund', 0)
                created_at_str = refund_data.get('created_at')

                # Convert amounts from cents
                total_partner_refund = total_partner_refund_cents / 100.0
                total_uber_refund = total_uber_refund_cents / 100.0

                # Find Odoo currency using search on 'name' (ISO code)
                currency = request.env['res.currency'].sudo().search([('name', '=', currency_code)], limit=1)

                if not currency:
                    _logger.warning(f"Uber Direct Webhook: Could not find currency '{currency_code}' for refund {uber_refund_id}. "
                                    "Refund currency field will be left empty.")

                # Parse created_at datetime
                refund_created_dt = False
                if created_at_str:
                    try:
                        if parser:
                            parsed_dt = parser.isoparse(created_at_str)
                        else:
                            parsed_dt = datetime.fromisoformat(created_at_str.replace('Z', '+00:00'))

                        # Make naive if timezone-aware
                        if parsed_dt.tzinfo is not None:
                            refund_created_dt = parsed_dt.astimezone(pytz.utc).replace(tzinfo=None)
                        else:
                            refund_created_dt = parsed_dt
                    except ValueError as e:
                        _logger.warning(f"Uber Direct Webhook: Failed to parse refund_created_at '{created_at_str}': {e}")

                first_refund_item = refund_data.get('refund_order_items', [])[0] if refund_data.get('refund_order_items') else {}
                refund_reason = first_refund_item.get('reason')
                party_at_fault = first_refund_item.get('party_at_fault')

                update_vals.update({
                        'x_uber_refund_id': uber_refund_id,
                        'x_uber_total_partner_refund': total_partner_refund,
                        'x_uber_total_uber_refund': total_uber_refund,
                        'x_uber_refund_currency_id': currency.id if currency else False, # Set currency_id only if currency found
                        'x_uber_refund_reason': f"Fault: {party_at_fault or 'N/A'}, Reason: {refund_reason or 'N/A'}",
                        'x_uber_refund_requested_at': refund_created_dt,
                    })
                # Post a chatter message
                # Use currency.name for the message body if currency object is found
                currency_display_code = currency.name if currency else currency_code or 'N/A'
                message_body = Markup(
                    f"Uber Direct Refund Request (ID: {uber_refund_id}) received for this delivery. "
                    f"Partner Refund: {total_partner_refund:.2f} {currency_display_code}. "
                    f"Uber Refund: {total_uber_refund:.2f} {currency_display_code}. "
                    f"Reason: {refund_reason or 'N/A'} (Fault: {party_at_fault or 'N/A'})."
                )
                picking.message_post(body=message_body)
                _logger.info(f"Posted message to Picking {picking.name} for refund request.")

            elif event_kind == 'event.shopping_progress':
                pass

            else:
                _logger.warning("Uber Direct Webhook: Unknown event kind received: '%s' for delivery_id '%s'. Ignoring.", event_kind, uber_delivery_id_from_webhook)
                return Response(json.dumps({'status': 'acknowledged', 'message': 'Unknown event kind', 'kind': event_kind}), content_type='application/json', status=200)

            if update_vals:
                picking.with_context(tracking_disable=True).write(update_vals)
                _logger.info("Uber Direct Webhook: Successfully updated Picking '%s' (ID: %s) with '%s' event data.", picking.name, picking.id, event_kind)
                return Response(json.dumps({'status': 'acknowledged', 'message': 'Webhook processed successfully.'}), content_type='application/json', status=200)

            else:
                _logger.info("Uber Direct Webhook: Received '%s' event for picking '%s', but no relevant data to update.", event_kind, picking.name)

            return Response(json.dumps({'status': 'acknowledged', 'message': 'Webhook processed successfully.'}), content_type='application/json', status=200)

        except Exception as e:
            _logger.error("Uber Direct Webhook: Unhandled error during processing for delivery_id '%s', event kind '%s': %s",
                          uber_delivery_id_from_webhook, event_kind, e, exc_info=True)
            return Response(json.dumps({'status': 'error', 'message': 'Internal server error during processing, check Odoo logs for details.'}), content_type='application/json', status=200)


class UberQuoteFrontendController(Controller):
    """
    Serves the Uber quote frontend HTML page at a clean URL (/uber-quote).
    The HTML content is read directly from the static file.
    """
    @http.route('/uber-quote', type='http', auth='public', methods=['GET'], csrf=False)
    def show_uber_quote_page(self):
        module_name = 'uber_carrier'
        file_path_in_module = 'static/uber_quote_frontend.html'

        try:
            full_path = file_path(f'{module_name}/{file_path_in_module}')

        except Exception as e:
            _logger.error(f"Error finding resource {file_path_in_module} in module {module_name}: {e}")
            return request.not_found()

        if not os.path.exists(full_path):
            _logger.warning(f"delivery.js not found at expected path: {full_path}")
            return request.not_found()

        try:
            with open(full_path, 'rb') as f:
                html_content = f.read()
            _logger.info("HTML content read successfully.")
            return request.make_response(html_content, headers=[('Content-Type', 'text/html')])
        except Exception as e:
            _logger.exception(f"Error reading or serving HTML file: {e}")
            return request.make_response(f"Server error while loading page: {e}", status=500)


# class StaticDeliveryJSController(Controller):
#     """
#     Controller to serve delivery.js from a root-level path.
#     """
#     @http.route('/delivery.js', type='http', auth='public', methods=['GET'], csrf=False)
#     def serve_delivery_js(self):
#         module_name = 'uber_carrier'
#         file_path_in_module = 'static/src/js/delivery.js'
        
#         try:
#             full_path = file_path(f'{module_name}/{file_path_in_module}')

#         except Exception as e:
#             _logger.error(f"Error finding resource {file_path_in_module} in module {module_name}: {e}")
#             return request.not_found()

#         if not os.path.exists(full_path):
#             _logger.warning(f"delivery.js not found at expected path: {full_path}")
#             return request.not_found()

#         with open(full_path, 'rb') as f: # Read as binary to handle all encoding scenarios
#             content = f.read()

#         _logger.info(f"Serving {file_path_in_module} from {module_name}")

#         return Response(
#             content,
#             headers=[
#                 ('Content-Type', 'application/javascript'),
#                 ('Cache-Control', 'public, max-age=3600')
#             ],
#             status=200
#         )
