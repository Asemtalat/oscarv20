import { _t } from "@web/core/l10n/translation";
import { AccountReportController } from "@account_reports/components/account_report/controller";
import { AccountReportFilters } from "@account_reports/components/account_report/filters/filters";

export class PartnerLedgerCustomerFilters extends AccountReportFilters {
    static template = "customer_contracts.PartnerLedgerFilters";

    get selectedSubPartnerFilters() {
        const count = (this.controller.cachedFilterOptions().sub_partner_ids || []).length;
        if (count) {
            return _t("العميل الفرعي: %(count)s", { count });
        }
        return _t("العميل الفرعي");
    }

    get selectedCustomerBranchFilters() {
        const count = (this.controller.cachedFilterOptions().customer_branch_ids || []).length;
        if (count) {
            return _t("الفرع / المنفذ: %(count)s", { count });
        }
        return _t("الفرع / المنفذ");
    }

    get subPartnerDomain() {
        const partnerIds = this.controller.cachedFilterOptions().partner_ids || [];
        if (partnerIds.length) {
            return [["id", "child_of", partnerIds]];
        }
        return [];
    }

    get customerBranchDomain() {
        const options = this.controller.cachedFilterOptions();
        const subPartnerIds = options.sub_partner_ids || [];
        const partnerIds = options.partner_ids || [];
        if (subPartnerIds.length) {
            return [["partner_ids", "parent_of", subPartnerIds]];
        }
        if (partnerIds.length) {
            return [["partner_ids", "child_of", partnerIds]];
        }
        return [];
    }
}

AccountReportController.registerCustomComponent(PartnerLedgerCustomerFilters);
