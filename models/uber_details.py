import json
from odoo import models, fields, api, _
from odoo.exceptions import UserError
import logging
from datetime import datetime, timezone


_logger = logging.getLogger(__name__)


# Helper function for parsing Uber datetime strings
def _parse_uber_datetime(datetime_str):
    if not datetime_str:
        return False

    # Standardize 'Z' to '+00:00' for fromisoformat compatibility
    if datetime_str.endswith('Z'):
        datetime_str = datetime_str.replace('Z', '+00:00')

    try:
        dt_object = datetime.fromisoformat(datetime_str)        
        # If timezone info is present, convert to UTC and remove tzinfo for Odoo storage
        if dt_object.tzinfo is not None and dt_object.tzinfo.utcoffset(dt_object) is not None:
            dt_object = dt_object.astimezone(timezone.utc).replace(tzinfo=None)
        return dt_object

    except ValueError:
        _logger.warning("Could not parse Uber Direct datetime string: %s", datetime_str)
        return False


# --- Abstract Model for Common Delivery Details (Good for reusability) ---
class UberDirectDeliveryDetailsBase(models.AbstractModel):
    _name = 'uber.direct.delivery.details.base'
    _description = 'Uber Direct Delivery Details Base (Abstract)'

    # --- TOP LEVEL FIELDS ---
    uber_delivery_id = fields.Char('Delivery ID', readonly=True, index=True, copy=False) 
    delivery_status = fields.Char('Delivery Status', readonly=True)
    tracking_url = fields.Char('Tracking URL', readonly=True)
    delivery_fee = fields.Float('Delivery Fee', readonly=True)
    currency_id = fields.Many2one('res.currency', string='Currency', readonly=True)
    created_at = fields.Datetime('Created At', readonly=True)
    updated_at = fields.Datetime('Last Updated', readonly=True)
    external_id = fields.Char('External Ref', readonly=True)

    sale_order_id = fields.Many2one(
        'sale.order',
        string='Sales Order',
        compute='_compute_sale_order_id',
        store=True,
        help="Click to navigate to the related sales order."
    )

    # --- PICKUP FIELDS ---
    pickup_name = fields.Char('Pickup Name', readonly=True)
    pickup_phone = fields.Char('Pickup Phone', readonly=True)
    pickup_address_formatted = fields.Text('Pickup Address', readonly=True)
    pickup_notes = fields.Text('Pickup Notes', readonly=True)
    pickup_eta_string = fields.Char('Pickup ETA (Uber String)', readonly=True)
    pickup_eta = fields.Datetime('Pickup ETA', readonly=True)
    pickup_deadline = fields.Datetime('Pickup Deadline', readonly=True)

    # --- DROPOFF FIELDS ---
    dropoff_name = fields.Char('Dropoff Name', readonly=True)
    dropoff_phone = fields.Char('Dropoff Phone', readonly=True)
    dropoff_address_formatted = fields.Text('Dropoff Address', readonly=True)
    dropoff_notes = fields.Text('Dropoff Notes', readonly=True)
    dropoff_eta_string = fields.Char('Dropoff ETA (Uber String)', readonly=True)
    dropoff_eta = fields.Datetime('Dropoff ETA', readonly=True)
    dropoff_deadline = fields.Datetime('Dropoff Deadline', readonly=True)

    # --- MANIFEST FIELDS ---
    manifest_reference = fields.Char('Manifest Ref', readonly=True)
    manifest_description = fields.Text('Manifest Description', readonly=True)
    manifest_total_value = fields.Float('Manifest Value', readonly=True)

    # --- COURIER FIELDS ---
    courier_name = fields.Char('Courier Name', readonly=True)
    courier_phone = fields.Char('Courier Phone', readonly=True)

    # --- RAW DATA ---
    raw_delivery_details = fields.Text('Raw Delivery Details (JSON)', readonly=True)

    @api.depends('external_id')
    def _compute_sale_order_id(self):
        """
        Finds the related sales order record based on the external_id text.
        """
        for picking in self:
            if picking.external_id:
                sale_order = self.env['sale.order'].search([('name', '=', picking.external_id)], limit=1)
                picking.sale_order_id = sale_order.id
            else:
                picking.sale_order_id = False

    # Helper method to populate fields from a dictionary (reusable)
    def _populate_from_uber_details(self, details_dict):
        # Top-level fields

        self.uber_delivery_id = details_dict.get('id')
        self.delivery_status = details_dict.get('status')
        self.tracking_url = details_dict.get('tracking_url')
        self.delivery_fee = details_dict.get('fee') / 100.0 if details_dict.get('fee') else 0.0
        currency_name = details_dict.get('currency').upper() if details_dict.get('currency') else None
        self.currency_id = self.env['res.currency'].search([('name', '=', currency_name)], limit=1).id if currency_name else False

        self.created_at = _parse_uber_datetime(details_dict.get('created'))
        self.updated_at = _parse_uber_datetime(details_dict.get('updated'))
        self.external_id = details_dict.get('external_id')

        company = self.env.company
        company_partner = company.partner_id
        self.pickup_address_formatted = ", ".join(filter(None, [
            company_partner.street,
            company_partner.street2,
            company_partner.city,
            company_partner.state_id.name if company_partner.state_id else '',
            company_partner.zip,
            company_partner.country_id.name if company_partner.country_id else ''
        ]))

        # Pickup details
        pickup = details_dict.get('pickup', {})
        self.pickup_name = pickup.get('contact_name') or pickup.get('name')
        self.pickup_phone = pickup.get('phone_number')
        self.pickup_notes = pickup.get('notes')
        self.pickup_eta_string = pickup.get('eta')
        self.pickup_eta = _parse_uber_datetime(details_dict.get('pickup_eta'))
        self.pickup_deadline = _parse_uber_datetime(details_dict.get('dropoff_deadline'))
        self.pickup_address_formatted = ", ".join(filter(None, [
            company_partner.street,
            company_partner.street2,
            company_partner.city,
            company_partner.state_id.name if company_partner.state_id else '',
            company_partner.zip,
            company_partner.country_id.name if company_partner.country_id else ''
        ]))

        # Dropoff details
        dropoff = details_dict.get('dropoff', {})
        self.dropoff_name = dropoff.get('contact_name') or dropoff.get('name')
        self.dropoff_phone = dropoff.get('phone_number')
        self.dropoff_notes = dropoff.get('notes')
        self.dropoff_eta_string = dropoff.get('eta')
        self.dropoff_eta = _parse_uber_datetime(dropoff.get('dropoff_eta'))
        self.dropoff_deadline = _parse_uber_datetime(dropoff.get('dropoff_deadline'))
        detailed_dropoff_address = dropoff.get('detailed_address', {})
        self.dropoff_address_formatted = ", ".join(filter(None, [
            detailed_dropoff_address.get('street_address_1'),
            detailed_dropoff_address.get('street_address_2'),
            detailed_dropoff_address.get('city'),
            detailed_dropoff_address.get('state'),
            detailed_dropoff_address.get('zip_code'),
            detailed_dropoff_address.get('country')
        ]))

        # Manifest details
        manifest = details_dict.get('manifest', {})
        self.manifest_reference = manifest.get('reference')
        self.manifest_description = manifest.get('description')
        self.manifest_total_value = manifest.get('total_value')

        # Courier details
        courier = details_dict.get('courier', {}) or {}
        self.courier_name = courier.get('name')
        self.courier_phone = courier.get('phone_number')

        # Store raw JSON for debugging
        self.raw_delivery_details = json.dumps(details_dict, indent=2, default=str)


