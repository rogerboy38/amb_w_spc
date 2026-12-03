"""The quality status of a lot record (Batch AMB) and the one place that writes it (TASKS-384 B3).

A lot record's `quality_status` says what its certificate says. Nobody edits it by hand: a certificate that reaches
"Approved" sets it (`certificate_approved`), a certificate that leaves "Approved" takes it back
(`certificate_withdrawn`), and both go through `set_lot_quality_status`, THE ONLY WRITER. Every other change of the
status, or of the four fields that say where it came from, is refused on the server for every role
(`refuse_hand_change`, hooked on Batch AMB in hooks.py).

The vocabulary (decisions 303 and 315) is fixed here and must equal the option lists of the DocType JSON
(tests/test_lot_quality.py fails when they drift) and the same constants of amb_w_tds/quality_vocabulary.py.

Hand hold (decision 315): a record whose `status_source` is "Hold action" keeps `quality_status` "Hold" whatever a
certificate does. The certificate's verdict is stored in `certificate_status` / `released_by*` and takes effect when
the hold is lifted (`lift_hand_hold`).

The hold action (TASKS-414, decisions 396-403): a hand hold is placed and lifted only by the Quality Hold document
(`doctype/quality_hold`): its submit places it, its whitelisted `lift` lifts it. The writer's two hold paths
(`_set` with source "Hold action", reached by `set_lot_quality_status`; `_lift`, reached by `lift_hand_hold`) refuse
any caller that does not pass `_HOLD_KEY`, which only that controller passes. `hold_line` says whether a record above
a lot record (itself included) is on a hand hold, and names it and its hold only to a user who may read each
(`held_record`: the name only, for older callers). The place and the lift are each summed up once
(`send_hold_summary`, through the release summary's `_send_summary` and recipient rules).

Down the hierarchy (TASKS-384 B4, decision 319): an approval is written down `parent_batch_amb` to the sub-lots
and the containers below the certificate's record, as source "Inherited" naming the same certificate. A record with
a certificate of its own is left alone together with everything below it (those follow it). A withdrawal resets only
the records this certificate wrote; a sub-lot that loses its own certificate takes the status of its nearest
certified ancestor. A hand hold is a matter of the one record that is held: its status stays "Hold" while its
`certificate_status` / `released_by*` keep following the certificate like any other record, and the records below
it are written as usual.

How an approval is written, for a lot with S sub-lots and C containers: 1 + S full document saves (the lot and each
sub-lot), each with ONE history row; the containers are written by a direct column write, one UPDATE per saved
record that has containers below it, with no history row of their own. The row of the lot or sub-lot above them
names every container written with it and its status before and after. See `LotTable.write_columns` for why, and
for what a direct column write does not do.

The parent pointer (review of TASKS-384, finding 3): a record that carries a certificate's state cannot be moved
under another record by hand (`refuse_hand_change`), and a withdrawal also resets every record that still names
the withdrawn certificate in `released_by*`, wherever it sits in the tree (`_reset_elsewhere`), so a record moved
before that refusal existed is found too.

The certificate link (finding 7): the approval writes the certificate on the record it is approved for, in
`coa_reference` (COA AMB) or `coa_amb2` (COA AMB2), in the same save and the same history row; the withdrawal
takes it back from the field when it still points at the withdrawn certificate. The lot's field "COA AMB"
(`coa_amb`, TASKS-427 item A.9.1 and review finding 10) names the customer certificate that RELEASES the record,
and only while it does (`_release_link`). Records that inherit get no link written.
The two fields stay editable by hand and are NOT guarded: they are a pointer for readers, not the status.

What the refusal covers and what it does not: see `refuse_hand_change`.

A release is quiet record by record and summed up once (TASKS-387 item 4, decisions 324 and 325): the saves of
`LotTable.save` made for a certificate's approval or withdrawal carry a second private object (`is_release_save`),
and the lot controller then skips its per-record mail (`notify_stakeholders`, with its "Notifications Sent" history
row). (It also skipped its Lote AMB sync, which TASKS-427 item A.7 switched off for every save.) Instead `certificate_approved` / `certificate_withdrawn` send ONE summary per call that
wrote any record (`send_release_summary`): who, what, every record written. See there for how it waits for the
commit. A release never fails because of mail (TASKS-388, decision 328): a summary that cannot be queued is
written into the release's own history row as "summary not sent: <reason>" and what the release wrote is kept.

TASKS-390: muted mail is noted, not queued (decision 333, `_send_summary`); a share is summed up like a release
(decision 334, `certificate_shared`); a child created after its parent's certificate was approved is born Pending
(decision 336, `insert_child`); the worst result wins when more than one certificate stands for a record
(decision 338, `others` of `certificate_approved`, a list as `standing` of `certificate_withdrawn`).

TASKS-391: a container created under a sub-lot whose status comes from a certificate inherits it at its birth
(decision 342, amends 336, `insert_child`); a sub-lot created after an approval is still born Pending.
TASKS-392: the same for a container created directly under a lot (decision 344); a copy of a lot record carries
no certificate link (decision 345, `reset_for_copy`; the three link fields are also "no copy" in the DocType).
TASKS-397: a duplicate of a lot record is a clean new record (decision 346, `insert_copy`): none of the source's
history rows (the history table is also "no copy" in the DocType), one row "copied from <source>" written here, the
parent pointer kept, and a duplicated container under a certified lot or sub-lot inherits as a new one does (344).

No move under a hold (TASKS-388, decision 329): `parent_batch_amb` of a record cannot be changed while the chain
above its stored parent, or above its new parent, holds a record on a hand hold (`_refuse_move_under_hold`), and a
merge of a record whose chain or whose target's chain holds one is refused (`refuse_merge_under_hold`).

TASKS-426 item E (decision 453): the rules of a new record under a parent apply at its insert by ANY path (the
hierarchy button, "Duplicate Batch", the form's own Duplicate, a hand-filled form, an import, the API). ONE function
holds them (`born`); `insert_child` calls it, and the lot controller's `before_insert` hook calls it for every
record that did not come through `insert_child` (`born_at_insert`). See `born` for the seam with the guard.

What an approval or a withdrawal would do, without doing it (TASKS-425 items D and E, decisions 442 and 447):
`preview_approval` / `preview_withdrawal` run the SAME `_approve` / `_withdraw` against a `PreviewTable`, which reads
the lot table and keeps every write to itself. Nothing is saved, no history row, no mail.
"""

import html

import frappe
from frappe import _

# ---- vocabulary: the same text in amb_w_tds/quality_vocabulary.py ----
LOT_STATUSES = ("Pending", "Passed", "Failed", "Hold")
CERTIFICATE_RESULTS = ("Pending", "Pass", "Fail", "Partial", "No Tests")
RESULT_TO_LOT_STATUS = {"Pass": "Passed", "Fail": "Failed", "Partial": "Hold"}
STATUS_SOURCES = ("", "Own certificate", "Inherited", "Hold action")

PENDING = "Pending"
PASSED = "Passed"
HOLD = "Hold"
RELEASED_STATUS = "Passed"  # the status that releases a record (RESULT_TO_LOT_STATUS["Pass"])
OWN_CERTIFICATE = "Own certificate"
INHERITED = "Inherited"
HOLD_ACTION = "Hold action"

DOCTYPE = "Batch AMB"
# the status and the four fields that say where it came from: written by this module only
GUARDED_FIELDS = (
	"quality_status",
	"status_source",
	"released_by_doctype",
	"released_by",
	"certificate_status",
)
# the lot record's link to its certificate, by the certificate's type: written with the approval, on the record
# the certificate is approved for only; editable by hand, not guarded
CERTIFICATE_LINKS = {"COA AMB": "coa_reference", "COA AMB2": "coa_amb2"}
# TASKS-427 item A.9.1 (decision 471): the lot's field "COA AMB" (`coa_amb`), the older link to a customer
# certificate, is filled "when a customer certificate releases the lot" and cleared at its withdrawal. Until this
# task the approval filled "COA Reference" and the deciding certificate only, and "COA AMB" stayed as it was
# (empty on a lot made since TASKS-391). Review of TASKS-427, finding 10: it is NOT written with `coa_reference`
# at any result; it names a customer certificate only while that certificate releases the record
# (`_release_link`).
RELEASE_LINK = "coa_amb"
RELEASE_LINK_TYPE = "COA AMB"
LINK_FIELDS = (*CERTIFICATE_LINKS.values(), RELEASE_LINK)
PARENT_FIELD = "parent_batch_amb"
RECORD_FIELDS = ("name", PARENT_FIELD, "custom_batch_level", *GUARDED_FIELDS, *LINK_FIELDS)
# a certificate is made for a lot or a sub-lot; containers follow (decision 319)
CERTIFICATE_LEVELS = ("1", "2")
# written down to, without a history row of its own; a record of any other level is not written
CONTAINER_LEVEL = "3"
SUB_LOT_LEVEL = "2"

HISTORY_TABLE = "processing_history"
HISTORY_DOCTYPE = "Batch Processing History"  # the child DocType of HISTORY_TABLE
HISTORY_ACTION = "Quality Status Changed"  # an option of Batch Processing History.processing_action

# How the guard knows a save is this module's: the writer puts THIS OBJECT in doc.flags for the length of its own
# save. It is compared by identity, so nothing that arrives as data (a form, the REST API, an import file, a
# Server Script's dict) can be it; see `refuse_hand_change` for what remains.
WRITER_FLAG = "lot_quality_writer"
_WRITER = object()
# The same, for the saves of a RELEASE only (an approval or a withdrawal of a certificate, `LotTable.save` with
# `LotTable.release` set): the lot controller asks `is_release_save` and skips its per-record mail (and, until
# TASKS-427 switched it off for every save, its Lote AMB sync). Not set by `insert_child`. Also set for the saves of the install reset (TASKS-390 item 7, `patches/v15_9_0`):
# a reset at migrate mails nobody per record; and for the saves of a hand hold placed or lifted by the Quality Hold
# controller (TASKS-414 review, its `_fresh_table`): the hold's one summary is its message.
RELEASE_FLAG = "lot_quality_release"
_RELEASE = object()
# The pass of a BIRTH (TASKS-426 item E, decision 453): `born` puts an instance of `_Birth` in doc.flags, holding
# the five guarded values the rules gave the new record. The guard lets an INSERT pass only with exactly those
# values, at both of its lines, and takes the pass down at its second line. Recognised by its type, a class of this
# module: nothing that arrives as data is an instance of it. Unlike the writer's pass it never lets a value through
# unseen, and it is not a writer's pass: a later save of the same document object is judged like any other.
BIRTH_FLAG = "lot_quality_birth"


class _Birth:
	__slots__ = ("values",)

	def __init__(self, values):
		self.values = dict(values)


# TASKS-427 item A.9.2 (decision 471): ONE stored value for "none" in the two status Selects whose first option
# is the empty one: THE EMPTY STRING, never NULL. Chosen because it is what a site already stores by most paths (the
# framework's default of such a Select at an insert, and since the site run of TASKS-426 every birth of a Sub-lot or
# Container, `BORN_EMPTY`), it is an option of the field (NULL is not), and a report or a filter "status source is
# empty" then has one value to ask for. The two links of the deciding certificate (`released_by_doctype`,
# `released_by`) are not Selects: their "none" stays NULL, what the framework stores for an empty link.
# Written so at EVERY write, at the two places a value reaches the database: the guard's first line, which runs
# before every save of a lot record by any path, the writer's own included (`_empty_as_stored`: a withdrawal's
# save through `LotTable.save`, a Lot from an import file, which gets no framework default); and the containers'
# column write, which runs no document event (`LotTable.write_columns`: `_as_stored`). A birth already did
# (`BORN_EMPTY`). The rules themselves (`_resolve`) still say None for "no value": only what is stored is made one.
# Rows stored before: patch v15_11_0. Readers treat both alike (`_norm`), as before.
EMPTY_AS_STORED = {"status_source": "", "certificate_status": ""}

# who never receives a summary (narrowest reading of "enabled users only": these two are not people)
NOT_PEOPLE = ("Administrator", "Guest")

# The seam of the hold action (decision 397, TASKS-414): the writer's two hold paths (placing: `_set` with source
# "Hold action"; lifting: `_lift`) refuse unless THIS OBJECT is passed as `key`. Only the Quality Hold controller
# (`doctype/quality_hold/quality_hold.py`) passes it. It is compared by identity, so no client call can supply it:
# neither path is whitelisted, and a value that travels as data (a form, REST, `frappe.call` arguments, a Server
# Script's dict) is never this object. What is NOT covered, as for `_WRITER`: Python code on the server that imports
# this module and passes the object itself.
_HOLD_KEY = object()
QUALITY_HOLD = "Quality Hold"  # the DocType of the hold action


# ----------------------------------------------------------------------------------------------------------------
# small pure helpers
# ----------------------------------------------------------------------------------------------------------------
def _norm(fieldname, value):
	"""An empty status is "Pending" everywhere in this app; an empty other field is ""."""
	if fieldname == "quality_status":
		return value or PENDING
	return value or ""


def _as_stored(values):
	"""-> `values` with an empty status Select as it is stored: the empty string (`EMPTY_AS_STORED`). A new dict."""
	return {
		fieldname: (EMPTY_AS_STORED[fieldname] if fieldname in EMPTY_AS_STORED and not value else value)
		for fieldname, value in values.items()
	}


def _empty_as_stored(doc):
	"""The same on a document about to be saved: a status Select that is None becomes the empty string. Nothing
	else is touched, and to the guard the two are the same value (`_norm`)."""
	for fieldname, empty in EMPTY_AS_STORED.items():
		if doc.get(fieldname) is None:
			doc.set(fieldname, empty)


def _level(record):
	return str(record.get("custom_batch_level") or "1")


def _after(before, values):
	"""-> the GUARDED_FIELDS of a record once `values` are written (and the certificate link, when `values`
	names one), or None when that changes nothing."""
	after = dict({fieldname: before.get(fieldname) for fieldname in GUARDED_FIELDS}, **values)
	if all(_norm(f, before.get(f)) == _norm(f, after[f]) for f in after):
		return None
	return after


def _link_at_approval(certificate_doctype, certificate):
	"""-> {link field: certificate} for the record the certificate is approved for, the link field of its type
	(`CERTIFICATE_LINKS`), at any result; {} for a type with no field. ("COA AMB": `_release_link`.)"""
	fieldname = CERTIFICATE_LINKS.get(certificate_doctype)
	return {fieldname: certificate} if fieldname else {}


def _link_at_withdrawal(record, certificate_doctype, certificate, standing):
	"""-> what becomes of the record's link when the certificate is withdrawn (the link field of its type,
	`CERTIFICATE_LINKS`): nothing unless the field still points at the withdrawn certificate; then the
	certificate that still stands when it is of the same type (the field links to one type), else empty.
	`standing`: a list (`_standing_list`); of several of the same type, the one that holds the status when it is
	of that type, else the first. ("COA AMB": `_release_link`.)"""
	fieldname = CERTIFICATE_LINKS.get(certificate_doctype)
	if not fieldname or record.get(fieldname) != certificate:
		return {}
	return {fieldname: _link_left_standing(certificate_doctype, standing)}


