"""The stock Batch of a lot record and its link (TASKS-500 items A1 and A2).

SWITCH: the site config key ``amb_lot_stock_batch`` (``bench --site <site> set-config amb_lot_stock_batch 1``).
Absent or 0 (the default): every function here returns at its first line and nothing is read or written; the
three hooks that call them (`lot_on_update`, `stock_entry_before_validate`, `refuse_lot_of_laboratory_order`)
change nothing. It is independent of the projection switch ``batch_amb_projection_enabled``
(`batch_projection.is_projection_enabled`), which stays off: nothing here reads it, and with it off the lot
number keeps its rule (CCCC of the item, FFF of the Work Order, YY, P), which nothing here touches.

A1 · THE STOCK BATCH OF A LOT RECORD (`ensure_lot_batch`)
  * Which records: a Lot (level 1, or no level) and a Sub-lot (level 2), the two levels a certificate is made for
    (amb_w_tds `certificate_rules.CERTIFICATE_LEVELS`). Containers (3) and below get none: their stock is their
    Sub-lot's. One Batch per (lot record, item): the item is the record's item to manufacture (its Work Order's
    production item), else its current item. A record that already has a Batch of that item linked to it
    (``Batch.custom_batch_amb``, whatever its id) gets nothing more: idempotent.
  * When: at every `on_update` of the record (its insert and every save; `lot_on_update`), and, for the Lot only,
    when a Work Order's Finish entry is saved (`stock_entry_before_validate`). It waits for a manufacturing date
    (fix round F2): a Lot made by "Create > Lot" before its Work Order has started gets no Batch at its insert;
    it gets it at the Finish entry's first save, dated by the Work Order's actual start (or at an earlier save of
    its own once that start is on it). A Sub-lot made before the start gets its Batch at a later save of its own
    (Finish makes only the Lot's). At Finish the empty output rows take a Batch only when the Lot and its
    Sub-lots have exactly ONE candidate of the item; with several, the user picks.
  * Not made: for a lot record that is Failed (the lot's Rejected), or under a Failed record (fix round F3), or
    before the lot's rule gives it a manufacturing date (F2); for an item that is not
    batch-tracked, when the record has no id by the rule below, when that id is already a Batch not linked to
    this record, when the item needs an expiry date and none is known yet, and when the user may not change
    the record. Not at a certificate's release save (the approver is not the author of a Batch), nor in a migrate,
    a patch, an install or a data import.
  * The id, the rule in force (kept, not invented): a Lot's Batch is named by its lot number (10 digits,
    `golden_number.GOLDEN_RE`: the legacy native Batches and the minter's own collision registers); a Sub-lot's
    by its title ``<lot number>-<n>`` (`golden_number.SUBLOT_ID_RE`, the projection's ``<golden>-N``).
  * The dates: the lot's own rules (W4a, TASKS-426 item C): manufacturing date = the Work Order's actual start
    (`batch_amb._resolve_mfg_date`), expiry = the lot's stored expiry, else that date + the Item's shelf life
    (`batch_amb.compute_batch_expiry`). Written once, when the Batch is made; never rewritten here.
  * Rights: the user is given no right on Batch. The user's OWN right to change the lot record (write on Batch
    AMB, Frappe's real check) is asked first; then the app inserts the Batch with `ignore_permissions` and writes
    an Info Comment on the lot record saying what it made and for whom.

A2 · THE ANALYSED POWDER (`laboratory_pair`, `ensure_analysed_batch`)
  * A Laboratory order is a Work Order whose production item is "A" + the item it consumes, and which consumes
    exactly ONE item (the first-level rows of its own BOM; its required items only when it has no BOM): the
    item pair and the one-to-one shape, both read from the order's own data. The plant is not read (a plan-made order carries no plant).
  * No Lot is made for it (`refuse_lot_of_laboratory_order`, at the creator and at every insert of a Lot): its
    output keeps the lot number of the powder lot it consumes.
  * Its stock Batch: when an entry of the order moves or consumes a powder Batch that is linked to a lot record,
    a Batch of the A-item is made for that SAME lot record (one per lot record and A-item), with the powder
    Batch's dates; its id (for ruling) is "A" + the powder Batch's id. The hold gate, the shipping check and the
    certificate approval read ``Batch.custom_batch_amb``, so they judge it by the powder lot.

Finish (`stock_entry_before_validate`, Manufacture entries only): a finished-item row with no Batch takes the one
Batch the order's lot records have for that item (the Lot of the Work Order and its Sub-lots; for a Laboratory
order, the A-Batches of the powder Batches this entry consumes) when there is exactly one; otherwise it is left to
the user, who picks among the Batches that exist.
"""

