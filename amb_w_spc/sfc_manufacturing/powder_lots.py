"""The powder receipt in the lot app (TASKS-428): a Container's own stock Batch, the Laboratory Work Order's
finished Batch on the same Container (F.5), and "Split off cuñetes" (F.7).

A Container (level 3 lot record) is a group of cuñetes (decision 530, revised): each cuñete is a barrel serial row
of it (`container_barrels`), and the Container has ONE stock Batch of its own item (`Batch.custom_batch_amb` = the
Container). Moves, holds and rejections are ordinary stock moves of that Batch.

The Container's one stock Batch (design point 1, decision 530): nothing made it before this task (the batch
projection emits Batches for Sub-lots only, `batch_projection.STOCK_CARRYING_LEVEL`). `make_container_batch` makes
it, by the site's naming (the Item's series, else the Stock Settings series: ERPNext's `Batch.autoname`), under the
projection's controller flag (`batch_projection.CONTROLLER_FLAG`, so its guard lets it through when the site has
the projection on), and `container_batch` reads it. The Dry Work Order's Manufacture then names that Batch on its
finished row: the user picks it (the warehouse app's G4 judges the target warehouse).

"The Container's item" is the item its history rows carry: `current_item_code`, else `item_to_manufacture` (the
Work Order's production item, `lot_quality.missing_for_history_row`). The ONE Batch is the one of THAT item: the
Laboratory Work Order's A030x Batch is linked to the same Container (F.5, decision 533) and is not the Container's
stock Batch.

The other apps are called late-bound (TASKS-428 INTERFACES): `frappe.get_attr` of a dotted path, and when the app
or the function is absent the caller refuses in one sentence (`_other_app`).
"""

import frappe
from frappe import _
from frappe.utils import cint

from amb_w_spc.sfc_manufacturing.batch_projection import CONTROLLER_FLAG, _golden_decomposition

DOCTYPE = "Batch AMB"
MANUFACTURE = "Manufacture"
CONTAINER_LEVEL = "3"
#: the Custom Field of Batch (shipped by this app) that names the lot record a Batch belongs to
BATCH_LINK = "custom_batch_amb"
#: what is read of a Container to make or find its Batch
CONTAINER_FIELDS = [
	"name",
	"custom_batch_level",
	"parent_batch_amb",
	"current_item_code",
	"item_to_manufacture",
	"custom_golden_number",
	"expiry_date",
]

#: the other apps' functions (TASKS-428 INTERFACES), called late-bound through `_other_app`
LABORATORY_PAIR = "rnd_warehouse_management.rnd_warehouse_management.powder_receipt.laboratory_pair"


# ----------------------------------------------------------------------------------------------------------------
# small readers
# ----------------------------------------------------------------------------------------------------------------
def _container_item(record):
	"""The Container's item: `current_item_code`, else `item_to_manufacture`, else None."""
	record = record or {}
	return record.get("current_item_code") or record.get("item_to_manufacture") or None


def _record(container, for_update=False):
	"""-> the lot record `container` (`CONTAINER_FIELDS`, a frappe._dict) or None. `for_update`: a locking read."""
	if not container or not isinstance(container, str):
		return None
	return frappe.db.get_value(DOCTYPE, container, CONTAINER_FIELDS, as_dict=True, for_update=for_update)


def _refuse_missing(container):
	frappe.throw(_("Lot record {0} does not exist.").format(container), frappe.DoesNotExistError)


def _refuse_unless_container(record):
	if str(record.get("custom_batch_level") or "") != CONTAINER_LEVEL:
		frappe.throw(
			_(
				"Lot record {0} is not a Container (level 3): only a Container has a stock Batch of its own."
			).format(record.get("name"))
		)


def _refuse_unless_allowed(container, ptype):
	"""The user must hold `ptype` on the Container itself (the Batch, and for F.7 the Repack, are inserted by the
	action with ignore_permissions; design point 5)."""
	if not frappe.has_permission(DOCTYPE, ptype, container):
		frappe.throw(
			_("You may not change Container {0}, so you cannot do this.").format(container),
			frappe.PermissionError,
		)


