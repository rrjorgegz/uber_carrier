/** @odoo-module **/

import { ListController } from "@web/views/list/list_controller";
import { registry } from '@web/core/registry';
import { listView } from '@web/views/list/list_view'; // Used in the registry
import { useService } from "@web/core/utils/hooks"; // For ORM and Notification services
import { _t } from "@web/core/l10n/translation"; // For translatable strings

export class UberListController extends ListController { // Renamed for clarity
    setup() {
        super.setup();
        this.orm = useService("orm");
        this.notification = useService("notification");
        // actionService is available by default, no need to import explicitly
    }

    async onSyncDeliveriesClick() { // Method for button click
        try {
            // Call your Python method
            await this.orm.call("uber.direct.delivery.record", "action_refresh_uber_deliveries", []);

            this.notification.add(_t("Deliveries synced successfully!"), {
                title: _t("Success"),
                type: "success",
            });
            // Reload the list view after sync
            await this.model.load();
        } catch (error) {
            console.error("Error syncing deliveries:", error);
            this.notification.add(_t("Failed to sync deliveries."), {
                title: _t("Error"),
                type: "danger",
                sticky: true, // Keep notification visible until dismissed
            });
        }
    }
}

// Register your custom controller and its associated template
registry.category("views").add("uber_direct_delivery_tree", { // Unique js_class name
    ...listView, // Inherit properties from the default list view
    Controller: UberListController, // Use your custom controller
    buttonTemplate: "uber_carrier.ListView.Buttons", // Link to your XML template
});