import frappe
from frappe import _
from frappe.utils import cint, escape_html

SWITCH = "amb_lot_stock_batch"
LOT_DOCTYPE = "Batch AMB"
LINK_FIELD = "custom_batch_amb"
#: the two levels a certificate is made for; an empty level is a Lot
BATCH_LEVELS = ("1", "2")
#: the lot's quality status of a rejected lot (Batch AMB has Pending / Passed / Failed / Hold)
REJECTED_STATUSES = ("Failed", "Rejected")
#: an analysed item's code is this letter + its powder's code
LAB_PREFIX = "A"
#: the Stock Entry purposes of a Work Order that move or consume its materials
WORK_ORDER_PURPOSES = (
	"Material Transfer for Manufacture",
	"Manufacture",
	"Material Consumption for Manufacture",
)
FINISH_PURPOSE = "Manufacture"


def is_on():
	return bool(cint(frappe.conf.get(SWITCH)))


def _in_bulk_context():
	flags = frappe.flags
	return bool(
		flags.get("in_migrate")
		or flags.get("in_patch")
		or flags.get("in_install")
		or flags.get("in_import")
		or flags.get("in_fixtures")
	)


def _level_of(doc):
	return str(doc.get("custom_batch_level") or "1")


def item_of(doc):
	"""The item a lot record holds: its item to manufacture (the Work Order's production item), else its current
	item."""
	return str(doc.get("item_to_manufacture") or doc.get("current_item_code") or "").strip() or None


def batch_id_of(doc):
	"""The id of the record's Batch by the rule in force, or None: a Lot's is its lot number (10 digits); a
	Sub-lot's is its title when that is ``<its lot number>-<n>``."""
	from amb_w_spc.sfc_manufacturing.golden_number import GOLDEN_RE, SUBLOT_ID_RE

	golden = str(doc.get("custom_golden_number") or "").strip()
	if not GOLDEN_RE.match(golden):
		return None
	level = _level_of(doc)
	if level == "1":
		return golden
	if level == "2":
		title = str(doc.get("title") or "").strip()
		if SUBLOT_ID_RE.match(title) and title.startswith(golden + "-"):
			return title
	return None


def may_change_lot_record(lot):
	"""Frappe's real check: may the session user change (write) lot record `lot` (a name or the document)? A
	record that does not exist answers as one the user may not change, and nothing Frappe says while asking is
	left in the message log (the same answer for both)."""
	from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

	said_before = bam._messages_now()
	try:
		return bool(frappe.has_permission(LOT_DOCTYPE, "write", lot))
	except frappe.DoesNotExistError:
		return False
	finally:
		bam._forget_messages_since(said_before)


def linked_batch(lot, item, for_update=False):
	"""The Batch of `item` linked to lot record `lot`, or None. `for_update`: a locking read (``FOR UPDATE``), which
	under REPEATABLE READ reads the latest committed row, not the transaction's snapshot."""
	return frappe.db.get_value("Batch", {LINK_FIELD: lot, "item": item}, "name", for_update=for_update)


#: how many records up `parent_batch_amb` are read at most (a lot is level 1; the deepest level is 5)
LEVELS_UP = 5