def _stands_after(standing, approved=None):
	"""-> [(type, certificate, result, mapped status or None)]: the certificates that stand for a record once an
	approval or a withdrawal is written, the one that holds the status on a tie first. `approved`: the tuple of
	the certificate being approved (first: on a tie it holds the status); `standing`: the dicts of the others
	(`_standing_list`). Nothing is refused here: a result with no mapping has status None."""
	others = [
		(s.get("doctype"), s.get("name"), s.get("result"), RESULT_TO_LOT_STATUS.get(s.get("result")))
		for s in standing
	]
	return [*([approved] if approved else []), *others]


def _release_link(record, this, holder, stands, approved=False):
	"""Review of TASKS-427, finding 10 (the letter's A.9.1: "filled when a customer certificate releases the lot
	... and cleared at its withdrawal"): what becomes of the lot's field "COA AMB" (`coa_amb`) on the record a
	certificate `this` = (type, name) is approved for (`approved`) or withdrawn from. -> {"coa_amb": value} when
	the field is to be written in the same save, {} when it stays as it is.

	The field names a customer certificate (COA AMB) only while that certificate RELEASES the record: it stands
	for the record with the result Pass, and the record's own certificates say Passed (the worst result wins,
	decision 338: one Fail or Hold beside it and the record is not released). `holder`: (type, name, status) of
	the record's OWN certificate that holds its status after this write, None when it has none (Pending, or it
	follows a record above). `stands`: the certificates standing for the record after this write
	(`_stands_after`), as the caller was told.
	  * Not released (the holder says Failed or Hold, or there is none): empty. So an approval that does not
	    release fills nothing, and a field that names a certificate which no longer releases the record is
	    emptied in the same write.
	  * Released, and the holder is a customer certificate: that one.
	  * Released, and the holder is an internal certificate: the customer certificate the field names stays
	    (unless it is the one withdrawn); an empty field takes the first customer certificate standing with
	    the result Pass, if there is one.
	"Released" is what the CERTIFICATES say: a record on a hand hold keeps the status Hold, and its field is
	judged as if the hold were not there, as the hold itself leaves the field alone when it is set and lifted.

	A value this module cannot have written is left alone: the field is editable by hand and not guarded, and
	lots made before this task may carry an older value. That is a value that names neither `this`, nor a
	customer certificate standing for the record, nor the customer certificate the record's status came from
	until now (`released_by`). Only the approval of a customer certificate that releases the record replaces it
	(with itself)."""
	current = record.get(RELEASE_LINK) or None
	customers = [s for s in stands if s[0] == RELEASE_LINK_TYPE and s[1]]
	known = {s[1] for s in customers}
	if this[0] == RELEASE_LINK_TYPE:
		known.add(this[1])
	if record.get("released_by_doctype") == RELEASE_LINK_TYPE:
		known.add(record.get("released_by"))
	if not (holder and holder[2] == PASSED):
		wanted = None if current in known else current
	elif holder[0] == RELEASE_LINK_TYPE:
		takes_over = approved and tuple(holder[:2]) == tuple(this)
		wanted = holder[1] if (not current or current in known or takes_over) else current
	else:
		withdrawn = this[1] if this[0] == RELEASE_LINK_TYPE and not approved else None
		passing = [s[1] for s in customers if s[3] == PASSED]
		wanted = (None if current == withdrawn else current) or (passing[0] if passing else None)
	return {} if wanted == current else {RELEASE_LINK: wanted}


def _own_holder(table, record):
	"""-> (type, name, status) of the certificate a record's status comes from as it is stored, when that is a
	certificate of its OWN (underneath a hand hold too), else None."""
	source = record.get("status_source")
	if source == HOLD_ACTION:
		parent = record.get(PARENT_FIELD)
		source = _source_under_hold(record, table.get(parent) if parent else None)
	certificate = _certificate_of(record)
	if source != OWN_CERTIFICATE or not certificate:
		return None
	return (certificate[0], certificate[1], record.get("certificate_status"))


def _link_left_standing(certificate_doctype, standing):
	"""-> the certificate of this type a link field names once its own is withdrawn, or None."""
	same = [s for s in standing if s.get("doctype") == certificate_doctype and s.get("name")]
	if not same:
		return None
	# a result with no mapping is refused, with its own message, where the status is decided
	mapped = [
		(s.get("doctype"), s.get("name"), s.get("result"), RESULT_TO_LOT_STATUS[s.get("result")])
		for s in standing
		if s.get("result") in RESULT_TO_LOT_STATUS
	]
	holder = _worst(mapped)
	if holder and holder[0] == certificate_doctype and holder[1]:
		return holder[1]
	return same[0].get("name")


def _name_own_rows(doc):
	"""A new record gets its history row from `born`, before it has a name, with the row's reference left empty.
	Frappe names the document before `before_validate`, so the first line of the guard, which runs there, writes
	the name in the row: the same insert, no second save."""
	name = getattr(doc, "name", None)
	if not name:
		return
	for row in doc.get(HISTORY_TABLE) or []:
		if row.get("processing_action") != HISTORY_ACTION or row.get("batch_reference"):
			continue
		if isinstance(row, dict):
			row["batch_reference"] = name
		else:
			row.set("batch_reference", name)


def _certificate_of(record):
	"""-> (doctype, name) of the certificate the record's status comes from, or None."""
	if record.get("released_by"):
		return (record.get("released_by_doctype") or "", record.get("released_by"))
	return None


def _is_writer_save(doc):
	flags = getattr(doc, "flags", None)
	get = getattr(flags, "get", None)
	return bool(get) and get(WRITER_FLAG) is _WRITER


def _birth_of(doc):
	"""-> the pass `born` left on a new record (`_Birth`), or None."""
	flags = getattr(doc, "flags", None)
	get = getattr(flags, "get", None)
	found = get(BIRTH_FLAG) if get else None
	return found if type(found) is _Birth else None


def is_release_save(doc):
	"""True while `doc` is being saved by this module's writer for a certificate's approval or withdrawal (TASKS-387
	item 4). The lot controller asks this, instead of reading a flag itself (contract point 3): under it the
	per-record mail does not run (nor did the Lote AMB sync, switched off since TASKS-427). Compared by identity, like the guard's pass: nothing that
	arrives as data can be it."""
	flags = getattr(doc, "flags", None)
	get = getattr(flags, "get", None)
	return _is_writer_save(doc) and bool(get) and get(RELEASE_FLAG) is _RELEASE


def _label(fieldname):
	return {
		"quality_status": _("Quality Status"),
		"status_source": _("Status Source"),
		"released_by_doctype": _("Deciding Certificate (type)"),
		"released_by": _("Deciding Certificate"),
		"certificate_status": _("Certificate Status"),
	}[fieldname]


# ----------------------------------------------------------------------------------------------------------------
# the refusal
# ----------------------------------------------------------------------------------------------------------------
def refuse_hand_change(doc, method=None):
	"""doc_events hook on Batch AMB (`before_validate` and `on_update`): refuse, for EVERY role (System Manager and
	Administrator included), a save that changes `quality_status`, `status_source`, `released_by_doctype`,
	`released_by` or `certificate_status`, unless the save is made by this module. A new record may only be
	inserted with the status empty or "Pending" and the other four empty, unless this module inserts it.

	TASKS-426 item E (decision 453): a record under a parent (a Sub-lot, a Container) passes through `born` at
	its insert by any path, before this guard runs. `born` discards whatever status arrived with the record and
	sets what the rules give (Pending, or what a container inherits), and leaves a pass that holds those values
	(`_Birth`). With that pass an insert is judged against THOSE values, at both lines: a value that something
	sets during the insert, after the rules ran, is refused. So a child cannot be born with a status of its own:
	one that arrives with the record is discarded, one set during the insert is refused. A Lot (no parent, not a
	copy) does not pass through `born`: a status that arrives with it is refused, as before.

	Two lines, the same check:
	  * `before_validate` runs before the controller and the other hooks, and Frappe does not skip it under
	    `doc.flags.ignore_validate`. It stops a changed value that ARRIVES with the document (form, REST,
	    `frappe.client.set_value`, Data Import, another app's `doc.save()`).
	  * `on_update` runs after the write, inside the same transaction, also under `ignore_validate`. It stops a
	    value changed DURING the save, after the first line ran (a `validate` / `before_save` hook or Server
	    Script that assigns the field). The refusal makes the request fail, which rolls the write back; code that
	    catches the error and commits anyway keeps the row.

	The pass is `doc.flags[WRITER_FLAG] is _WRITER`, an object of this module compared by identity, set only for
	the length of the writer's own save. A caller cannot send it: flags are not part of a document's data and a
	value that travelled as JSON is never that object. What is NOT covered, named so that a green test is not
	over-read:
	  * a direct column write (`frappe.db.set_value`, `doc.db_set`, `frappe.db.sql`, the query builder) runs no
	    document event at all. This module makes one itself, for containers (`LotTable.write_columns`): the
	    guard neither sees it nor could stop the same write made by other code;
	  * Python code on the server that imports this module and sets the flag itself, or that calls
	    `set_lot_quality_status` directly: the writer is not whitelisted, but any server-side code can call it;
	  * a save with no previous row to compare against is judged as an insert (only empty / "Pending" pass).

	The parent pointer: a save that changes `parent_batch_amb` of a record whose stored `status_source` is
	"Inherited", or whose stored `released_by` names a certificate (its own, an inherited one, or one stored
	under a hand hold), is refused the same way: the record's status belongs to the tree it sits in, and what
	is below it inherits through it. A Pending record with no certificate moves freely, and so does a record
	on a hand hold that no certificate speaks for, unless a hand hold is on the chain above its stored parent or
	above its new parent (decision 329, `_refuse_move_under_hold`). Not covered: a direct column write of the
	parent, as above; `certificate_withdrawn` therefore also looks for its records by `released_by*`. A merge:
	`refuse_merge_under_hold`.
	"""
	if method != "on_update":
		# TASKS-427 item A.9.2: before the record is written, by any path and also in the writer's own saves
		_empty_as_stored(doc)
	if _is_writer_save(doc):
		_name_own_rows(doc)
		return
	before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
	# an insert that came through the rules of a new record (`born`): judged against what they gave it
	birth = None if before else _birth_of(doc)
	if birth:
		_name_own_rows(doc)
		if method == "on_update":
			doc.flags.pop(BIRTH_FLAG, None)
	expected = birth.values if birth else before
	changed = []
	for fieldname in GUARDED_FIELDS:
		old = _norm(fieldname, expected.get(fieldname) if expected else None)
		new = _norm(fieldname, doc.get(fieldname))
		if old != new:
			changed.append((fieldname, old, new))
	if not changed:
		_refuse_parent_change(doc, before)
		return
	what = ", ".join(
		_("{0}: {1} to {2}").format(_label(fieldname), old or _("empty"), new or _("empty"))
		for fieldname, old, new in changed
	)
	if before:
		message = _(
			"The quality status of a lot record is set by its certificate and cannot be changed by hand, by any role ({0}: {1}). Approve or reject the certificate instead."
		).format(doc.name or _("new"), what)
	elif birth:
		message = _(
			"The quality status of a new lot record is given by the rules of its level at its insert, and nothing else may set it during the insert ({0}: {1})."
		).format(doc.name or _("new"), what)
	else:
		message = _(
			"A new lot record starts with the quality status Pending and no certificate ({0}: {1}). Its status is set by its certificate."
		).format(doc.name or _("new"), what)
	frappe.throw(message, frappe.ValidationError, title=_("Quality status"))


def _refuse_parent_change(doc, before):
	if not before:
		return  # an insert: the new record is placed, not moved
	old, new = before.get(PARENT_FIELD) or "", doc.get(PARENT_FIELD) or ""
	if old == new:
		return
	if before.get("status_source") != INHERITED and not before.get("released_by"):
		_refuse_move_under_hold(doc, old, new)
		return
	frappe.throw(
		_(
			"Lot record {0} cannot be moved (parent: {1} to {2}): its quality status comes from certificate {3} {4} (status source: {5}), and the records below it follow it. The certificate must be rejected first, so that the record is Pending with no certificate; then move it, and approve the certificate again where that applies."
		).format(
			doc.name or _("new"),
			old or _("none"),
			new or _("none"),
			before.get("released_by_doctype") or "",
			before.get("released_by") or _("unknown"),
			before.get("status_source") or _("none"),
		),
		frappe.ValidationError,
		title=_("Quality status"),
	)


def _hold_on_chain(start, skip=()):
	"""Walk up `parent_batch_amb` from `start` (included), reading each stored record -> the name of the first one
	whose `status_source` is "Hold action", or None. Loop guard: a record met twice ends the walk, and so does a
	record in `skip` (the record being moved: its own row is the one being changed) or one that does not exist;
	neither refuses."""
	seen, name = set(skip), start
	while name and name not in seen:
		seen.add(name)
		record = frappe.db.get_value(DOCTYPE, name, ["name", PARENT_FIELD, "status_source"], as_dict=True)
		if not record:
			return None
		if record.get("status_source") == HOLD_ACTION:
			return record.get("name") or name
		name = record.get(PARENT_FIELD)
	return None


def _refuse_move_under_hold(doc, old, new):
	"""Decision 329: a change of `parent_batch_amb` is refused when the chain above the stored parent `old` (the
	parent included) or above the new parent `new` (included) holds a record on a hand hold: the move would take
	the record, and what is below it, out from under the hold, or put it under one. The record itself is not
	judged (narrowest reading): a hold on the record being moved moves with it. Every role; the guard's two
	lines call it."""
	for parent, way in ((old, "off"), (new, "under")):
		held = _hold_on_chain(parent, skip=(doc.name,) if doc.name else ())
		if not held:
			continue
		if way == "off":
			what = _("it would leave the hold on lot record {0} (its parent {1} or above)").format(held, old)
		else:
			what = _("it would come under the hold on lot record {0} (its new parent {1} or above)").format(
				held, new
			)
		frappe.throw(
			_(
				"Lot record {0} cannot be moved (parent: {1} to {2}): {3}. A record on a hand hold, and what is below it, stays where it is until the hold is lifted."
			).format(doc.name or _("new"), old or _("none"), new or _("none"), what),
			frappe.ValidationError,
			title=_("Quality status"),
		)


def refuse_merge_under_hold(doc, method=None, old=None, new=None, merge=False):
	"""doc_events hook on Batch AMB, `before_rename` (decision 329). What Frappe 16.17.5 does
	(`frappe/model/rename_doc.py` `rename_doc`): it runs `before_rename` on the record (the controller's, then the
	hooks), then rewrites EVERY Link field that names the old name to the new one by a direct column write
	(`update_link_field_values` -> `frappe.db.set_value(..., update_modified=False)`: no event on the records
	changed), the children's `parent_batch_amb` included; on a merge it then deletes the old record.
	  * A plain rename moves nothing: the children follow the renamed record, the hold stays on it. Not refused.
	  * A merge moves the old record's children (and every other Link to it: Batches, certificates) under the
	    target, and deletes the old record with its hold. Refused when the chain from the old record (included)
	    or from the target (included) holds a record on a hand hold, for every role.
	Not covered: `rename_doc(..., validate=False)` from server code, which skips `before_rename`."""
	if not merge:
		return
	for start in (old or doc.name, new):
		held = _hold_on_chain(start)
		if held:
			frappe.throw(
				_(
					"Lot record {0} cannot be merged into {1}: lot record {2} is on a hand hold, and a merge would move the records linked to {0} out from under that hold, or under it. Lift the hold first."
				).format(old or doc.name, new, held),
				frappe.ValidationError,
				title=_("Quality status"),
			)


