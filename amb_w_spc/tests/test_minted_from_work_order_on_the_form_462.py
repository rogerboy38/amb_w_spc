# TASKS-462 (decisions 617, 619), lot app, DB-free: the field `custom_minted_from_work_order` of the DocType JSON
#
#   * item L.1 (decision 617): it stays a Link to Work Order, with `ignore_user_permissions` = 1, so a user's
#     User Permissions on Work Order do not filter or refuse the stored value of a Lot;
#
# Run: python -m unittest amb_w_spc.tests.test_minted_from_work_order_on_the_form_462   (no site needed)

import json
import pathlib
import unittest

from amb_w_spc.sfc_manufacturing.doctype.batch_amb import batch_amb as bam

LOT_JSON = pathlib.Path(bam.__file__).with_suffix(".json")
FIELD = "custom_minted_from_work_order"


def json_field(fieldname):
	(found,) = [
		f for f in json.loads(LOT_JSON.read_text(encoding="utf-8"))["fields"] if f["fieldname"] == fieldname
	]
	return found


class TestIgnoreUserPermissions(unittest.TestCase):
	def test_the_field_ignores_user_permissions(self):
		self.assertEqual(json_field(FIELD)["ignore_user_permissions"], 1)

	def test_it_stays_a_read_only_no_copy_link_to_work_order(self):
		df = json_field(FIELD)
		self.assertEqual(
			(df["fieldtype"], df["options"], df["read_only"], df["no_copy"], df["reqd"], df["hidden"]),
			("Link", "Work Order", 1, 1, 0, 0),
		)


if __name__ == "__main__":
	unittest.main()
