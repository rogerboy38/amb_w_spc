# TASKS-428 review finding 10, DB-free: a barrel serial is never given twice within a Lot after "Split off cuñetes".
#
#   * `generate_serial_numbers` numbers the new rows of a record after the HIGHEST number already given under its
#     title (`<PREFIX>-<title>-NNN`, any prefix), read from its own rows and from the rows of every record beside it
#     (same parent): F.7 moves rows, serials unchanged, into a new sibling Container
#   * never below the old count rule: a record whose rows are 001..N numbers N+1, as before
#   * another title's serials (a longer title that starts with this one, the sibling's own serials) do not count
#   * the prefix is free text and may hold hyphens (second read finding 3): any prefix counts, anchored on the
#     title and the trailing number
#
# The real `generate_serial_numbers` runs against an in-memory record and a fake frappe.
#
# Run: python -m unittest amb_w_spc.tests.test_serials_after_a_split_428   (no site needed)

import unittest
from unittest import mock

import frappe as real_frappe

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam
from amb_w_spc.tests.test_lot_quality import Refused

TITLE = "0303001262-1-C2"
OTHER = "0303001262-1-C3"


def serial(n, title=TITLE, prefix="CTE"):
	return f"{prefix}-{title}-{n:03d}" if prefix else f"{title}-{n:03d}"


class Record(real_frappe._dict):
	"""A Batch AMB record: fields, `append`, `save`."""

	def append(self, table, row):
		self.setdefault(table, []).append(real_frappe._dict(row))

	def save(self, ignore_permissions=False):
		self.saved = True


def record(serials, name="CON-2", title=TITLE, parent="SUB-1", level="3"):
	return Record(
		name=name,
		title=title,
		custom_batch_level=level,
		parent_batch_amb=parent,
		item_to_manufacture="0303",
		default_packaging_type="CUNETE-20",
		production_plant_name="3 (Dry)",
		custom_serial_numbers="",
		container_barrels=[real_frappe._dict(barrel_serial_number=s) for s in serials],
	)


def generate(doc, siblings=None, quantity=1, prefix="CTE"):
	"""Run the real `generate_serial_numbers` on `doc`; `siblings`: {record name: [serials]} beside it.
	-> (the new serials, the fake frappe)."""
	siblings = siblings or {}
	f = mock.MagicMock(name="frappe")
	f.throw.side_effect = Refused
	f.get_doc.side_effect = lambda doctype, name: doc

	def get_all(doctype, filters=None, pluck=None, **kw):
		if doctype == "Batch AMB":
			assert filters == {"parent_batch_amb": doc.parent_batch_amb, "name": ["!=", doc.name]}, filters
			return sorted(siblings)
		assert doctype == "Container Barrels", doctype
		assert pluck == "barrel_serial_number"
		assert filters["parenttype"] == "Batch AMB"
		return [s for name in filters["parent"][1] for s in siblings[name]]

	f.get_all.side_effect = get_all
	with (
		mock.patch.object(bam, "frappe", f),
		mock.patch.object(bam, "nowdate", lambda: "2026-12-02"),
		mock.patch.object(bam, "now_datetime", lambda: "2026-12-02 10:00:00"),
	):
		out = bam.generate_serial_numbers(
			doc.name, quantity=quantity, prefix=prefix, packaging_type="CUNETE-20", tara_weight=1.5
		)
	return out["serial_numbers"], f


class TestNoSerialTwiceAfterASplit(unittest.TestCase):
	def test_a_middle_row_split_off_is_not_numbered_again_on_the_source(self):
		# 003 split off 001..004: the source keeps 001, 002, 004; the count rule would give 004 again
		source = record([serial(1), serial(2), serial(4)])
		new, _f = generate(source, siblings={"CON-3": [serial(3)]})
		self.assertEqual(new, [serial(5)])

	def test_the_last_row_split_off_is_not_numbered_again(self):
		# 004 split off: the source keeps 001..003; 004 is still in use on the sibling
		source = record([serial(1), serial(2), serial(3)])
		new, _f = generate(source, siblings={"CON-3": [serial(4)], "CON-1": [serial(1, "0303001262-1-C1")]})
		self.assertEqual(new, [serial(5)])

	def test_several_new_rows_follow_one_another(self):
		source = record([serial(1), serial(4)])
		new, _f = generate(source, siblings={"CON-3": [serial(2), serial(3)]}, quantity=3)
		self.assertEqual(new, [serial(5), serial(6), serial(7)])
		self.assertEqual(
			[r.barrel_serial_number for r in source.container_barrels][-3:], [serial(5), serial(6), serial(7)]
		)

	def test_any_prefix_and_no_prefix_count(self):
		source = record([serial(1), serial(2, prefix="BRL")])
		new, _f = generate(source, siblings={"CON-3": [serial(6, prefix=None)]})
		self.assertEqual(new, [serial(7)])