# every link from a lot record to a certificate: the three an approval may write (`coa_amb` since TASKS-427 item
# A.9.1; until then it was named here apart, as "the older `coa_amb`")
COPY_CLEARED_LINKS = LINK_FIELDS
# Decision 353 (TASKS-398): the child tables of a lot record that hold what THIS lot did or holds (record tables).
# A copy starts with none of their rows; the setup table (`batch_parameters`: what to measure, with its limits) is
# kept. `processing_history` (346) is emptied with them. `custom_historic_sales_lots` is a site Custom Field (patch
# v15_8_0): emptied here when present; its "no copy" is set by patch v15_10_0 (decision 355), not the DocType JSON.
# TASKS-398 review, finding 1: on a site where `output_products` / `batch_output_products` ALSO exist as site Custom
# Fields (no copy off), Frappe's meta keeps the Custom Field over the DocType JSON, so the form's Duplicate copies
# them there despite the JSON's "no copy"; decision 355 (TASKS-399): patch v15_10_0 sets "no copy" on those Custom
# Fields. The server copy empties them on every site.
COPY_EMPTIED_RECORD_TABLES = (
	"output_products",
	"batch_output_products",
	"container_barrels",
	"quality_test_results",
	"custom_historic_sales_lots",
)
COPY_KEPT_SETUP_TABLES = ("batch_parameters",)
# Decision 356 (TASKS-399): the header figures a copy starts empty or zero: each comes from the source's record
# tables or from what the source lot did, and is recomputed or re-entered on the copy. Fieldname -> start value.
COPY_CLEARED_HEADER_FIGURES = {
	"total_gross_weight": 0,  # Float: sum of the barrels' gross weight (calculate_container_weights)
	"total_tara_weight": 0,  # Float: sum of the barrels' tare weight
	"total_net_weight": 0,  # Float: sum of the barrels' net weight
	"barrel_count": 0,  # Int: barrels with a serial number
	"total_container_qty": 0,  # Float: sum of the barrels' net weight (calculate_totals)
	"total_containers": 0,  # Int: number of barrel rows (calculate_totals)
	"custom_serial_numbers": None,  # Long Text: the barrel serials, written by the serial-tracking sync
	"processed_quantity": 0,  # Float: what the lot processed
	"produced_qty": 0,  # Float: what the lot produced
	"custom_produced_qty": 0,  # Float: what the lot produced (also a site Custom Field: patch v15_10_0)
	"yield_percentage": 0,  # Float: processed_quantity / planned_qty (calculate_yield_percentage)
	"total_batch_cost": None,  # Data: BOM cost x produced_qty + labour + overhead (calculate_costs)
	"cost_per_unit": None,  # Data: total_batch_cost / produced_qty (calculate_costs)
}
# Decision 357 (TASKS-400): what the source lot did, as times and dates, starts empty; its two statuses start as a
# new lot record's do. `batch_status` is "Draft", what `create_child_batch` sets for a new child and the form's
# own script for any new record; set here explicitly (TASKS-400 review, finding 2) because the DocType JSON gives
# the field no options or default, so the insert's default (`Document._set_defaults`: a Select's first option)
# would be "Draft" only on a site whose Custom Field adds the options, as the sandbox's does. `processing_status`
# has no default and no options anywhere, so it starts empty, as on a new lot. On the form's Duplicate the form's
# own script (`set_default_values`, on load of any new record) also sets `production_start_date` to today, as for
# any new form (review finding 1). Fieldname -> start value.
COPY_CLEARED_PROCESS_FIELDS = {
	"custom_last_api_sync": None,  # Datetime: written with the barrel serials by the serial-tracking sync
	"actual_start": None,  # Datetime: set when processing starts
	"actual_completion": None,  # Datetime: set when processing completes
	"production_start_date": None,  # Date: entered (also a site Custom Field on the sandbox)
	"production_end_date": None,  # Date: entered (also a site Custom Field on the sandbox)
	"processing_status": None,  # Select: as a new lot record (no default, no options)
	"batch_status": "Draft",  # Select: as a new lot record (create_child_batch; the form's script)
}


def reset_for_copy(doc):
	"""A copy of a lot record is a new record: it starts Pending, with no certificate and, decision 345 (TASKS-392,
	extends 343), with no certificate link (`coa_reference`, `coa_amb2`, `coa_amb`), as a new child does.
	Decision 346 (TASKS-397): and with none of the source's history rows (`processing_history` empty); the parent
	pointer is kept. `frappe.copy_doc` copies child tables whatever "no copy" says (its `ignore_no_copy` defaults
	to True), so the rows are emptied here, not left to the DocType flag. Decision 353 (TASKS-398): so are the record
	tables (`COPY_EMPTIED_RECORD_TABLES`); the setup table (`COPY_KEPT_SETUP_TABLES`) is kept. Decision 356
	(TASKS-399): the header figures of `COPY_CLEARED_HEADER_FIGURES` start empty or zero. Decision 357 (TASKS-400):
	the fields of `COPY_CLEARED_PROCESS_FIELDS` start empty, the statuses then as a new lot record's."""
	doc.quality_status = PENDING
	for fieldname in GUARDED_FIELDS[1:]:
		doc.set(fieldname, None)
	for fieldname in COPY_CLEARED_LINKS:
		doc.set(fieldname, None)
	doc.set(HISTORY_TABLE, [])
	# TASKS-426 item E: nor the source's title, which names the SOURCE (its number, its place among its siblings).
	# Empty, the controller composes the copy's own at the insert (`auto_set_title`).
	doc.set("title", None)
	# decision 353 (TASKS-398): no record table is copied; the setup table is kept as copied
	for fieldname in COPY_EMPTIED_RECORD_TABLES:
		doc.set(fieldname, [])
	# decision 356 (TASKS-399): nor the header figures that come from them or from what the source lot did
	for fieldname, value in COPY_CLEARED_HEADER_FIGURES.items():
		doc.set(fieldname, value)
	# decision 357 (TASKS-400): nor its times, dates and statuses
	for fieldname, value in COPY_CLEARED_PROCESS_FIELDS.items():
		doc.set(fieldname, value)


def insert_copy(copy, source):
	"""`duplicate_batch`'s insert (decision 346, TASKS-397). `copy` is the new document made by `frappe.copy_doc`
	of lot record `source` (its name), not yet inserted. It is reset (`reset_for_copy`: Pending, no certificate,
	no certificate link, no history row of the source) and inserted by `insert_child` under the record its parent
	pointer names, which it keeps: the same function as a child created under that record, and ONE history row
	that says "copied from <source>" in every case. Decision 461 (TASKS-427, review finding 1): the copy is
	ALWAYS Pending; a copied Container does not inherit as a new one does (`born`, `copied_from`).

	The parent is read as stored (`LotTable.get`), not from the copy. A copy with no parent (a lot) is born Pending
	with the one row "copied from <source>". (A parent pointer to a record that no longer exists is refused by the
	framework's link check before this runs.)

	TASKS-397 review, finding 1: the one row needs a plant and an item, as every history row does. A source that
	lacks them is refused here, naming the source and what it lacks, before anything is written: a copy of it
	could not carry its "copied from" row."""
	missing = missing_for_history_row(copy)
	if missing:
		frappe.throw(
			_(
				"Lot record {0} cannot be duplicated: it has no {1}, and the copy's one history row (\"copied from "
				'{0}") needs it. Fill it on lot record {0} and duplicate it again.'
			).format(source, _(" and no ").join(missing)),
			title=_("Duplicate Batch"),
		)
	reset_for_copy(copy)
	parent_name = copy.get(PARENT_FIELD)
	parent = (LotTable().get(parent_name) if parent_name else None) or {}
	return insert_child(copy, parent, copied_from=source)


# ----------------------------------------------------------------------------------------------------------------
# the data-access seam: everything this module reads from or writes to the lot table goes through these methods
# ----------------------------------------------------------------------------------------------------------------
class LotTable:
	"""The lot table as this module needs it. Tests replace it with an in-memory table."""

	# the record of the certificate being approved or withdrawn, set by `_approve` / `_withdraw`: a refusal on
	# another record written with it says so (the user is looking at the certificate, not at that record)
	acting_on = None
	# (certificate type, certificate) while `_approve` / `_withdraw` write: each save is then a release save
	# (`is_release_save`). Read only as "is set" (`save`): the install reset and the Quality Hold controller set it
	# to a tuple that names them, not a certificate.
	release = None
	# {record name: name of the history row its FIRST save of this table wrote}, in the order saved: where a
	# summary that was not sent is recorded (`_note_on_release_row`, decision 328). An attribute, not a method:
	# amb_w_tds's cross-app test checks that its table answers every public method of this one.
	written_rows = None

	def released_by(self, certificate_doctype, certificate):
		"""-> every record whose status is said by this certificate, wherever it sits in the tree."""
		if not (certificate_doctype and certificate):
			return []
		return frappe.get_all(
			DOCTYPE,
			filters={"released_by_doctype": certificate_doctype, "released_by": certificate},
			fields=list(RECORD_FIELDS),
			order_by="name asc",
			limit_page_length=0,
		)

	def get(self, name):
		"""-> {RECORD_FIELDS} of one record, or None."""
		if not name:
			return None
		return frappe.db.get_value(DOCTYPE, name, list(RECORD_FIELDS), as_dict=True)

	def children(self, names):
		"""-> the records whose parent is one of `names`: one query for a whole level of the tree."""
		names = list(names)
		if not names:
			return []
		return frappe.get_all(
			DOCTYPE,
			filters={"parent_batch_amb": ["in", names]},
			fields=list(RECORD_FIELDS),
			order_by="name asc",
			limit_page_length=0,
		)

	def write_columns(self, names, values):
		"""Write `values` (GUARDED_FIELDS only) on many CONTAINERS with one UPDATE, past the document.

		Said plainly: this is a direct column write. It runs no document event, so the guard does not see it
		(nor would it stop anyone else's), no validation of the container runs, no history row is appended on
		the container and its other hooks do not fire; `modified` / `modified_by` are set. It is used for
		containers only, by the approval / withdrawal of the certificate above them, because a lot can have
		hundreds of containers and a full save of each would run the whole lot controller per container inside
		the approval, and any unrelated validation failure of one container would stop the release of the lot.
		The install reset (TASKS-390 item 7) uses it too, for a record that cannot carry a history row: that
		record is then named in the patch's output and in an Info Comment on it.
		The record of each container's release is the history row of the lot or sub-lot it was written with
		(`_containers_note`: every container by name, with its status before and after, the certificate, who and
		when), and on the container itself `released_by*` and `status_source`."""
		names = list(names)
		if not names:
			return
		unknown = set(values) - set(GUARDED_FIELDS)
		if unknown:
			frappe.throw(
				_("Only the quality status fields are written this way (not {0}).").format(sorted(unknown))
			)
		frappe.db.set_value(DOCTYPE, {"name": ["in", names]}, _as_stored(values))

	def save(self, name, values, reason=None, note=None, always=False):
		"""Write `values` (some of GUARDED_FIELDS and, on the record a certificate is approved for or withdrawn
		from, its LINK_FIELDS) on one record through a full document save, with ONE history
		row appended before the save so that this save writes it. -> True when something changed and was saved,
		False when the record already had these values (no save, no row). `always`: save the row even when the
		record's own values do not change (it then speaks for the containers written with it). No try/except:
		what stops the save stops the caller."""
		unknown = set(values) - set(GUARDED_FIELDS) - set(LINK_FIELDS)
		if unknown:
			frappe.throw(
				_(
					"Only the quality status fields and the certificate link are written this way (not {0})."
				).format(sorted(unknown))
			)
		doc = frappe.get_doc(DOCTYPE, name)
		before = {fieldname: doc.get(fieldname) for fieldname in (*GUARDED_FIELDS, *values)}
		after = _save_decision(before, values, always)
		if after is None:
			return False
		for fieldname, value in values.items():
			doc.set(fieldname, value)
		row = doc.append(HISTORY_TABLE, _history_row(doc, before, after, reason, note, self.acting_on))
		doc.flags[WRITER_FLAG] = _WRITER
		if self.release:
			doc.flags[RELEASE_FLAG] = _RELEASE
		try:
			# the authority for this write is the certificate's approval, checked where the certificate is
			# approved: the approver need not hold write permission on the lot record
			doc.save(ignore_permissions=True)
		finally:
			doc.flags.pop(WRITER_FLAG, None)
			doc.flags.pop(RELEASE_FLAG, None)
		# Frappe names the appended child row when the save inserts it
		row_name = row.get("name") if isinstance(row, dict) else getattr(row, "name", None)
		if row_name:
			if self.written_rows is None:
				self.written_rows = {}
			self.written_rows.setdefault(name, row_name)
		return True

	def _add_to_row(self, row_name, text):
		"""Append `text` to the `comments` of one stored history row, by a direct column write on the child table
		(`Batch Processing History`): no document event runs, the lot record itself is not saved again, and no
		guarded field is touched. Private: see `written_rows`."""
		_append_to_row(row_name, text)


def _save_decision(before, values, always):
	"""Whether a save of `values` on a record that holds `before` is made, decided apart from the write (TASKS-425):
	-> the record's fields after it, or None when nothing is saved (the record already has these values and
	`always` is not asked). `LotTable.save` writes by it, `PreviewTable.save` only counts by it."""
	after = _after(before, values)
	if after is None:
		return dict(before) if always else None
	return after


class PreviewTable:
	"""A lot table that writes nothing (TASKS-425, contract of items D and E): it reads through the real table
	(`LotTable`, or a test's) and keeps every `save` and `write_columns` to itself, so that the code of an approval
	or a withdrawal (`_approve`, `_withdraw`: the plan, the walk down, the records found elsewhere) runs unchanged
	and each later read sees what the earlier steps would have written. `preview_approval` / `preview_withdrawal`
	run them against it.

	What it does not do, because the real `save` does it with the document: load the record, build its history row
	(so a record that lacks a plant or an item, which the real save refuses, is not refused here), run the lot
	controller, send anything. It takes no lock and makes the reads of the real call and no other: a record that
	is "saved" was read before, and is taken from what was read."""

	acting_on = None
	release = None
	written_rows = None

	def __init__(self, table):
		self._table = table
		self._kept = {}  # {record name: the values the real call would have written on it}
		self._stored = {}  # {record name: the record as last read from the table}

	def _seen(self, record):
		if not record:
			return None
		self._stored[record["name"]] = record
		return dict(record, **self._kept.get(record["name"], {}))

	def as_it_would_be(self, name):
		"""-> the record after the writes kept so far, without a new read when it was read before."""
		if name in self._stored:
			return dict(self._stored[name], **self._kept.get(name, {}))
		return self.get(name)

	def get(self, name):
		return self._seen(self._table.get(name))

	def children(self, names):
		# the parent pointer is never written here: the children are the stored ones
		return [self._seen(record) for record in self._table.children(names)]

	def released_by(self, certificate_doctype, certificate):
		found = {r["name"]: self._seen(r) for r in self._table.released_by(certificate_doctype, certificate)}
		for name in self._kept:
			if name not in found:
				found[name] = self.as_it_would_be(name)
		return [
			record
			for _name, record in sorted(found.items())
			if (record.get("released_by_doctype"), record.get("released_by"))
			== (certificate_doctype, certificate)
		]

	def write_columns(self, names, values):
		for name in names:
			self._kept.setdefault(name, {}).update(values)

	def save(self, name, values, reason=None, note=None, always=False):
		record = self.as_it_would_be(name)
		before = {fieldname: record.get(fieldname) for fieldname in (*GUARDED_FIELDS, *values)}
		if _save_decision(before, values, always) is None:
			return False
		self._kept.setdefault(name, {}).update(values)
		return True


