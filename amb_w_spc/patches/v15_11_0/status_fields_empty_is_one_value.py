"""TASKS-427 item A.9.2 (decision 471): ONE stored value for "none" in the two status Selects of a lot record,
`status_source` and `certificate_status`: the empty string (`lot_quality.EMPTY_AS_STORED`). This patch normalises
the rows a site already holds: every Batch AMB row where one of the two is NULL gets the empty string there.

How the two came to be stored both ways: the framework gives such a Select the empty string at an insert, and
stores None as NULL at every later save; the writer of the status set None when a certificate was withdrawn; a
record made by an import got no default at all (site run of TASKS-426, defect 5).

The count, read-only, that says what this patch will write on a site (`COUNT_QUERY`):

    SELECT COUNT(*) AS lot_records,
           SUM(status_source IS NULL) AS status_source_null,
           SUM(certificate_status IS NULL) AS certificate_status_null
    FROM `tabBatch AMB`;

`execute` runs exactly this query FIRST and prints its one row, before anything is written; the two numbers it
gives decide what is written (review of TASKS-427, finding 17: before, the patch counted with a query of its own
per field and this one was only documented). On a site where one of the two columns is absent the query cannot
run: that is printed, and a column that is there is counted for itself.

What it writes: for each of the two fields, ONE statement, `UPDATE ... SET <field> = '' WHERE <field> IS NULL`, and
only when the count for that field is not 0. A direct column write: no document event, no history row, no Version
row, and `modified` / `modified_by` are left as they are (nothing a user did changed). It touches no other column
and no row whose value is not NULL. To every reader of this app the two values already meant the same
(`lot_quality._norm`), so no status, no source and no release changes.

Idempotent: a second run counts 0 and writes nothing. Safe on a site without the fields (a lot app older than
TASKS-384): the field is reported "absent" and nothing is written.

Where it runs: `patches.txt` of this app has no section headers, so Frappe runs every line BEFORE the DocType sync
of migrate (pre_model_sync). That is the right place here: the two columns exist since TASKS-384, and on a site
that does not have them yet the older patch v15_9_0, which runs before this one in the same migrate, reloads
Batch AMB and so creates them (as NULL on every row, which this patch then makes the empty string)."""

import frappe

from amb_w_spc.sfc_manufacturing.lot_quality import DOCTYPE, EMPTY_AS_STORED

FIELDS = tuple(EMPTY_AS_STORED)
COUNT_QUERY = """SELECT COUNT(*) AS lot_records,
       SUM(status_source IS NULL) AS status_source_null,
       SUM(certificate_status IS NULL) AS certificate_status_null
FROM `tabBatch AMB`"""


def execute():
	counted = count()
	if counted is None:
		print(f"{DOCTYPE}: count query not run (a status column is absent)")
	else:
		print(
			"{}: count query: {}".format(
				DOCTYPE, ", ".join(f"{key} = {value}" for key, value in counted.items())
			)
		)
	results = normalise(counted)
	for fieldname, state in results:
		print(f"{DOCTYPE}.{fieldname}: {state}")
	return results


def count():
	"""-> the one row of `COUNT_QUERY` as {"lot_records", "status_source_null", "certificate_status_null"}
	(integers; an empty table gives 0 for each), or None on a site where one of the two columns is absent.
	A read: nothing is written."""
	if not all(frappe.db.has_column(DOCTYPE, fieldname) for fieldname in FIELDS):
		return None
	row = frappe.db.sql(COUNT_QUERY, as_dict=True)[0]
	return {key: int(row.get(key) or 0) for key in ("lot_records", *(f"{f}_null" for f in FIELDS))}


def normalise(counted=None):
	"""`counted`: the row of `count()`; without it each column that is there is counted for itself.
	-> [(fieldname, "absent" | "0 rows with NULL: nothing written" | "<n> rows: NULL made the empty string")]"""
	results = []
	for fieldname in FIELDS:
		if not frappe.db.has_column(DOCTYPE, fieldname):
			results.append((fieldname, "absent"))
			continue
		if counted is not None:
			count = counted[f"{fieldname}_null"]
		else:
			count = int(
				frappe.db.sql(f"SELECT COUNT(*) FROM `tab{DOCTYPE}` WHERE `{fieldname}` IS NULL")[0][0] or 0
			)
		if not count:
			results.append((fieldname, "0 rows with NULL: nothing written"))
			continue
		frappe.db.sql(f"UPDATE `tab{DOCTYPE}` SET `{fieldname}` = %s WHERE `{fieldname}` IS NULL", ("",))
		results.append((fieldname, f"{count} rows: NULL made the empty string"))
	return results
