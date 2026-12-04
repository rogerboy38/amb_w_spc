# TASKS-448 item C.2 (decision 580), lot app, DB-free: both copy paths of a Lot carry nothing of the source's
# identity.
#
#   * the form's own Duplicate (Frappe's `frappe.model.copy_doc` in the browser) copies every field that is not
#     "no copy". The lot number had `no_copy` 0 in the DocType JSON, so the copy of a Lot arrived with its
#     source's number and the golden number fence refused it ("A Lot cannot be duplicated", TASKS-446 site run).
#     Now every field of a Lot's identity is "no copy" in the DocType JSON (`LOT_IDENTITY_FIELDS`), where all of them
#     are defined (no Custom Field and no Property Setter of the fixtures names them);
#   * "Duplicate Batch" of a Lot (`duplicate_batch`): Frappe's server `copy_doc` copies "no copy" fields too, so the
#     function empties them itself. It minted the copy's number from NO Work Order at its insert (the minter's
#     fallback consecutive "001", which the first Lot of the item's first Work Order of the year holds: "Golden
#     Number Collision" on the site). Now the copy gets no number at its insert; it gets one by the minter's rules
#     at the first save that names its Work Order;
#   * a Sub-lot or a Container copied either way carries its LOT's number (`_take_from_parent`), also when it is
#     marked "Migrated" and arrives with none;
#   * the fence still refuses a real duplicate number.
#
# Run: python -m unittest amb_w_spc.tests.test_both_copy_paths_of_a_lot_448   (no site needed)

import json
import shutil
import subprocess
import unittest
from unittest import mock

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_child_copy_is_a_sibling_427 import LOT_NUMBER, SavingWorld, tree
from amb_w_spc.tests.test_lot_quality import Refused
from amb_w_spc.tests.test_work_order_at_a_save_446 import APP, DESK_COPY, FRAPPE_COPY_JS, LOT_JSON

