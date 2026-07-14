import re
import requests
import json
from odoo import models, fields, _
from odoo.exceptions import UserError
import logging
from markupsafe import Markup
from pprint import pprint
import datetime
from datetime import timezone,timedelta
import pytz

_logger = logging.getLogger(__name__)


class DeliveryCarrier(models.Model):
    _inherit = 'delivery.carrier'

    delivery_type = fields.Selection(selection_add=[('uber_direct', 'Uber Direct')], ondelete={'uber_direct': 'set default'})
    uber_direct_client_id = fields.Char(string='Uber Direct Client ID', groups='base.group_system',
                                        help="Your Uber Direct Client ID.")
    uber_direct_client_secret = fields.Char(string='Uber Direct Client Secret', groups='base.group_system',
                                            help="Your Uber Direct Client Secret.")
    uber_direct_access_token = fields.Char(string='Uber Direct Access Token', groups='base.group_system',
                                           readonly=True, help="Access token for Uber Direct API.")
    uber_direct_token_expiration = fields.Datetime(string='Token Expiration', groups='base.group_system',
                                                   readonly=True, help="Expiration time of the access token.")
    uber_direct_base_url = fields.Char(string='Uber Direct Base URL', groups='base.group_system',
                                       default='https://api.uber.com/v1',
                                       help="Base URL for Uber Direct API.")
    uber_auth_url = fields.Char(string='Uber Auth URL', groups='base.group_system',
                                default='https://login.uber.com/oauth/v2/token',
                                help="URL for Uber Direct OAuth2 token endpoint.")
    uber_direct_customer_id = fields.Char(string='Uber Direct Customer Id', groups='base.group_system',
                                          help="Your Uber Direct Customer Id.")
    uber_direct_pickup_address = fields.Char(string='Default Pickup Address (Uber)', groups='base.group_system',
                                             help="The full street address for Uber Direct pickups from your store.")
    ecwid_access_token = fields.Char(string='Ecwid Access Token', groups='base.group_system',
                                     help="Access token for Ecwid API to fetch order details.")
    ecwid_stored_id = fields.Char(string='ECWID stored Id', groups='base.group_system',
                                          help="Your ECWID store Id.")
    pickup_latitude = fields.Float(string='Pickup Latitude', default=-1.25228,
                                   help="Latitude for the pickup location. Default is -1.252285.")
    pickup_longitude = fields.Float(string='Pickup Longitude', default=36.803294,  
                                    help="Longitude for the pickup location. Default is 36.803294.")

    def _get_vms_details(self):
        """
        Returns the hardcoded Village Market location details.
        """
        vms_address_components = {
            "street_address": ["Village Market", "Limuru Road"],
            "city": "Nairobi",
            "country": "KE"
        }
        return {
            'pickup_name': 'Janibeauty (Village Market)',
            'pickup_address_components': vms_address_components,
            'pickup_latitude': -1.228375,
            'pickup_longitude': 36.80489,
            'pickup_phone_number': '0203653510',
            'pickup_notes': 'Pickup from Village Market branch.'
        }

    def _get_uber_direct_credentials(self):
        """
        Retrieve or obtain Uber Direct access token.
        Handles token expiration and refresh.
        """
        self.ensure_one()
        # Credentials are restricted to admins; read/write them with sudo so
        # non-admin users can still create deliveries without seeing them.
        carrier_sudo = self.sudo()
        client_id = carrier_sudo.uber_direct_client_id
        client_secret = carrier_sudo.uber_direct_client_secret
        auth_url = carrier_sudo.uber_auth_url

        if not client_id or not client_secret:
            raise UserError(
                _("Uber Direct Client ID and Secret are not configured on the carrier."))

        if carrier_sudo.uber_direct_access_token and carrier_sudo.uber_direct_token_expiration and carrier_sudo.uber_direct_token_expiration > fields.Datetime.now():
            _logger.info("Uber Direct token is still valid.")
            return {'access_token': carrier_sudo.uber_direct_access_token}

        _logger.info("Obtaining new Uber Direct access token.")
        token_url = auth_url
        token_data = {
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
            "scope": "eats.deliveries direct.organizations",
        }
        token_headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
        }

        try:
            response = requests.post(token_url, headers=token_headers, data=token_data)
            response.raise_for_status()
            token_response = response.json()
            access_token = token_response.get('access_token')
            expires_in = token_response.get('expires_in')

            if not access_token or not expires_in:
                raise UserError(_("Failed to obtain Uber Direct access token. Response: %s") % token_response)

            expiration_time = fields.Datetime.now() + timedelta(seconds=expires_in - 60) # Subtract a buffer (e.g., 60 seconds)

            # Store the token and expiration ONLY on the carrier record
            carrier_sudo.uber_direct_access_token = access_token
            carrier_sudo.uber_direct_token_expiration = expiration_time
            _logger.info("Successfully obtained and stored new Uber Direct token.")

            return {'access_token': access_token}

        except requests.exceptions.RequestException as e:
            _logger.exception("Error obtaining Uber Direct access token")
            raise UserError(_("Error obtaining Uber Direct access token: %s") % e)
        except json.JSONDecodeError:
            _logger.exception("Error decoding Uber Direct token response")
            raise UserError(_("Error decoding Uber Direct token response. Response: %s") % response.text if 'response' in locals() else 'No response')

    def create_uber_direct_delivery(
        self,
        customer_address_details,
        picking,
        uber_direct_quote_id,
        pickup_details=None,
    ):

        """
        Prepares the payload and calls the Uber Direct API to create a delivery
        based on an Odoo delivery order (stock.picking) and associated data.

        :param shipping_address_data: Dict, formatted address data for the drop-off location.
        :param shipping_person_data: Dict, contact details for the recipient.
        :param uber_direct_quote_id: Str, the quote ID obtained from Uber API.
        :param picking: recordset, the Odoo stock.picking record representing the delivery order.
        :return: Dict, {'success': True/False, 'delivery_id': ..., 'error_message': ...}
        """

        self.ensure_one()
        pickup_details = pickup_details or {}

        manifest_items = []
        manifest_total_value_cents = 0

        carrier_sudo = self.sudo()
        ecwid_stored_id = carrier_sudo.ecwid_stored_id

        if not uber_direct_quote_id:
            _logger.debug("Missing quote ID in create_uber_direct_delivery.")
            raise UserError(_("Uber Direct quote ID is missing for delivery creation."))

        if not ecwid_stored_id:
            raise UserError(_("Ecwid store_id is not configured in system parameters. Please contact administrator."))

        if not picking.move_ids_without_package:
            raise UserError(_("No products found on the delivery order %s. Cannot create Uber Direct delivery.") % picking.name)

        for move in picking.move_ids_without_package:
            if move.state in ('cancel', 'draft'):
                _logger.info(f"Skipping cancelled or draft move {move.name} for picking {picking.name}.")
                continue
            try:
                product = move.product_id
                if not product:
                    _logger.warning(f"Product not found for move {move.name} in picking {picking.name}. Skipping item.")
                    continue

                sale_line = move.sale_line_id

                # --- REQUIRED Item Fields ---
                item_name = product.name or 'Unknown Product'
                deliverable_action = picking.x_uber_deliverable_action
                dropoff_notes = picking.x_uber_dropoff_notes
                pickup_notes = picking.x_pickup_notes if picking.x_pickup_notes else None
                undeliverable_action = picking.x_uber_undeliverable_action

                # Retrieve Datetime objects from picking and convert to RFC 3339 strings
                pickup_ready_dtstring = False
                if picking.x_uber_pickup_ready_dt:
                    pickup_ready_dtstring = picking.x_uber_pickup_ready_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

                pickup_deadline_dtstring = False
                if picking.x_uber_pickup_deadline_dt:
                    pickup_deadline_dtstring = picking.x_uber_pickup_deadline_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

                dropoff_ready_dtstring = False
                if picking.x_uber_dropoff_ready_dt:
                    dropoff_ready_dtstring = picking.x_uber_dropoff_ready_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

                dropoff_deadline_dtstring = False
                if picking.x_uber_dropoff_deadline_dt:
                    dropoff_deadline_dtstring = picking.x_uber_dropoff_deadline_dt.astimezone(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')

                # Ensure quantity is positive and integer
                item_quantity = int(move.product_qty)
                if item_quantity <= 0:
                    _logger.warning(f"Zero or negative quantity for product '{item_name}' in picking {picking.name}. Skipping item.")
                    continue

                # Price (RECOMMENDED)
                unit_price = sale_line.price_unit if sale_line else product.list_price
                item_price_cents_per_unit = int(unit_price * 100)
                if item_price_cents_per_unit < 0:
                    item_price_cents_per_unit = 0
                    _logger.warning(f"Negative unit price for product '{item_name}' in picking {picking.name}. Setting to 0.")

                # Must Be Upright (OPTIONAL): Default to False.
                must_be_upright = False  # getattr(product, 'x_must_be_upright', False)
                item_size = "medium"  # getattr(product, 'x_product_size_category', 'medium').lower()

                # Weight (RECOMMENDED)
                item_weight_kg_per_unit = product.weight
                item_weight_grams = int(item_weight_kg_per_unit * 1000)
                item_weight_grams = max(1, item_weight_grams)

                # Size (OPTIONAL)
                manifest_items.append({
                    "name": item_name,
                    "quantity": item_quantity,
                    "size": item_size,
                    "price": item_price_cents_per_unit,
                    "must_be_upright": must_be_upright,
                    "weight": item_weight_grams,
                })

                # Accumulate the total value for the manifest_total_value (REQUIRED at manifest level)
                manifest_total_value_cents += int(unit_price * move.product_qty * 100)

            except Exception as e:
                _logger.exception(f"Error processing item for picking {picking.name}, move {move.name}: {e}")
                continue

        manifest_reference = picking.name
        if not manifest_reference:
            raise UserError(_("Internal Error: Missing reference for delivery order %s.") % picking.id)

        external_id = picking.origin if picking.origin else picking.name

        if manifest_total_value_cents <= 0:
            if manifest_items:
                _logger.warning(f"Manifest total value is 0 for picking {picking.name}, but items exist. Defaulting to 1 cent.")
                manifest_total_value_cents = 1
            else:
                pass

        # Ensure manifest_items list is not empty if Uber requires at least one item
        if not manifest_items:
            raise UserError(_("No valid items found for delivery order %s after filtering and processing.") % picking.name)

        if not customer_address_details or not isinstance(customer_address_details,
                                                         dict):
            raise UserError(_("Invalid or empty detailed_order_response provided to create_uber_direct_delivery_from_odoo_order."))

        customer_id_uber = carrier_sudo.uber_direct_customer_id
        if not customer_id_uber:
            raise UserError(_("Uber Direct Customer ID is not configured on the carrier '%s' or provided in Ecwid order data. Cannot create delivery.") % self.name)

        uber_direct_delivery_endpoint = "deliveries"

        # --- Address Logic ---
        # The logic to determine VMS vs. default has already been performed
        # in the _get_uber_direct_quote method. We now simply use the
        # details that were passed in from that step to ensure consistency.
        pickup_street_address = (
            pickup_details.get("pickup_address") or carrier_sudo.uber_direct_pickup_address
        )
        pickup_latitude = pickup_details.get("pickup_latitude") or self.pickup_latitude
        pickup_longitude = pickup_details.get("pickup_longitude") or self.pickup_longitude
        pickup_contact_name = pickup_details.get("pickup_name") or self.env.company.name
        pickup_contact_phone = (
            pickup_details.get("pickup_phone_number")
            or self._sanitize_phone_for_uber(self.env.company.phone)
        )
        # Combine notes from the quote step with any specific notes on the picking
        quote_pickup_notes = pickup_details.get('pickup_notes', '')
        picking_pickup_notes = picking.x_pickup_notes or ''
        pickup_notes = f"{quote_pickup_notes} {picking_pickup_notes}".strip()


        if not pickup_street_address:
            _logger.error(
                "Uber Direct pickup address is not configured on carrier '%s' or company. Delivery cannot be created.",
                self.name,
            )
            raise UserError(
                _(
                    "Uber Direct pickup address is missing. Please configure it on the carrier or company settings."
                )
            )

        dropoff_address = customer_address_details.get("dropoff_address")
        dropoff_contact_name = customer_address_details.get('name')
        dropoff_contact_phone = self._sanitize_phone_for_uber(customer_address_details.get('phone', ''))

        dropoff_verification_payload = {}

        # Signature Requirement
        if picking.x_uber_dropoff_signature_enabled:
            signature_req = {'enabled': True}
            if picking.x_uber_dropoff_signature_collect_name:
                signature_req['collect_signer_name'] = True
            if picking.x_uber_dropoff_signature_collect_relationship:
                signature_req['collect_signer_relationship'] = True
            dropoff_verification_payload['signature_requirement'] = signature_req

        # Barcode Requirements
        if picking.x_uber_dropoff_barcodes_ids:
            barcodes_list = []
            for barcode_rec in picking.x_uber_dropoff_barcodes_ids:
                barcodes_list.append({
                    'value': barcode_rec.value,
                    'type': barcode_rec.type,
                })
            dropoff_verification_payload['barcodes'] = barcodes_list

        # Pincode Requirement
        if picking.x_uber_dropoff_pincode_enabled:
            pincode_req = {'enabled': True}
            # If you added x_uber_dropoff_pincode_value:
            # if picking.x_uber_dropoff_pincode_value:
            #     pincode_req['pincode'] = picking.x_uber_dropoff_pincode_value
            dropoff_verification_payload['pincode'] = pincode_req

        # Identification Requirement
        if picking.x_uber_dropoff_identification_min_age and picking.x_uber_dropoff_identification_min_age > 0:
            dropoff_verification_payload['identification'] = {
                'min_age': picking.x_uber_dropoff_identification_min_age
            }

        # Picture Requirement
        if picking.x_uber_dropoff_picture_required:
            dropoff_verification_payload['picture'] = True

        kenyan_phone_regex = r"^(?:\+254|254|0)?(7\d{8}|1\d{8})$"

        if re.match(kenyan_phone_regex, dropoff_contact_phone):
            if not dropoff_contact_phone.startswith("+254"):
                dropoff_contact_phone = "+254" + dropoff_contact_phone[1:] if dropoff_contact_phone.startswith("0") else "+254" + dropoff_contact_phone
        else:
            raise UserError(_("Dropoff phone number '%s' does NOT matches the Kenyan phone pattern.") % dropoff_contact_phone)

        idempotency_key = f"{picking.id}-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}"

        uber_delivery_payload = {
            "dropoff_address": dropoff_address,
            "pickup_address": pickup_street_address,
            "quote_id": uber_direct_quote_id,
            "dropoff_name": dropoff_contact_name,
            "dropoff_phone_number": dropoff_contact_phone,
            "pickup_latitude": pickup_latitude,
            "pickup_longitude": pickup_longitude,
            "manifest_items": manifest_items,
            "pickup_name": pickup_contact_name,
            "pickup_phone_number": pickup_contact_phone,
            "manifest_total_value_cents": manifest_total_value_cents,
            "manifest_reference": manifest_reference,
            "external_id": external_id,
            "idempotency_key": idempotency_key,
            "external_store_id": ecwid_stored_id,
            "deliverable_action": deliverable_action,
            **({'dropoff_notes': dropoff_notes} if dropoff_notes else {}),
            **({'pickup_notes': pickup_notes} if pickup_notes else {} ),
            **({'pickup_ready_dt': pickup_ready_dtstring} if pickup_ready_dtstring else {}),
            **({'pickup_deadline_dt': pickup_deadline_dtstring} if pickup_deadline_dtstring else {}),
            **({'dropoff_ready_dt': dropoff_ready_dtstring} if dropoff_ready_dtstring else {} ),
            **({'dropoff_deadline_dt': dropoff_deadline_dtstring} if dropoff_deadline_dtstring else {}),
            **({'undeliverable_action': undeliverable_action} if undeliverable_action else {}),
            **({'dropoff_verification': dropoff_verification_payload} if dropoff_verification_payload else {}),          
            }

        try:
            uber_data = self._make_uber_direct_request(uber_direct_delivery_endpoint,
                                                       method='POST',
                                                       data=uber_delivery_payload)    

            return {'success': True,
                    'delivery_id': uber_data.get('id'),
                    'tracking_url': uber_data.get('tracking_url'),
                    'uber_response': uber_data}

        except UserError as ue:
            _logger.error(f"Error creating Uber Direct delivery for Odoo/ECWID order: {ue}")
            raise
        except Exception as e:

            _logger.exception(f"An unexpected error occurred during Uber Direct delivery creation for  Odoo/Ecwid order {uber_direct_quote_id} for carrier '{self.name}'.")
            raise UserError(_(f"An unexpected error occurred during delivery creation: {e}"))

    def _get_ecwid_order_details(self, store_id, order_id):
        """
        Helper method to fetch detailed Ecwid order data.
        Operates on a specific delivery.carrier record (self).
        """
        self.ensure_one()
        carrier_sudo = self.sudo()
        ecwid_api_base_url = "https://app.ecwid.com/api/v3"
        ecwid_access_token = carrier_sudo.ecwid_access_token

        if not ecwid_access_token:
            _logger.error("Ecwid API access token not configured on carrier %s.", self.name)
            raise UserError(_("Ecwid API access token not configured on this carrier. Please configure it in Delivery Methods."))

        ecwid_order_url = f"{ecwid_api_base_url}/{store_id}/orders/{order_id}"
        ecwid_headers = {"Authorization": f"Bearer {ecwid_access_token}"}

        try:
            _logger.info(f"Calling Ecwid API for order details: {ecwid_order_url}")
            ecwid_res = requests.get(ecwid_order_url, headers=ecwid_headers, timeout=15)
            ecwid_res.raise_for_status()
            detailed_order_response = ecwid_res.json()
            _logger.info("Successfully fetched detailed Ecwid order for store %s, order %s.", store_id, order_id)
            return detailed_order_response

        except requests.exceptions.RequestException as e:
            _logger.error(f"Error fetching detailed Ecwid order {order_id} from store {store_id}: {e}")
            raise UserError(_(f"Failed to fetch Ecwid order details: {e}"))

    def _make_uber_direct_request(self,
                                  endpoint,
                                  method=None,
                                  data=None):
        """Make a request to the Uber Direct API."""
        self.ensure_one()
        credentials = self._get_uber_direct_credentials()
        headers = {
            'Authorization': f'Bearer {credentials["access_token"]}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        }
        carrier_sudo = self.sudo()
        base_url = carrier_sudo.uber_direct_base_url
        customer_id = carrier_sudo.uber_direct_customer_id

        url = f'{base_url}/customers/{customer_id}/{endpoint}'

        _logger.info(f"Uber Direct Request: Method={method}, URL={url}, Data={json.dumps(data)}")

        try:
            if method == 'POST':
                response = requests.post(url, headers=headers, data=json.dumps(data))
            elif method == 'GET':
                response = requests.get(url, headers=headers, params=data)
            elif method == 'PATCH':
                response = requests.patch(url, headers=headers, data=json.dumps(data))
            else:
                raise ValueError(f"Unsupported HTTP method: {method}")

            response.raise_for_status()
            response_json = response.json()
            _logger.info(f"Uber Direct Response: {json.dumps(response_json)}")
            return response_json if response.content else {}

        except requests.exceptions.HTTPError as e:
            status_code = e.response.status_code
            error_response_text = e.response.text
            _logger.exception(f"HTTP Error from Uber Direct API ({status_code}): {error_response_text}")

            user_facing_message = _("An unexpected error occurred with the Uber Direct API. Please try again later.")

            try:
                error_details = e.response.json()    
                _logger.info(f"Uber Direct API Error Details: {json.dumps(error_details)}")
                error_code = error_details.get('code')
                uber_message = error_details.get('message')
                metadata = error_details.get('metadata', {})

                if error_code == 'address_undeliverable':
                    details_str = metadata.get('details', '')
                    max_radius = 'N/A'
                    calculated_distance = 'N/A'

                    if 'Max Radius:' in details_str:
                        try:
                            max_radius = details_str.split('Max Radius: ')[1].split(',')[0].strip()
                        except IndexError:
                            pass
                    if 'Calculated Distance:' in details_str:
                        try:
                            calculated_distance = details_str.split('Calculated Distance: ')[1].split(' ')[0].strip()
                        except IndexError:
                            pass

                    user_facing_message = _(
                        "Delivery Address Out of Range: The dropoff location is too far from the pickup point. "
                        "Maximum allowed distance: %s. Your order's distance: %s. "
                        "Please adjust the delivery address or choose an alternative delivery method."
                    ) % (max_radius, calculated_distance)
                elif error_code == "invalid_params":
                    user_facing_message = _("Invalid parameters provided %s", metadata.get('param_details'))

                elif uber_message:
                    user_facing_message = _("Uber Direct API Error: %s", uber_message)
                elif error_code:
                    user_facing_message = _("Uber Direct API returned an error code: %s", error_code)

            except json.JSONDecodeError:
                _logger.warning(f"Uber Direct HTTP error response was not valid JSON: {error_response_text}")
                if error_response_text:
                    user_facing_message = _("Uber Direct API Error: %s", error_response_text)
                else:
                    user_facing_message = _("Uber Direct API Error: Status Code %s", status_code)

            raise UserError(user_facing_message)

        except requests.exceptions.RequestException as e:
            _logger.exception(f"Network error communicating with Uber Direct API: {e}")
            raise UserError(_("Network connection error with Uber Direct API. Please check your internet connection and try again."))
        except json.JSONDecodeError:
            _logger.exception(f"Error decoding Uber Direct API response after successful request: {response.text}")
            raise UserError(_("Error decoding Uber Direct API response. The response format was unexpected."))
        except Exception as e:
            _logger.exception(f"An unexpected error occurred in _make_uber_direct_request: {e}")
            raise UserError(_("An unexpected technical error occurred while communicating with Uber Direct."))

    # Only for ecwid
    def _get_ecwdi_direct_quote(self,
                                ecwid_shipping_address_data=None,
                                ):
        """
        Helper method to get Uber Direct quote based on raw address data,
        suitable for direct calls from webhooks or other integrations.
        This is the method the controller should call e.g from ECWID.
        """
        self.ensure_one()

        # NOTE: This method doesn't have a picking context, so it uses the carrier's default pickup address
        # or falls back to the company address.
        carrier_sudo = self.sudo()
        pickup_address_full = carrier_sudo.uber_direct_pickup_address
        pickup_latitude = self.pickup_latitude
        pickup_longitude = self.pickup_longitude
        if not pickup_address_full:
            company = self.env.company
            if company.partner_id:
                pickup_address_full = self._format_address_for_uber(company.partner_id)
            else:
                return {'success': False, 'price': 0.0, 'error_message': _("No default pickup address set on carrier and no company address found in Odoo.")}

        if not pickup_address_full:
            return {'success': False, 'price': 0.0, 'error_message': _("Calculated pickup address is empty. Please configure.")}

        if not ecwid_shipping_address_data:
            raise UserError(_("No address details."))

        dropoff_address_full = self._format_address_for_uber(ecwid_shipping_address_data)

        if not dropoff_address_full:
            return {'success': False, 'price': 0.0, 'error_message': _("No valid destination address provided for delivery quote.")}

        quote_payload = {
            "pickup_address": pickup_address_full,
            "dropoff_address": dropoff_address_full,
            "pickup_latitude": pickup_latitude,
            "pickup_longitude": pickup_longitude
        }
        _logger.info(f"Uber Direct quote payload: {json.dumps(quote_payload)}")

        try:
            quote_response = self._make_uber_direct_request('delivery_quotes', 
                                                            method="POST", 
                                                            data=quote_payload)

            estimated_fee = quote_response.get('fee')

            if estimated_fee is None:
                error_msg = _("Uber Direct response did not contain an estimated fee. Response: %s") % json.dumps(price_response)
                _logger.error(error_msg)
                return {'success': False, 'price': 0.0, 'error_message': error_msg}

            fee_in_kes = estimated_fee / 100.0
            quote_response['fee'] = fee_in_kes

            return {
                'success': True,
                'quote_response': quote_response,
                'error_message': False,

            }
        except UserError as ue:
            _logger.error(f"Error getting Uber Direct quote: {ue}")
            return {'success': False, 'price': 0.0, 'error_message': str(ue)}
        except Exception as e:
            _logger.exception(f"Unhandled error during Uber Direct quote from addresses: {e}")
            return {'success': False, 'price': 0.0, 'error_message': _("An unexpected error occurred during quote calculation.")}

    # Only for odoo
    def _get_uber_direct_quote(self,
                               dropoff_address_full,
                               order=None,
                               picking=None
                               ):
        """
        Helper method to get Uber Direct quote based on raw address data,
        suitable for direct calls in odoo.
        """

        self.ensure_one()

        if self.delivery_type != 'uber_direct':
            return {'success': False, 'price': 0.0, 'error_message': 'Incorrect carrier type for this method.'}, {}

        carrier_sudo = self.sudo()
        ecwid_stored_id = carrier_sudo.ecwid_stored_id
        if not ecwid_stored_id:
            raise UserError(_("Ecwid store_id is not configured in system parameters. Please contact administrator."))

        pickup_address_full = carrier_sudo.uber_direct_pickup_address
        pickup_latitude = self.pickup_latitude
        pickup_longitude = self.pickup_longitude
        pickup_contact_name = self.env.company.name
        pickup_contact_phone = self._sanitize_phone_for_uber(self.env.company.phone)
        pickup_notes = ""

        source_location_name = ''
        if picking and picking.location_id:
            source_location_name = picking.location_id.display_name.lower()
        elif order and order.warehouse_id:
            source_location_name = order.warehouse_id.name.lower()


        if 'vms' in source_location_name or 'village market' in source_location_name:
            vms_details = self._get_vms_details()
            pickup_address_full = self._format_address_for_uber(vms_details['pickup_address_components'])
            pickup_latitude = vms_details['pickup_latitude']
            pickup_longitude = vms_details['pickup_longitude']
            pickup_contact_name = vms_details['pickup_name']
            pickup_contact_phone = self._sanitize_phone_for_uber(vms_details['pickup_phone_number'])
            pickup_notes = vms_details.get('pickup_notes', '')

        if not pickup_address_full:
            company = self.env.company
            if company.partner_id:
                pickup_address_full = self._format_address_for_uber(company.partner_id)
            else:
                return {'success': False, 'price': 0.0, 'error_message': _("No default pickup address set on carrier and no company address found in Odoo.")}, {}

        if not pickup_address_full:
            return {'success': False, 'price': 0.0, 'error_message': _("Calculated pickup address is empty. Please configure.")}, {}

        if not dropoff_address_full:
            return {'success': False, 'price': 0.0, 'error_message': _("No valid destination address provided for delivery quote.")}, {}

        pickup_details_for_delivery = {
            'pickup_address': pickup_address_full,
            'pickup_latitude': pickup_latitude,
            'pickup_longitude': pickup_longitude,
            'pickup_name': pickup_contact_name,
            'pickup_phone_number': pickup_contact_phone,
            'pickup_notes': pickup_notes
        }

        quote_payload = {
            "pickup_address": pickup_address_full,
            "dropoff_address": dropoff_address_full,
            "external_store_id": ecwid_stored_id,
            "pickup_latitude": pickup_latitude,
            "pickup_longitude": pickup_longitude
        }
        _logger.info(f"Uber Direct quote payload: {json.dumps(quote_payload)}")

        try:
            quote_response = self._make_uber_direct_request('delivery_quotes',
                                                            method="POST",
                                                            data=quote_payload)

            estimated_fee = quote_response.get('fee')

            if estimated_fee is None:
                error_msg = _("Uber Direct response did not contain an estimated fee. Response: %s") % json.dumps(quote_response)
                _logger.error(error_msg)
                return {'success': False, 'price': 0.0, 'error_message': error_msg}, pickup_details_for_delivery

            fee_in_kes = estimated_fee / 100.0
            quote_response['fee'] = fee_in_kes
            return {
                'success': True,
                'quote_response': quote_response,
                'error_message': False,

            }, pickup_details_for_delivery
        except UserError as ue:
            _logger.error(f"Error getting Uber Direct quote: {ue}")
            return {'success': False, 'price': 0.0, 'error_message': str(ue)}, {}
        except Exception as e:
            _logger.exception(f"Unhandled error during Uber Direct quote from addresses: {e}")
            return {'success': False, 'price': 0.0, 'error_message': _("An unexpected error occurred during quote calculation.")}, {}

    def _format_address_for_odoo(self, partner_id):
        """
        Converts Odoo res.partner address data into a dictionary format
        suitable for Uber Direct API's address requirements.
        """
        if not partner_id:
            return {}

        return {
            'street': partner_id.street or '',
            'street2': partner_id.street2 or '',
            'city': partner_id.city or '',
            'state': partner_id.state_id.code if partner_id.state_id else '',
            'postalCode': partner_id.zip or '',
            'countryCode': partner_id.country_id.code if partner_id.country_id else '',
            'phone':  partner_id.phone or partner_id.mobile or '',
            'email': partner_id.email or '',
            'name': partner_id.name

        }

    def _format_address_for_uber(self, address_data):
        """
        Formats an address into a structured JSON string suitable for Uber Direct.
        """
        if not address_data:
            return ""

        street = ""
        street2 = ""
        city = ""
        zip_code = ""
        state_code = ""
        country_code = ""

        if isinstance(address_data, dict):
            street = address_data.get('street') or ""
            street2 = address_data.get('street2') or ""
            city = address_data.get('city') or ""
            zip_code = address_data.get('zip') or address_data.get('postalCode') or ""
            state_code = address_data.get('stateCode') or address_data.get('state') or ""
            country_code = address_data.get('countryCode') or address_data.get('country') or ""
        else:
            street = address_data.street or ""
            street2 = address_data.street2 or ""
            city = address_data.city or ""
            zip_code = address_data.zip or ""
            state_code = address_data.state_id.code if address_data.state_id else ""
            country_code = address_data.country_id.code if address_data.country_id else ""

        street_address_parts = [street]
        if street2:
            street_address_parts.append(street2)

        structured_address_dict = {
            "street_address": street_address_parts,
            "city": city,
            "state": state_code,
            "zip_code": zip_code,
            "country": "Kenya"
        }

        structured_address_dict = {k: v for k, v in structured_address_dict.items() if v}
        if not street_address_parts and "street_address" in structured_address_dict:
            del structured_address_dict["street_address"]

        return json.dumps(structured_address_dict)

    def _sanitize_phone_for_uber(self, phone):
        """Removes common non-numeric characters from a phone number."""
        if not phone:
            return ''
        return re.sub(r'[\s()-]', '', phone)

    def _uber_direct_send_shipping(self, pickings):
        """
        Handles the actual Uber Direct API calls (quote, create delivery) for each picking.
        This logic was previously in stock_picking.action_request_uber_pickup.
        """
        res = []
        for picking in pickings:
            try:
                if picking.picking_type_id.code != 'outgoing' or not picking.carrier_id:
                    raise UserError(_("This action is only applicable to outgoing delivery orders linked to a Sales Order."))

                if not picking.carrier_id or picking.carrier_id.delivery_type != 'uber_direct':
                    raise UserError(_("The linked sales order does not use an Uber Direct delivery method."))

                if picking.state not in ['assigned', 'confirmed','awaiting_courier', 'done']:

                    raise UserError(_("The delivery order must be in 'Ready' (Assigned/Confirmed) state to request Uber pickup."))

                if not picking.partner_id:
                    raise UserError(_("Missing recipient address on the delivery order. Cannot proceed with Uber Direct."))

                shipping_address_data = self._format_address_for_odoo(picking.partner_id)

                _logger.info(f"Using Odoo internal address for picking {picking.name}.")

                uber_direct_quote_id = False
                pickup_details_for_delivery = {}

                delivery_address = self._format_address_for_uber(shipping_address_data)

                try:
                    quote_out = self._get_uber_direct_quote(
                        delivery_address, order=picking.sale_id, picking=picking
                    )
                    if (
                        isinstance(quote_out, tuple)
                        and len(quote_out) == 2
                        and isinstance(quote_out[0], dict)
                    ):
                        quote_result, pickup_details_for_delivery = quote_out
                    else:
                        quote_result, pickup_details_for_delivery = quote_out, {}
                    if not quote_result.get('success'):
                        error_message = quote_result.get('error_message', 'Unknown error during Uber quote request.')
                        raise UserError(_(f"Failed to get Uber Direct quote: {error_message}"))

                    uber_direct_quote_id = quote_result.get('quote_response', {}).get('id')

                    if not uber_direct_quote_id:
                        _logger.error("Could not get Uber Direct quote_id from Uber Direct; response incomplete or invalid.")
                        raise UserError(_("Failed to get Uber Direct quote ID: incomplete response."))

                    _logger.info(f"Extracted Uber Direct Quote ID: {uber_direct_quote_id}.")

                except KeyError as e:
                    _logger.exception(f"Unexpected response structure from Uber quote API: Missing key {e}")
                    raise UserError(_(f"Failed to parse Uber Direct quote response due to unexpected format. Please contact administrator."))
                except UserError:
                    raise
                except Exception as e:
                    _logger.exception(f"An unexpected error occurred during Uber Direct quote retrieval: {e}")
                    raise UserError(_(f"An unexpected error occurred while getting Uber Direct quote: {e}"))

                shipping_address_data["dropoff_address"] = delivery_address

                try:
                    uber_delivery_result = self.create_uber_direct_delivery(
                                                                            shipping_address_data,
                                                                            picking,
                                                                            uber_direct_quote_id,
                                                                            pickup_details_for_delivery
                                                                            )

                    picking_record_values = {}
                    if uber_delivery_result and uber_delivery_result.get('success'):
                        uber_delivery_id = uber_delivery_result.get('delivery_id')
                        tracking_url = uber_delivery_result.get('tracking_url')
                        data = uber_delivery_result.get('uber_response') or {}

                        picking_record_values['external_delivery_id'] = data.get('id')
                        picking_record_values['tracking_url'] = data.get('tracking_url')
                        picking_record_values['courier_imminent'] = data.get('courier_imminent', False)
                        picking_record_values['delivery_id'] = uber_delivery_id
                        picking_record_values['tracking_url'] = tracking_url
                        picking_record_values['carrier_tracking_ref'] = uber_delivery_id
                        fee_cents = data.get("fee") or 0
                        picking_record_values["delivery_fee"] = fee_cents

                        courier = data.get('courier')
                        if courier:
                            picking_record_values['courier_name'] = courier.get('name')
                            picking_record_values['courier_phone'] = courier.get('phone_number')
                            picking_record_values['courier_vehicle_type'] = courier.get('vehicle_type')
                            picking_record_values['courier_vehicle_color'] = courier.get('vehicle_color')
                            picking_record_values['courier_vehicle_make'] = courier.get('vehicle_make')
                            picking_record_values['courier_vehicle_model'] = courier.get('vehicle_model')
                            picking_record_values['courier_license_plate'] = courier.get('vehicle_license_plate')

                            if courier.get('location'):
                                picking_record_values['courier_lat'] = courier['location'].get('lat')
                                picking_record_values['courier_lng'] = courier['location'].get('lng')
                        else:
                            picking_record_values['courier_name'] = ""
                            picking_record_values['courier_phone'] = ""
                            picking_record_values['courier_vehicle_type'] = ""
                            picking_record_values['courier_vehicle_color'] = ""
                            picking_record_values['courier_vehicle_make'] = ""
                            picking_record_values['courier_vehicle_model'] = ""
                            picking_record_values['courier_license_plate'] = ""
                            picking_record_values['courier_lat'] = 0.0
                            picking_record_values['courier_lng'] = 0.0

                        if data.get('status') == 'pending':
                            picking_record_values['delivery_status'] = 'Pending Courier Assignment'
                            picking_record_values['uber_delivery_workflow_state'] = 'pending_courier'

                        picking.write(
                            picking_record_values

                        )

                        message_body = Markup(f"Uber Direct delivery <b>{uber_delivery_id}</b> for Picking <b>{picking.name}</b> has been created and is <b>PENDING COURIER ASSIGNMENT</b>.")

                        picking.message_post(
                                body=message_body
                            )

                        _logger.info(f"Uber Direct delivery {uber_delivery_id} successfully requested for picking {picking.name}.")

                        res.append({
                            'exact_price': fee_cents / 100.0,
                            'tracking_number': uber_delivery_id,
                            'trans_id': None,
                            'success': True,
                            'warning_message': False,
                            'error_message': False,
                        })
                    else:
                        error_msg = uber_delivery_result.get('error_message', 'Unknown error during Uber Direct delivery creation.')
                        _logger.warning(f"Uber Direct delivery initiation failed for picking {picking.name}: {error_msg}")

                        res.append({
                            'exact_price': 0.0,
                            'tracking_number': False,
                            'trans_id': None,
                            'success': False,
                            'warning_message': False,
                            'error_message': error_msg,
                        })

                except UserError:
                    raise
                except Exception as e:
                    _logger.exception(f"An unexpected error occurred while requesting Uber Direct delivery for picking {picking.name}.")
                    raise UserError(_(f"An unexpected error occurred during Uber delivery request: {e}"))

            except UserError as e:
                _logger.exception(f"UserError during Uber Direct 'Send to Shipper' for picking {picking.name}: {e}")

                res.append({
                    'exact_price': 0.0,
                    'tracking_number': False,
                    'trans_id': None,
                    'success': False,
                    'warning_message': False,
                    'error_message': str(e),
                })
            except Exception as e:
                _logger.exception(f"Unexpected error during Uber Direct 'Send to Shipper' for picking {picking.name}: {e}")
                res.append({
                    'exact_price': 0.0,
                    'tracking_number': False,
                    'trans_id': None,
                    'success': False,
                    'warning_message': False,
                    'error_message': _(f"An unexpected error occurred: {str(e)}"),
                })
        return res

    # --- Override the standard send_shipping method on delivery.carrier ---
    def send_shipping(self, pickings):
        """
        Overrides the base send_shipping method to dispatch to Uber Direct logic
        if the carrier type is 'uber_direct'.
        """     

        uber_pickings = pickings.filtered(lambda p: p.carrier_id == self and self.delivery_type == 'uber_direct')
        results = []
        if uber_pickings:
            results.extend(self._uber_direct_send_shipping(uber_pickings))
        else:
            if not pickings:
                return []
            else:
                _logger.warning(f"send_shipping called for pickings not matching Uber Direct carrier: {pickings.mapped('name')}. Passing to super.")
                return super(DeliveryCarrier, self).send_shipping(pickings)

        all_errors = []
        for res_item in results:
            if not res_item.get('success'):
                picking_name = ""
                if res_item.get('picking_id'):
                    picking_name = self.env['stock.picking'].browse(res_item['picking_id']).display_name

                error_msg = res_item.get('error_message', _("An unknown error occurred."))

                if picking_name:
                    all_errors.append(f"{picking_name}: {error_msg}")
                else:
                    all_errors.append(error_msg)

        if all_errors:
            error_message_str = "\n".join(all_errors)
            _logger.error(f"Failed to process some Uber Direct deliveries: {error_message_str}")
            raise UserError(_("Could not process all Uber Direct deliveries:\n\n%s") % error_message_str)

        return results

    def get_tracking_link(self, picking):
        """
        Overrides the standard method to provide the Uber Direct tracking URL.
        This method is called by Odoo's 'Tracking' smart button or carrier_tracking_ref link.
        """
        if self.delivery_type == 'uber_direct' and picking.tracking_url:
            return picking.tracking_url

        return super(DeliveryCarrier, self).get_tracking_link(picking)

    def cancel_shipment(self, pickings):
        _logger.info(f"*** Entered custom cancel_shipping method for carrier {self.name} (ID: {self.id}) ***")
        _logger.info(f"  Delivery Type of this carrier: {self.delivery_type}")

        res = []
        for picking in pickings:
            carrier_sudo = self.sudo()
            _logger.info(f"Processing picking: {picking.name} (ID: {picking.id})")
            _logger.info(f"Picking state: {picking.state}")
            _logger.info(f"Picking sale_id: {picking.sale_id.name if picking.sale_id else 'N/A'}") 
            _logger.info(f"Picking uber_delivery_id: {picking.delivery_id}")

            _logger.debug(f"DEBUG: Entering try block for picking {picking.id}. uber_customer_id: {carrier_sudo.uber_direct_customer_id}")

            try:
                if self.delivery_type != 'uber_direct':
                    _logger.warning(f"Attempted to cancel picking {picking.name} with non-Uber Direct carrier {self.name}. Delegating to super.")
                    try:
                        super_res = super(DeliveryCarrier, self).cancel_shipment(picking)
                        if super_res:
                             res.extend(super_res)
                    except UserError:
                        raise
                    continue

                if not picking.delivery_id:
                    raise UserError(_("No Uber Delivery Reference found for picking %s. Cannot cancel." % picking.name))

                uber_customer_id = carrier_sudo.uber_direct_customer_id
                if not uber_customer_id:
                    raise UserError(_("Uber Direct customer_id is not configured on the carrier or system parameters. Cannot cancel delivery."))

                endpoint = f"/deliveries/{picking.delivery_id}/cancel"

                _logger.debug(f"DEBUG: Endpoint string prepared for _make_uber_direct_request: '{endpoint}'")

                cancel_response = self._make_uber_direct_request(endpoint, method="POST")

                if (
                    cancel_response
                    and isinstance(cancel_response, dict)
                    and cancel_response.get("status") == "canceled"
                ):
                    picking.write(
                        {
                            "delivery_status": "Canceled by Merchant",
                            "uber_delivery_workflow_state": "canceled_merchant",
                            "carrier_tracking_ref": False,
                            "tracking_url": False,
                        }
                    )
                    message_body = Markup(f"Uber Direct delivery <b>{picking.delivery_id}</b> for Picking <b>{picking.name}</b> has been <b>CANCELED</b> by Merchant.")
                    picking.message_post(body=message_body)
                    _logger.info(f"Uber Direct delivery {picking.delivery_id} cancelled successfully for picking {picking.name}.")
                    if picking.sale_id:
                        picking.sale_id.message_post(
                            body=message_body)
                        _logger.info(f"Sales Order {picking.sale_id.name} status updated to 'DELIVERED'.")

                    res.append({'id': picking.id, 'success': True, 'message': _("Uber Direct delivery cancelled successfully.")})
                else:
                    error_message = _(
                        "Received unexpected or empty response during cancellation confirmation."
                    )
                    if isinstance(cancel_response, dict) and cancel_response.get("message"):
                        error_message = cancel_response.get("message")

                    res.append(
                        {
                            "id": picking.id,
                            "success": False,
                            "message": str(error_message),
                        }
                    )

            except UserError as e:
                _logger.exception(f"UserError during Uber Direct cancellation for picking {picking.name}: {e}")
                res.append(
                    {
                        "id": picking.id,
                        "success": False,
                        "message": str(e),
                    }
                )
            except Exception as e:
                _logger.exception(f"Unexpected error during Uber Direct cancellation for picking {picking.name}: {e}")
                res.append({'id': picking.id, 'success': False, 'message': _("An unexpected error occurred during cancellation: %s" % str(e))})

        return res

    def rate_shipment(self, order):
        self.ensure_one()
        _logger.info(f"*** Entered rate_shipment for carrier {self.name} on order {order.name} ***")

        if self.delivery_type != 'uber_direct':
            _logger.info(" Carrier type is not 'uber_direct'. Delegating to super().rate_shipment.")
            return super().rate_shipment(order)

        try:
            partner = order.partner_shipping_id or order.partner_id

            destination_address = self._format_address_for_uber(partner)
            _logger.info(f"  Formatted destination address: {destination_address}")

            # Get quote result and keep any additional debug info in a
            # separate variable (do not shadow the translation helper `_`).
            quote_result, quote_debug = self._get_uber_direct_quote(
                destination_address,
                order=order
            )
            _logger.info(f"Result from _get_uber_direct_quote: {quote_result}")

            # Check if the quote acquisition was successful
            if not quote_result.get('success'):
                error_msg = quote_result.get('error_message', _("Uber Direct quote failed with an unspecified error."))
                _logger.error(f"  Uber Direct quote unsuccessful for order {order.name}: {error_msg}")
                return {
                    'success': False,
                    'price': 0.0,
                    'error_message': error_msg,
                    'warning_message': False,
                }

            estimated_fee = quote_result.get('quote_response', {}).get('fee')

            if estimated_fee is None:
                error_msg = _(
                    "Uber Direct quote response did not contain a valid 'fee'. "
                    "Raw quote_response: %s"
                ) % json.dumps(quote_result.get('quote_response'), indent=2)
                _logger.error(f"  Invalid quote response structure for order {order.name}: {error_msg}")
                return {
                    'success': False,
                    'price': 0.0,
                    'error_message': error_msg,
                    'warning_message': False,
                }
            if not isinstance(estimated_fee, (int, float)):
                error_msg = _(
                    "Uber Direct 'fee' is not a valid number. Value: %s"
                ) % estimated_fee
                _logger.error(f"  Invalid 'fee' type for order {order.name}: {error_msg}")
                return {
                    'success': False,
                    'price': 0.0,
                    'error_message': error_msg,
                    'warning_message': False,
                }

            company = self.company_id or order.company_id or self.env.company
            price = self.product_id._get_tax_included_unit_price(
                company,
                company.currency_id,
                order.date_order,
                'sale',
                fiscal_position=order.fiscal_position_id,
                product_price_unit=estimated_fee,
                product_currency=company.currency_id
            )
            _logger.info(f"Base price calculated: {price}")

            price = self.with_context(order=order)._apply_margins(price)
            carrier_price = price
            _logger.info(f"  Price after margins: {price}, carrier_price: {carrier_price}")

            amount_without_delivery = order._compute_amount_total_without_delivery()
            if (
                self.free_over
                and self._compute_currency(order, amount_without_delivery, 'pricelist_to_company') >= self.amount
            ):
                _logger.info(f"  Order {order.name} qualifies for free shipping.")
                return {
                    'success': True,
                    'price': 0.0,
                    'carrier_price': carrier_price,
                    'warning_message': _(
                        "The shipping is free since the order amount exceeds %.2f."
                    ) % self.amount,
                    'error_message': False,
                }

            _logger.info(f"  Successfully rated shipment for order {order.name}. Final price: {price}")
            return {
                'success': True,
                'price': price,
                'carrier_price': carrier_price,
                'warning_message': False,
                'error_message': False,
            }

        except UserError as e:
            _logger.exception(f"  UserError encountered during Uber Direct rate_shipment for order {order.name}: {e}")
            return {
                'success': False,
                'price': 0.0,
                'error_message': str(e),
                'warning_message': False,
            }
        except requests.exceptions.RequestException as e:
            _logger.exception(f"Network error during Uber Direct API call for order {order.name}: {e}")
            return {
                'success': False,
                'price': 0.0,
                'error_message': _("A network connection error occurred while trying to get Uber Direct rates. Please check your internet connection."),
                'warning_message': False,
            }
        except Exception as e:
            _logger.exception(
                f"  An unexpected error occurred in rate_shipment for order {order.name}: {e}"
            )
            return {
                'success': False,
                'price': 0.0,
                'error_message': _(
                    "An unexpected error occurred during Uber Direct price estimation: %s"
                ) % str(e),
                'warning_message': False,
            }

    def _uber_direct_list_deliveries(self, status_filter=None, initial_limit=50):
        self.ensure_one()
        if self.delivery_type != 'uber_direct':
            raise UserError(_("This method is only for Uber Direct carriers."))

        all_deliveries_data = []
        next_page_url = None

        initial_params = {'limit': initial_limit}
        if status_filter:
            initial_params['filter'] = status_filter
        current_request_target = "deliveries"
        current_request_params = initial_params

        while True:
            try:
                if next_page_url:
                    response = self._make_uber_direct_request(
                        next_page_url,
                        method='GET',
                        data=None
                    )
                else:
                    response = self._make_uber_direct_request(
                        current_request_target,
                        method='GET',
                        data=current_request_params
                    )

                current_page_deliveries = response.get('data', [])       

                all_deliveries_data.extend(current_page_deliveries)
                next_href_value = response.get('next_href')

                if next_href_value:

                    next_page_url = "".join(next_href_value.split("/")[-1])

                else:
                    break

            except UserError:
                raise
            except Exception as e:
                _logger.exception("Error fetching Uber Direct deliveries page from URL: %s", next_page_url or current_request_target)
                raise UserError(_("Error fetching deliveries from Uber Direct: %s") % str(e))

        return all_deliveries_data

    def _uber_direct_get_delivery_details(self, uber_delivery_id):
        self.ensure_one()
        if self.delivery_type != 'uber_direct':
            raise UserError(_("This method is only for Uber Direct carriers."))

        details_endpoint = f"deliveries/{uber_delivery_id}"
        try:
            details_data = self._make_uber_direct_request(details_endpoint, method='GET')

            return details_data

        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error fetching Uber Direct delivery details.")
            raise UserError(_("Error fetching delivery details from Uber Direct: %s") % str(e))

    def _uber_direct_update_delivery_api(self, uber_delivery_id, payload):
        """
        Sends a PATCH request to Uber Direct API to update specific fields of a delivery.
        :param uber_delivery_id: The ID of the Uber Direct delivery to update.
        :param payload: A dictionary with the fields to update (e.g., {'pickup': {'notes': 'New Notes'}}).
                        This will be JSON-encoded before sending.
        :return: The API response data for the updated delivery.
        """
        self.ensure_one()
        if self.delivery_type != 'uber_direct':
            raise UserError(_("This method is only for Uber Direct carriers."))

        update_endpoint = f"deliveries/{uber_delivery_id}"
        try:
            response_data = self._make_uber_direct_request(
                update_endpoint,
                method='POST',
                data=payload
            )
            return response_data
        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error updating Uber Direct delivery ID: %s with payload: %s", uber_delivery_id, payload)
            raise UserError(_("Error updating delivery on Uber Direct: %s") % str(e))
