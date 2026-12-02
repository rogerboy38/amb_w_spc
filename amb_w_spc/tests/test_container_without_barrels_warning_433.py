# TASKS-433 item C.2 (decision 488), lot app, DB-free: a Container saved with no barrel rows is saved, and the
# save is followed by one message that stops nothing.
#
#   * `lot_quality.warn_container_without_barrels`, the LAST `on_update` hook of the lot record: an orange
#     `frappe.msgprint`, no exception, with the letter's sentence
#   * not for a Container with a barrel row, not for another level (the letter's two exceptions)
#   * at every other save and insert, the insert of the hierarchy button and of "Duplicate Batch" included
#     (review of TASKS-433, finding 4: the first build skipped that insert, so the commonest way to make a
#     Container never warned); there the message leaves with the answer of the button's own call
#   * not at the writer's own save of a status (approval, withdrawal, hold): a choice beyond the letter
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
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_barrels_when_a_container_moves_427 import RUNNER
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import SavingWorld
from amb_w_spc.tests.test_child_rules_at_insert_426 import certified, lot
from amb_w_spc.tests.test_hierarchy_button_425 import RUNNER as BUTTON_RUNNER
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
#: the Spanish row of the sentence, word for word (review of TASKS-433, finding 11: until then only the row's
#: existence and five of its words were tested, and a changed wording passed)
WARNING_ES = (
	"Este Contenedor no tiene números de serie de barriles. Son obligatorios antes de que se mueva en "
	"inventario, se imprima en una etiqueta o sea liberado por un certificado."
)
TITLE_ES = "Barriles del contenedor"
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


ORANGE = mock.call(WARNING, title="Container barrels", indicator="orange")


def family():
	"""A Lot, its Sub-lot, and a Container of that Sub-lot that has a barrel row."""
	return [
		certified(lot("LOT-1", is_group=1)),
		certified(lot("SUB-1", "2", "LOT-1", is_group=1), source="Inherited"),
		certified(lot("CON-1", "3", "SUB-1", container_barrels=[dict(BARREL)]), source="Inherited"),
	]


class TestAtTheAppsOwnInsertToo(unittest.TestCase):
	"""Review of TASKS-433, finding 4: the letter names two exceptions (a Container that has barrels; levels 1
	and 2). The insert the app itself makes for a new Container is not one of them."""

	def test_a_container_inserted_by_insert_child_is_told_once(self):
		with site() as f:
			child = Saved(f, custom_batch_level="3", parent_batch_amb="SUB-1")
			parent = {"name": "SUB-1", "custom_batch_level": "2", "quality_status": "Pending"}
			self.assertIs(lq.insert_child(child, parent), child)
			self.assertEqual(f.msgprint.call_args_list, [ORANGE])
			f.throw.assert_not_called()
			# nothing marks that insert: the birth pass only, and that is taken down after it
			(seen,) = child.flags_seen
			self.assertEqual(list(seen), [lq.BIRTH_FLAG])
			self.assertEqual(child.flags, {})
			# the user's next save of it, still without barrels, is told again
			child.save()
			self.assertEqual(f.msgprint.call_args_list, [ORANGE, ORANGE])

	def test_a_sub_lot_inserted_there_is_not_told_nor_a_container_that_arrives_with_barrels(self):
		for fields in (
			{"custom_batch_level": "2"},
			{"custom_batch_level": "3", "container_barrels": [BARREL]},
		):
			with self.subTest(fields=fields), site() as f:
				child = Saved(f, parent_batch_amb="LOT-1", **fields)
				lq.insert_child(child, {"name": "LOT-1", "custom_batch_level": "1"})
				f.msgprint.assert_not_called()

	def test_a_copy_inserted_for_duplicate_batch_is_told(self):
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
			self.assertEqual(f.msgprint.call_args_list, [ORANGE])

	def test_a_refused_insert_leaves_no_flag_and_says_nothing(self):
		with site() as f:
			child = Saved(f, custom_batch_level="3", parent_batch_amb="SUB-1")
			child.insert = mock.Mock(side_effect=Refused("no"))
			with self.assertRaises(Refused):
				lq.insert_child(child, {"name": "SUB-1", "custom_batch_level": "2"})
			self.assertEqual(child.flags, {})
			f.msgprint.assert_not_called()

	def test_no_mark_of_an_own_insert_is_left_in_the_app(self):
		# the first build's flag is gone, not merely unused: no path can be exempted by setting it
		self.assertFalse(hasattr(lq, "OWN_INSERT_FLAG") or hasattr(lq, "_OWN_INSERT"))
		holders = sorted(
			str(path.relative_to(APP))
			for path in APP.rglob("*.py")
			if "tests" not in path.parts and "OWN_INSERT" in path.read_text(encoding="utf-8")
		)
		self.assertEqual(holders, [])
		code = inspect.getsource(lq.warn_container_without_barrels).split('"""')[2]
		self.assertEqual(code.count("return\n"), 3)  # another level, has barrels, the writer's own save
		self.assertNotIn(
			"flags",
			inspect.getsource(lq.insert_child)
			.split('"""')[2]
			.replace("child.flags.pop(BIRTH_FLAG, None)", ""),
		)


