# TASKS-433 item C.2 (decision 488), lot app, DB-free: a Container saved with no barrel rows is saved, and the
# save is followed by one message that stops nothing.
#
#   * `lot_quality.warn_container_without_barrels`, the LAST `on_update` hook of the lot record: an orange
#     `frappe.msgprint`, no exception, with the letter's sentence
#   * not for a Container with a barrel row, not for another level
#   * not at the writer's own save of a status (approval, withdrawal, hold), not at `insert_child`'s insert
#     (the hierarchy button, "Duplicate Batch"); at every other insert and save, yes
#   * the lot form's script says nothing itself (the desk shows the server's message from the save's answer),
#     so it is not read twice
#
# What a browser shows and what the API answers is the run on the scratch site. Here: what the hook is given,
# what it calls, and what Frappe 16.17.5 does with such a message (read from its source).
#
# Run: python -m unittest amb_w_spc.tests.test_container_without_barrels_warning_433   (no site needed)

import csv
import inspect
import json
import pathlib
import re
import shutil
import subprocess
import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_barrels_when_a_container_moves_427 import RUNNER
from amb_w_spc.tests.test_lot_quality import Refused, fake_frappe, site
from amb_w_spc.tests.test_lot_quality_hierarchy import Fields

APP = pathlib.Path(lq.__file__).resolve().parents[1]
LOT_JS = APP / "sfc_manufacturing" / "doctype" / "batch_amb" / "batch_amb.js"
ES_CSV = APP / "translations" / "es.csv"
FRAPPE = pathlib.Path(real_frappe.__file__).resolve().parent
HOOK = "amb_w_spc.sfc_manufacturing.lot_quality.warn_container_without_barrels"
WARNING = (
	"This Container has no barrel serials. They are required before it is moved in stock, printed on a label "
	"or released by a certificate."
)
BARREL = {"barrel_serial_number": "ZT-BARREL-1"}


def container(**fields):
	return Fields(
		**dict({"name": "CON-TEST-1", "custom_batch_level": "3", "parent_batch_amb": "SUB-1"}, **fields)
	)


def said(doc, method="on_update"):
	"""-> the calls of `frappe.msgprint` the hook made for `doc`."""
	with site() as f:
		lq.warn_container_without_barrels(doc, method)
	f.throw.assert_not_called()
	return f.msgprint.call_args_list


class TestTheMessage(unittest.TestCase):
	def test_a_container_with_no_barrel_rows_one_orange_message_and_no_exception(self):
		for barrels in ({}, {"container_barrels": None}, {"container_barrels": []}):
			with self.subTest(barrels=barrels):
				(call,) = said(container(**barrels))
				self.assertEqual(call.args, (WARNING,))
				self.assertEqual(call.kwargs, {"title": "Container barrels", "indicator": "orange"})

	def test_it_is_the_letters_sentence(self):
		self.assertEqual(
			WARNING,
			"This Container has no barrel serials. They are required before it is moved in stock, "
			"printed on a label or released by a certificate.",
		)
		# one literal in the source, so that the translation is found by its text
		self.assertEqual(inspect.getsource(lq).count(WARNING), 1)

	def test_nothing_is_raised_written_or_read(self):
		doc = container()
		with site() as f:
			self.assertIsNone(lq.warn_container_without_barrels(doc, "on_update"))
		f.throw.assert_not_called()
		f.db.sql.assert_not_called()
		f.db.set_value.assert_not_called()
		f.get_all.assert_not_called()
		self.assertEqual(doc.flags, {})
		source = inspect.getsource(lq.warn_container_without_barrels).split('"""')[2]
		for word in ("raise", "throw", "raise_exception", "alert"):
			self.assertNotIn(word, source)

	def test_a_container_with_a_barrel_row_gets_none(self):
		for rows in ([BARREL], [BARREL, {"barrel_serial_number": "ZT-BARREL-2"}], [{}]):
			with self.subTest(rows=rows):
				self.assertEqual(said(container(container_barrels=rows)), [])

	def test_no_other_level_gets_it(self):
		for level in ("1", "2", "4", "", None, "30", "Container"):
			with self.subTest(level=level):
				self.assertEqual(said(container(custom_batch_level=level)), [])

	def test_the_level_may_arrive_as_a_number_or_with_spaces(self):
		for level in (3, " 3 "):
			with self.subTest(level=level):
				self.assertEqual(len(said(container(custom_batch_level=level))), 1)

	def test_an_insert_by_hand_is_a_save_like_any_other(self):
		# a hand-filled form, the API, an import: `on_update` runs after the insert too, and nothing marks it
		doc = container(name=None)
		doc.flags[lq.BIRTH_FLAG] = lq._Birth({})  # the pass `born_at_insert` leaves on every new child
		self.assertEqual(len(said(doc)), 1)

	def test_a_document_without_flags_is_told_too(self):
		doc = container()
		del doc.__dict__["flags"]
		self.assertEqual(len(said(doc)), 1)


