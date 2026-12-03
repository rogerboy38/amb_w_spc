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
or the function is absent the caller refuses in one sentence (`_other_app`); F.5 reads an absent `laboratory_pair`
as "no pairs" (`_late_bound`, review finding 1).
"""

import frappe
from frappe import _
from frappe.model import workflow as frappe_workflow
from frappe.utils import cint, flt, get_datetime, get_timedelta, getdate

from amb_w_spc.sfc_manufacturing import lot_quality
from amb_w_spc.sfc_manufacturing.batch_projection import CONTROLLER_FLAG, _golden_decomposition
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as lot_form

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
WAREHOUSE_SETTINGS = "rnd_warehouse_management.rnd_warehouse_management.powder_receipt.settings"
RECEIPT_STATES = "amb_w_tds.receipt.receipt_states"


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
def _absent(path, error):
	"""-> True when `error`, raised reading the dotted `path`, says that the module itself or the function itself
	is not there (an app version from before the function: its module is not found, or the module has no such
	attribute). Anything else (a module that fails while it is imported, a dependency of it that is not found) is
	not "absent": the app is there and broken."""
	module, _dot, name = path.rpartition(".")
	if isinstance(error, ModuleNotFoundError):
		return error.name == module
	if isinstance(error, AttributeError):
		found = getattr(error, "obj", None)
		return getattr(error, "name", None) == name and getattr(found, "__name__", None) == module
	return False


def _late_bound(path):
	"""-> the function at dotted `path` of another app, or None when that app is not installed on the site or its
	installed version has no such module or function (`_absent`). Any other failure to read it is raised as it is
	(fail closed: nothing is judged on a broken app)."""
	if path.split(".", 1)[0] not in (frappe.get_installed_apps() or []):
		return None
	try:
		return frappe.get_attr(path)
	except (ImportError, AttributeError) as error:
		if _absent(path, error):
			return None
		raise


def _other_app(path, what):
	"""-> the function at dotted `path` of another app. When the app is not installed on the site, or its version
	has no such function, `what` is refused in one sentence: nothing is judged without it (fail closed)."""
	function = _late_bound(path)
	if function is None:
		_refuse_missing_function(path, what)
	return function


def _refuse_missing_function(path, what):
	"""`what` is refused in one sentence: the function at `path` of another app is missing."""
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
# At the submit of its Manufacture entry it FAILS CLOSED (review finding 5): its finished A030x rows end on a Batch
# linked to ONE Container, or the entry is refused:
#   * the consumed rows of the pair's powder item -> their Batches -> the lot records they are linked to. Each must
#     be a Container: a Batch linked to a Sub-lot, a Lot or nothing is refused (the receipt works per Container),
#     and so is a consumed powder row that names no Batch (its Container cannot be told). Exactly ONE Container per
#     Manufacture entry (design point 2; several are refused: one entry per Container);
#   * an entry that consumes no powder at all (ERPNext's "Material Consumption for Manufacture" booked it before,
#     Manufacturing Settings `material_consumption`): the Container is read from the Work Order's SUBMITTED
#     "Material Consumption for Manufacture" entries (`Stock Entry.work_order`) posted after its last submitted
#     Manufacture (posting date and time, then creation: what was consumed before went into that Manufacture;
#     second read finding 2), only when every powder Batch they consumed is linked to the same ONE Container;
#     otherwise refused. A "Material Transfer for Manufacture" only
#     moves the powder to the Work-in-Progress warehouse, it consumes nothing, so it is not read;
#   * each finished row of the laboratory item with no Batch gets a NEW Batch linked to that Container
#     (`new_container_batch`: the site's naming, the lot number, the controller flag), set on the row with
#     `use_serial_batch_fields` = 1, so ERPNext's own on_submit builds the row's bundle from it;
#   * a finished row that already names a Batch passes only when that Batch is linked to the same Container.
# Nothing is written on a lot record: the lot's golden number is unchanged. The Batch carries the Container's
# number and is reached from the lot by `custom_batch_amb`.
# Every Manufacture of a Work Order asks the warehouse app's `laboratory_pair`. A site without the warehouse app,
# or with a version of it from before that function (rnd before 2.5.0: no `powder_receipt` module, so no Warehouse
# Quality Settings), has no pairs, so no Laboratory Work Order: there only an entry that consumes a Container's
# Batch is refused (it cannot be judged), and every other entry is not judged (review finding 1). Any other failure
# (the module fails at its import, `laboratory_pair` raises) is not caught: the submit fails (fail closed).
CONSUMPTION = "Material Consumption for Manufacture"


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


def _consumed(rows):
	"""-> the rows of a Stock Entry that consume stock (a source warehouse, no target)."""
	return [row for row in rows or [] if row.get("s_warehouse") and not row.get("t_warehouse")]


def _containers_of(work_order, powder, rows, earlier=False):
	"""-> the Containers whose Batches of `powder` the consumed `rows` take, in order. Refused: a powder row that
	names no Batch, or a Batch linked to a record that is not a Container (a Sub-lot, a Lot, nothing). `earlier`:
	the rows are those of the Work Order's earlier consumption entries, and the sentences say so."""
	moved = [(row, _row_batches(row)) for row in rows if row.get("item_code") == powder]
	lots = _lots_of(b for _row, batches in moved for b in batches)
	levels = _levels(lots.values())
	containers = []
	for row, batches in moved:
		if not batches:
			if earlier:
				frappe.throw(
					_(
						"A Material Consumption for Manufacture entry of Laboratory Work Order {0} takes {1} without naming its Batch, so the Container of this Manufacture cannot be told: make the Manufacture consume the Container's Batch, one Container per entry."
					).format(work_order, powder)
				)
			frappe.throw(
				_(
					"Row {0} of this Manufacture of Laboratory Work Order {1} consumes {2} without naming its Batch, so its Container cannot be told: make the Manufacture consume the Container's Batch, one Container per entry."
				).format(row.get("idx"), work_order, powder)
			)
		for batch in batches:
			lot = lots.get(batch)
			if lot and levels.get(lot) == CONTAINER_LEVEL:
				if lot not in containers:
					containers.append(lot)
				continue
			if earlier:
				frappe.throw(
					_(
						"A Material Consumption for Manufacture entry of Laboratory Work Order {0} takes Batch {1} of {2}, which is not linked to a Container (level 3), so the Container of this Manufacture cannot be told: make the Manufacture consume the Container's Batch, one Container per entry."
					).format(work_order, batch, powder)
				)
			frappe.throw(
				_(
					"This Manufacture of Laboratory Work Order {0} consumes Batch {1} of {2}, which is not linked to a Container (level 3). Only the powder of a Container goes through the laboratory."
				).format(work_order, batch, powder)
			)
	return containers


