# TASKS-453 item F.1 (decision 600, finding A1), lot app, DB-free: A Lot stays a Lot.
#
# VM3's case (REPLY-TASKS-452): the save rules read the level SENT. A save that turned a stored Lot (level 1) into a
# level 2 record skipped D.1 (`_refuse_orphaning_re_point`), "one Work Order, one Lot" (`_refuse_second_lot_at_save`)
# and the carry; the Work Order it left had no level 1 record any more, and the look of "one Work Order, one Lot" and
# the golden number's fence (both read level 1 records only) let a new Lot of it be minted the same number again.
#
#   * the rule (`_refuse_a_lot_leaving_level_1`, first in `batch_amb_lot_work_order` at `before_validate`): a save
#     whose STORED level is 1 (or empty) and whose SENT level is not 1 is refused, by the form, a REST PUT,
#     `frappe.client.set_value` (and a Data Import that updates), each as it hands the stored document to Frappe's
#     save with Frappe's real `Document`; nothing is read, locked or written; the Lot stays the level 1 holder of
#     its Work Order and its number, so a second mint of the number and a second Lot are refused;
#   * the instrument: the same save with the rule taken out goes through, and the number is minted again;
#   * the migration mark (decision 567) exempts it; a request cannot send the mark;
#   * not judged: a sent empty level (level 1), a stored record of level 2 or more, an insert.
#
# Run: python -m unittest amb_w_spc.tests.test_a_lot_stays_a_lot_453   (no site needed)

import csv
import importlib
import inspect
import unittest
from typing import ClassVar
from unittest import mock

from frappe.model.document import Document

from amb_w_spc import hooks
from amb_w_spc.sfc_manufacturing import lot_quality
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests import test_orphaning_re_point_refused_450 as t450
from amb_w_spc.tests.test_hierarchy_button_425 import ES_CSV, Site, work_order
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_one_lock_order_446 import a_press, an_insert, deadlocks, looked, row
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import PATHS as INSERT_PATHS
from amb_w_spc.tests.test_one_lot_at_every_insert_444 import a_lot, by_rest, inserted
from amb_w_spc.tests.test_orphaning_re_point_refused_450 import (
	FROM_LEFT,
	FROM_TO,
	LEFT_WO,
	OWN,
	TO_WO,
	a_minted_lot,
)
from amb_w_spc.tests.test_work_order_at_a_save_446 import (
	by_a_data_import_update,
	by_rest_update,
	by_set_value,
	by_the_form,
)

#: the three paths of the letter, and a Data Import that updates
PATHS = (by_the_form, by_rest_update, by_set_value, by_a_data_import_update)
#: another Lot, on TO_WO, under which VM3's save puts the stored Lot
OTHER_LOT = "LOT-TEST-OTHER-2"
SENTENCE = (
	"A Lot stays a Lot. {0} is a Lot (level 1), and this save would make it level {1}. Nothing has been saved. For "
	"a Sub-lot or a Container, open the Lot it belongs under and use Create > Lot / Sub-lot / Container: that makes "
	"a new record, and {0} stays a Lot with its Work Order and its lot number."
)
SPANISH = (
	"Un Lote sigue siendo un Lote. {0} es un Lote (nivel 1), y este guardado lo pasaría al nivel {1}. No se ha "
	"guardado nada. Para un Sub-lote o un Contenedor, abra el Lote bajo el que va y use Crear > Lote / Sub-lote / "
	"Contenedor: eso crea un registro nuevo, y {0} sigue siendo un Lote con su Orden de Trabajo y su número de lote."
)
TITLE, SPANISH_TITLE = "A Lot stays a Lot", "Un Lote sigue siendo un Lote"
#: what VM3's save sends, and other changes of level of a stored Lot
VM3 = {"custom_batch_level": "2", "parent_batch_amb": OTHER_LOT, "work_order_ref": TO_WO}
CHANGES = (
	VM3,
	{"custom_batch_level": "2", "parent_batch_amb": OTHER_LOT},  # keeps its Work Order
	{"custom_batch_level": "2"},  # no parent
	{"custom_batch_level": "3", "parent_batch_amb": OTHER_LOT},
	{"custom_batch_level": "4"},
	{"custom_batch_level": 2, "parent_batch_amb": OTHER_LOT, "work_order_ref": TO_WO},  # a number in the JSON
)


def other_lot():
	return {
		"name": OTHER_LOT,
		"custom_batch_level": "1",
		"parent_batch_amb": None,
		"work_order_ref": TO_WO,
		"work_order": None,
		"custom_golden_number": FROM_TO,
	}