# --- IMPORTANT: UberDirectManifestItem is now a PERSISTENT Model ---
# It should be persistent if it's a child of a persistent model (UberDirectDeliveryRecord)
class UberDirectManifestItem(models.Model):
    _name = 'uber.direct.manifest.item'
    _description = 'Uber Direct Delivery Manifest Item'

    # The parent_id field for polymorphic One2many
    # It stores the model name and the record ID of its parent
    parent_id = fields.Reference(
        selection=[
            ('uber.direct.delivery.record', 'Delivery Record'),
            ('uber.direct.get.delivery.wizard', 'Delivery Wizard'),
        ],
        string='Parent Record',
        ondelete='cascade',
        required=False
    )
    name = fields.Char('Item Name', readonly=True)
    quantity = fields.Integer('Quantity', readonly=True)
    size = fields.Char('Size', readonly=True)
    price = fields.Float('Price', readonly=True)
    weight = fields.Float('Weight (kg)', readonly=True)
    dimensions = fields.Char('Dimensions (LxHxD cm)', readonly=True)


# This model will store actual delivery data permanently
class UberDirectDeliveryRecord(models.Model):
    _name = 'uber.direct.delivery.record'
    _description = 'Uber Direct Delivery Record'
    _inherit = ['uber.direct.delivery.details.base']
    status_filter = fields.Char('Status Filter', help="Optional: Filter deliveries by status (e.g., 'completed', 'active')")

    # Link to manifest items. Inverse field is 'parent_id' on uber.direct.manifest.item
    manifest_item_ids = fields.One2many(
        'uber.direct.manifest.item',
        'parent_id',
        string='Manifest Items',
        readonly=False
    )

    def action_view_sales_order(self):
        """
        Searches for a sales order using the external_id and redirects the user.
        """
        self.ensure_one()
        sales_order = self.env['sale.order'].search([('name', '=', self.external_id)], limit=1)

        if sales_order:
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'sale.order',
                'view_mode': 'form',
                'res_id': sales_order.id,
                'target': 'current',
                'flags': {'action_is_exception': True},
            }
        else:
            raise models.UserError("No sales order found for this external reference.")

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

    def action_refresh_uber_deliveries(self):
        uber_carrier = self.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)

        if not uber_carrier:
            raise UserError(_("Uber Direct delivery carrier is not configured."))

        fetched_record_ids = []
        try:
            # Call the carrier method to get raw delivery data
            all_raw_deliveries_data = uber_carrier._uber_direct_list_deliveries(status_filter=self.status_filter)

            for raw_delivery_data in all_raw_deliveries_data:

                uber_delivery_id = raw_delivery_data.get('id')

                # Find existing record or create a new one
                delivery_record = self.env['uber.direct.delivery.record'].sudo().search(
                    [('uber_delivery_id', '=', uber_delivery_id)], limit=1
                )

                if not delivery_record:
                    # Create new uber.direct.delivery.record
                    delivery_record = self.env['uber.direct.delivery.record'].sudo().create({'uber_delivery_id': uber_delivery_id})

                # Call the update method ON the specific delivery_record instance
                delivery_record._update_picking_status(raw_delivery_data)

                # Populate common fields using the helper method on the new/existing record
                delivery_record._populate_from_uber_details(raw_delivery_data)

                # Clear and re-create manifest items for this specific delivery_record
                delivery_record.manifest_item_ids = [(5, 0, 0)] # Clear all existing manifest items
                manifest_items_commands = []
                for item_data in raw_delivery_data.get('manifest_items', []):
                    dimensions = item_data.get('dimensions', {})
                    dimensions_str = f"{dimensions.get('length', '')}x{dimensions.get('height', '')}x{dimensions.get('depth', '')} cm"
                    manifest_items_commands.append((0, 0, {
                        'name': item_data.get('name'),
                        'quantity': item_data.get('quantity'),
                        'size': item_data.get('size'),
                        'price': item_data.get('price'),
                        'weight': item_data.get('weight'),
                        'dimensions': dimensions_str,
                    }))
                # delivery_record.manifest_item_ids = manifest_items_commands

                fetched_record_ids.append(delivery_record.id)

        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error fetching Uber Direct deliveries for list.")
            raise UserError(_("Error fetching deliveries from Uber Direct: %s") % str(e))

        # IMPORTANT: Return an action to the main, persistent list view of uber.direct.delivery.record
        # This will close the wizard pop-up and open the full-screen list.
        return {
            'name': _('Uber Direct Deliveries'),
            'type': 'ir.actions.act_window',
            'res_model': 'uber.direct.delivery.record',
            'view_mode': 'list,form',
            'target': 'current',
            'domain': [('id', 'in', fetched_record_ids)],
            'help': _("No Uber Direct Deliveries found matching your search criteria."),
        }

    def _update_picking_status(self, details):

        try:
            # fetch the odoo picking details
            Picking = self.env['stock.picking'].sudo()

            picking = Picking.search([('delivery_id', '=', details.get("id"))], limit=1)

            if not picking:
                _logger.info("Uber delivery '%s' has no linked stock picking in Odoo. This is normal for externally created deliveries.", details.get("id"))
                return

            uber_status = details.get('status')

            courier_imminent_status = details.get('courier_imminent', None)

            update_vals = {}

            if uber_status:
                mapped_char_status = self._map_uber_status_to_odoo(uber_status, courier_imminent_status)

                if picking.sale_id:
                    sale_order_update_vals = {}
                    mapped_ecwid_fulfillment_status_so = self._map_uber_status_to_ecwid_fulfillment(uber_status)
                    if mapped_ecwid_fulfillment_status_so and picking.sale_id.ecwid_fulfillment_status != mapped_ecwid_fulfillment_status_so:
                        sale_order_update_vals['ecwid_fulfillment_status'] = mapped_ecwid_fulfillment_status_so
                        picking.sale_id.with_context(tracking_disable=True).write(sale_order_update_vals)
                        _logger.info(f"Uber Direct Webhook: Successfully updated Sale Order '{picking.sale_id.name}' (ID: {picking.sale_id.id}) ecwid_fulfillment_status to '{mapped_ecwid_fulfillment_status_so}'.")

                update_vals['delivery_status'] = mapped_char_status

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

            if update_vals:
                picking.with_context(tracking_disable=True).write(update_vals)
                _logger.info(f"Updated Picking {picking.name} with values: {update_vals}")
        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error updating picking status for Uber Direct delivery.")
            raise UserError(_("An error occurred while updating the picking status: %s") % str(e))

    def fetch_delivery_details(self):
        """
        Fetches the latest delivery details from Uber Direct for the current record
        and updates its fields.
        """
        self.ensure_one()

        if not self.uber_delivery_id:
            raise UserError(_("No Uber Delivery ID found for this record. Cannot update details."))

        # Find the Uber Direct carrier configuration
        uber_carrier = self.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)

        if not uber_carrier:
            raise UserError(_("Uber Direct delivery carrier is not configured. Please contact your administrator."))

        try:

            details = uber_carrier._uber_direct_get_delivery_details(self.uber_delivery_id)

            self._update_picking_status(details)
            _logger.info(f"Updated Picking {self.name}")

            # Update the fields of the current record from the fetched details
            self._populate_from_uber_details(details)

            # If you also need to update manifest items directly on the record: TODO
            self.manifest_item_ids = [(5, 0, 0)]
            manifest_items_commands = []
            for item_data in details.get('manifest_items', []):
                dimensions = item_data.get('dimensions', {})
                dimensions_str = f"{dimensions.get('length', '')}x{dimensions.get('height', '')}x{dimensions.get('depth', '')} cm" if dimensions else ''
                manifest_items_commands.append((0, 0, {
                    'name': item_data.get('name'),
                    'quantity': item_data.get('quantity'),
                    'size': item_data.get('size'),
                    'price': item_data.get('price'),
                    'weight': item_data.get('weight'),
                    'dimensions': dimensions_str,
                    'parent_id': ('uber.direct.delivery.record',self.id)
                }))

            # self.manifest_item_ids = manifest_items_commands

            # Return a simple notification to the user
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'message': 'Delivery details successfully updated from Uber Direct!',
                    'type': 'success',
                    'sticky': False,
                }
            }

        except UserError:
            # Re-raise UserErrors as they are intended for the user
            raise
        except Exception as e:
            # Log unexpected errors and raise a generic UserError
            _logger.exception(f"Error updating Uber Direct delivery details for record {self.id} (Uber ID: {self.uber_delivery_id})")
            raise UserError(_("An unexpected error occurred while fetching delivery details from Uber Direct: %s") % str(e))