def missing_for_history_row(doc):
	"""-> the labels of what a lot record lacks to carry a history row (its plant; its current item or its item to
	manufacture), [] when it can carry one. The rule of `_history_row`; the install reset (item 7) asks it too."""
	plant = doc.get("current_plant2")
	item_code = doc.get("current_item_code") or doc.get("item_to_manufacture")
	return [
		label
		for label, value in (
			(_("Current Plant"), plant),
			(_("Current Item Code / Item to Manufacture"), item_code),
		)
		if not value
	]


def _history_row(doc, before, after, reason, note, acting_on=None):
	"""The Batch Processing History row of one change: who, when, from, to, which certificate, why.

	The child table requires date, plant, item_code, quality_status and processing_action. Plant and item come
	from the lot record; nothing is invented: a record with no plant, or with neither a current item nor an item
	to manufacture, cannot carry the row, so the change is refused with a message that says which field to fill.
	From / to / certificate go in `comments`: `previous_value` and `new_value` are declared with length 1 and
	`coa_reference` is a link to COA AMB only.

	`acting_on`: the record of the certificate being approved or withdrawn. When the record that cannot carry
	the row is another one (a sub-lot written with it), the message names both: the user is looking at the
	certificate of `acting_on` and has never opened this record. The rule itself is the same."""
	plant = doc.get("current_plant2")
	item_code = doc.get("current_item_code") or doc.get("item_to_manufacture")
	missing = missing_for_history_row(doc)
	if missing and acting_on and doc.name and acting_on != doc.name:
		frappe.throw(
			_(
				"This action on the certificate of lot record {2} also writes lot record {0} (it follows {2}, or it still carries this certificate), and {0} cannot be written: it has no {1}, and the history row of the change needs it. Open lot record {0}, fill it there, and repeat the action on the certificate. Nothing was changed."
			).format(doc.name, " / ".join(missing), acting_on),
			frappe.ValidationError,
			title=_("Quality status"),
		)
	if missing:
		frappe.throw(
			_(
				"The quality status of lot record {0} cannot be changed: the record has no {1}, and the history row of the change needs it. Fill it on the lot record and repeat the action."
			).format(doc.name or _("new"), " / ".join(missing)),
			frappe.ValidationError,
			title=_("Quality status"),
		)
	return {
		"date": frappe.utils.nowdate(),
		"plant": plant,
		"item_code": item_code,
		"batch_reference": doc.name,
		"quality_status": _norm("quality_status", after["quality_status"]),
		"processing_action": HISTORY_ACTION,
		"changed_by": frappe.session.user,
		"comments": _history_text(before, after, reason, note),
		"system_generated": 1,
	}


def _history_text(before, after, reason, note):
	def certificate(values):
		if not values.get("released_by"):
			return "none"
		said = values.get("certificate_status")
		return "{} {}{}".format(
			values.get("released_by_doctype") or "",
			values.get("released_by"),
			f" (says {said})" if said else "",
		).strip()

	parts = [
		"Quality status: from {} to {}".format(
			_norm("quality_status", before["quality_status"]),
			_norm("quality_status", after["quality_status"]),
		),
		"source: from {} to {}".format(
			before.get("status_source") or "none", after.get("status_source") or "none"
		),
		f"certificate: from {certificate(before)} to {certificate(after)}",
	]
	for fieldname in LINK_FIELDS:
		if fieldname in after and (before.get(fieldname) or "") != (after.get(fieldname) or ""):
			parts.append(
				"certificate link {}: from {} to {}".format(
					fieldname, before.get(fieldname) or "none", after.get(fieldname) or "none"
				)
			)
	held = after.get("status_source") == HOLD_ACTION and before.get("status_source") == HOLD_ACTION
	if held:
		parts.append("hand hold in force: the status stays Hold, the certificate's verdict is stored")
	if reason:
		parts.append(f"reason: {reason}")
	if note:
		parts.append(note)
	parts.append(f"by {frappe.session.user} at {frappe.utils.now()}")
	return _ROW_PART_SEPARATOR.join(parts)


# ----------------------------------------------------------------------------------------------------------------
# the rules, pure: what a record becomes
# ----------------------------------------------------------------------------------------------------------------
def _resolve(record, status, certificate_doctype=None, certificate=None, source=None):
	"""-> the new values of GUARDED_FIELDS for `record`, given what is asked. Refuses what the vocabulary does
	not allow. The hand hold rule lives here, so no caller can go round it: a record on hand hold keeps status
	"Hold" and source "Hold action"; only what its certificate says is updated."""
	if source is None:
		source = OWN_CERTIFICATE if certificate else ""
	if status not in LOT_STATUSES:
		frappe.throw(_("{0} is not a lot quality status ({1}).").format(status, ", ".join(LOT_STATUSES)))
	if source not in STATUS_SOURCES:
		frappe.throw(_("{0} is not a status source.").format(source))

	if source == HOLD_ACTION:
		# a hand hold keeps what the certificate says; it is lifted by lift_hand_hold
		if status != HOLD or certificate or certificate_doctype:
			frappe.throw(_("A hand hold sets the status Hold and names no certificate."))
		return {"quality_status": HOLD, "status_source": HOLD_ACTION}

	if source in (OWN_CERTIFICATE, INHERITED):
		if not (certificate and certificate_doctype):
			frappe.throw(_("A status that comes from a certificate must name the certificate and its type."))
		view = {
			"released_by_doctype": certificate_doctype,
			"released_by": certificate,
			"certificate_status": status,
		}
	else:
		# no source: no certificate says anything about this record
		if status != PENDING or certificate or certificate_doctype:
			frappe.throw(
				_("Without a certificate a lot record can only be Pending (asked: {0}).").format(status)
			)
		view = {"released_by_doctype": None, "released_by": None, "certificate_status": None}

	if record.get("status_source") == HOLD_ACTION:
		return dict(view, quality_status=HOLD, status_source=HOLD_ACTION)
	return dict(view, quality_status=status, status_source=source)


def _source_under_hold(record, parent):
	"""What the source of a record on hand hold is underneath the hold: the hold overwrote `status_source`, so it
	is read from the certificate: none -> "", the same certificate as the parent record -> "Inherited" (a
	certificate is the own certificate of one record only), else "Own certificate"."""
	mine = _certificate_of(record)
	if not mine:
		return ""
	if parent and _certificate_of(parent) == mine:
		return INHERITED
	return OWN_CERTIFICATE


def _refuse_without_hold_key(key, lot, what):
	"""The seam (decision 397): a hand hold is placed or lifted by the Quality Hold controller only."""
	if key is not _HOLD_KEY:
		frappe.throw(
			_(
				"A hand hold on lot record {0} is {1} only through a Quality Hold document (submit it to place the hold, its Lift action to lift it). Nothing was changed."
			).format(lot or _("empty"), what),
			frappe.ValidationError,
			title=_("Quality status"),
		)


def _hold_row_reason(what, reason, hold):
	"""The reason part of the ONE history row of a place or a lift: "hand hold placed: <reason> (Quality Hold <name>)"."""
	text = f"hand hold {what}: {reason}"
	return f"{text} ({QUALITY_HOLD} {hold})" if hold else text


def _set(
	table,
	lot,
	status,
	certificate=None,
	reason=None,
	certificate_doctype=None,
	source=None,
	note=None,
	hold=None,
	key=None,
):
	"""`hold`, `key`: for source "Hold action" only (the hold action, decision 397): the Quality Hold's name, named
	in the row, and `_HOLD_KEY`. Placing a hold always writes ONE row, also on a record already on a hand hold that
	no Quality Hold placed (none can exist on a site where nothing could place one): the new Quality Hold takes it
	over, the status stays as it is."""
	if source == HOLD_ACTION:
		_refuse_without_hold_key(key, lot, _("placed"))
	record = table.get(lot)
	if not record:
		frappe.throw(_("Lot record {0} does not exist: its quality status cannot be set.").format(lot))
	if source == HOLD_ACTION and not reason:
		frappe.throw(_("A hand hold is placed with a reason."))
	values = _resolve(record, status, certificate_doctype, certificate, source)
	if source == HOLD_ACTION:
		return table.save(
			record["name"], values, reason=_hold_row_reason("placed", reason, hold), note=note, always=True
		)
	return table.save(record["name"], values, reason=reason, note=note)


# ----------------------------------------------------------------------------------------------------------------
# the contract: what amb_w_tds calls
# ----------------------------------------------------------------------------------------------------------------
def set_lot_quality_status(
	lot, status, certificate=None, reason=None, certificate_doctype=None, source=None, hold=None, key=None
):
	"""THE ONLY WRITER of Batch AMB.quality_status (and of status_source, released_by*, certificate_status).

	Sets the flag the lot's guard recognises, appends ONE history row (who, when, from, to, which certificate,
	reason) BEFORE the lot's save so that save writes it, and saves. No try/except around the write: if the lot
	cannot be written the caller's action fails and the user sees why.

	`source`: "Own certificate" (the default when a certificate is named), "Inherited", "Hold action" (status
	"Hold", no certificate: places a hand hold and keeps what the certificate says) or "" (the default without a
	certificate: status "Pending" only, the record is no longer released by anything). A record on hand hold
	keeps "Hold": only what its certificate says is updated (decision 315).
	"Hold action" is refused unless `key` is `_HOLD_KEY` (the Quality Hold controller, decision 397); `hold` names
	the Quality Hold in the row.
	-> True when the record changed, False when it already had these values (then nothing is saved)."""
	return _set(LotTable(), lot, status, certificate, reason, certificate_doctype, source, hold=hold, key=key)


def certificate_approved(certificate_doctype, certificate, lot, result, others=None):
	"""The certificate reached "Approved". Map `result` (Pass/Fail/Partial) and write the lot `lot` (a Batch AMB
	name, level 1 or 2) as source "Own certificate", with the certificate in the lot's link field of its type
	(`coa_reference` / `coa_amb2`), then write down the hierarchy (B4): every record below it becomes "Inherited"
	from this certificate (no link written), except a record with a certificate of its own and what is below
	that. Raises (frappe.throw) if result has no mapping or a record cannot be written; everything is written
	in the caller's transaction, nothing is committed here. When any record was written, ONE summary is queued
	(`send_release_summary`). -> the number of records written.

	`others` (decision 338, worst result wins): None, or a list of dicts {"doctype", "name", "result"} of the OTHER
	certificates that still stand for the same record `lot` (amb_w_tds's definition of "standing"). The record
	takes the worst mapped status (Failed over Hold over Passed) of this certificate and `others`; when one of
	`others` is strictly worse, IT holds the status: `released_by*` name it, the records below inherit from it, and
	the history row says that it holds the status. On a tie this certificate holds it. The link field still
	names this certificate (it is the one approved for the record). None or [] is the behaviour before TASKS-390.

	The lot's field "COA AMB" (`coa_amb`; review of TASKS-427, finding 10) is another matter: it names the
	customer certificate that RELEASES the record, so it is filled only when every certificate standing for the
	record says Passed, and emptied when the one it names no longer releases the record (`_release_link`)."""
	journal, table = [], LotTable()
	written = _approve(table, certificate_doctype, certificate, lot, result, journal, others=others)
	send_release_summary(certificate_doctype, certificate, lot, journal, result=result, table=table)
	return written


def certificate_withdrawn(certificate_doctype, certificate, lot, standing=None, reason=None):
	"""The certificate left "Approved" by Reject (to Draft) or a shared COA AMB was cancelled.

	`standing` = None, or a dict {"doctype":…, "name":…, "result":…} of ANOTHER approved certificate of the same
	record that still stands: the lot then takes that one's mapped status instead of Pending. It may also be a
	list of such dicts (decision 338): the lot then takes the worst mapped status of them (Failed over Hold over
	Passed; on a tie the first in the list), from the certificate that has it. Resets only the
	records this certificate wrote (B4): the lot when its `released_by` is this certificate, and the records
	below it whose `released_by` is this certificate. Without a standing certificate a sub-lot takes the status
	of its nearest certified ancestor (as "Inherited"), or Pending when there is none.

	Every other record that still names this certificate in `released_by*`, wherever it sits in the tree (it was
	moved, or the walk down does not reach it), is reset too: each takes its own nearest certified ancestor's
	status, or Pending. The lot's link field (`coa_reference` / `coa_amb2`), when it still points at this
	certificate, is set to the standing certificate if that is of the same type, else emptied; this also when
	the lot's status comes from another certificate. The lot's field "COA AMB" (`coa_amb`) then names the
	customer certificate that still releases the record, or nothing (`_release_link`). When any record was
	written, ONE summary is queued (`send_release_summary`).

	`reason` (TASKS-425 item D, decisions 442 and 446): why the release is taken away, as the user gave it to the
	certificates app, which refuses a withdrawal without one. When given it is written into EVERY history row this
	withdrawal adds, as a part of its own, "withdrawal reason: <reason>" (`_withdrawal_reason`): the row of the
	lot, of each sub-lot below it, of each record reset elsewhere in the tree and the row that only takes back the
	certificate link. A container written by a column write has no row of its own: the row of the record above it,
	which names it, carries the reason once. None or empty: the rows are exactly as before; nothing is refused
	here.
	-> the number of records written."""
	journal, table = [], LotTable()
	written = _withdraw(table, certificate_doctype, certificate, lot, standing, journal, reason=reason)
	send_release_summary(certificate_doctype, certificate, lot, journal, withdrawn=True, table=table)
	return written


def preview_approval(certificate_doctype, certificate, lot, result, others=None):
	"""What `certificate_approved` with the same arguments would do, WITHOUT doing it (TASKS-425 item E, decision
	447): nothing is saved, no history row, no mail, no lock. Not whitelisted: the certificates app calls it. ->
	{"lot": `lot`,
	 "becomes": the status lot record `lot` would have after ("Passed" / "Failed" / "Hold" / "Pending"),
	 "outcome": the sentence part `lot_outcome` would give for it,
	 "records": [{"record", "level", "from", "to", "source_to"}], one per record the real call would count as
	            written, in the order written (the certificate's lot record first when it is written)}
	Computed by the same code as the real call (`_approve`, against a `PreviewTable`), so a hand hold, a record
	with a certificate of its own and the worst result of `others` (decision 338) come out as they would be
	written, and what the real call refuses (a result with no mapping, a lot record that does not exist, a
	container) is refused here with the same message. `lot` empty: no lot record changes (`_preview`)."""
	return _preview(
		lot,
		lambda table, journal: _approve(
			table, certificate_doctype, certificate, lot, result, journal, others=others
		),
	)


def preview_withdrawal(certificate_doctype, certificate, lot, standing=None):
	"""What `certificate_withdrawn` with the same arguments would do, WITHOUT doing it (TASKS-425 item D, decision
	442): as `preview_approval`, by `_withdraw`. "records" also holds the records reset elsewhere in the tree
	(`_reset_elsewhere`), and a record of which only the certificate link is written ("from" == "to")."""
	return _preview(
		lot,
		lambda table, journal: _withdraw(table, certificate_doctype, certificate, lot, standing, journal),
	)