def a_site(world):
	"""The fake site over the lot records of `world` ({name: row}) and the two Work Orders."""
	return Site(lots=list(world.values()), work_orders={**work_order(name=LEFT_WO), **work_order(name=TO_WO)})


def a_world(**stored_fields):
	return {OWN: dict(a_minted_lot(**stored_fields)), OTHER_LOT: other_lot()}


def handler(path):
	module, _, name = path.rpartition(".")
	return getattr(importlib.import_module(module), name)


def frappes_save(doc, world):
	"""Frappe's `Document._save` of a stored record, in its order (pinned in `TestNothingIsWritten`): the
	`before_validate` hooks of hooks.py (the quality guard is not what is judged here), then the row is written
	(`db_update`: here `world`), then the `on_update` carry. A refusal leaves `world` as it was.

	A Data Import saves with `frappe.flags.in_import = True` for the whole save, as Frappe's importer sets it
	(`frappe/core/doctype/data_import/importer.py`, `Importer.before_import`); every other path with it False (second
	read of TASKS-453, finding 5)."""
	with (
		mock.patch.object(bam.frappe.flags, "in_import", by_a_data_import(doc)),
		mock.patch.object(lot_quality, "refuse_hand_change"),
	):
		for path in hooks.doc_events["Batch AMB"]["before_validate"]:
			handler(path)(doc, "before_validate")
		world[doc.name] = {key: doc.get(key) for key in world[doc.name]}
		bam.batch_amb_carry_work_order_down(doc, "on_update")


def by_a_data_import(doc):
	"""True for the record `by_a_data_import_update` hands over (the importer's `updater_reference`)."""
	return (doc.flags.get("updater_reference") or {}).get("doctype") == "Data Import"


def level_1_holders(world, work_order=None):
	"""What the golden number's fence and the look of "one Work Order, one Lot" read: level 1 records only, as their
	SQL reads them (`custom_batch_level IS NULL OR custom_batch_level IN ('', '1')`, pinned in `TestTheSecondMint`):
	a level stored as 0, false or 0.0 is NOT counted (second read of TASKS-453, finding 1), although `_level_of`
	reads it as 1."""
	return [
		name
		for name, lot in sorted(world.items())
		if stored_as_level_1(lot) and (work_order is None or bam.work_order_of(lot) == work_order)
	]


def stored_as_level_1(lot):
	level = lot.get("custom_batch_level")
	return level is None or str(level) in ("", "1")


def without_the_rule():
	return mock.patch.object(bam, "_refuse_a_lot_leaving_level_1", lambda doc: None)


class TestVM3sCaseIsRefused(unittest.TestCase):
	def test_by_every_path_nothing_read_locked_or_written(self):
		for path in PATHS:
			for change in CHANGES:
				with self.subTest(path=path.__name__, change=change):
					world = a_world()
					before = {name: dict(lot) for name, lot in world.items()}
					with a_site(world) as s, self.assertRaises(Refused):
						frappes_save(path(world[OWN], **change), world)
					self.assertEqual(
						s.f.throw.call_args.args, (SENTENCE.format(OWN, str(change["custom_batch_level"])),)
					)
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
					self.assertEqual(world, before)  # nothing written
					self.assertEqual(s.events, [])  # nothing locked
					s.f.db.sql.assert_not_called()
					s.f.db.get_value.assert_not_called()
					s.f.db.set_value.assert_not_called()

	def test_a_stored_lot_with_no_level_counts_as_a_lot(self):
		for level in (None, ""):
			for path in PATHS:
				with self.subTest(level=level, path=path.__name__):
					world = a_world(custom_batch_level=level)
					with a_site(world) as s, self.assertRaises(Refused):
						frappes_save(path(world[OWN], **VM3), world)
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
					self.assertEqual(world[OWN]["custom_batch_level"], level)

	def test_before_d1_the_save_rule_and_the_carry(self):
		# the stored Lot's number came from LEFT_WO, and TO_WO already has a Lot: F.1 is said, not D.1 nor A3
		world = a_world()
		with a_site(world) as s, self.assertRaises(Refused):
			frappes_save(by_rest_update(world[OWN], custom_batch_level="1", work_order_ref=TO_WO), world)
		self.assertNotEqual(
			s.f.throw.call_args.kwargs, {"title": TITLE}
		)  # a Lot that stays a Lot: D.1 judges
		with a_site(world) as s, self.assertRaises(Refused):
			frappes_save(by_rest_update(world[OWN], **VM3), world)
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})

	def test_the_names_are_escaped(self):
		world = a_world(name="LOT-<b>1</b>")
		world["LOT-<b>1</b>"] = world.pop(OWN)
		with a_site(world) as s, self.assertRaises(Refused):
			frappes_save(by_rest_update(world["LOT-<b>1</b>"], custom_batch_level="<i>2</i>"), world)
		self.assertEqual(
			s.f.throw.call_args.args, (SENTENCE.format("LOT-&lt;b&gt;1&lt;/b&gt;", "&lt;i&gt;2&lt;/i&gt;"),)
		)


