{
    'name': "Uber Direct Delivery",
    'summary': """
        Integrate Odoo with Uber Direct for last-mile delivery.
    """,
    'description': """
        Allows Odoo to get delivery quotes and create deliveries via the Uber Direct API.
    """,
    'author': "Nathan Kirui",
    'license': 'LGPL-3',
    'website': "https://www.janibeauty.co.ke/",
    'category': 'Delivery',
    'version': '19.0.1.0.0',
    'depends': [
        # `sale_management` already depends on `sale`, so we don't need `sale`
        'delivery',
        'stock_delivery',
        'product',
        'sale_management',
        'sale_stock',
        'stock',
    ],
    'data': [
        'security/ir.model.access.csv',
        'views/uber_details_views.xml',
        'views/stock_picking_views.xml',
        'views/delivery_carrier_views.xml',

    ],
    'assets': {
        'web.assets_backend': [
            'uber_carrier/static/src/js/**/*',
            'uber_carrier/static/src/xml/**/*',

        ]
    },
    'installable': True,
    'application': False,
}
