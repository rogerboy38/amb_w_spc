# TASKS-446 item B.5 (decision 570), lot app, DB-free: the Work Order fields of a Lot at a SAVE, and `no_copy`.
#
#   * save rule (`batch_amb_lot_work_order` -> `_refuse_second_lot_at_save`): a save of a stored level 1 record (or
#     one with no level) that points `work_order_ref` or the older `work_order` to a Work Order takes, after its own
#     row (Frappe's), the Work Order row and a locking look that LEAVES THE RECORD ITSELF OUT, and NO naming series
#     row (second read of TASKS-446, finding 1; the lock model is in test_one_lock_order_446); refused when
#     another Lot has that Work Order. By the form, a REST update, `frappe.client.set_value` and a Data Import that
#     updates (each as it hands the stored document to Frappe's save, with Frappe's real `Document`). Allowed when
#     no other Lot has it. A save that changes neither field takes no lock. The migration mark exempts it.
#   * a refusal of the database at its locking reads, no other Lot seen: the save's OWN sentence and title ("...
#     being saved or created at the same moment; save again.", "Not saved"; second read, finding 5), not the
#     insert's "No record was created"
#   * `create_work_order_from_batch` re-pointing its own Lot to the Work Order it has just made still works
#   * `no_copy` 1 on both fields in the DocType JSON: the desk's own Duplicate (Frappe's `frappe.model.copy_doc`,
#     run under node) carries no Work Order; "Duplicate Batch" (`frappe.copy_doc` on the server, which ignores
#     `no_copy` by default) is unchanged
#
# Run: python -m unittest amb_w_spc.tests.test_work_order_at_a_save_446   (no site needed)

import csv
import json
import pathlib
import shutil
import subprocess
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_fence_and_index_427 import CONFLICT, DEADLOCK, TIMEOUT, as_frappe_raises
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV, Site, frappes_key, work_order
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import ALREADY, ALREADY_TITLE, Doc

APP = pathlib.Path(__file__).resolve().parents[1]
LOT_JSON = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.json"
FRAPPE_COPY_JS = pathlib.Path(real_frappe.__file__).resolve().parent / "public/js/frappe/model/create_new.js"

OWN = "LOT-TEST-OWN-1"  # the Lot being saved
HELD = "LOT-TEST-HELD-7"  # another Lot, which holds the Work Order the save points to
OLD_WO, NEW_WO = "WO-TEST-000", "WO-TEST-001"
NEW_WO_LOCK = ("lock", "Work Order", NEW_WO)
LOOK = ("lot of", NEW_WO)
PRESS_AGAIN = "Another lot record was being created at the same moment; press again."  # the insert's (B.3)
#: second read, finding 5: the save's own sentence and title when the database refuses its locking reads
SAVE_AGAIN = "Another lot record was being saved or created at the same moment; save again."
NOT_SAVED = "Not saved"
EARLIER = {"message": "said before the save"}
SAID_BY_THE_REFUSED_STATEMENT = {"message": "said by the statement the database refused"}


def stored(**fields):
	return dict(
		{
			"doctype": "Batch AMB",
			"name": OWN,
			"custom_batch_level": "1",
			"naming_series": "LOTE-.YY.-.WW.-.####",
			"work_order_ref": OLD_WO,
			"work_order": None,
			"title": "TITLE-TEST-ONE",
		},
		**fields,
	)


def loaded(row):
	"""What Frappe's save has in hand at `before_validate` for a stored record: the document, and the stored row
	it read in `check_if_latest` (`load_doc_before_save`)."""
	doc = Doc(dict(row))
	doc._doc_before_save = Doc(dict(row))
	return doc


# ---- the paths, each as it hands the stored document, changed, to Frappe's save ------------------------------
def by_the_form(row, **changes):
	# frappe.desk.form.save.savedocs: frappe.get_doc(json.loads(doc)), the whole record as the browser sends it
	doc = Doc(dict(row, **changes))
	doc._doc_before_save = Doc(dict(row))
	return doc