def rejected_on_chain(lot):
	"""TASKS-500 fix round, F3: True when lot record `lot` (a name or the document) or any record up its
	`parent_batch_amb` chain is rejected (Failed). A Sub-lot is born Pending under a Failed Lot (decision 336), so its
	own status does not say it. At most `LEVELS_UP` records above it are read; a record met twice ends the walk."""
	if isinstance(lot, str):
		row = frappe.db.get_value(
			LOT_DOCTYPE, lot, ["name", "quality_status", "parent_batch_amb"], as_dict=True
		)
	else:
		row = lot
	seen = set()
	for _depth in range(LEVELS_UP + 1):
		if not row or row.get("name") in seen:
			return False
		if str(row.get("quality_status") or "") in REJECTED_STATUSES:
			return True
		seen.add(row.get("name"))
		parent = row.get("parent_batch_amb")
		if not parent:
			return False
		row = frappe.db.get_value(
			LOT_DOCTYPE, parent, ["name", "quality_status", "parent_batch_amb"], as_dict=True
		)
	return False


def _item_flags(item):
	return frappe.db.get_value("Item", item, ["has_batch_no", "has_expiry_date"], as_dict=True)


def lot_dates(doc, work_order_start=None):
	"""(manufacturing date, expiry) of a lot record by the lot's own rules (W4a): the Work Order's actual start,
	else the legacy production date; the stored expiry, else that start + the Item's shelf life. A Work Order start
	read at Finish (`work_order_start`) stands in for a record that has not been saved since its Work Order started:
	it is the value the record's `wo_start_date` fetches."""
	from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

	row = frappe._dict(
		wo_start_date=doc.get("wo_start_date") or work_order_start,
		production_start_date=doc.get("production_start_date"),
		expiry_date=doc.get("expiry_date"),
		item_code=doc.get("item_code"),
		item_to_manufacture=doc.get("item_to_manufacture"),
	)
	mfg = bam._resolve_mfg_date(row)
	expiry, _message = bam.compute_batch_expiry(row)
	return mfg, expiry


def _result(action, reason=None, batch=None):
	return {"action": action, "reason": reason, "batch": batch}


def _make_batch(batch_id, item, lot_doc, mfg, expiry):
	from amb_w_spc.sfc_manufacturing.batch_projection import CONTROLLER_FLAG, _golden_decomposition

	batch = frappe.new_doc("Batch")
	batch.batch_id = batch_id
	batch.item = item
	batch.manufacturing_date = mfg
	batch.expiry_date = expiry
	batch.reference_doctype = LOT_DOCTYPE
	batch.reference_name = lot_doc.get("name")
	batch.set(LINK_FIELD, lot_doc.get("name"))
	for fieldname, value in _golden_decomposition(batch_id, lot_doc).items():
		batch.set(fieldname, value)
	batch.flags[CONTROLLER_FLAG] = True
	try:
		batch.insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# TASKS-500 fix round, F5: another request made the same Batch at the same moment. Its Batch, linked to
		# this record for this item, is the answer ("exists"); any other duplicate is handed on as it is
		# a LOCKING read (fix round G1): the plain read answers from this transaction's snapshot, taken before the
		# other request committed, and would not see its row
		again = linked_batch(lot_doc.get("name"), item, for_update=True)
		if again:
			return None, again
		raise
	return batch.name, None


def _record(lot, text):
	"""The lot record's history: an Info Comment on it (a separate row, so no later save of the record can drop it)."""
	return frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"comment_email": frappe.session.user,
			"reference_doctype": LOT_DOCTYPE,
			"reference_name": lot,
			"content": text,
		}
	).insert(ignore_permissions=True)


def _lot_doc(lot):
	if isinstance(lot, str):
		return frappe.get_doc(LOT_DOCTYPE, lot)
	return lot


