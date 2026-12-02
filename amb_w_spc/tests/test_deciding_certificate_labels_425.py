# TASKS-425 item G.3 (decision 448), DB-free: on the lot record "Released By (type)" is "Deciding Certificate (type)"
# and "Released By" is "Deciding Certificate". Labels only: the two fields keep their names (`released_by_doctype`,
# `released_by`), their types and their place, so no column changes. English is stored; Spanish is by translation.
#
# Run: python -m unittest amb_w_spc.tests.test_deciding_certificate_labels_425   (no site needed)

import csv
import json
import pathlib
import unittest

from amb_w_spc.sfc_manufacturing import lot_quality as lq
from amb_w_spc.tests.test_lot_quality import Refused, site

APP = pathlib.Path(__file__).resolve().parents[1]
DOCTYPE_DIR = APP / "sfc_manufacturing" / "doctype" / "batch_amb"
LABELS = {"released_by_doctype": "Deciding Certificate (type)", "released_by": "Deciding Certificate"}
SPANISH = {
	"Deciding Certificate (type)": "Certificado que decide (tipo)",
	"Deciding Certificate": "Certificado que decide",
}


def fields():
	meta = json.loads((DOCTYPE_DIR / "batch_amb.json").read_text(encoding="utf-8"))
	return {f["fieldname"]: f for f in meta["fields"]}


class TestTheLabels(unittest.TestCase):
	def test_the_two_labels_on_the_lot_record(self):
		got = fields()
		self.assertEqual({name: got[name]["label"] for name in LABELS}, LABELS)

	def test_the_fields_themselves_are_as_they_were(self):
		got = fields()
		self.assertEqual(
			(got["released_by_doctype"]["fieldtype"], got["released_by_doctype"]["options"]),
			("Link", "DocType"),
		)
		self.assertEqual(
			(got["released_by"]["fieldtype"], got["released_by"]["options"]),
			("Dynamic Link", "released_by_doctype"),
		)
		for name in LABELS:
			self.assertEqual((got[name]["read_only"], got[name]["no_copy"]), (1, 1), name)

	def test_the_description_that_named_the_old_label_names_the_new_one(self):
		self.assertEqual(
			fields()["certificate_status"]["description"],
			"What the certificate named in Deciding Certificate says. Differs from Quality Status only while a "
			"hand hold is in force.",
		)

	def test_the_old_label_is_nowhere_in_the_lot_record_or_its_code(self):
		for path in (
			DOCTYPE_DIR / "batch_amb.json",
			DOCTYPE_DIR / "batch_amb.js",
			DOCTYPE_DIR / "batch_amb.py",
			APP / "sfc_manufacturing" / "lot_quality.py",
		):
			self.assertNotIn("Released By", path.read_text(encoding="utf-8"), path.name)

	def test_the_guard_names_the_fields_by_their_labels(self):
		got = fields()
		with site():
			for name in lq.GUARDED_FIELDS:
				self.assertEqual(lq._label(name), got[name]["label"], name)

	def test_a_refused_hand_change_names_the_new_label(self):
		class Doc(dict):
			flags = None  # no writer flag: a user's save
			doctype = lq.DOCTYPE
			name = "LOTE-00001"

			def is_new(self):
				return False

			# TASKS-427 item A.9.2: the guard's first line stores an empty status Select as ""
			set = dict.__setitem__

			def get_doc_before_save(self):
				return {"released_by": None}

		with site() as f, self.assertRaises(Refused):
			lq.refuse_hand_change(Doc(released_by="CERT-X"), "before_validate")
		said = " ".join(str(a) for a in f.throw.call_args.args)
		self.assertIn("Deciding Certificate: empty to CERT-X", said)
		self.assertNotIn("Released By", said)

	def test_spanish_by_translation(self):
		with open(APP / "translations" / "es.csv", encoding="utf8", newline="") as f:
			shipped = {line[0]: line[1] for line in csv.reader(f) if line}
		self.assertEqual({english: shipped.get(english) for english in SPANISH}, SPANISH)
		self.assertIn(fields()["certificate_status"]["description"], shipped)
		self.assertEqual(
			set(SPANISH.values()) & {f["label"] for f in fields().values() if f.get("label")}, set()
		)


if __name__ == "__main__":
	unittest.main()
