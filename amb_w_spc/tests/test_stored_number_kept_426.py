# TASKS-426 item B (decision 450), DB-free: a stored lot number is never minted again.
#
#   * a level 1 record that HAS a golden number keeps it at every save, whatever its shape, in
#     `BatchAMB.set_batch_naming` and in its fallback mirror `_run_golden_number_logic`
#   * a number is minted only when it is empty
#   * the component fields (generated name, family, sub-family, consecutive) are filled only when empty
#   * the count behind a new number leaves the record itself out (`golden_number._max_fff`)
#   * the title is set only when it is empty, at every level; a new Sub-lot, Container or barrel record takes
#     the highest number among its siblings plus one, so two siblings never get the same title
#
# The cases are those reproduced on the scratch site for TASKS-425 (report C): V1 (the projection switch on, a
# number that is not ten digits: every save took the next number), V3 (a number in another shape), V4 (a
# ten-digit number kept while its components were rewritten).
#
# The controller's own methods run for real on a document that holds its fields in memory; `frappe` is a fake.
#
# Run: python -m unittest amb_w_spc.tests.test_stored_number_kept_426   (no site needed)

import contextlib
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing import golden_number as gn
from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import Refused, fake_frappe

SWITCH = "amb_w_spc.sfc_manufacturing.batch_projection.is_projection_enabled"
IDENTITY = (
	"custom_golden_number",
	"title",
	"custom_consecutive",
	"custom_generated_batch_name",
	"custom_product_family",
	"custom_subfamily",
)


def stored_row(fields, new=False):
	"""What `get_doc_before_save` answers: the record as stored when the save began; None for a new record."""
	return None if new else {key: fields.get(key) for key in ("custom_batch_level", "custom_golden_number")}


class Lot(bam.BatchAMB):
	"""A lot record as the controller sees one, with its fields in memory: a field never set reads None.
	Unless `new`, it is a STORED record: the stored row holds the level and the number it was made with."""

	def __init__(self, new=False, **fields):
		self.__dict__.update({"name": "LOTE-TEST-1", "custom_batch_level": "1"}, **fields)
		self.__dict__["_new"] = new
		self.__dict__["_before"] = stored_row(self.__dict__, new)

	def get_doc_before_save(self):
		return self._before

	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return None

	def is_new(self):
		return self._new

	def get_plant_code_for_batch(self):
		return "1"


class Plain:
	"""The same record when Frappe loads it without the controller class: only the hooks run on it."""

	def __init__(self, **fields):
		self.__dict__.update({"name": "LOTE-TEST-1", "custom_batch_level": "1"}, **fields)
		self.__dict__["_before"] = stored_row(self.__dict__)

	def __getattr__(self, name):
		if name.startswith("__"):
			raise AttributeError(name)
		return None

	def get_doc_before_save(self):
		return self._before


@contextlib.contextmanager
def site(switch=False, highest=0, siblings=()):
	"""`batch_amb` and `golden_number` over a fake frappe. `highest`: the highest consecutive every register
	answers. `siblings`: the titles the sibling read answers."""
	f = fake_frappe()

	def sql(query, values=None, **kw):
		if "SELECT title" in query:
			return [[title] for title in siblings]
		if "MAX(" in query:
			return [[highest]]
		return []

	f.db.sql.side_effect = sql
	f.db.exists.return_value = None
	f.db.get_value.return_value = None
	with contextlib.ExitStack() as stack:
		for module in (bam, gn):
			stack.enter_context(mock.patch.object(module, "frappe", f))
			stack.enter_context(mock.patch.object(module, "_", lambda s: s))
		stack.enter_context(mock.patch(SWITCH, return_value=switch))
		stack.enter_context(mock.patch.object(gn, "mint_year_yy", lambda: "26"))
		yield f


def one_save(doc):
	"""The naming and title steps of one save of a lot record, in Frappe's order: the controller's `validate`,
	the `validate` hook, the controller's `before_save` (naming, then the title), the `before_save` hook."""
	doc.set_batch_naming()
	bam.batch_amb_validate(doc)
	doc.set_batch_naming()
	doc.auto_set_title()
	bam.batch_amb_before_save(doc)


def identity(doc):
	return {fieldname: getattr(doc, fieldname) for fieldname in IDENTITY}