def ensure_lot_batch(lot, work_order_start=None):
	"""A1: the Batch of lot record `lot` (a name or the document) and its item, made when it is missing.
	-> {"action": off | skipped | exists | refused | made, "reason", "batch"}. See the module's text."""
	if not is_on():
		return _result("off")
	doc = _lot_doc(lot)
	name = doc.get("name")
	if _level_of(doc) not in BATCH_LEVELS:
		return _result("skipped", "level")
	if rejected_on_chain(doc):
		return _result("skipped", "rejected")
	item = item_of(doc)
	flags = _item_flags(item) if item else None
	if not flags or not cint(flags.get("has_batch_no")):
		return _result("skipped", "item not batch-tracked")
	existing = linked_batch(name, item)
	if existing:
		return _result("exists", batch=existing)
	batch_id = batch_id_of(doc)
	if not batch_id:
		return _result("skipped", "no id by the rule")
	if not may_change_lot_record(doc):
		return _result("refused", "the user may not change the lot record")
	if frappe.db.exists("Batch", batch_id):
		return _result("skipped", "id taken", batch_id)
	mfg, expiry = lot_dates(doc, work_order_start)
	# TASKS-500 fix round, F2: made only once the lot's rule gives a manufacturing date (the Work Order's actual
	# start, else the legacy production date), so that its dates are the lot's and are never filled afterwards
	if not mfg:
		return _result("skipped", "no manufacturing date yet")
	if cint(flags.get("has_expiry_date")) and not expiry:
		return _result("skipped", "no expiry date yet")
	made, existing = _make_batch(batch_id, item, doc, mfg, expiry)
	if existing:
		return _result("exists", batch=existing)
	_record(
		name,
		_(
			"Stock Batch {0} of item {1} was made for this lot record and linked to it, by the system on behalf of user {2}, who may change this record."
		).format(escape_html(made), escape_html(item), escape_html(frappe.session.user)),
	)
	return _result("made", batch=made)


def lot_on_update(doc, method=None):
	"""doc_events hook on Batch AMB, `on_update` (insert and every save): `ensure_lot_batch`, switch on only. Not
	in a certificate's release save, nor in a migrate, patch, install or import."""
	if not is_on() or _in_bulk_context():
		return
	from amb_w_spc.sfc_manufacturing import lot_quality

	if lot_quality.is_release_save(doc):
		return
	ensure_lot_batch(doc)


# --------------------------------------------------------------------------------------------------------------
# A2: the Laboratory order
# --------------------------------------------------------------------------------------------------------------
def _consumed_items(order):
	"""The distinct items Work Order `order` consumes, read from the FIRST-LEVEL rows of its own BOM (`bom_no` ->
	BOM Item); its required items only when it has no BOM. TASKS-500 fix round, F1: with ERPNext's "Use Multi-Level
	BOM" (on by default) the required items are exploded into the raw materials of the BOM's sub-assemblies, so they
	do not say what the order turns into its output."""
	if order.get("bom_no"):
		items = frappe.get_all(
			"BOM Item", filters={"parent": order.get("bom_no"), "parenttype": "BOM"}, pluck="item_code"
		)
	else:
		items = frappe.get_all(
			"Work Order Item",
			filters={"parent": order.get("name"), "parenttype": "Work Order"},
			pluck="item_code",
		)
	return sorted({str(i) for i in items or [] if i})


def laboratory_pair(order):
	"""(powder item, analysed item) when Work Order `order` (a row with name, production_item, bom_no) is a
	Laboratory order, else None: its production item is "A" + the ONE item it consumes."""
	item = str(order.get("production_item") or "")
	if not item.startswith(LAB_PREFIX) or len(item) <= len(LAB_PREFIX):
		return None
	powder = item[len(LAB_PREFIX) :]
	if _consumed_items(order) != [powder]:
		return None
	return powder, item