def _batch_item(item, container):
	"""-> the Item's (has_batch_no, create_new_batch, stock_uom) as a frappe._dict. Refused when the Container
	has no item, the item does not exist, it is not batch-managed, or the site does not name its Batches."""
	if not item:
		frappe.throw(
			_(
				"Container {0} names no item (Current Item Code or Item to Manufacture), so it can have no stock Batch."
			).format(container)
		)
	rules = frappe.db.get_value("Item", item, ["has_batch_no", "create_new_batch", "stock_uom"], as_dict=True)
	if not rules:
		frappe.throw(_("Item {0} of Container {1} does not exist.").format(item, container))
	if not cint(rules.get("has_batch_no")):
		frappe.throw(
			_(
				"Item {0} of Container {1} is not managed by Batch, so the Container can have no stock Batch."
			).format(item, container)
		)
	if not cint(rules.get("create_new_batch")):
		frappe.throw(
			_(
				"Item {0} does not name its Batches automatically (Automatically Create New Batch is off), so no Batch can be made for Container {1} by the site's naming."
			).format(item, container)
		)
	return rules


def container_batch(container):
	"""-> the name of the ONE stock Batch of Container `container`: the Batch linked to it (`custom_batch_amb`)
	whose item is the Container's item; None when it has none. More than one is a data error: refused, naming
	them. A Container with no item: every Batch linked to it counts."""
	record = _record(container)
	item = _container_item(record)
	filters = {BATCH_LINK: container}
	if item:
		filters["item"] = item
	names = frappe.get_all("Batch", filters=filters, pluck="name", order_by="creation asc") or []
	if len(names) > 1:
		frappe.throw(
			_(
				"Container {0} has more than one stock Batch ({1}); it must have exactly one. Correct the data before it is moved."
			).format(container, ", ".join(names))
		)
	return names[0] if names else None


def new_container_batch(item, record, reference_doctype, reference_name):
	"""Insert a new Batch of `item` linked to Container `record` (a row of `CONTAINER_FIELDS`), named by the site
	(no `batch_id`: ERPNext's `Batch.autoname`), carrying the Container's lot number and its parts and its expiry
	date, under the batch projection's controller flag. -> its name. Nothing is written on the lot record."""
	batch = frappe.new_doc("Batch")
	batch.item = item
	batch.set(BATCH_LINK, record.get("name"))
	batch.reference_doctype = reference_doctype
	batch.reference_name = reference_name
	if record.get("expiry_date"):
		batch.expiry_date = record.get("expiry_date")
	batch.update(_golden_decomposition("", frappe._dict(record)))
	batch.flags[CONTROLLER_FLAG] = True
	batch.insert(ignore_permissions=True)
	return batch.name


# ----------------------------------------------------------------------------------------------------------------
# the Container's one stock Batch (design point 1, decision 530)
# ----------------------------------------------------------------------------------------------------------------
@frappe.whitelist(methods=["POST"])
def make_container_batch(container):
	"""Make the ONE stock Batch of Container `container` when it has none. Refused: the record does not exist, the
	user may not change it, it is not a Container, its item is not batch-managed (or the site does not name its
	Batches), or it already has its Batch. The Container's row is locked first, so two presses make one Batch.
	-> {"batch": name}."""
	record = _record(container, for_update=True)
	if not record:
		_refuse_missing(container)
	_refuse_unless_allowed(container, "write")
	_refuse_unless_container(record)
	item = _container_item(record)
	_batch_item(item, container)
	existing = container_batch(container)
	if existing:
		frappe.throw(_("Container {0} already has its stock Batch {1}.").format(container, existing))
	return {"batch": new_container_batch(item, record, DOCTYPE, container)}


