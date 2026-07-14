
from odoo import fields, models, api, _
from odoo.exceptions import UserError, ValidationError
import logging
from markupsafe import Markup



_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    uber_delivery_workflow_state = fields.Selection([
        ('draft', 'Draft (Uber)'),
        ('pending_courier', 'Pending Courier Assignment'),
        ('courier_pickup_en_route', 'Courier En Route to Pickup'),
        ('courier_pickup_imminent', 'Courier Arriving at Pickup'),
        ('pickup_complete', 'Pickup Completed'),
        ('courier_dropoff_en_route', 'Courier En Route to Dropoff'),
        ('courier_dropoff_imminent', 'Courier Arriving at Dropoff'),
        ('delivered', 'Delivered'),
        ('canceled_uber', 'Canceled by Uber Direct'),
        ('canceled_merchant', 'Canceled by Merchant'),
        ('returned', 'Returned by Uber'),
        ('done_picking', 'Odoo Picking Done'),
    ], string='Uber Delivery Workflow Status', default='draft', copy=False)

    delivery_id = fields.Char(
        string='Uber Delivery Reference',
        copy=False,
        help="The unique ID provided by Uber Direct for this delivery."
    )
    tracking_url = fields.Char(
        string='Uber Tracking URL',
        copy=False,
        help="URL to track the Uber Direct delivery."
    )

    currency_id = fields.Many2one(
        'res.currency',
        string='Currency',
        default=lambda self: self.env.company.currency_id,
        required=False,
        help="The currency used to record the delivery fee."
    )

    external_delivery_id = fields.Char(string='External Delivery ID', copy=False, index=True,
                                       help="ID from the external delivery system")
    courier_name = fields.Char(string='Courier Name')
    courier_phone = fields.Char(string='Courier Phone')
    courier_vehicle_type = fields.Char(string='Courier Vehicle Type')
    courier_vehicle_color = fields.Char(string='Courier Vehicle Color')
    courier_vehicle_make = fields.Char(string='Courier Vehicle Make')
    courier_vehicle_model = fields.Char(string='Courier Vehicle Model')
    courier_license_plate = fields.Char(string='Courier Vehicle Plate')
    courier_lat = fields.Float(string='Courier Latitude', digits=(16, 7))
    courier_lng = fields.Float(string='Courier Longitude', digits=(16, 7))
    courier_imminent = fields.Boolean(string='Courier Imminent', 
                                      copy=False,help="Flag that is set to true when the courier is 1 minute away from the pickup or dropoff location.")
    delivery_fee = fields.Monetary(string='Delivery Fee', currency_field='currency_id')
    delivery_status = fields.Char(string='Delivery Status')

    x_uber_deliverable_action = fields.Selection([
        ('deliverable_action_meet_at_door', 'Meet at Door'),
        ('deliverable_action_leave_at_door', 'Leave at Door'),
    ], string='Uber Deliverable Action', default='deliverable_action_meet_at_door',
       help="Specify the primary action for the courier to take on a delivery for Uber Direct.")

    x_pickup_notes = fields.Char(string='Pickup Notes', help="Specific instructions for the courier at the pickup location.")

    # Pickup Schedule Fields
    x_uber_pickup_ready_dt = fields.Datetime(
        string='Uber Pickup Ready By',
        help="Beginning of the window when an order must be picked up for Uber Direct."
    )
    x_uber_pickup_deadline_dt = fields.Datetime(
        string='Uber Pickup Deadline',
        help="End of the window when an order may be picked up for Uber Direct."
    )

    # Dropoff Schedule Fields
    x_uber_dropoff_ready_dt = fields.Datetime(
        string='Uber Dropoff Ready By',
        help="Beginning of the window when an order must be dropped off for Uber Direct."
    )
    x_uber_dropoff_deadline_dt = fields.Datetime(
        string='Uber Dropoff Deadline',
        help="End of the window when an order must be dropped off for Uber Direct."

    )

    x_uber_pickup_eta = fields.Datetime(string='Pickup ETA (Uber)', copy=False,
                                        help="Estimated Time of Arrival at pickup location (UTC).")
    x_uber_dropoff_eta = fields.Datetime(string='Dropoff ETA (Uber)', copy=False,
                                         help="Estimated Time of Arrival at dropoff location (UTC).")

    x_uber_undeliverable_action = fields.Selection([
        ('return', 'Return to Sender'),
        ('leave_at_door', 'Leave at Door'),
        ('discard', 'Discard Package'),
    ], string='Uber Undeliverable Action', default='return',
       help="What to do if the delivery cannot be completed via Uber Direct.")

    # --- New Dropoff Verification Fields ---
    # Signature Requirement
    x_uber_dropoff_signature_enabled = fields.Boolean(
        string='Require Signature (Uber)',
        help='If true, a signature must be collected at dropoff.'
    )
    x_uber_dropoff_signature_collect_name = fields.Boolean(
        string='Collect Signer Name (Uber)',
        help='If true, the signer\'s name must be collected.'
    )
    x_uber_dropoff_signature_collect_relationship = fields.Boolean(
        string='Collect Signer Relationship (Uber)',
        help='If true, the signer\'s relationship to recipient must be collected.'
    )

    # Barcode Requirements (One2many to a new model)
    x_uber_dropoff_barcodes_ids = fields.One2many(
        'uber.delivery.barcode', 'picking_id', string='Dropoff Barcodes (Uber)',
        help='Specific barcodes that must be scanned at dropoff.'
    )

    # Pincode Requirement
    x_uber_dropoff_pincode_enabled = fields.Boolean(
        string='Require PIN Code (Uber)',
        help='If true, a PIN code must be verified at dropoff.'
    )
    # Note: If Uber allows you to provide a specific PIN, you'd add:
    # x_uber_dropoff_pincode_value = fields.Char(string='Specific PIN Code', help='The exact PIN to be verified.')

    # Identification Requirement
    x_uber_dropoff_identification_min_age = fields.Integer(
        string='Min Age for ID Check (Uber)',
        help='Minimum age requirement for identification verification at dropoff.'
    )

    # Picture Requirement
    x_uber_dropoff_picture_required = fields.Boolean(
        string='Require Picture Proof (Uber)',
        help='If true, the courier must capture an image as proof of delivery.'
    )

    # New Dropoff Notes Field
    x_uber_dropoff_notes = fields.Char(
        string='Dropoff Notes (Uber)',
        help="Additional instructions for the courier at the dropoff location. Limited to 280 characters.",
        size=280
    )

    # Refund
    x_uber_refund_id = fields.Char("Uber Refund ID", copy=False,
                                   help="Unique identifier for the refund request from Uber Direct.")
    x_uber_total_partner_refund = fields.Monetary(
        "Uber Partner Refund Amount",
        currency_field='x_uber_refund_currency_id',
        help="Total amount the partner is liable for to customers (in main currency unit)."
    )
    x_uber_total_uber_refund = fields.Monetary(
        "Uber Uber Refund Amount",
        currency_field='x_uber_refund_currency_id',
        help="Total amount Uber will adjust on billing (in main currency unit)."
    )
    x_uber_refund_currency_id = fields.Many2one(
        'res.currency',
        string="Refund Currency",
        help="The currency in which the refund amounts are specified."
    )
    x_uber_refund_reason = fields.Text(
        "Uber Refund Reason",
        help="Concatenated reason and party at fault for the refund."
    )
    x_uber_refund_requested_at = fields.Datetime(
        "Refund Requested At",
        help="Timestamp when the refund event was generated by Uber."
    )

    # --- Odoo-side validation for conflicts (Keep this from before, adjust if needed) ---
    @api.constrains(
        'x_uber_undeliverable_action',
        'x_uber_deliverable_action',
        'x_uber_dropoff_signature_enabled',
        'x_uber_dropoff_pincode_enabled',
        'x_uber_dropoff_identification_min_age'
    )
    def _check_uber_delivery_constraints(self):
        for rec in self:
            # Constraint for UndeliverableAction
            if rec.x_uber_undeliverable_action == 'leave_at_door' and \
               (rec.x_uber_dropoff_signature_enabled or
                rec.x_uber_dropoff_pincode_enabled or
                rec.x_uber_dropoff_identification_min_age > 0):
                raise ValidationError(
                    "Uber Direct: 'Leave at Door' undeliverable action cannot be combined "
                    "with Signature, PIN, or ID Verification requirements."
                )

            # NEW Constraint for DeliverableAction
            if rec.x_uber_deliverable_action == 'deliverable_action_leave_at_door' and \
               (rec.x_uber_dropoff_signature_enabled or rec.x_uber_dropoff_pincode_enabled or
                rec.x_uber_dropoff_identification_min_age > 0):
                raise ValidationError(
                    "Uber Direct: 'Leave at Door' deliverable action cannot be combined "
                    "with Signature, PIN, or ID Verification requirements. Photo confirmation "
                    "will be automatically applied for 'Leave at Door' deliverable action."
                )

    def action_update_uber_delivery(self):
        """
        Action to update the Uber Direct delivery details based on current Odoo picking fields.
        This method will iterate through selected pickings and send updates to Uber.
        """

        for picking in self:

            payload = {}
            if picking.delivery_type != 'uber_direct':
                raise UserError(_("This picking is not configured for Uber Direct delivery."))
            if not picking.delivery_id:
                raise UserError(_("No Uber Delivery Reference found for picking %s. "
                                  "A delivery must be created before it can be updated.") % picking.name)

            if picking.uber_delivery_workflow_state in ['pickup_complete', 'courier_dropoff_en_route', 'delivered', 'canceled_uber', 'canceled_merchant', 'returned']:             
                raise UserError(_("Cannot update manifest reference for Uber Direct delivery in current state '%s'.") % picking.uber_delivery_workflow_state)

            if picking.x_uber_dropoff_notes:
                payload['dropoff_notes'] = picking.x_uber_dropoff_notes

            if picking.x_pickup_notes:
                payload['pickup_notes'] = picking.x_pickup_notes

            if picking.name:
                payload['manifest_reference'] = picking.name
        
            if picking.partner_id and picking.partner_id.partner_latitude and picking.partner_id.partner_longitude:
                payload['dropoff_latitude'] = picking.partner_id.partner_latitude
                payload['dropoff_longitude'] = picking.partner_id.partner_longitude
            else:
                _logger.warning("No dropoff latitude/longitude found for picking %s. These fields will not be updated on Uber.", picking.name)

            dropoff_verification = {}

            barcodes_list = []

            if picking.x_uber_dropoff_barcodes_ids:
                for barcode_rec in picking.x_uber_dropoff_barcodes_ids:
                    if barcode_rec.value and barcode_rec.type:
                        barcodes_list.append({
                            "value": barcode_rec.value,
                            "type": barcode_rec.type,
                        })
                if barcodes_list:
                    dropoff_verification['barcodes'] = barcodes_list

            if picking.x_uber_dropoff_signature_enabled:
                payload['requires_dropoff_signature'] = True

            if picking.x_uber_dropoff_identification_min_age > 0:
                payload['requires_id'] = True

            if barcodes_list:
                payload['dropoff_verification'] = {
                    "barcodes": barcodes_list
                }

            if not payload:
                _logger.info("No updatable fields changed for Uber Direct delivery %s. Skipping API call.", picking.name)
                continue

            update_endpoint = f"deliveries/{picking.delivery_id}"
            carrier = picking.carrier_id
            try:
                response_data = carrier._make_uber_direct_request(
                    update_endpoint,
                    method='POST',
                    data=payload
                )
                picking.message_post(body=Markup("Uber Direct delivery %s updated successfully.") % picking.delivery_id)
                _logger.info("Uber Direct delivery %s updated successfully with payload: %s", picking.delivery_id, payload)
            except UserError as e:
                _logger.error("Failed to update Uber Direct delivery %s: %s", picking.delivery_id, str(e))
                picking.message_post(body=Markup("Failed to update Uber Direct delivery %s: %s") % (picking.delivery_id, str(e)))
                raise
            except Exception as e:
                _logger.exception("Unexpected error when updating Uber Direct delivery %s", picking.delivery_id)
                picking.message_post(body=Markup("An unexpected error occurred while updating Uber Direct delivery %s: %s") % (picking.delivery_id, str(e)))
                raise UserError(Markup("An unexpected error occurred while updating Uber Direct delivery: %s") % str(e))