def _work_order_row(name):
	return frappe.db.get_value(
		"Work Order", name, ["name", "production_item", "bom_no", "actual_start_date"], as_dict=True
	)


def refuse_lot_of_laboratory_order_named(work_order):
	"""The refusal of a new Lot for a Laboratory order (switch on): what the user sees."""
	if not is_on() or not work_order:
		return
	order = _work_order_row(work_order)
	pair = laboratory_pair(order) if order else None
	if not pair:
		return
	frappe.throw(
		_(
			"Work Order {0} is a Laboratory order: it turns {1} into its analysed item {2}, which keeps the lot number of the powder lot it consumes. No new Lot is made for it. When the powder is moved to the order, a stock Batch of {2} is made for the powder's lot record, and the order's output takes it."
		).format(escape_html(work_order), escape_html(pair[0]), escape_html(pair[1])),
		title=_("No Lot for a Laboratory order"),
	)


def refuse_lot_of_laboratory_order(doc):
	"""At the insert of a Lot (level 1 or empty) that names a Work Order: refused when that order is a Laboratory
	order (switch on). A Lot marked by migration code is not judged."""
	if not is_on():
		return
	from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

	if bam._is_marked_migrated(doc):
		return
	for work_order in bam._work_orders_named_by(doc):
		refuse_lot_of_laboratory_order_named(work_order)


def ensure_analysed_batch(powder_batch, analysed_item, work_order):
	"""A2: the Batch of `analysed_item` for the lot record of powder Batch `powder_batch`, made when it is missing.
	-> as `ensure_lot_batch`. Its id (for ruling): "A" + the powder Batch's id; its dates: the powder Batch's."""
	if not is_on():
		return _result("off")
	powder = frappe.db.get_value(
		"Batch",
		powder_batch,
		["name", "batch_id", LINK_FIELD, "manufacturing_date", "expiry_date"],
		as_dict=True,
	)
	lot = powder.get(LINK_FIELD) if powder else None
	if not lot:
		return _result("refused", "not linked to a lot record the user may change")
	# TASKS-500 fix round, F3: a rejected powder lot (or one under a rejected record) is judged BEFORE an existing
	# A-Batch is returned: it is neither made nor reused
	if rejected_on_chain(lot):
		return _result("skipped", "rejected")
	existing = linked_batch(lot, analysed_item)
	if existing:
		return _result("exists", batch=existing)
	if not may_change_lot_record(lot):
		return _result("refused", "not linked to a lot record the user may change")
	flags = _item_flags(analysed_item)
	if not flags or not cint(flags.get("has_batch_no")):
		return _result("skipped", "item not batch-tracked")
	batch_id = LAB_PREFIX + str(powder.get("batch_id") or powder.get("name"))
	if frappe.db.exists("Batch", batch_id):
		return _result("skipped", "id taken", batch_id)
	expiry = powder.get("expiry_date")
	if cint(flags.get("has_expiry_date")) and not expiry:
		return _result("skipped", "no expiry date yet")
	lot_row = frappe._dict(
		name=lot, custom_golden_number=frappe.db.get_value(LOT_DOCTYPE, lot, "custom_golden_number")
	)
	made, existing = _make_batch(batch_id, analysed_item, lot_row, powder.get("manufacturing_date"), expiry)
	if existing:
		return _result("exists", batch=existing)
	_record(
		lot,
		_(
			"Stock Batch {0} of the analysed item {1} was made for this lot record and linked to it, from its Batch {2} consumed by Laboratory order {3}, by the system on behalf of user {4}, who may change this record."
		).format(
			escape_html(made),
			escape_html(analysed_item),
			escape_html(powder.get("name")),
			escape_html(work_order),
			escape_html(frappe.session.user),
		),
	)
	return _result("made", batch=made)