@frappe.whitelist()
def container_panel(container):
	"""What the Container form needs for its stock buttons: {"batch": its stock Batch or None}. {} for a record
	that is not a Container. Read permission on the record is required."""
	if not frappe.has_permission(DOCTYPE, "read", container):
		frappe.throw(_("You may not read lot record {0}.").format(container), frappe.PermissionError)
	record = _record(container)
	if not record or str(record.get("custom_batch_level") or "") != CONTAINER_LEVEL:
		return {}
	return {"batch": container_batch(container)}


# ----------------------------------------------------------------------------------------------------------------
# the other apps, late-bound
# ----------------------------------------------------------------------------------------------------------------
def _other_app(path, what):
	"""-> the function at dotted `path` of another app. When the app is not installed on the site, or its version
	has no such function, `what` is refused in one sentence: nothing is judged without it (fail closed)."""
	app = path.split(".", 1)[0]
	missing = app not in (frappe.get_installed_apps() or [])
	if not missing:
		try:
			return frappe.get_attr(path)
		except (ImportError, AttributeError):
			missing = True
	frappe.throw(
		_(
			"{0} cannot be judged, because the function {1} of another app is missing. Install that app's version of the powder receipt; nothing was changed."
		).format(what, path)
	)


# ----------------------------------------------------------------------------------------------------------------
# what a Stock Entry row moves
# ----------------------------------------------------------------------------------------------------------------
def _row_batches(row):
	"""-> [batch, ...] a Stock Entry row moves, in order: the Batches of its Serial and Batch Bundle (the authority
	when it has one), then its own `batch_no` when the bundle does not list it (a row not yet submitted has no
	bundle). The same reading as the warehouse app's `qc_hold_gate.row_batches`."""
	batches = []
	bundle = row.get("serial_and_batch_bundle")
	if bundle:
		for batch in (
			frappe.get_all("Serial and Batch Entry", filters={"parent": bundle}, pluck="batch_no") or []
		):
			if batch and batch not in batches:
				batches.append(batch)
	if row.get("batch_no") and row.get("batch_no") not in batches:
		batches.append(row.get("batch_no"))
	return batches


def _lots_of(batches):
	"""-> {batch: the lot record it is linked to, or None} for `batches`."""
	batches = sorted({b for b in batches if b})
	if not batches:
		return {}
	rows = frappe.get_all("Batch", filters={"name": ["in", batches]}, fields=["name", BATCH_LINK]) or []
	found = {row.get("name"): row.get(BATCH_LINK) or None for row in rows}
	return {batch: found.get(batch) for batch in batches}


def _levels(lots):
	"""-> {lot record: its level as stored ("" for none)} for `lots`."""
	lots = sorted({lot for lot in lots if lot})
	if not lots:
		return {}
	rows = (
		frappe.get_all(DOCTYPE, filters={"name": ["in", lots]}, fields=["name", "custom_batch_level"]) or []
	)
	return {row.get("name"): str(row.get("custom_batch_level") or "") for row in rows}


# ----------------------------------------------------------------------------------------------------------------
# F.5 (decision 533): the Laboratory Work Order puts its A030x on the SAME Container
# ----------------------------------------------------------------------------------------------------------------
# A Laboratory Work Order consumes 030x (the powder of a Container, from QC-006) and produces A030x. It is
# recognised by the warehouse app (`powder_receipt.laboratory_pair(work_order)`: the Work Order's production item
# is the laboratory item of a settings pair, and its BOM consumes that pair's powder item), never from names.
# At the submit of its Manufacture entry:
#   * the consumed rows of the pair's powder item -> their Batches -> the Containers they are linked to: exactly
#     ONE Container per Manufacture entry (design point 2; several are refused: one entry per Container);
#   * each finished row of the laboratory item with no Batch gets a NEW Batch linked to that Container
#     (`new_container_batch`: the site's naming, the lot number, the controller flag), set on the row with
#     `use_serial_batch_fields` = 1, so ERPNext's own on_submit builds the row's bundle from it;
#   * a finished row that already names a Batch passes only when that Batch is linked to the same Container.
# Nothing is written on a lot record: the lot's golden number is unchanged. The Batch carries the Container's
# number and is reached from the lot by `custom_batch_amb`.
# Only an entry that consumes a Batch linked to a Container is asked about at all: an entry that consumes none
# (every Manufacture of a Work Order that is not about the powder of a Container) is not judged, and does not
# depend on the warehouse app being there.
def link_laboratory_output(doc, method=None):
	"""doc_events hook on Stock Entry, `before_submit`: F.5 for a Laboratory Work Order's Manufacture."""
	_laboratory_output(doc, make=True)


