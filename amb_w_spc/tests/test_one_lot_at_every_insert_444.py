# TASKS-444 item A3 (decision 559), lot app, DB-free: "one Work Order, one Lot" at EVERY insert of a level 1 record
# that names a Work Order (`work_order_ref` or the older `work_order`), not only at the hierarchy button's.
#
#   * the insert hook (`batch_amb_before_insert` -> `_refuse_second_lot_at_insert`) takes the creator's sequence in
#     the creator's lock order (since TASKS-446 item B.2, decision 569): the naming series' row, the Work Order's
#     row, the look under lock by both indexes, the refusal that names the Lot the Work Order already has
#   * every path that inserts: the form (the desk's save builds the document from the browser's JSON), the REST
#     API (`frappe.client.insert`, `/api/resource`), a Data Import (`frappe.new_doc` then `update` with the row),
#     the agent app's migration of a legacy lot (`frappe.new_doc`, fields set, `insert`); with the projection
#     switch on and off. A second Lot is refused by each; the first Lot by each still goes in
#   * the button's own insert is not checked twice: the creator marks the document it has just looked for, in
#     `doc.flags`, which Frappe never takes from a request (shown with Frappe's own `Document`)
#   * a refusal of the database at a locking read: one plain look; a Lot seen is named, none: the error as it is
#
# Two sessions on a database (who waits, that one Lot is left) are not played here: the two-session site test.
#
# Run: python -m unittest amb_w_spc.tests.test_one_lot_at_every_insert_444   (no site needed)

import contextlib
import csv
import inspect
import unittest
from typing import ClassVar
from unittest import mock

import frappe as real_frappe
from frappe.model.document import Document

from amb_w_spc.sfc_manufacturing import batch_projection as projection
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import ALREADY, CONFLICT, DEADLOCK, TIMEOUT, as_frappe_raises
from amb_w_spc.tests.test_hierarchy_button_425 import (
	ES_CSV,
	LOT_SERIES,
	OLDER_FIELD_ONLY,
	Site,
	frappes_key,
	work_order,
)
from amb_w_spc.tests.test_lot_quality import Refused

WO = "WO-TEST-001"
OTHER_WO = "WO-TEST-000"  # sorts before WO
HELD = "LOTE-26-49-0007"  # the Lot the Work Order already has
ALREADY_TITLE = "This Work Order already has a Lot"
WO_LOCK = ("lock", "Work Order", WO)
SERIES_LOCK = ("lock", "Series", frappes_key())
LOOK = ("lot of", WO)
LOCK_WAIT = (1205, "Lock wait timeout exceeded; try restarting transaction")


class Doc(Document):
	"""Frappe's own `Document`, with no site: no child tables and no column list to read from a database. What a
	request's dict becomes in it (`BaseDocument.update`) is Frappe's code, run for real."""

	_table_fieldnames: ClassVar[dict] = {}
	_non_computed_table_fieldnames: ClassVar[dict] = {}

	def get_valid_columns(self):
		return []


# ---- the paths, each as it hands the new document to Frappe's insert (which runs `before_insert` first) --------
def by_the_form(**fields):
	# frappe.desk.form.save.savedocs: frappe.get_doc(json.loads(doc)), the browser's JSON
	return Doc(dict({"doctype": "Batch AMB", "__islocal": 1, "name": "new-batch-amb-1"}, **fields))


def by_rest(**fields):
	# frappe.client.insert -> insert_doc -> frappe.get_doc(dict); /api/resource -> frappe.new_doc(doctype, **data),
	# which is `update(data)` on a new document
	doc = Doc({"doctype": "Batch AMB"})
	doc.update(dict(fields))
	return doc


def by_a_data_import(**fields):
	# frappe/core/doctype/data_import/importer.py: frappe.new_doc, update(row), flags.updater_reference, insert
	doc = Doc({"doctype": "Batch AMB"})
	doc.update(dict(fields))
	doc.flags.updater_reference = {
		"doctype": "Data Import",
		"docname": "DI-TEST-1",
		"label": "via Data Import",
	}
	return doc


