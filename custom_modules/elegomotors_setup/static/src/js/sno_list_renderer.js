/** @odoo-module **/

import { registry } from '@web/core/registry';
import { listView } from '@web/views/list/list_view';
import { ListRenderer } from '@web/views/list/list_renderer';

/**
 * Adds a non-stored "S.No." column as the first column of a list view —
 * sequential row numbers (offset + index + 1), the same way a spreadsheet
 * numbers its rows: resets to 1 whenever the displayed set changes (a
 * filter, a sort, a new search), carries on across pages (uses the list's
 * own offset, not the row's index alone), and is never stored or computed
 * server-side — there is no field behind it, nothing that could disagree
 * with the data.
 *
 * Opt-in only, via js_class="elego_sno_list" on a <list> arch — scoped to
 * ElegoMotors' own reporting tabs (SO/PO/MO Tracking, Bike Traceability,
 * Direct Reporting, Quality Control, Delivery Changes, Warranty
 * Registrations, the two API request logs), never applied globally.
 *
 * When the list is grouped, web.ListRenderer's own "Rows" template sets
 * `list` to that group's own `group.list` for everything rendered inside
 * it — recordRowTemplate below just reads whichever `list` is already in
 * scope, so numbering restarts at 1 inside each group rather than one
 * counter running across every group (which would jump around as groups
 * expand/collapse).
 */
class ElegoSnoListRenderer extends ListRenderer {
    static template = 'elegomotors_setup.ListRenderer';
    static recordRowTemplate = 'elegomotors_setup.ListRenderer.RecordRow';

    // Every t-att-colspan="nbCols" in the inherited templates (group
    // headers, the "add a line" row, the empty-rows filler) needs to span
    // one more column now that S.No. is there. Fixing it here, once,
    // covers all of them instead of patching each of those templates.
    get nbCols() {
        return super.nbCols + 1;
    }
}

export const elegoSnoListView = {
    ...listView,
    Renderer: ElegoSnoListRenderer,
};

registry.category('views').add('elego_sno_list', elegoSnoListView);
