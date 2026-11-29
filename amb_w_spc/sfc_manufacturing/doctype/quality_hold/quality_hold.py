"""Quality Hold: the hold action on a lot record (TASKS-414, decisions 396-403).

One document per hand hold. Submit places it, the whitelisted `lift` lifts it, Cancel is refused (a hold is lifted,
not cancelled). Both go through the lot's one writer (`lot_quality`): placing is `_set` with source "Hold action",
lifting is `_lift`, each writing ONE history row on the held record that names this document, and each summed up
once (`lot_quality.send_hold_summary`). This controller is the only caller of those two paths: it alone passes
`lot_quality._HOLD_KEY`, which they require (the seam, decision 397).

Who (decision 396): a Quality User or a Quality Manager places (also a System Manager, and the Administrator
login); only a Quality Manager lifts, and never the person who placed it. The Administrator login may lift,
recorded by name like anyone else, unless it is the placer: the four eyes are by person, for it too.

One hold in force per record: a second submit for a record with a hold in force is refused, naming the first. A
Draft for a record already held is allowed (a rejected Quality Inspection makes one, decision 402) but cannot be
submitted while the first stands.

After submit the document is immutable: no field is "allow on submit", so the framework refuses every change made
through a save. The lift writes its four fields (`state`, `lifted_by`, `lifted_on`, `lift_reason`) by `db_set`, from
`lift` only; see there for why.

Origin (TASKS-419, decision 416): `origin` and `quality_inspection` are the server's. A hold is "By hand" with no
inspection unless it was inserted by `draft_for_inspection` (the rejected inspection's proposal), which marks the
document with `_INSPECTION_KEY` in a document flag; the key is compared by identity, so nothing a client sends is
it. On every later save and at the submit the two are taken from the stored row, never from the document sent.

Two submits at once (decision 414): the one the database refuses as a deadlock victim is refused here with a
sentence (`_lock_and_find_first`); nothing is retried.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from amb_w_spc.sfc_manufacturing import lot_quality

IN_FORCE = "In force"
LIFTED = "Lifted"
BY_HAND = "By hand"
FROM_INSPECTION = "Quality Inspection"
ADMINISTRATOR = "Administrator"
# decision 396: who may place (submit) a hold; who may lift one
PLACE_ROLES = ("Quality User", "Quality Manager", "System Manager")
LIFT_ROLE = "Quality Manager"
# server-written: emptied on a draft, written at submit / at lift
PLACE_FIELDS = ("state", "placed_by", "placed_on")
LIFT_FIELDS = ("lifted_by", "lifted_on", "lift_reason")

# Decision 416: what tells the inspection handler's draft from every other insert. `draft_for_inspection` puts THIS
# OBJECT in the document's flags; `validate` compares by identity. A client cannot supply it: `flags` is not taken
# from a document that is sent (a reserved key of the framework's `update`), and a value that travels as data (True,
# a string, a dict) is never this object. Not covered, as for `lot_quality._HOLD_KEY`: Python on the server that
# imports this module and uses the object itself.
INSPECTION_FLAG = "quality_hold_from_inspection"
_INSPECTION_KEY = object()


def _refuse(message):
	frappe.throw(message, frappe.ValidationError, title=_("Quality Hold"))


def in_force_for(lot, other_than=None, for_update=False):
	"""-> the name of the Quality Hold in force for lot record `lot` (not `other_than`), or None. `for_update`: a
	locking read (SELECT ... FOR UPDATE), which reads the latest COMMITTED rows under REPEATABLE READ, not the
	transaction's snapshot: the submit asks it so (`validate`)."""
	filters = {"lot": lot, "docstatus": 1, "state": IN_FORCE}
	if other_than:
		filters["name"] = ["!=", other_than]
	return frappe.db.get_value(lot_quality.QUALITY_HOLD, filters, "name", for_update=for_update)