def by_the_agent_app(**fields):
	# the agent app's migration of a legacy lot: frappe.new_doc("Batch AMB"), its fields set one by one, insert()
	doc = Doc({"doctype": "Batch AMB"})
	doc.custom_batch_origin = "Migrated"
	doc.custom_golden_number = "9907001261"
	doc.batch_id = "9907001261"
	for fieldname, value in fields.items():
		setattr(doc, fieldname, value)
	return doc


PATHS = (by_the_form, by_rest, by_a_data_import, by_the_agent_app)


def a_lot(path, **fields):
	return path(
		**dict({"custom_batch_level": "1", "naming_series": LOT_SERIES, "work_order_ref": WO}, **fields)
	)


@contextlib.contextmanager
def projection_switch(on):
	"""`batch_amb_projection_enabled` in the site's config, as `is_projection_enabled` reads it."""
	conf = real_frappe._dict(batch_amb_projection_enabled=1 if on else 0)
	with mock.patch.object(projection, "frappe", mock.Mock(conf=conf)):
		assert projection.is_projection_enabled() is on
		yield


def inserted(doc):
	"""Frappe runs the hook with the event's name."""
	bam.batch_amb_before_insert(doc, "before_insert")
	return doc


class TestASecondLotIsRefusedByEveryPath(unittest.TestCase):
	def test_refused_with_the_name_of_the_lot_the_work_order_has(self):
		for on in (False, True):
			for path in PATHS:
				with (
					self.subTest(path=path.__name__, projection=on),
					projection_switch(on),
					Site(work_orders=work_order(), existing_lot=HELD) as s,
				):
					with self.assertRaises(Refused):
						inserted(a_lot(path))
					self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": ALREADY_TITLE})
					# the creator's order (TASKS-446 item B.2): the naming series' row, the Work Order's row, the look
					self.assertEqual(s.events, [SERIES_LOCK, WO_LOCK, LOOK])

	def test_a_lot_that_names_the_work_order_in_the_older_field_only(self):
		for on in (False, True):
			for path in PATHS:
				with (
					self.subTest(path=path.__name__, projection=on),
					projection_switch(on),
					Site(work_orders=work_order(), existing_lot=HELD) as s,
				):
					with self.assertRaises(Refused):
						inserted(a_lot(path, work_order_ref=None, work_order=WO))
					self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))
					self.assertEqual(s.events, [SERIES_LOCK, WO_LOCK, LOOK])

	def test_a_record_with_no_level_counts_as_a_lot(self):
		for level in (None, ""):
			with self.subTest(level=level), Site(work_orders=work_order(), existing_lot=HELD) as s:
				with self.assertRaises(Refused):
					inserted(a_lot(by_the_form, custom_batch_level=level))
				self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))

	def test_the_look_is_both_locking_statements(self):
		with Site(work_orders=work_order(), existing_lot=HELD) as s, self.assertRaises(Refused):
			inserted(a_lot(by_rest))
		looks = [c.args for c in s.f.db.sql.call_args_list if "`tabSeries`" not in c.args[0]]
		self.assertEqual(len(looks), 2)
		self.assertIn("WHERE work_order_ref = %s", looks[0][0])
		self.assertIn(OLDER_FIELD_ONLY, looks[1][0])
		self.assertTrue(all("FOR UPDATE" in query for query, _values in looks))


class TestTheFirstLotStillGoesIn(unittest.TestCase):
	def test_by_every_path_with_the_projection_on_and_off(self):
		for on in (False, True):
			for path in PATHS:
				with (
					self.subTest(path=path.__name__, projection=on),
					projection_switch(on),
					Site(work_orders=work_order()) as s,
				):
					doc = inserted(a_lot(path))
					s.f.throw.assert_not_called()
					self.assertEqual(s.events, [SERIES_LOCK, WO_LOCK, LOOK])
					self.assertEqual(doc.work_order_ref, WO)

	def test_a_lot_that_names_no_work_order_takes_only_the_series_row(self):
		# a lot record of a received raw material (`purchase_receipt_hooks`) names none: no Work Order is judged.
		# TASKS-448 item C.3 (decision 584): the naming series' row is taken in the hook (Frappe's naming takes it
		# a moment later anyway), so that a refusal of the database there is converted
		for path in PATHS:
			with self.subTest(path=path.__name__), Site(work_orders=work_order(), existing_lot=HELD) as s:
				inserted(a_lot(path, work_order_ref=None))
				s.f.throw.assert_not_called()
				self.assertEqual(s.events, [SERIES_LOCK])

	def test_a_sub_lot_is_not_judged_by_this_rule(self):
		self.assertNotIn("_refuse_second_lot_at_insert", _after_the_lot_branch())