class TestTheHook(unittest.TestCase):
	def test_it_is_the_last_on_update_hook_of_the_lot_record_and_nowhere_else(self):
		events = hooks.doc_events["Batch AMB"]
		self.assertEqual(events["on_update"][-1], HOOK)
		self.assertEqual(events["on_update"].count(HOOK), 1)
		self.assertGreater(len(events["on_update"]), 1)  # after the guard's second line and the projection
		holders = sorted(
			(doctype, event)
			for doctype, by_event in hooks.doc_events.items()
			for event, paths in by_event.items()
			if HOOK in ([paths] if isinstance(paths, str) else paths)
		)
		self.assertEqual(holders, [("Batch AMB", "on_update")])

	def test_the_path_names_the_function(self):
		module, _dot, name = HOOK.rpartition(".")
		self.assertEqual(module, lq.__name__)
		self.assertIs(getattr(lq, name), lq.warn_container_without_barrels)
		self.assertEqual(
			list(inspect.signature(lq.warn_container_without_barrels).parameters), ["doc", "method"]
		)


class Saved(Fields):
	"""A lot record as the writer and `insert_child` use one; its `save` and its `insert` run the hook where
	Frappe runs `on_update`, and note what `frappe.msgprint` was called with."""

	def __init__(self, f, **fields):
		super().__init__(**fields)
		self.f = f
		self.flags_seen = []

	def append(self, table, row):
		self.__dict__.setdefault(table, [])
		self.__dict__[table].append(row)
		return row

	def _on_update(self):
		self.flags_seen.append(dict(self.flags))
		lq.warn_container_without_barrels(self, "on_update")

	def save(self, **kw):
		self._on_update()

	def insert(self, **kw):
		self._on_update()
		return self


class TestNotAtTheWritersOwnSave(unittest.TestCase):
	def test_the_writers_pass_and_only_that_object(self):
		doc = container()
		doc.flags[lq.WRITER_FLAG] = lq._WRITER
		self.assertEqual(said(doc), [])
		for looks_like_it in (True, 1, "lot_quality_writer", object()):
			with self.subTest(flag=looks_like_it):
				doc.flags[lq.WRITER_FLAG] = looks_like_it
				self.assertEqual(len(said(doc)), 1)

	def test_a_release_save_is_a_writers_save(self):
		doc = container()
		doc.flags[lq.WRITER_FLAG] = lq._WRITER
		doc.flags[lq.RELEASE_FLAG] = lq._RELEASE
		self.assertEqual(said(doc), [])
		# the release mark without the writer's pass is nothing
		del doc.flags[lq.WRITER_FLAG]
		self.assertEqual(len(said(doc)), 1)

	def test_the_real_writer_saves_a_container_without_a_word_and_the_next_save_is_told(self):
		with site() as f:
			doc = Saved(
				f,
				name="CON-TEST-1",
				custom_batch_level="3",
				parent_batch_amb="SUB-1",
				quality_status="Pending",
				current_plant2="1 (Mix)",
				current_item_code="0227",
			)
			f.get_doc.return_value = doc
			with mock.patch.object(lq, "_history_row", return_value={"processing_action": "x"}):
				for release in (False, True):
					table = lq.LotTable()
					table.release = release
					status = "Hold" if not release else "Passed"
					self.assertTrue(table.save("CON-TEST-1", {"quality_status": status}, reason="test"))
			self.assertEqual(len(doc.flags_seen), 2)
			for seen in doc.flags_seen:
				self.assertIs(seen[lq.WRITER_FLAG], lq._WRITER)
			f.msgprint.assert_not_called()
			# the pass is gone after the writer's save: the same object, saved by a user, is told
			self.assertNotIn(lq.WRITER_FLAG, doc.flags)
			doc.container_barrels = []
			doc.save()
			f.msgprint.assert_called_once()


class TestNotAtTheAppsOwnInsert(unittest.TestCase):
	def test_insert_child_marks_its_insert_and_takes_the_mark_down(self):
		with site() as f:
			child = Saved(f, custom_batch_level="3", parent_batch_amb="SUB-1")
			parent = {"name": "SUB-1", "custom_batch_level": "2", "quality_status": "Pending"}
			self.assertIs(lq.insert_child(child, parent), child)
			(seen,) = child.flags_seen
			self.assertIs(seen[lq.OWN_INSERT_FLAG], lq._OWN_INSERT)
			f.msgprint.assert_not_called()
			self.assertNotIn(lq.OWN_INSERT_FLAG, child.flags)
			self.assertNotIn(lq.BIRTH_FLAG, child.flags)
			# the user's first save of the new Container, still without barrels: told
			child.save()
			f.msgprint.assert_called_once()

	def test_a_copy_made_by_duplicate_batch_is_such_an_insert(self):
		source = inspect.getsource(lq.insert_copy).split('"""')[2]
		self.assertIn("insert_child(", source)
		with site() as f:
			copy = Saved(
				f,
				custom_batch_level="3",
				parent_batch_amb="SUB-1",
				current_plant2="1 (Mix)",
				current_item_code="0227",
			)
			lq.insert_child(copy, {"name": "SUB-1", "custom_batch_level": "2"}, copied_from="CON-TEST-0")
			f.msgprint.assert_not_called()

	def test_the_mark_is_taken_down_when_the_insert_fails(self):
		with site() as f:
			child = Saved(f, custom_batch_level="3", parent_batch_amb="SUB-1")
			child.insert = mock.Mock(side_effect=Refused("no"))
			with self.assertRaises(Refused):
				lq.insert_child(child, {"name": "SUB-1", "custom_batch_level": "2"})
			self.assertEqual(child.flags, {})

	def test_only_that_object_is_the_mark(self):
		doc = container()
		doc.flags[lq.OWN_INSERT_FLAG] = lq._OWN_INSERT
		self.assertEqual(said(doc), [])
		for looks_like_it in (True, 1, "lot_quality_own_insert", object()):
			with self.subTest(flag=looks_like_it):
				doc.flags[lq.OWN_INSERT_FLAG] = looks_like_it
				self.assertEqual(len(said(doc)), 1)

	def test_nothing_else_in_the_app_sets_the_mark(self):
		setters = sorted(
			str(path.relative_to(APP))
			for path in APP.rglob("*.py")
			if "tests" not in path.parts and "OWN_INSERT_FLAG]" in path.read_text(encoding="utf-8")
		)
		self.assertEqual(setters, ["sfc_manufacturing/lot_quality.py"])
		self.assertEqual(inspect.getsource(lq).count("flags[OWN_INSERT_FLAG] = _OWN_INSERT"), 1)