def _fresh_table(name):
	"""-> the lot table for ONE writer call of Quality Hold `name`, its `written_rows` empty: a "summary not sent"
	note then goes on the row this place or lift wrote, never on an earlier one.

	`release` names the hold: the lot record's save made through this table is then quiet like a release's
	(`lot_quality.is_release_save`), so the lot controller sends no per-record mail (`notify_stakeholders`, to every
	Quality Manager, with its second "Notifications Sent" history row) and runs no Lote AMB sync; the hold's ONE
	summary (`lot_quality.send_hold_summary`) is its message, as for the install reset (TASKS-390). `LotTable.save`
	reads `release` only as "is set"; nothing reads it as a certificate (no released_by, journal or summary uses it)."""
	table = lot_quality.LotTable()
	table.written_rows = {}
	table.release = (lot_quality.QUALITY_HOLD, name)
	return table


def _lock_and_find_first(doc):
	"""The submit's two locking reads -> the name of another Quality Hold in force for the lot record, or None.

	First the lot record's row, so that two holds submitted at once for it are judged one after the other; then the
	holds in force of the lot, a locking read too: a hold submitted and committed by another session after this
	transaction began is seen (a plain read would see this transaction's snapshot only).

	Decision 414: two drafts of one lot submitted at the same moment can deadlock here (each holds its own row,
	locked by the framework's latest-version check; one then holds the lot row and waits for the other's row in
	the second read, the other waits for the lot row in the first). The database refuses one of them. Only that
	refusal is caught, `frappe.QueryDeadlockError`, which `frappe.db.sql` raises for the deadlock (1213) and for
	"record has changed since last read" (1020) and for nothing else, and only around these two statements: any
	other database error (a lock wait timeout, a lost connection, a syntax error) is not caught. Nothing is retried.

	The deadlock's victim (1213) has lost its whole transaction (InnoDB rolls it back), so the read made after it is
	a plain one in a new transaction: it takes no lock, waits for nobody, and sees what is committed at that moment.
	It names the other hold when that one is committed already; otherwise the plain sentence is given. For 1020 it
	is not established here that the transaction is rolled back (TASKS-419 review, finding 6): the plain read may
	then still see the request's earlier snapshot and give the plain sentence, and what changed may be another hold
	row of the lot or the lot record itself, which is why the sentence says "or the record is being changed". Both
	are refusals: this hold stays a draft. A caller in server code that had written earlier in the same transaction
	must not carry on after this refusal: after 1213 those writes are gone."""
	try:
		frappe.db.get_value(lot_quality.DOCTYPE, doc.lot, "name", for_update=True)
		return in_force_for(doc.lot, other_than=doc.name, for_update=True)
	except frappe.QueryDeadlockError:
		first = in_force_for(doc.lot, other_than=doc.name)
	if first:
		return first
	_refuse(
		_(
			"Another hold for lot record {0} is being placed, or the record is being changed, at this moment. This hold was not placed and is still a draft: submit it again."
		).format(doc.lot)
	)


def draft_for_inspection(lot, quality_inspection, reason):
	"""Insert the DRAFT Quality Hold a rejected Quality Inspection proposes for lot record `lot` -> its name
	(decisions 402, 416). The only way a hold gets origin "Quality Inspection" and the link to the inspection. Not
	whitelisted: server code calls it. It inserts without the caller's permissions (a proposal of the system, which
	holds nothing: submitting it is checked like any submit), does not look for an earlier draft of the same
	inspection (the caller does) and raises like any insert when the draft cannot be made."""
	doc = frappe.new_doc(lot_quality.QUALITY_HOLD)
	doc.lot = lot
	doc.reason = reason
	doc.origin = FROM_INSPECTION
	doc.quality_inspection = quality_inspection
	doc.flags[INSPECTION_FLAG] = _INSPECTION_KEY
	doc.insert(ignore_permissions=True)
	return doc.name