def _preview(lot, run):
	"""`run(table, journal)` is the real `_approve` / `_withdraw`; it gets a `PreviewTable` and a journal, and what
	the real call would write is read back from the two: the journal's lines (the lines of the release summary)
	and the lot record as the table then sees it."""
	if not lot:
		return {
			"lot": None,
			"becomes": None,
			"outcome": _("no lot record changes: the certificate names no lot record"),
			"records": [],
		}
	journal, table = [], PreviewTable(LotTable())
	run(table, journal)
	return {
		"lot": lot,
		"becomes": _norm("quality_status", (table.as_it_would_be(lot) or {}).get("quality_status")),
		"outcome": lot_outcome(lot, journal),
		"records": [
			{
				"record": line["name"],
				"level": line["level"],
				"from": line["from"],
				"to": line["to"],
				"source_to": line["source"],
			}
			for line in journal
		],
	}


def lift_hand_hold(lot, reason, hold=None, key=None):
	"""Lift a hand hold: the record takes what its certificate says (`certificate_status`; Pending when no
	certificate says anything; never a release without a certificate, decision 400). Not whitelisted; refused
	unless `key` is `_HOLD_KEY` (the Quality Hold controller's `lift`, decision 397)."""
	return _lift(LotTable(), lot, reason, hold=hold, key=key)


def _may_read(doctype, name):
	"""-> whether the session user may read THAT document (role, user permissions, share). Never throws for a
	refusal and shows no message (`throw` is not asked)."""
	return bool(frappe.has_permission(doctype, "read", name))


def _is_a_name(lot):
	"""A record's name is text. A whitelisted read can be sent anything (a list, a dict): that is "not held", not an
	error (TASKS-419 review, finding 5)."""
	return isinstance(lot, str) and bool(lot)


@frappe.whitelist()
def held_record(lot):
	"""-> the name of the record on a hand hold on the chain from lot record `lot` (itself included) up
	`parent_batch_amb`, when the session user may read THAT record; else None (decisions 398, 417). Read only; the
	walk has a loop guard (`_hold_on_chain`). Never throws, also for a user who may not read `lot`.

	Kept for older callers. None here is NOT "not held": a record the user may not read is not named. The full
	answer is `hold_line`, whose "is_held" says whether the lot is held whatever the user may read."""
	held = _hold_on_chain(lot) if _is_a_name(lot) else None
	return held if held and _may_read(DOCTYPE, held) else None


@frappe.whitelist()
def hold_line(lot):
	"""What the Batch AMB form shows of a hand hold, in ONE call (its only read of a hold; decision 417) ->
	{"is_held": whether a record on the chain from `lot` up (itself included) is on a hand hold,
	 "held": that record's name, only when the session user may read THAT record, else None,
	 "hold": the name of the Quality Hold in force for that record, only when the user may read THAT hold, else None}.
	Nothing throws: a user who may not read `lot` still learns that it is held, and no name. Read only."""
	held = _hold_on_chain(lot) if _is_a_name(lot) else None
	if not held:
		return {"is_held": False, "held": None, "hold": None}
	from amb_w_spc.sfc_manufacturing.doctype.quality_hold.quality_hold import in_force_for

	hold = in_force_for(held)
	return {
		"is_held": True,
		"held": held if _may_read(DOCTYPE, held) else None,
		"hold": hold if hold and _may_read(QUALITY_HOLD, hold) else None,
	}


# ----------------------------------------------------------------------------------------------------------------
# the same, against any table
# ----------------------------------------------------------------------------------------------------------------
def _mapped(result):
	status = RESULT_TO_LOT_STATUS.get(result)
	if not status:
		frappe.throw(
			_(
				"A certificate with the result {0} does not release or reject a lot: only {1} set a quality status."
			).format(result or _("empty"), ", ".join(RESULT_TO_LOT_STATUS)),
			frappe.ValidationError,
			title=_("Quality status"),
		)
	return status


def _target(table, certificate_doctype, certificate, lot):
	if not (certificate_doctype and certificate):
		frappe.throw(_("The certificate and its type must be named to set a lot's quality status."))
	record = table.get(lot)
	if not record:
		frappe.throw(
			_("Certificate {0} names the lot record {1}, which does not exist.").format(
				certificate, lot or _("empty")
			)
		)
	return record


def _values(record, view, source):
	"""What `record` becomes under `view` = (certificate type, certificate, status), or under no certificate."""
	if view is None:
		return _resolve(record, PENDING, source="")
	certificate_doctype, certificate, status = view
	return _resolve(record, status, certificate_doctype, certificate, source)


def _has_no_certificate_of_its_own(child, parent):
	"""An approval above is written to `child` unless the child has a certificate of its own. `parent` is the
	record above it as it was before the write (it tells the source of a child on hand hold)."""
	source = child.get("status_source")
	if source == HOLD_ACTION:
		source = _source_under_hold(child, parent)
	return source != OWN_CERTIFICATE


def _plan(table, top, top_values, view, follows):
	"""Read the tree below `top` (one query per level, nothing written) and decide what is written.

	-> [{"record", "values", "containers": [(record, values)]}], `top` first: the records saved with a history
	row (levels 1 and 2), each with the containers (level 3) that are written with it by a column write.
	`follows(child, parent as read)` says whether a record below takes the new values; a record that does not
	is left alone with everything below it. A record of another level is not written and not walked through."""
	plan = [{"record": top, "values": top_values, "containers": []}]
	speaks_for = {top["name"]: plan[0]}  # record -> the saved record whose history row covers it
	as_read = {top["name"]: top}
	frontier = [top["name"]]
	while frontier:
		children = table.children(frontier)
		frontier = []
		for child in children:
			if child["name"] in as_read:
				continue  # a loop in the parent pointers: every record is decided once
			parent = as_read.get(child.get("parent_batch_amb"))
			level = _level(child)
			if (
				not parent
				or level not in (*CERTIFICATE_LEVELS, CONTAINER_LEVEL)
				or not follows(child, parent)
			):
				continue
			as_read[child["name"]] = child
			values = _values(child, view, INHERITED)
			if level == CONTAINER_LEVEL:
				entry = speaks_for[parent["name"]]
				if _after(child, values) is not None:
					entry["containers"].append((child, values))
			else:
				entry = {"record": child, "values": values, "containers": []}
				plan.append(entry)
			speaks_for[child["name"]] = entry
			frontier.append(child["name"])
	return plan


def _containers_note(containers):
	"""The part of a history row that records the containers written with it: each by name, from what to what."""
	if not containers:
		return None
	groups = {}
	for record, values in containers:
		held = values.get("status_source") == HOLD_ACTION
		key = (_norm("quality_status", record.get("quality_status")), values.get("quality_status"), held)
		groups.setdefault(key, []).append(record["name"])
	parts = [
		"{} from {} to {}{}: {}".format(
			len(names), old, new, " (on hand hold: the verdict is stored)" if held else "", ", ".join(names)
		)
		for (old, new, held), names in groups.items()
	]
	return "containers written with this row, without a row of their own: " + "; ".join(parts)


def _journal(journal, record, values, how):
	"""One line of the release summary: a record counted as written, its status from -> to and its source."""
	if journal is None:
		return
	journal.append(
		{
			"name": record["name"],
			"level": _level(record),
			"from": _norm("quality_status", record.get("quality_status")),
			"to": _norm("quality_status", values.get("quality_status", record.get("quality_status"))),
			"source": values.get("status_source", record.get("status_source")) or "",
			"how": how,
		}
	)


def _write_down(table, top, top_values, view, follows, reason, journal=None, note=None, refuse=None):
	"""Write `top` and what follows it. Top first, then each sub-lot, each save followed by the column write of
	its containers. Nothing is caught: the first record that cannot be written stops the caller, whose
	transaction holds every write made so far. -> the number of records written; `journal` gets one line per
	record counted. `note`: a part written into every history row of this write-down, before the row's list of
	containers (a withdrawal's reason, `_withdrawal_reason`). `refuse(plan)`: asked once, after the tree was read
	and BEFORE the first write (TASKS-427 item A.5: an approval asks for the barrels of the Containers it
	releases)."""
	written = 0
	plan = _plan(table, top, top_values, view, follows)
	if refuse:
		refuse(plan)
	for entry in plan:
		record, containers = entry["record"], entry["containers"]
		saved = table.save(
			record["name"],
			entry["values"],
			reason=reason if record is top else "follows {}: {}".format(top["name"], reason),
			note=" | ".join(part for part in (note, _containers_note(containers)) if part) or None,
			always=bool(containers),
		)
		if saved:
			written += 1
			_journal(journal, record, entry["values"], "saved")
		groups = {}
		for container, values in containers:
			key = tuple((fieldname, values.get(fieldname)) for fieldname in GUARDED_FIELDS)
			groups.setdefault(key, []).append(container)
		for key, records in groups.items():
			table.write_columns([c["name"] for c in records], dict(key))
			written += len(records)
			for container in records:
				_journal(journal, container, dict(key), "column write")
	return written


def _nearest_certified_ancestor(table, record, excluding=None):
	"""Walk up `parent_batch_amb` to the nearest record whose source is "Own certificate" (underneath a hand
	hold, if it is held) -> that record, or None. `excluding`: a (type, certificate) that does not count (the
	one being withdrawn)."""
	chain, seen, parent = [], {record["name"]}, record.get("parent_batch_amb")
	while parent and parent not in seen:
		seen.add(parent)
		above = table.get(parent)
		if not above:
			break
		chain.append(above)
		parent = above.get("parent_batch_amb")
	for position, above in enumerate(chain):
		source = above.get("status_source")
		if source == HOLD_ACTION:
			source = _source_under_hold(above, chain[position + 1] if position + 1 < len(chain) else None)
		if (
			source == OWN_CERTIFICATE
			and _certificate_of(above)
			and _certificate_of(above) != excluding
			and above.get("certificate_status")
		):
			return above
	return None


# decision 338: the worse verdict wins when more than one certificate stands for a record
SEVERITY = {"Passed": 1, "Hold": 2, "Failed": 3}


def _standing_list(standing):
	"""`standing` as a list: None or [] -> [], one dict -> [it], a list -> itself."""
	if not standing:
		return []
	if isinstance(standing, dict):
		return [standing]
	return list(standing)


def _checked(entry, this, what):
	"""One standing certificate -> (doctype, name, result, mapped status), or refused: it must not be `this`, its
	result must have a mapping and it must be named with its type."""
	if (entry.get("doctype"), entry.get("name")) == this:
		frappe.throw(what)
	status = _mapped(entry.get("result"))
	if not (entry.get("doctype") and entry.get("name")):
		frappe.throw(_("The certificate that still stands must be named with its type."))
	return (entry.get("doctype"), entry.get("name"), entry.get("result"), status)


def _worst(candidates):
	"""-> the candidate (doctype, name, result, status) with the worst status; the first of equals."""
	worst = None
	for candidate in candidates:
		if worst is None or SEVERITY[candidate[3]] > SEVERITY[worst[3]]:
			worst = candidate
	return worst


def _approve(table, certificate_doctype, certificate, lot, result, journal=None, others=None):
	status = _mapped(result)
	this = (certificate_doctype, certificate)
	beside = [
		_checked(entry, this, _("The certificate being approved cannot also be one that stands beside it."))
		for entry in _standing_list(others)
	]
	# not locked: two approvals in the same tree at once each plan from this read (the concurrent-approval race)
	record = _target(table, certificate_doctype, certificate, lot)
	table.acting_on = record["name"]
	table.release = (certificate_doctype, certificate)
	if _level(record) not in CERTIFICATE_LEVELS:
		frappe.throw(
			_(
				"Lot record {0} is a level {1} record (a container). A certificate is approved for a lot or a sub-lot; containers follow their sub-lot."
			).format(record["name"], _level(record)),
			frappe.ValidationError,
			title=_("Quality status"),
		)
	holder = _worst([(certificate_doctype, certificate, result, status), *beside])
	view = (holder[0], holder[1], holder[3])
	reason = f"certificate {certificate_doctype} {certificate} approved with result {result}"
	if holder[:2] != this:
		reason += (
			"; {} {} (result {}) still stands for this record and holds the status {}: the worst result wins"
		).format(*holder)
	return _write_down(
		table,
		record,
		dict(
			_values(record, view, OWN_CERTIFICATE),
			**_link_at_approval(certificate_doctype, certificate),
			**_release_link(
				record,
				this,
				view,
				_stands_after(_standing_list(others), (certificate_doctype, certificate, result, status)),
				approved=True,
			),
		),
		view,
		_has_no_certificate_of_its_own,
		reason,
		journal,
		# TASKS-427 item A.5 (decision 462): no Container is released without its barrels
		refuse=_refuse_release_without_barrels,
	)


def _without(table, record, this, certificate_doctype, certificate):
	"""What a record that loses the certificate `this` falls back on: its nearest certified ancestor's status,
	as "Inherited", or Pending. -> (view, source, reason)"""
	above = _nearest_certified_ancestor(table, record, excluding=this)
	if not above:
		return None, "", f"certificate {certificate_doctype} {certificate} withdrawn"
	view = (above.get("released_by_doctype"), above.get("released_by"), above.get("certificate_status"))
	reason = "certificate {} {} withdrawn; follows {}, which {} {} says is {}".format(
		certificate_doctype, certificate, above["name"], view[0], view[1], view[2]
	)
	return view, INHERITED, reason


def _withdrawal_reason(reason):
	"""-> the part of a history row that says why a release was taken away (decision 446), "withdrawal reason:
	<reason>", or None when no reason is given (None, empty, only spaces). The words are the user's; line breaks
	and runs of spaces become one space, so that the row's parts stay on one line.

	The words are escaped for HTML (`&`, `<`, `>`; quotes stay): the row's `comments` is a Text Editor field, and
	Frappe cleans it as HTML when the lot record is saved (`BaseDocument._sanitize_content` ->
	`frappe.utils.html_utils.sanitize_html`). A reason like "value<limit and other>ok" would be read as a tag
	there, and everything after it in the row would be cut: the list of containers, "by <user> at <time>". Every
	other part of the row is written by this module from record names and fixed words; this is the one part a
	user types."""
	text = " ".join(str(reason).split()) if reason else ""
	return f"withdrawal reason: {html.escape(text, quote=False)}" if text else None


def _withdraw(table, certificate_doctype, certificate, lot, standing=None, journal=None, reason=None):
	"""`reason`: why the release is taken away (`certificate_withdrawn`), written into every row added here."""
	why = _withdrawal_reason(reason)
	record = _target(table, certificate_doctype, certificate, lot)
	table.acting_on = record["name"]
	table.release = (certificate_doctype, certificate)
	this = (certificate_doctype, certificate)

	def wrote(child, parent=None):
		return _certificate_of(child) == this  # only the records this certificate wrote

	standing = _standing_list(standing)
	link = _link_at_withdrawal(record, certificate_doctype, certificate, standing)
	# the lot's "COA AMB" field (review of TASKS-427, finding 10): the customer certificate that still releases
	# the record, else empty
	stands_after = _stands_after([s for s in standing if (s.get("doctype"), s.get("name")) != this])
	if not wrote(record) and this[0] == RELEASE_LINK_TYPE and record.get(RELEASE_LINK) == certificate:
		# the status is another certificate's and stays: only a field that still names this one is judged
		link.update(_release_link(record, this, _own_holder(table, record), stands_after))
	written = 0
	if wrote(record):
		if standing:
			stands = [
				_checked(
					entry, this, _("The certificate that still stands cannot be the one that is withdrawn.")
				)
				for entry in standing
			]
			holder = _worst(stands)
			view = (holder[0], holder[1], holder[3])
			source = OWN_CERTIFICATE
			reason = (
				f"certificate {certificate_doctype} {certificate} withdrawn; "
				f"{holder[0]} {holder[1]} still stands with result {holder[2]}"
			)
			if len(stands) > 1:
				listed = ", ".join(f"{d} {n} {r}" for d, n, r, _s in stands)
				reason += (
					f"; it holds the status {holder[3]}, the worst of the {len(stands)} certificates still "
					f"standing ({listed})"
				)
		else:
			view, source, reason = _without(table, record, this, certificate_doctype, certificate)
		link.update(_release_link(record, this, view if source == OWN_CERTIFICATE else None, stands_after))
		written += _write_down(
			table, record, dict(_values(record, view, source), **link), view, wrote, reason, journal, note=why
		)
	elif link:
		# this certificate did not write the record's status (nothing of that to take back), but the record's
		# link still points at it
		saved = table.save(
			record["name"],
			link,
			reason=f"certificate {certificate_doctype} {certificate} withdrawn; the status comes from another certificate",
			note=why,
		)
		if saved:
			written += 1
			_journal(journal, record, link, "saved (certificate link only)")
	return written + _reset_elsewhere(
		table, record, this, certificate_doctype, certificate, wrote, journal, note=why
	)