def by_rest_update(row, **changes):
	# PUT /api/resource/Batch AMB/<name>: frappe.get_doc(doctype, name), doc.update(data), doc.save()
	doc = loaded(row)
	doc.update(dict(changes))
	return doc


def by_set_value(row, **changes):
	# frappe.client.set_value: frappe.get_doc, doc.update({field: value}), doc.save()
	doc = loaded(row)
	for fieldname, value in changes.items():
		doc.update({fieldname: value})
	return doc


def by_a_data_import_update(row, **changes):
	# frappe/core/doctype/data_import/importer.py update_record: frappe.get_doc, doc.update(row), doc.save()
	doc = loaded(row)
	doc.update(dict(changes))
	doc.flags.updater_reference = {
		"doctype": "Data Import",
		"docname": "DI-TEST-1",
		"label": "via Data Import",
	}
	return doc


PATHS = (by_the_form, by_rest_update, by_set_value, by_a_data_import_update)


def saved(doc):
	"""Frappe runs the hook at `before_validate` of the save."""
	bam.batch_amb_lot_work_order(doc, "before_validate")
	return doc


def site(existing_lot=None, **kw):
	return Site(
		work_orders={**work_order(name=OLD_WO), **work_order(name=NEW_WO)}, existing_lot=existing_lot, **kw
	)


class TestARePointIsJudged(unittest.TestCase):
	def test_refused_when_another_lot_has_that_work_order_by_every_path(self):
		for path in PATHS:
			for fieldname in ("work_order_ref", "work_order"):
				with self.subTest(path=path.__name__, field=fieldname), site(existing_lot=HELD) as s:
					with self.assertRaises(Refused):
						saved(path(stored(), **{fieldname: NEW_WO}))
					self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(NEW_WO, HELD),))
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": ALREADY_TITLE})
					# the save's order (second read, finding 1): its own row (Frappe's, before the hook), then the
					# Work Order's row, then the look under lock; NO series row
					self.assertEqual(s.events, [NEW_WO_LOCK, LOOK])

	def test_allowed_when_no_other_lot_has_it(self):
		for path in PATHS:
			with self.subTest(path=path.__name__), site() as s:
				doc = saved(path(stored(), work_order_ref=NEW_WO))
				s.f.throw.assert_not_called()
				self.assertEqual(doc.work_order_ref, NEW_WO)
				self.assertEqual(s.events, [NEW_WO_LOCK, LOOK])

	def test_the_look_leaves_the_record_itself_out(self):
		# the look under lock still reads (and locks) the record itself, and does not count it
		with site(existing_lot=OWN) as s:
			saved(by_rest_update(stored(work_order=NEW_WO), work_order_ref=NEW_WO))
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [NEW_WO_LOCK, LOOK])

	def test_the_older_field_only(self):
		with site(existing_lot=HELD) as s, self.assertRaises(Refused):
			saved(by_set_value(stored(), work_order=NEW_WO))
		self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(NEW_WO, HELD),))

	def test_a_record_with_no_level_counts_as_a_lot(self):
		for level in (None, ""):
			with self.subTest(level=level), site(existing_lot=HELD), self.assertRaises(Refused):
				saved(by_rest_update(stored(custom_batch_level=level), work_order_ref=NEW_WO))

	def test_a_record_that_becomes_a_lot_is_judged_on_every_work_order_it_names(self):
		row = stored(custom_batch_level="2", parent_batch_amb=None, work_order_ref=NEW_WO)
		with site(existing_lot=HELD) as s, self.assertRaises(Refused):
			saved(by_rest_update(row, custom_batch_level="1"))
		self.assertEqual(s.f.throw.call_args.args, (ALREADY.format(NEW_WO, HELD),))

	def test_the_lot_is_named_only_to_who_may_read_it(self):
		with site(existing_lot=HELD, unreadable={HELD}) as s, self.assertRaises(Refused):
			saved(by_rest_update(stored(), work_order_ref=NEW_WO))
		self.assertEqual(
			s.f.throw.call_args.args,
			(f"Work Order {NEW_WO} already has a Lot, so no second Lot is created for it.",),
		)


