from odoo import fields, models


class UberDeliveryBarcode(models.Model):
    _name = 'uber.delivery.barcode'
    _description = 'Uber Delivery Barcode Requirement'

    picking_id = fields.Many2one('stock.picking', string='Delivery Order', required=True, ondelete='cascade')
    value = fields.Char(string='Barcode Value', required=True,
                        help='The specific value of the barcode to be scanned.')
    type = fields.Selection([
        ('CODE39', 'CODE39'),
        ('QR', 'QR Code'),

        # Add other barcode types as supported by Uber if necessary
    ], string='Barcode Type', default='CODE39', required=True)