class TestAsBeforeWithoutASplit(unittest.TestCase):
	def test_rows_one_to_n_give_n_plus_one(self):
		new, _f = generate(record([serial(1), serial(2), serial(3)]), siblings={"CON-1": []})
		self.assertEqual(new, [serial(4)])

	def test_never_below_the_row_count(self):
		# rows whose serials are not of this title still count, as before
		new, _f = generate(record(["OLD-A", "OLD-B"]))
		self.assertEqual(new, [serial(3)])

	def test_a_record_with_no_parent_reads_no_sibling(self):
		new, f = generate(record([serial(1)], parent=None))
		self.assertEqual(new, [serial(2)])
		f.get_all.assert_not_called()


class TestOtherTitlesDoNotCount(unittest.TestCase):
	def test_a_longer_title_and_the_siblings_own_serials(self):
		source = record([serial(1)])
		new, _f = generate(
			source,
			siblings={
				"CON-3": [
					serial(9, OTHER),
					serial(2),
				],  # the sibling's own numbering, and the row it took from us
				"CON-20": [serial(8, TITLE + "0")],  # "...-C20" starts with "...-C2"
			},
		)
		self.assertEqual(new, [serial(3)])

	def test_the_split_off_container_numbers_under_its_own_title(self):
		# the new sibling CON-3 holds 003 of CON-2; its own next serial is under its own title
		sibling = record([serial(3)], name="CON-3", title=OTHER)
		new, _f = generate(sibling, siblings={"CON-2": [serial(1), serial(2), serial(4)]})
		self.assertEqual(new, [serial(2, OTHER)])


C1, C11 = "0303001262-1-C1", "0303001262-1-C11"


class TestAHyphenatedPrefix(unittest.TestCase):
	# second read finding 3: the dialog's "Serial Prefix" is free text; a prefix with hyphens still counts
	def test_the_last_row_split_off_under_a_hyphenated_prefix_is_not_numbered_again(self):
		# the reviewer's P7: prefix "CTE-A", rows 001..003 on the source, 004 split off to the sibling
		source = record([serial(n, prefix="CTE-A") for n in (1, 2, 3)])
		new, _f = generate(source, siblings={"CON-3": [serial(4, prefix="CTE-A")]}, prefix="CTE-A")
		self.assertEqual(new, [serial(5, prefix="CTE-A")])

	def test_any_number_of_hyphens_and_mixed_prefixes(self):
		source = record([serial(1, prefix="A-B-C"), serial(2, prefix="CTE")])
		new, _f = generate(source, siblings={"CON-3": [serial(7, prefix="X-Y-Z-W"), serial(5, prefix=None)]})
		self.assertEqual(new, [serial(8)])

	def test_a_longer_title_that_starts_with_this_one_does_not_count(self):
		# "...-C11" starts with "...-C1": its serials, under the same hyphenated prefix, are not "...-C1"'s
		source = record([serial(1, C1, prefix="CTE-A")], title=C1)
		new, _f = generate(
			source,
			siblings={"CON-11": [serial(9, C11, prefix="CTE-A"), serial(8, C11, prefix=None)]},
			prefix="CTE-A",
		)
		self.assertEqual(new, [serial(2, C1, prefix="CTE-A")])

	def test_a_shorter_title_does_not_count_for_the_longer_one(self):
		source = record([serial(1, C11, prefix="CTE-A")], name="CON-11", title=C11)
		new, _f = generate(
			source,
			siblings={"CON-1": [serial(9, C1, prefix="CTE-A"), serial(8, C1, prefix="CTE-A-1")]},
			prefix="CTE-A",
		)
		self.assertEqual(new, [serial(2, C11, prefix="CTE-A")])

	def test_the_number_must_end_the_serial_right_after_the_title(self):
		# a serial with something after the number, or a number glued to the title, is not under this title
		source = record([serial(1)])
		new, _f = generate(
			source,
			siblings={"CON-3": [f"CTE-A-{TITLE}-009-X", f"CTE-A-{TITLE}009", f"CTE-A{TITLE}-008"]},
		)
		self.assertEqual(new, [serial(2)])

	def test_the_title_is_matched_as_text(self):
		# a title holding a regular-expression character: "." is a dot, not any character
		dotted = "0303.001262-1-C2"
		source = record([serial(1, dotted)], title=dotted)
		new, _f = generate(source, siblings={"CON-3": [serial(9, "0303X001262-1-C2", prefix="CTE-A")]})
		self.assertEqual(new, [serial(2, dotted)])


if __name__ == "__main__":
	unittest.main()