def _posted(entry):
	"""-> the order of a Stock Entry in the stock ledger: posting date, posting time, then creation (ERPNext orders
	the Stock Ledger Entries it makes by `posting_datetime`, then `creation`)."""
	return (
		getdate(entry.get("posting_date")),
		get_timedelta(entry.get("posting_time")),
		get_datetime(entry.get("creation")),
	)


def _earlier_consumption(work_order, powder, current=None):
	"""-> the Containers of the powder consumed by the Work Order's SUBMITTED "Material Consumption for
	Manufacture" entries (ERPNext links them by `Stock Entry.work_order`) posted AFTER the Work Order's last
	submitted Manufacture (`_posted`; a cancelled one does not count, and the entry being submitted, `current`, is
	not one of them), as `_containers_of` reads them. What was consumed before the last Manufacture went into it."""
	entries = frappe.get_all(
		"Stock Entry",
		filters={"work_order": work_order, "purpose": ["in", [MANUFACTURE, CONSUMPTION]], "docstatus": 1},
		fields=["name", "purpose", "posting_date", "posting_time", "creation"],
	)
	entries = [entry for entry in entries if entry.get("name") != current]
	made = [_posted(entry) for entry in entries if entry.get("purpose") == MANUFACTURE]
	since = max(made) if made else None
	entries = [
		entry.get("name")
		for entry in entries
		if entry.get("purpose") == CONSUMPTION and (since is None or _posted(entry) > since)
	]
	if not entries:
		return []
	rows = frappe.get_all(
		"Stock Entry Detail",
		filters={"parent": ["in", sorted(entries)], "item_code": powder},
		fields=["idx", "item_code", "s_warehouse", "t_warehouse", "batch_no", "serial_and_batch_bundle"],
	)
	return _containers_of(work_order, powder, _consumed(rows), earlier=True)