# --------------------------------------------------------------------------------------------------------------
# the Work Order's entries
# --------------------------------------------------------------------------------------------------------------
def _row_batches(row):
	"""The Batches a row names: its own `batch_no` and the entries of its Serial and Batch Bundle."""
	found = []
	if row.get("batch_no"):
		found.append(row.get("batch_no"))
	bundle = row.get("serial_and_batch_bundle")
	if bundle:
		for batch in frappe.get_all("Serial and Batch Entry", filters={"parent": bundle}, pluck="batch_no"):
			if batch and batch not in found:
				found.append(batch)
	return found


def _lot_records_of_work_order(work_order):
	"""The Lot of `work_order` and its Sub-lots (the two levels that get a Batch)."""
	from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

	lot = bam.lot_of_work_order(work_order)
	if not lot:
		return None, []
	below = frappe.get_all(LOT_DOCTYPE, filters={"parent_batch_amb": lot}, pluck="name")
	return lot, [lot, *below]


def _fill_finished_rows(doc, item, candidates):
	"""Finish: an empty finished-item row of `item` takes the one candidate Batch; with none or several, nothing."""
	candidates = sorted(set(candidates))
	if len(candidates) != 1:
		return []
	filled = []
	for row in doc.get("items") or []:
		if (
			row.get("item_code") == item
			and row.get("t_warehouse")
			and not row.get("s_warehouse")
			and not row.get("batch_no")
			and not row.get("serial_and_batch_bundle")
		):
			row.batch_no = candidates[0]
			filled.append(row)
	return filled


def stock_entry_before_validate(doc, method=None):
	"""doc_events hook on Stock Entry, `before_validate` (switch on): an entry of a Work Order.
	* a Laboratory order (`laboratory_pair`), any of its three purposes: each powder Batch a row moves or consumes
	  gets its A-Batch (`ensure_analysed_batch`); a Batch that could not be made is said in one message;
	* any other order, at Finish (Manufacture): the Lot's Batch is made if it is missing (`ensure_lot_batch`, with
	  the Work Order's actual start);
	* at Finish: `_fill_finished_rows`."""
	if not is_on() or _in_bulk_context():
		return
	work_order = doc.get("work_order")
	purpose = doc.get("purpose") or doc.get("stock_entry_type")
	if not work_order or purpose not in WORK_ORDER_PURPOSES:
		return
	order = _work_order_row(work_order)
	if not order:
		return
	pair = laboratory_pair(order)
	if pair:
		powder, analysed = pair
		candidates, not_made = [], []
		for row in doc.get("items") or []:
			if row.get("item_code") != powder or not row.get("s_warehouse"):
				continue
			for batch in _row_batches(row):
				result = ensure_analysed_batch(batch, analysed, work_order)
				if result["action"] in ("made", "exists"):
					candidates.append(result["batch"])
				elif result["reason"] != "item not batch-tracked":
					not_made.append(batch)
		if not_made:
			frappe.msgprint(
				_(
					"The stock Batch of {0} was not made for powder Batch {1}: it is not linked to a lot record your user may change, its lot is rejected, its id is taken, or it has no expiry date yet."
				).format(escape_html(analysed), escape_html(", ".join(sorted(set(not_made))))),
				title=_("Analysed powder"),
				indicator="orange",
			)
		if purpose == FINISH_PURPOSE:
			_fill_finished_rows(doc, analysed, candidates)
		return
	if purpose != FINISH_PURPOSE:
		return
	item = order.get("production_item")
	lot, records = _lot_records_of_work_order(work_order)
	if not lot:
		return
	ensure_lot_batch(lot, work_order_start=order.get("actual_start_date"))
	# TASKS-500 fix round, F3: the Batch of a rejected record (or of one under a rejected record) is no candidate
	records = [record for record in records if not rejected_on_chain(record)]
	candidates = (
		frappe.get_all(
			"Batch", filters={LINK_FIELD: ["in", records], "item": item, "disabled": 0}, pluck="name"
		)
		if records
		else []
	)
	_fill_finished_rows(doc, item, candidates)