def v1():
	# the Work Order's last segment starts with 137; the item's code starts with letters
	return Lot(
		item_to_manufacture="ZT07-TEST",
		work_order_ref="MFG-WO-13726",
		custom_golden_number="ZT07137261",
		title="ZT07137261",
		custom_consecutive="137",
		custom_generated_batch_name="ZT07137261",
		custom_product_family="ZT",
		custom_subfamily="07",
	)


class TestAStoredNumberIsKept(unittest.TestCase):
	def test_v1_keeps_number_title_consecutive_and_generated_name_through_approval_and_withdrawal(self):
		doc = v1()
		before = identity(doc)
		# every register answers 141: the minter, asked, would give 142, then 143
		with site(switch=True, highest=141) as f:
			one_save(doc)  # the release save of the approval
			self.assertEqual(identity(doc), before)
			one_save(doc)  # the release save of the withdrawal
			self.assertEqual(identity(doc), before)
		f.db.sql.assert_not_called()  # nothing was counted, nothing was looked for
		f.throw.assert_not_called()

	def test_v1_with_the_switch_off_keeps_them_too(self):
		# switch off, the number would be derived from the Work Order and today's plant: the same record with
		# another plant on its Work Order took another number (case V5)
		doc = v1()
		doc.custom_golden_number = doc.title = doc.custom_generated_batch_name = "ZT07137262"
		before = identity(doc)
		with site(switch=False):
			one_save(doc)
		self.assertEqual(identity(doc), before)

	def test_a_number_in_another_shape_is_kept_and_nothing_is_cut_from_it(self):
		# case V3: before, "9907-LEG-26" became a derived ten-digit number at the next save
		doc = Lot(item_to_manufacture="9907", custom_golden_number="9907-LEG-26", title="its own title")
		for switch in (False, True):
			with self.subTest(switch=switch), site(switch=switch, highest=138):
				one_save(doc)
				self.assertEqual(doc.custom_golden_number, "9907-LEG-26")
				self.assertEqual(doc.title, "its own title")
				self.assertEqual(doc.custom_generated_batch_name, "9907-LEG-26")  # was empty: filled
				for fieldname in ("custom_product_family", "custom_subfamily", "custom_consecutive"):
					self.assertIsNone(getattr(doc, fieldname), fieldname)

	def test_a_record_with_a_number_and_no_item_keeps_it(self):
		doc = Lot(custom_golden_number="ZT07001261", title="ZT07001261")
		with site(switch=True, highest=144):
			one_save(doc)
		self.assertEqual((doc.custom_golden_number, doc.title), ("ZT07001261", "ZT07001261"))

	def test_the_mirror_keeps_a_stored_number_whatever_its_shape(self):
		for stored in ("ZT07137261", "9907-LEG-26", "9907140261"):
			with self.subTest(stored=stored), site(switch=True, highest=141) as f:
				doc = Plain(item_to_manufacture="ZT07-TEST", custom_golden_number=stored, title="kept")
				bam._run_golden_number_logic(doc)
				self.assertEqual((doc.custom_golden_number, doc.title), (stored, "kept"))
				f.db.sql.assert_not_called()

	def test_the_hooks_keep_it_on_a_record_loaded_without_the_controller_class(self):
		with site(switch=True, highest=141) as f:
			f.db.exists.return_value = None  # the hook then runs the mirror on the document itself
			doc = Plain(
				item_to_manufacture="ZT07-TEST", custom_golden_number="ZT07137261", title="ZT07137261"
			)
			bam.batch_amb_validate(doc)
			bam.batch_amb_before_save(doc)
		self.assertEqual((doc.custom_golden_number, doc.title), ("ZT07137261", "ZT07137261"))