class TestWhatFrappeDoesWithIt(unittest.TestCase):
	"""Frappe 16.17.5, read from its source: the message is in the answer of an API save, and the desk shows it
	after a save as a message (not as an error), from that same answer."""

	def read(self, *parts):
		return FRAPPE.joinpath(*parts).read_text(encoding="utf-8")

	def test_msgprint_keeps_the_indicator_and_raises_nothing_without_raise_exception(self):
		real = real_frappe.utils.messages.msgprint
		parameters = inspect.signature(real).parameters
		self.assertIs(parameters["raise_exception"].default, False)
		self.assertIs(parameters["alert"].default, False)
		source = inspect.getsource(real)
		self.assertIn("out.indicator = indicator", source)
		self.assertIn("frappe.message_log.append(out)", source)

	def test_the_answer_of_a_request_carries_the_message_log(self):
		response = self.read("utils", "response.py")
		self.assertIn('response["_server_messages"]', response)
		self.assertIn('response["messages"] = frappe.local.message_log', response)  # API v2

	def test_the_desk_shows_the_messages_of_an_answer_once(self):
		request = self.read("public", "js", "frappe", "request.js")
		self.assertIn("messages = JSON.parse(r._server_messages);", request)
		self.assertEqual(request.count("frappe.msgprint(messages);"), 1)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestTheFormScriptSaysNothingItself(unittest.TestCase):
	"""The desk shows the server's message after the save; a second one from the form script would be a second
	reading of the same sentence."""

	def run_event(self, event, doc, is_new=False):
		cfg = {"doc": doc, "is_new": is_new, "event": event}
		p = subprocess.run(
			["node", "-e", RUNNER, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout.strip().splitlines()[-1])

	def test_before_and_after_the_save_of_a_container_with_no_barrel_rows(self):
		doc = {"name": "LOTE-00003", "custom_batch_level": "3", "parent_batch_amb": "LOTE-00002"}
		for event in ("before_save", "after_save"):
			for barrels in ({}, {"container_barrels": []}):
				with self.subTest(event=event, barrels=barrels):
					out = self.run_event(event, dict(doc, **barrels))
					self.assertEqual((out["msgs"], out["thrown"]), ([], []))
					self.assertNotIn("threw", out["returned"])
					self.assertGreaterEqual(len(out["returned"]), 1)  # a handler of that event ran


class TestTheSentenceIsTheServersOnly(unittest.TestCase):
	def test_no_form_script_of_the_app_carries_it(self):
		holders = sorted(
			str(path.relative_to(APP))
			for path in APP.rglob("*.js")
			if "no barrel serials" in path.read_text(encoding="utf-8", errors="replace")
		)
		self.assertEqual(holders, [])

	def test_one_python_module_carries_it(self):
		holders = sorted(
			str(path.relative_to(APP))
			for path in APP.rglob("*.py")
			if "tests" not in path.parts and "no barrel serials" in path.read_text(encoding="utf-8")
		)
		self.assertEqual(holders, ["sfc_manufacturing/lot_quality.py"])

	def test_it_has_its_spanish_row(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			rows = [line for line in csv.reader(f) if line]
		mine = [line for line in rows if line[0] == WARNING]
		self.assertEqual(len(mine), 1)
		self.assertEqual(len(mine[0]), 3)
		spanish = mine[0][1]
		self.assertTrue(spanish and spanish != WARNING)
		self.assertEqual(re.findall(r"\{\d+\}", spanish), [])
		for word in ("Contenedor", "barriles", "inventario", "etiqueta", "certificado"):
			self.assertIn(word, spanish)

	def test_the_title_is_the_one_the_refusal_uses_and_is_translated_already(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertTrue(shipped.get("Container barrels"))


if __name__ == "__main__":
	unittest.main()