class TestTheTwoButtonsAnswersCarryIt(unittest.TestCase):
	"""The hierarchy button and "Duplicate Batch" are whitelisted calls: what `frappe.msgprint` is given during
	them is in that call's answer (`_server_messages`). Run through the functions the buttons call, with the
	hooks that hooks.py registers for the lot record, in Frappe's order."""

	def test_the_hierarchy_button_s_new_container_one_message_and_the_record_is_made(self):
		with SavingWorld(*family()) as world:
			out = bam.create_hierarchy_record("3", parent="SUB-1")
			made = world.lots[out["name"]]
			self.assertEqual(
				(out["level"], made["custom_batch_level"], made["parent_batch_amb"]), ("3", "3", "SUB-1")
			)
			self.assertFalse(made.get("container_barrels"))
			self.assertEqual(world.f.msgprint.call_args_list, [ORANGE])
			world.f.throw.assert_not_called()

	def test_the_hierarchy_button_s_new_sub_lot_no_message(self):
		with SavingWorld(*family()) as world:
			out = bam.create_hierarchy_record("2", parent="LOT-1")
			self.assertEqual(world.lots[out["name"]]["custom_batch_level"], "2")
			world.f.msgprint.assert_not_called()

	def test_duplicate_batch_of_a_container_one_message_although_the_source_has_barrels(self):
		# the copy is born without the source's barrel rows (decision 346), so it is a Container without any
		with SavingWorld(*family()) as world:
			made = world.lots[bam.duplicate_batch("CON-1")]
			self.assertEqual((made["custom_batch_level"], made["parent_batch_amb"]), ("3", "SUB-1"))
			self.assertFalse(made.get("container_barrels"))
			self.assertTrue(world.lots["CON-1"]["container_barrels"])
			self.assertEqual(world.f.msgprint.call_args_list, [ORANGE])

	def test_duplicate_batch_of_a_sub_lot_no_message(self):
		with SavingWorld(*family()) as world:
			made = world.lots[bam.duplicate_batch("SUB-1")]
			self.assertEqual(made["custom_batch_level"], "2")
			world.f.msgprint.assert_not_called()

	def test_nothing_on_the_way_takes_a_message_out_of_the_log(self):
		for fn in (
			bam.create_hierarchy_record,
			bam.create_child_batch,
			bam.duplicate_batch,
			bam.duplicate_child,
			lq.insert_copy,
			lq.insert_child,
			lq.warn_container_without_barrels,
		):
			code = inspect.getsource(fn)
			for word in ("clear_messages", "clear_last_message", "message_log", "mute_messages"):
				self.assertNotIn(word, code, fn.__name__)

	def test_the_two_calls_of_the_form_ask_the_desk_for_nothing_that_hides_the_answer_s_messages(self):
		# Frappe 16.17.5 `request.js`: the messages of an answer are shown unless the call is `silent` or an
		# error handler takes the answer; the lot form's two calls pass neither
		request = FRAPPE.joinpath("public", "js", "frappe", "request.js").read_text(encoding="utf-8")
		self.assertIn("if (messages && !opts.silent) {", request)
		self.assertIn("if (handlers.length === 0) {", request)
		script = LOT_JS.read_text(encoding="utf-8")
		duplicate = script.split("frm.add_custom_button(__('Duplicate Batch')")[1].split(
			"}, actions_group);"
		)[0]
		self.assertIn("batch_amb.duplicate_batch'", duplicate)
		create = script.split("function create_hierarchy_record(frm, dialog, state, values) {")[1].split(
			"\n}\n"
		)[0]
		self.assertIn("method: HIERARCHY_CREATE_METHOD", create)
		for call in (duplicate, create):
			for word in ("silent", "error_handlers", "error:", "api_version", "hide_msgprint"):
				self.assertNotIn(word, call)

	@unittest.skipUnless(shutil.which("node"), "node is not installed")
	def test_the_hierarchy_dialog_s_call_as_the_script_makes_it(self):
		# run under node: the options object the dialog hands to `frappe.call` for a new Container
		runner = BUTTON_RUNNER.replace(
			"out.calls.push({ method: opts.method, args: opts.args || null });",
			"out.calls.push({ method: opts.method, args: opts.args || null, options: Object.keys(opts).sort() });",
		)
		self.assertNotEqual(runner, BUTTON_RUNNER)
		cfg = {
			"doc": {"name": "LOTE-00002", "custom_batch_level": "2", "parent_batch_amb": "LOTE-00001"},
			"button": "Lot / Sub-lot / Container",
			"steps": [{"set": {"level": "3"}}, {"create": True}],
			"replies": {
				bam.__name__ + ".hierarchy_parents": {"message": [{"name": "LOTE-00002", "title": "x"}]},
				bam.__name__ + ".create_hierarchy_record": {"message": {"name": "LOTE-00003", "level": "3"}},
			},
		}
		p = subprocess.run(
			["node", "-e", runner, json.dumps(cfg), str(LOT_JS)], capture_output=True, text=True, timeout=60
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		out = json.loads(p.stdout.strip().splitlines()[-1])
		(create,) = [c for c in out["calls"] if c["method"].endswith(".create_hierarchy_record")]
		self.assertEqual(create["args"], {"level": "3", "parent": "LOTE-00002"})
		self.assertEqual(create["options"], ["args", "callback", "freeze", "freeze_message", "method"])
		# the script itself says nothing about barrels and then opens the new record
		self.assertEqual(out["msgs"], [])
		self.assertEqual(out["routes"], [["Form", "Batch AMB", "LOTE-00003"]])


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

	def test_the_spanish_wording_is_this_one_word_for_word(self):
		# the ONE Spanish row this round added in this app; the row as the file carries it, context column
		# empty (the sentence is translated wherever it is said)
		with open(ES_CSV, encoding="utf8", newline="") as f:
			rows = [line for line in csv.reader(f) if line]
		self.assertEqual([line for line in rows if line[0] == WARNING], [[WARNING, WARNING_ES, ""]])
		# what the three later refusals are about, each named in it
		for part in (
			"se mueva en inventario",
			"se imprima en una etiqueta",
			"sea liberado por un certificado",
		):
			self.assertIn(part, WARNING_ES)
		self.assertEqual(WARNING_ES.count("."), WARNING.count("."))
		raw = ES_CSV.read_text(encoding="utf8")
		self.assertEqual(raw.count(f'"{WARNING}","{WARNING_ES}",""'), 1)

	def test_the_title_s_spanish_wording_word_for_word(self):
		# the title is an older row that the refusals of TASKS-427 use too; the warning shows it, so it is pinned
		with open(ES_CSV, encoding="utf8", newline="") as f:
			rows = [line for line in csv.reader(f) if line]
		self.assertEqual(
			[line for line in rows if line[0] == "Container barrels"], [["Container barrels", TITLE_ES, ""]]
		)

	def test_the_title_is_the_one_the_refusal_uses_and_is_translated_already(self):
		with open(ES_CSV, encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertTrue(shipped.get("Container barrels"))


if __name__ == "__main__":
	unittest.main()