class TestWhatIsNotJudged(unittest.TestCase):
	def test_a_save_that_changes_neither_field_locks_nothing(self):
		# an approval, a hold, a weighing, a label: nothing read, nothing locked, also beside another Lot of the
		# same Work Order (a state from before this rule is not refused at every save)
		for path in PATHS:
			with self.subTest(path=path.__name__), site(existing_lot=HELD) as s:
				saved(path(stored(), title="TITLE-TEST-ONE-B", batch_id="X"))
				s.f.throw.assert_not_called()
				self.assertEqual(s.events, [])
				s.f.db.sql.assert_not_called()

	def test_emptying_a_field_points_to_nothing(self):
		with site(existing_lot=HELD) as s:
			saved(by_rest_update(stored(work_order=OLD_WO), work_order=None))
		self.assertEqual(s.events, [])

	def test_a_sub_lot_is_not_judged_by_this_rule(self):
		with mock.patch.object(bam, "carry_lots_work_order"), site(existing_lot=HELD) as s:
			saved(
				by_rest_update(
					stored(custom_batch_level="2", parent_batch_amb="LOT-X"), work_order_ref=NEW_WO
				)
			)
		self.assertEqual(s.events, [])

	def test_an_insert_is_not_judged_here(self):
		with site(existing_lot=HELD) as s:
			doc = Doc(
				{"doctype": "Batch AMB", "__islocal": 1, "custom_batch_level": "1", "work_order_ref": NEW_WO}
			)
			saved(doc)
		self.assertEqual(s.events, [])

	def test_the_migration_mark_exempts_it(self):
		with site(existing_lot=HELD) as s:
			doc = by_rest_update(stored(), work_order_ref=NEW_WO)
			doc.flags[bam.MIGRATED_LOT_FLAG] = True
			saved(doc)
		s.f.throw.assert_not_called()
		self.assertEqual(s.events, [])

	def test_a_request_cannot_send_the_mark(self):
		with site(existing_lot=HELD), self.assertRaises(Refused):
			saved(by_rest_update(stored(), work_order_ref=NEW_WO, flags={bam.MIGRATED_LOT_FLAG: 1}))