class TestTheComponentFields(unittest.TestCase):
	def test_stored_components_are_not_rewritten(self):
		# case V4: a ten-digit number was kept, while consecutive and generated name were rewritten at each save
		doc = Lot(
			item_to_manufacture="9907",
			custom_golden_number="9907140261",
			title="9907140261",
			custom_consecutive="777",
			custom_generated_batch_name="OTHER-NAME",
			custom_product_family="AA",
			custom_subfamily="BB",
		)
		before = identity(doc)
		with site():
			one_save(doc)
		self.assertEqual(identity(doc), before)

	def test_empty_components_are_filled_from_a_number_in_the_minters_layout(self):
		for stored, family, subfamily in (("9907140261", "99", "07"), ("ZT07137261", "ZT", "07")):
			with self.subTest(stored=stored), site():
				doc = Lot(custom_golden_number=stored)
				doc.set_batch_naming()
				self.assertEqual(doc.custom_generated_batch_name, stored)
				self.assertEqual((doc.custom_product_family, doc.custom_subfamily), (family, subfamily))
				self.assertEqual(doc.custom_consecutive, stored[4:7])

	def test_only_the_empty_ones_are_filled(self):
		doc = Plain(custom_golden_number="9907140261", custom_consecutive="777")
		bam._apply_golden_decomposition(doc, "9907140261")
		self.assertEqual(doc.custom_consecutive, "777")
		self.assertEqual(doc.custom_generated_batch_name, "9907140261")
		self.assertEqual((doc.custom_product_family, doc.custom_subfamily), ("99", "07"))

	def test_a_migrated_record_keeps_its_stored_components(self):
		doc = Lot(
			custom_batch_origin="Migrated",
			custom_golden_number="9907140261",
			custom_consecutive="777",
			custom_generated_batch_name="OTHER-NAME",
		)
		with site():
			doc.set_batch_naming()
		self.assertEqual((doc.custom_consecutive, doc.custom_generated_batch_name), ("777", "OTHER-NAME"))
		self.assertEqual(doc.custom_golden_number, "9907140261")


class TestANewRecordStillMints(unittest.TestCase):
	def test_switch_off_the_number_is_derived_from_the_work_order(self):
		doc = Lot(new=True, item_to_manufacture="ZT07-TEST", work_order_ref="MFG-WO-13726")
		with site(switch=False):
			one_save(doc)
		self.assertEqual(
			identity(doc),
			{
				"custom_golden_number": "ZT07137261",
				"title": "ZT07137261",
				"custom_consecutive": "137",
				"custom_generated_batch_name": "ZT07137261",
				"custom_product_family": "ZT",
				"custom_subfamily": "07",
			},
		)

	def test_switch_on_the_number_is_the_next_one_and_is_minted_once(self):
		doc = Lot(new=True, item_to_manufacture="ZT07-TEST", work_order_ref="MFG-WO-13726")
		with site(switch=True, highest=141):
			one_save(doc)
			self.assertEqual(doc.custom_golden_number, "ZT07142261")
			one_save(doc)  # the next save: the number is there, it is kept
		self.assertEqual(
			(doc.custom_golden_number, doc.title, doc.custom_consecutive), ("ZT07142261",) * 2 + ("142",)
		)

	def test_a_stored_record_whose_number_is_empty_mints_too(self):
		doc = Lot(item_to_manufacture="9907", work_order_ref="MFG-WO-00526")
		with site(switch=False):
			one_save(doc)
		self.assertEqual((doc.custom_golden_number, doc.title), ("9907005261", "9907005261"))

	def test_no_item_no_number(self):
		# case N3
		doc = Lot(title="LOTE-TEST-1")
		with site(switch=True, highest=141):
			one_save(doc)
		self.assertIsNone(doc.custom_golden_number)
		self.assertEqual(doc.title, "LOTE-TEST-1")

	def test_the_mirror_mints_only_an_empty_number_and_sets_only_an_empty_title(self):
		with site(switch=False):
			doc = Plain(item_to_manufacture="9907", work_order_ref="MFG-WO-00526")
			bam._run_golden_number_logic(doc)
			self.assertEqual((doc.custom_golden_number, doc.title), ("9907005261", "9907005261"))
			typed = Plain(item_to_manufacture="9907", work_order_ref="MFG-WO-00526", title="typed by hand")
			bam._run_golden_number_logic(typed)
			self.assertEqual((typed.custom_golden_number, typed.title), ("9907005261", "typed by hand"))