def _after_the_lot_branch():
	code = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
	return code.split("return", 1)[1]


class TestTwoWorkOrdersOnOneRecord(unittest.TestCase):
	def test_the_series_then_both_rows_in_the_order_of_their_names_then_both_looks(self):
		# TASKS-446 item B.2 (decision 569): the series row first
		orders = {**work_order(), **work_order(name=OTHER_WO)}
		with Site(work_orders=orders) as s:
			s.f.db.sql.side_effect = _answering(s, {})
			inserted(a_lot(by_the_form, work_order=OTHER_WO))
		self.assertEqual(
			s.events,
			[SERIES_LOCK, ("lock", "Work Order", OTHER_WO), WO_LOCK, ("lot of", OTHER_WO), LOOK],
		)

	def test_a_lot_held_by_either_is_named(self):
		orders = {**work_order(), **work_order(name=OTHER_WO)}
		with Site(work_orders=orders) as s:
			s.f.db.sql.side_effect = _answering(s, {OTHER_WO: HELD})
			with self.assertRaises(Refused):
				inserted(a_lot(by_rest, work_order=OTHER_WO))
		self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(OTHER_WO, HELD),))


def _answering(site, lots):
	"""The site's statements, with a look that answers per Work Order: `lots` {work order: its Lot}."""
	as_it_is = site.sql

	def sql(query, values=None, **kw):
		if "`tabSeries`" in query:
			return as_it_is(query, values, **kw)
		if OLDER_FIELD_ONLY in query:
			return []
		site.events.append(("lot of", values[0]))
		return [[lots[values[0]], None]] if values[0] in lots else []

	return sql


class TestTheButtonsOwnInsert(unittest.TestCase):
	"""The creator (`_attempt_lot_from_work_order`) has taken the locks and looked, in this transaction, for this
	document: its insert does not take them again."""

	def button_with_the_hook(self, **site):
		with Site(work_orders=work_order(), **site) as s:
			at_insert = []

			def insert():
				at_insert.append(dict(s.child.flags))
				inserted(s.child)  # Document.insert runs `before_insert` before the name is taken
				s.child.name = "LOTE-NEW"
				s.child.inserted = True

			s.child.insert = insert
			out = bam.create_hierarchy_record("1", work_order=WO)
		return out, s, at_insert

	def test_the_locks_and_the_look_are_taken_once(self):
		out, s, at_insert = self.button_with_the_hook()
		self.assertEqual(out, {"name": "LOTE-NEW", "level": "1"})
		self.assertTrue(s.child.inserted)
		self.assertEqual(s.events, [("new", "Batch AMB"), SERIES_LOCK, WO_LOCK, LOOK])
		# the mark was there at the insert, naming the Work Order looked for, and the hook took it off
		self.assertEqual(at_insert, [{bam.LOOKED_UNDER_LOCK_FLAG: WO}])
		self.assertEqual(s.child.flags, {})

	def test_the_button_still_refuses_a_second_lot_by_its_own_look(self):
		with Site(work_orders=work_order(), existing_lot=HELD) as s, self.assertRaises(Refused):
			bam.create_hierarchy_record("1", work_order=WO)
		self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))
		self.assertIsNone(s.child.inserted)

	def test_a_mark_for_another_work_order_does_not_spare_the_check(self):
		with Site(work_orders=work_order(), existing_lot=HELD) as s:
			doc = a_lot(by_the_form)
			doc.flags[bam.LOOKED_UNDER_LOCK_FLAG] = OTHER_WO
			with self.assertRaises(Refused):
				inserted(doc)
		self.assertEqual(s.events, [SERIES_LOCK, WO_LOCK, LOOK])
		self.assertNotIn(bam.LOOKED_UNDER_LOCK_FLAG, doc.flags)

	def test_the_mark_cannot_come_with_a_request(self):
		# Frappe drops "flags" from a request's dict (RESERVED_KEYWORDS): by get_doc(dict) and by update(dict)
		sent = {bam.LOOKED_UNDER_LOCK_FLAG: WO}
		for path in (by_the_form, by_rest, by_a_data_import):
			with (
				self.subTest(path=path.__name__),
				Site(work_orders=work_order(), existing_lot=HELD) as s,
			):
				doc = a_lot(path, flags=sent)
				self.assertNotIn(bam.LOOKED_UNDER_LOCK_FLAG, doc.flags)
				with self.assertRaises(Refused):
					inserted(doc)
				self.assertEqual(s.events, [SERIES_LOCK, WO_LOCK, LOOK])

	def test_the_creator_marks_only_after_its_look_found_none(self):
		code = inspect.getsource(bam._attempt_lot_from_work_order).split('"""')[2]
		mark = code.index('lot.flags[LOOKED_UNDER_LOCK_FLAG] = wo.get("name")')
		self.assertLess(code.index('_refuse_second_lot(wo.get("name"), existing)'), mark)
		self.assertLess(mark, code.index("lot.insert()"))


