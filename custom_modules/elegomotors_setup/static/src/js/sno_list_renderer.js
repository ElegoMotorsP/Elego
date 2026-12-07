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
const EGO_SNO_MIN_WIDTH = 36;
const EGO_SNO_MAX_WIDTH = 160;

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

    // Drag-to-resize for the S.No. column only — deliberately NOT wired
    // into web.ListRenderer's own useMagicColumnWidths (column_width_hook.js):
    // that system redistributes width across every OTHER column too (it
    // tracks them by the view's real columns list, which S.No. was never
    // part of), so hooking a synthetic column into it risks fighting the
    // native resize math for the columns a user actually cares about.
    // Setting the header's own style.width directly is exactly how that
    // native hook applies its own result (column_width_hook.js's
    // forceColumnWidths/resizeHeader), so a plain table (no table-layout:
    // fixed override here) already honours it for every row in the column,
    // with no need to touch each <td> individually. Width isn't persisted
    // across reloads — a session-only convenience, not a saved preference.
    onStartEgoSnoResize(ev) {
        const th = ev.target.closest('th');
        if (!th) {
            return;
        }
        const startX = ev.clientX;
        const startWidth = th.getBoundingClientRect().width;
        const onPointerMove = (moveEv) => {
            const newWidth = Math.min(
                EGO_SNO_MAX_WIDTH,
                Math.max(EGO_SNO_MIN_WIDTH, Math.round(startWidth + (moveEv.clientX - startX)))
            );
            th.style.width = `${newWidth}px`;
            th.style.minWidth = `${newWidth}px`;
        };
        const onPointerUp = () => {
            window.removeEventListener('pointermove', onPointerMove);
            window.removeEventListener('pointerup', onPointerUp);
        };
        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', onPointerUp);
    }
}

export const elegoSnoListView = {
    ...listView,
    Renderer: ElegoSnoListRenderer,
};

registry.category('views').add('elego_sno_list', elegoSnoListView);