# --- UberDirectListDeliveriesWizard (Fetches data and redirects to main list) ---
class UberDirectListDeliveriesWizard(models.TransientModel):
    _name = 'uber.direct.list.deliveries.wizard'
    _description = 'Fetch Multiple Uber Direct Deliveries'

    status_filter = fields.Char('Status Filter', help="Optional: Filter deliveries by status (e.g., 'completed', 'active')")

    def fetch_deliveries(self):
        self.ensure_one()
        uber_carrier = self.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)

        if not uber_carrier:
            raise UserError(_("Uber Direct delivery carrier is not configured."))

        fetched_record_ids = []
        try:
            # Call the carrier method to get raw delivery data
            all_raw_deliveries_data = uber_carrier._uber_direct_list_deliveries(status_filter=self.status_filter)

            for raw_delivery_data in all_raw_deliveries_data:
                uber_delivery_id = raw_delivery_data.get('id')

                # Find existing record or create a new one
                delivery_record = self.env['uber.direct.delivery.record'].sudo().search(
                    [('uber_delivery_id', '=', uber_delivery_id)], limit=1
                )

                if not delivery_record:
                    # Create new uber.direct.delivery.record
                    delivery_record = self.env['uber.direct.delivery.record'].sudo().create({'uber_delivery_id': uber_delivery_id})

                # Call the update method ON the specific delivery_record instance
                delivery_record._update_picking_status(raw_delivery_data)

                # Populate common fields using the helper method on the new/existing record
                delivery_record._populate_from_uber_details(raw_delivery_data)

                # Clear and re-create manifest items for this specific delivery_record
                delivery_record.manifest_item_ids = [(5, 0, 0)] # Clear all existing manifest items
                manifest_items_commands = []
                for item_data in raw_delivery_data.get('manifest_items', []):
                    dimensions = item_data.get('dimensions', {})
                    dimensions_str = f"{dimensions.get('length', '')}x{dimensions.get('height', '')}x{dimensions.get('depth', '')} cm"
                    manifest_items_commands.append((0, 0, {
                        'name': item_data.get('name'),
                        'quantity': item_data.get('quantity'),
                        'size': item_data.get('size'),
                        'price': item_data.get('price'),
                        'weight': item_data.get('weight'),
                        'dimensions': dimensions_str,
                    }))
                # delivery_record.manifest_item_ids = manifest_items_commands

                fetched_record_ids.append(delivery_record.id)

        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error fetching Uber Direct deliveries for list.")
            raise UserError(_("Error fetching deliveries from Uber Direct: %s") % str(e))

        # IMPORTANT: Return an action to the main, persistent list view of uber.direct.delivery.record
        # This will close the wizard pop-up and open the full-screen list.
        return {
            'name': _('Uber Direct Deliveries'),
            'type': 'ir.actions.act_window',
            'res_model': 'uber.direct.delivery.record',
            'view_mode': 'list,form',
            'target': 'current',
            'domain': [('id', 'in', fetched_record_ids)],
            'help': _("No Uber Direct Deliveries found matching your search criteria."),
        }