class QualityHold(Document):
	def _stored(self):
		"""The hold's row as stored (origin, inspection, lot), {} for a new hold or when no row is found. One read."""
		if self.is_new():
			return {}
		return (
			frappe.db.get_value(
				lot_quality.QUALITY_HOLD, self.name, ["origin", "quality_inspection", "lot"], as_dict=True
			)
			or {}
		)

	def _keep_the_inspections_lot(self, stored):
		"""Decision 423 (TASKS-421): a hold whose STORED origin is "Quality Inspection" is the draft a rejected
		inspection proposed for ONE lot record; its `lot` is the stored one on every save and at the submit. A
		changed lot is REFUSED with a sentence, not put back silently: put back silently at the submit, the user
		would place a hold on a lot record they did not see named when they pressed Submit. After the refusal
		nothing is saved; the form reloads to the stored lot. A hold stored "By hand" keeps its lot editable while
		it is a draft; a missing stored row is "By hand"; nothing changes at the insert."""
		if stored.get("origin") != FROM_INSPECTION:
			return
		kept = stored.get("lot")
		if self.lot != kept:
			_refuse(
				_(
					"Quality Hold {0} was proposed by Quality Inspection {1} for lot record {2}: its lot record cannot be changed (sent: {3}). Nothing was saved; reload it. To hold another lot record, make a new Quality Hold by hand."
				).format(
					self.name, stored.get("quality_inspection") or _("(none)"), kept, self.lot or _("empty")
				)
			)
		self.lot = kept  # the stored one, also in type and spelling: every check below runs on it

	def _set_origin(self, stored):
		"""Decision 416: `origin` and `quality_inspection` are never what was sent. At the insert: the inspection
		handler's draft (`_INSPECTION_KEY`, by identity) keeps the two it was made with; every other insert is
		"By hand" with no inspection. On an existing hold (a save of the draft, the submit): what is stored."""
		if self.is_new():
			flags = getattr(self, "flags", None)
			marked = isinstance(flags, dict) and flags.get(INSPECTION_FLAG) is _INSPECTION_KEY
			origin = FROM_INSPECTION if marked and self.quality_inspection else BY_HAND
			inspection = self.quality_inspection
		else:
			origin = FROM_INSPECTION if stored.get("origin") == FROM_INSPECTION else BY_HAND
			inspection = stored.get("quality_inspection")
		self.origin = origin
		self.quality_inspection = inspection if origin == FROM_INSPECTION else None

	def validate(self):
		stored = self._stored()
		# decision 423: first, so that the lot's existence, the locks and one-in-force are judged on the stored lot
		self._keep_the_inspections_lot(stored)
		if not self.lot or not frappe.db.exists(lot_quality.DOCTYPE, self.lot):
			_refuse(_("Lot record {0} does not exist.").format(self.lot or _("empty")))
		self._set_origin(stored)
		if self.docstatus == 0:
			# a draft holds nothing: what the server writes at submit and at lift starts empty
			for fieldname in (*PLACE_FIELDS, *LIFT_FIELDS):
				self.set(fieldname, None)
			return
		# docstatus 1 here is a submit: `validate` does not run for a submitted document's own saves
		if self.docstatus == 1:
			# submitting: the lot record's row is locked, then a second hold in force is refused
			first = _lock_and_find_first(self)
			if first:
				_refuse(
					_(
						"Lot record {0} is already on a hand hold by Quality Hold {1}. One hold is in force per record: lift {1} first, or leave this one as a draft."
					).format(self.lot, first)
				)

	def before_submit(self):
		user = frappe.session.user
		if user != ADMINISTRATOR and not set(PLACE_ROLES) & set(frappe.get_roles(user)):
			_refuse(
				_(
					"A hand hold is placed by a Quality User or a Quality Manager ({0} holds neither role)."
				).format(user)
			)
		self.reason = (self.reason or "").strip()
		if not self.reason:
			_refuse(_("A hand hold is placed with a reason."))
		self.state = IN_FORCE
		self.placed_by = user
		self.placed_on = frappe.utils.now_datetime()
		for fieldname in LIFT_FIELDS:
			self.set(fieldname, None)

	def on_submit(self):
		table = _fresh_table(self.name)
		lot_quality._set(
			table,
			self.lot,
			lot_quality.HOLD,
			reason=self.reason,
			source=lot_quality.HOLD_ACTION,
			hold=self.name,
			key=lot_quality._HOLD_KEY,
		)
		lot_quality.send_hold_summary(table, self.name, self.lot, self.reason, self.placed_by)

	def before_cancel(self):
		_refuse(_("A Quality Hold is lifted, not cancelled: use its Lift action."))

	def on_cancel(self):
		_refuse(_("A Quality Hold is lifted, not cancelled: use its Lift action."))

	def on_trash(self):
		if int(self.docstatus or 0) == 1:
			_refuse(_("A submitted Quality Hold is the record of a hold and is not deleted."))