def check_laboratory_output(doc, method=None):
	"""doc_events hook on Stock Entry, `on_submit`: the same rule when the submit skipped validation (Frappe does
	not run `before_submit` under `doc.flags.ignore_validate`). Nothing is made here: ERPNext's on_submit has
	already given each finished row its bundle, and a Batch that is not linked to the Container is refused."""
	flags = getattr(doc, "flags", None) or {}
	if not flags.get("ignore_validate"):
		return
	_laboratory_output(doc, make=False)


def _laboratory_output(doc, make):
	if doc.get("purpose") != MANUFACTURE or not doc.get("work_order"):
		return
	rows = doc.get("items") or []
	consumed = [row for row in rows if row.get("s_warehouse") and not row.get("t_warehouse")]
	moved = {id(row): _row_batches(row) for row in consumed}
	lots = _lots_of(b for batches in moved.values() for b in batches)
	levels = _levels(lots.values())
	if not any(levels.get(lot) == CONTAINER_LEVEL for lot in lots.values() if lot):
		return
	work_order = doc.get("work_order")
	pair = _other_app(LABORATORY_PAIR, _("The Manufacture of Work Order {0}").format(work_order))(work_order)
	if not pair:
		return
	powder, laboratory = pair.get("powder_item"), pair.get("laboratory_item")
	containers = []
	for row in consumed:
		if row.get("item_code") != powder:
			continue
		for batch in moved[id(row)]:
			lot = lots.get(batch)
			if not lot or levels.get(lot) != CONTAINER_LEVEL:
				frappe.throw(
					_(
						"This Manufacture of Laboratory Work Order {0} consumes Batch {1} of {2}, which is not linked to a Container (level 3). Only the powder of a Container goes through the laboratory."
					).format(work_order, batch, powder)
				)
			if lot not in containers:
				containers.append(lot)
	if not containers:
		frappe.throw(
			_(
				"This Manufacture of Laboratory Work Order {0} consumes no Batch of {1} linked to a Container, so its {2} cannot be put on the Container."
			).format(work_order, powder, laboratory)
		)
	if len(containers) > 1:
		frappe.throw(
			_(
				"This Manufacture of Laboratory Work Order {0} consumes the powder of more than one Container ({1}). Make one Manufacture entry per Container, so that each {2} Batch is linked to its own Container."
			).format(work_order, ", ".join(sorted(containers)), laboratory)
		)
	container = containers[0]
	record = None
	for row in rows:
		if not row.get("t_warehouse") or row.get("item_code") != laboratory:
			continue
		named = _row_batches(row)
		if not named:
			if not make:
				frappe.throw(
					_("Row {0} of this Manufacture has no Batch of {1} linked to Container {2}.").format(
						row.get("idx"), laboratory, container
					)
				)
			record = record or _record(container)
			row.batch_no = new_container_batch(laboratory, record, "Stock Entry", doc.get("name"))
			row.use_serial_batch_fields = 1
			continue
		linked = _lots_of(named)
		for batch in named:
			if linked.get(batch) != container:
				frappe.throw(
					_(
						"Row {0} of this Manufacture names Batch {1} of {2}, which is linked to {3}, not to Container {4} whose powder it consumes. Leave the row's Batch empty: the Batch is made on the Container at the submit."
					).format(
						row.get("idx"), batch, laboratory, linked.get(batch) or _("no lot record"), container
					)
				)