class TestTheCountLeavesTheRecordOut(unittest.TestCase):
	def test_the_lot_table_is_counted_without_the_record_the_number_is_for(self):
		with site(highest=141) as f:
			self.assertEqual(gn._max_fff("ZT07", "26", exclude_batch_amb="LOTE-TEST-1"), 141)
		lot_query, lot_values = next(c.args for c in f.db.sql.call_args_list if "tabBatch AMB" in c.args[0])
		self.assertIn("name != IFNULL(%s, '')", lot_query)
		self.assertEqual(lot_values, ("^ZT07[0-9]{3}26[0-9]$", "LOTE-TEST-1"))

	def test_with_no_record_named_every_record_is_counted(self):
		with site(highest=141) as f:
			gn.next_consecutive("ZT07", "26")
		lot_values = next(c.args[1] for c in f.db.sql.call_args_list if "tabBatch AMB" in c.args[0])
		self.assertEqual(lot_values, ("^ZT07[0-9]{3}26[0-9]$", None))

	def test_the_minter_names_the_record_to_the_count_and_to_the_collision_check(self):
		with site(highest=141) as f:
			golden = gn.generate_golden_number("ZT07-TEST", "1", "26", exclude_batch_amb="LOTE-TEST-1")
		self.assertEqual(golden, "ZT07142261")
		lot_values = next(
			c.args[1] for c in f.db.sql.call_args_list if "MAX(" in c.args[0] and "Batch AMB" in c.args[0]
		)
		self.assertEqual(lot_values[1], "LOTE-TEST-1")
		f.db.get_value.assert_called_with(
			"Batch AMB", {"custom_golden_number": "ZT07142261", "name": ["!=", "LOTE-TEST-1"]}, "name"
		)

	def test_the_controller_names_itself_when_it_mints(self):
		doc = Lot(new=True, item_to_manufacture="ZT07-TEST")
		with site(switch=True, highest=141) as f:
			doc.set_batch_naming()
		lot_values = next(
			c.args[1] for c in f.db.sql.call_args_list if "MAX(" in c.args[0] and "Batch AMB" in c.args[0]
		)
		self.assertEqual(lot_values[1], "LOTE-TEST-1")


def child(level="2", new=True, **fields):
	return Lot(
		new=new,
		**dict(
			{"name": "LOTE-CHILD", "custom_batch_level": level, "parent_batch_amb": "LOTE-TEST-1"}, **fields
		),
	)


def parent_of(f, **fields):
	f.get_doc.return_value = Plain(
		**dict({"custom_golden_number": "9907140261", "title": "9907140261"}, **fields)
	)


class TestTheTitleOnlyWhenEmpty(unittest.TestCase):
	def test_a_stored_title_of_a_lot_is_kept_and_an_empty_one_takes_the_number(self):
		with site():
			doc = Lot(custom_golden_number="9907140261", title="a title of its own")
			doc.auto_set_title()
			self.assertEqual(doc.title, "a title of its own")
			doc.title = ""
			doc.auto_set_title()
			self.assertEqual(doc.title, "9907140261")
			bare = Lot()
			bare.auto_set_title()
			self.assertEqual(bare.title, "LOTE-TEST-1")  # no number: the record's name

	def test_a_stored_title_is_not_recomputed_at_any_level(self):
		for level in ("2", "3", "4"):
			with self.subTest(level=level), site(siblings=("X-1", "X-2", "X-3")) as f:
				doc = child(level, new=False, title="9907140261-1")
				doc.auto_set_title()
				self.assertEqual(doc.title, "9907140261-1")
				f.db.sql.assert_not_called()  # the siblings are not even read
				f.get_doc.assert_not_called()

	def test_an_empty_title_of_a_stored_child_is_set(self):
		with site(siblings=("9907140261-1",)) as f:
			parent_of(f)
			doc = child("2", new=False)
			doc.auto_set_title()
		self.assertEqual(doc.title, "9907140261-2")

	def test_a_child_with_no_parent(self):
		for level in ("2", "3", "4"):
			with self.subTest(level=level), site():
				doc = child(level, parent_batch_amb=None)
				doc.auto_set_title()
				self.assertEqual(doc.title, f"LOTE-CHILD-L{level}")