def _reset_elsewhere(table, lot, this, certificate_doctype, certificate, wrote, journal=None, note=None):
	"""After the walk down from the certificate's lot: reset every record that STILL names the certificate in
	`released_by*` (a query on those two fields, not on the tree). These are records the walk does not reach: a
	record moved under another parent, a record below one of another level, a record below a sub-lot that got a
	certificate of its own. Each takes its nearest certified ancestor's status, or Pending (never the standing
	certificate: that one is of the certificate's lot, which such a record follows only if it is still below
	it, and then the ancestor rule gives it). Highest level first, so that a moved sub-lot is written with its
	own containers (one row, as in the walk down); a container found alone gets a full save and a row of its
	own, since no saved record speaks for it. `note`: the withdrawal's reason, in every row written here."""
	written = 0
	found = sorted(table.released_by(certificate_doctype, certificate), key=lambda r: (_level(r), r["name"]))
	for stale in found:
		record = table.get(stale["name"])
		if not record or not wrote(record):
			continue  # written meanwhile, with a record found before it
		view, source, reason = _without(table, record, this, certificate_doctype, certificate)
		written += _write_down(
			table,
			record,
			_values(record, view, source),
			view,
			wrote,
			"{} (found by its certificate, outside the walk down from {})".format(reason, lot["name"]),
			journal,
			note=note,
		)
	return written


def _inherits_at_birth(child, parent):
	"""Decisions 342 and 344 (TASKS-391/392, amend 336): -> (doctype, certificate, status) a new child takes as
	"Inherited", or None when it is born Pending. Only a CONTAINER (level 3) created directly under a LOT (level 1,
	also an empty level) or a SUB-LOT (level 2) whose status comes from a certificate (`released_by` and its type
	set) and whose `certificate_status` is a status a certificate gives (Passed / Failed / Hold): the record
	directly above it, as the write-down of an approval writes containers under either. Everything else is born
	Pending as in 336: a sub-lot (level 2) under anything, a container under another container, a child of any
	other level.

	The status is the parent's `certificate_status`, not its `quality_status`: the two are the same unless the
	parent is on a hand hold, and then the container takes what the parent's certificate says, not the hold,
	exactly as the write-down of an approval writes the containers below a held lot or sub-lot (`_plan`; decision 315,
	reading 1 of TASKS-391): the hold is on the one record that is held."""
	if _level(child) != CONTAINER_LEVEL or _level(parent) not in CERTIFICATE_LEVELS:
		return None
	certificate = _certificate_of(parent)
	says = parent.get("certificate_status")
	if not certificate or not certificate[0] or says not in RESULT_TO_LOT_STATUS.values():
		return None
	return (certificate[0], certificate[1], says)


# Site run of TASKS-426 (defect 5): what an EMPTY guarded field of a new record under a parent is stored as. The
# two Selects whose first option is the empty one are stored as the empty string, the two links of the deciding
# certificate as NULL. This is what the ruled writer (`insert_child`, before TASKS-426 and since) always stored for
# the button's child: it set the fields to None before the insert, and the framework's defaults, which run at the
# start of every insert BEFORE `before_insert` (`Document._set_defaults`: a Select with no default takes its first
# option), put the empty string back. A record that did not come through `insert_child` passes through `born`
# in `before_insert`, AFTER the defaults, so None stayed and NULL was stored; a Data Import runs no defaults at
# all. Set here, the stored value no longer depends on the path. Readers treat both alike (`_norm`).
BORN_EMPTY = EMPTY_AS_STORED  # TASKS-427 item A.9.2: the same value at every write, not only at a birth


class SplitOff:
	"""What "Split off cuñetes" (TASKS-428 item F.7, `powder_lots.split_off_cunetes`) tells the birth of the new
	Container it makes: the Container the cuñetes were split off from, their barrel serials and the reason. Only
	that path knows the new record is a split, so only there does `born` get one (`split_from`)."""

	__slots__ = ("reason", "serials", "source")

	def __init__(self, source, serials, reason):
		self.source = source
		self.serials = list(serials)
		self.reason = reason

	def text(self):
		"""The new Container's history row: "split off from {source}: {n} cuñetes ({serials}); reason: ..."."""
		return "split off from {}: {} cuñetes ({}); reason: {}".format(
			self.source, len(self.serials), ", ".join(self.serials), self.reason
		)


def born(child, parent, copied_from=None, split_from=None):
	"""THE rules of a new record under a parent (TASKS-426 item E, decision 453), applied to `child` before it is
	inserted; `parent` is the record it is created under (a document or a row, {} for none). -> True when a
	history row was written. Nothing is read or saved here. Every insert passes through this ONCE: `insert_child`
	calls it (the hierarchy button, "Duplicate Batch"), and for every other insert of a record under a parent
	(the form's own Duplicate, a hand-filled form, an import, the API) the lot controller's `before_insert` hook
	does (`born_at_insert`). Whatever arrived in the quality fields and in the certificate links is cleared first
	(decisions 343 and 345: a new record starts with no certificate link, `COPY_CLEARED_LINKS`).

	It leaves a pass on the document (`_Birth`, with the five values given here): `born_at_insert` then leaves
	the record alone, and the guard judges the insert against those values (`refuse_hand_change`).

	Decisions 342 and 344 (TASKS-391/392, amend 336): a CONTAINER (level 3) created directly under a LOT (level 1)
	or a SUB-LOT (level 2) whose status comes from a certificate takes that record's verdict as "Inherited" from
	the same certificate (`released_by_doctype` / `released_by` / `certificate_status` the same as the parent's),
	with ONE history row "created after approval of <certificate>: inherits from <parent>": containers follow the
	record above them (decision 319), and a container born Pending there could never be certified (certificates
	are made for levels 1 and 2). A parent on a hand hold: the container takes what the parent's certificate says
	(its `certificate_status`), not Hold, as the write-down does (`_inherits_at_birth`). No certificate link is written on the container (the
	write-down writes none on records that inherit either).

	Decision 336 (TASKS-390), for every other child: born Pending with no certificate (empty `status_source`,
	`released_by*`, `certificate_status`). Under a parent that names a certificate it gets one history row
	"created after approval of <certificate>: Pending until certified". That is: a SUB-LOT (level 2) created after
	an approval; a container under a lot or sub-lot whose certificate says no status. How "after" is
	decided: a child inserted here is after the approval of every certificate its parent carries at this moment,
	with no date to compare. A record carries a certificate in `released_by*` only once an approval (or the
	write-down of one, decision 319) has written it there, and the write-down reaches every record below that
	exists at that moment; the child does not exist until this insert. A parent that names no certificate
	(Pending, or a hand hold with no certificate behind it): the child is born Pending with no row.

	A record of level 4 or more is not created by `create_child_batch`, which refuses every level but 2 and 3;
	inserted by another path it is born Pending by the same rule. The write-down does not write such a record
	(`_plan`).

	`copied_from` (decision 346, TASKS-397, from `insert_copy`): the name of the lot record this one is a copy of.
	Decision 461 (TASKS-427, review finding 1): such a copy is ALWAYS born Pending, with `status_source`,
	`certificate_status` and the two `released_by*` fields empty, whatever the record above it carries (released,
	on a hand hold, held by a certificate): the rule of 342 / 344 is not applied to it. It always gets ONE history
	row, which says "copied from <source>":
	  * no certificate on the parent: "copied from <source>" and nothing else;
	  * a certificate on the parent, and the copy is a Container directly under a Lot or Sub-lot whose certificate
	    gives a status (where a NEW Container would inherit): "created after approval of <certificate>: a copy is
	    born Pending and does not inherit; it takes a status at the next approval on a record above it", then
	    "created under <parent>, whose status comes from <certificate> | copied from <source>";
	  * a certificate on the parent, any other copy (a Sub-lot, a Container under a Container): "created after
	    approval of <certificate>: Pending until certified", then the same two parts.
	A copy may be of any level, a lot (level 1, usually with no parent) included. The form's own Duplicate is NOT
	such a copy: it arrives as an ordinary insert with no `copied_from` and follows the rule of any new child.

	`split_from` (TASKS-428 item F.7, decisions 530 and 532 revised; a `SplitOff`, from `powder_lots`): the new
	Container holds cuñetes split off from Container `split_from.source`. The rule of 461 applies: it is ALWAYS
	born Pending with no certificate, and never inherits, whatever the record above it carries. It always gets
	ONE history row, its own: "split off from {source}: {n} cuñetes ({serials}); reason: ..."; under a parent that
	names a certificate the row adds "created under <parent>, whose status comes from <certificate>: a split-off
	Container is born Pending and does not inherit; it takes a status at the next approval on a record above it".

	Site run of TASKS-426 (defect 3; the letter's E.1 and E.6): the record is born with NO history row other than
	the one its birth writes here. Rows that ARRIVE with it are dropped first, whatever they are: the rows of the
	record it was copied from (a copy made on the server, or a form whose "no copy" on the table is switched off
	on the site, carries them, and their `batch_reference` names the SOURCE), rows typed into a new form, rows of
	an import file or an API call. The history of a record that does not exist yet is nobody's to bring. The two
	ruled paths did this already, each for itself (`create_child_batch` emptied the table of its blank child,
	`reset_for_copy` empties the copy's for "Duplicate Batch", decision 346); now every path does, here. The other
	tables that may arrive with a record are not touched here.

	Site run of TASKS-426 (defect 5): an empty `status_source` and an empty `certificate_status` are set to the
	empty string, on every path (`BORN_EMPTY`)."""
	child.set(HISTORY_TABLE, [])
	for fieldname in GUARDED_FIELDS:
		child.set(fieldname, BORN_EMPTY.get(fieldname))
	child.set("quality_status", PENDING)
	for fieldname in COPY_CLEARED_LINKS:
		child.set(fieldname, None)
	values = dict.fromkeys(GUARDED_FIELDS)
	values["quality_status"] = PENDING
	certificate = _certificate_of(parent)
	if not certificate and not copied_from and not split_from:
		child.flags[BIRTH_FLAG] = _Birth(values)
		return False  # Pending, no certificate, no row
	named = f"{certificate[0]} {certificate[1]}".strip() if certificate else ""
	# TASKS-427 review, finding 1 (decision 461): a copy made by "Duplicate Batch" never inherits; nor (TASKS-428
	# item F.7) a Container split off from another
	would_inherit = _inherits_at_birth(child, parent) if certificate else None
	inherits = None if (copied_from or split_from) else would_inherit
	if split_from:
		reason = split_from.text()
		note = None
		if certificate:
			note = (
				"created under {}, whose status comes from {}: a split-off Container is born Pending and does not "
				"inherit; it takes a status at the next approval on a record above it".format(
					parent.get("name"), named
				)
			)
	elif not certificate:
		reason = f"copied from {copied_from}"
		note = None
	elif inherits:
		values = {
			"quality_status": inherits[2],
			"status_source": INHERITED,
			"released_by_doctype": inherits[0],
			"released_by": inherits[1],
			"certificate_status": inherits[2],
		}
		reason = "created after approval of {}: inherits from {}".format(named, parent.get("name"))
		note = None
		if parent.get("status_source") == HOLD_ACTION:
			note = (
				"{} is on a hand hold: the container takes what {} says ({}), not the hold, as the write-down "
				"of an approval does".format(parent.get("name"), named, inherits[2])
			)
		for fieldname, value in values.items():
			child.set(fieldname, value)
	else:
		reason = f"created after approval of {named}: Pending until certified"
		if would_inherit:
			# a copied Container directly under a record with a verdict: no certificate is made for a Container,
			# so "until certified" would promise what cannot come; it gets a status at the next approval above it
			reason = (
				f"created after approval of {named}: a copy is born Pending and does not inherit; it takes a "
				"status at the next approval on a record above it"
			)
		note = "created under {}, whose status comes from {}".format(parent.get("name"), named)
	if certificate and copied_from:
		note = " | ".join(part for part in (note, f"copied from {copied_from}") if part)
	# the row is the module's: the guard's first line names it (`_name_own_rows`), once the record has its name.
	# So its reference is left EMPTY here, whatever the document is called at this moment (review of TASKS-426,
	# finding 11): a record made by `frappe.new_doc` or `frappe.copy_doc` has no name yet, but one that arrives
	# through the API or an import may carry a name the series then replaces, and the guard names only a row whose
	# reference is empty. By every path the row ends with the record's stored name.
	row = _history_row(child, dict.fromkeys(GUARDED_FIELDS), values, reason, note)
	row["batch_reference"] = None
	child.append(HISTORY_TABLE, row)
	child.flags[BIRTH_FLAG] = _Birth(values)
	return True


def born_before(doc):
	"""True when `born` already ran for this new record (it came through `insert_child`)."""
	return bool(_birth_of(doc))


def born_at_insert(doc):
	"""The lot controller's `before_insert` hook calls this for every new record under a parent (TASKS-426 item
	E): a record that did not come through `insert_child` gets the same rules here (`born`), with its parent read
	as stored. -> True when the rules were applied here, False when `born` had already run for it."""
	if _birth_of(doc):
		return False
	parent_name = doc.get(PARENT_FIELD)
	parent = (LotTable().get(parent_name) if parent_name else None) or {}
	born(doc, parent)
	return True


def insert_child(child, parent, copied_from=None, split_from=None):
	"""`create_child_batch`'s insert, and `insert_copy`'s: the rules of a new record (`born`), then the insert.
	`child` is the new document, not yet inserted; `parent` the document it is created under.

	`copied_from` (decision 346, from `insert_copy`): only this path knows that the record is a copy, so only
	here does the one row say "copied from <source>". `split_from` (TASKS-428 item F.7): the same for a Container
	made by "Split off cuñetes" (`SplitOff`).

	The insert is an insert like any other (review of TASKS-426, finding 13): the guard judges it, at both of its
	lines, against what `born` gave the record, whether or not the birth wrote a history row. Until then a birth
	that wrote a row was inserted under the writer's pass, so the guard judged nothing of that insert: a status
	set during it by a hook or a Server Script went through by the button and was refused by every other path.
	The writer's pass was the only way to insert a container that is not Pending before the birth pass existed
	(TASKS-384 to 397); no ruling asks for it. No pass is left on the document after the insert."""
	born(child, parent, copied_from, split_from)
	# TASKS-433 item C.2 (decision 488): nothing marks this insert. A Container made here (the hierarchy button,
	# "Duplicate Batch") has no barrel rows yet, and it is told so like every other saved Container
	# (`warn_container_without_barrels`): the message goes out with the answer of the button's own call.
	try:
		return child.insert()
	finally:
		child.flags.pop(BIRTH_FLAG, None)


