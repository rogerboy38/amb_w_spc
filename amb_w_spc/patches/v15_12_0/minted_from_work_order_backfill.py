# Copyright (c) 2026, AMB and contributors
"""TASKS-461 item K.2 (decision 614): the backfill of `custom_minted_from_work_order` (the Work Order a lot number was
minted from; DocType JSON of Batch AMB) for the Lots stored before the field existed. From this task on the minter
writes it in the same save as the number (`batch_amb.MINTED_FROM_WORK_ORDER`); D.1 judges only the stored field.

Which records: stored level 1 records (`custom_batch_level` NULL, '' or '1', as every reader of this app counts a
Lot) with a lot number (not empty once trimmed) and a `work_order_ref` (not empty once trimmed), whose field is
EMPTY. A record whose field is set (by the minter, or by an earlier run of this patch) is counted "already set" and
never written: the patch is idempotent.

What each one gets, decided by today's reading of the number, the one D.1 used until this task
(`batch_amb._lot_number_minted_from(number, work_order_ref, <the stored row>)`):
  * "set": the reading says the number was minted from its `work_order_ref` W, and it is not ambiguous: the field
    gets W;
  * "empty": the reading says it was not (a number from no Work Order, another Work Order, the projection switch's
    counter, a legacy or typed number): left empty;
  * "ambiguous": the reading says W, but either
      (a) the record's `custom_batch_origin` is "Migrated": its number is a legacy number kept verbatim (the
          minter's Migrated branch never makes one), so the reading only matches digits; or
      (b) W is claimed by another level 1 record too: its field already names W, or the reading also says its
          number was minted from W (it names W in `work_order_ref`). A Work Order mints at most one Lot's number,
          so the reading cannot tell which; every not-yet-set claimant of W is ambiguous.
    Left empty, and listed by record name and Work Order (never the lot number), for a ruling by hand.

What is written: that one column, by `frappe.db.set_value(..., update_modified=False)`: no document event, no
Version row, `modified` and `modified_by` unchanged, no other column. Nothing when there is nothing to set.

Printed: one line of counts ("set", "empty", "ambiguous", "already set"), then one line per ambiguous record. A site
whose Batch AMB has no such column (the DocType sync did not run) prints that and writes nothing.

Where it runs: `[post_model_sync]` of this app's `patches.txt` (the section was added by this task), so AFTER the
DocType sync of the migrate, which adds the column."""

from collections import defaultdict

import frappe

DOCTYPE = "Batch AMB"
FIELD = "custom_minted_from_work_order"
LEVEL_1 = "(custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))"
CANDIDATES = f"""SELECT name, custom_golden_number, work_order_ref, item_to_manufacture, custom_consecutive,
       {{origin}} AS custom_batch_origin, {FIELD}
FROM `tabBatch AMB`
WHERE {LEVEL_1}
  AND IFNULL(TRIM(custom_golden_number), '') != ''
  AND IFNULL(TRIM(work_order_ref), '') != ''
ORDER BY name"""
CLAIMED = f"""SELECT name, {FIELD}
FROM `tabBatch AMB`
WHERE {LEVEL_1}
  AND IFNULL(TRIM({FIELD}), '') != ''
ORDER BY name"""


def execute():
	result = backfill()
	if result is None:
		print(f"{DOCTYPE}.{FIELD}: the column is absent, nothing written")
		return result
	print(
		"{}.{}: set {}, empty {}, ambiguous {}, already set {}".format(
			DOCTYPE,
			FIELD,
			len(result["set"]),
			len(result["empty"]),
			len(result["ambiguous"]),
			len(result["already set"]),
		)
	)
	for name, work_order, reason in result["ambiguous"]:
		print(f"{DOCTYPE}.{FIELD}: ambiguous: {name} (Work Order {work_order}): {reason}")
	return result


def _text(value):
	return str(value or "").strip()


def backfill():
	"""-> {"set": [(name, work order)], "empty": [name], "ambiguous": [(name, work order, reason)],
	"already set": [name]}, or None when the column is absent."""
	from amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb import _lot_number_minted_from

	if not frappe.db.has_column(DOCTYPE, FIELD):
		return None
	origin = "custom_batch_origin" if frappe.db.has_column(DOCTYPE, "custom_batch_origin") else "NULL"
	rows = frappe.db.sql(CANDIDATES.format(origin=origin), as_dict=True)
	result = {"set": [], "empty": [], "ambiguous": [], "already set": []}

	# who claims each Work Order: every level 1 record whose field names it ...
	claimants = defaultdict(set)
	for row in frappe.db.sql(CLAIMED, as_dict=True):
		claimants[_text(row[FIELD])].add(row["name"])
	# ... and every record to fill whose number reads as minted from its own Work Order
	todo = []
	for row in rows:
		if _text(row.get(FIELD)):
			result["already set"].append(row["name"])
			continue
		says = _lot_number_minted_from(row["custom_golden_number"], row["work_order_ref"], row)
		todo.append((row, says))
		if says:
			claimants[_text(row["work_order_ref"])].add(row["name"])

	for row, says in todo:
		name, work_order = row["name"], row["work_order_ref"]
		if not says:
			result["empty"].append(name)
		elif _text(row.get("custom_batch_origin")) == "Migrated":
			result["ambiguous"].append((name, work_order, "a Migrated record: its number is a legacy number"))
		elif claimants[_text(work_order)] - {name}:
			others = ", ".join(sorted(claimants[_text(work_order)] - {name}))
			result["ambiguous"].append((name, work_order, f"also claimed by {others}"))
		else:
			frappe.db.set_value(DOCTYPE, name, FIELD, work_order, update_modified=False)
			result["set"].append((name, work_order))
	return result