class TestTwoSiblingsNeverTheSameTitle(unittest.TestCase):
	def title(self, level, siblings, **parent):
		with site(siblings=siblings) as f:
			parent_of(f, **parent)
			doc = child(level)
			doc.auto_set_title()
		return doc.title

	def test_the_first_and_the_next(self):
		self.assertEqual(self.title("2", ()), "9907140261-1")
		self.assertEqual(self.title("2", ("9907140261-1", "9907140261-2")), "9907140261-3")
		self.assertEqual(self.title("3", (), title="9907140261-2"), "9907140261-2-C001")
		self.assertEqual(self.title("3", ("9907140261-2-C001",), title="9907140261-2"), "9907140261-2-C002")
		self.assertEqual(self.title("4", ("T-C001-001",), title="T-C001"), "T-C001-002")

	def test_after_a_sibling_in_the_middle_was_deleted(self):
		# 1, 2, 3 and number 2 deleted: "number of siblings + 1" gave a second "-3"
		self.assertEqual(self.title("2", ("9907140261-1", "9907140261-3")), "9907140261-4")
		self.assertEqual(self.title("3", ("S-C001", "S-C003"), title="S"), "S-C004")

	def test_after_the_last_sibling_was_deleted_its_number_is_given_again(self):
		# no record holds "-3" any more; no stored counter exists
		self.assertEqual(self.title("2", ("9907140261-1", "9907140261-2")), "9907140261-3")

	def test_siblings_titled_under_an_older_number_of_the_parent_still_count(self):
		# the parent's number moved before this task; its two sub-lots keep their titles
		self.assertEqual(
			self.title("2", ("ZT07137261-1", "ZT07137261-2"), custom_golden_number="ZT07143261"),
			"ZT07143261-3",
		)

	def test_a_title_a_sibling_holds_is_never_taken(self):
		# a sibling retitled by hand to what would be the next title
		self.assertEqual(self.title("2", ("9907140261-1", "by hand", "9907140261-2")), "9907140261-3")
		self.assertEqual(bam._next_sibling_title("P", "2", {"P-1", "P-0002"}), "P-3")
		self.assertEqual(bam._next_sibling_title("P", "3", {"P-C001", "other-1"}), "P-C002")

	def test_two_sub_lots_made_one_after_the_other_and_one_saved_again(self):
		stored = {}  # name -> title: the sub-lots under the lot, as stored

		def save(doc):
			siblings = [title for name, title in stored.items() if name != doc.name]
			with site(siblings=siblings) as f:
				parent_of(f)
				doc.auto_set_title()
			stored[doc.name] = doc.title
			doc.__dict__["_new"] = False

		first, second = child(name="LOTE-S1"), child(name="LOTE-S2")
		save(first)
		save(second)
		self.assertEqual((first.title, second.title), ("9907140261-1", "9907140261-2"))
		save(first)  # before: "number of OTHER siblings + 1" renamed the first one "-2" here
		save(second)
		self.assertEqual((first.title, second.title), ("9907140261-1", "9907140261-2"))
		third = child(name="LOTE-S3")
		save(third)
		self.assertEqual(len({first.title, second.title, third.title}), 3)

	def test_a_new_child_that_arrives_with_a_siblings_title_gets_its_own(self):
		# the form's Duplicate copies the source's title
		with site(siblings=("9907140261-1", "9907140261-2")) as f:
			parent_of(f)
			doc = child(title="9907140261-1")
			doc.auto_set_title()
		self.assertEqual(doc.title, "9907140261-3")

	def test_a_new_child_that_arrives_with_a_title_no_sibling_holds_keeps_it(self):
		with site(siblings=("9907140261-1",)):
			doc = child(title="typed by hand")
			doc.auto_set_title()
		self.assertEqual(doc.title, "typed by hand")

	def test_the_siblings_are_read_as_committed_now(self):
		with site() as f:
			self.assertEqual(bam._sibling_titles("LOTE-TEST-1", "2", "LOTE-CHILD"), set())
		query, values = f.db.sql.call_args.args
		self.assertEqual(values, ("LOTE-TEST-1", "2", "LOTE-CHILD"))
		self.assertIn("FOR UPDATE", query)  # a plain read answers from the request's older snapshot
		self.assertIn("parent_batch_amb = %s", query)
		self.assertIn("custom_batch_level = %s", query)
		self.assertIn("name != IFNULL(%s, '')", query)


class TestNothingIsRefusedHere(unittest.TestCase):
	def test_keeping_a_number_raises_nothing(self):
		with site(switch=True, highest=141):
			try:
				one_save(v1())
			except Refused as refusal:  # pragma: no cover
				self.fail(refusal)


if __name__ == "__main__":
	unittest.main()