class TestWhenTheDatabaseRefusesALockingRead(unittest.TestCase):
	def refused_at(self, where, plain=None, error=DEADLOCK, kind=None):
		"""The site, with the database refusing the first statement of `where` ("row", "series", "look");
		`plain`: the Lot the plain look sees."""
		with Site(work_orders=work_order()) as s:
			s.f.QueryDeadlockError, s.f.QueryTimeoutError = CONFLICT, TIMEOUT
			as_it_is_value, as_it_is_sql = s.f.db.get_value.side_effect, s.f.db.sql.side_effect
			raised = as_frappe_raises(error) if kind is None else as_frappe_raises(error, kind)

			def get_value(doctype, name, fields, as_dict=False, for_update=False):
				if where == "row" and doctype == "Work Order" and for_update:
					raise raised
				return as_it_is_value(doctype, name, fields, as_dict=as_dict, for_update=for_update)

			def sql(query, values=None, **kw):
				if where == "series" and "`tabSeries`" in query:
					raise raised
				if where == "look" and "FOR UPDATE" in query and "`tabBatch AMB`" in query:
					raise raised
				if "FOR UPDATE" not in query and "`tabBatch AMB`" in query:
					s.events.append(("plain look", values[0]))
					return [[plain]] if plain else []
				return as_it_is_sql(query, values, **kw)

			s.f.db.get_value.side_effect = get_value
			s.f.db.sql.side_effect = sql
			try:
				inserted(a_lot(by_the_form))
			except Exception as error:  # what the hook raised is the result
				return s, error
			return s, None

	def test_a_lot_a_plain_look_would_see_is_not_named_and_not_looked_for(self):
		# TASKS-448 item C.1 (decision 578): until then a plain look followed and named the Lot it saw
		for where in ("row", "series", "look"):
			with self.subTest(where=where):
				s, error = self.refused_at(where, plain=HELD)
				self.assertIsInstance(error, Refused)
				self.assertEqual(
					s.f.throw.call_args.args,
					("Another lot record was being created at the same moment; press again.",),
				)
				self.assertNotIn(("plain look", WO), s.events)

	def test_none_seen_one_sentence_not_the_databases_error(self):
		# TASKS-446 item B.3 (decision 573 b): until then the database's error was handed on as it is (a raw 500);
		# now one sentence (test_no_raw_conflict_at_the_insert_446)
		for where in ("row", "series", "look"):
			with self.subTest(where=where):
				s, error = self.refused_at(where)
				self.assertIsInstance(error, Refused)
				self.assertEqual(
					s.f.throw.call_args.args,
					("Another lot record was being created at the same moment; press again.",),
				)
				s.f.db.rollback.assert_not_called()  # never tried again in a hook

	def test_a_lock_wait_that_ran_out_is_handed_on_without_a_look(self):
		s, error = self.refused_at("look", plain=HELD, error=LOCK_WAIT, kind=TIMEOUT)
		self.assertIsInstance(error, real_frappe.QueryTimeoutError)
		self.assertNotIn(("plain look", WO), s.events)


UNNAMED = "Work Order {0} already has a Lot, so no second Lot is created for it."