# --- UberDirectGetDeliveryWizard (Gets single delivery details and populates itself) ---
class UberDirectGetDeliveryWizard(models.TransientModel):
    _name = 'uber.direct.get.delivery.wizard'
    _description = 'Get Specific Uber Direct Delivery Details'
    _inherit = 'uber.direct.delivery.details.base'

    uber_delivery_id_input = fields.Char('Uber Delivery ID',
                                         required=True,
                                         help="Enter the Uber Direct Delivery ID to fetch its details.")

    # One2many for manifest items, specifically for this wizard instance
    manifest_item_ids = fields.One2many(
        'uber.direct.manifest.item',
        'parent_id',
        string='Manifest Items',
        readonly=True
    )

    # raw_delivery_details field inherited from uber.direct.delivery.details.base
    def fetch_delivery_details(self):
        self.ensure_one()
        uber_carrier = self.env['delivery.carrier'].sudo().search([('delivery_type', '=', 'uber_direct')], limit=1)

        if not uber_carrier:
            raise UserError(_("Uber Direct delivery carrier is not configured."))

        try:
            # Call the carrier method to get raw delivery data for a single ID
            details = uber_carrier._uber_direct_get_delivery_details(self.uber_delivery_id_input)

            # Populate common fields of the wizard using the helper method
            self._populate_from_uber_details(details)

            self.manifest_item_ids = [(5, 0, 0)]
            manifest_items_commands = []
            for item_data in details.get('manifest_items', []):
                dimensions = item_data.get('dimensions', {})
                dimensions_str = f"{dimensions.get('length', '')}x{dimensions.get('height', '')}x{dimensions.get('depth', '')} cm"
                manifest_items_commands.append((0, 0, {
                    'name': item_data.get('name'),
                    'quantity': item_data.get('quantity'),
                    'size': item_data.get('size'),
                    'price': item_data.get('price'),
                    'weight': item_data.get('weight'),
                    'dimensions': dimensions_str,
                }))
            # self.manifest_item_ids = manifest_items_commands

            return {
                'name': _('Uber Direct Delivery Details'),
                'type': 'ir.actions.act_window',
                'res_model': 'uber.direct.get.delivery.wizard',
                'res_id': self.id,
                'view_mode': 'form',
                'target': 'new'
            }

        except UserError:
            raise
        except Exception as e:
            _logger.exception("Error fetching Uber Direct delivery details for single lookup.")
            raise UserError(_("Error fetching delivery details from Uber Direct: %s") % str(e))