@frappe.whitelist()
def lift(name, reason):
	"""Lift the hold of Quality Hold `name` with `reason` (decisions 396, 399, 400).

	Refused unless the hold is submitted and In force, `reason` is given, the session user holds Quality Manager
	or is the Administrator login, and the session user is not the placer (by person; the Administrator login
	too). Then the writer's lift path (`lot_quality._lift`) writes ONE history row "hand hold lifted: <reason>
	(Quality Hold <name>)" and the record takes its stored certificate verdict, or Pending; a certificate in
	Pending Supervisor does not stop it (nothing of a certificate is read here).

	The four lift fields are written by `db_set`, not by a save: no field of the document is "allow on submit", so
	no save can change a submitted hold (the framework refuses it, for every role), and making these four "allow on
	submit" would let any user with write permission edit them by Update After Submit. `db_set` here is the one
	writer of them, reached only by this function after its checks. It writes no Version row; the record of the
	lift is these fields, the history row on the lot and the summary. -> the lot record's status after the lift."""
	reason = (reason or "").strip()
	# Two lifts at the same moment: both locks are taken BEFORE any check, so the second lift waits for the first
	# to commit and then reads its result (a locking read sees the latest committed row, not the snapshot), and
	# finds the hold no longer in force. The lot record's row first, as placing a hold locks it (`validate`), then
	# the hold's row: one order for both, so a place and a lift on one record do not lock each other in reverse.
	# The lot of a hold is read plainly to find the row: it never changes after submit.
	lot = frappe.db.get_value(lot_quality.QUALITY_HOLD, name, "lot")
	if lot:
		frappe.db.get_value(lot_quality.DOCTYPE, lot, "name", for_update=True)
	hold = frappe.get_doc(lot_quality.QUALITY_HOLD, name, for_update=True)
	if int(hold.docstatus or 0) != 1 or hold.state != IN_FORCE:
		_refuse(
			_("Quality Hold {0} is not a hold in force (state: {1}); only a hold in force is lifted.").format(
				name, hold.state or _("draft")
			)
		)
	if not reason:
		_refuse(_("A hand hold is lifted with a reason."))
	user = frappe.session.user
	if user != ADMINISTRATOR and LIFT_ROLE not in frappe.get_roles(user):
		_refuse(_("A hand hold is lifted by a Quality Manager only ({0} is not one).").format(user))
	if user == hold.placed_by:
		_refuse(
			_(
				"Quality Hold {0} was placed by {1}: another Quality Manager lifts it (four eyes, by person)."
			).format(name, user)
		)
	table = _fresh_table(hold.name)
	lot_quality._lift(table, hold.lot, reason, hold=hold.name, key=lot_quality._HOLD_KEY)
	hold.db_set(
		{
			"state": LIFTED,
			"lifted_by": user,
			"lifted_on": frappe.utils.now_datetime(),
			"lift_reason": reason,
		}
	)
	lot_quality.send_hold_summary(table, hold.name, hold.lot, reason, hold.placed_by, lifted_by=user)
	after = table.get(hold.lot) or {}
	return after.get("quality_status")