def _lift(table, lot, reason, hold=None, key=None):
	_refuse_without_hold_key(key, lot, _("lifted"))
	record = table.get(lot)
	if not record:
		frappe.throw(_("Lot record {0} does not exist.").format(lot))
	if record.get("status_source") != HOLD_ACTION:
		frappe.throw(_("Lot record {0} is not on a hand hold.").format(record["name"]))
	if not reason:
		frappe.throw(_("A hand hold is lifted with a reason."))
	source = _source_under_hold(record, table.get(record.get("parent_batch_amb")))
	status = (record.get("certificate_status") or PENDING) if source else PENDING
	return table.save(
		record["name"],
		{"quality_status": status, "status_source": source},
		reason=_hold_row_reason("lifted", reason, hold),
	)


# ----------------------------------------------------------------------------------------------------------------
# TASKS-427 item A.5 (decision 462): a Container needs its barrels when it moves, is labelled or is released
# ----------------------------------------------------------------------------------------------------------------
# Until this task the lot form said "Container barrels are required for Level 3 batches" at every save of a
# Container with no barrel rows (and the save went on). A Container is now saved like any other record, and the
# sentence is a REFUSAL at the three moments the barrels are needed:
#   * moved: a Stock Entry that is submitted with a row whose lot (the row's Batch, or the Batches of its Serial and
#     Batch Bundle, by `Batch.custom_batch_amb`) is such a Container (`refuse_move_without_barrels`, hooked on
#     Stock Entry `before_submit` in hooks.py), or is a Sub-lot with such a Container directly under it
#     (TASKS-433 item C.3, decision 490);
#   * labelled: the lot app's step of the label print (`api.label_cells.get_print_format_for_batch`);
#   * released: the approval of a certificate that would write such a Container as Passed (`_approve`).
# Another app that moves, prints or releases a Container by a path of its own calls
# `refuse_container_without_barrels(<lot record>, "moved" | "labelled" | "released")`.
# TASKS-433 item C.2 (decision 488): a save of a Container with no barrel rows still goes on, and is now followed
# by one message that stops nothing (`warn_container_without_barrels`, the last `on_update` hook).
BARRELS_TABLE = "container_barrels"
BARRELS_DOCTYPE = "Container Barrels"  # the child DocType of BARRELS_TABLE
BARRELS_MOVED, BARRELS_LABELLED, BARRELS_RELEASED = "moved", "labelled", "released"


def _barrels_action(action):
	return {
		BARRELS_MOVED: _("moved in stock"),
		BARRELS_LABELLED: _("printed on a label"),
		BARRELS_RELEASED: _("released by a certificate"),
	}[action]


def containers_without_barrels(names):
	"""-> the names among `names` that are Containers (lot records of level 3) with NO barrel row, sorted. One
	read; a name that is no lot record, or a record of another level, is never in the answer."""
	names = sorted({name for name in names or () if name and isinstance(name, str)})
	if not names:
		return []
	rows = frappe.db.sql(
		"""SELECT lot.name FROM `tabBatch AMB` lot
		   WHERE lot.name IN %(names)s
		     AND lot.custom_batch_level = %(level)s
		     AND NOT EXISTS (
		       SELECT 1 FROM `tabContainer Barrels` barrel
		       WHERE barrel.parent = lot.name
		         AND barrel.parenttype = %(doctype)s
		         AND barrel.parentfield = %(table)s)
		   ORDER BY lot.name""",
		{"names": tuple(names), "level": CONTAINER_LEVEL, "doctype": DOCTYPE, "table": BARRELS_TABLE},
	)
	return [row[0] for row in rows or []]


def containers_without_barrels_under(names):
	"""-> the Containers (level 3) with NO barrel row that stand directly under one of the SUB-LOTS (level 2)
	among `names`, sorted, each once (TASKS-433 item C.3, decision 490). One read, by the parent column (indexed
	since TASKS-427). A name that is a Lot (level 1), a Container or no lot record brings nothing: the Containers
	under a Lot, also those directly under one, are not read here."""
	names = sorted({name for name in names or () if name and isinstance(name, str)})
	if not names:
		return []
	rows = frappe.db.sql(
		"""SELECT lot.name FROM `tabBatch AMB` lot
		   WHERE lot.parent_batch_amb IN %(names)s
		     AND lot.custom_batch_level = %(level)s
		     AND EXISTS (
		       SELECT 1 FROM `tabBatch AMB` above
		       WHERE above.name = lot.parent_batch_amb
		         AND above.custom_batch_level = %(above)s)
		     AND NOT EXISTS (
		       SELECT 1 FROM `tabContainer Barrels` barrel
		       WHERE barrel.parent = lot.name
		         AND barrel.parenttype = %(doctype)s
		         AND barrel.parentfield = %(table)s)
		   ORDER BY lot.name""",
		{
			"names": tuple(names),
			"level": CONTAINER_LEVEL,
			"above": SUB_LOT_LEVEL,
			"doctype": DOCTYPE,
			"table": BARRELS_TABLE,
		},
	)
	return sorted({row[0] for row in rows or []})


def refuse_containers_without_barrels(lots, action):
	"""Refuse `action` (BARRELS_MOVED, BARRELS_LABELLED or BARRELS_RELEASED) when one of the lot records `lots`
	is a Container with no barrel rows; the refusal names every such Container. Nothing is written here."""
	_barrels_action(action)  # an action that is none of the three is the caller's defect: before any read
	_refuse_barrels_missing(containers_without_barrels(lots), action)


def _refuse_barrels_missing(missing, action):
	"""THE refusal for the Containers `missing` (names, each named once, in order); nothing for none."""
	what = _barrels_action(action)
	missing = sorted(set(missing or ()))
	if not missing:
		return
	frappe.throw(
		_(
			"Container barrels are required for Level 3 batches. No barrel rows: {0}. A Container cannot be {1} without its barrels: add them on each record named, then repeat the action. Nothing was changed."
		).format(", ".join(missing), what),
		frappe.ValidationError,
		title=_("Container barrels"),
	)


def refuse_container_without_barrels(lot, action):
	"""The call for ONE lot record, for this app and for any other that moves, prints or releases a Container:
	refused when `lot` is a Container with no barrel rows; nothing happens for any other record, or for none."""
	refuse_containers_without_barrels([lot], action)


def warn_container_without_barrels(doc, method=None):
	"""doc_events hook on Batch AMB, `on_update`, the LAST one (TASKS-433 item C.2, decision 488): a Container
	(level 3) that has just been saved with NO barrel rows gets one message that stops nothing. The record is
	written by then; the message says what will be refused later (`refuse_containers_without_barrels`).

	`frappe.msgprint` with an orange indicator and no exception: the message goes into the request's message
	log, so a save through the API returns it (`_server_messages`; `messages` with API v2), and the desk shows
	it after the save from the same answer (`frappe.request.cleanup`). The lot form's script therefore shows
	nothing of its own: it would be said twice.

	Said at EVERY save and insert of such a Container, as the letter rules ("at a save of a level 3 record
	that has no barrel rows"), whatever made it: the form, the API, an import, other server code, and the
	insert `insert_child` makes for the hierarchy button and for "Duplicate Batch" (review of TASKS-433,
	finding 4: a Container is commonly made by the button, and it never has barrels at that moment). There
	the message goes out in the answer of the button's own call (`create_hierarchy_record`,
	`duplicate_batch`), which the desk shows like the answer of a save.

	Not said (the letter's two exceptions):
	  * for a record of another level;
	  * for a Container with at least one barrel row.
	And ONE exception the letter does not name, a choice of this app: at a save that is this module's own
	write of a status (an approval, a withdrawal, a hold placed or lifted: `LotTable.save`, the writer's
	pass). A user who approves a certificate saved no Container, and would get one message for every
	barrel-less Container the certificate writes.
	A direct column write runs no document event and says nothing."""
	if str(doc.get("custom_batch_level") or "").strip() != CONTAINER_LEVEL:
		return
	if doc.get(BARRELS_TABLE):
		return
	if _is_writer_save(doc):
		return
	frappe.msgprint(
		_(
			"This Container has no barrel serials. They are required before it is moved in stock, printed on a label or released by a certificate."
		),
		title=_("Container barrels"),
		indicator="orange",
	)


def _lots_on_stock_rows(doc):
	"""-> the lot records the rows of a Stock Entry name: each row's Batch and the Batches of its Serial and Batch
	Bundle, source and target rows alike, through the Batch's link to its lot record (`Batch.custom_batch_amb`, a
	Custom Field this app ships). [] on a site without that field."""
	batches = set()
	for row in doc.get("items") or []:
		if row.get("batch_no"):
			batches.add(row.get("batch_no"))
		bundle = row.get("serial_and_batch_bundle")
		if bundle:
			batches.update(
				frappe.get_all(
					"Serial and Batch Entry",
					filters={"parent": bundle, "parenttype": "Serial and Batch Bundle"},
					pluck="batch_no",
				)
				or []
			)
	batches.discard(None)
	batches.discard("")
	if not batches or not frappe.get_meta("Batch").has_field("custom_batch_amb"):
		return []
	lots = frappe.get_all("Batch", filters={"name": ["in", sorted(batches)]}, pluck="custom_batch_amb") or []
	return sorted({lot for lot in lots if lot})


def refuse_move_without_barrels(doc, method=None):
	"""doc_events hook on Stock Entry, `before_submit`: a submit is the movement. Refused when a row, as source or
	as target, names the lot of a Container with no barrel rows. A draft Stock Entry is saved as before.

	TASKS-433 item C.3 (decision 490): "moved" also covers a SUB-LOT's Batch. A row whose lot is a Sub-lot
	(level 2) moves the Containers under it: the submit is refused when any Container directly under that
	Sub-lot has no barrel rows. One refusal names every Container without barrels, each once, whether a row
	named it itself or its Sub-lot (and however many rows did). A Batch linked to a Lot (level 1) is not
	judged: neither its Sub-lots nor any Container under it is read for it."""
	lots = _lots_on_stock_rows(doc)
	if not lots:
		return
	missing = {*containers_without_barrels(lots), *containers_without_barrels_under(lots)}
	_refuse_barrels_missing(missing, BARRELS_MOVED)


def _refuse_release_without_barrels(plan):
	"""`_approve`, before anything is written: the Containers this approval would write as Passed (`_plan`: the
	ones whose values change; a Container on a hand hold stays Hold and is not released) must have barrel rows.
	Not asked of an approval that fails or holds them, nor of a withdrawal: neither releases a Container."""
	released = [
		container["name"]
		for entry in plan
		for container, values in entry["containers"]
		if values.get("quality_status") == RELEASED_STATUS
	]
	if released:
		refuse_containers_without_barrels(released, BARRELS_RELEASED)


# ----------------------------------------------------------------------------------------------------------------
# the release summary (TASKS-387 item 4, decision 325): one message per certificate event that wrote any record
# ----------------------------------------------------------------------------------------------------------------
def release_summary_recipients(certificate_doctype, certificate, lot, certificate_row=None):
	"""-> [e-mail] of the summary, each once: the certificate's `filled_by`, the session user (who approved, or who
	rejected or cancelled), and the owner of the Work Order named by the lot record named in the call
	(`work_order_ref`). Enabled users with an e-mail address only; "Administrator" and "Guest" never. No role is
	read: no role-wide mail. Read errors are not caught (a site without `filled_by` fails here, visibly)."""
	row = certificate_row
	if row is None:
		row = (
			frappe.db.get_value(certificate_doctype, certificate, ["filled_by", "docstatus"], as_dict=True)
			or {}
		)
	return _emails_of((row.get("filled_by"), frappe.session.user, _work_order_owner(lot)))


def _work_order_owner(lot):
	"""-> the owner of the Work Order named by lot record `lot` (`work_order_ref`), or None."""
	work_order = frappe.db.get_value(DOCTYPE, lot, "work_order_ref") if lot else None
	return frappe.db.get_value("Work Order", work_order, "owner") if work_order else None


def _emails_of(candidates):
	"""THE recipient rule of every summary (release, share, hold): -> [e-mail] of `candidates` (user ids, in order),
	each once; enabled users with an address only; "Administrator" and "Guest" never."""
	users = []
	for user in candidates:
		if user and user not in NOT_PEOPLE and user not in users:
			users.append(user)
	emails = []
	for user in users:
		person = frappe.db.get_value("User", user, ["enabled", "email"], as_dict=True)
		if not person or not int(person.get("enabled") or 0):
			continue  # a disabled or deleted user is skipped
		email = person.get("email")
		if email and email not in emails:
			emails.append(email)
	return emails


def release_summary_text(
	certificate_doctype, certificate, lot, journal, result=None, withdrawn=False, cancelled=False
):
	"""-> (subject, HTML body) of the summary: the certificate, its result (for a withdrawal: that it was withdrawn,
	how, and the status the lot record took), who, and every record written with its status from -> to, its source
	and how it was written (a full save with a history row, or a container's column write)."""
	e = html.escape
	if withdrawn:
		how = "cancelled" if cancelled else "rejected back from Approved"
		mine = [j for j in journal if j["name"] == lot]
		if mine:
			taken = "lot record {} now {} (source {})".format(
				e(lot), e(mine[0]["to"]), e(mine[0]["source"] or "none")
			)
		else:
			taken = f"lot record {e(lot)} was not written by this withdrawal"
		said = f" Its result was {e(result)}." if result else ""
		head = f"{e(certificate_doctype)} {e(certificate)} was withdrawn ({how}); {taken}.{said}"
		subject = f"{certificate_doctype} {certificate} withdrawn: {len(journal)} lot record(s) written"
	else:
		head = f"{e(certificate_doctype)} {e(certificate)} was approved with result {e(result or '')}."
		subject = (
			f"{certificate_doctype} {certificate} approved ({result}): {len(journal)} lot record(s) written"
		)
	lines = "".join(
		"<li>{} (level {}): {} &rarr; {}, source {}, {}</li>".format(
			e(j["name"]), e(j["level"]), e(j["from"]), e(j["to"]), e(j["source"] or "none"), e(j["how"])
		)
		for j in journal
	)
	body = (
		f"<p>{head}</p><p>By {e(frappe.session.user or '')}. {len(journal)} lot record(s) written:</p>"
		f"<ul>{lines}</ul>"
	)
	return subject, body


NOT_SENT = "summary not sent"
# what stands between the parts of a history row's text (`_history_text`) and before a part appended to it later
_ROW_PART_SEPARATOR = " | "


def _valid_addresses(emails):
	"""-> the addresses Frappe would accept (`frappe.utils.validate_email_address`, without raising). Checked here,
	before `sendmail`, because Frappe's queue drops a mail with an invalid recipient by writing an Error Log
	("Invalid email address", `QueueBuilder.as_dict`) and queuing nothing; decision 328 wants no Error Log. A User's
	address is validated when the User is saved, so this matters only for an address written past that."""
	return [email for email in emails if frappe.utils.validate_email_address(email)]