FIELDS = {df["fieldname"]: df for df in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"]}
IDENTITY = (
	"custom_golden_number",
	"custom_generated_batch_name",
	"custom_product_family",
	"custom_subfamily",
	"custom_consecutive",
	"batch_id",
	"title",
	# second read, finding 4: where this record came from (the legacy lot record, the Stock Entry that made it)
	"lote_amb_reference",
	"stock_entry_reference",
	# TASKS-461 item K.2: the Work Order the number was minted from
	"custom_minted_from_work_order",
)
WORK_ORDER = ("work_order_ref", "work_order")
FRESH_WO = "WO-TEST-04299"  # an invented Work Order no Lot names; the minter takes "042" from its last part


def projection(on):
	return mock.patch("amb_w_spc.sfc_manufacturing.batch_projection.is_projection_enabled", return_value=on)


class TestTheFieldsAreNoCopy(unittest.TestCase):
	def test_every_identity_field_and_both_work_order_fields_in_the_doctype_json(self):
		self.assertEqual(bam.LOT_IDENTITY_FIELDS, IDENTITY)
		for fieldname in (*IDENTITY, *WORK_ORDER):
			with self.subTest(fieldname=fieldname):
				self.assertEqual(FIELDS[fieldname].get("no_copy"), 1)
		self.assertEqual(json.loads(LOT_JSON.read_text(encoding="utf-8")).get("custom"), 0)

	def test_no_fixture_defines_or_overrides_them(self):
		for fixture in ("custom_field.json", "property_setter.json"):
			for row in json.loads((APP / "fixtures" / fixture).read_text(encoding="utf-8")):
				if (row.get("dt") or row.get("doc_type")) == "Batch AMB":
					self.assertNotIn(row.get("fieldname") or row.get("field_name"), (*IDENTITY, *WORK_ORDER))

	def test_the_flag_text_the_minter_reads_is_the_constant(self):
		import inspect

		for fn in (bam.BatchAMB.set_batch_naming, bam._run_golden_number_logic):
			self.assertIn(f'"{bam.LOT_COPY_WAITS_FOR_ITS_WORK_ORDER}"', inspect.getsource(fn), fn.__name__)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
@unittest.skipUnless(FRAPPE_COPY_JS.exists(), "Frappe's desk script is not on this path")
class TestTheFormsOwnDuplicate(unittest.TestCase):
	def copy(self, doc):
		p = subprocess.run(
			[
				"node",
				"-e",
				DESK_COPY,
				str(FRAPPE_COPY_JS),
				json.dumps(list(FIELDS.values())),
				json.dumps(doc),
			],
			capture_output=True,
			text=True,
			timeout=60,
		)
		self.assertEqual(p.returncode, 0, p.stderr)
		return json.loads(p.stdout)

	def source(self, level, **more):
		return dict(
			{
				"doctype": "Batch AMB",
				"name": "LOT-TEST-SOURCE",
				"custom_batch_level": level,
				"item_to_manufacture": "ITEM-TEST-A",
				"custom_golden_number": "9999999901",
				"custom_generated_batch_name": "9999999901",
				"custom_product_family": "99",
				"custom_subfamily": "99",
				"custom_consecutive": "999",
				"batch_id": "9999999901",
				"title": "9999999901",
				"work_order_ref": "WO-TEST-OLD",
				"work_order": "WO-TEST-OLD",
				"lote_amb_reference": "LEGACY-TEST-1",
				"stock_entry_reference": "STE-TEST-1",
			},
			**more,
		)

	def test_a_lot_a_sub_lot_and_a_container_carry_no_identity_and_no_work_order(self):
		for level in ("1", "2", "3"):
			with self.subTest(level=level):
				copy = self.copy(self.source(level, parent_batch_amb=None if level == "1" else "LOT-TEST-P"))
				for fieldname in (*IDENTITY, *WORK_ORDER):
					self.assertNotIn(fieldname, copy)
				self.assertEqual(copy["item_to_manufacture"], "ITEM-TEST-A")  # the rest is copied

	def test_the_instrument_with_no_copy_0_the_number_was_copied(self):
		fields = [dict(df, no_copy=0) for df in FIELDS.values()]
		p = subprocess.run(
			["node", "-e", DESK_COPY, str(FRAPPE_COPY_JS), json.dumps(fields), json.dumps(self.source("1"))],
			capture_output=True,
			text=True,
			timeout=60,
		)
		self.assertEqual(json.loads(p.stdout)["custom_golden_number"], "9999999901")


class TestTheFormsCopyOfALotSaves(unittest.TestCase):
	"""The desk copy of a Lot arrives with no number: given a fresh Work Order, the minter mints from it and the
	fence finds no holder; the number is not the source's."""

	def test_minted_from_the_fresh_work_order(self):
		from amb_w_spc.sfc_manufacturing import golden_number as gn
		from amb_w_spc.tests.test_fence_and_index_427 import new_lot, site

		# invented: item "9999", mint year "99", plant "9". FALLBACK: what the minter makes with no Work Order (held
		# by another Lot); the fresh Work Order's counter gives "042", and with the projection on the next free
		# number (here a stand-in)
		fallback = "9999001999"
		for on, expected in ((False, "9999042999"), (True, "9999999903")):
			with (
				self.subTest(projection=on),
				site(held=(fallback,)) as f,
				projection(on),  # after `site`, which sets the switch off
				mock.patch.object(gn, "mint_year_yy", lambda: "99"),
			):
				doc = new_lot(
					item_to_manufacture="9999",
					production_plant_name="9",
					work_order_ref=FRESH_WO,
					custom_golden_number=None,  # the desk copy arrives with none ("no copy")
				)
				with mock.patch(
					"amb_w_spc.sfc_manufacturing.golden_number.generate_golden_number",
					return_value="9999999903",
				):
					doc.set_batch_naming()
				f.throw.assert_not_called()
				self.assertEqual(doc.custom_golden_number, expected)
				self.assertNotEqual(doc.custom_golden_number, fallback)

	def test_the_fence_still_refuses_a_real_duplicate_number(self):
		from amb_w_spc.tests.test_fence_and_index_427 import HELD, HOLDER, new_lot, site

		doc = new_lot(item_to_manufacture="9907", custom_golden_number=HELD)  # sent by a file or the API
		with site() as f, self.assertRaises(Refused):
			doc.set_batch_naming()
		self.assertIn(HOLDER, f.throw.call_args.args[0])
		self.assertEqual(f.throw.call_args.kwargs, {"title": "A Lot cannot be duplicated"})


class TestDuplicateBatchOfALot(unittest.TestCase):
	def copy_of_the_lot(self, on=False):
		lots = tree()
		lots[0].update(batch_id="9999999903", title="9999999903", work_order="WO-TEST-001")
		with projection(on), SavingWorld(*lots) as world:
			name = bam.duplicate_batch("LOT-1")
			return world.lots[name], world

	def test_the_copy_carries_nothing_of_the_sources_identity_and_no_number_at_its_insert(self):
		for on in (False, True):
			with self.subTest(projection=on):
				made, world = self.copy_of_the_lot(on)
				for fieldname in (*IDENTITY, *WORK_ORDER):
					self.assertIsNone(made.get(fieldname), fieldname)
				self.assertEqual((made["custom_batch_level"], made["item_to_manufacture"]), ("1", "9907"))
				self.assertEqual(made["quality_status"], "Pending")
				world.f.throw.assert_not_called()
				self.assertEqual(world.made[-1].flags, {})  # the mark is used up at the insert

	def test_a_later_save_that_names_its_work_order_mints_by_the_minters_rules(self):
		from amb_w_spc.tests.test_fence_and_index_427 import site
		from amb_w_spc.tests.test_stored_number_kept_426 import Plain

		made, _world = self.copy_of_the_lot()
		later = Plain(**dict(made, work_order_ref=FRESH_WO))  # its save, with the Work Order chosen
		later.__dict__["_before"] = None
		with projection(False), site(held=()) as f:
			bam._run_golden_number_logic(later)
		f.throw.assert_not_called()
		self.assertEqual(later.custom_golden_number[4:7], "042")  # the Work Order's counter
		self.assertEqual(later.title, later.custom_golden_number)

	def test_without_the_mark_the_minter_would_have_used_no_work_order(self):
		# the instrument: the same copy inserted without the mark mints from no Work Order ("001")
		from amb_w_spc.tests.test_fence_and_index_427 import site
		from amb_w_spc.tests.test_stored_number_kept_426 import Plain

		doc = Plain(name="LOTE-NEW", item_to_manufacture="9907", custom_batch_level="1")
		doc.__dict__["_before"] = None
		with projection(False), site(held=()) as f:
			bam._run_golden_number_logic(doc)
		f.throw.assert_not_called()
		self.assertEqual(doc.custom_golden_number[4:7], "001")
		marked = Plain(name="LOTE-NEW", item_to_manufacture="9907", custom_batch_level="1")
		marked.__dict__["_before"] = None
		marked.__dict__["flags"] = {bam.LOT_COPY_WAITS_FOR_ITS_WORK_ORDER: True}
		with projection(False), site(held=()):
			bam._run_golden_number_logic(marked)
		self.assertFalse(marked.custom_golden_number)


class TestTheControllerReadsTheMarkToo(unittest.TestCase):
	def test_set_batch_naming_mints_nothing_for_a_marked_copy_with_no_work_order(self):
		from amb_w_spc.tests.test_duplicate_lot_refused_426 import site
		from amb_w_spc.tests.test_stored_number_kept_426 import Lot

		for marked, work_order_ref in ((True, None), (False, None), (True, FRESH_WO)):
			with (
				self.subTest(marked=marked, work_order_ref=work_order_ref),
				projection(False),
				site(held=()) as f,
			):
				doc = Lot(new=True, item_to_manufacture="9907", work_order_ref=work_order_ref)
				doc.__dict__["flags"] = {bam.LOT_COPY_WAITS_FOR_ITS_WORK_ORDER: True} if marked else {}
				doc.set_batch_naming()
				f.throw.assert_not_called()
				if marked and not work_order_ref:
					self.assertIsNone(doc.custom_golden_number)
				else:
					self.assertEqual(doc.custom_golden_number[4:7], "042" if work_order_ref else "001")


class TestCopiesOfASubLotAndAContainer(unittest.TestCase):
	def test_duplicate_batch_carries_its_lots_number_its_lots_work_order_and_no_batch_id_of_the_source(self):
		lots = tree()
		with SavingWorld(*lots) as world:
			made = world.lots[bam.duplicate_batch("SUB-1")]
		self.assertEqual(made["custom_golden_number"], LOT_NUMBER)
		self.assertEqual(made["work_order_ref"], "WO-TEST-001")
		self.assertNotEqual(made.get("batch_id"), lots[1]["batch_id"])
		self.assertNotEqual(made["title"], lots[1]["title"])

	def test_the_forms_copy_takes_its_lots_number_also_when_marked_migrated(self):
		for origin in ("Native", "Migrated"):
			with self.subTest(origin=origin), SavingWorld(*tree()) as world:
				row = {
					k: v for k, v in world.lots["SUB-1"].items() if k not in (*IDENTITY, *WORK_ORDER, "name")
				}
				made = world.lots[world.new(**dict(row, custom_batch_origin=origin)).insert().name]
				self.assertEqual(made["custom_golden_number"], LOT_NUMBER)

	def test_the_forms_copy_of_a_sub_lot_takes_its_parents_links_not_its_sources(self):
		# second read, finding 4: "no copy", the two links arrive empty and are filled as for any new child
		lots = tree()
		with SavingWorld(*lots) as world:
			made = world.forms_duplicate("SUB-1")
		self.assertEqual(lots[1]["stock_entry_reference"], "STE-TEST-1")  # the source's own
		self.assertEqual(made["lote_amb_reference"], lots[0]["lote_amb_reference"])  # its Lot's
		self.assertIsNone(made.get("stock_entry_reference"))  # its Lot has none

	def test_a_migrated_child_that_arrives_with_a_number_keeps_it(self):
		with SavingWorld(*tree()) as world:
			row = {
				k: v
				for k, v in world.lots["SUB-1"].items()
				if k not in (*WORK_ORDER, "name", "title", "batch_id")
			}
			made = world.lots[
				world.new(**dict(row, custom_batch_origin="Migrated", custom_golden_number="9999999902"))
				.insert()
				.name
			]
		self.assertEqual(made["custom_golden_number"], "9999999902")


if __name__ == "__main__":
	unittest.main()