class TestTheLotIsNamedOnlyToWhoMayReadIt(unittest.TestCase):
	"""Second read, finding 5: the refusal names the Lot the Work Order already has only when the user may read
	that Lot; anyone else is told, under the same title, that the Work Order has a Lot, without its name."""

	def assert_unnamed(self, s):
		self.assertEqual(s.f.throw.call_args.args, (UNNAMED.format(WO),))
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": ALREADY_TITLE})
		self.assertNotIn(HELD, repr(s.f.throw.call_args_list))
		self.assertNotIn(HELD, repr(s.f.local.message_log))
		# asked of the Lot, without throw (Frappe's own refusal would name it)
		self.assertIn(("Batch AMB", "read", HELD, False), s.checked)

	def test_an_insert_by_every_path(self):
		for on in (False, True):
			for path in PATHS:
				with (
					self.subTest(path=path.__name__, projection=on),
					projection_switch(on),
					Site(work_orders=work_order(), existing_lot=HELD, unreadable={HELD}) as s,
				):
					with self.assertRaises(Refused):
						inserted(a_lot(path))
					self.assert_unnamed(s)

	def test_no_plain_look_after_a_refusal_of_the_database(self):
		with Site(work_orders=work_order(), unreadable={HELD}) as s:
			s.f.QueryDeadlockError, s.f.QueryTimeoutError = CONFLICT, TIMEOUT

			def get_value(doctype, name, fields, as_dict=False, for_update=False):
				if doctype == "Work Order" and for_update:
					raise as_frappe_raises(DEADLOCK)
				return None

			def sql(query, values=None, **kw):
				if "FOR UPDATE" not in query and "`tabBatch AMB`" in query:
					s.events.append(("plain look", values[0]))
					return [[HELD]]
				return []

			s.f.db.get_value.side_effect = get_value
			s.f.db.sql.side_effect = sql
			with self.assertRaises(Refused):
				inserted(a_lot(by_the_form))
			# TASKS-448 item C.1: no plain look, and so no Lot to name, to a reader or not
			self.assertEqual(s.events, [])
			self.assertEqual(
				s.f.throw.call_args.args,
				("Another lot record was being created at the same moment; press again.",),
			)

	def test_the_button(self):
		with Site(work_orders=work_order(), existing_lot=HELD, unreadable={HELD}) as s:
			with self.assertRaises(Refused):
				bam.create_hierarchy_record("1", work_order=WO)
			self.assert_unnamed(s)
			self.assertIsNone(s.child.inserted)

	def test_who_may_read_it_is_told_its_name(self):
		with Site(work_orders=work_order(), existing_lot=HELD) as s:
			with self.assertRaises(Refused):
				inserted(a_lot(by_rest))
		self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(WO, HELD),))
		self.assertIn(("Batch AMB", "read", HELD, False), s.checked)

	def test_the_sentence_in_spanish_too(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertIn(UNNAMED, shipped)
		self.assertNotEqual(shipped[UNNAMED], UNNAMED)
		self.assertEqual(shipped[UNNAMED].count("{0}"), 1)
		self.assertNotIn("{1}", shipped[UNNAMED])


class TestTheWords(unittest.TestCase):
	def test_one_sentence_for_the_button_and_every_insert_in_spanish_too(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (ALREADY, ALREADY_TITLE):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)
		self.assertEqual(shipped[ALREADY].count("{0}"), 1)
		self.assertEqual(shipped[ALREADY].count("{1}"), 1)
		self.assertIn("_refuse_second_lot(", inspect.getsource(bam._attempt_lot_from_work_order))
		self.assertIn("_refuse_second_lot(", inspect.getsource(bam._refuse_second_lot_at_insert))


class TestTheHook(unittest.TestCase):
	def test_frappe_runs_it_before_every_insert_of_a_lot_record(self):
		from amb_w_spc import hooks

		self.assertIn(
			"amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb.batch_amb_before_insert",
			hooks.doc_events["Batch AMB"]["before_insert"],
		)

	def test_the_lot_branch_of_the_hook_calls_the_rule(self):
		code = inspect.getsource(bam.batch_amb_before_insert).split('"""')[2]
		lot_branch = code.split("return", 1)[0]
		self.assertIn("_refuse_second_lot_at_insert(doc)", lot_branch)


if __name__ == "__main__":
	unittest.main()