#: second read of TASKS-453, finding 1: a level sent as a JSON number or boolean that Python reads as false, and the
#: text the sentence shows for it
FALSY_LEVELS = ((0, "0"), (False, "False"), (0.0, "0.0"))


class TestAFalsyLevelIsAChange(unittest.TestCase):
	"""Second read of TASKS-453, finding 1: a stored Lot sent with the level as JSON `0`, `false` or `0.0`. Read with
	`_level_of` (`level or "1"`) it was level 1 and went through; Frappe then stored it as it was sent (its Select
	check skips a falsy value), and the SQL of the fence and of "one Work Order, one Lot" no longer counted the Lot.
	Only None and "" are an empty level."""

	def test_by_every_path_refused_and_nothing_written(self):
		for path in PATHS:
			for sent, shown in FALSY_LEVELS:
				with self.subTest(path=path.__name__, sent=sent):
					world = a_world()
					before = {name: dict(lot) for name, lot in world.items()}
					with a_site(world) as s, self.assertRaises(Refused):
						frappes_save(path(world[OWN], custom_batch_level=sent), world)
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, shown),))
					self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})
					self.assertEqual(world, before)  # nothing written
					self.assertEqual(s.events, [])
					s.f.db.sql.assert_not_called()
					self.assertEqual(level_1_holders(world, LEFT_WO), [OWN])

	def test_with_vm3s_parent_and_work_order_too(self):
		for path in PATHS:
			for sent, shown in FALSY_LEVELS:
				with self.subTest(path=path.__name__, sent=sent):
					world = a_world()
					with a_site(world) as s, self.assertRaises(Refused):
						frappes_save(path(world[OWN], **dict(VM3, custom_batch_level=sent)), world)
					self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, shown),))

	def test_other_values_that_are_not_1(self):
		for sent, shown in ((True, "True"), ("0", "0"), (" 2 ", "2"), (2.0, "2.0"), (1.5, "1.5")):
			with self.subTest(sent=sent):
				world = a_world()
				with a_site(world) as s, self.assertRaises(Refused):
					frappes_save(by_rest_update(world[OWN], custom_batch_level=sent), world)
				self.assertEqual(s.f.throw.call_args.args, (SENTENCE.format(OWN, shown),))

	def test_only_none_an_empty_text_and_the_number_1_are_level_1(self):
		for sent in (None, "", "   ", "1", " 1 ", 1, 1.0):
			for path in PATHS:
				with self.subTest(sent=sent, path=path.__name__):
					world = a_world()
					with a_site(world) as s:
						frappes_save(path(world[OWN], custom_batch_level=sent), world)
					s.f.throw.assert_not_called()


class TestAnInsertWithAFalsyLevel(unittest.TestCase):
	"""Second read of TASKS-453, finding 1, at an insert (the same root): a new record sent with the level as 0, false
	or 0.0 was judged as a Lot (`_level_of`) and stored as sent, so no SQL look of a Lot counted it afterwards. It is
	refused at `before_insert`, before any lock and before a name is taken; None and "" keep Frappe's default."""

	def test_refused_by_every_insert_path_before_any_lock(self):
		for path in INSERT_PATHS:
			for sent, _shown in FALSY_LEVELS:
				with self.subTest(path=path.__name__, sent=sent), Site(work_orders=work_order()) as s:
					with self.assertRaises(Refused):
						inserted(a_lot(path, custom_batch_level=sent))
					self.assertEqual(s.f.throw.call_args.args, ("Choose Lot, Sub-lot or Container.",))
					self.assertEqual(s.events, [])
					s.f.db.sql.assert_not_called()

	def test_an_empty_level_or_1_is_not_refused_by_it(self):
		for path in INSERT_PATHS:
			for sent in (None, "", "1", 1):
				with self.subTest(path=path.__name__, sent=sent), Site(work_orders=work_order()) as s:
					inserted(a_lot(path, custom_batch_level=sent))
					s.f.throw.assert_not_called()

	def test_the_sentence_has_its_spanish_row(self):
		with open(ES_CSV, encoding="utf-8") as fh:
			rows = {row[0]: row[1] for row in csv.reader(fh) if row}
		self.assertEqual(rows["Choose Lot, Sub-lot or Container."], "Elija Lote, Sub-lote o Contenedor.")