def _note_on_release_row(table, lot, journal, text):
	"""Write `text` into the release's own history row (decision 328), in the release's transaction: the row of the
	certificate's lot record `lot` when this release saved it, else the row of the first record this release saved
	(a release that wrote only records elsewhere: a withdrawal that reset moved records). Every release that wrote
	anything saved at least one record with a row (a container is column-written only together with the saved
	record above it), so a row is there. -> the record whose row got the text, or None."""
	rows = getattr(table, "written_rows", None) or {}
	order = [lot] + [j["name"] for j in journal]
	for name in order:
		if name in rows:
			table._add_to_row(rows[name], text)
			return name
	return None


def _append_to_row(row_name, text):
	"""Append `text` to the `comments` of one stored history row (`Batch Processing History`) by a direct column
	write on the child table: no document event runs, the lot record is not saved again, no guarded field is
	touched, `modified` is not changed.

	ONCE (TASKS-427 item A.9.3, decision 471): a row that already carries exactly this part is left as it is, and
	nothing is written. An approval under muted mail writes "summary not sent: mail is muted" on its own row; the
	share that follows writes its note on the lot's LATEST row (decision 334: a share has no row of its own),
	which is that same row, and until this task the row then said it twice. -> True when the row was written."""
	stored = frappe.db.get_value(HISTORY_DOCTYPE, row_name, "comments") or ""
	if text in stored.split(_ROW_PART_SEPARATOR):
		return False
	frappe.db.set_value(
		HISTORY_DOCTYPE,
		row_name,
		"comments",
		f"{stored}{_ROW_PART_SEPARATOR}{text}" if stored else text,
		update_modified=False,
	)
	return True


def _info_comment(lot, text):
	"""An Info Comment on lot record `lot` (what `Document.add_comment("Info", text)` inserts, without loading the
	record). Used where a lot record has no history row to carry `text`."""
	return frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Info",
			"comment_email": frappe.session.user,
			"reference_doctype": DOCTYPE,
			"reference_name": lot,
			"content": text,
		}
	).insert(ignore_permissions=True)


def _note_on_latest_row(lot, text):
	"""Decision 334 (the share writes no row of its own): append `text` to the LATEST history row of lot record `lot`
	(highest `idx` of its `processing_history`), by the same column write as a release's note. A lot record with no
	history row gets an Info Comment instead. -> where it was written, in words for the user."""
	row_name = frappe.db.get_value(
		HISTORY_DOCTYPE,
		{"parent": lot, "parenttype": DOCTYPE, "parentfield": HISTORY_TABLE},
		"name",
		order_by="idx desc",
	)
	if row_name:
		_append_to_row(row_name, text)
		return _("This is written in the history of lot record {0}.").format(lot)
	_info_comment(lot, text)
	return _("Lot record {0} has no history row: this is written in a comment on it.").format(lot)


def send_release_summary(
	certificate_doctype, certificate, lot, journal, result=None, withdrawn=False, table=None
):
	"""ONE message for one approval or withdrawal that wrote any record (`journal` non-empty); nothing otherwise.

	Sent after commit only, and dropped on rollback, because of how Frappe 16.17.5 queues mail:
	`frappe.sendmail` (`frappe/email/__init__.py`) builds an Email Queue document and INSERTS it in the current
	transaction (`QueueBuilder.process(send_now=False)` -> `EmailQueue.new` -> `insert`; Email Queue is InnoDB).
	With the default `delayed=True` and no `now`, nothing else happens: the row is sent later by the scheduler's
	queue flush, which sees it only once the transaction has committed; a rollback removes the row with the
	release (also a rollback to a savepoint). `now=True` would add `q.send` to `frappe.db.after_commit` (reset on
	a full rollback, but not on a savepoint rollback), so it is NOT used. No commit here.

	A release never fails because of mail (decision 328). What is not a sent summary is written into the release's
	own history row ("summary not sent: <reason>", no address; `_note_on_release_row`, a column write of that row's
	`comments` in the same transaction), and what was written is kept, with no Error Log: see `_send_summary`, the one
	function of this module that calls `frappe.sendmail`. No recipient at all (every one disabled, or without an
	address): nothing is sent and nothing is written, as before."""
	if not journal:
		return None
	row = (
		frappe.db.get_value(
			certificate_doctype, certificate, ["filled_by", "docstatus", "overall_result"], as_dict=True
		)
		or {}
	)
	recipients = release_summary_recipients(certificate_doctype, certificate, lot, row)
	if not recipients:
		return None
	subject, body = release_summary_text(
		certificate_doctype,
		certificate,
		lot,
		journal,
		# TASKS-387 review, finding 7: a withdrawal also gives the certificate's result, read from the certificate
		result=result if result is not None else row.get("overall_result"),
		withdrawn=withdrawn,
		cancelled=withdrawn and int(row.get("docstatus") or 0) == 2,
	)

	def note(text):
		where = _note_on_release_row(table, lot, journal, text)
		return _("This is written in the history of lot record {0}.").format(where) if where else None

	return _send_summary(
		certificate_doctype, certificate, recipients, subject, body, note, lot_outcome(lot, journal)
	)


def lot_outcome(lot, journal):
	"""-> one short sentence part for the user: what THIS approval or withdrawal did to lot record `lot` (TASKS-422
	item B; before, the notice said that the release "stands" also after a failing approval, a cancel and a
	return to Draft; TASKS-427 item A.9.4 pins that no text of this app says so any more). Read from the journal line of `lot`, the only place that has the record's status before and after the
	write (`_journal`: "from", "to", "source"); the status after is what `_resolve` decided, so a hand hold and a
	worse certificate that still stands (decision 338) are already in it. Cases, first match:
	  * no line for `lot` (this action wrote only other records): unchanged;
	  * the source after is "Hold action": the record stays on its hand hold (315);
	  * status after == status before (another certificate still decides it, or only its link was written):
	    unchanged, with the status;
	  * else by the status after: Passed -> released, Failed -> failed, Hold -> held by a certificate's result
	    (Partial), Pending -> taken back to Pending (a cancel, a return to Draft, with no other certificate)."""
	line = next((j for j in journal or () if j["name"] == lot), None)
	if line is None:
		return _("lot record {0} is unchanged").format(lot)
	if line["source"] == HOLD_ACTION:
		return _("lot record {0} stays on its hand hold (Hold)").format(lot)
	if line["to"] == line["from"]:
		return _("lot record {0} is unchanged ({1})").format(lot, line["to"])
	if line["to"] == PENDING:
		return _("lot record {0} is taken back to Pending").format(lot)
	if line["to"] == HOLD:
		return _("lot record {0} is on Hold by a certificate's result").format(lot)
	if line["to"] == "Failed":
		return _("lot record {0} is Failed").format(lot)
	return _("lot record {0} is released ({1})").format(lot, line["to"])


def share_summary_text(certificate_doctype, certificate, lot, result):
	"""-> (subject, HTML body) of the share's summary (decision 334): the certificate, its result, that it was
	shared, by whom, for which lot record."""
	e = html.escape
	subject = f"{certificate_doctype} {certificate} shared ({result or ''}): lot record {lot}"
	body = (
		f"<p>{e(certificate_doctype)} {e(certificate)} was shared with result {e(result or '')}, "
		f"for lot record {e(lot)}.</p><p>Shared by {e(frappe.session.user or '')}.</p>"
	)
	return subject, body


def certificate_shared(certificate_doctype, certificate, lot):
	"""The certificate was shared (COA AMB `on_submit`; decision 334): ONE summary, under the rules of a release.

	Writes no lot status and no history row of its own. Recipients as for a release (`release_summary_recipients`:
	the certificate's `filled_by`, the session user who shared, the owner of the Work Order of lot record `lot`;
	enabled users only, never Administrator or Guest, each once). Queued, no `now`, through `_send_summary`, so it
	never fails the share for a reason of mail: muted mail, no outgoing account, nothing queued or no valid address
	is written as "summary not sent: <reason>" on the LATEST history row of lot record `lot` by a column write in
	the share's transaction, or in an Info Comment on the lot record when it has no history row
	(`_note_on_latest_row`); no Error Log. `lot` empty: nothing. -> what `frappe.sendmail` returned, or None."""
	if not lot:
		return None
	row = (
		frappe.db.get_value(
			certificate_doctype, certificate, ["filled_by", "docstatus", "overall_result"], as_dict=True
		)
		or {}
	)
	recipients = release_summary_recipients(certificate_doctype, certificate, lot, row)
	if not recipients:
		return None
	subject, body = share_summary_text(certificate_doctype, certificate, lot, row.get("overall_result"))
	return _send_summary(
		certificate_doctype,
		certificate,
		recipients,
		subject,
		body,
		lambda text: _note_on_latest_row(lot, text),
		# a share writes no lot status (decision 334)
		_("the certificate is shared and lot record {0} is unchanged").format(lot),
	)


def hold_summary_text(hold, lot, reason, placed_by, lifted_by=None, after=None):
	"""-> (subject, HTML body) of the summary of a hand hold placed (`lifted_by` None) or lifted (decision 399): the
	Quality Hold, the lot record, the reason, who; for a lift, what the record took (`after`: its stored row)."""
	e = html.escape
	if lifted_by:
		status = _norm("quality_status", (after or {}).get("quality_status"))
		source = (after or {}).get("status_source") or "none"
		subject = f"{QUALITY_HOLD} {hold}: hand hold on lot record {lot} lifted, now {status}"
		body = (
			f"<p>The hand hold on lot record {e(lot)} ({e(QUALITY_HOLD)} {e(hold)}) was lifted: {e(reason or '')}."
			f"</p><p>Lot record {e(lot)} is now {e(status)} (source {e(source)}).</p>"
			f"<p>Placed by {e(placed_by or '')}; lifted by {e(lifted_by)}.</p>"
		)
	else:
		subject = f"{QUALITY_HOLD} {hold}: lot record {lot} placed on a hand hold"
		body = (
			f"<p>Lot record {e(lot)} was placed on a hand hold ({e(QUALITY_HOLD)} {e(hold)}): {e(reason or '')}."
			f"</p><p>Placed by {e(placed_by or '')}.</p>"
		)
	return subject, body


def send_hold_summary(table, hold, lot, reason, placed_by, lifted_by=None):
	"""ONE summary per hand hold placed or lifted (decision 399), called by the Quality Hold controller after the
	writer's hold path wrote its ONE row through `table`. Recipients by the rule of every summary (`_emails_of`):
	the placer, the lifter (at a lift) and the owner of the Work Order of lot record `lot` (`_work_order_owner`, as
	the release summary finds it); enabled users only, never Administrator or Guest, each once. Queued with no
	`now`, through `_send_summary`, so it never fails the action for a reason of mail (328); muted mail, no outgoing
	account, nothing queued or no valid address is written as "summary not sent: <reason>" on the hold's own
	history row on the lot (333; `_note_on_release_row`, a column write of that row). -> what `frappe.sendmail`
	returned, or None (also when nobody is to be told)."""
	recipients = _emails_of((placed_by, lifted_by, _work_order_owner(lot)))
	if not recipients:
		return None
	after = table.get(lot) if lifted_by else None
	subject, body = hold_summary_text(hold, lot, reason, placed_by, lifted_by, after)

	def note(text):
		where = _note_on_release_row(table, lot, [], text)
		return _("This is written in the history of lot record {0}.").format(where) if where else None

	return _send_summary(
		QUALITY_HOLD,
		hold,
		recipients,
		subject,
		body,
		note,
		_("the lift stands") if lifted_by else _("the hold stands"),
	)


def _send_summary(certificate_doctype, certificate, recipients, subject, body, note, what):
	"""THE ONE call of `frappe.sendmail` in this module (a release's summary, a share's and a hand hold's).
	`certificate_doctype` / `certificate` name the document the mail refers to (a Quality Hold for a hold). `note(text)` writes
	"summary not sent: ..." where the caller keeps it and returns, in words, where that is (or None); `what` says,
	as a sentence part, what the action did ("lot record L is released (Passed)", `lot_outcome`; "the hold
	stands"). What is not a sent summary, each written by `note`:
	  * mail is muted (decision 333): `frappe.are_emails_muted()` (Frappe 16.17.5: `flags.mute_emails` or the site
	    config's `mute_emails`) is asked BEFORE `sendmail`, which is then not called. Under muted mail Frappe's
	    `EmailAccount.find_default_outgoing` returns a dummy account, so `sendmail` would queue a row "Not Sent" that
	    leaves when mail is unmuted;
	  * every address invalid (`_valid_addresses`), so nothing reaches Frappe's queue, which would write an Error Log;
	  * `sendmail` raises `frappe.OutgoingEmailError`: there is no outgoing Email Account
	    (`EmailAccount.find_outgoing(_raise_error=True)` throws it while the queue row is built). It is the only
	    exception caught, because it is the only one queuing a mail raises for a reason of mail: an invalid address
	    is caught inside Frappe (`QueueBuilder.as_dict`, which logs it and queues nothing; see `_valid_addresses`),
	    and SMTP is not touched without `now`. Anything else (a read, the insert of the queue row, a bug) is not
	    mail being off and still fails the action. The message `frappe.throw` put on the response for that
	    exception is taken off again (the action did not fail), and a notice says the summary was not sent;
	  * `sendmail` queues nothing for a non-empty list (every recipient has unsubscribed, or an address refused).
	A recipient left out for an invalid address, when others were queued, is noted too."""
	valid = _valid_addresses(recipients)
	if not valid:
		reason = f"no valid address for its {len(recipients)} recipient(s)"
		return _not_sent(certificate_doctype, certificate, reason, note, what)
	if frappe.are_emails_muted():
		return _not_sent(certificate_doctype, certificate, "mail is muted", note, what)
	messages = getattr(frappe.local, "message_log", None)
	shown = len(messages) if isinstance(messages, list) else None
	try:
		queued = frappe.sendmail(
			recipients=valid,
			subject=subject,
			message=body,
			reference_doctype=certificate_doctype,
			reference_name=certificate,
		)
	except frappe.OutgoingEmailError:
		if shown is not None:
			frappe.local.message_log = frappe.local.message_log[:shown]  # the action stands: not an error
		reason = "no outgoing email account (OutgoingEmailError)"
		return _not_sent(certificate_doctype, certificate, reason, note, what)
	if not queued:
		# TASKS-388 review, finding 1: Frappe queues nothing both when every recipient has unsubscribed and when the
		# queue refused an address (a recipient's or the sender's); the text says both, not a cause it cannot know.
		reason = (
			f"no mail queued for its {len(valid)} recipient(s) "
			"(every recipient unsubscribed, or an address the mail queue refused)"
		)
		return _not_sent(certificate_doctype, certificate, reason, note, what)
	if len(valid) < len(recipients):
		# TASKS-388 review, finding 3: a recipient left out for an invalid address is said on the action's row.
		dropped = len(recipients) - len(valid)
		note(f"{NOT_SENT} to {dropped} recipient(s): no valid address")
	return queued


def _not_sent(certificate_doctype, certificate, reason, note, what):
	"""The summary was not sent: `note` writes why, the user is told what the action did (`what`) and that its
	summary was not sent; the action stands. -> None"""
	where = note(f"{NOT_SENT}: {reason}")
	frappe.msgprint(
		_("{0} {1}: {2}; its summary was not sent ({3}).").format(
			certificate_doctype, certificate, what, reason
		)
		+ (" " + where if where else ""),
		indicator="orange",
		alert=True,
	)
	return None