def _laboratory_output(doc, make):
	if doc.get("purpose") != MANUFACTURE or not doc.get("work_order"):
		return
	work_order = doc.get("work_order")
	rows = doc.get("items") or []
	consumed = _consumed(rows)
	find_pair = _late_bound(LABORATORY_PAIR)
	if find_pair is None:
		# no warehouse app, or one from before `laboratory_pair` (rnd 2.5.0): it has no Warehouse Quality Settings,
		# so no pairs and no Laboratory Work Order; only the powder of a Container cannot be judged (review finding 1)
		lots = _lots_of(b for row in consumed for b in _row_batches(row))
		if not any(level == CONTAINER_LEVEL for level in _levels(lots.values()).values()):
			return
		_refuse_missing_function(LABORATORY_PAIR, _("The Manufacture of Work Order {0}").format(work_order))
	pair = find_pair(work_order)
	if not pair:
		return
	powder, laboratory = pair.get("powder_item"), pair.get("laboratory_item")
	containers = _containers_of(work_order, powder, consumed)
	if not containers:
		# it consumes no powder: the consumption was booked before, by Material Consumption for Manufacture
		containers = _earlier_consumption(work_order, powder, doc.get("name"))
		if len(containers) != 1:
			frappe.throw(
				_(
					"This Manufacture of Laboratory Work Order {0} consumes no {1}, and the Work Order's submitted Material Consumption for Manufacture entries since its last Manufacture do not tell exactly one Container ({2}), so its {3} would be on no Container: make the Manufacture consume the Container's Batch, one Container per entry."
				).format(work_order, powder, ", ".join(sorted(containers)) or _("none"), laboratory)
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


# ----------------------------------------------------------------------------------------------------------------
# F.7 (decisions 530 and 532 revised): "Split off cuñetes"
# ----------------------------------------------------------------------------------------------------------------
# The inspector finds a damaged cuñete on a Container in Powder Receiving. The Container's Receipt certificate
# judges the WHOLE Container, so the damaged cuñetes are first split off into a new sibling Container (same
# Sub-lot, same Work Order, the lot's number: the rules of any new child, born Pending, no inherited release, 461),
# which gets its own Receipt certificate. ONE request, with no commit inside: any refusal, at any step, rolls back
# everything (the new Container, its Batch, the Repack, the rows moved, both history rows).
#   1. checks, before anything is written: a reason; the Container's row locked; write on it; level 3; the rows
#      chosen are its own, some but not all; no approved Receipt certificate (the certificates app's
#      `receipt_states`, late-bound, fail closed: "receivable" and "rejected" both mean an approved one); Powder
#      Receiving set (the warehouse app's `settings`, late-bound); the item's stock unit is kg; the Container's one
#      stock Batch, holding in Powder Receiving at least the weight of the cuñetes chosen;
#   2. the weight per cuñete: the row's `net_weight` when it is > 0, else the settings' `kg_per_cunete`, else
#      refused (the site records weights on the barrel rows: gross, tara, net, read-only, `validate_barrel_weights`);
#   3. the new Container: built as the hierarchy button builds a Container under the same parent, with the chosen
#      rows copied in, inserted by `lot_quality.insert_child(split_from=...)` (its own history row);
#   4. its stock Batch (`new_container_batch`), and ONE Repack Stock Entry, both rows in Powder Receiving: the old
#      Batch out, the new Batch in (`is_finished_item`), `use_serial_batch_fields` = 1; inserted and submitted
#      here, through the active Stock Entry workflow's submitting action when one is active (`_submit`);
#   5. the chosen rows removed from the Container and one history row on it ("Batch Updated"), then its save.
# Rights (design point 5): the user needs write on the Container; the Batch and the Repack are inserted by this
# action with ignore_permissions, and both history rows and the Repack's remarks name the user.
REPACK = "Repack"
SPLIT_ACTION = "Batch Updated"  # an option of Batch Processing History.processing_action (no schema change)
#: the stock units taken as kilograms
KG_UNITS = ("kg", "kgs", "kilogram", "kilograms")
#: what is not copied from a barrel row into the new Container's row
_ROW_HOUSEKEEPING = frozenset(
	{
		"name",
		"parent",
		"parenttype",
		"parentfield",
		"idx",
		"doctype",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
		"__islocal",
		"__unsaved",
	}
)


def _batch_qty(batch, warehouse):
	"""The stock of `batch` in `warehouse` (ERPNext's `get_batch_qty`)."""
	from erpnext.stock.doctype.batch.batch import get_batch_qty

	return flt(get_batch_qty(batch_no=batch, warehouse=warehouse))


def _chosen(rows):
	"""-> the names of the barrel rows asked for, once each, in the order given (a JSON list, or a list, of row
	names or of rows with a `name`)."""
	if isinstance(rows, str):
		rows = frappe.parse_json(rows) if rows.strip() else []
	names = []
	for row in rows or []:
		name = row.get("name") if isinstance(row, dict) else row
		if name and isinstance(name, str) and name not in names:
			names.append(name)
	return names


def _refuse_split(message):
	frappe.throw(message, title=_("Split off cuñetes"))


@frappe.whitelist(methods=["POST"])
def split_off_cunetes(container, rows, reason):
	"""F.7: split the barrel rows `rows` (their names) of Container `container` off into a new sibling Container,
	with `reason`. -> {"container", "batch", "stock_entry", "qty"}. See the comment above for the order of work."""
	reason = reason.strip() if isinstance(reason, str) else ""
	if not reason:
		_refuse_split(_("A reason is required to split off cuñetes; nothing was split off."))
	chosen = _chosen(rows)
	record = _record(container, for_update=True)
	if not record:
		_refuse_missing(container)
	_refuse_unless_allowed(container, "write")
	if str(record.get("custom_batch_level") or "") != CONTAINER_LEVEL:
		_refuse_split(
			_(
				"Lot record {0} is not a Container (level 3): only the cuñetes of a Container are split off."
			).format(container)
		)
	source = frappe.get_doc(DOCTYPE, container)
	barrels = list(source.get(lot_quality.BARRELS_TABLE) or [])
	if not chosen:
		_refuse_split(_("Choose at least one cuñete of Container {0} to split off.").format(container))
	own = {row.get("name") for row in barrels}
	strangers = [name for name in chosen if name not in own]
	if strangers:
		_refuse_split(
			_("{0} are not barrel serial rows of Container {1}; nothing was split off.").format(
				", ".join(strangers), container
			)
		)
	if len(chosen) >= len(barrels):
		_refuse_split(
			_(
				"All the cuñetes of Container {0} were chosen, and at least one must stay on it; nothing was split off."
			).format(container)
		)
	missing = lot_quality.missing_for_history_row(source)
	if missing:
		_refuse_split(
			_(
				"Container {0} cannot carry the history row of the split: it has no {1}. Fill it on the Container; nothing was split off."
			).format(container, " / ".join(missing))
		)
	what = _("Splitting off cuñetes of Container {0}").format(container)
	state = (_other_app(RECEIPT_STATES, what)([container]) or {}).get(container) or {}
	if state.get("state") in ("receivable", "rejected"):
		_refuse_split(
			_(
				"Container {0} already has an approved Receipt certificate ({1}), so its cuñetes can no longer be split off."
			).format(container, state.get("certificate") or _("not named"))
		)
	if state.get("state") != "pending":
		_refuse_split(
			_("The receipt state of Container {0} could not be read, so nothing was split off.").format(
				container
			)
		)
	settings = _other_app(WAREHOUSE_SETTINGS, what)() or {}
	receiving = settings.get("powder_receiving_warehouse")
	if not receiving:
		_refuse_split(
			_("Powder Receiving is not set in the Warehouse Quality Settings, so nothing was split off.")
		)
	item = _container_item(record)
	rules = _batch_item(item, container)
	unit = rules.get("stock_uom") or ""
	if unit.strip().lower() not in KG_UNITS:
		_refuse_split(
			_(
				"The stock unit of item {0} is {1}, not kg, so the weight of the cuñetes cannot be moved; nothing was split off."
			).format(item, unit or "-")
		)
	batch = container_batch(container)
	if not batch:
		_refuse_split(
			_(
				"Container {0} has no stock Batch, so its cuñetes have no stock to move. Make its stock Batch first; nothing was split off."
			).format(container)
		)
	moving = [row for row in barrels if row.get("name") in chosen]
	per_cunete = flt(settings.get("kg_per_cunete"))
	qty = 0.0
	for row in moving:
		weight = flt(row.get("net_weight")) if flt(row.get("net_weight")) > 0 else per_cunete
		if weight <= 0:
			_refuse_split(
				_(
					"Cuñete {0} has no net weight, and the Warehouse Quality Settings give no kg per cuñete; nothing was split off."
				).format(row.get("barrel_serial_number") or row.get("name"))
			)
		qty += weight
	qty = round(qty, 6)
	held = flt(_batch_qty(batch, receiving))
	if round(held, 6) < qty:
		_refuse_split(
			_(
				"The stock of Container {0} is not in Powder Receiving ({1}): its Batch {2} holds {3} kg there, and the cuñetes chosen weigh {4} kg. Nothing was split off."
			).format(container, receiving, batch, round(held, 6), qty)
		)
	parent_name = source.get("parent_batch_amb")
	if not parent_name:
		_refuse_split(
			_(
				"Container {0} has no record above it, so no Container can be made beside it; nothing was split off."
			).format(container)
		)
	parent = frappe.get_doc(DOCTYPE, parent_name)
	serials = [row.get("barrel_serial_number") or row.get("name") for row in moving]

	sibling = _sibling(parent, moving)
	lot_quality.insert_child(sibling, parent, split_from=lot_quality.SplitOff(container, serials, reason))
	new_batch = new_container_batch(
		item,
		{
			"name": sibling.name,
			"custom_golden_number": sibling.get("custom_golden_number"),
			"expiry_date": sibling.get("expiry_date"),
		},
		DOCTYPE,
		sibling.name,
	)
	user = frappe.session.user
	remark = "split off {} cuñetes ({}) of Container {} into Container {}; reason: {} | by {}".format(
		len(serials), ", ".join(serials), container, sibling.name, reason, user
	)
	entry = _repack(item, unit, qty, receiving, batch, new_batch, remark, container)

	source.set(lot_quality.BARRELS_TABLE, [row for row in barrels if row.get("name") not in chosen])
	source.append(
		lot_quality.HISTORY_TABLE,
		{
			"date": frappe.utils.nowdate(),
			"plant": source.get("current_plant2"),
			"item_code": source.get("current_item_code") or source.get("item_to_manufacture"),
			"batch_reference": source.name,
			"quality_status": source.get("quality_status") or lot_quality.PENDING,
			"processing_action": SPLIT_ACTION,
			"changed_by": user,
			"comments": "split off {} cuñetes ({}) into Container {}, {} kg by Repack {}; reason: {} | by {} at {}".format(
				len(serials),
				", ".join(serials),
				sibling.name,
				qty,
				entry.name,
				reason,
				user,
				frappe.utils.now(),
			),
			"system_generated": 1,
		},
	)
	source.save()
	return {"container": sibling.name, "batch": new_batch, "stock_entry": entry.name, "qty": qty}


def _sibling(parent, moving):
	"""The new Container under `parent`, as the hierarchy button builds one (`create_child_batch`): every listed
	field the parent's, the Lot's Work Order, a blank record otherwise; with the rows `moving` copied in."""
	sibling = frappe.new_doc(DOCTYPE)
	sibling.custom_batch_level = CONTAINER_LEVEL
	sibling.parent_batch_amb = parent.name
	lot_form._take_from_parent(sibling, parent, keep_what_was_sent=False)
	sibling.work_order_ref = lot_form.work_order_of(lot_form.lot_above(parent.name)) or sibling.work_order_ref
	sibling.processed_quantity = 0
	sibling.processing_history = []
	sibling.batch_status = "Draft"
	sibling.set(lot_quality.BARRELS_TABLE, [])
	for row in moving:
		values = dict(row) if isinstance(row, dict) else row.as_dict()
		sibling.append(
			lot_quality.BARRELS_TABLE, {k: v for k, v in values.items() if k not in _ROW_HOUSEKEEPING}
		)
	return sibling


#: the Stock Entry flag that marks the split's own Repack (TASKS-428 INTERFACES, "Added after review"): its value is
#: the source Container's name. Frappe never takes `flags` from a client (`base_document.RESERVED_KEYWORDS`), so
#: only server code sets it; the warehouse app exempts a Repack from its QC hold gate and from G1 only when it is
#: set AND both rows (exactly one source row, one finished row) stay in Powder Receiving.
SPLIT_FLAG = "powder_split"


def _repack(item, unit, qty, warehouse, old_batch, new_batch, remark, container):
	"""ONE Repack Stock Entry: `qty` of `item` from `old_batch` to `new_batch`, exactly one source row and one
	finished row, both in `warehouse` (Powder Receiving); flagged `SPLIT_FLAG` = `container` (the source Container)
	before its insert and submit; inserted with ignore_permissions and submitted (`_submit`). -> the Stock Entry."""
	entry = frappe.new_doc("Stock Entry")
	entry.flags[SPLIT_FLAG] = container
	entry.stock_entry_type = REPACK
	entry.purpose = REPACK
	entry.company = frappe.db.get_value("Warehouse", warehouse, "company")
	entry.remarks = remark
	row = {
		"item_code": item,
		"qty": qty,
		"transfer_qty": qty,
		"uom": unit,
		"stock_uom": unit,
		"conversion_factor": 1,
		"use_serial_batch_fields": 1,
	}
	entry.append("items", dict(row, s_warehouse=warehouse, batch_no=old_batch))
	entry.append("items", dict(row, t_warehouse=warehouse, batch_no=new_batch, is_finished_item=1))
	entry.insert(ignore_permissions=True)
	_submit(entry)
	return entry


def _submit(entry):
	"""Submit `entry`. When a Stock Entry workflow is active (the warehouse app ships "Stock Entry Dual Signature
	Approval": Draft -> Approve -> Approved, role All), through its action that leads from the entry's state to a
	submitted state, "Approve" first: the user must hold the action's role, its condition must hold, and so must
	the self-approval rule (`frappe.model.workflow`). Then the entry is submitted under the action's ignore_permissions
	and its state set to the action's next state, with the workflow's comment, as `apply_workflow` does. (Not
	`apply_workflow` itself: it reloads the entry and checks read and submit on Stock Entry for the user, which an
	inspector does not hold; design point 5.) -> the action taken, or None with no workflow."""
	name = frappe_workflow.get_workflow_name(entry.doctype)
	if not name:
		entry.submit()
		return None
	workflow = frappe.get_doc("Workflow", name)
	field = workflow.workflow_state_field
	current = entry.get(field) or (workflow.states[0].state if workflow.states else None)
	submitted = {state.state for state in workflow.states if cint(state.doc_status) == 1}
	roles = set(frappe.get_roles())
	ways = [
		way
		for way in workflow.transitions
		if way.state == current
		and way.next_state in submitted
		and way.allowed in roles
		and frappe_workflow.is_transition_condition_satisfied(way, entry)
	]
	ways.sort(key=lambda way: way.action != "Approve")
	if not ways:
		_refuse_split(
			_(
				"The Stock Entry workflow {0} gives you no action that submits a Stock Entry from {1}, so the Repack cannot be submitted; nothing was split off."
			).format(name, current)
		)
	way = ways[0]
	if not frappe_workflow.has_approval_access(frappe.session.user, entry, way):
		_refuse_split(
			_(
				"The Stock Entry workflow {0} does not let you approve a Stock Entry you made, so the Repack cannot be submitted; nothing was split off."
			).format(name)
		)
	entry.submit()
	if entry.get(field) != way.next_state:
		entry.db_set(field, way.next_state, update_modified=False)
	entry.add_comment("Workflow", way.next_state)
	return way.action