class TestTheSecondMint(unittest.TestCase):
	"""After the refused save the Lot is still the level 1 holder of LEFT_WO and of its number: a new Lot of LEFT_WO is
	refused by the golden number's fence (its mint) and by "one Work Order, one Lot" (its insert). The instrument:
	without the rule the save goes through, LEFT_WO has no level 1 record, and its number is minted again."""

	def after(self, path, rule=True):
		world = a_world()
		with a_site(world):
			try:
				if rule:
					frappes_save(path(world[OWN], **VM3), world)
				else:
					with without_the_rule():
						frappes_save(path(world[OWN], **VM3), world)
			except Refused:
				pass
		return world

	def mint_for_left(self, world):
		held = tuple(world[name]["custom_golden_number"] for name in level_1_holders(world))
		return t450.TestTheLeftWorkOrderCanStillGetALot().mint(held, work_order_ref=LEFT_WO)

	def test_the_fence_and_the_look_read_level_1_records_only(self):
		level_1 = "custom_batch_level IS NULL OR custom_batch_level IN ('', '1')"
		self.assertIn(level_1, inspect.getsource(bam._enforce_l1_golden_fence))
		self.assertIn(level_1, inspect.getsource(bam._lot_of_work_order_under_lock))

	def test_with_the_rule_a_second_mint_and_a_second_lot_are_impossible(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				world = self.after(path)
				self.assertEqual(level_1_holders(world, LEFT_WO), [OWN])
				with self.assertRaises(Refused):
					self.mint_for_left(world)
				with a_site(world) as s, self.assertRaises(Refused):
					s.existing_lot = level_1_holders(world, LEFT_WO)[0]
					inserted(a_lot(by_rest, work_order_ref=LEFT_WO))

	def test_the_instrument_without_the_rule_the_number_is_minted_again(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				world = self.after(path, rule=False)
				self.assertEqual(world[OWN]["custom_batch_level"], "2")
				self.assertEqual(level_1_holders(world, LEFT_WO), [])
				again, f = self.mint_for_left(world)
				f.throw.assert_not_called()
				self.assertEqual(
					again.custom_golden_number, FROM_LEFT
				)  # the stored Lot's number, a second time


class TestTheMigrationMark(unittest.TestCase):
	def test_the_mark_exempts_it(self):
		world = a_world()
		doc = by_rest_update(world[OWN], **VM3)
		doc.flags[bam.MIGRATED_LOT_FLAG] = True
		with a_site(world) as s:
			frappes_save(doc, world)
		s.f.throw.assert_not_called()
		self.assertEqual(world[OWN]["custom_batch_level"], "2")

	def test_a_request_cannot_send_the_mark(self):
		world = a_world()
		with a_site(world) as s, self.assertRaises(Refused):
			frappes_save(by_rest_update(world[OWN], flags={bam.MIGRATED_LOT_FLAG: 1}, **VM3), world)
		self.assertEqual(s.f.throw.call_args.kwargs, {"title": TITLE})


class TestTheDataImportPath(unittest.TestCase):
	def test_saved_under_in_import_as_frappes_importer_does(self):
		for path in PATHS:
			with self.subTest(path=path.__name__):
				world, seen = a_world(), []
				rule = bam._refuse_a_lot_leaving_level_1

				def watched(doc, rule=rule, seen=seen):
					seen.append(bam.frappe.flags.in_import)
					return rule(doc)

				with a_site(world), mock.patch.object(bam, "_refuse_a_lot_leaving_level_1", watched):
					with self.assertRaises(Refused):
						frappes_save(path(world[OWN], **VM3), world)
				self.assertEqual(seen, [path is by_a_data_import_update])


class TestNotJudged(unittest.TestCase):
	def judged(self, doc):
		with a_site(a_world()) as s:
			bam._refuse_a_lot_leaving_level_1(doc)
		return s

	def test_a_sent_empty_level_is_level_1(self):
		for level in (None, "", "1", 1):
			for path in PATHS:
				with self.subTest(level=level, path=path.__name__):
					world = a_world()
					with a_site(world) as s:
						frappes_save(path(world[OWN], custom_batch_level=level), world)
					s.f.throw.assert_not_called()
					self.assertEqual(s.events, [])

	def test_a_stored_sub_lot_or_container_is_not_judged_by_this_rule(self):
		for stored_level, sent in (("2", "3"), ("2", "1"), ("3", "2"), ("2", None)):
			with self.subTest(stored=stored_level, sent=sent):
				s = self.judged(
					by_rest_update(
						a_minted_lot(custom_batch_level=stored_level, parent_batch_amb=OTHER_LOT),
						custom_batch_level=sent,
					)
				)
				s.f.throw.assert_not_called()

	def test_an_insert_is_not_judged(self):
		doc = by_the_form(a_minted_lot(), custom_batch_level="2", __islocal=1)
		doc._doc_before_save = None
		self.judged(doc).f.throw.assert_not_called()


class TestWhereItIsAsked(unittest.TestCase):
	WORLD: ClassVar[dict] = {OWN: LEFT_WO, OTHER_LOT: TO_WO}

	def test_first_in_the_hook_before_d1_the_save_rule_and_the_carry(self):
		code = inspect.getsource(bam.batch_amb_lot_work_order).split('"""')[2]
		first = code.index("_refuse_a_lot_leaving_level_1(doc)")
		self.assertLess(first, code.index("_refuse_second_lot_at_save(doc)"))
		self.assertLess(first, code.index("carry_lots_work_order(doc"))
		self.assertIn("_refuse_orphaning_re_point(doc)", inspect.getsource(bam._refuse_second_lot_at_save))
		path = "amb_w_spc.sfc_manufacturing.doctype.batch_amb.batch_amb."
		self.assertIn(path + "batch_amb_lot_work_order", hooks.doc_events["Batch AMB"]["before_validate"])

	def test_it_reads_nothing_from_the_database(self):
		body = inspect.getsource(bam._refuse_a_lot_leaving_level_1).split('"""')[2]
		self.assertNotIn("frappe.db", body)
		self.assertNotIn("for_update", body)

	def test_no_new_lock_the_refused_save_holds_its_own_row_only(self):
		world = a_world()
		with a_site(world) as s, self.assertRaises(Refused):
			frappes_save(by_rest_update(world[OWN], **VM3), world)
		save = [row(OWN), *looked(s.events, self.WORLD)]
		self.assertEqual(save, [row(OWN)])
		for wo in (LEFT_WO, TO_WO):
			with self.subTest(wo=wo):
				orders = {**work_order(name=LEFT_WO), **work_order(name=TO_WO)}
				with mock.patch("amb_w_spc.tests.test_one_lock_order_446.orders", lambda o=orders: o):
					self.assertEqual(deadlocks(save, a_press(wo, self.WORLD)), [])
					self.assertEqual(deadlocks(save, an_insert(wo, world=self.WORLD)), [])


class TestNothingIsWritten(unittest.TestCase):
	"""Frappe's own order (`Document._save`): the stored row is read under lock (`check_if_latest`), the
	`before_validate` hooks run (also under `ignore_validate`), and only then is the row written (`db_update`) and
	`on_update` run. A refusal at `before_validate` writes nothing."""

	def test_frappes_save_order(self):
		save = inspect.getsource(Document._save)
		order = [
			save.index("self.check_if_latest()"),
			save.index("self.run_before_save_methods()"),
			save.index("self.db_update()"),
			save.index("self.run_post_save_methods()"),
		]
		self.assertEqual(order, sorted(order))
		before = inspect.getsource(Document.run_before_save_methods)
		self.assertLess(before.index('self.run_method("before_validate")'), before.index("ignore_validate"))
		self.assertLess(
			before.index('self.run_method("before_validate")'), before.index('self.run_method("validate")')
		)


class TestTheWords(unittest.TestCase):
	def rows(self):
		with open(ES_CSV, encoding="utf-8", newline="") as f:
			return {row[0]: row[1] for row in csv.reader(f) if row}

	def test_the_sentence_and_its_title_in_spanish(self):
		rows = self.rows()
		self.assertEqual(rows.get(SENTENCE), SPANISH)
		self.assertEqual(rows.get(TITLE), SPANISH_TITLE)
		for placeholder in ("{0}", "{1}"):
			self.assertEqual(SENTENCE.count(placeholder), SPANISH.count(placeholder))

	def test_the_sentence_is_the_codes_and_says_nothing_was_saved(self):
		code = inspect.getsource(bam._refuse_a_lot_leaving_level_1)
		flat = "".join(part.strip().strip('"') for part in code.split("\n"))
		self.assertIn(SENTENCE, flat)
		self.assertIn("Nothing has been saved.", SENTENCE)
		self.assertIn("No se ha guardado nada.", SPANISH)


if __name__ == "__main__":
	unittest.main()