class TestWhenTheDatabaseRefuses(unittest.TestCase):
	def outcome(self, plain=None, error=DEADLOCK, kind=CONFLICT, real_throw=False):
		with site() as s:
			s.f.QueryDeadlockError, s.f.QueryTimeoutError = CONFLICT, TIMEOUT
			if real_throw:
				s.f.local = real_frappe.local
				s.f.throw.side_effect = real_frappe.throw
			as_it_is = s.f.db.sql.side_effect
			plain_reads = []

			def sql(query, values=None, **kw):
				if "FOR UPDATE" in query and "`tabBatch AMB`" in query:
					if real_throw:  # the refused statement leaves a message first
						real_frappe.local.message_log.append(real_frappe._dict(SAID_BY_THE_REFUSED_STATEMENT))
					raise as_frappe_raises(error, kind)
				if "FOR UPDATE" not in query and "`tabBatch AMB`" in query:
					plain_reads.append((query, values))
					return [[plain]] if plain else []
				return as_it_is(query, values, **kw)

			s.f.db.sql.side_effect = sql
			try:
				saved(by_rest_update(stored(), work_order_ref=NEW_WO))
			except Exception as raised:
				return s, raised, plain_reads
		return s, None, plain_reads

	def test_no_lot_seen_the_saves_own_sentence(self):
		# second read, finding 5: not the insert's sentence of B.3 ("No record was created", "press again")
		s, raised, plain_reads = self.outcome()
		self.assertIsInstance(raised, Refused)
		s.f.throw.assert_called_once_with(SAVE_AGAIN, title=NOT_SAVED)
		self.assertNotEqual(SAVE_AGAIN, PRESS_AGAIN)
		# TASKS-448 item C.1 (decision 578): no plain look after the refusal
		self.assertEqual(plain_reads, [])

	def test_with_frappes_real_throw_http_417_and_one_message(self):
		kept = {key: getattr(real_frappe.local, key, None) for key in ("message_log", "flags", "lang")}
		real_frappe.local.message_log = [real_frappe._dict(EARLIER)]
		real_frappe.local.flags, real_frappe.local.lang = real_frappe._dict(), "en"
		try:
			with (
				mock.patch("frappe.utils.messages._", side_effect=lambda text, *a, **k: text),
				mock.patch("frappe.utils.html_utils.clean_html", side_effect=lambda text: text),
			):
				_s, raised, _plain = self.outcome(real_throw=True)
			self.assertIsInstance(raised, real_frappe.ValidationError)
			self.assertEqual((raised.http_status_code, str(raised)), (417, SAVE_AGAIN))
			log = real_frappe.local.message_log
			self.assertEqual([entry.get("message") for entry in log], [EARLIER["message"], SAVE_AGAIN])
			self.assertEqual(log[-1].get("title"), NOT_SAVED)
		finally:
			for key, value in kept.items():
				setattr(real_frappe.local, key, value)

	def test_the_sentence_and_its_title_in_spanish(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		for text in (SAVE_AGAIN, NOT_SAVED):
			self.assertIn(text, shipped)
			self.assertNotEqual(shipped[text], text)

	def test_a_lot_a_plain_look_would_see_is_not_named(self):
		# TASKS-448 item C.1 (decision 578): until then it was named here. Measured on the scratch site (TASKS-446
		# delta run, case d) such a name can be stale: a Lot that another save is moving away at that moment
		s, raised, plain = self.outcome(plain=HELD)
		self.assertIsInstance(raised, Refused)
		s.f.throw.assert_called_once_with(SAVE_AGAIN, title=NOT_SAVED)
		self.assertEqual(plain, [])

	def test_a_lock_wait_that_ran_out_is_handed_on(self):
		_s, raised, plain = self.outcome(error=(1205, "Lock wait timeout exceeded"), kind=TIMEOUT)
		self.assertIsInstance(raised, TIMEOUT)
		self.assertEqual(plain, [])


class TestCreateWorkOrderFromBatch(unittest.TestCase):
	def test_re_pointing_its_own_lot_still_works(self):
		with site(existing_lot=None) as s:
			lot = loaded(
				stored(
					item_to_manufacture="ITEM-TEST-A",
					planned_qty=10,
					batch_quantity=None,
					bom_template=None,
					production_start_date=None,
					company="TEST CO",
				)
			)
			lot.save = lambda: saved(lot)
			new_wo = mock.Mock()
			new_wo.name = NEW_WO
			s.f.get_doc.side_effect = lambda doctype, name: lot
			s.f.new_doc.side_effect = lambda doctype: new_wo
			out = bam.create_work_order_from_batch(OWN)
		self.assertEqual(out["success"], True, out)
		self.assertEqual((out["work_order"], lot.work_order_ref), (NEW_WO, NEW_WO))
		new_wo.insert.assert_called_once()
		self.assertEqual(s.events, [NEW_WO_LOCK, LOOK])

	def test_a_lot_already_holding_it_is_refused_as_before_by_the_message(self):
		with site(existing_lot=HELD) as s:
			lot = loaded(
				stored(
					item_to_manufacture="ITEM-TEST-A",
					planned_qty=10,
					batch_quantity=None,
					bom_template=None,
					production_start_date=None,
					company="TEST CO",
				)
			)
			lot.save = lambda: saved(lot)
			new_wo = mock.Mock()
			new_wo.name = NEW_WO
			s.f.get_doc.side_effect = lambda doctype, name: lot
			s.f.new_doc.side_effect = lambda doctype: new_wo
			out = bam.create_work_order_from_batch(OWN)
		self.assertEqual(out["success"], False)


def field(fieldname):
	(df,) = [
		df
		for df in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		if df["fieldname"] == fieldname
	]
	return df


class TestNoCopy(unittest.TestCase):
	def test_both_fields_are_no_copy_in_the_doctype_json(self):
		for fieldname in ("work_order_ref", "work_order"):
			with self.subTest(field=fieldname):
				self.assertEqual(field(fieldname)["no_copy"], 1)

	def test_no_fixture_row_overrides_it(self):
		for fixture in ("custom_field.json", "property_setter.json"):
			rows = json.loads((APP / "fixtures" / fixture).read_text(encoding="utf-8"))
			for row in rows:
				if (row.get("dt") or row.get("doc_type")) != "Batch AMB":
					continue
				self.assertNotIn(
					row.get("fieldname") or row.get("field_name"), ("work_order_ref", "work_order")
				)

	def test_duplicate_batch_on_the_server_is_unchanged(self):
		# Frappe's server `copy_doc` ignores `no_copy` by default (`ignore_no_copy=True`); "Duplicate Batch" empties
		# both fields itself, as before
		import inspect

		from frappe.model.document import copy_doc

		self.assertIs(inspect.signature(copy_doc).parameters["ignore_no_copy"].default, True)
		code = inspect.getsource(bam.duplicate_batch)
		self.assertIn("new_batch.work_order_ref = None", code)
		self.assertIn("new_batch.work_order = None", code)
		self.assertIn("frappe.copy_doc(source_batch)", code)


DESK_COPY = r"""
const fs = require("fs"), vm = require("vm");
const [source, fields, doc] = [process.argv[1], JSON.parse(process.argv[2]), JSON.parse(process.argv[3])];
const docfields = {};
for (const df of fields) docfields[df.fieldname] = df;
const frappe = {
  provide: () => {},
  model: { table_fields: ["Table", "Table MultiSelect"] },
  meta: { get_docfield: (doctype, key) => docfields[key] },
  session: { user: "test-clerk" },
  defaults: {}, boot: {}, utils: {}, ui: {}, route_options: null,
};
const ctx = { frappe, $: { extend: Object.assign }, cint: (v) => parseInt(v) || 0, cur_frm: null, console };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(source, "utf8"), ctx);
// Frappe's own `get_new_doc` needs the router and the defaults of a booted desk: the new document is a stub here
frappe.model.get_new_doc = (doctype) => ({ doctype, name: "new-batch-amb-1" });
process.stdout.write(JSON.stringify(frappe.model.copy_doc(doc)));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
@unittest.skipUnless(FRAPPE_COPY_JS.exists(), "Frappe's desk script is not on this path")
class TestTheDesksOwnDuplicate(unittest.TestCase):
	def copy(self, fields, doc):
		p = subprocess.run(
			["node", "-e", DESK_COPY, str(FRAPPE_COPY_JS), json.dumps(fields), json.dumps(doc)],
			capture_output=True,
			text=True,
			timeout=60,
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout)

	def test_a_lot_copied_by_the_desk_carries_no_work_order(self):
		fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		lot = stored(work_order=OLD_WO, item_to_manufacture="ITEM-TEST-A")
		copy = self.copy(fields, lot)
		self.assertNotIn("work_order_ref", copy)
		self.assertNotIn("work_order", copy)
		self.assertEqual((copy["item_to_manufacture"], copy["custom_batch_level"]), ("ITEM-TEST-A", "1"))
		self.assertEqual(copy["__islocal"], 1)

	def test_the_instrument_without_no_copy_it_carried_them(self):
		fields = [dict(df, no_copy=0) for df in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]]
		copy = self.copy(fields, stored(work_order=OLD_WO))
		self.assertEqual((copy["work_order_ref"], copy["work_order"]), (OLD_WO, OLD_WO))

	def test_so_its_insert_names_no_work_order_and_is_not_refused(self):
		fields = json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]
		copy = self.copy(fields, stored(work_order=OLD_WO))
		with site(existing_lot=OWN) as s:
			bam.batch_amb_before_insert(Doc(dict(copy, doctype="Batch AMB")), "before_insert")
		s.f.throw.assert_not_called()
		self.assertEqual(
			s.events, [("lock", "Series", frappes_key())]
		)  # TASKS-448 item C.3: the series row only


if __name__ == "__main__":
	unittest.main()
