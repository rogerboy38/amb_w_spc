# Copyright (c) 2024, AMB and contributors
# For license information, please see license.txt

import json
import random
import string
import re
from datetime import datetime

import frappe
from frappe import _
from frappe.model import naming as frappe_naming
from frappe.model.document import Document
from frappe.utils import (
    escape_html,
    flt,
    nowdate,
    now_datetime,
    get_datetime,
    getdate,
    cstr,
    get_url,
)
from frappe.utils.nestedset import NestedSet

from amb_w_spc.sfc_manufacturing import lot_quality


# ======================================================================
#  DOC_EVENTS WRAPPER FUNCTIONS (required by hooks.py doc_events)
#  These are module-level functions called by Frappe's doc_events system
#  Since doc is NestedSet at runtime (not BatchAMB), we implement
#  the required logic directly here without relying on class methods.
# ======================================================================

# -------------------------------------------------------------------------
# Helper: dual-field compatibility (same pattern as working RPC logic)
# -------------------------------------------------------------------------

def _get_field(doc, primary, alternate):
    """Get field value with dual-field compatibility."""
    val = getattr(doc, primary, None)
    if val is not None:
        return val
    return getattr(doc, alternate, None)


def _set_field(doc, field, value):
    """Safely set a field on doc."""
    setattr(doc, field, value)

# MIGCH-P1-2/DD (2026-07-14): duplicate module-level _sync_from_work_order removed here.
# Python bound the LATER def at runtime, so SP1 validation evidence belongs to the surviving def below.

MIGRATION_PROVENANCE_ACTION = "Origin: Migrated (legacy golden preserved)"


def _conflict_errors():
    """The error class of a locking read that the database REFUSED because of another request (TASKS-427 item
    A.8, decision 482), as a tuple for an `except`: `frappe.QueryDeadlockError`. Frappe 16.17.5 raises it from
    `frappe.db.sql` for two MariaDB errors and for nothing else (`database/mariadb/database.py`,
    `is_deadlocked`; `database/database.py`, `sql`):
      * 1213, deadlock: the database chose this request as the victim;
      * 1020, "record has changed since last read": with `innodb_snapshot_isolation` ON, a locking read that
        meets a row another request changed and committed after this request's first read is refused instead
        of answered.
    A lock wait that ran out (1205, `QueryTimeoutError`), a lost connection and every other database error are
    NOT in it. An empty tuple (it then catches nothing) when the framework has no such class."""
    kind = getattr(frappe, "QueryDeadlockError", None)
    return (kind,) if isinstance(kind, type) and issubclass(kind, BaseException) else ()


def _enforce_l1_golden_fence(golden_number, doc_name=None, verb="CREATE", kept=False, at_a_save=None):
    """F-1 (Rung 2): the L1 create fence — F-0 as RATIFIED.

    THE GOLDEN IS UNIQUE AMONG L1 ROOTS (F-0). One golden = one lot; L2/L3
    repeats are the same identity by design (FI6 — inheritance is not fenced;
    inherited goldens early-return at the D1a guard and never reach the mint).

    Called at BOTH live mint sites, BEFORE the pair-write (FI4/K1), with the
    freshly derived value. Census scope is F-0 verbatim (FI5):
      L1 root  ==  custom_batch_level IS NULL or in ('', '1')   (K5 — the
                   code's own str(level or "1") == "1" semantics)
      self excluded (K6 — an update to the holder is not a collision)
    Identity collision only — format validity is Rung 4's (FI7).

    On a hit: REFUSE, loudly, naming BOTH documents and the value (FI1/FI2).
    The refusal writes NOTHING (FI3/K4) — it fires before either identity
    field is touched, so no partial state exists to roll back. No silent
    suffix, no regeneration, no mutation: converting a silent duplicate into
    a loud refusal IS the feature.
    TASKS-450 item D.2 (decision 590 d): the holder is named only to a user
    who may read it (`_may_read_lot_record_quietly`, Frappe's real check,
    no message of its own left; a holder the request's plain read cannot
    load counts as unreadable). Anyone else gets the refusal, same title,
    without the holder (and, for a number minted here, without the
    number). Every refusal of a hit is marked
    `REFUSED_BY_ANOTHER_LOT_RECORD`, so the creator's second attempt after
    a refusal of the database answers it only "press again".

    A LOCKING READ (TASKS-426 item D, decision 452): `FOR UPDATE`. Until then
    this was select-then-throw on a plain read, and two requests at the same
    moment could both pass. Two things the lock changes:
      * it reads what is COMMITTED NOW, not this request's snapshot. Under
        REPEATABLE READ a plain read answers from the snapshot the request
        took at its first read, and misses a holder committed after that;
      * the number's column carries a Search Index since TASKS-427 (item A.2,
        decision 459; no unique key: Sub-lots carry their Lot's number), and
        the predicate compares the bare column (`custom_golden_number = %s`,
        no function around it: with `IFNULL(...)` the index could not be
        used and the read walked the whole table). Through the index the
        read locks the records that carry THIS number (the Lot, and the
        Sub-lots and Containers under it that it reads before it finds a
        holder) and the gap of the index where the number sits, until this
        request commits or rolls back; a number nobody carries: that gap
        only. A second request that reaches this read while the first
        one's record is written and not yet committed waits on it, and
        reads only after the first has ended: it then finds the first
        one's record and is refused. On a site where the migrate has not
        run yet (no index), the read is the table walk it was.
    Where the two cross instead of queueing (each already holds what the
    other must read or write: two STORED records changed to the same number
    at the same moment), the database ends one of them with a deadlock
    error. Both never pass.

    WHEN THE DATABASE REFUSES THIS READ (TASKS-448 item C.1, decision 578,
    which replaces what TASKS-427 item A.8 did here; that text follows for
    the record): NO plain look follows any more. Until TASKS-448 a plain
    read with the same predicate named the holder it saw; it reads without
    a lock what is committed at that moment, so it can name a record that
    is giving the number up at that very moment (the stale name of the
    TASKS-446 delta site run, case d, came from the same kind of look).
    Now the refusal is only the sentence that asks to press again (an
    insert: `_refuse_insert_refused_by_the_database`) or to save again (a
    stored record, and the copier: `_refuse_save_refused_by_the_database`).
    `at_a_save` says which: True for a stored record; None means "by the
    verb" (CREATE is an insert, SAVE and ASSIGN are not). A mint site
    passes it, because a number minted at the save of a stored record has
    the verb CREATE. Nothing is retried here, never a pass.
    What TASKS-427 item A.8 did (until TASKS-448):
    the same plain refusal with `innodb_snapshot_isolation` on or off.
    With the setting ON, the second of two requests does not get an answer
    after its wait: the read is refused with error 1020, because the first
    one's record was committed after this request's first read. Frappe
    raises that, like a deadlock (1213), as `frappe.QueryDeadlockError`.
    Only that class is caught, and only around this one statement
    (`_conflict_errors`); nothing is retried. What follows it:
      * a PLAIN read with the same predicate, which takes no lock and waits
        for nobody. After 1213 the database has rolled this request's whole
        transaction back, so the plain read is the first of a new one and
        sees what is committed at that moment. After 1020 that is not
        established here (whether the transaction or only the statement is
        undone): if only the statement, the plain read still answers from
        the request's older snapshot and does not see the record that was
        just committed;
      * the holder it finds is named in the same sentence as without the
        error (the three sentences below);
      * when it finds none, the refusal is the sentence that names no
        record: the number is taken or being taken at this moment, nothing
        was written. Never a pass: after this error the read has locked
        nothing, so carrying on could make a second holder.
    A caller in server code that had written earlier in the same
    transaction must not carry on after this refusal as if those writes
    stood: after 1213 they are gone.

    `kept` (review of TASKS-426, finding 8): True for a NEW record that
    arrived with the number (`_fence_kept_golden` at an insert: the form's
    own Duplicate of a Lot, an import or an API insert with a copied
    number). The read and the refusal are the same; the sentence is its
    own, written for the person who pressed Duplicate: which record the
    number already identifies, that a Lot cannot be duplicated, and what to
    do instead. It does not name "Duplicate Batch": of a Lot that button
    makes another Lot with no Work Order and a number minted without one.
    A number minted in this save, a stored record whose number or level
    changed, and the copier keep the F-1 sentence with their verb.
    """
    golden = (golden_number or "").strip()
    if not golden:
        return
    holder_read = """SELECT name FROM `tabBatch AMB`
           WHERE custom_golden_number = %s
             AND (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))
             AND name != IFNULL(%s, '')
           LIMIT 1"""
    # what the message log holds now (as `_messages_now`, written out: this function is also run alone, from its
    # source, by tests of the minter, without the module's other functions)
    log = getattr(getattr(frappe, "local", None), "message_log", None)
    said_before = list(log) if isinstance(log, list) else None
    try:
        rows = frappe.db.sql(holder_read + "\n           FOR UPDATE", (golden, doc_name))
    except _conflict_errors() as refused:
        # 1213 or 1020: no plain look (TASKS-448 item C.1, decision 578), only "press again" / "save again"
        if at_a_save is None:
            at_a_save = verb != "CREATE"
        if at_a_save:
            _refuse_save_refused_by_the_database(said_before, refused)
        else:
            _refuse_insert_refused_by_the_database(said_before, refused)
        return
    if not rows:
        return
    holder = rows[0][0]
    # TASKS-450 item D.2 (decision 590 d): the holder is named only to a user who may read it, asked by
    # Frappe's real read check with no message of its own left (`_may_read_lot_record_quietly`); a holder this
    # request's plain read cannot load (`DoesNotExistError`: the locking read saw a row committed after this
    # request's snapshot) counts as not readable. Anyone else gets the same refusal, under the same title,
    # without the holder's name (and, for a number minted here, without the number, which says which Lot holds it)
    try:
        readable = _may_read_lot_record_quietly(holder)
    except frappe.DoesNotExistError:
        readable = False
    try:
        if not readable:
            if kept:
                frappe.throw(
                    _("A Lot cannot be duplicated: lot number {0} already identifies another lot record, and one number is one Lot. Nothing has been written. A new Lot is made with Create > Lot / Sub-lot / Container, from its Work Order.").format(golden),
                    title=_("A Lot cannot be duplicated"),
                )
            # TASKS-450 second read, MINOR-4: one whole sentence per verb, each with its own translation row (the
            # verb was a placeholder and went untranslated: "NO SE PUEDE CREATE"). The verbs this module passes
            # are CREATE, SAVE and ASSIGN; any other gets the CREATE sentence
            unnamed = {
                "CREATE": _(
                    "CANNOT CREATE — the golden number of {0} already identifies another lot record. "
                    "Nothing has been written. One golden = one lot (F-0): review the Work Order series before retrying."
                ),
                "SAVE": _(
                    "CANNOT SAVE — the golden number of {0} already identifies another lot record. "
                    "Nothing has been written. One golden = one lot (F-0): review the Work Order series before retrying."
                ),
                "ASSIGN": _(
                    "CANNOT ASSIGN — the golden number of {0} already identifies another lot record. "
                    "Nothing has been written. One golden = one lot (F-0): review the Work Order series before retrying."
                ),
            }
            frappe.throw(
                (unnamed.get(verb) or unnamed["CREATE"]).format(doc_name or _("this new document")),
                title=_("Golden Number Collision"),
            )
        if kept:
            frappe.throw(
                _("A Lot cannot be duplicated: lot number {0} already identifies lot record {1}, and one number is one Lot. Nothing has been written. For a Sub-lot or a Container of that Lot, open {1} and use Create > Lot / Sub-lot / Container. A new Lot is made with the same button, from its Work Order.").format(golden, holder),
                title=_("A Lot cannot be duplicated"),
            )
        # Rung 4 (verb nuance, ruled at Card 2): ONE sentence family — the
        # verb matches the press (CREATE at the mint doors, ASSIGN at the
        # copier). Default preserves the F-1 sentence byte-for-byte.
        # TASKS-451 item E.2 (decision 597): as the unnamed sentence, one whole sentence per verb, each with its
        # own translation row (the verb was the placeholder {3} and went untranslated); the English text is the
        # same as before for each verb. Any other verb gets the CREATE sentence
        named = {
            "CREATE": _(
                "CANNOT CREATE — golden number {0} already identifies lot {1}. "
                "{2} would be a second L1 root carrying the same identity. "
                "Nothing has been written. One golden = one lot (F-0): review "
                "the Work Order series before retrying."
            ),
            "SAVE": _(
                "CANNOT SAVE — golden number {0} already identifies lot {1}. "
                "{2} would be a second L1 root carrying the same identity. "
                "Nothing has been written. One golden = one lot (F-0): review "
                "the Work Order series before retrying."
            ),
            "ASSIGN": _(
                "CANNOT ASSIGN — golden number {0} already identifies lot {1}. "
                "{2} would be a second L1 root carrying the same identity. "
                "Nothing has been written. One golden = one lot (F-0): review "
                "the Work Order series before retrying."
            ),
        }
        frappe.throw(
            (named.get(verb) or named["CREATE"]).format(golden, holder, doc_name or _("this new document")),
            title=_("Golden Number Collision"),
        )
    except Exception as error:
        # TASKS-450 item D.2: the mark of a refusal made because another lot record holds the number
        # (`REFUSED_BY_ANOTHER_LOT_RECORD`, written out: this function is also run alone, from its source)
        error.amb_w_spc_refused_by_another_lot_record = True
        raise


def _refuse_lot_with_parent(doc):
    """TASKS-427 item A.3 (decision 460): a level 1 record (a Lot; an EMPTY level counts, as everywhere in this
    module) that names a parent is refused at save, by any path: the form, an import, the API, server code.

    Until this task such a record was "left alone": stored under that parent in the tree, with a lot number of
    its own minted for it, outside every rule of a Sub-lot or a Container (review of TASKS-426, finding 5). The
    usual way to make one: an insert that sends a parent and no level (the field's default is 1).

    Where it is asked: first thing in the naming step, which every save runs (`BatchAMB.set_batch_naming` in the
    controller's `validate`, and `_set_batch_naming_on_doc` / the fallback mirror for a record loaded without
    the class), so BEFORE the fence reads and before a number is minted. It reads nothing from the database and
    writes nothing. The level judged is the one the record carries when the save begins: nothing in this app
    sets or changes `custom_batch_level` during a save (the hierarchy button, "Duplicate Batch" and
    `create_lot_from_work_order` set it on the new record before the insert; the `before_insert` hook reads it
    and never writes it), so a Sub-lot or a Container is never taken for a Lot here.
    Not covered, as for the fence: a direct column write, and a save made with `flags.ignore_validate`."""
    if str(getattr(doc, "custom_batch_level", None) or "1") != "1":
        return
    parent = str(getattr(doc, "parent_batch_amb", None) or "").strip()
    if not parent:
        return
    frappe.throw(
        _("A Lot has no parent, and this record is a Lot (level 1) that names {0} as its parent. Nothing has been saved. For a Sub-lot or a Container under {0}, open {0} and use Create > Lot / Sub-lot / Container. For a Lot, leave the parent empty.").format(parent),
        title=_("A Lot has no parent"),
    )


def _l1_identity_changed(doc):
    """True when the save in hand can make level 1 record `doc` a NEW holder of the golden number it carries
    (TASKS-426 item D, decision 452): the record is being inserted, or its stored row was not level 1, or its
    stored row held another number. False only when the stored row is known and is level 1 with this number:
    the record already is that number's holder, and its saves (a release save among them) read and lock
    nothing. When the stored row is not known (a call outside a save), the answer is True: the fence is asked."""
    is_new = getattr(doc, "is_new", None)
    if callable(is_new) and is_new():
        return True
    get_before = getattr(doc, "get_doc_before_save", None)
    before = get_before() if callable(get_before) else None
    if before is None:
        return True
    if str(before.get("custom_batch_level") or "1") != "1":
        return True
    stored = str(before.get("custom_golden_number") or "").strip()
    return stored != str(getattr(doc, "custom_golden_number", None) or "").strip()


def _stripped_golden(doc):
    """-> the lot number level 1 record `doc` carries, without leading or trailing spaces, and WRITTEN BACK on
    the document when it carried any (review of TASKS-427, finding 13).

    The naming step always judged the stripped number (the fence, the layout, the parts) but left the document
    as it came, and Frappe strips only Select fields: a number sent with a space was stored with it. The fence
    compares the stored column as it is, so such a holder was not found by a later insert of the same number
    (a leading space never compares equal; a trailing one only under the table's padding collation). One
    route: `set_value` of a holder's own number with a space added is "no change" to `_l1_identity_changed`,
    which strips both sides, so nothing was asked and the padded value was stored. Now it cannot be stored:
    every step of the naming (the class method, its fallback mirror, the Migrated branch) reads the number
    through here. A value that is only spaces becomes the empty string, and a number is then minted as for an
    empty one. The fence's predicate is unchanged."""
    raw = getattr(doc, "custom_golden_number", None)
    golden = (raw or "").strip()
    if isinstance(raw, str) and raw != golden:
        doc.custom_golden_number = golden
    return golden


def _fence_kept_golden(doc, golden):
    """The fence for a level 1 record that KEEPS the number it carries (it was not minted in this save): asked
    at the insert (the form's Duplicate of a Lot, an import or an API insert with a copied number) and when the
    record's number or level changed; not at any other save.

    The sentence of a refusal (review of TASKS-426, finding 8): at an insert, the one for a Lot that cannot be
    duplicated (`kept`); on a stored record, the fence's own with the verb SAVE."""
    if not _l1_identity_changed(doc):
        return
    is_new = getattr(doc, "is_new", None)
    new = bool(callable(is_new) and is_new())
    _enforce_l1_golden_fence(
        golden, doc_name=getattr(doc, "name", None), verb="CREATE" if new else "SAVE", kept=new, at_a_save=not new
    )


def _never_swallowed(error):
    """True for an error the naming hook must hand on as it is: a refusal (`frappe.ValidationError`: the fence,
    the Migrated check), and a deadlock or a lock wait that ran out (`frappe.QueryDeadlockError`,
    `frappe.QueryTimeoutError`: the database has rolled the request back, or the wait failed; carrying on would
    write the rest of a save whose beginning is gone)."""
    kinds = tuple(
        kind
        for kind in (
            getattr(frappe, "ValidationError", None),
            getattr(frappe, "QueryDeadlockError", None),
            getattr(frappe, "QueryTimeoutError", None),
        )
        if isinstance(kind, type) and issubclass(kind, BaseException)
    )
    return bool(kinds) and isinstance(error, kinds)


#: a number in the minter's own layout, whatever its first four characters are: CCCC FFF YY P
_GOLDEN_LAYOUT_RE = re.compile(r"^.{4}\d{6}$", re.ASCII | re.DOTALL)


def _apply_golden_decomposition(doc, golden):
    """Fill the component fields of a KEPT golden number, each one only when it is empty (TASKS-426 item B,
    decision 450): a stored value is never rewritten here, whatever it is.

    `custom_generated_batch_name` takes the number itself. Family, sub-family and consecutive are the slices of
    the minter's layout ``CCCC FFF YY P`` (golden_number.py) and are filled only from a number in that layout
    (four characters, then six digits): of a number in any other shape nothing is cut. Used by the class method,
    by its fallback mirror and by the Migrated branch, so the three agree."""
    golden = (golden or "").strip()
    if not golden:
        return
    parts = {"custom_generated_batch_name": golden}
    if _GOLDEN_LAYOUT_RE.match(golden):
        parts.update(
            custom_product_family=golden[0:2], custom_subfamily=golden[2:4], custom_consecutive=golden[4:7]
        )
    for fieldname, value in parts.items():
        if not str(getattr(doc, fieldname, None) or "").strip():
            setattr(doc, fieldname, value)


def _validate_migrated_golden(golden, name=None):
    """R-ID-1 / O-2: a Migrated batch's legacy golden (FoxPro lote_real) is
    authoritative and never regenerated. Empty or non-10-digit → throw so the
    source is fixed rather than silently WO-derived."""
    from amb_w_spc.sfc_manufacturing.golden_number import GOLDEN_RE
    label = name or "(new)"
    if not golden:
        frappe.throw(_(
            "Migrated Batch AMB {0}: a legacy golden number (FoxPro lote_real) "
            "is required — it is never auto-generated.").format(label))
    if not GOLDEN_RE.match(str(golden)):
        frappe.throw(_(
            "Migrated Batch AMB {0}: golden '{1}' is not a valid 10-digit lot "
            "number; fix the source — migrated goldens are never regenerated."
        ).format(label, golden))


def add_migration_provenance_row(doc, folios=None, coa_folio=None, note=None):
    """Append a system-generated Batch Processing History row documenting a
    migrated batch's origin + FoxPro provenance. Idempotent on the marker
    action. Caller saves the doc. Registered child doctype = Batch Processing
    History (SFC Manufacturing module, confirmed O-4)."""
    for row in (doc.get("processing_history") or []):
        if (getattr(row, "processing_action", "") or "") == MIGRATION_PROVENANCE_ACTION:
            return  # marker already present — idempotent
    golden = _get_field(doc, "custom_golden_number", "customgoldennumber") or ""
    bits = [f"Legacy golden {golden} kept verbatim per R-ID-1 (never WO-derived)."]
    if folios:
        folio_list = folios if isinstance(folios, (list, tuple)) else [str(folios)]
        bits.append("FoxPro folios: " + ", ".join(str(f) for f in folio_list) + ".")
    if coa_folio:
        bits.append(f"COA folio {coa_folio}.")
    if note:
        bits.append(str(note))
    # ⛔ ALL FIVE MANDATORY CHILD FIELDS MUST BE SUPPLIED HERE.
    # `Batch Processing History` requires date · plant · item_code ·
    # quality_status · processing_action, and every one of them has default=None.
    # This helper previously supplied two, so it could not complete a save at
    # all — every caller raised MandatoryError. It is not enough for the row to
    # be *appended*; it has to be *saveable*.
    #
    # ⚠⚠ AND THE ERROR NAMES THE WRONG DOCUMENT — do not trust it. Frappe raises
    #       [Batch AMB, LOTE-26-35-0117]: plant, item_code, quality_status
    # because document.py:1117 collects the CHILDREN's missing fields, while
    # document.py:1129-1133 formats the message with the PARENT's doctype and
    # name. The two halves describe different documents. `Batch AMB.item_code`
    # is reqd=0 and a bare Batch AMB saves fine, so reading that message
    # literally sends you to a field that is not the problem. (Measured
    # 2026-08-26; same misattribution family as A-3's "Parent Batch AMB is
    # required for level 2".)
    #
    # ⭐ The values are COPIED FROM THE PARENT being written — never invented
    # here — following the convention already used by log_batch_history(). If
    # the parent genuinely lacks them the save still fails, and that is correct:
    # a provenance row that cannot say which plant it belongs to should not be
    # written silently.
    doc.append("processing_history", {
        "date": now_datetime(),
        "plant": getattr(doc, "current_plant2", None),
        "item_code": _get_field(doc, "current_item_code", "item_to_manufacture"),
        # the child's quality_status is a free-text Data field (options=''), not
        # a Select — the fallback mirrors log_batch_history()'s existing default.
        "quality_status": getattr(doc, "quality_status", None) or "Pending",
        "processing_action": MIGRATION_PROVENANCE_ACTION,
        "comments": " ".join(bits),
        "system_generated": 1,
    })


# ----------------------------------------------------------------------------------------------------------------
# TASKS-426 item B (decision 450): the title of a new Sub-lot, Container or barrel record
# ----------------------------------------------------------------------------------------------------------------
#: level -> how the number is written after the parent's part
_CHILD_TITLE_FORMATS = {"2": "{0}-{1}", "3": "{0}-C{1:03d}", "4": "{0}-{1:03d}"}
#: the longest title composed here
TITLE_MAX_LENGTH = 60
#: the number that ends a title this module made: "-7", "-C007", "-007"
_TITLE_NUMBER_RE = re.compile(r"-C?(\d+)$", re.ASCII)


def _is_new_record(doc):
    """True while `doc` is being inserted (Frappe's `is_new`); a document that cannot say is not new."""
    is_new = getattr(doc, "is_new", None)
    return bool(is_new()) if callable(is_new) else False


def _sibling_titles(parent_name, level, own_name):
    """The titles of the other records of `level` under `parent_name`, as they are COMMITTED now.

    A locking read (`FOR UPDATE`): a plain read would answer from this request's snapshot (REPEATABLE READ) and
    miss a sibling another request has just committed, and both would take the same number. Two inserts of lot
    records do not run side by side in the first place (each holds the row of the naming series from its naming
    to its commit); this read is what makes the second one see the first one's title."""
    rows = frappe.db.sql(
        """SELECT title FROM `tabBatch AMB`
           WHERE parent_batch_amb = %s
             AND custom_batch_level = %s
             AND name != IFNULL(%s, '')
           FOR UPDATE""",
        (parent_name, str(level), own_name),
    )
    return {str(row[0]).strip() for row in rows or [] if row and row[0]}


def _sibling_titles_or_refused(doc, parent_name, level, own_name):
    """`_sibling_titles`, where a refusal of the database (`_conflict_errors`: 1213, or 1020 with snapshot isolation
    on: a sibling's row changed and committed after this request's first read) is converted (TASKS-448 item C.3,
    decision 584): the insert's sentence for a new record, the save's for a stored one; no retry here."""
    said_before = _messages_now()
    try:
        return _sibling_titles(parent_name, level, own_name)
    except _conflict_errors() as refused:
        if _is_new_record(doc):
            _refuse_insert_refused_by_the_database(said_before, refused)
        _refuse_save_refused_by_the_database(said_before, refused)


def _next_sibling_title(prefix, level, taken):
    """The title of a new record of `level` under a parent whose part of the title is `prefix`, given the titles
    its siblings hold: `prefix` and one more than the highest number that ends a sibling's title.

    No sibling can hold the result: a title equal to it would end in that number, which is higher than the
    highest one found. Not "number of siblings + 1" (the rule until TASKS-426): with sub-lots 1, 2, 3 and
    number 2 deleted, that gave a second "3". Here it gives 4. When the LAST one is deleted its number is given
    again (3 deleted: the next is 3): no stored counter exists, and no record holds that title any more.

    A long parent's part: THE PREFIX is trimmed, never the result (review of TASKS-426, finding 12), so that the
    title is at most `TITLE_MAX_LENGTH` characters and still ends in its whole number. Trimming the result cut
    the number off: under a parent whose part was about 55 characters or more, two siblings got the same
    title."""
    highest = 0
    for title in taken:
        found = _TITLE_NUMBER_RE.search(title)
        if found:
            highest = max(highest, int(found.group(1)))
    number = _CHILD_TITLE_FORMATS[str(level)].format("", highest + 1)
    return str(prefix)[: max(TITLE_MAX_LENGTH - len(number), 0)] + number


def compose_title(doc):
    """Set the title of lot record `doc` ONLY WHEN IT IS EMPTY, at every level (TASKS-426 item B, decision 450).
    A title that is there is kept at every save: it is not recomputed from the golden number, from the parent or
    from the number of siblings. (Before, every save rebuilt it: a Lot's title followed a re-minted number, and a
    Sub-lot saved again was renamed "number of OTHER siblings + 1".)

    THE one composition (review of TASKS-426, finding 4). It reads and writes plain attributes, so it serves a
    document of the controller class (`BatchAMB.auto_set_title`) and one that Frappe loaded without it, on which
    only the doc_events hooks run (`batch_amb_before_save`). Both call it at `before_save`, when the record has
    its name.

    What an empty title becomes:
      Level 1   the golden number; with no golden number, the record's name.
      Level 2   <parent's golden number>-<n>
      Level 3   <parent's title>-C<nnn>
      Level 4   <parent's title>-<nnn>
    `n` is one more than the highest number that ends a sibling's title (same parent, same level): see
    `_next_sibling_title`. So two siblings never get the same title, also after one was deleted or saved
    again. A record of level 2, 3 or 4 that names no parent: <name>-L<level>. No title ends empty: where none
    of these gives a text (a level outside 1 to 4), the title is the record's name.

    The one case where a title that is there is NOT kept: a NEW Sub-lot, Container or barrel record that
    arrives with a title one of its siblings holds (the form's Duplicate copies the source's title). It gets
    its own title as if it had none."""
    level = str(getattr(doc, "custom_batch_level", None) or "1")
    title = str(getattr(doc, "title", None) or "").strip()
    name = getattr(doc, "name", None)
    parent_name = getattr(doc, "parent_batch_amb", None) if level in _CHILD_TITLE_FORMATS else None

    taken = set()
    if title:
        if not (parent_name and _is_new_record(doc)):
            return
        taken = _sibling_titles_or_refused(doc, parent_name, level, name)
        if title not in taken:
            return
    elif parent_name:
        taken = _sibling_titles_or_refused(doc, parent_name, level, name)

    # TASKS-448 item C.2: a Lot copied by "Duplicate Batch" that has no number yet keeps an EMPTY title until it has
    # one (`LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`): composed from its name now, the title would be kept for good
    flags = getattr(doc, "flags", None)
    if (
        level == "1"
        and not getattr(doc, "custom_golden_number", None)
        and flags is not None
        and flags.get(LOT_COPY_WAITS_FOR_ITS_WORK_ORDER)
    ):
        return
    # TASKS-448 second read, finding 1: so does a stored Lot whose number still waits for its Work Order at a save
    # that names none (`_lot_number_waits_at_this_save`); the title follows the number when it is minted
    if level == "1" and _lot_number_waits_at_this_save(doc):
        return

    composed = None
    if level == "1":
        composed = getattr(doc, "custom_golden_number", None) or name
    elif level in _CHILD_TITLE_FORMATS:
        if parent_name:
            parent = frappe.get_doc("Batch AMB", parent_name)
            if level == "2":
                prefix = parent.custom_golden_number or parent.title or parent.name
            else:
                prefix = parent.title or parent.name
            composed = _next_sibling_title(prefix, level, taken)
        else:
            composed = f"{name}-L{level}"
    composed = str(composed or name or "")

    # Safety: trim very long titles. A sibling title never reaches this length: `_next_sibling_title` trimmed its
    # prefix and kept its number whole. What can be cut here ends in no sibling number (a name, a lot number).
    if len(composed) > TITLE_MAX_LENGTH:
        composed = composed[:TITLE_MAX_LENGTH]
    doc.title = composed


def _sync_from_work_order(doc):
    """Backfill Batch AMB fields from linked Work Order without overwriting user values."""
    wo_ref = (
        getattr(doc, "work_order_ref", None)
        or getattr(doc, "work_order", None)
        or _get_field(doc, "work_order_ref", "workorderref")
    )
    if not wo_ref:
        return

    try:
        wo = frappe.get_doc("Work Order", wo_ref)
        production_item = getattr(wo, "production_item", None)
        bom_no = getattr(wo, "bom_no", None)

        item_name = None
        if production_item:
            item_name = frappe.db.get_value("Item", production_item, "item_name")

        if not getattr(doc, "planned_qty", None) and getattr(wo, "qty", None):
            doc.planned_qty = wo.qty

        if production_item:
            if not getattr(doc, "item_to_manufacture", None):
                doc.item_to_manufacture = production_item
            if hasattr(doc, "main_item") and not getattr(doc, "main_item", None):
                doc.main_item = production_item
            if hasattr(doc, "item_code") and not getattr(doc, "item_code", None):
                doc.item_code = production_item
            if hasattr(doc, "original_item_code") and not getattr(doc, "original_item_code", None):
                doc.original_item_code = production_item
            if hasattr(doc, "current_item_code") and not getattr(doc, "current_item_code", None):
                doc.current_item_code = production_item

        if item_name:
            if hasattr(doc, "item_name") and not getattr(doc, "item_name", None):
                doc.item_name = item_name
            if hasattr(doc, "wo_item_name") and not getattr(doc, "wo_item_name", None):
                doc.wo_item_name = item_name

        if bom_no and frappe.db.exists("BOM", bom_no):
            if hasattr(doc, "bom_no") and not getattr(doc, "bom_no", None):
                doc.bom_no = bom_no
            if hasattr(doc, "standard_bom_reference") and not getattr(doc, "standard_bom_reference", None):
                doc.standard_bom_reference = bom_no
            if hasattr(doc, "bom_reference") and not getattr(doc, "bom_reference", None):
                doc.bom_reference = bom_no
        elif bom_no:
            frappe.log_error(
                f"Batch AMB {getattr(doc, 'name', 'NEW')} linked Work Order {wo_ref} references missing BOM {bom_no}",
                "Batch AMB Missing BOM Reference"
            )

    except Exception:
        frappe.log_error(frappe.get_traceback(), "Batch AMB Work Order Backfill")


class BatchAMB(NestedSet):
    """
    Batch AMB - Production Batch Management
    """

    def _get_missing_mandatory_fields(self):
        """Frappe's own mandatory check, at its own place in the save (`Document._validate_mandatory`), for every
        field and every child row; only for the copy of a Lot that "Duplicate Batch" is inserting, the fields it
        leaves empty are not asked for (`_not_due_on_a_lot_copy`, TASKS-448 site run, defect 3). NestedSet named,
        not `super()`, so a test double can run this very function."""
        return _not_due_on_a_lot_copy(self, NestedSet._get_missing_mandatory_fields(self))

    def validate(self):
        """Validation before saving"""
        self.set_batch_naming()
        self.validate_production_dates()
        self.update_planned_qty_from_work_order()  
        _sync_from_work_order(self)
        self.validate_quantities()
        self.validate_work_order()
        self.validate_containers()
        self.validate_batch_level_hierarchy()
        self.validate_barrel_weights()
        self.set_item_details()
        self.validate_processing_dates()
        self.calculate_yield_percentage()
        # Quality status changed: notify. The history row of the change is NOT written here (TASKS-384 B3):
        # the only writer of the status, lot_quality.set_lot_quality_status, appends it before this save, with
        # who, when, from, to, which certificate and why. A second row here would double it.
        # TASKS-387 item 4 (decision 324): not in a release save (a certificate's approval or withdrawal writing
        # this record). The release sends ONE summary for all its records (lot_quality.send_release_summary);
        # notify_stakeholders would mail the quality roles once per record and append a "Notifications Sent" row.
        doc_before = self.get_doc_before_save()
        if doc_before and hasattr(doc_before, 'quality_status'):
            if doc_before.quality_status != self.quality_status and not lot_quality.is_release_save(self):
                self.notify_stakeholders()

    def before_save(self):
        """Before save hook"""
        self.calculate_totals()
        self.set_batch_naming()
        self.auto_set_title()
        self.update_container_sequence()
        self.calculate_costs()
        self.update_processing_timestamps()
        self.update_planned_qty_from_work_order()

    def on_update(self):
        """After update hook. It does nothing of its own; it stays defined so that the class answers the event
        as it did (without it, `NestedSet.on_update` would run in its place)."""
        # TASKS-427 item A.7 (decision 465): the legacy sync with Lote AMB is SWITCHED OFF. No save of a lot
        # record inserts or updates a Lote AMB row any more, for any user: see `sync_with_lote_amb`. Until this
        # task every ordinary save called it here (TASKS-387 had already taken it out of a release save).
        # TASKS-384, decision 311: the Work Order is the truth and the lot record follows it. A lot save writes
        # no Work Order status, in any docstatus; the two writers that did (from batch_status and from
        # processing_status) are gone.
        # TASKS-387 item 4: no `log_batch_history` here, for any save. Frappe 16.17.5 `Document._save` writes the
        # record (`db_update`) and its child rows (`update_children`) BEFORE `run_post_save_methods` runs
        # `on_update`, so a row appended here was never written by this save.

    def on_submit(self):
        """On submit"""
        self.create_stock_entry()
        # TASKS-427 item A.7 (decision 465): no Lote AMB is created at a submit either
        self.update_batch_status("Completed")
        self.update_work_order_on_completion()
        self.notify_manager_on_quantity_variance()
        self.notify_stakeholders()

    def on_cancel(self):
        """On cancel"""
        self.cancel_stock_entries()
        self.update_batch_status("Cancelled")
        self.notify_stakeholders() 
   

    # -----------------------------
    # Core validations
    # -----------------------------

    def validate_production_dates(self):
        """Validate production dates"""
        if self.production_start_date and self.production_end_date:
            start = get_datetime(self.production_start_date)
            end = get_datetime(self.production_end_date)

            if end < start:
                frappe.throw(_("Production end date cannot be before start date"))
    def get_plant_code_for_batch(self):
        """Get plant code from Production Plant AMB"""
        # 1. Check sample request first
        if hasattr(self, 'sample_request_ref') and self.sample_request_ref:
            try:
                sr = frappe.get_doc("Sample Request AMB", self.sample_request_ref)
                if hasattr(sr, 'production_plant_amb') and sr.production_plant_amb:
                    plant = frappe.get_doc("Production Plant AMB", sr.production_plant_amb)
                    if hasattr(plant, 'production_plant_id') and plant.production_plant_id:
                        return str(plant.production_plant_id)
            except Exception as e:
                frappe.log_error(f"Error getting plant from sample request: {str(e)}", "Plant Code")
        
        # 2. Check work order
        wo_ref = getattr(self, 'work_order_ref', None) or getattr(self, 'work_order', None)
        if wo_ref:
            try:
                wo = frappe.get_doc("Work Order", wo_ref)
                if hasattr(wo, 'production_plant_amb') and wo.production_plant_amb:
                    plant = frappe.get_doc("Production Plant AMB", wo.production_plant_amb)
                    if hasattr(plant, 'production_plant_id') and plant.production_plant_id:
                        return str(plant.production_plant_id)
                if hasattr(wo, 'custom_plant_code') and wo.custom_plant_code:
                    return str(wo.custom_plant_code)
            except Exception as e:
                frappe.log_error(f"Error getting plant from work order: {str(e)}", "Plant Code")
        
        # 3. Check current plant field
        if hasattr(self, 'current_plant2') and self.current_plant2:
            try:
                plant = frappe.get_doc("Production Plant AMB", self.current_plant2)
                if hasattr(plant, 'production_plant_id') and plant.production_plant_id:
                    return str(plant.production_plant_id)
            except Exception:
                pass
        
        # 4. Fallback to custom_plant_code
        if hasattr(self, 'custom_plant_code') and self.custom_plant_code:
            return str(self.custom_plant_code)
        
        # 5. Default to Mix (1)
        return "1"

    def validate_quantities(self):
        """Validate quantities - including comparison with container barrels"""
        # Basic validations
        if self.produced_qty and flt(self.produced_qty) <= 0:
            frappe.throw(_("Produced quantity must be greater than 0"))

        if self.planned_qty is not None and flt(self.planned_qty) < 0:
            frappe.throw(_("Planned quantity must be greater than 0"))
        
        # For Level 3 batches (containers), validate against container barrels
        if self.custom_batch_level == "3" and self.container_barrels:
            total_net = sum(flt(b.net_weight) for b in self.container_barrels)
            
            if self.planned_qty and self.planned_qty > 0:
                variance = total_net - self.planned_qty
                variance_percent = (variance / self.planned_qty) * 100
                
                if variance > 0:
                    # Exceeded planned quantity
                    message = f"⚠️ Total net weight ({total_net:.3f} kg) EXCEEDS planned quantity ({self.planned_qty:.3f} kg) by {variance:.3f} kg (+{variance_percent:.1f}%)."
                    
                    if variance_percent > 10:
                        frappe.throw(f"❌ {message} Please adjust barrel weights or increase planned quantity.")
                    else:
                        frappe.msgprint(message, indicator="orange", alert=True)
                        
                elif variance < 0:
                    # Under planned quantity
                    message = f"ℹ️ Total net weight ({total_net:.3f} kg) is UNDER planned quantity ({self.planned_qty:.3f} kg) by {abs(variance):.3f} kg ({variance_percent:.1f}%)."
                    frappe.msgprint(message, indicator="blue", alert=True)
                else:
                    # Perfect match
                    frappe.msgprint(f"✅ Total net weight ({total_net:.3f} kg) matches planned quantity ({self.planned_qty:.3f} kg).", indicator="green", alert=True)
            
            # Update total net weight on the batch
            self.total_net_weight = total_net
    def validate_work_order(self):
        """Validate work order reference"""
        if self.work_order and not frappe.db.exists("Work Order", self.work_order):
            frappe.throw(_("Work Order {0} does not exist").format(self.work_order))

    def validate_containers(self):
        """Validate container data"""
        if not self.container_barrels:
            return
        for idx, container in enumerate(self.container_barrels, 1):
            if hasattr(container, "container_id") and not container.container_id:
                container.container_id = f"CNT-{self.name}-{idx:03d}"
    
    def validate_batch_level_hierarchy(self):
        """Validate batch level hierarchy"""
        level = int(self.custom_batch_level or "1")
        if level > 1 and not self.parent_batch_amb:
            frappe.throw(
                _("Parent Batch AMB is required for level {0}").format(level)
            )
        # Validate parent is exactly one level above
        if level > 1 and self.parent_batch_amb:
            parent_level = frappe.db.get_value(
                "Batch AMB", self.parent_batch_amb, "custom_batch_level"
            )
            expected_parent_level = str(level - 1)
            if str(parent_level) != expected_parent_level:
                frappe.throw(
                    _(
                        "Level {0} batch requires a Level {1} parent, "
                        "but {2} is Level {3}"
                    ).format(level, expected_parent_level, self.parent_batch_amb, parent_level)
                )

    def validate_barrel_weights(self):
        """Validate barrel weights"""
        if self.custom_batch_level != "3":
            return
    
        if self.container_barrels:
            for barrel in self.container_barrels:
                if barrel.gross_weight and barrel.tara_weight:
                    net_weight = barrel.gross_weight - barrel.tara_weight
                    # Allow net_weight >= 0 (not just > 0)
                    if net_weight < 0:
                        frappe.throw(
                            f"Invalid net weight for barrel {barrel.barrel_serial_number}: "
                            f"gross={barrel.gross_weight}, tara={barrel.tara_weight} ? net={net_weight}"
                        )
                    elif net_weight == 0:
                        # Net weight is zero, which is acceptable for empty barrels
                        barrel.net_weight = 0
                    else:
                        barrel.net_weight = net_weight

    def calculate_yield_percentage(self):
        """Calculate yield percentage based on planned and processed quantities"""
        if (
            hasattr(self, "planned_qty")
            and self.planned_qty
            and flt(self.planned_qty) > 0
        ):
            if (
                hasattr(self, "processed_quantity")
                and self.processed_quantity is not None
            ):
                self.yield_percentage = (
                    flt(self.processed_quantity) / flt(self.planned_qty) * 100
                )
            else:
                self.yield_percentage = 0
        else:
            self.yield_percentage = 0

    def validate_processing_dates(self):
        """Validate processing dates"""
        if hasattr(self, "actual_start") and hasattr(self, "actual_completion"):
            if self.actual_start and self.actual_completion:
                if self.actual_completion < self.actual_start:
                    frappe.throw(
                        _("Actual completion date cannot be before actual start date")
                    )

    # -----------------------------
    # Presentation / naming
    # -----------------------------

    def auto_set_title(self):
        """Set the title ONLY WHEN IT IS EMPTY, at every level (TASKS-426 item B, decision 450). The composition
        is the module's `compose_title`, which the `before_save` hook also calls for a record that Frappe loaded
        without this class (review of TASKS-426, finding 4): one composition, two callers."""
        compose_title(self)


    def set_item_details(self):
        """Set item details"""
        if self.item_to_manufacture:
            item = frappe.get_doc("Item", self.item_to_manufacture)
            self.item_name = item.item_name
            if not self.uom:
                self.uom = item.stock_uom

    # -----------------------------
    # Totals and costing
    # -----------------------------

    def calculate_totals(self):
        """Calculate totals"""
        if self.container_barrels:
            self.total_container_qty = sum(
                flt(c.net_weight or 0) for c in self.container_barrels
            )
            self.total_containers = len(self.container_barrels)
            self.calculate_container_weights()
        else:
            self.total_container_qty = 0
            self.total_containers = 0

    def calculate_costs(self):
        """Calculate costs"""
        if not self.calculate_cost:
            return

        total_cost = 0
        if self.bom_no:
            total_cost += self.get_bom_cost()
        if self.labor_cost:
            total_cost += flt(self.labor_cost)
        if self.overhead_cost:
            total_cost += flt(self.overhead_cost)

        self.total_batch_cost = total_cost
        if self.produced_qty:
            self.cost_per_unit = total_cost / flt(self.produced_qty)

    def get_bom_cost(self):
        """Get BOM cost"""
        if not self.bom_no:
            return 0
        bom = frappe.get_doc("BOM", self.bom_no)
        # MIGCH task 2 (2026-07-13): bom.total_cost is the cost of bom.quantity units.
        # Normalize to per-unit before scaling by produced_qty (old code inflated by
        # a factor of bom.quantity whenever BOM quantity != 1).
        if not flt(bom.quantity):
            return 0
        per_unit_cost = flt(bom.total_cost) / flt(bom.quantity)
        return per_unit_cost * flt(self.produced_qty)

    def calculate_container_weights(self):
        """Calculate container weights from container_barrels child table."""
        if not getattr(self, "container_barrels", None):
            self.total_gross_weight = 0
            self.total_tara_weight = 0
            self.total_net_weight = 0
            self.barrel_count = 0
            return

        total_gross = 0
        total_tara = 0
        total_net = 0
        barrel_count = 0

        for barrel in self.container_barrels:
            if getattr(barrel, "gross_weight", None):
                total_gross += flt(barrel.gross_weight)
            if getattr(barrel, "tara_weight", None):
                total_tara += flt(barrel.tara_weight)
            if getattr(barrel, "net_weight", None):
                total_net += flt(barrel.net_weight)
            if getattr(barrel, "barrel_serial_number", None):
                barrel_count += 1

        self.total_gross_weight = total_gross
        self.total_tara_weight = total_tara
        self.total_net_weight = total_net
        self.barrel_count = barrel_count

    # -----------------------------
    # Golden number / naming
    # -----------------------------

    def set_batch_naming(self):
        """Generate golden number according to business rules (Level 1 only)."""
        # Only Level 1 should generate a new golden number
        level = str(self.custom_batch_level or "1")
        if level != "1":
            return

        # TASKS-427 item A.3 (decision 460): a Lot that names a parent is refused, before anything is read
        _refuse_lot_with_parent(self)

        # W1 / R-ID-1: Migrated batches keep the legacy golden verbatim
        # (validated, never WO-derived). Checked before the item_to_manufacture
        # short-circuit so a WO-less migrated lot is still validated.
        origin = str(getattr(self, "custom_batch_origin", None) or "Native")
        if origin == "Migrated":
            golden = _stripped_golden(self)
            _validate_migrated_golden(golden, getattr(self, "name", None))
            # FENCED like every kept number (TASKS-427 item A.1, decision 458): the marker is an ordinary field
            # that an insert can send, so until this task any record that said "Migrated" could become a second
            # level 1 holder of a number (the form's Duplicate of a Migrated Lot, for one). Asked at the same
            # moments and with the same sentences as below: at the insert, and when the number or the level of
            # a stored record changes; a record that already is the holder is not asked. No flag exempts it
            # (not an import, not a patch): a loader that meets a holder is refused and writes nothing.
            _fence_kept_golden(self, golden)
            _apply_golden_decomposition(self, golden)
            return

        # TASKS-426 item B (decision 450): a golden number that is there is KEPT, whatever its shape, and is never
        # minted again. Before, only a ten-digit number was held: any other stored value (a number of an item
        # whose code does not start with four digits, for one) was derived again at every save, and with the
        # projection switch on each save took the next number. The component fields are filled only when empty.
        # Before the item check on purpose: a record with a number and no item keeps its number too.
        existing_golden = _stripped_golden(self)
        if existing_golden:
            # TASKS-426 item D (decision 452): refused when another level 1 record holds this number, at the
            # insert and when the number or the level changed; BEFORE anything is filled (FI3: a refusal writes
            # nothing). A record that already is the holder is not asked again.
            _fence_kept_golden(self, existing_golden)
            _apply_golden_decomposition(self, existing_golden)
            return

        # from here on the number is EMPTY: this is the only place a number is minted
        if not self.item_to_manufacture:
            return
        # TASKS-448 item C.2 (`LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`): a Lot copied by "Duplicate Batch" gets its number
        # at the first save that names its Work Order, not at its insert
        _flags = getattr(self, "flags", None)
        if (
            _flags is not None
            and _flags.get("amb_w_spc_lot_copy_waits_for_its_work_order")
            and not (getattr(self, "work_order_ref", None) or getattr(self, "work_order", None))
        ):
            return
        # TASKS-448 second read, finding 1 (`_lot_number_waits_at_this_save`, written out here as the mark is): at a
        # SAVE of a stored Lot whose STORED number is empty and which names no Work Order, no number is minted
        # either; it keeps waiting for its Work Order. Without this the minter's fallback "001" was minted at any
        # such server save (a Quality Hold, an API write) and refused by the fence, or kept for good. An insert
        # (no stored record) mints as before
        if not (getattr(self, "work_order_ref", None) or getattr(self, "work_order", None)):
            _get_before = getattr(self, "get_doc_before_save", None)
            _before = _get_before() if callable(_get_before) else None
            if _before is not None:
                _read = _before.get if callable(getattr(_before, "get", None)) else (lambda f: getattr(_before, f, None))
                if str(_read("custom_batch_level") or "1") == "1" and not str(
                    _read("custom_golden_number") or ""
                ).strip():
                    return

        product_code = (self.item_to_manufacture or "")[:4] or "0000"

        from amb_w_spc.sfc_manufacturing.golden_number import (
            mint_year_yy,
            wo_tail_consecutive,
        )

        # Rung 4: both components come from the one minter module — the WO
        # feeds the consecutive, the MINT clock feeds the year (Q-G b / K3).
        consecutive = wo_tail_consecutive(self.work_order_ref)
        year = mint_year_yy()

        # plant_code = "1"
        # Get plant code using the new method
        plant_code = self.get_plant_code_for_batch()
        if self.production_plant:
            try:
                plant_doc = frappe.get_doc("Production Plant AMB", self.production_plant)

                if (
                    hasattr(plant_doc, "production_plant_id")
                    and plant_doc.production_plant_id
                ):
                    plant_code = str(plant_doc.production_plant_id)
                    # Get plant code using the new method
                    # plant_code = self.get_plant_code_for_batch()
                else:
                    plant_mapping = {
                        "Mix": "1",
                        "Dry": "2",
                        "Juice": "3",
                        "Laboratory": "4",
                        "Formulated": "5",
                    }
                    plant_name = getattr(
                        plant_doc, "production_plant_name", ""
                    ) or ""
                    for plant_type, code in plant_mapping.items():
                        if plant_type.lower() in plant_name.lower():
                            plant_code = code
                            break
            except Exception:
                plant_mapping = {
                    "Mix": "1",
                    "Dry": "2",
                    "Juice": "3",
                    "Laboratory": "4",
                    "Formulated": "5",
                }
                for plant_type, code in plant_mapping.items():
                    if plant_type.lower() in (self.production_plant or "").lower():
                        plant_code = code
                        break

        # Fallback: extract plant_code from production_plant_name (e.g. "3 (Juice)")
        if plant_code == "1" and getattr(self, "production_plant_name", None):
            plant_match = re.match(r"(\d+)", str(self.production_plant_name))
            if plant_match:
                plant_code = plant_match.group(1)

        # T-fix(golden): plant_code numeric id only (strip name suffix like " (Juice)")
        _pm = re.match(r"\d+", str(plant_code))
        plant_code = _pm.group() if _pm else "1"

        # D1a hardened generator (Phase 1 item 1.3, flag-gated for inert
        # transport): FFF = per-(CCCC, YY) counter seeded from the historical
        # max across lot-items, native Batches and Batch AMB goldens, with
        # collision check. Flag off = legacy WO-derived consecutive.
        # (W1 reconcile: prod 681a097's plain legacy line IS this flag-off
        #  `else` branch — kept HEAD as the strict superset, no prod loss.)
        from amb_w_spc.sfc_manufacturing.batch_projection import is_projection_enabled
        if is_projection_enabled():
            from amb_w_spc.sfc_manufacturing.golden_number import generate_golden_number
            base_golden_number = generate_golden_number(
                self.item_to_manufacture, plant_code, year,
                exclude_batch_amb=self.name,
            )
            consecutive = base_golden_number[4:7]
        else:
            base_golden_number = f"{product_code}{consecutive}{year}{plant_code}"

        # F-1 (Rung 2): fence BEFORE the pair-write — refuse loudly on an
        # L1-root collision, write nothing (FI1-FI5). Inherited goldens never
        # reach this line (a record that has a number returned above).
        # TASKS-448 item C.1: which sentence a refusal of the database gets (a stored record: "save again")
        stored = not (self.is_new() if callable(getattr(self, "is_new", None)) else False)
        _enforce_l1_golden_fence(base_golden_number, doc_name=self.name, at_a_save=stored)

        # Only set golden number fields here, NOT the title
        self.custom_golden_number = base_golden_number
        self.custom_generated_batch_name = base_golden_number
        # TASKS-461 item K.2 (decision 614): the Work Order this number is minted from, in the same save as the number
        # (`MINTED_FROM_WORK_ORDER`, written out here because tests run the minter alone from its source); empty when
        # the record names none (the fallback "001"). Never taken from a request: `_minted_from_work_order_as_stored`
        self.custom_minted_from_work_order = self.work_order_ref or None

        # Decompose golden number into component fields
        self.custom_product_family = product_code[:2] or "00"
        self.custom_consecutive = consecutive
        self.custom_subfamily = product_code[2:4] or "00"

        print(f"✅ Generated Golden Number: {base_golden_number}")
        print(
            f"   Product Family: {self.custom_product_family}, "
            f"Subfamily: {self.custom_subfamily}"
        )


    def update_container_sequence(self):
        """Update container sequence"""
        if not self.container_barrels:
            return
        for idx, container in enumerate(self.container_barrels, 1):
            container.idx = idx
    def decompose_golden_number(self):
        """Golden Number format: PPPPAAAYYX
          PPPP = product_code (first 4 chars of item_to_manufacture)
          AAA  = consecutive (3 digits from WO)
          YY   = year (2 digits)
          X    = plant_code (1+ digits)
        """
        gn = self.custom_golden_number
        if not gn or len(gn) < 8:
            return
        try:
            self.custom_product_family = gn[:4]
            self.custom_consecutive = gn[4:7]
            self.custom_subfamily = gn[7:9]  # YY (2-digit year)
        except Exception:
            pass
    
    # -----------------------------
    # External sync / stubs
    # -----------------------------
    def sync_with_lote_amb(self):
        """SWITCHED OFF (TASKS-427 item A.7, decision 465): the legacy Batch AMB -> Lote AMB sync. It writes
        nothing, reads nothing and logs nothing, and no code of this app calls it; it stays as a name, so that
        code outside this app that still calls it gets an answer and not an error. -> False (nothing was synced).

        What it did, at every ordinary save and at the submit of a lot record without a `lote_amb_reference`:
        it inserted one Lote AMB row, with three values that are not fields of that DocType (so the row was
        empty), and then set `lote_amb_reference` on the lot in memory, AFTER the lot's row had been written, so
        the link was never stored and the next save inserted another row. For a user without the right to
        create a Lote AMB (the DocType gives it to System Manager only) the insert failed instead: Frappe's
        permission message was shown at the lot save, replacing any message of the save itself (the "Expiry not
        computed" notice among them), and an Error Log row "Error syncing with Lote AMB" was written.

        What stays: the Lote AMB table and every row in it, the lot's link field `lote_amb_reference` with the
        value a record holds, the form's "View Lote AMB" button for a record that has a link, and a new child's
        copy of its parent's link (`CHILD_FIELDS_FROM_PARENT`). A new Lot shows the field empty."""
        return False
    
    def log_batch_history(self, action=None, comments=None, system_generated=False):
        """⛔⛔ DEAD CODE — SHADOWED, NEVER EXECUTES.

        This class defines `log_batch_history` TWICE and Python keeps the LAST
        one, so this definition is unreachable. The live copy is further down.
        Measured, not inferred: `inspect.getsourcelines(BatchAMB.log_batch_history)`
        reports the later line.

        ⚠ Do not fix bugs here and expect behaviour to change. Left in place
        rather than deleted so the removal stays a deliberate, separately
        reviewed change — but marked, so nobody else loses time to it.

        ⭐ Note what this cost: this dead copy already carried the
        `item_to_manufacture` fallback that the LIVE copy lacked. That is exactly
        how the fallback came to look like established convention while the
        executing code had none — the precedent being copied was never running.
        """
        try:
            action = action or "Batch Updated"
            comments = comments or f"Batch {self.name} updated"

            history_entry = {
                "date": now_datetime(),
                "plant": self.current_plant2 if hasattr(self, 'current_plant2') else None,
                "item_code": self.current_item_code or self.item_to_manufacture,
                "batch_reference": self.name,  # ? Must match exact field name
                "quality_status": self.quality_status if hasattr(self, 'quality_status') else "Pending",
                "processing_action": action,
                "changed_by": frappe.session.user,
                "comments": comments,
                "system_generated": 1 if system_generated else 0
            }
            
            if not hasattr(self, 'processing_history'):
                self.processing_history = []
            self.append("processing_history", history_entry)
            return True
        except Exception as e:
            frappe.log_error(f"Error logging batch history: {str(e)}", "Batch AMB History")
            return False

    
    def create_stock_entry(self):
        """Create stock entry for batch production"""
        try:
            # Only create if batch is being submitted/completed
            if self.docstatus == 1 and self.batch_status == "Completed":
                se = frappe.new_doc("Stock Entry")
                se.stock_entry_type = "Manufacture"
                se.company = self.company
                se.batch_no = self.name
                # Add items from BOM or batch items
                if hasattr(self, 'output_products') and self.output_products:
                    for product in self.output_products:
                        se.append("items", {
                            "item_code": product.item_code,
                            "qty": product.qty,
                            "t_warehouse": product.target_warehouse
                        })
                se.insert()
                se.submit()
                self.stock_entry_reference = se.name
                return True
        except Exception as e:
            frappe.log_error(f"Error creating stock entry: {str(e)}", "Batch AMB Stock Entry")
            return False
    
    def create_lote_amb_if_needed(self):
        """SWITCHED OFF with the sync it wrapped (TASKS-427 item A.7, decision 465). -> False"""
        return self.sync_with_lote_amb()
    
    def cancel_stock_entries(self):
        """Cancel associated stock entries when batch is cancelled"""
        try:
            if hasattr(self, 'stock_entry_reference') and self.stock_entry_reference:
                se = frappe.get_doc("Stock Entry", self.stock_entry_reference)
                if se.docstatus == 1:
                    se.cancel()
                    frappe.db.commit()
                    return True
        except Exception as e:
            frappe.log_error(f"Error cancelling stock entry: {str(e)}", "Batch AMB Cancel")
            return False
    
    def update_batch_status(self, status):
        """Update batch status and save"""
        self.batch_status = status
        self.save()
    
    def log_batch_history(self, action=None, comments=None, system_generated=False):
        """Log batch history entry for audit trail"""
        try:
            action = action or "Batch Updated"
            comments = comments or f"Batch {self.name} updated"
            
            # Get previous state if available
            doc_before = self.get_doc_before_save()
            if doc_before:
                changes = []
                # Track changed fields
                for field in ["processing_status", "quality_status", "batch_status"]:
                    if getattr(doc_before, field, None) != getattr(self, field, None):
                        changes.append(f"{field}: {getattr(doc_before, field)} ? {getattr(self, field)}")
                if changes:
                    comments = ", ".join(changes)
            
            # ⛔ THE SAME FIVE-MANDATORY CONTRACT AS log_batch_history() ABOVE.
            # This writer previously read `current_item_code` with NO fallback,
            # while its sibling at log_batch_history() already had one. On a
            # migrated L1 group batch (no work order) `current_item_code` is
            # empty, so THIS row blocked the parent's save — and because
            # frappe blames the parent for a child's missing field, the error
            # read "[Batch AMB, ...]: item_code" and pointed at a field that is
            # reqd=0 on the parent.
            #
            # ⛔⛔ AND THIS IS THE LIVE `log_batch_history`. The class defines it
            # TWICE (see the shadowed copy above); Python keeps the LAST, so this
            # one runs and that one never has. The shadowed copy already carried
            # the item_to_manufacture fallback — which is why the fallback looked
            # like established convention while the executing code had none.
            # Same family as the banked `batch_amb_validate` double-definition.
            #
            # ⚠ NO `hasattr` GUARDS HERE, deliberately. On a Document every
            # declared field returns True from hasattr, so `... if hasattr(...)`
            # can never take its else branch — it reads as protection and is
            # dead. The failure mode is an EMPTY value, which hasattr cannot see.
            # `plant` is therefore left BARE rather than given a fallback: there
            # is no honest value to default to, and a fabricated plant on an
            # audit row is worse than a refusal. (`current_item_code` has a real
            # alternate source, so it keeps its `or`; `quality_status` has a
            # domain default, so it keeps "Pending".)
            #
            # ⚠ MEASURED, so the next reader does not over-trust this: clearing
            # `current_plant2` and saving did NOT raise here — the row that
            # persisted carried the pre-clear value. Removing the dead guard is
            # therefore behaviour-preserving on the paths exercised, not a new
            # refusal. The claim "an empty plant now fails loudly" was tested and
            # NOT demonstrated; do not repeat it as though it were.
            history_entry = {
                "date": now_datetime(),
                "plant": self.current_plant2,
                "item_code": self.current_item_code or self.item_to_manufacture,
                "quality_status": self.quality_status or "Pending",
                "processing_action": action,
                "changed_by": frappe.session.user,
                "comments": comments,
                "system_generated": 1 if system_generated else 0
            }
            
            if not hasattr(self, 'processing_history'):
                self.processing_history = []
            self.append("processing_history", history_entry)
            return True
        except Exception as e:
            frappe.log_error(f"Error logging batch history: {str(e)}", "Batch AMB History")
            return False
    
    def notify_stakeholders(self):
        """Notify stakeholders about batch status changes"""
        try:
            # Get previous state to detect changes
            doc_before = self.get_doc_before_save()
            if not doc_before:
                return
            
            # Detect status changes
            status_changed = False
            old_status = None
            new_status = None
            
            # Check batch status change
            if doc_before.batch_status != self.batch_status:
                status_changed = True
                old_status = doc_before.batch_status
                new_status = self.batch_status
            
            # Check quality status change
            quality_changed = False
            old_quality = None
            new_quality = None
            
            if hasattr(self, 'quality_status') and hasattr(doc_before, 'quality_status'):
                if doc_before.quality_status != self.quality_status:
                    quality_changed = True
                    old_quality = doc_before.quality_status
                    new_quality = self.quality_status
            
            # If no changes, skip
            if not status_changed and not quality_changed:
                return
            
            # Build notification message
            notification_lines = []
            notification_lines.append(f"**Batch: {self.name}**")
            notification_lines.append(f"**Title:** {self.title or self.name}")
            notification_lines.append(f"**Item:** {self.item_to_manufacture} - {self.wo_item_name or ''}")
            
            if status_changed:
                notification_lines.append(f"**Status Change:** {old_status} ? {new_status}")
            
            if quality_changed:
                notification_lines.append(f"**Quality Status:** {old_quality} ? {new_quality}")
            
            notification_message = "\n".join(notification_lines)
            
            # Determine recipients
            recipients = set()
            
            # Add owner
            if self.owner:
                owner_email = frappe.db.get_value("User", self.owner, "email")
                if owner_email:
                    recipients.add(owner_email)
            
            # Add quality team for quality changes
            if quality_changed:
                quality_users = frappe.get_all("Has Role", 
                    filters={"role": ["in", ["Quality Manager", "Quality Inspector", "Quality Analyst"]]},
                    fields=["parent"])
                for user in quality_users:
                    email = frappe.db.get_value("User", user.parent, "email")
                    if email:
                        recipients.add(email)
            
            # Add production team for status changes
            if status_changed and new_status == "Completed":
                production_users = frappe.get_all("Has Role",
                    filters={"role": ["in", ["Production Manager", "Production User"]]},
                    fields=["parent"])
                for user in production_users:
                    email = frappe.db.get_value("User", user.parent, "email")
                    if email:
                        recipients.add(email)
            
            # Add work order owner if linked
            if self.work_order_ref:
                wo = frappe.get_doc("Work Order", self.work_order_ref)
                if wo.owner:
                    wo_email = frappe.db.get_value("User", wo.owner, "email")
                    if wo_email:
                        recipients.add(wo_email)
            
            # Send notifications
            if recipients:
                frappe.sendmail(
                    recipients=list(recipients),
                    subject=f"Batch {self.name} - Status Update",
                    message=f"""
                    <h3>Batch Status Update</h3>
                    <p>{notification_message}</p>
                    <br>
                    <p><a href="{get_url()}/app/batch-amb/{self.name}">View Batch</a></p>
                    <hr>
                    <p><em>This is an automated notification from the Batch Management System.</em></p>
                    """,
                    now=True,
                    delayed=False
                )
                
                # Log notification in history
                self.log_batch_history(
                    action="Notifications Sent",
                    comments=f"Notified {len(recipients)} stakeholder(s) about status change",
                    system_generated=True
                )
                
                return True
                
        except Exception as e:
            frappe.log_error(f"Error notifying stakeholders for batch {self.name}: {str(e)}", "Batch AMB Notification")
            return False
    def notify_manager_on_quantity_variance(self):
        """Notify manager if quantity variance exceeds threshold"""
        if not self.planned_qty or self.planned_qty <= 0:
            return
        
        # Calculate total net weight from containers or batch
        total_net = 0
        if self.container_barrels:
            total_net = sum(flt(b.net_weight) for b in self.container_barrels)
        else:
            total_net = self.total_net_weight or 0
        
        variance = total_net - self.planned_qty
        variance_percent = (variance / self.planned_qty) * 100 if self.planned_qty > 0 else 0
        
        # Only notify if variance exceeds 5%
        if abs(variance_percent) <= 5:
            return
        
        # Get manager emails
        managers = frappe.get_all("Has Role", 
            filters={"role": ["in", ["Production Manager", "Quality Manager"]]},
            fields=["parent"])
        
        recipients = []
        for m in managers:
            email = frappe.db.get_value("User", m.parent, "email")
            if email:
                recipients.append(email)
        
        # Add batch owner
        if self.owner:
            owner_email = frappe.db.get_value("User", self.owner, "email")
            if owner_email:
                recipients.append(owner_email)
        
        if recipients:
            status_icon = "⚠️" if variance > 0 else "📉"
            status_text = "Exceeded" if variance > 0 else "Under" if variance < 0 else "On Target"
            
            subject = f"{status_icon} Batch {self.name} Quantity Variance Alert - {status_text} by {abs(variance_percent):.1f}%"
            
            message = f"""
            <h3>Batch Quantity Variance Report</h3>
            <table border="0" cellpadding="5" style="border-collapse: collapse;">
                <tr><td><strong>Batch:</strong></td><td>{self.name}</td></tr>
                <tr><td><strong>Work Order:</strong></td><td>{self.work_order_ref or 'N/A'}</td></tr>
                <tr><td><strong>Item:</strong></td><td>{self.item_to_manufacture} - {self.wo_item_name or ''}</td></tr>
                <tr><td><strong>Planned Quantity:</strong></td><td>{self.planned_qty:.3f} kg</td></tr>
                <tr><td><strong>Actual Net Weight:</strong></td><td>{total_net:.3f} kg</td></tr>
                <tr><td><strong>Variance:</strong></td><td style="color: {'red' if variance > 0 else 'orange'}">{variance:+.3f} kg ({variance_percent:+.1f}%)</td></tr>
                <tr><td><strong>Status:</strong></td><td><strong>{status_text}</strong></td></tr>
            </table>
            <br>
            <p><a href="{frappe.utils.get_url()}/app/batch-amb/{self.name}">🔗 View Batch Details</a></p>
            <hr>
            <p><em>This is an automated notification from the Batch Management System.</em></p>
            """
            
            frappe.sendmail(
                recipients=list(set(recipients)),  # Remove duplicates
                subject=subject,
                message=message,
                now=True
            )
            
            # Log notification
            self.log_batch_history(
                action="Manager Notification",
                comments=f"Notified {len(recipients)} manager(s) about quantity variance of {variance:+.3f} kg ({variance_percent:+.1f}%)",
                system_generated=True
            )

    def update_planned_qty_from_work_order(self):
        """Update planned_qty from Work Order and check variance"""
        try:
            work_order_name = None

            if self.work_order_ref:
                work_order_name = self.work_order_ref
            elif self.work_order:
                work_order_name = self.work_order

            if work_order_name:
                wo_doc = frappe.get_doc("Work Order", work_order_name)
                if hasattr(wo_doc, "qty") and wo_doc.qty and flt(wo_doc.qty) > 0:
                    old_planned = self.planned_qty
                    self.planned_qty = flt(wo_doc.qty)

                    # Log if planned quantity changed
                    if old_planned and old_planned != self.planned_qty:
                        self.log_batch_history(
                            action="Planned Quantity Updated",
                            comments=f"Planned quantity changed from {old_planned} to {self.planned_qty} from Work Order {work_order_name}",
                            system_generated=True
                        )

                    # Check if current total net weight exceeds new planned quantity
                    if self.container_barrels:
                        total_net = sum(flt(b.net_weight) for b in self.container_barrels)
                        if total_net > self.planned_qty:
                            frappe.msgprint(
                                f"⚠️ Warning: Total net weight ({total_net:.3f} kg) exceeds planned quantity ({self.planned_qty:.3f} kg).\n"
                                f"Please adjust barrel weights or increase Work Order quantity.",
                                indicator="orange",
                                alert=True
                            )

                    return True
        except Exception:
            frappe.log_error(
                f"Error updating planned_qty from work order: {str(frappe.get_traceback())}"
            )
        return False
    def _sync_from_work_order(doc):
        """Backfill Batch AMB fields from linked Work Order without overwriting user values."""
        wo_ref = (
            getattr(doc, "work_order_ref", None)
            or getattr(doc, "work_order", None)
            or _get_field(doc, "work_order_ref", "workorderref")
        )
        if not wo_ref:
            return
    
        try:
            wo = frappe.get_doc("Work Order", wo_ref)
            production_item = getattr(wo, "production_item", None)
            bom_no = getattr(wo, "bom_no", None)
    
            item_name = None
            if production_item:
                item_name = frappe.db.get_value("Item", production_item, "item_name")
    
            if not getattr(doc, "planned_qty", None) and getattr(wo, "qty", None):
                doc.planned_qty = wo.qty
    
            if production_item:
                if not getattr(doc, "item_to_manufacture", None):
                    doc.item_to_manufacture = production_item
                if hasattr(doc, "main_item") and not getattr(doc, "main_item", None):
                    doc.main_item = production_item
                if hasattr(doc, "item_code") and not getattr(doc, "item_code", None):
                    doc.item_code = production_item
                if hasattr(doc, "original_item_code") and not getattr(doc, "original_item_code", None):
                    doc.original_item_code = production_item
                if hasattr(doc, "current_item_code") and not getattr(doc, "current_item_code", None):
                    doc.current_item_code = production_item
    
            if item_name:
                if hasattr(doc, "item_name") and not getattr(doc, "item_name", None):
                    doc.item_name = item_name
                if hasattr(doc, "wo_item_name") and not getattr(doc, "wo_item_name", None):
                    doc.wo_item_name = item_name
    
            if bom_no:
                if hasattr(doc, "bom_no") and not getattr(doc, "bom_no", None):
                    doc.bom_no = bom_no
                if hasattr(doc, "standard_bom_reference") and not getattr(doc, "standard_bom_reference", None):
                    doc.standard_bom_reference = bom_no
                if hasattr(doc, "bom_reference") and not getattr(doc, "bom_reference", None):
                    doc.bom_reference = bom_no
    
        except Exception:
            frappe.log_error(frappe.get_traceback(), "Batch AMB Work Order Backfill")

    def update_work_order_on_completion(self):
        """Update linked Work Order when batch is submitted"""
        if not self.work_order_ref:
            return
        
        try:
            wo = frappe.get_doc("Work Order", self.work_order_ref)
            
            # Calculate total net weight
            total_net = 0
            if self.container_barrels:
                total_net = sum(flt(b.net_weight) for b in self.container_barrels)
            else:
                total_net = self.total_net_weight or 0
            
            # Update Work Order
            if wo.status != "Completed":
                wo.produced_qty = total_net
                wo.status = "Completed"
                wo.save()
                
                self.log_batch_history(
                    action="Work Order Completed",
                    comments=f"Linked Work Order {wo.name} updated to Completed with produced qty {total_net:.3f} kg",
                    system_generated=True
                )
                
                frappe.msgprint(f"✅ Work Order {wo.name} has been marked as Completed", indicator="green")
                
        except Exception as e:
            frappe.log_error(f"Error updating Work Order: {str(e)}", "Batch AMB Work Order Sync")


    def update_processing_timestamps(self):
        """Automatically update timestamps based on status changes"""
        if hasattr(self, "processing_status") and self.has_value_changed(
            "processing_status"
        ):
            current_status = self.processing_status

            if current_status == "In Progress" and not self.actual_start:
                self.actual_start = now_datetime()

            if current_status in ["Quality Check", "Completed"] and not self.actual_completion:
                self.actual_completion = now_datetime()

            if current_status == "In Progress" and self.actual_completion:
                self.actual_completion = None

            if current_status in ["Draft", "Cancelled"]:
                if self.actual_start:
                    self.actual_start = None
                if self.actual_completion:
                    self.actual_completion = None

    # -----------------------------
    # Instance whitelisted methods
    # -----------------------------

    @frappe.whitelist()
    def start_processing(self):
        """Method to start processing"""
        if self.processing_status in ["Draft", "Scheduled"]:
            self.processing_status = "In Progress"
            self.actual_start = now_datetime()
            self.save()
            frappe.msgprint(_("Processing started successfully"))
            return True
        frappe.msgprint(
            _("Cannot start processing from current status: {0}").format(
                self.processing_status
            )
        )
        return False

    @frappe.whitelist()
    def pause_processing(self):
        """Method to pause processing"""
        if self.processing_status == "In Progress":
            self.processing_status = "On Hold"
            self.save()
            frappe.msgprint(_("Processing paused"))
            return True
        frappe.msgprint(_("Cannot pause processing from current status"))
        return False

    @frappe.whitelist()
    def resume_processing(self):
        """Method to resume processing"""
        if self.processing_status == "On Hold":
            self.processing_status = "In Progress"
            self.save()
            frappe.msgprint(_("Processing resumed"))
            return True
        frappe.msgprint(_("Cannot resume processing from current status"))
        return False

    @frappe.whitelist()
    def complete_processing(self):
        """Method to complete processing (move to Quality Check)"""
        if self.processing_status == "In Progress":
            self.processing_status = "Quality Check"
            self.actual_completion = now_datetime()
            self.save()
            frappe.msgprint(
                _("Processing completed, ready for quality check")
            )
            return True
        frappe.msgprint(_("Cannot complete processing from current status"))
        return False

    # TASKS-384 B3: the two whitelisted methods that set the quality status "Passed" / "Failed" by hand from the
    # lot are gone. The status is set by the lot's certificate (lot_quality.py).

    @frappe.whitelist()
    def cancel_processing(self):
        """Method to cancel processing"""
        if self.processing_status not in ["Completed", "Cancelled"]:
            self.processing_status = "Cancelled"
            self.save()
            frappe.msgprint(_("Processing cancelled"))
            return True
        frappe.msgprint(_("Cannot cancel processing from current status"))
        return False

    @frappe.whitelist()
    def schedule_processing(self, start_date, start_time=None):
        """Method to schedule processing"""
        if self.processing_status == "Draft":
            self.processing_status = "Scheduled"
            self.scheduled_start_date = start_date
            if start_time:
                self.scheduled_start_time = start_time
            self.save()
            frappe.msgprint(_("Processing scheduled for {0}").format(start_date))
            return True
        frappe.msgprint(_("Cannot schedule processing from current status"))
        return False

    @frappe.whitelist()
    def get_processing_timeline(self):
        """Get processing timeline for reporting"""
        timeline = []

        if self.actual_start:
            timeline.append(
                {
                    "event": "Processing Started",
                    "timestamp": self.actual_start,
                    "status": "In Progress",
                }
            )

        if self.actual_completion:
            timeline.append(
                {
                    "event": "Processing Completed",
                    "timestamp": self.actual_completion,
                    "status": "Quality Check",
                }
            )

        try:
            from frappe.desk.form.load import get_versions

            versions = get_versions(self.doctype, self.name)

            for version in versions:
                data = version.get("data")
                if data and "processing_status" in data:
                    timeline.append(
                        {
                            "event": f"Status changed to {data['processing_status']}",
                            "timestamp": version.get("creation"),
                            "status": data["processing_status"],
                        }
                    )
        except Exception:
            pass

        timeline.sort(key=lambda x: x["timestamp"] or "")

        return timeline

    @frappe.whitelist()
    def fixed_generate_serial_numbers(self, quantity=5, prefix=None):
        """
        Generate serial numbers for this batch.
        Called from client-side.
        """
        try:
            frappe.msgprint(
                f"Generating {quantity} serial numbers for {self.name} with prefix '{prefix}'"
            )
            # Your real logic here...
            return {
                "status": "success",
                "message": f"Generated {quantity} serial numbers",
                "batch_name": self.name,
            }
        except Exception as e:
            frappe.log_error(
                f"Error in fixed_generate_serial_numbers: {str(e)}"
            )
            frappe.throw(f"Error generating serial numbers: {str(e)}")

    @frappe.whitelist()
    def get_processing_metrics(self):
        """Get processing metrics for analytics"""
        metrics = {
            "planned_quantity": self.planned_qty
            if hasattr(self, "planned_qty")
            else 0,
            "processed_quantity": self.processed_quantity
            if hasattr(self, "processed_quantity")
            else 0,
            "yield_percentage": self.yield_percentage
            if hasattr(self, "yield_percentage")
            else 0,
            "processing_status": self.processing_status
            if hasattr(self, "processing_status")
            else "Draft",
            "quality_status": self.quality_status
            if hasattr(self, "quality_status")
            else "Pending",
            "schedule_adherence": self.calculate_schedule_adherence(),
            "efficiency": self.calculate_efficiency(),
        }

        return metrics

    def calculate_schedule_adherence(self):
        """Calculate how well processing adhered to schedule"""
        if not self.scheduled_start_date or not self.actual_start:
            return 0

        scheduled = getdate(self.scheduled_start_date)
        actual = getdate(self.actual_start)

        if scheduled == actual:
            return 100
        elif actual > scheduled:
            days_late = (actual - scheduled).days
            return max(0, 100 - (days_late * 10))
        else:
            days_early = (scheduled - actual).days
            return min(100 + (days_early * 5), 120)

    def calculate_efficiency(self):
        """Calculate processing efficiency"""
        if not self.actual_start or not self.actual_completion:
            return 0

        start = get_datetime(self.actual_start)
        end = get_datetime(self.actual_completion)

        processing_time = (end - start).total_seconds() / 3600

        if (
            hasattr(self, "processed_quantity")
            and self.processed_quantity
            and processing_time > 0
        ):
            efficiency = flt(self.processed_quantity) / processing_time * 100
            return min(efficiency, 200)

        return 0


# ==================== MANUFACTURING BUTTON METHODS ====================


@frappe.whitelist()
def create_bom_with_wizard(batch_name, options=None):
    """Create BOM with wizard options - MAIN MANUFACTURING BUTTON - FIXED VERSION"""
    try:
        print(f"🚀 BOM Creation started for batch: {batch_name}")

        batch = frappe.get_doc("Batch AMB", batch_name)

        if not batch.item_to_manufacture:
            return {"success": False, "message": "No item to manufacture specified"}

        if options and isinstance(options, str):
            options = json.loads(options)
        options = options or {}

        bom_quantity = (
            batch.planned_qty
            or batch.batch_quantity
            or batch.total_net_weight
            or 1000
        )

        item = frappe.get_doc("Item", batch.item_to_manufacture)
        uom = item.stock_uom

        print(f"📦 Item: {batch.item_to_manufacture}")
        print(f"⚖️ Quantity: {bom_quantity} {uom}")

        existing_bom = frappe.db.get_value(
            "BOM",
            {"item": batch.item_to_manufacture, "is_active": 1},
            "name",
        )

        if existing_bom:
            print(f"⚠️ BOM already exists: {existing_bom}")
            return {
                "success": True,
                "bom_name": existing_bom,
                "item_code": batch.item_to_manufacture,
                "qty": bom_quantity,
                "uom": uom,
                "item_count": 1,
                "exists": True,
                "message": f"BOM already exists: {existing_bom}",
            }

        bom_data = {
            "item": batch.item_to_manufacture,
            "quantity": bom_quantity,
            "uom": uom,
            "is_active": 1,
            "is_default": 1,
            "with_operations": 0,
            "currency": "MXN",
            "company": "AMB-Wellness",
            "custom_golden_number": batch.custom_golden_number,
            "custom_batch_reference": batch.name,
        }

        print(f"📝 Creating BOM with data: {bom_data}")

        bom = frappe.new_doc("BOM")
        bom.update(bom_data)

        if frappe.db.exists("Item", "M033"):
            bom.append(
                "items",
                {
                    "item_code": "M033",
                    "item_name": "Aloe Vera Gel",
                    "qty": bom_quantity * 0.05,
                    "uom": "Kg",
                    "rate": 0,
                },
            )
            print("➕ Added raw material: M033")
        else:
            bom.append(
                "items",
                {
                    "item_code": "0202",
                    "qty": bom_quantity * 0.05,
                    "uom": "Kg",
                    "rate": 0,
                },
            )
            print("➕ Added fallback raw material: 0202")

        if options.get("include_packaging", 1):
            packaging_item = options.get("primary_packaging", "E001")
            if frappe.db.exists("Item", packaging_item):
                packages_count = options.get("packages_count", 1)
                bom.append(
                    "items",
                    {
                        "item_code": packaging_item,
                        "qty": packages_count,
                        "uom": "Nos",
                        "rate": 0,
                    },
                )
                print(f"➕ Added packaging: {packaging_item} x {packages_count}")

        bom.insert()
        frappe.db.commit()

        print(f"✅ BOM created successfully: {bom.name}")

        return {
            "success": True,
            "bom_name": bom.name,
            "item_code": batch.item_to_manufacture,
            "qty": bom_quantity,
            "uom": uom,
            "item_count": len(bom.items),
            "exists": False,
            "message": f"BOM created successfully: {bom.name}",
        }

    except Exception as e:
        frappe.log_error(f"BOM Creation Error for {batch_name}: {str(e)}")
        print(f"❌ BOM Creation Error: {str(e)}")
        return {"success": False, "message": f"Error creating BOM: {str(e)}"}


@frappe.whitelist()
def create_work_order_from_batch(batch_name):
    """Create Work Order from Batch"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)

        if not batch.item_to_manufacture:
            return {"success": False, "message": "No item to manufacture specified"}

        wo = frappe.new_doc("Work Order")
        wo.production_item = batch.item_to_manufacture
        wo.qty = batch.planned_qty or batch.batch_quantity or 1
        wo.bom_no = batch.bom_template
        wo.planned_start_date = batch.production_start_date
        wo.company = batch.company or frappe.defaults.get_user_default("Company")

        wo.insert()

        batch.work_order_ref = wo.name
        batch.save()

        return {
            "success": True,
            "work_order": wo.name,
            "message": f"Work Order {wo.name} created successfully",
        }

    except Exception as e:
        frappe.log_error(f"Work Order Creation Error: {str(e)}")
        return {"success": False, "message": str(e)}

@frappe.whitelist()
def create_child_batch(parent_name, child_level):
    """
    Create a child batch (Level 2 sublot or Level 3 container) from a parent.
    Copies all necessary fields from the parent to maintain hierarchy.
    
    :param parent_name: Name of the parent Batch AMB document
    :param child_level: '2' for sublot, '3' for container

    ⭐⭐ THE GATE STATEMENT (VMG-O O-13) — what this function's guarantees cover,
    and what they do not:

      GUARDED: the `validate()` document lifecycle. Anything minting a child
               through this whitelisted endpoint gets an attributable failure
               instead of a silent one.

      ⛔ NOT GUARDED — F-43 doors ① and ③, which bypass validate() entirely:
         ① frappe.db.set_value / doc.db_set  — writes the column directly; no
            validate(), no save cycle. 74 + 40 live uses across the amb apps.
         ③ raw frappe.db.sql("UPDATE …")     — no ORM at all; no validate, no
            hooks, no docstatus rules.
         A row written by either door never reaches this handler, so nothing
         here can make those writes attributable. Naming them is the point:
         this is a fence on one path, not on the field.

      The DOUBLE-MINT (VMG-O §6), as it stands since TASKS-426 (this paragraph
         said until the review of TASKS-426 that the fence had no lock and
         that the class was open):
         CLOSED for a level 1 number: the L1 golden fence is a LOCKING read
           (`FOR UPDATE`, decision 452), asked for a minted number and for
           one that a new or changed level 1 record carries, so
           two requests at the same moment cannot both become the holder of
           one number; and one Work Order cannot get two Lots
           (`create_lot_from_work_order` looks with the same lock).
         CLOSED for the second button: the DB Client Script "Batch L2" ships
           disabled (TASKS-425), and "Batch L1" too (TASKS-426).
         CLOSED for a record marked "Migrated" (TASKS-427, decision 458):
           it is fenced like every other level 1 record that keeps the
           number it carries (`set_batch_naming` and its mirror).
         ⛔ STILL OPEN, by design: there is no unique
           index on (parent_batch_amb, custom_batch_level): a
           parent has many children of one level, and all of them carry
           their Lot's number. Two presses of this function make two
           children; what tells them apart is the title, whose sibling read
           is a locking read too (`_sibling_titles`).

      The TITLE (VMG-O O-8′), as it stands since TASKS-426: the composer is
         the module's `compose_title` (`BatchAMB.auto_set_title` calls it, and
         so does the `before_save` hook for a record loaded without the
         class). It writes only an EMPTY title (decision 450): a caller-set
         title now SURVIVES `before_save`, except on a new record when a
         sibling already holds it. A composed sibling title is at most 60
         characters and keeps its number whole (the prefix is trimmed, not
         the result), so two siblings never share one, whatever the length
         of the parent's title.
    """
    child = None
    # TASKS-438 item E.3 (decision 526): when the database refuses a statement of the attempt with the
    # framework's deadlock class (1213, or 1020 with snapshot isolation on; measured on the scratch site: a
    # Container against a "create Lot", the naming series' read in Frappe's `getseries`), the WHOLE attempt is
    # made once more (`_once_more_after_a_conflict`), from a new document and a parent read again; refused
    # again, one sentence, "press the button again", with no Error Log row. Only when it is safe to end the
    # transaction here, read before the attempt (`_may_make_it_once_more`); otherwise the error goes to the
    # generic handler below, as before.
    may_try_again = _may_make_it_once_more()
    said_before = _messages_now()

    def attempt(again):
        nonlocal child
        child = None
        parent = frappe.get_doc("Batch AMB", parent_name)

        # Create new child batch
        child = frappe.new_doc("Batch AMB")
        
        # ============================================================
        # 1. HIERARCHY FIELDS
        # ============================================================
        child.custom_batch_level = child_level
        child.parent_batch_amb = parent.name
        
        # ============================================================
        # 2-5. WHAT A CHILD TAKES FROM ITS PARENT (TASKS-426 item E: one list, `CHILD_FIELDS_FROM_PARENT`)
        # ============================================================
        # The button's child is a blank record: every listed field is the parent's.
        _take_from_parent(child, parent, keep_what_was_sent=False)
        # TASKS-427 item A.6 (decision 464): the Work Order is the LOT's, also for a Container made under a
        # Sub-lot whose stored Work Order is another (an older record): the button's child is never refused for
        # a Work Order nobody chose
        child.work_order_ref = work_order_of(lot_above(parent.name)) or child.work_order_ref
        # TASKS-448 site run, defect 2: read above WITHOUT a lock; the insert takes the Lot's under lock in its place
        child.flags[LOT_WORK_ORDER_FILLED_FLAG] = child.work_order_ref
        # TASKS-391, decision 343: a new child starts with NO certificate link. The parent's `coa_reference` /
        # `coa_amb` are not copied, and `coa_amb2` is left empty too: a link names the certificate approved
        # for THAT record (lot_quality writes it at the approval, on that record only). Readers of a child's links:
        # the BOM formula COA lookup reads the ROOT's links, not the child's (amb_w_tds bom_formula `_resolve_coa`
        # -> `_batch_root`); Sample Request AMB prefills its `coa_amb` from the lot record it names only when that
        # record has one, and its two checks compare only when the record has one (sample_request_amb.py
        # `validate_batch_consistency`, `validate_coa_from_batch`); the certificate pickers, `standing_certificates`
        # and the release (lot_quality) read the certificates' `batch_reference` and the lot's `released_by*`,
        # never these links. TASKS-426 item E: the three links are emptied at the insert, for every path
        # (`lot_quality.born`).

        # ============================================================
        # 6. QUALITY STATUS FIELDS
        # ============================================================
        # Set at the insert below (lot_quality.insert_child -> `born`). TASKS-390, decision 336: a child is born
        # Pending with no certificate; under a record whose status comes from a certificate (approved before the
        # child existed) it gets one history row "created after approval of <certificate>: Pending until
        # certified". TASKS-391/392, decisions 342 and 344: except a container (level 3) directly under a lot or a
        # sub-lot whose status comes from a certificate: it takes that record's certificate verdict as
        # "Inherited", with one history row "created after approval of <certificate>: inherits from <parent>".

        # ============================================================
        # 7. RESET CHILD-SPECIFIC FIELDS (Start fresh)
        # ============================================================
        child.processed_quantity = 0
        child.processing_history = []
        child.container_barrels = []
        child.batch_status = "Draft"

        # Insert the document. TASKS-426 item E (decision 453): the parent is judged at the insert (exists,
        # readable by the user, exactly one level above: `batch_amb_before_insert`), before a name is taken from
        # the series; and the parent's group flag (bug 119J: the tree shows children of a group only) is set
        # AFTER the child was inserted (`batch_amb_after_insert`), no longer here before it. A refusal therefore
        # leaves the parent as it was, also when this function reports it as a result and the request commits.
        try:
            lot_quality.insert_child(child, parent)
        finally:
            child.flags.pop(LOT_WORK_ORDER_FILLED_FLAG, None)  # used at the insert (`carry_lots_work_order`)

    refused_twice = False
    try:
        if child_level not in ['2', '3']:
            return {"success": False, "message": "Invalid child level. Must be '2' or '3'"}

        try:
            _once_more_after_a_conflict(attempt, may_try_again, said_before)
        except Exception as error:
            # TASKS-448 item C.3: the database's 1213/1020, or a hook's conversion of it (`_ends_an_attempt`)
            if not _ends_an_attempt(error) or not may_try_again:
                raise  # not safe to try again: to the handlers below, as before TASKS-438
            refused_twice = True  # the sentence below, outside every handler: no Error Log row

        # ⛔ THE :1841-1842 PAIR WAS REMOVED HERE (LOOP-4, VMG-O O-6).
        # It read:
        #       child.set_batch_naming()   # "Regenerate naming ... based on level"
        #       child.save()
        # `set_batch_naming` returns immediately for any level != "1" (see :635-640),
        # and a child is ALWAYS level 2 or 3 — so the call was a no-op and the save
        # persisted a change that never happened. That save was also the second of
        # two throw points under one handler, and the dangerous one: the row was
        # ALREADY inserted, and on a POST the request commits at the end regardless
        # (frappe/app.py), so a throw there left a COMMITTED ROW behind a reported
        # failure. Removing it removes the throw point, which is why this cargo can
        # claim O-5 structurally rather than by catching harder.

        if not refused_twice:
            frappe.db.commit()

            return {"success": True, "name": child.name, "message": f"Level {child_level} batch created successfully"}

    except frappe.ValidationError as e:
        # TASKS-448 item C.3: a hook's conversion of a refusal of the database (`_refused_by_the_database`), when it
        # was not safe to try again: raised as it is, with no Error Log row (a refusal, not a defect)
        if _refused_by_the_database(e):
            raise
        # ⭐ WHAT THIS HANDLER GUARANTEES (VMG-O O-3/O-4): a failure is SURFACED to
        # the caller AND names the series value that was consumed. The desk shows
        # `r.message.message` (batch_amb.js:1918), so this string is what a human
        # reads.
        #
        # ⛔ AND WHAT IT DOES NOT DO — stated so a green is not over-read (O-7):
        # this is RECORD-THE-NAME, not validate-before-consume. Frappe consumes the
        # series in `set_new_name` (document.py:442) and only then runs `_validate`
        # (:448); the length check lives at base_document.py:1212 and THROWS rather
        # than truncating. Both are framework frames below anything this function
        # may touch, so the name is already gone by the time we see the error. What
        # changes is that the gap is now ATTRIBUTABLE instead of invisible.
        consumed = getattr(child, "name", None)
        detail = f"{e}"
        if consumed:
            detail = f"{detail} [series value consumed and not used: {consumed}]"
        frappe.log_error(
            f"Error creating child batch: {detail}", "Child Batch Creation"
        )
        return {"success": False, "consumed_name": consumed, "message": detail}

    except frappe.PermissionError:
        # TASKS-426 item E: a parent the user may not read (judged at the insert) is a refusal, not a defect:
        # raised as it is, with no Error Log row.
        raise

    except Exception as e:
        # ⛔ NOT A BARE SWALLOW. Anything that is not a ValidationError is a defect
        # we have not characterised, so it is logged with the same attribution and
        # then RE-RAISED — the caller gets a real traceback and the request fails
        # loudly. The old code returned {"success": False} for every exception in a
        # 94-line body, which is how a zero-mint became indistinguishable from a
        # validation refusal.
        consumed = getattr(child, "name", None)
        frappe.log_error(
            f"Unhandled error creating child batch"
            f"{f' [series value consumed: {consumed}]' if consumed else ''}: {e}",
            "Child Batch Creation",
        )
        raise

    # TASKS-438 item E.3: refused by the database twice. Both attempts were rolled back: nothing was written.
    frappe.throw(
        _(
            "No {0} was created under {1}, because another lot record was being created or saved at the same "
            "moment. Nothing was changed; press the button again."
        ).format(_level_label(child_level), parent_name),
        title=_("No record was created"),
    )


# ----------------------------------------------------------------------------------------------------------------
# TASKS-425 item A (decisions 439, 443, 444): the hierarchy button of the lot form
# ----------------------------------------------------------------------------------------------------------------
# One button adds a record by level: 1 Lot, 2 Sub-lot, 3 Container. Level 4 (barrel serials) is not added here.
#   * a Sub-lot or a Container goes through `create_child_batch` -> `lot_quality.insert_child`, which hold the
#     ruled rules of a new child (Pending, no certificate link, a late container inherits, one history row);
#   * a Lot is created from a Work Order by `create_lot_from_work_order`, the one writer of that;
#   * the parents the dialog may offer come from `hierarchy_parents`; `create_hierarchy_record` judges the parent
#     again, whatever the form sent.
# Who may use it: `create_child_batch` checks no permission of its own; its insert does (create on Batch AMB).
# The same holds here, plus read on the lot record the choice list is asked for and read on the Work Order a
# Lot is made from. Nothing runs with ignore_permissions.
HIERARCHY_LEVELS = ("1", "2", "3")
WORK_ORDER_STATUSES_REFUSED = ("Stopped", "Closed", "Cancelled")
_LOT_ROW_FIELDS = ["name", "title", "custom_batch_level", "parent_batch_amb"]


def _level_of(row):
    """The level of a lot record as text; an empty level is level 1 (`str(level or "1")`, as the minter)."""
    return str((row or {}).get("custom_batch_level") or "1")


def _level_as_sent(value):
    """The level a request SENT, as text, for a rule that judges a change of level (TASKS-453, second read, finding
    1). Only an absent level (None) and an empty text ("" after a strip) are level 1, as `_level_of` reads them; the
    number 1 (1 or 1.0) is "1". Every other value is its own text (`str(value).strip()`): a JSON `0`, `false` or
    `0.0` is "0", "False", "0.0", NOT level 1. `_level_of` (`level or "1"`) reads those as 1, but Frappe stores them
    as they are (its Select check skips a falsy value, and no default fills a value that is not None), and every
    SQL look of a Lot (`IS NULL OR IN ('', '1')`) then no longer counts the record."""
    if value is None:
        return "1"
    if isinstance(value, str):
        return value.strip() or "1"
    if isinstance(value, int | float) and not isinstance(value, bool) and value == 1:
        return "1"
    return str(value).strip()


def _level_number(level):
    try:
        return int(level)
    except (TypeError, ValueError):
        return 0


def _level_label(level):
    return {"1": _("Lot"), "2": _("Sub-lot"), "3": _("Container")}.get(str(level)) or _("Level {0}").format(level)


def _lot_row(name):
    if not name or not isinstance(name, str):
        return None
    return frappe.db.get_value("Batch AMB", name, _LOT_ROW_FIELDS, as_dict=True)


def _parent_label(name, title):
    """How a parent is shown in the hierarchy dialog (TASKS-426 item H.2): the record's NAME, and its title
    beside it when it has one of its own. The name is unique, so two entries can always be told apart, also
    when their titles are the same."""
    return f"{name} ({title})" if title and title != name else name


def _parent_entry(row):
    name = row.get("name")
    title = row.get("title") or name
    return {"name": name, "title": title, "label": _parent_label(name, title)}


@frappe.whitelist()
def hierarchy_parents(lot, level):
    """The records that may be the parent of a new record of `level` ("2" Sub-lot, "3" Container), asked from the
    lot record `lot`: a list of {"name", "title", "label"}, in the order to offer them. "label" is what the dialog
    shows: the name, with the title beside it (`_parent_label`).

    A parent is exactly one level above the new record. It is looked for where the user is:
      * `lot` itself, when it is one level above;
      * else the record of that level on the chain above `lot` (a Sub-lot asked from a Sub-lot goes under that
        Sub-lot's Lot; a Container asked from a Container goes beside it, under its Sub-lot);
      * else, when `lot` is two levels above (a Container asked from a Lot), the Sub-lots directly under `lot`:
        none, one, or several; several is the one real choice.
    One entry: the form prefills it and asks nothing. No entry: there is no valid parent (a Container asked from a
    Lot with no Sub-lot). A Lot (level "1") has no parent: the list is empty.

    Read-only. The user must be able to read `lot`; a parent the user may not read is not named.

    TASKS-444 item N5 (decision 560): a name the user may not read and a name that does not exist get the SAME
    answer, `_refuse_unreadable_or_missing_lot`: one sentence, one error class (Frappe's permission error), so
    the answer does not tell whether a record of that name exists. Until this task a missing name was told
    "does not exist" (a validation error) and an unreadable one got Frappe's permission refusal."""
    level = str(level or "")
    if level not in ("2", "3"):
        return []
    here = _lot_row(lot)
    if not here or not _may_read_lot_record_quietly(here.get("name")):
        _refuse_unreadable_or_missing_lot(lot)
    wanted = _level_number(level) - 1
    found = []
    if _level_number(_level_of(here)) == wanted - 1:
        found = frappe.get_list(
            "Batch AMB",
            filters={"parent_batch_amb": here.get("name"), "custom_batch_level": str(wanted)},
            fields=["name", "title"],
            order_by="name asc",
            limit_page_length=0,
        )
    else:
        row, seen = here, set()
        while row and row.get("name") not in seen and _level_number(_level_of(row)) >= wanted:
            if _level_number(_level_of(row)) == wanted:
                found = [row]
                break
            seen.add(row.get("name"))
            row = _lot_row(row.get("parent_batch_amb"))
    return [
        _parent_entry(row)
        for row in found
        if row.get("name") == here.get("name") or _may_read_lot_record_quietly(row.get("name"))
    ]


def _may_read_lot_record_quietly(name):
    """`frappe.has_permission("Batch AMB", "read", name)` for the user, with NOTHING left in
    `frappe.local.message_log` (TASKS-444 second read, finding 1).

    Asking without `throw` is not enough. In Frappe 16.17.5, when the record-level check fails,
    `frappe/permissions.py` asks `has_permission(doc.doctype)` with the default `print_logs=True` to build its
    log line, and that inner call's decorator `msgprint`s "User ... does not have doctype access via role
    permission for document Batch AMB" for a user with no role read on the type. That message came only for a
    record that EXISTS, so it told an unreadable name from a missing one; for a parent it could even name a record
    the dialog leaves out. So the log is noted before the question and every entry it added is taken out after
    (`_messages_now`, `_forget_messages_since`: by identity, so entries that were there before stay; when
    `frappe.flags.mute_messages` is set Frappe appends nothing, and nothing is taken out, so no earlier message
    is lost, as a "clear the last message" would)."""
    said_before = _messages_now()
    try:
        return frappe.has_permission("Batch AMB", "read", name)
    finally:
        _forget_messages_since(said_before)


def _may_read_lot_record_or_not(name):
    """`_may_read_lot_record_quietly(name)`, where a record that cannot be loaded (Frappe's `DoesNotExistError`: gone
    since the row was read, or not in this request's snapshot) counts as not readable: the caller then refuses it
    as missing or unreadable, with the same sentence (TASKS-446 item B.4). The helper has already taken back the
    "not found" message."""
    try:
        return _may_read_lot_record_quietly(name)
    except frappe.DoesNotExistError:
        return False


def _refuse_unreadable_or_missing_lot(name):
    """TASKS-444 item N5 (decision 560): the one refusal of a lot record that the user may not read OR that does not
    exist, so that the two cannot be told apart: the same sentence, the same error class (Frappe's
    `PermissionError`, HTTP 403), nothing else said. Read is asked before this by `_may_read_lot_record_quietly`,
    which leaves no message of Frappe's beside this one.

    The name is the caller's, so it is escaped (TASKS-446, second read, finding 8): the desk shows a thrown
    message as markup. As the certificates app's `release_preview._certificate`."""
    frappe.throw(
        _("You may not read lot record {0}, or it does not exist.").format(escape_html(name)),
        frappe.PermissionError,
    )


def _refuse_wrong_parent(level, parent, check_read=True):
    """The server's own judgement of the parent of a new Sub-lot or Container, whatever the form sent: it exists,
    the user may read it, and it is exactly one level above.

    TASKS-426 item E (decision 453): asked at the INSERT of every record of level 2 or more, by any path
    (`batch_amb_before_insert`); `create_hierarchy_record` still asks first, so that the button's refusal comes
    before anything is prepared. `check_read` False only for an insert made with `ignore_permissions`.

    Read on the parent (review of TASKS-425): `create_child_batch` loads the parent and copies fields from it
    into the child, which the user then opens; without this check a user could name a record they may not read
    and read those fields off the child. Asked before the level is judged, so that the refusal of a wrong level
    (which names the parent's level) tells nothing about a record the user may not read."""
    if not parent or not isinstance(parent, str):
        frappe.throw(_("A {0} needs a parent record.").format(_level_label(level)))
    row = _lot_row(parent)
    if not row:
        frappe.throw(_("Lot record {0} does not exist.").format(parent))
    if check_read:
        frappe.has_permission("Batch AMB", "read", row.get("name"), throw=True)
    wanted = str(_level_number(level) - 1)
    if _level_of(row) != wanted:
        frappe.throw(
            _("{0} cannot be the parent of a {1}: it is a {2}, and a {1} goes under a {3}.").format(
                parent, _level_label(level), _level_label(_level_of(row)), _level_label(wanted)
            ),
            title=_("Not a valid parent"),
        )


def lot_of_work_order(work_order, for_update=False, leave_out=None):
    """The name of a level 1 lot record that names this Work Order (`work_order_ref` or `work_order`), or None.
    Level 1 as the golden number fence reads it: an empty level counts. Any docstatus: a cancelled lot record
    still holds its golden number. Of several, the first by `creation`, then by name.

    Without `for_update`: one plain read over both fields, for a caller that only asks: an OR over two
    columns, each with its own Search Index since TASKS-437 item D.1; the database may merge the two indexes
    or walk the table. It takes no lock either way. Of several with the same `creation`, the first by name
    (review of TASKS-437, finding 5), as the look under lock picks: the refusal that follows a refused
    locking read names the same Lot.

    `for_update` (TASKS-426 item D, decision 452; TASKS-433 item C.1, decision 484; TASKS-437 item D.1,
    decision 510): the look of the one writer of a Lot from a Work Order, `_lot_of_work_order_under_lock`:
    the same answer, read in two locking statements, one per field, so that each field's index can serve
    the statement that reads it.

    `leave_out` (TASKS-446 item B.5, the re-point at a save): the name of a record that is not counted, the
    record being saved itself. Under lock the statements are unchanged (they still read and lock the record
    left out) and it is dropped from their answer; the plain read leaves it out in its WHERE."""
    if for_update:
        return _lot_of_work_order_under_lock(work_order, leave_out=leave_out)
    if leave_out:
        rows = frappe.db.sql(
            """SELECT name FROM `tabBatch AMB`
               WHERE (work_order_ref = %s OR work_order = %s)
                 AND (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))
                 AND name != %s
               ORDER BY creation ASC, name ASC
               LIMIT 1""",
            (work_order, work_order, leave_out),
        )
        return rows[0][0] if rows else None
    rows = frappe.db.sql(
        """SELECT name FROM `tabBatch AMB`
           WHERE (work_order_ref = %s OR work_order = %s)
             AND (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))
           ORDER BY creation ASC, name ASC
           LIMIT 1""",
        (work_order, work_order),
    )
    return rows[0][0] if rows else None


def _lot_of_work_order_under_lock(work_order, leave_out=None):
    """`lot_of_work_order(..., for_update=True)` (TASKS-433 item C.1, decision 484). Until this task it was
    ONE locking statement over `work_order_ref = %s OR work_order = %s`, ordered by `creation`: no index
    could serve the OR, so it walked and locked the whole lot table, and with `innodb_snapshot_isolation` ON
    any lot record committed meanwhile refused it (error 1020). The same set of records is now read in two
    statements, and the answer is the first of both by `creation` (then by name), as before:

      1. the records that name the Work Order in `work_order_ref`: a LOCKING read (`FOR UPDATE`) on that
         column alone, which its Search Index (`work_order_ref_index`) can serve. It answers from what is
         committed now and locks what it reads until the request ends: the index entries of this Work Order
         (its Lot, and the Sub-lots and Containers that carry the Lot's Work Order), their rows, and the gap
         of the index where another record naming this Work Order would go; for a Work Order no record
         names, that gap only. No ORDER BY and no LIMIT in the statement, so that nothing invites the
         optimizer to walk the table by `creation`; the first is chosen here. No index is named in the
         statement: on a site not yet migrated it is the table walk it was.
      2. the records that name it ONLY in the older `work_order` (`work_order_ref` empty or another Work
         Order): since TASKS-437 item D.1 (decision 510) a LOCKING read too, which the Search Index on
         `work_order` (`work_order_index`) can serve, written like statement 1: the indexed column compared
         bare, no ORDER BY, no LIMIT, no index named. It locks the entries of that index that carry this
         Work Order (whatever their `work_order_ref` and level: the database locks what it reads before the
         rest of the WHERE is applied), their rows, and the gap where another such record would go. So a
         record that names the Work Order in the older field only and was committed after this request's
         first read is now read (setting 0) or refuses the read (setting 1: error 1020, the creator's plain
         look then names it); one being written and not yet committed makes this read wait for its end;
         and one inserted or re-pointed to this Work Order after this read waits for this request's end.
         Until TASKS-437 it was a plain read that walked the table: it saw none of these.
         On a site not yet migrated it is a locking walk of the table, as the one statement was.
         So this code and the migrate that adds `work_order_index` go in together: no worker runs this code
         before that ALTER (review of TASKS-437, finding 3).

    The two sets are disjoint and together are exactly what the one statement read: `A OR B` is `A`, or
    `B AND NOT A`, and `NOT (work_order_ref = x)` is `work_order_ref IS NULL OR work_order_ref <> x`."""
    named = frappe.db.sql(
        """SELECT name, creation FROM `tabBatch AMB`
           WHERE work_order_ref = %s
             AND (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))
           FOR UPDATE""",
        (work_order,),
    )
    older = frappe.db.sql(
        """SELECT name, creation FROM `tabBatch AMB`
           WHERE work_order = %s
             AND (work_order_ref IS NULL OR work_order_ref <> %s)
             AND (custom_batch_level IS NULL OR custom_batch_level IN ('', '1'))
           FOR UPDATE""",
        (work_order, work_order),
    )
    rows = [row for row in (*(named or ()), *(older or ())) if not leave_out or row[0] != leave_out]
    if not rows:
        return None
    # the first by creation, then by name; a row without a creation (never stored so) before the others
    return min(rows, key=lambda row: (row[1] is not None, row[1], row[0]))[0]


WORK_ORDER_FIELDS_FOR_A_LOT = ["name", "docstatus", "status", "production_item", "company"]

#: TASKS-437 item D.1, after the review's finding 1 (its option 4): the creator's locking read of the row of
#: Frappe's naming series that its new Lot will take. The statement Frappe's `getseries` sends for that row
#: (Frappe 16.17.5 `frappe/model/naming.py:412`), written out.
SERIES_ROW_LOCK = "SELECT `current` FROM `tabSeries` WHERE `name` = %s FOR UPDATE"

#: TASKS-438 item E.4 (decision 527): the row of that naming series, inserted with `current` 0 when it is missing,
#: sent before `SERIES_ROW_LOCK`. On a row that exists it changes nothing: `current` = `current` is the stored
#: value (the inserted 0 would be `VALUES(current)`), so the counter stays as it is. Frappe has no function for
#: this: `NamingSeries.update_counter` (frappe/model/naming.py:125) reads, then inserts (a concurrent insert of
#: the same key would end that with a duplicate-key error), then sets the counter to a number it is given.
SERIES_ROW_INSERT_IF_MISSING = (
    "INSERT INTO `tabSeries` (`name`, `current`) VALUES (%s, 0) ON DUPLICATE KEY UPDATE `current` = `current`"
)


def naming_series_key(doc, doctype="Batch AMB"):
    """The `name` of the row of `tabSeries` that Frappe 16.17.5 reads under lock (`getseries`) when it names
    `doc` at its insert, or None when `doc` will not be named by a naming series.

    Frappe's own path (`frappe/model/naming.py`): `set_new_name` (141) -> `set_name_from_naming_options` for an
    `autoname` that begins with "naming_series:" (226) -> `set_name_by_naming_series` (260): the record's
    `naming_series`, or the DocType's default (`get_default_naming_series`, 474), plus ".#####" (268) ->
    `make_autoname` -> `NamingSeries(...).generate_next_name` (80) -> `parse_naming_series(parts, doc=doc)`
    (326), which hands the text built before the first "#" part to `getseries` (358) as the key. The same
    functions are called here, with the same document, and a counter that only records that key and reads
    nothing (Frappe's own `NamingSeries.get_prefix`, 87, does the same, but without the document). So a part
    that an app parses (`naming_series_variables`: ERPNext parses YY, WW and others, from the document's
    posting date where a setting says so) is parsed as at the insert. Only the two lines that choose the path
    are written out here: the "naming_series:" test of `autoname` and the ".#####".

    Not seen here, so the key may then not be the insert's (the lock is then on a row the insert does not
    take, and nothing else changes): a Document Naming Rule for the DocType (`set_naming_from_document_naming_
    rule`, 186) and an `autoname` or `before_naming` method (none on Batch AMB); a change of the date parts
    between this call and the insert (midnight at the end of a week, for "WW"); a `before_insert` hook that
    changes `naming_series` (none on Batch AMB)."""
    meta = frappe.get_meta(doctype)
    if not str(getattr(meta, "autoname", None) or "").lower().startswith("naming_series:"):
        return None
    series = doc.get("naming_series") or frappe_naming.get_default_naming_series(doctype)
    if not series:
        return None
    keys = []

    def counter(key, digits):
        keys.append(key)
        return "#" * digits

    frappe_naming.parse_naming_series(
        frappe_naming.NamingSeries(series + ".#####").series.split("."), doc=doc, number_generator=counter
    )
    return keys[0] if keys else None


def _lock_the_naming_series_row(doc):
    """TASKS-437 item D.1 (review finding 1, option 4): the row of the naming series that `doc` will take at its
    insert (`naming_series_key`) is read under lock NOW (`SERIES_ROW_LOCK`), and held until the request ends,
    as Frappe's `getseries` holds it from the naming to the commit. -> the key, or None (nothing locked).

    A key with no row yet (the first lot record of a new week, for "LOTE-.YY.-.WW.-.####"; TASKS-438 item E.4,
    decision 527): until this task the lock answered nothing and locked only the GAP of `tabSeries`'s primary key
    where that row would go. Gap locks do not exclude each other, so two creators both passed, and each one's
    later INSERT in `getseries` waited on the other's gap: a deadlock (review of TASKS-437, finding 4). Now the row
    is first inserted with `current` 0 (`SERIES_ROW_INSERT_IF_MISSING`), then locked. What InnoDB does with that
    statement (MariaDB 10.11, the primary key of `tabSeries`):
      * no row: the new row is written and held with an exclusive (X) record lock until this request ends. A
        second request that sends the same statement finds the duplicate and waits for an X lock on that
        record; it never takes a shared (S) lock that it would have to raise to X later (the cycle of two S
        holders both waiting for X: the review's warning against `INSERT IGNORE` then `SELECT ... FOR UPDATE`;
        a duplicate under `INSERT IGNORE` takes S, under `ON DUPLICATE KEY UPDATE` X). When the first commits,
        the second gets the row, changes nothing, and goes on as on any week; when the first rolls back, the
        row is gone and the second inserts it. No duplicate-key error reaches anyone. (Not excluded: THREE
        requests on a missing row, two waiting while the first rolls back; their waits may then become gap
        locks of each other and end one of them with 1213, inside its attempt.);
      * a row: an X record lock on it, as `SERIES_ROW_LOCK` takes, and nothing changed.
    (InnoDB's documented locks for an insert and for `INSERT ... ON DUPLICATE KEY UPDATE`, which MariaDB's InnoDB
    shares; read, not measured here: the two-session rerun measures it.)
    Then `SERIES_ROW_LOCK` reads the row under the lock already held. Frappe's `getseries` (naming.py:408) reads
    `current` 0 (not None) and takes its UPDATE branch: the first name of the week is ...0001, as before.
    It is a write (it begins with INSERT): Frappe counts it in `transaction_writes`. The creator reads that count
    before its first attempt (`_may_make_it_once_more`), and `frappe.db.rollback()` sets it to 0 again, so it
    changes neither attempt's condition. Inside the attempt: a refusal of the database there (1213, 1020) is the
    attempt's (`_once_more_after_a_conflict`). A creator that ends without a Lot (the refusal that another Lot holds the Work Order or the number, "press
    again", any error) is rolled back with the request, and the row it inserted goes with it: the next request
    inserts it again."""
    key = naming_series_key(doc)
    if key:
        frappe.db.sql(SERIES_ROW_INSERT_IF_MISSING, (key,))
        frappe.db.sql(SERIES_ROW_LOCK, (key,))
    return key


def _new_lot_of(wo):
    """The new Lot document of Work Order row `wo`, not inserted: level 1, a group, the Work Order, its item and
    company. Everything else is the controller's own work at the insert, as for the form."""
    lot = frappe.new_doc("Batch AMB")
    lot.custom_batch_level = "1"
    lot.is_group = 1
    _take_the_work_order(lot, wo)
    return lot


def _take_the_work_order(lot, wo):
    """The new Lot `lot` takes the Work Order, its item and its company from Work Order row `wo` (TASKS-446 item
    B.2: called again with the row read under the lock, which is read after the series row now)."""
    lot.work_order_ref = wo.get("name")
    lot.item_to_manufacture = wo.get("production_item")
    if wo.get("company"):
        lot.company = wo.get("company")


def _refuse_work_order_state(wo):
    """Refuse a Work Order no Lot is created from: cancelled, draft, closed or stopped (`wo`: its row)."""
    docstatus = _level_number(wo.get("docstatus"))
    status = wo.get("status") or ""
    if docstatus == 2 or status == "Cancelled":
        frappe.throw(_("Work Order {0} is cancelled: no Lot is created from it.").format(wo.get("name")))
    if docstatus != 1:
        frappe.throw(
            _("Work Order {0} is a draft: submit it before a Lot is created from it.").format(wo.get("name"))
        )
    if status in WORK_ORDER_STATUSES_REFUSED:
        frappe.throw(_("Work Order {0} is {1}: no Lot is created from it.").format(wo.get("name"), _(status)))


#: TASKS-444 item A3: the key in `doc.flags` by which the creator of a Lot (`_attempt_lot_from_work_order`) tells
#: the insert's own check (`_refuse_second_lot_at_insert`) that it has just made that check for this document, in
#: this transaction, under the same locks: its value is the Work Order it looked for. Server-only: Frappe never
#: takes `flags` from a request ("flags" is in `frappe.model.base_document.RESERVED_KEYWORDS`, which
#: `BaseDocument.update` and so `frappe.get_doc(dict)` and `frappe.new_doc(doctype, **data)` skip; the desk's
#: save, `frappe.client.insert`, the REST API and the Data Import build their document that way).
LOOKED_UNDER_LOCK_FLAG = "amb_w_spc_lot_looked_under_lock"

#: TASKS-446 item B.1 (decision 567): the key in `doc.flags` by which MIGRATION code marks a Lot it brings over
#: from the legacy system (the agent app's migration of a folio: `raven_ai_agent/skills/migration_fixer/
#: executor.py`, `_stage_batch_amb`). A legacy folio may hold several Lots of one Work Order, and a Work Order
#: may already have a Lot made by the button: a Lot so marked is exempt from "one Work Order, one Lot" (A3,
#: `_refuse_second_lot_at_insert`; and B.5, the re-point at a save) and from NOTHING else. Every other rule of the
#: insert still runs: the golden number's fence (one number, one Lot), the Migrated number's checks, the parent
#: and level rules, permissions, links, mandatory fields. Any truthy value. Server-only, as
#: `LOOKED_UNDER_LOCK_FLAG`: Frappe never takes `flags` from a request ("flags" is in
#: `frappe.model.base_document.RESERVED_KEYWORDS`, skipped by `BaseDocument.__init__` and `BaseDocument.update`, so
#: by `frappe.get_doc(dict)`, `frappe.new_doc(doctype, **data)`, the desk's save, `frappe.client.insert` and
#: `insert_many`, `/api/resource`, and the Data Import), so only server code can set it. NOT the record's
#: `custom_batch_origin` ("Migrated"), which any client can send. Documented here and in
#: `_refuse_second_lot_at_insert`.
MIGRATED_LOT_FLAG = "amb_w_spc_migrated_lot"


#: TASKS-448 item C.2 (decision 580): the key in `doc.flags` by which "Duplicate Batch" (`duplicate_batch`) marks the
#: COPY OF A LOT it inserts. The copy names no Work Order, and the minter's number comes from the Work Order (its
#: consecutive is the Work Order's counter; with no Work Order the minter's fallback "001", which the first Lot of
#: the item's first Work Order of the year already holds: the "Golden Number Collision" of the TASKS-446 site run).
#: So at that insert NO number is minted (`set_batch_naming`, its fallback mirror) and the title is left empty
#: (`compose_title`): the copy gets its number, by the minter's rules, at the first save that names its Work Order
#: (judged there by "one Work Order, one Lot", TASKS-446 item B.5, and by the golden number's fence), and its title
#: then. Server-only, as `MIGRATED_LOT_FLAG`. Written out as text where the minter reads it (`set_batch_naming` and
#: `_run_golden_number_logic` are also run alone, from their source, by tests of the minter).
LOT_COPY_WAITS_FOR_ITS_WORK_ORDER = "amb_w_spc_lot_copy_waits_for_its_work_order"

#: TASKS-448 item C.2 (decision 580): the fields that carry a Lot's IDENTITY, all "no copy" in the DocType JSON (the
#: form's Duplicate leaves them empty) and emptied on a copy by "Duplicate Batch" of a Lot: the lot number, the
#: generated name (the same number), its three parts, the batch id (the migration writes the legacy lot number into
#: it; a Sub-lot's is its title, which carries the number), and the title (a Lot's is its number). The two Work
#: Order fields are "no copy" too, since TASKS-446 item B.5.
#: TASKS-448 second read, finding 4: and the two links that say where THIS record came from, which "Duplicate
#: Batch" of a Lot always emptied while the form's Duplicate copied them: the legacy lot record it is (Lote AMB,
#: `lote_amb_reference`) and the Stock Entry that made it (`stock_entry_reference`, written by its submit). A copy
#: is neither that legacy lot nor made by that Stock Entry. A Sub-lot or Container copied by the form takes its
#: parent's, as any new child that arrives without them (`_take_from_parent`).
LOT_IDENTITY_FIELDS = (
    "custom_golden_number",
    "custom_generated_batch_name",
    "custom_product_family",
    "custom_subfamily",
    "custom_consecutive",
    "batch_id",
    "title",
    "lote_amb_reference",
    "stock_entry_reference",
    # TASKS-461 item K.2: the Work Order the number was minted from (`MINTED_FROM_WORK_ORDER`); a copy minted nothing
    "custom_minted_from_work_order",
)

#: TASKS-448 site run, defect 3: the fields "Duplicate Batch" of a Lot leaves EMPTY on its copy (`duplicate_batch`):
#: the two Work Order fields and the identity (`LOT_IDENTITY_FIELDS`). Frappe's mandatory check of that copy's
#: insert does not ask for these (`_not_due_on_a_lot_copy`); it asks for every other mandatory field as always.
LOT_COPY_EMPTIES = ("work_order_ref", "work_order", *LOT_IDENTITY_FIELDS)


def _not_due_on_a_lot_copy(doc, missing):
    """TASKS-448 site run, defect 3 (decision 580, ruling C.2): `missing` (Frappe's `_get_missing_mandatory_fields`
    of `doc`, [(fieldname, message), ...]) without the fields the copy leaves empty (`LOT_COPY_EMPTIES`), when `doc`
    is the copy of a Lot that "Duplicate Batch" is inserting (its server-only mark, `LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`,
    which lives only during that insert). Any other record, and that copy at every later save: `missing` as it is.

    Why: the copy names no Work Order, by ruling, and `work_order_ref` is mandatory on a site whose meta says
    `reqd` 1 (the DocType JSON; the patch `w1_batch_origin` sets it to 0 and adds a `mandatory_depends_on` that only
    the desk form reads, and on the scratch site of the run no Property Setter was there): Frappe's server check
    (`Document._validate_mandatory`, which reads `reqd` only) refused the copy with a MandatoryError."""
    flags = getattr(doc, "flags", None)
    if not flags or not flags.get(LOT_COPY_WAITS_FOR_ITS_WORK_ORDER):
        return missing
    return [entry for entry in missing if entry[0] not in LOT_COPY_EMPTIES]


def _lot_number_waits_at_this_save(doc):
    """TASKS-448 second read, finding 1: True when `doc` is the SAVE of a STORED Lot (Frappe's record as stored when
    the save began, `get_doc_before_save`, is there and is level 1) whose stored lot number is EMPTY, which arrives
    with no number and with an item, is not marked "Migrated", and names NO Work Order (neither `work_order_ref` nor the older
    `work_order`). Then the minter mints nothing and the title stays empty: the number keeps waiting for its Work
    Order, and is minted by the minter's rules at the first save that names one.

    Why: the minter's number comes from the Work Order; with none its consecutive is the fallback "001", which the
    Lot of the item's first Work Order of the year already holds. The mark of a "Duplicate Batch" copy
    (`LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`) lives only during its insert, and the Work Order is mandatory only on the
    desk form (Frappe does not enforce `mandatory_depends_on` on the server), so any later server save of the copy
    with no Work Order (a Quality Hold, an API write, a certificate's write) minted "001": refused by the fence as a
    duplicate (the hold failed), or, when free, kept for good although it came from no Work Order.

    An INSERT is not touched (no stored record): a Lot inserted with no Work Order (a purchase receipt's Lot, one
    sent by the API) is minted at its insert as before. The minter (`BatchAMB.set_batch_naming` and its mirror
    `_run_golden_number_logic`) writes this rule out in its own body, as it does the mark, because tests run it
    alone from its source; `compose_title` and the hook's path for a record loaded without the class read it here."""
    if str(getattr(doc, "custom_batch_level", None) or "1") != "1":
        return False
    if str(getattr(doc, "custom_batch_origin", None) or "Native") == "Migrated":
        return False
    if str(getattr(doc, "custom_golden_number", None) or "").strip():
        return False
    # with no item nothing is minted anyway, and the number does not wait for a Work Order: such a record keeps
    # today's title (its name; "no title ends empty", review of TASKS-426)
    if not str(getattr(doc, "item_to_manufacture", None) or "").strip():
        return False
    if getattr(doc, "work_order_ref", None) or getattr(doc, "work_order", None):
        return False
    get_before = getattr(doc, "get_doc_before_save", None)
    before = get_before() if callable(get_before) else None
    if before is None:
        return False
    read = before.get if callable(getattr(before, "get", None)) else (lambda f: getattr(before, f, None))
    return str(read("custom_batch_level") or "1") == "1" and not str(read("custom_golden_number") or "").strip()


#: TASKS-461 item K.2 (decision 614): the field of Batch AMB (DocType JSON, read-only, "no copy") that holds the Work
#: Order a lot number was MINTED from: `work_order_ref` as the minter read it when it made the number, written by the
#: minter in the same save as the number (`BatchAMB.set_batch_naming` and its mirror `_run_golden_number_logic` write
#: it out by this name, because tests run them alone from their source), with the projection switch on or off. Empty
#: for every number that came from no Work Order: the fallback "001" (no `work_order_ref`), and every number the minter
#: did not make in that save (kept, typed, copied, migrated, legacy; a Sub-lot's or a Container's, which is its
#: Lot's). D.1 (`_refuse_orphaning_re_point`) judges this stored field. Server-only: what a request sends in it is
#: overwritten at the save (`_minted_from_work_order_as_stored`); the backfill patch
#: `v15_12_0.minted_from_work_order_backfill` fills it for Lots stored before this field.
MINTED_FROM_WORK_ORDER = "custom_minted_from_work_order"


def _minted_from_work_order_as_stored(doc):
    """TASKS-461 item K.2 (decision 614): the value a request sends in `MINTED_FROM_WORK_ORDER` is never stored. At
    `before_validate` of every insert and every save (`batch_amb_lot_work_order`, which Frappe runs also under
    `ignore_validate`, and before `validate`, where the minter runs), the field is set to what the server holds:
      * an insert: empty;
      * the save of a stored record: the stored value (`get_doc_before_save`), when the lot number the request
        sends is the stored one (both stripped, as the fence reads them); empty when the request changes or empties
        the number (a number typed or kept in its place came from no Work Order) or when the stored row is not known
        (a call outside Frappe's save, which always loads it).
    Then the minter, when it mints a number in this save, writes the Work Order it minted from, in the same save.
    Overwritten, not refused: the desk form, a Data Import of an export and every whole-record update send the field
    back as they read it, and nothing they send is taken. Reads only the stored row Frappe loaded: no read, no lock.
    Not covered, as for every rule of a save: a direct column write (`db_set`, `frappe.db.set_value`)."""
    value = None
    if not _is_new_record(doc):
        before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
        if before is not None:
            read = before.get if callable(getattr(before, "get", None)) else (lambda f: getattr(before, f, None))
            sent = str(getattr(doc, "custom_golden_number", None) or "").strip()
            if sent == str(read("custom_golden_number") or "").strip():
                value = read(MINTED_FROM_WORK_ORDER) or None
    setattr(doc, MINTED_FROM_WORK_ORDER, value)


def _is_marked_migrated(doc):
    """True when server code marked `doc` as a migrated Lot (`MIGRATED_LOT_FLAG`)."""
    flags = getattr(doc, "flags", None)
    return bool(flags is not None and flags.get(MIGRATED_LOT_FLAG))


#: TASKS-450 item D.2 (decision 590 d): the mark (an attribute of the raised error) of a refusal made because ANOTHER
#: lot record holds what this one asks for: the Work Order (`_refuse_second_lot`) or the lot number (the golden
#: number's fence, `_enforce_l1_golden_fence`, which writes the text out because tests run it alone from its source).
#: Such a refusal names that record (to a reader). After a refusal of the database, the creator's second attempt
#: answers a marked refusal only "press again" (`create_lot_from_work_order`).
REFUSED_BY_ANOTHER_LOT_RECORD = "amb_w_spc_refused_by_another_lot_record"


def _refuse_second_lot(work_order, existing):
    """One Work Order, one Lot: the refusal of the creator and of every other insert of a level 1 record
    (`_refuse_second_lot_at_insert`), when the Work Order already has the Lot `existing`.

    TASKS-444 second read, finding 5: the Lot is NAMED only to a user who may read it
    (`_may_read_lot_record_quietly`: Frappe's read check, leaving no message of its own). Anyone else is told, in
    one sentence and under the same title, that the Work Order already has a Lot, without its name: otherwise an
    insert naming a Work Order would tell its Lot's name to anyone with create on Batch AMB (Frappe's link check
    tests only that the Work Order exists). The same rule for the hierarchy button: it asks read on the Work
    Order, not on the Lot, and its sentence asks the user to open a Lot they could not open."""
    title = _("This Work Order already has a Lot")
    try:
        readable = _may_read_lot_record_quietly(existing)
    except frappe.DoesNotExistError:
        # TASKS-444 delta site run, D1: `existing` was found by the LOCKING look, which reads the newest committed
        # row; Frappe's read check loads the record by a plain read, from this transaction's older snapshot, in
        # which a Lot a concurrent request has just committed does not exist yet. Without this, the second of two
        # concurrent inserts for one Work Order got a bare "not found" instead of the refusal. The user is told
        # without the name: whether they may read it cannot be asked of a record their snapshot does not hold.
        # The helper has already taken back the "not found" message.
        readable = False
    try:
        if readable:
            frappe.throw(
                _("Work Order {0} already has a Lot: {1}. Open that Lot, or add a Sub-lot under it.").format(
                    work_order, existing
                ),
                title=title,
            )
        frappe.throw(
            _("Work Order {0} already has a Lot, so no second Lot is created for it.").format(work_order),
            title=title,
        )
    except Exception as error:
        setattr(error, REFUSED_BY_ANOTHER_LOT_RECORD, True)  # TASKS-450 item D.2
        raise


def _work_orders_named_by(doc):
    """The Work Orders a new lot record names, in `work_order_ref` or in the older `work_order` (the two fields
    `lot_of_work_order` reads), each once, sorted by name: the order their rows are locked in."""
    names = set()
    for fieldname in ("work_order_ref", "work_order"):
        value = doc.get(fieldname)
        if isinstance(value, str) and value.strip():
            names.add(value)
    return sorted(names)


def _refuse_second_lot_at_insert(doc):
    """TASKS-444 item A3 (decision 559): "one Work Order, one Lot" at EVERY insert of a level 1 record (or one with
    no level, which counts as level 1) that names a Work Order, whatever made it: the form, the REST API, a Data
    Import, another app's `doc.insert()` (the agent app's migration of a legacy lot among them), with the
    projection on or off (nothing here reads it). Until this task only the hierarchy button's creator
    (`create_lot_from_work_order`) refused a second Lot. Called by `batch_amb_before_insert`, which Frappe runs
    before a name is taken from the series.

    The creator's sequence, in THE lock order (TASKS-446 item B.2, decision 569: series row, Work Order row(s),
    look; the same in the creator, in both its attempts. The re-point at a save, `_refuse_second_lot_at_save`,
    takes no series row: its record's own row first (Frappe's), then the Work Order row(s), then the look):
      1. the row of the naming series the record will take (`_lock_the_naming_series_row`, inserted with
         `current` 0 when it is missing), the row Frappe's own naming locks right after this hook. Every insert
         of a lot record takes that row (at its naming), so two inserts of the same week meet here first,
         before either holds a Work Order's row;
      2. the row of each Work Order the record names (`_work_orders_named_by`; normally one; several in the
         order of their names), locked (`SELECT ... FOR UPDATE`). A Work Order with no row locks nothing (the
         link check refuses it first, unless the insert ignores links);
      3. the look for the Work Order's Lot under lock, by both indexes (`lot_of_work_order(..., for_update=True)`);
      4. a Lot found: the creator's refusal, which names it (`_refuse_second_lot`). Nothing was written but the
         series row of 1, which the refused request's rollback takes back.
    Until TASKS-446 the Work Order's row came first (TASKS-444 item A3). One transaction that inserts Lots for
    two Work Orders (`frappe.client.insert_many`; a loop like the agent app's migration) then held the series row
    from its first Lot and waited for the second Work Order's row, while a button press or a plain insert for
    that second Work Order held its row and waited for the series row: a deadlock (1213; review of TASKS-444,
    finding 4). In this order the second request waits at the series row holding no Work Order's row, so that
    cycle cannot close. Left: one transaction whose Lots take two DIFFERENT series rows (a week ends between
    them, or a record names another series), crossing another that takes them the other way round.
    The Work Order's STATE (draft, stopped, closed, cancelled) is NOT judged here: that is the button's rule for
    making a Lot from a Work Order; a record entered or migrated for a Work Order already closed is let in.

    The button's own insert: the creator has just made 1 to 3 in this transaction for this very document and
    marked it (`LOOKED_UNDER_LOCK_FLAG`: the Work Order it looked for). That mark is taken off the document here
    and, when the document names exactly that Work Order, nothing is done a second time. The locks would not
    deadlock with themselves (InnoDB gives a transaction again what it holds), but the look would be read twice
    and a refusal of the database here would no longer be the creator's to handle.

    When the database refuses one of these locking reads (`_conflict_errors`: 1213, or 1020 with snapshot isolation
    on), it has undone the request's transaction: one clear sentence that names no Lot
    (`_refuse_insert_refused_by_the_database`, TASKS-446 item B.3, decision 573 b; TASKS-448 item C.1, decision 578:
    no plain look any more, which could name a Lot that a save was re-pointing away at that moment): until then
    the database's own error was handed on, and a REST or form user got a raw HTTP 500
    (measured on the scratch site, snapshot isolation on, two plain inserts for different Work Orders at the same
    moment: 1020 at the series row, which the first insert had just written). Never tried again here: a hook runs
    with Frappe's transaction control switched off (`_transaction_control_is_ours`). A lock wait that ran out and
    every other error is handed on as it is.

    A Lot marked by migration code (`MIGRATED_LOT_FLAG`, TASKS-446 item B.1, decision 567) is exempt: nothing is
    locked or looked for here, and it goes in beside the Lot its Work Order already has. Only this rule is
    skipped; the insert's other rules run as for any Lot (the golden number's fence among them). The flag comes
    from server code only, never from a request; the record's `custom_batch_origin` does not exempt it.

    Not covered, as for the other rules of an insert: a direct column write, which runs no document event."""
    names = _work_orders_named_by(doc)
    flags = getattr(doc, "flags", None)
    marked = flags.pop(LOOKED_UNDER_LOCK_FLAG, None) if flags is not None else None
    if marked is not None and names == [marked]:
        return  # the creator holds these locks and has looked, in this transaction
    if not names or _is_marked_migrated(doc):
        # TASKS-448 item C.3 (decision 584): nothing to judge, but the naming series' row is taken here all the
        # same, so that a refusal of the database there is converted (`_lock_the_series_row_at_the_insert`)
        _lock_the_series_row_at_the_insert(doc)
        return
    said_before = _messages_now()
    try:
        _lock_the_naming_series_row(doc)
        for name in names:
            frappe.db.get_value("Work Order", name, "name", for_update=True)
        found = [(name, lot_of_work_order(name, for_update=True)) for name in names]
    except _conflict_errors() as refused:
        # TASKS-448 item C.1 (decision 578): no plain look after a refused locking read. It reads committed data
        # without a lock and could name a Lot that a save is re-pointing away at that moment (TASKS-446 delta site
        # run, case d: a stale name). Only the sentence that asks to press again.
        _refuse_insert_refused_by_the_database(said_before, refused)
        return
    for name, existing in found:
        if existing:
            _refuse_second_lot(name, existing)


#: TASKS-448 item C.3 (decision 584): the attribute set on the refusal that a CONVERSION raises (one of the two
#: sentences below, after the database refused a statement with 1213 or 1020). The error stays Frappe's validation
#: refusal (HTTP 417; the class `frappe.throw` raises), and its `__cause__` is the database's error. The code that
#: makes a whole attempt once more (`_once_more_after_a_conflict`, the creator's insert) reads this mark, so that a
#: conversion inside a hook still lets the hierarchy button, "Duplicate Batch" and the creator try ONCE more, as
#: the raw error did; their handlers write no Error Log row for it.
REFUSED_BY_THE_DATABASE = "amb_w_spc_refused_by_the_database"


def _refused_by_the_database(error):
    """True for a refusal raised by a conversion (`REFUSED_BY_THE_DATABASE`)."""
    return bool(getattr(error, REFUSED_BY_THE_DATABASE, False))


def _ends_an_attempt(error, kinds=None):
    """True for an error after which a whole attempt may be made once more: the database's own (`kinds`, default
    `_conflict_errors()`: 1213, 1020) or a conversion of it (`_refused_by_the_database`)."""
    kinds = _conflict_errors() if kinds is None else tuple(kinds)
    return bool(kinds and isinstance(error, kinds)) or _refused_by_the_database(error)


def _throw_converted(sentence, title, refused):
    """`frappe.throw(sentence, title=title)`, the error marked `REFUSED_BY_THE_DATABASE` and raised from `refused`
    (the database's error), when there is one."""
    try:
        frappe.throw(sentence, title=title)
    except Exception as error:
        setattr(error, REFUSED_BY_THE_DATABASE, True)
        if refused is not None:
            raise error from refused
        raise


def _lock_the_series_row_at_the_insert(doc):
    """TASKS-448 item C.3 (decision 584): the row of the naming series that `doc` will take at its insert, locked
    here (`_lock_the_naming_series_row`: inserted with `current` 0 when missing, then `SELECT ... FOR UPDATE`), for
    EVERY insert of a lot record that "one Work Order, one Lot" does not lock already: a Sub-lot, a Container, a Lot
    that names no Work Order, a Lot marked by migration code, a copy by "Duplicate Batch". Frappe's own naming
    (`getseries`, right after `before_insert`) reads the same row under lock; that read was where the database's
    1020 (snapshot isolation on: the row was written and committed by another insert after this request's first
    read) or 1213 reached the user as a raw HTTP 500 (review of TASKS-446, note 6). Taken here first, a refusal of
    the database is converted into the insert's sentence ("press again", HTTP 417; marked
    `REFUSED_BY_THE_DATABASE`), with no retry inside the hook. Frappe's `getseries` then reads a row this request
    already holds. Nothing else changes: the row was taken by every such insert anyway, a moment later, and no
    lock of this request comes between the two places (the hook's other reads are plain). -> the key, or None."""
    said_before = _messages_now()
    try:
        return _lock_the_naming_series_row(doc)
    except _conflict_errors() as refused:
        _refuse_insert_refused_by_the_database(said_before, refused)


def _refuse_insert_refused_by_the_database(said_before, refused=None):
    """TASKS-446 item B.3 (decision 573 b): the database refused a locking read of "one Work Order, one Lot", or
    (TASKS-448 item C.1) the golden number fence's at an insert (`_conflict_errors`: 1213, or 1020 with `innodb_snapshot_isolation` on). Since TASKS-448 item C.1 (decision 578)
    no plain look follows, so no Lot is ever named after such a refusal. One sentence, a validation refusal (HTTP
    417, not the raw 500 of the database's error), nothing beside it:
    whatever the failed statements put in the message log since `said_before` (`_messages_now()`) is taken out
    first. Nothing is tried again (a hook cannot end the transaction), and nothing was written: the database has
    undone the request's transaction."""
    _forget_messages_since(said_before)
    _throw_converted(
        _("Another lot record was being created at the same moment; press again."),
        _("No record was created"),
        refused,
    )


def _refuse_save_refused_by_the_database(said_before, refused=None):
    """TASKS-446 item B.5, second read (finding 5): the save's own sentence when the database refused
    a locking read of "one Work Order, one Lot" at a SAVE (`_refuse_second_lot_at_save`; since TASKS-448 item C.1
    also the golden number fence's at a save of a stored record and at the copier;
    `_conflict_errors`); since TASKS-448 item C.1 no plain look follows, and no Lot is named. As
    `_refuse_insert_refused_by_the_database` (a validation refusal, HTTP 417; whatever the failed
    statements put in the message log since `said_before` is taken out first; nothing tried again), but in
    the words of a save of a record that exists: it was not saved, and is saved again."""
    _forget_messages_since(said_before)
    _throw_converted(
        _("Another lot record was being saved or created at the same moment; save again."),
        _("Not saved"),
        refused,
    )


def _work_orders_a_save_points_to(doc):
    """The Work Orders a save of stored level 1 record `doc` newly points it to (TASKS-446 item B.5), each once,
    sorted by name: the value of `work_order_ref` or of the older `work_order` that differs from the stored row
    (`get_doc_before_save`, which Frappe reads before `before_validate`), when it names a Work Order. Emptying a
    field points to nothing. Every Work Order the record names when it BECOMES a Lot at this save (its stored
    level was 2 or more), or when the stored row is not known."""
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if before is None or _level_number(_level_of(before)) >= 2:
        return _work_orders_named_by(doc)
    names = set()
    for fieldname in WORK_ORDER_FIELDS:
        value = doc.get(fieldname)
        if isinstance(value, str) and value.strip() and value != (before.get(fieldname) or None):
            names.add(value)
    return sorted(names)


#: TASKS-450 second read, MINOR-1: what follows the FFF in a number the minter makes: YY (`mint_year_yy`, two
#: digits) and the plant (`re.match(r"\d+", plant_code)`, one digit or more)
_MINTED_YEAR_AND_PLANT_RE = re.compile(r"^\d{3,}$", re.ASCII)


def _minters_product_code(item):
    """CCCC exactly as `BatchAMB.set_batch_naming` and its mirror write it: the item code's first four characters,
    NOT padded (an item code of one to three characters gives a code that short), "0000" with no item."""
    return str(item or "")[:4] or "0000"


def _lot_number_minted_from(number, work_order, stored=None):
    """TASKS-461 item K.2 (decision 614): D.1 no longer calls this; it judges the stored `MINTED_FROM_WORK_ORDER`.
    Kept ONLY for the backfill patch `v15_12_0.minted_from_work_order_backfill`, which fills that field for the Lots
    stored before it with what this reading says, and for nothing else. What follows is unchanged.

    TASKS-450 item D.1: True when lot number `number` is one the minter makes FROM Work Order `work_order` (with
    the projection switch off, `BatchAMB.set_batch_naming` and its mirror: CCCC FFF YY P, with CCCC =
    `_minters_product_code(item)`, FFF = `golden_number.wo_tail_consecutive(work_order_ref)`, YY two digits, P the
    plant's digits). `stored`: the stored row of the Lot (`get_doc_before_save`), whose item and `custom_consecutive`
    say where the FFF of a number with a short CCCC starts.

    Second read, MINOR-1: the minter's own decomposition, not a fixed layout. Until then the number had to be four
    characters and six digits (`_GOLDEN_LAYOUT_RE`) with the FFF at [4:7]; that missed a number minted from an item
    code of fewer than four characters (CCCC is not padded), with a plant of two digits or more, or from a Work Order
    whose last part is not three digits (an FFF that is not digits). Now True when, for a CCCC of k characters
    (k = 1 to 4), the number is that CCCC, then the left Work Order's FFF, then three digits or more (YY P), and the
    CCCC is one the minter could have written for this Lot:
      * k = 4: any four characters (every item code of four characters or more, and "0000"), as before;
      * k < 4: the CCCC the minter makes of the STORED item (`_minters_product_code`), or any CCCC when the stored
        `custom_consecutive` is this FFF. Only the minter writes `custom_consecutive` for a number that is not in
        the four-and-six layout (`_apply_golden_decomposition` fills it only from that layout), so it still says
        "minted from this FFF" when the item was changed after the mint.

    Until TASKS-461 no stored field said from which Work Order a number was minted: the minter stored the number, the same number as
    the generated name, and its parts (`custom_product_family`, `custom_subfamily`, `custom_consecutive`), and for a
    number in the four-and-six layout `custom_consecutive` is the number's [4:7] on every path that writes it (also
    for a kept, migrated or copied number, and for one from no Work Order). So the number itself is read, as the
    golden number's fence reads it: it is what a new Lot of that Work Order would collide with.
    Limits (a number does not say where it came from):
      * it answers True for a number whose FFF only EQUALS the Work Order's: one minted with the projection on (the
        next free counter), one minted from no Work Order (the fallback "001") on a Lot whose Work Order's counter
        begins with "001", a legacy number, a number typed in; with a short CCCC, also a number whose characters
        after that CCCC only happen to be the FFF;
      * two Work Orders whose last parts begin with the same three characters give the same FFF (the series
        `MFG-WO-.###.YY.`: the same counter in two years; every amendment `...-1`, `...-2` gives "001", "002"), so a
        number minted from one of them answers True for the other;
      * the year and the plant are not compared: a number minted in an earlier year answers True, although a new
        Lot of that Work Order would be minted with this year's digits;
      * False (missed) for a number minted from a short item code whose item was changed after the mint AND whose
        `custom_consecutive` was changed too, and for an item code whose first characters are blank (the number then
        begins with blanks, which this function strips)."""
    number = str(number or "").strip()
    if not isinstance(work_order, str) or not work_order.strip() or not number:
        return False
    from amb_w_spc.sfc_manufacturing.golden_number import wo_tail_consecutive

    fff = wo_tail_consecutive(work_order)
    stored = stored if stored is not None else {}
    short_code = _minters_product_code(stored.get("item_to_manufacture"))
    any_short_code = str(stored.get("custom_consecutive") or "").strip() == fff
    for k in (4, 3, 2, 1):
        if number[k : k + 3] != fff or not _MINTED_YEAR_AND_PLANT_RE.match(number[k + 3 :]):
            continue
        if k == 4 or any_short_code or number[:k] == short_code:
            return True
    return False


#: TASKS-450 second read, MAJOR-2: the states of a Work Order that NEVER again gets a Lot from the creator
#: (`_refuse_work_order_state` refuses them, and no one leaves them): Cancelled (docstatus 2; Frappe has no way back
#: from it, an amendment is a new Work Order) and Closed (ERPNext: "Once the Work Order is Closed. It can't be
#: resumed."; `stop_unstop` refuses a Closed one, `update_status` keeps "Closed", the form shows no "Re-open" for
#: it). NOT Stopped (re-opened by "Re-open") and not a draft (it can be submitted): those can still get a Lot.
WORK_ORDER_STATUSES_NEVER_A_LOT = ("Closed", "Cancelled")


def _work_order_never_gets_a_lot(name):
    """TASKS-450 second read, MAJOR-2: True when Work Order `name` can never get a Lot again: cancelled (docstatus
    2, or status "Cancelled") or closed (`WORK_ORDER_STATUSES_NEVER_A_LOT`). A Lot that leaves such a Work Order
    orphans nothing, so D.1 lets it go: a Lot follows its Work Order's amendment (cancel, amend, re-point the Lot).

    A PLAIN read (no lock), on purpose, and asked only when D.1 would otherwise refuse:
      * a locking read of the LEFT Work Order's row would add a lock the B.5 order does not have, after the Lot's
        own row: the creator (and a plain insert) for that Work Order holds its row and then reaches this Lot's row
        in its look under lock (the Lot still names it), so the two would wait for each other (1213);
      * both states are final: once committed, no one leaves them (Frappe never takes a document out of docstatus
        2; ERPNext never takes a Work Order out of "Closed"). A plain read answers what is committed (or this
        transaction's own write), so "cancelled" or "closed" read now stays true; an older snapshot that does not
        show the change yet only makes the rule refuse, as before this fix (the user saves again).
    A Work Order that is not there (no row): False, refused as before (nothing says it cannot come back under that
    name)."""
    row = frappe.db.get_value("Work Order", name, ["docstatus", "status"], as_dict=True)
    if not row:
        return False
    return _level_number(row.get("docstatus")) == 2 or (row.get("status") or "") in WORK_ORDER_STATUSES_NEVER_A_LOT


def _refuse_orphaning_re_point(doc):
    """TASKS-450 item D.1 (decision 590 b): a save of a stored Lot that takes its `work_order_ref` OFF a Work Order
    (to another one, or to nothing) is refused when the lot number the Lot keeps was minted from that Work Order:
    since TASKS-461 item K.2 (decision 614), when the STORED `custom_minted_from_work_order` (`MINTED_FROM_WORK_ORDER`,
    written only by the minter, in the same save as the number) is that Work Order. Until then the number was read
    (`_lot_number_minted_from`, kept only for the backfill patch), which missed every number whose consecutive is
    not the Work Order's (a mint with the projection switch on: TASKS-461, TEST's case) and refused numbers whose
    consecutive only equalled it. A stored number is never minted again (decision 450), so the Lot would keep it,
    and the Work Order it leaves could never get a Lot: the minter would make the same number for it, and the
    golden number's fence would refuse it (TASKS-448 site run, defect 1).

    Asked by `_refuse_second_lot_at_save` (B.5, `before_validate`), at every save of a stored level 1 record (or
    one with no level) by any path: the form, a REST update, `frappe.client.set_value`, a Data Import that
    updates, another app's `doc.save()`, `create_work_order_from_batch`. FIRST, before that rule's locks: it reads
    only the stored row (`get_doc_before_save`, which Frappe has read under lock before any hook) and the record as
    sent, so it adds no lock; its only read is a PLAIN one of the left Work Order's state, made only when it would
    otherwise refuse (`_work_order_never_gets_a_lot`, second read MAJOR-2, which says why not under lock). Only `work_order_ref` is judged: the minter reads only that field. The
    number judged is the STORED one (second read, MAJOR-1): what the request sends in `custom_golden_number` (an
    emptied number, which the minter would mint again from the new Work Order, or another one) does not count.

    Not refused, as before this rule:
      * a Lot marked by migration code (`MIGRATED_LOT_FLAG`, asked by the caller);
      * a Lot whose number is not minted yet (a "Duplicate Batch" copy waiting for its Work Order; it names none
        anyway) or that has no number;
      * a Lot whose number came from no Work Order, or from another one: its stored field is empty or names
        another Work Order (TASKS-461: whatever the number's digits say);
      * a stored record of level 2 or more (its number is its Lot's), and a save that leaves `work_order_ref` as
        stored or names one where none was stored;
      * (second read, MAJOR-2) a Lot that leaves a Work Order that can never get a Lot again: cancelled (docstatus 2)
        or closed (`_work_order_never_gets_a_lot`). Nothing is orphaned: the creator refuses such a Work Order for
        good. So a Lot follows its Work Order's amendment."""
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if before is None or _level_number(_level_of(before)) >= 2:
        return
    left = before.get("work_order_ref")
    if not left or (doc.get("work_order_ref") or None) == left:
        return
    # TASKS-461 item K.2 (decision 614): the STORED Work Order of the mint (`MINTED_FROM_WORK_ORDER`), which only the
    # minter writes; the number is no longer read to guess it. Empty (a number from no Work Order, kept, typed,
    # migrated, or stored before the field and not filled by the backfill patch): not refused. TASKS-450 second read,
    # MAJOR-1, still holds: the stored row is judged, not what the request sends (the field is overwritten at this
    # save anyway, `_minted_from_work_order_as_stored`), so a request that re-points AND empties or changes the
    # number, or sends another Work Order in the field, does not get past this rule
    minted_from = str(before.get(MINTED_FROM_WORK_ORDER) or "").strip()
    if not minted_from or minted_from != str(left).strip():
        return
    number = str(before.get("custom_golden_number") or "").strip()
    if not number:
        # a number emptied past the Document layer: nothing would be orphaned
        return
    # second read, MAJOR-2: a Work Order that can never get a Lot again (cancelled, closed) is left freely
    if _work_order_never_gets_a_lot(left):
        return
    own = doc.get("name")
    frappe.throw(
        _(
            "Lot {0} cannot leave Work Order {1}: its lot number {2} was made from {1}, and a Lot keeps its number. "
            "Nothing has been saved. To move this Lot, cancel Work Order {1} and amend it, then set the amendment "
            "on the Lot. If {1} cannot be cancelled, ask Quality."
        ).format(escape_html(own or ""), escape_html(left), escape_html(number)),
        title=_("The lot number belongs to its Work Order"),
    )


def _refuse_second_lot_at_save(doc):
    """TASKS-446 item B.5 (decision 570): "one Work Order, one Lot" at a SAVE of a stored level 1 record (or one with
    no level) that points `work_order_ref` or the older `work_order` to a Work Order (`_work_orders_a_save_points_to`),
    by any path: the form, a REST update (`frappe.client.set_value`, PUT `/api/resource`), a Data Import that
    updates, another app's `doc.save()`, `create_work_order_from_batch` re-pointing its own Lot. Until this task only
    an insert was judged (review of TASKS-444, finding 14), so a stored Lot could be re-pointed to a Work Order that
    already had its Lot. Called by `batch_amb_lot_work_order` (`before_validate`, which Frappe runs also under
    `ignore_validate`).

    What a save takes, in this order (TASKS-446, second read, finding 1):
      0. the record's OWN row, taken by Frappe before this hook: `Document._save` -> `check_if_latest` ->
         `load_doc_before_save` reads the stored record with `for_update=True`;
      1. the row of each Work Order the save points to (`_work_orders_a_save_points_to`; several in the
         order of their names), locked (`SELECT ... FOR UPDATE`);
      2. the look under lock, which LEAVES THE RECORD ITSELF OUT
         (`lot_of_work_order(..., leave_out=<its name>)`).
    NO naming series row: a save names nothing, so it does not need that row; and it could not take it in
    the order of B.2 anyway, because Frappe has locked the record's own row (0) before any hook runs. Until
    this fix the save took the series row between 0 and 1, which made two cycles, because an insert and the
    creator take the series row FIRST and reach a lot record's row LAST:
      (a) a save re-pointing Lot L away from Work Order Y holds L's row and waits for the series row, while
          the creator or a plain insert for Y holds the series row and Y's row, and its look under lock on Y
          reaches L's row (L still names Y): 1213;
      (b) a save of Lot P holds P's row and waits for the series row, while the insert of P's first Sub-lot
          holds the series row (its naming) and then writes P's row (`batch_amb_after_insert`, `is_group`).
    Without the series row neither cycle can close: the save waits only for Work Order rows and the look's
    records, and neither of those requests holds one while it waits for the record's row. A save and an
    insert or the creator for the SAME Work Order meet at that Work Order's row: the second to take it reads,
    under lock, the Lot the first has just written or re-pointed, and is refused.
    Left (it was there with the series row too; no order of this rule can avoid it, because the record's
    own row is always first): one transaction that writes Lots for two Work Orders, X then Y
    (`insert_many`, the agent app's loop), crossing a save that re-points a Lot stored on Y to X. The
    database refuses one of them (1213), which gets its sentence (the save's below, or the insert's of B.3).

    Another Lot found: the refusal of A3 (`_refuse_second_lot`, the Lot named only to a user who may read
    it). A refusal of the database at those reads: the save's own sentence, with no plain look and no Lot
    named (TASKS-448 item C.1, decision 578) (`_refuse_save_refused_by_the_database`; second read, finding 5: not the insert's, which says
    no record was created). A save that changes neither field (an approval, a hold, a weighing, a label),
    or empties one, reads and locks nothing. A Lot marked by migration code (`MIGRATED_LOT_FLAG`) is
    exempt, as at its insert. Not covered: a direct column write (`db_set`, `frappe.db.set_value`), which
    runs no document event."""
    if _is_new_record(doc) or _level_number(_level_of(doc)) >= 2 or _is_marked_migrated(doc):
        return
    # TASKS-450 item D.1 (decision 590 b): FIRST, before any lock of this rule (it locks nothing: it reads the stored
    # row Frappe locked and read before this hook and, only when it would refuse, the left Work Order's state by a
    # plain read)
    _refuse_orphaning_re_point(doc)
    names = _work_orders_a_save_points_to(doc)
    if not names:
        return
    own = doc.get("name")
    said_before = _messages_now()
    try:
        for name in names:
            frappe.db.get_value("Work Order", name, "name", for_update=True)
        found = [(name, lot_of_work_order(name, for_update=True, leave_out=own)) for name in names]
    except _conflict_errors() as refused:
        # TASKS-448 item C.1 (decision 578): no plain look after a refused locking read; only "save again"
        _refuse_save_refused_by_the_database(said_before, refused)
        return
    for name, existing in found:
        if existing:
            _refuse_second_lot(name, existing)


def _nothing_written_in_this_transaction():
    """True only when Frappe's own count of this transaction's writes can be read and is 0 (TASKS-427, site
    defect 3b). `frappe.db.transaction_writes` (Frappe 16.17.5, `database/database.py`): set to 0 when the
    connection object is made, raised by one in `check_transaction_status` for every statement that goes
    through `frappe.db.sql` and begins with INSERT, UPDATE or DELETE, and set back to 0 by a statement that
    begins with COMMIT or ROLLBACK. A `SELECT ... FOR UPDATE` begins with SELECT: not counted.

    What the count does NOT see (so 0 is "no write that Frappe counted", and the caller of this must not
    have done any of these before): a statement that begins with another word (REPLACE, CALL, WITH, a
    comment); a `ROLLBACK TO SAVEPOINT`, which sets the count to 0 although the writes made before the
    savepoint stay; a write on the raw cursor; and locking reads, which write nothing but whose locks the
    database's undo releases as well. Anything but an integer 0 (no database object, no such attribute,
    another type): False."""
    writes = getattr(getattr(frappe, "db", None), "transaction_writes", None)
    return type(writes) is int and writes == 0


def _transaction_control_is_ours():
    """True only when this code may end the transaction itself (TASKS-433, fix after the two-session probe):
    `frappe.db.rollback` exists and Frappe's switch `frappe.db._disable_transaction_control` is an integer 0.
    Frappe 16.17.5 raises that switch while it runs a `doc_events` hook (`model/document.py`, `compose`):
    there `Database.rollback` only warns and resets nothing, and the document being saved around the hook
    holds locks and state this code knows nothing of. Anything else than an integer 0: False."""
    db = getattr(frappe, "db", None)
    switch = getattr(db, "_disable_transaction_control", None)
    return type(switch) is int and switch == 0 and callable(getattr(db, "rollback", None))


def _messages_now():
    """The entries of `frappe.local.message_log` at this moment (the objects, not copies), or None when
    there is no such list."""
    log = getattr(getattr(frappe, "local", None), "message_log", None)
    return list(log) if isinstance(log, list) else None


def _forget_messages_since(before):
    """Take out of `frappe.local.message_log` exactly the entries that were not in it at `before`
    (`_messages_now`): what a failed attempt said must not reach the user with the answer of the next one.
    The entries that were there before stay, in their order. Nothing is done when either list is missing."""
    log = _messages_now()
    if before is None or log is None:
        return
    kept = [entry for entry in log if any(entry is earlier for earlier in before)]
    if len(kept) != len(log):
        frappe.local.message_log = kept


def _may_make_it_once_more():
    """The two safety conditions of a second attempt (TASKS-433; TASKS-438 item E.3, decision 526), read BEFORE
    the first attempt: this request has written nothing in its transaction (`_nothing_written_in_this_transaction`)
    and Frappe's transaction control is ours (`_transaction_control_is_ours`). After a refusal of the database the
    count says nothing any more: it must be read before the first statement of the attempt."""
    return _nothing_written_in_this_transaction() and _transaction_control_is_ours()


def _once_more_after_a_conflict(attempt, may_try_again, said_before, refused=None):
    """Make `attempt` ONCE more after the database refused it (TASKS-438 item E.3, decision 526): the one place
    where the creator of a Lot (`create_lot_from_work_order`), the hierarchy button's Sub-lot and Container
    (`create_child_batch`) and "Duplicate Batch" (`duplicate_batch`, `duplicate_child`) end a transaction to try
    again. -> what `attempt` returns.

    `attempt(again)`: one WHOLE attempt, which builds everything it inserts itself (`again`: False the first
    time, True the second). `may_try_again`: `_may_make_it_once_more()`, read by the caller before the first
    attempt. `said_before`: `_messages_now()`, read with it. `refused`: the error classes that end an attempt;
    default the framework's deadlock class (`_conflict_errors`: 1213, and 1020 with snapshot isolation on).

      * the first attempt raises one of `refused`: with `may_try_again` false, that error is raised again as it
        is (nothing is rolled back here, and the caller decides what the user is told). Otherwise
        `frappe.db.rollback()` (the database has undone the whole transaction already; this makes Frappe
        agree: its count of writes, its queues of callbacks, its value cache), the messages the failed attempt
        left in `frappe.local.message_log` are taken out, and `attempt(True)` is made;
      * the second attempt raises one of `refused`: `frappe.db.rollback()` again, its messages taken out, and
        its error raised to the caller, who says "press again". Never a third attempt, never a wait;
      * every other error, at either attempt, is handed on as it is, with no rollback here."""
    kinds = _conflict_errors() if refused is None else tuple(refused)
    try:
        return attempt(False)
    except Exception as error:
        # TASKS-448 item C.3: a conversion inside a hook (`_refused_by_the_database`) ends an attempt as well
        if not _ends_an_attempt(error, kinds) or not may_try_again:
            raise
    # ONCE more, never a loop. The database has undone the transaction; Frappe is told, and what the failed
    # attempt left behind (its messages; its documents, which the next attempt builds anew) is dropped.
    frappe.db.rollback()
    _forget_messages_since(said_before)
    try:
        return attempt(True)
    except Exception as error:
        if _ends_an_attempt(error, kinds):
            frappe.db.rollback()
            _forget_messages_since(said_before)
        raise


class _NoLotThisAttempt(Exception):
    """Inside `create_lot_from_work_order` only, never handed to a caller: the database refused one statement
    of an attempt (`_conflict_errors`: 1213 or 1020) and no Lot of the Work Order was seen. `refused`: the
    database's error."""

    def __init__(self, refused):
        super().__init__(str(refused))
        self.refused = refused


def _attempt_lot_from_work_order(wo, refusal_at_the_insert_ends_the_attempt):
    """ONE whole attempt of `create_lot_from_work_order`; returns the new Lot's name.

      1. a NEW lot document is built (`_new_lot_of`, not inserted) from the Work Order as read before the lock,
         and the row of the naming series it will take is locked (`_lock_the_naming_series_row`; TASKS-437 item
         D.1, review finding 1), after it was inserted with `current` 0 when it was missing (TASKS-438 item E.4);
      2. the Work Order's row is locked, read again under that lock, and its state judged again; the Lot takes
         its Work Order, item and company from that read (`_take_the_work_order`). In BOTH attempts (TASKS-444
         item A4, decision 559): the state read before the lock may be older, so a Work Order stopped, closed or
         cancelled by another user meanwhile gets no Lot;
      3. the look for the Work Order's Lot under lock (`lot_of_work_order(..., for_update=True)`);
      4. a Lot found: the refusal that the Work Order has its Lot (`_refuse_second_lot`: the Lot named only to a
         user who may read it; after a refusal of the database in the first attempt, "press again" with no name,
         TASKS-450 item D.2), and the document of 1 is dropped;
      5. none: the document of 1 is marked (`LOOKED_UNDER_LOCK_FLAG`, TASKS-444 item A3), so that the insert's
         own check of "one Work Order, one Lot" (`_refuse_second_lot_at_insert`) is not made twice, and inserted.
    ONE lock order for every creator and every other lot insert (TASKS-446 item B.2, decision 569): the naming
    series' row, the Work Order's row, the two indexes of the look, the insert. Until TASKS-446 the Work
    Order's row came before the series row; with the insert's own check taking the same locks (TASKS-444 A3)
    that let a transaction inserting Lots for two Work Orders deadlock with a creator (see
    `_refuse_second_lot_at_insert`). Every insert of a lot record (the hierarchy button's Sub-lot and
    Container, "Duplicate Batch", a form, an import) takes that series row, by this app's check or at its
    naming, before any lock this check takes: while a creator holds the row, no other insert is between its
    naming and its row INSERT (where it would wait on the look's gap locks while holding the row the creator
    needs: the deadlock of the review's patterns P2 and P4); one that comes later waits at the series row and
    holds nothing the creator needs. A creator that comes after such an insert waits at 1 holding nothing.
    The cost: while it waits for a Work Order's row (another user stopping that Work Order, for one) it holds
    the week's series row, so other lot inserts of the week wait with it.

    When the database refuses 1, 2 or 3 (`_conflict_errors`): `_NoLotThisAttempt`, with no plain look (TASKS-448
    item C.1, decision 578: a plain look could name a Lot that is leaving this Work Order at that moment).
    When the database refuses a statement of the insert (the naming series' locking read in Frappe's
    `getseries`, the fence, the row itself, a hook): `_NoLotThisAttempt` if
    `refusal_at_the_insert_ends_the_attempt`; otherwise the insert is not wrapped at all and the error is
    handed on as it is.
    Every other error, at any statement, is handed on as it is: a lock wait that ran out, a validation or
    permission refusal, a lost connection."""
    try:
        lot = _new_lot_of(wo)
        # TASKS-446 item B.2: the naming series' row FIRST, in the order of every other lot insert; the second of
        # two creators of the same week waits here, holding no Work Order's row
        _lock_the_naming_series_row(lot)
        # then the Work Order's row: what it reads is what is committed then (a locking read), whatever this
        # request read before
        locked = frappe.db.get_value(
            "Work Order", wo.get("name"), WORK_ORDER_FIELDS_FOR_A_LOT, as_dict=True, for_update=True
        )
        if not locked:
            frappe.throw(_("Work Order {0} does not exist.").format(wo.get("name")))
        _refuse_work_order_state(locked)
        wo = locked
        _take_the_work_order(lot, wo)
        # a locking read: what is committed now, whatever this request read before it waited
        existing = lot_of_work_order(wo.get("name"), for_update=True)
    except _conflict_errors() as refused:
        # TASKS-427 item A.8 (decision 482): the database refused one of the locking reads (1213, or 1020 with
        # snapshot isolation on) and has undone this request's transaction. TASKS-448 item C.1 (decision 578): no
        # plain look any more (it could name a Lot that is leaving this Work Order at that moment): the attempt
        # ends; the second attempt, when one is made, refuses only on a Lot it finds UNDER LOCK, and then names none
        # (TASKS-450 item D.2: "press again")
        raise _NoLotThisAttempt(refused) from refused
    if existing:
        _refuse_second_lot(wo.get("name"), existing)
    # TASKS-444 item A3: the insert's own check (`batch_amb_before_insert`) is not made a second time for this
    # document: its locks are held and its look was made, just above, in this transaction
    lot.flags[LOOKED_UNDER_LOCK_FLAG] = wo.get("name")
    if not refusal_at_the_insert_ends_the_attempt:
        lot.insert()
        return lot.name
    try:
        lot.insert()
    except _conflict_errors() as refused:
        raise _NoLotThisAttempt(refused) from refused
    except Exception as error:
        # TASKS-448 item C.3: a conversion inside the insert's hooks (the fence's, for one) ends the attempt too
        if _refused_by_the_database(error):
            raise _NoLotThisAttempt(error) from error
        raise
    return lot.name


def create_lot_from_work_order(work_order):
    """THE writer of a level 1 lot record from a Work Order (decision 443); returns the new record's name.

    Until this task no server code did it: a Lot was a blank form on which the user chose the Work Order. This
    sets on a new record what that form set (level 1, the group flag, the Work Order, its item and company) and
    inserts it; everything else is the controller's own work at the insert, as for the form: the fields read from
    the Work Order, the golden number and its fence, the title.

    Refused, and nothing is written:
      * no Work Order, or one that does not exist, or one the user may not read;
      * a draft Work Order (not submitted): it may still change or be deleted, and its number feeds the golden
        number;
      * a cancelled, closed or stopped Work Order: no production runs on it (a stopped one can be re-opened,
        then the Lot can be created). A completed Work Order is accepted: its lot may be recorded late;
      * a Work Order that already has a level 1 lot record: the refusal names it to a user who may read it, and
        to no one else (TASKS-444, second read, finding 5; after a refusal of the database the second attempt
        names it to no one, TASKS-450 item D.2). One Work Order, one Lot; more
        material of the same Work Order is a Sub-lot under that Lot.
    The insert checks the user's permission to create a lot record, as every insert does.

    Two users at once (review of TASKS-425; TASKS-426 item D, decision 452): before the lot record is looked
    for, the naming series' row and then the Work Order's row are locked (`SELECT ... FOR UPDATE`; that order
    since TASKS-446 item B.2, decision 569), held until this request commits or rolls back. A second request
    for the same Work Order waits there (at the series row, which every lot insert of the week takes), and
    looks for the lot record only after the first has committed its own. The row is read under that lock and the Work Order's state judged again, in
    every attempt (TASKS-444 item A4, decision 559): the state read before the lock may be older. The look itself is a locking read (`lot_of_work_order(..., for_update=True)`):
    it answers from what is committed at that moment, so the second request finds the first one's lot record
    and is refused. (Under REPEATABLE READ a plain read answered from the request's older snapshot and could
    miss it: the lock then only put the two in line.)

    WHEN THE DATABASE REFUSES A STATEMENT (TASKS-427 item A.8, decision 482; TASKS-433, fix after the
    two-session probe of item C.1). Error 1213 (deadlock) and, with `innodb_snapshot_isolation` ON, error 1020
    ("record has changed since last read") are raised by Frappe as `frappe.QueryDeadlockError`; with either
    the database has undone the request's WHOLE transaction. That class only is caught (`_conflict_errors`).
    The work is one attempt (`_attempt_lot_from_work_order`): lock the naming series' row, then the Work
    Order's row, look for its Lot under lock, refuse by name when there is one, otherwise build the Lot and insert it.
      * TASKS-448 item C.1 (decision 578): a refused locking read is followed by NO plain look (until then one
        was, and the Lot it saw was named; measured on the scratch site, it could name a Lot that a save was
        moving to another Work Order at that moment). The attempt ends.
      * The WHOLE attempt is made ONCE more, wherever the refusal came: at the locking reads, or
        inside the insert. Measured on the scratch site after the Search Index on `work_order_ref`
        (TASKS-433 item C.1): the look for a Work Order no record names takes only a gap lock of that index,
        so two creators for two DIFFERENT new Work Orders both passed their look; the first one's row insert
        then waited on the other's gap lock while the other waited on the first one's row of the naming
        series (Frappe's `getseries`, a locking read inside `lot.insert()`), and the database ended one of
        them with 1213; with the setting on, a Lot created and committed meanwhile for another Work Order
        refused that same series read with 1020. TASKS-437 item D.1 made the look also take a gap lock of
        the index on the older `work_order`, which a new lot record leaves empty: on a site where no lot
        record fills it, every look takes the same gap (the end of that index), where the entry of nearly
        every new lot record goes, so that cycle could close between ANY two creators, and between a creator
        and any other lot insert, whose user would get the raw error (review of TASKS-437, findings 1 and 2).
        Since then the attempt locks the naming series' row BEFORE the look (`_attempt_lot_from_work_order`):
        those cycles need another insert between its naming and its row INSERT while the look's gap locks
        are held, and the series row now keeps every other lot insert out of that window. With the setting
        on, a lot record committed after this request's first read refuses that series lock with 1020:
        before the look now, and inside this attempt. Since TASKS-446 item B.2 the series row is locked
        before the Work Order's row too: the first lock of the attempt. Before the second attempt: `frappe.db.rollback()` (the database has
        already undone everything; this makes Frappe agree: its count of writes, its queues of callbacks
        after a commit and after a rollback, its value cache), the messages the failed attempt left in
        `frappe.local.message_log` are taken out, and the half-inserted document is dropped: the second
        attempt builds a new one. It reads the Work Order's row again under its lock and judges its state
        again, as the first attempt does (what was read before the error is older than the error).
      * The second attempt creates the Lot (the caller gets its name, as from a first attempt), or is refused
        because another lot record holds the Work Order or the number (found UNDER LOCK; the refusal is marked
        `REFUSED_BY_ANOTHER_LOT_RECORD`), or is refused again by the database: in these last two cases Frappe's state is
        rolled back again, the failed attempt's messages are taken out, and the insert's sentence asks to press again,
        naming no record (TASKS-450 item D.2, decision 590 d)
        ("Another lot record was being created at the same moment; press again.", TASKS-448 item C.1). Never a third attempt, never a wait, never the database's raw error.
    The second attempt is made ONLY when it is safe to end the transaction here: this request had written
    nothing in it before the first locking read (`_nothing_written_in_this_transaction`, read before that
    read), and Frappe's transaction control is not switched off (`_transaction_control_is_ours`; it is off
    inside a `doc_events` hook). The database has undone the whole transaction: to carry on would lose a
    caller's earlier writes without a word. With earlier writes, or when that cannot be known:
      * a refused locking read: no second attempt, the insert's sentence, which names no Lot;
      * a refusal inside the insert: the insert is not wrapped, and the database's own error is handed on
        as it is. A caller that wrote before must see the real error: its writes are gone.
    What the rollback does NOT take back, so a caller must not have relied on it before calling this: locks
    a caller took by its own locking reads, callbacks a caller queued for after the commit, and writes the
    count does not see (see `_nothing_written_in_this_transaction`). The one caller today,
    `create_hierarchy_record` for level 1, does none of these: it calls this first thing."""
    if not work_order or not isinstance(work_order, str) or not work_order.strip():
        frappe.throw(_("A Lot is created from a Work Order: choose one."))
    work_order = work_order.strip()
    wo = frappe.db.get_value("Work Order", work_order, WORK_ORDER_FIELDS_FOR_A_LOT, as_dict=True)
    if not wo:
        frappe.throw(_("Work Order {0} does not exist.").format(work_order))
    frappe.has_permission("Work Order", "read", wo.get("name"), throw=True)
    _refuse_work_order_state(wo)
    # TASKS-500 item A2 (switch `amb_lot_stock_batch`, off by default): a Laboratory order gets no Lot, said before
    # any lock is taken (the insert's own check says it again for every other path)
    from amb_w_spc.sfc_manufacturing import lot_stock_batch

    lot_stock_batch.refuse_lot_of_laboratory_order_named(wo.get("name"))
    # read BEFORE the first locking read: after a refusal of the database the count says nothing any more
    may_try_again = _may_make_it_once_more()
    said_before = _messages_now()

    def attempt(again):
        try:
            return _attempt_lot_from_work_order(wo, again or may_try_again)
        except Exception as error:
            # TASKS-450 item D.2 (decision 590 d): after a refusal of the database (the first attempt ended), a
            # refusal because ANOTHER lot record holds the Work Order or the number (`REFUSED_BY_ANOTHER_LOT_RECORD`:
            # the look under lock, "already has a Lot"; the golden number's fence, "Golden Number Collision") is
            # answered only "press again": no lot record is named, to a reader neither. The second attempt ends as
            # a refused one (rolled back, its messages taken out). Pressing again gives that refusal without the
            # conflict, naming the record only to a reader. Every other refusal (the Work Order's state, a
            # permission) is handed on as it is
            if not again or not getattr(error, REFUSED_BY_ANOTHER_LOT_RECORD, False):
                raise
            raise _NoLotThisAttempt(None) from None

    try:
        # TASKS-438 item E.3: the second attempt, its rollbacks and the messages taken out are the shared
        # `_once_more_after_a_conflict`, as for the hierarchy button's child and "Duplicate Batch". The first
        # attempt wraps the insert only when a second attempt may be made; the second always does.
        return _once_more_after_a_conflict(
            attempt,
            may_try_again,
            said_before,
            refused=(_NoLotThisAttempt,),
        )
    except _NoLotThisAttempt as ended:
        refused = ended.refused
    # TASKS-448 item C.1 (decision 578): after a converted conflict, only "press again", the insert's sentence
    _refuse_insert_refused_by_the_database(said_before, refused)


@frappe.whitelist(methods=["POST"])
def create_hierarchy_record(level, parent=None, work_order=None):
    """The hierarchy button's one server call: add a record of `level` ("1" Lot, "2" Sub-lot, "3" Container) and
    return {"name", "level"}. The browser sends the level and, for a Sub-lot or a Container, the parent; for a
    Lot, the Work Order. Nothing else is taken from the browser.

    A Sub-lot or a Container: the parent is judged here again (`_refuse_wrong_parent`), then `create_child_batch`
    creates the child as it always did. A refusal that function reports is raised here, so the request writes
    nothing (the group flag it may have set on the parent included). A Lot: `create_lot_from_work_order`.
    Every refusal is a message of the server; the form adds none.

    POST only: it writes, and a GET (a link, an image address) must not be able to create a record."""
    level = str(level or "")
    if level not in HIERARCHY_LEVELS:
        frappe.throw(_("Choose Lot, Sub-lot or Container."))
    if level == "1":
        return {"name": create_lot_from_work_order(work_order), "level": level}
    _refuse_wrong_parent(level, parent)
    made = create_child_batch(parent, level) or {}
    if not made.get("success") or not made.get("name"):
        frappe.throw(made.get("message") or _("The {0} was not created.").format(_level_label(level)))
    return {"name": made.get("name"), "level": level}


_MINT_PLANT_NAMES = {"Mix": "1", "Dry": "2", "Juice": "3", "Laboratory": "4", "Formulated": "5"}


def _mint_plant_digit(doc):
    """TASKS-500 fix round, F4: the plant digit `BatchAMB.set_batch_naming` gives `doc`, by the same steps in the
    same order (it changes no record; like the mint, `get_plant_code_for_batch` can write an Error Log row;
    its equality with the mint is a test, test_lot_stock_batch_500): the record's
    `get_plant_code_for_batch`, then its Production Plant (its id, else its name's plant type), then the digits at
    the start of `production_plant_name`; the leading digits of the result, else "1"."""
    import re

    get_plant = getattr(doc, "get_plant_code_for_batch", None)
    plant_code = get_plant() if callable(get_plant) else "1"
    production_plant = getattr(doc, "production_plant", None)
    if production_plant:
        try:
            plant_doc = frappe.get_doc("Production Plant AMB", production_plant)
            if getattr(plant_doc, "production_plant_id", None):
                plant_code = str(plant_doc.production_plant_id)
            else:
                plant_name = getattr(plant_doc, "production_plant_name", "") or ""
                for plant_type, code in _MINT_PLANT_NAMES.items():
                    if plant_type.lower() in plant_name.lower():
                        plant_code = code
                        break
        except Exception:
            for plant_type, code in _MINT_PLANT_NAMES.items():
                if plant_type.lower() in (production_plant or "").lower():
                    plant_code = code
                    break
    if plant_code == "1" and getattr(doc, "production_plant_name", None):
        plant_match = re.match(r"(\d+)", str(doc.production_plant_name))
        if plant_match:
            plant_code = plant_match.group(1)
    leading = re.match(r"\d+", str(plant_code))
    return leading.group() if leading else "1"


def _value_minted_for(batch, value):
    """TASKS-500 fix round, F4: True when `value` is, WHOLE, the lot number the mint gives record `batch`, computed
    again by the mint's own parts (the lot number rule is not changed): CCCC = the first four characters of its
    item to manufacture ("0000" for none); FFF = `wo_tail_consecutive` of the Work Order its number was minted from
    (`MINTED_FROM_WORK_ORDER`, written by the mint in the same save and never taken from a request, TASKS-461 item
    K.2), or, with the projection switch on (whose mint takes FFF from its counter), the consecutive the mint
    stored in that same save; YY = the mint clock's year (`mint_year_yy`); P = `_mint_plant_digit`. A record that
    names no such Work Order answers False. It changes no record and saves nothing. One write it can cause, the
    mint's own (fix round G3, kept so the digit stays the mint's): when the record's Sample Request or Work Order
    cannot be read, `get_plant_code_for_batch` writes an Error Log row ("Plant Code"), as it does at every mint."""
    from amb_w_spc.sfc_manufacturing.golden_number import mint_year_yy, wo_tail_consecutive

    minted_from = str(getattr(batch, MINTED_FROM_WORK_ORDER, None) or "").strip()
    value = str(value or "").strip()
    if not minted_from or not value:
        return False
    item_code = str(getattr(batch, "item_to_manufacture", None) or "").strip()
    if not item_code:
        return False
    cccc = item_code[:4] or "0000"
    tail = f"{mint_year_yy()}{_mint_plant_digit(batch)}"
    if value == f"{cccc}{wo_tail_consecutive(minted_from)}{tail}":
        return True
    from amb_w_spc.sfc_manufacturing.batch_projection import is_projection_enabled

    stored_fff = str(getattr(batch, "custom_consecutive", None) or "").strip()
    return bool(is_projection_enabled() and stored_fff and value == f"{cccc}{stored_fff}{tail}")


@frappe.whitelist()
def assign_golden_number_to_batch(batch_name):
    """Manual golden-number assignment — a COPIER, not a computer (T3-v1).

    Copies custom_generated_batch_name into custom_golden_number when, and only
    when, the golden is empty and a well-formed computed value exists. Never
    generates a value: random assignment is deleted (I1); computing a missing
    derived value is Rung 4's lane, not this control's.

    Returns a dict naming BOTH the sentence and the indicator (I4a/I4b); the
    client renders both verbatim and adds no wording of its own. Outcomes:
      assigned                    green   the ONLY branch that writes (once)
      refused_*                   orange  writes nothing, names the problem (I5/I7)
      already_assigned            blue    writes nothing (I8)
      already_assigned_mismatch   orange  writes nothing — a FINDING (B2):
        LEVEL-SCOPED by the maintained mirror, comparing STORED fields only.
        The :57/:816 mirror sets derived == golden on every Document-path save
        at L1, so at L1 this warning is unreachable in practice; it CAN fire at
        L2/L3 (the mirror is level-scoped — A-II, 3/3 predictions) and for
        divergences written past the Document layer (frappe.db.set_value).
        It never computes a value and never writes one.
    """
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)
        golden = (batch.custom_golden_number or "").strip()
        derived = (batch.custom_generated_batch_name or "").strip()

        if golden:
            # Branch 2 — golden populated: NO branch below writes (I8).
            if derived and derived != golden:
                return {
                    "outcome": "already_assigned_mismatch",
                    "indicator": "orange",
                    "golden_number": golden,
                    "derived_value": derived,
                    "message": (
                        f"ALREADY ASSIGNED: {golden}. Stored derived value "
                        f"differs: {derived} — a FINDING, nothing changed."
                    ),
                }
            return {
                "outcome": "already_assigned",
                "indicator": "blue",
                "golden_number": golden,
                "message": f"ALREADY ASSIGNED: {golden} — not re-assigned.",
            }

        # Branch 1 — golden empty.
        if derived:
            from amb_w_spc.sfc_manufacturing.golden_number import GOLDEN_RE
            if not GOLDEN_RE.match(derived):
                # I7: a complete, well-formed value or nothing.
                return {
                    "outcome": "refused_malformed_derived",
                    "indicator": "orange",
                    "derived_value": derived,
                    "message": (
                        f"CANNOT ASSIGN — computed value '{derived}' is "
                        "malformed (expected 10 digits). Nothing written."
                    ),
                }
            # TASKS-500 item A1, gap 2 (fix round F4): the copy is made only of the value the MINT gives this record:
            # the WHOLE value must equal the lot number the mint gives this record, computed again (`_value_minted_for`:
            # item, FFF of the Work Order it was minted from, year, plant digit). A value typed or sent by REST into
            # "Generated Batch Name" (read only on the form, not on the server) is refused. Nothing is written.
            if not _value_minted_for(batch, derived):
                return {
                    "outcome": "refused_not_minted",
                    "indicator": "orange",
                    "derived_value": derived,
                    "message": frappe._(
                        "CANNOT ASSIGN — the value {0} in Generated Batch Name was not written by the lot number's mint for this record: it is not the number the mint gives this record from its item, the Work Order it was minted from, the year and the plant. Nothing written. The lot number is made from the record's Work Order when the record is saved."
                    ).format(derived),
                }
            try:
                # Card 2: the last unfenced door. The fence THROWS (Document-
                # layer law); this control returns dicts (:1991-1993 law).
                # Translate — the RULED sixth outcome renders THE FENCE'S OWN
                # SENTENCE (one sentence, one census, one def). K4: nothing
                # written on refusal — golden AND derived untouched.
                _enforce_l1_golden_fence(derived, doc_name=batch.name, verb="ASSIGN")
            except frappe.ValidationError as fence_refusal:
                # AF-1: the throw already queued a RED message_log entry; left
                # in place it ships as _server_messages on the 200 and the desk
                # repaints the ruled orange red. The dict below is the signal.
                frappe.clear_last_message()
                return {
                    "outcome": "refused_collision",
                    "indicator": "orange",
                    "derived_value": derived,
                    "message": str(fence_refusal),
                }
            batch.custom_golden_number = derived
            batch.save()
            return {
                "outcome": "assigned",
                "indicator": "green",
                "golden_number": derived,
                "message": f"ASSIGNED from computed value: {derived}",
            }

        if not (batch.item_to_manufacture or "").strip():
            # Q-A's narrowed case: a duplicate-without-item lands exactly here.
            return {
                "outcome": "refused_missing_input",
                "indicator": "orange",
                "message": (
                    "CANNOT ASSIGN — missing item_to_manufacture. No computed "
                    "value is present and none can be derived without it."
                ),
            }
        return {
            "outcome": "refused_no_derived",
            "indicator": "orange",
            "message": (
                "CANNOT ASSIGN — no computed value present "
                "(custom_generated_batch_name is empty). Compute it first."
            ),
        }

    except Exception as error:
        # Review of TASKS-426, finding 9: a deadlock and a lock wait that ran out are handed on as they are. The
        # fence above is a locking read and `batch.save()` writes: when the database ends this request with a
        # deadlock it has rolled it back, and the handler below would turn that into the outcome "error" and a
        # request that ends well with only an Error Log row. Handed on, the user sees Frappe's own "try again".
        # (The same two kinds as `_never_swallowed`; written out here because this function reads no helper.)
        lock_failures = tuple(
            kind
            for kind in (
                getattr(frappe, "QueryDeadlockError", None),
                getattr(frappe, "QueryTimeoutError", None),
            )
            if isinstance(kind, type) and issubclass(kind, BaseException)
        )
        if lock_failures and isinstance(error, lock_failures):
            raise
        frappe.log_error(
            title="Golden Number Assignment Error",
            message=frappe.get_traceback(),
        )
        return {
            "outcome": "error",
            "indicator": "red",
            "message": "Golden Number assignment failed — see Error Log.",
        }


@frappe.whitelist()
def update_planned_qty_from_work_order(batch_name):
    """Manual trigger to update planned quantity from Work Order"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)

        work_order_name = None
        if batch.work_order_ref:
            work_order_name = batch.work_order_ref
        elif batch.work_order:
            work_order_name = batch.work_order

        if work_order_name:
            wo = frappe.get_doc("Work Order", work_order_name)
            batch.planned_qty = wo.qty
            batch.save()

            return {
                "success": True,
                "planned_qty": batch.planned_qty,
                "message": f"Planned quantity updated to {batch.planned_qty}",
            }
        else:
            return {
                "success": False,
                "message": "No work order linked to this batch",
            }

    except Exception as e:
        frappe.log_error(f"Planned Qty Update Error: {str(e)}")
        return {"success": False, "message": str(e)}


@frappe.whitelist()
def calculate_batch_cost(batch_name):
    """Calculate batch cost for the Calculate Cost button"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)

        material_cost = batch.material_cost or 0
        labor_cost = batch.labor_cost or 0
        overhead_cost = batch.overhead_cost or 0

        total_batch_cost = material_cost + labor_cost + overhead_cost

        batch_quantity = batch.batch_quantity or 1
        cost_per_unit = (
            total_batch_cost / batch_quantity if batch_quantity > 0 else 0
        )

        return {
            "total_batch_cost": total_batch_cost,
            "cost_per_unit": cost_per_unit,
        }

    except Exception as e:
        frappe.log_error(f"Batch Cost Calculation Error: {str(e)}")
        return {"total_batch_cost": 0, "cost_per_unit": 0}


@frappe.whitelist()
def duplicate_batch(source_name):
    """Duplicate a batch - for Duplicate Batch button

    TASKS-427 item A.4 (decision 461): a Sub-lot or a Container (level 2 or more) is copied as a SIBLING
    (`duplicate_child`). A Lot (level 1) is copied as before this task, below.

    TASKS-444 item N1 (decision 560): FIRST, before anything is read from it or copied, the user's read
    permission on the source, for every level. Refused: Frappe's permission error, nothing written, nothing of
    the source returned (not even its level, which decides the path); outside the handler below, so no Error Log
    row and no "Error duplicating batch" with the error's text. Until this task a Lot the user could not read was
    copied, and the copy, which the user then owns, carried its fields.

    TASKS-446 item B.4 (decision 570, N5 for the Duplicate): a source the user may not read and a source that
    does not exist get the SAME answer, `_refuse_unreadable_or_missing_lot`: one sentence, Frappe's
    `PermissionError` (HTTP 403), and the same message log, so the answer does not tell whether a record of that
    name exists. Read is asked quietly (`_may_read_lot_record_quietly`: Frappe's real check, which for a record
    that exists would otherwise leave "User ... does not have doctype access" beside it). Until this task a
    missing name got Frappe's "not found" (404) from `frappe.get_doc`, and an unreadable one Frappe's own
    permission refusal. The level that decides the path is read from the same row, after the check."""
    row = _lot_row(source_name)
    if not row or not _may_read_lot_record_or_not(row.get("name")):
        _refuse_unreadable_or_missing_lot(source_name)
    if _level_number(_level_of(row)) >= 2:
        return duplicate_child(source_name)
    # TASKS-438 item E.3 (decision 526): refused by the database (`_conflict_errors`) anywhere in the attempt, the
    # insert included, the WHOLE attempt is made once more from a new copy (`_once_more_after_a_conflict`), when it
    # is safe to end the transaction here (read before the attempt); refused again, the sentence that asks to
    # press again (`_refuse_copy_refused_twice`), with no Error Log row. Not safe: the handler below, as before.
    may_try_again = _may_make_it_once_more()
    said_before = _messages_now()

    def attempt(again):
        source_batch = frappe.get_doc("Batch AMB", source_name)
        new_batch = frappe.copy_doc(source_batch)

        new_batch.work_order_ref = None
        # TASKS-397 review, finding 5: the older Work Order field too, or validate's planned-quantity sync reads it and
        # adds a second history row to a copy that is to have one (decision 346)
        new_batch.work_order = None
        new_batch.stock_entry_reference = None
        new_batch.lote_amb_reference = None
        # TASKS-448 item C.2 (decision 580): nothing of the source's identity (`LOT_IDENTITY_FIELDS`: the number, the
        # generated name, its parts, the batch id, the title, and the two links above; `frappe.copy_doc` copies "no copy" fields too), and no
        # number minted at this insert: the copy gets one by the minter's rules at the first save that names its
        # Work Order (`LOT_COPY_WAITS_FOR_ITS_WORK_ORDER`). Until then the minter would derive it from no Work Order
        # TASKS-448 site run, defect 3: the same mark tells Frappe's mandatory check of THIS insert not to ask for the
        # fields emptied here (`LOT_COPY_EMPTIES`, `BatchAMB._get_missing_mandatory_fields`); every other one it asks
        for fieldname in LOT_COPY_EMPTIES:
            new_batch.set(fieldname, None)
        new_batch.flags[LOT_COPY_WAITS_FOR_ITS_WORK_ORDER] = True
        # a copy is a new lot record (TASKS-384 B3, decisions 345 and 346): Pending, no certificate, no certificate
        # link, none of the source's history rows, its parent pointer kept, one history row "copied from <source>";
        # always Pending, whatever the record above it carries (decision 461; lot_quality.insert_copy)
        try:
            lot_quality.insert_copy(new_batch, source_name)
        finally:
            new_batch.flags.pop(LOT_COPY_WAITS_FOR_ITS_WORK_ORDER, None)  # its later saves mint as any Lot's

        return new_batch.name

    try:
        try:
            return _once_more_after_a_conflict(attempt, may_try_again, said_before)
        except Exception as error:
            # TASKS-448 item C.3: the database's 1213/1020, or a hook's conversion of it (`_ends_an_attempt`)
            if not _ends_an_attempt(error) or not may_try_again:
                raise  # not safe to try again: the handler below, as before TASKS-438
    except Exception as e:
        # TASKS-448 item C.3: a hook's conversion, when it was not safe to try again: as it is, no Error Log row
        if _refused_by_the_database(e):
            raise
        frappe.log_error(f"Batch Duplication Error: {str(e)}")
        frappe.throw(f"Error duplicating batch: {str(e)}")
    _refuse_copy_refused_twice(source_name)


def _refuse_copy_refused_twice(source_name):
    """TASKS-438 item E.3 (decision 526): "Duplicate Batch" of lot record `source_name` was refused by the
    database twice (`_once_more_after_a_conflict`); both attempts were rolled back, nothing was written. One
    sentence, no raw error, no Error Log row."""
    frappe.throw(
        _(
            "No copy of lot record {0} was created, because another lot record was being created or saved at the "
            "same moment. Nothing was changed; press the button again."
        ).format(source_name),
        title=_("No record was created"),
    )


@frappe.whitelist()
def check_bom_exists(batch_name):
    """Check if BOM already exists for this batch"""
    batch = frappe.get_doc("Batch AMB", batch_name)

    existing_bom = frappe.db.get_value(
        "BOM Creator", {"project": batch_name}, ["name", "item_code"]
    )

    if existing_bom:
        return {
            "exists": True,
            "bom_name": existing_bom[0],
            "item_code": existing_bom[1],
        }

    return {"exists": False}


@frappe.whitelist()
def get_work_order_details(work_order):
    """Get work order details"""
    wo = frappe.get_doc("Work Order", work_order)
    return {
        "item_to_manufacture": wo.production_item,
        "planned_qty": wo.qty,
        "company": wo.company,
    }


@frappe.whitelist()
def get_available_containers(warehouse=None):
    """Get available containers"""
    return []


@frappe.whitelist()
def get_running_batch_announcements(
    include_companies=True, include_plants=True, include_quality=True
):
    """Get running batch announcements for widget

    TASKS-446 item B.7 (decision 573 a): only lot records the user may READ. Until this task the list was read with
    `frappe.get_all`, which checks no permission, so the desk's Production Monitor showed every lot record, its
    level, item and status to any desk user, a user with no read on Batch AMB among them (TASKS-444 site run). Now:
      * a user with no read on the DocType (`frappe.has_permission("Batch AMB", "read")`, asked without a record and
        without throw, so Frappe prints nothing) gets the empty answer of a site with no lot record, and nothing is
        read;
      * a reader gets `frappe.get_list`, Frappe's permission-aware list query: the role's read, the user's User
        Permissions, "only if creator", and any permission query condition apply, so a record the user may not
        read is not listed.
    The fields, the filter, the order, the limit and the shape of the answer are unchanged."""
    try:
        if not frappe.has_permission("Batch AMB", "read"):
            return {
                "success": True,
                "message": "No active batches",
                "announcements": [],
                "grouped_announcements": {},
                "stats": {"total": 0},
            }
        batches = frappe.get_list(
            "Batch AMB",
            filters={"docstatus": ["!=", 2]},
            fields=[
                "name",
                "title",
                "item_to_manufacture",
                "item_code",
                "wo_item_name",
                "quality_status",
                "target_plant",
                "production_plant_name",
                "custom_plant_code",
                "custom_batch_level",
                "barrel_count",
                "total_net_weight",
                "wo_start_date",
                "modified",
                "creation",
                "work_order_ref",
                "custom_golden_number",
            ],
            order_by="modified desc",
            limit=50,
        )

        if not batches:
            return {
                "success": True,
                "message": "No active batches",
                "announcements": [],
                "grouped_announcements": {},
                "stats": {"total": 0},
            }

        announcements = []
        grouped = {}
        stats = {
            "total": len(batches),
            "high_priority": 0,
            "quality_check": 0,
            "container_level": 0,
        }

        for batch in batches:
            company = (
                batch.production_plant_name or batch.target_plant or "Unknown"
            )

            announcement = {
                "name": batch.name,
                "title": batch.title or batch.name,
                "batch_code": batch.name,
                "item_code": batch.item_to_manufacture
                or batch.item_code
                or "N/A",
                "status": "Active",
                "company": company,
                "level": batch.custom_batch_level or "Batch",
                "priority": "high"
                if batch.quality_status == "Failed"
                else "medium",
                "quality_status": batch.quality_status or "Pending",
                "content": (
                    f"Item: {batch.wo_item_name or batch.item_code or 'N/A'}\n"
                    f"Plant: {batch.custom_plant_code or 'N/A'}\n"
                    f"Weight: {batch.total_net_weight or 0}\n"
                    f"Barrels: {batch.barrel_count or 0}"
                ),
                "message": f"Level {batch.custom_batch_level or '?'} batch in production",
                "modified": str(batch.modified) if batch.modified else "",
                "creation": str(batch.creation) if batch.creation else "",
                "batch_name": batch.name,
                "work_order": batch.work_order_ref or "N/A",
                "plant": batch.custom_plant_code
                or batch.production_plant_name
                or "N/A",
                "golden_number": batch.custom_golden_number or "",
            }

            announcements.append(announcement)

            if batch.quality_status == "Failed":
                stats["high_priority"] += 1
            if batch.quality_status in ["Pending", "In Testing"]:
                stats["quality_check"] += 1
            if batch.custom_batch_level == "3":
                stats["container_level"] += 1

            if include_companies:
                plant = batch.custom_plant_code or "1"
                if company not in grouped:
                    grouped[company] = {}
                if plant not in grouped[company]:
                    grouped[company][plant] = []
                grouped[company][plant].append(announcement)

        return {
            "success": True,
            "announcements": announcements,
            "grouped_announcements": grouped,
            "stats": stats,
        }

    except Exception as e:
        import traceback

        frappe.log_error(
            f"Widget error: {str(e)}\n{traceback.format_exc()}",
            "Batch Widget Error",
        )
        return {
            "success": False,
            "error": str(e),
            "message": "Failed to load batch data",
        }


@frappe.whitelist()
def get_packaging_from_sales_order(batch_name):
    """Get packaging info from Sales Order and map to Item Codes"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)

        sales_order = None

        if getattr(batch, "sales_order_related", None):
            sales_order = batch.sales_order_related

        if not sales_order and batch.work_order_ref:
            try:
                wo = frappe.get_doc("Work Order", batch.work_order_ref)
                if hasattr(wo, "sales_order") and wo.sales_order:
                    sales_order = wo.sales_order
            except Exception as e:
                frappe.log_error(f"Error fetching WO sales order: {str(e)}")

        if not sales_order and batch.item_to_manufacture:
            try:
                wo_list = frappe.get_all(
                    "Work Order",
                    filters={
                        "production_item": batch.item_to_manufacture,
                        "docstatus": ["!=", 2],
                    },
                    fields=["name", "sales_order"],
                    order_by="creation desc",
                    limit=1,
                )
                if wo_list and wo_list[0].get("sales_order"):
                    sales_order = wo_list[0]["sales_order"]
            except Exception as e:
                frappe.log_error(
                    f"Error searching WO for sales order: {str(e)}"
                )

        if not sales_order:
            return {
                "success": False,
                "message": "No Sales Order linked to this batch",
                "primary": None,
                "secondary": None,
                "net_weight": 0,
                "packages_count": 1,
            }

        so = frappe.get_doc("Sales Order", sales_order)

        primary_item = map_packaging_text_to_item(so.custom_tipo_empaque)
        secondary_item = (
            map_packaging_text_to_item(so.empaque_secundario)
            if so.empaque_secundario
            else None
        )

        net_weight = (
            parse_weight_from_text(so.custom_peso_neto)
            if so.custom_peso_neto
            else 220
        )

        total_weight = (
            batch.total_net_weight or batch.total_quantity or 1000
        )
        packages_count = (
            int(total_weight / net_weight) if net_weight > 0 else 1
        )

        return {
            "success": True,
            "primary": primary_item,
            "primary_name": frappe.db.get_value(
                "Item", primary_item, "item_name"
            )
            if primary_item
            else None,
            "primary_text": so.custom_tipo_empaque,
            "secondary": secondary_item,
            "secondary_name": frappe.db.get_value(
                "Item", secondary_item, "item_name"
            )
            if secondary_item
            else None,
            "secondary_text": so.empaque_secundario,
            "net_weight": net_weight,
            "packages_count": packages_count,
            "sales_order": so.name,
        }

    except Exception as e:
        frappe.log_error(
            f"Error getting packaging: {str(e)}", "Packaging Fetch Error"
        )
        return {
            "success": False,
            "error": str(e),
            "message": f"Failed to fetch packaging: {str(e)}",
        }


def map_packaging_text_to_item(packaging_text):
    """Smart mapping from free text to Item Code"""
    if not packaging_text:
        return None

    text_lower = packaging_text.lower()

    PACKAGING_MAP = {
        "220l": "E001",
        "220 l": "E001",
        "barrel blue": "E001",
        "barrel 220": "E001",
        "polyethylene barrel": "E002",
        "reused barrel": "E002",
        "25kg": "E003",
        "25 kg": "E003",
        "25kg drum": "E003",
        "drum 25": "E003",
        "10kg": "E004",
        "10 kg": "E004",
        "10kg drum": "E004",
        "drum 10": "E004",
        "20l": "E005",
        "20 l": "E005",
        "jug": "E005",
        "white jug": "E005",
        "tarima": "E006",
        "pallet 44": "E006",
        "pino real": "E006",
        "euro pallet": "E007",
        "euro": "E007",
        "reused pallet": "E008",
        "44x44": "E008",
        "bolsa": "E009",
        "poly bag": "E009",
        "polietileno": "E009",
        "30x60": "E009",
        "bag": "E009",
    }

    for keyword, item_code in PACKAGING_MAP.items():
        if keyword in text_lower:
            return item_code

    items = frappe.get_all(
        "Item",
        filters={
            "item_group": [
                "in",
                [
                    "FG Packaging Materials",
                    "SFG Packaging Materials",
                    "Raw Materials",
                ],
            ],
            "disabled": 0,
            "item_name": ["like", f"%{packaging_text.split()[0]}%"],
        },
        fields=["name", "item_name"],
        limit=1,
    )

    if items:
        return items[0].name

    return "E001"


def parse_weight_from_text(weight_text):
    """Parse weight from text like '5 Kg', '220', '10.5 kg'"""
    if not weight_text:
        return 0

    numbers = re.findall(r"\d+\.?\d*", str(weight_text))

    if numbers:
        return float(numbers[0])

    return 0


@frappe.whitelist()
def generate_batch_code(parent_batch=None, batch_level=None, work_order=None):
    """Generate batch code for automatic naming"""
    try:
        if batch_level == "1":
            code = f"BATCH-{''.join(random.choices(string.ascii_uppercase + string.digits, k=6))}"
        elif batch_level == "2" and parent_batch:
            parent_code = frappe.db.get_value(
                "Batch AMB", parent_batch, "custom_generated_batch_name"
            ) or "PARENT"
            code = f"{parent_code}-SUB"
        elif batch_level == "3" and parent_batch:
            parent_code = frappe.db.get_value(
                "Batch AMB", parent_batch, "custom_generated_batch_name"
            ) or "PARENT"
            code = f"{parent_code}-CONT"
        else:
            code = f"BATCH-{''.join(random.choices(string.ascii_uppercase + string.digits, k=8))}"

        return {"code": code}

    except Exception as e:
        frappe.log_error(f"Batch Code Generation Error: {str(e)}")
        return {"code": f"BATCH-ERROR-{str(e)[:10]}"}


@frappe.whitelist()
def get_work_order_data(work_order):
    """Get work order data for batch reference"""
    try:
        wo = frappe.get_doc("Work Order", work_order)
        return {
            "production_item": wo.production_item,
            "qty": wo.qty,
            "bom_no": wo.bom_no,
            "company": wo.company,
            "status": wo.status,
            "planned_start_date": wo.planned_start_date,
            "item_name": wo.item_name,
            "custom_plant_code": getattr(wo, "custom_plant_code", ""),
            "sales_order": getattr(wo, "sales_order", ""),
            "project": getattr(wo, "project", ""),
        }
    except Exception as e:
        frappe.log_error(f"Work Order Data Error: {str(e)}")
        return None


# ============================================
# SERIAL TRACKING INTEGRATION METHODS
# ============================================


@frappe.whitelist()
def schedule_batch(batch_name, scheduled_start):
    """Schedule a batch for processing"""
    batch = frappe.get_doc("Batch AMB", batch_name)
    batch.scheduled_start_date = scheduled_start
    batch.processing_status = "Scheduled"
    batch.save()
    return {"status": "success", "message": f"Batch {batch_name} scheduled"}


@frappe.whitelist()
def start_batch_processing(batch_name):
    """Start processing a batch"""
    batch = frappe.get_doc("Batch AMB", batch_name)
    batch.processing_status = "In Progress"
    batch.actual_start = now_datetime()
    batch.save()
    return {"status": "success", "message": f"Batch {batch_name} started"}


@frappe.whitelist()
def complete_batch_processing(batch_name, processed_quantity=None):
    """Complete batch processing"""
    batch = frappe.get_doc("Batch AMB", batch_name)
    batch.processing_status = "Completed"
    batch.actual_completion = now_datetime()
    if processed_quantity:
        batch.processed_quantity = processed_quantity
    batch.save()
    return {"status": "success", "message": f"Batch {batch_name} completed"}

@frappe.whitelist()
def resolve_container_prefix(batch, default_prefix=None):
    """Resolve container prefix (BRL / IBC / CTE / SMP) based on packaging/plant.

    For now this is hardcoded mapping; later we can move it to a DocType.
    """
    # Try from default_packaging_type + plant
    packaging_item = getattr(batch, "default_packaging_type", None) or ""
    plant_name = (batch.production_plant_name or "").lower()

    # Simple heuristic mapping – replace with DocType lookup later
    # BRL: barrels / juice
    # IBC: IBC containers
    # CTE: cuñete / drum
    # SMP: sample bags
    prefix = None

    if "ibc" in packaging_item.lower():
        prefix = "IBC"
    elif any(k in packaging_item.lower() for k in ["smp", "sample", "bag", "bolsa"]):
        prefix = "SMP"
    elif any(k in packaging_item.lower() for k in ["cte", "cunete", "cuñete", "drum"]):
        prefix = "CTE"
    elif any(k in plant_name for k in ["juice", "3 (juice)", "3 ( jugo )"]):
        prefix = "BRL"

    # Fallback
    return prefix or default_prefix


@frappe.whitelist()
def generate_serial_numbers(batch_name, quantity=1, prefix=None, packaging_type=None, tara_weight=None):
    """Generate serial numbers for batch and add to container_barrels table.

    Serial format (golden hierarchy):
      Level 3/4: <PREFIX>-<GoldenChain>-<NNN>
      where GoldenChain = title (e.g. 0334925261-1-C1) and NNN is 001..999
    """
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)

        if isinstance(quantity, str):
            quantity = int(quantity)

        batch_level = batch.custom_batch_level or "1"

        # Use hierarchical title as base (e.g. 0334925261-1-C1)
        base_title = batch.title or batch.custom_golden_number or batch.name

        # Resolve prefix based on packaging/plant, unless explicitly passed in
        resolved_prefix = prefix or resolve_container_prefix(batch, default_prefix=None)

        # Collect existing serials in the child table
        existing_serials = []
        for row in batch.container_barrels:
            if row.barrel_serial_number and row.barrel_serial_number.strip():
                existing_serials.append(row.barrel_serial_number.strip())

        existing_count = len(existing_serials)
        new_serials = []
        # BUG-112V: Auto-fetch tara_weight from packaging_type Item if not provided
        resolved_tara = flt(tara_weight) if tara_weight else 0
        if not resolved_tara and packaging_type:
            resolved_tara = flt(frappe.db.get_value("Item", packaging_type, "weight_per_unit"))
        # BUG-119C: Refuse to silently create zero-tara barrels
        if not resolved_tara or resolved_tara <= 0:
            frappe.throw(_("Item {0} has no Weight Per Unit set on the Item master. "
                           "Please configure a non-zero weight_per_unit (kg) before generating barrel serials, "
                           "or pass an explicit tara_weight to this method.").format(packaging_type or ""))

        for i in range(quantity):
            seq_num = existing_count + i + 1

            # Level 3/4: PREFIX-GoldenChain-NNN (e.g. BRL-0334925261-1-C1-001)
            if batch_level in ("3", "4") and resolved_prefix:
                serial = f"{resolved_prefix}-{base_title}-{seq_num:03d}"
            else:
                # Generic fallback: GoldenChain-NNN
                serial = f"{base_title}-{seq_num:03d}"

            if len(serial) > 50:
                serial = serial[:50]

            new_serials.append(serial)

        # BUG-112R: Use only canonical Container Barrels fields from JSON
            row_data = {
                "barrel_serial_number": serial,
                "status": "Empty",
                "packaging_type": packaging_type or batch.default_packaging_type or "",
                "tara_weight": resolved_tara,
                "gross_weight": resolved_tara,
                "net_weight": 0,
                "weight_validated": 0,
                "batch_amb": batch_name,
                "item_code": batch.item_to_manufacture
                or getattr(batch, "current_item_code", "")
                or "",
                "created_date": nowdate(),
                "parent": batch.name,
                "parentfield": "container_barrels",
                "parenttype": "Batch AMB",
            }
            batch.append("container_barrels", row_data)

        # Persist a newline list of serials (for non-Level 4 batches)
        if batch_level != "4":
            existing_text = []
            if batch.custom_serial_numbers:
                existing_text = [
                    s.strip()
                    for s in batch.custom_serial_numbers.split("\n")
                    if s.strip()
                ]

            all_text = existing_text + new_serials
            truncated_text = []
            for text in set(all_text):
                if len(text) > 140:
                    truncated_text.append(text[:140])
                else:
                    truncated_text.append(text)

            batch.custom_serial_numbers = "\n".join(sorted(truncated_text))
            batch.custom_last_api_sync = now_datetime()
            batch.custom_serial_tracking_integrated = 1

        batch.save(ignore_permissions=True)
        frappe.db.commit()

        return {
            "status": "success",
            "message": f"Generated {len(new_serials)} serial numbers",
            "count": len(new_serials),
            "serial_numbers": new_serials,
        }

    except Exception as e:
        error_msg = f"Error generating serials for {batch_name[:30]}"
        frappe.log_error(
            title=error_msg,
            message=f"Details: {str(e)[:100]}...",
        )
        frappe.throw(f"Failed to generate serial numbers: {str(e)[:200]}")


@frappe.whitelist()
def integrate_serial_tracking(batch_name):
    """Integrate serial tracking using the real generate_serial_numbers"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)
        default_qty = int(batch.planned_qty or 5)
        prefix = resolve_container_prefix(batch, default_prefix=None)
        if batch.custom_batch_level == "4" and not prefix:
            prefix = "BRL"

        result = generate_serial_numbers(
            batch_name=batch_name,
            quantity=default_qty,
            prefix=prefix,
        )

        if result.get("status") == "success":
            return {
                "status": "success",
                "message": "Serial tracking integrated successfully",
                "serial_count": result.get("count", 0),
                "details": result,
            }
        else:
            return result
    except Exception as e:
        frappe.log_error(f"Integration error: {str(e)}")
        return {"status": "error", "message": f"Integration failed: {str(e)[:200]}"}
# ============================================
# QUICK ENTRY HELPER METHODS
# ============================================


@frappe.whitelist()
def get_sales_orders_with_work_orders():
    """Get Sales Orders that have linked Work Orders for Quick Entry dropdown."""
    try:
        work_orders = frappe.get_all(
            "Work Order",
            filters={
                "docstatus": ["!=", 2],
                "sales_order": ["is", "set"],
            },
            fields=["sales_order", "sales_order_item"],
            group_by="sales_order",
            order_by="creation desc",
            limit=50,
        )

        sales_orders = []
        seen = set()
        for wo in work_orders:
            so_name = wo.sales_order
            if so_name and so_name not in seen:
                seen.add(so_name)
                so = frappe.get_value(
                    "Sales Order",
                    so_name,
                    ["name", "customer_name", "transaction_date", "status"],
                    as_dict=True,
                )
                if so:
                    sales_orders.append(so)

        return {"success": True, "sales_orders": sales_orders}

    except Exception as e:
        frappe.log_error(f"Quick Entry - get_sales_orders error: {str(e)}")
        return {"success": False, "message": str(e)}


@frappe.whitelist()
def get_work_orders_for_sales_order(sales_order):
    """
    Get Work Orders linked to a Sales Order for Quick Entry cascading.

    Args:
        sales_order: Sales Order name

    Returns:
        dict with work_orders list including production_item, qty, status, project
    """
    try:
        if not sales_order:
            return {"success": False, "message": "No Sales Order provided"}

        so_project = frappe.db.get_value("Sales Order", sales_order, "project")

        filters = {
            "docstatus": ["!=", 2],
            "status": ["not in", ["Stopped", "Cancelled"]],
        }

        if so_project:
            filters["project"] = so_project
        else:
            filters["sales_order"] = sales_order

        work_orders = frappe.get_all(
            "Work Order",
            filters=filters,
            fields=[
                "name",
                "production_item",
                "item_name",
                "qty",
                "status",
                "sales_order",
                "project",
                "planned_start_date",
                "actual_start_date",
                "custom_plant_code",
                "bom_no",
            ],
            order_by="creation desc",
            limit=50,
        )

        return {
            "success": True,
            "work_orders": work_orders,
            "project": so_project,
            "sales_order": sales_order,
        }

    except Exception as e:
        frappe.log_error(f"Quick Entry - get_work_orders error: {str(e)}")
        return {"success": False, "message": str(e)}




    @frappe.whitelist()
    def make_sample_request(self):
        """Create a Sample Request AMB pre-filled from this batch."""
        doc = frappe.new_doc("Sample Request AMB")
        doc.request_type = "External Analysis"
        doc.request_date = frappe.utils.nowdate()

        # Optional: map customer if your Batch AMB has it
        if self.customer:
            doc.customer = self.customer
            doc.customer_name = frappe.db.get_value("Customer", self.customer, "customer_name")

        # Add one sample line for this batch
        item_row = doc.append("samples", {})
        item_row.item = self.item  # adapt to your fieldnames
        item_row.description = self.item_name or ""
        item_row.batch = self.name  # Batch name
        item_row.samples_count = 1
        item_row.qty_per_sample = 1
        item_row.uom = self.stock_uom  # adapt if different

        doc.flags.ignore_mandatory = True
        doc.insert(ignore_permissions=True)

        return doc.name

#

#

@frappe.whitelist()
def get_quick_entry_defaults(work_order_name):
    """
    Get all defaults needed for Quick Entry from a Work Order.

    This is the main method called when user selects a Work Order
    in the Quick Entry popup. It returns all fields needed to
    create a valid Batch AMB with proper golden number generation.
    """
    try:
        if not work_order_name:
            return {"success": False, "message": "No Work Order provided"}

        wo = frappe.get_doc("Work Order", work_order_name)

        plant_code = ""
        production_plant = ""
        if hasattr(wo, "custom_plant_code") and wo.custom_plant_code:
            plant_code = wo.custom_plant_code
        if hasattr(wo, "production_plant") and wo.production_plant:
            production_plant = wo.production_plant

        return {
            "success": True,
            "work_order": wo.name,
            "production_item": wo.production_item,
            "item_name": wo.item_name,
            "qty": wo.qty,
            "sales_order": wo.sales_order or "",
            "project": wo.project or "",
            "bom_no": wo.bom_no or "",
            "planned_start_date": str(wo.planned_start_date)
            if wo.planned_start_date
            else "",
            "actual_start_date": str(wo.actual_start_date)
            if wo.actual_start_date
            else "",
            "company": wo.company or "",
            "plant_code": plant_code,
            "production_plant": production_plant,
            "status": wo.status,
        }

    except Exception as e:
        frappe.log_error(f"Quick Entry - get_defaults error: {str(e)}")
        return {"success": False, "message": str(e)}


# ==================== SAMPLE REQUEST BUTTON ==================== 


@frappe.whitelist()
def create_sample_request(batch_name):
    """Create Sample Request from Batch - for the Sample Request button"""
    try:
        batch = frappe.get_doc("Batch AMB", batch_name)
        
        # Check if sample request already exists for this batch
        existing = frappe.db.get_value(
            "Sample Request AMB",
            {"batch_reference": batch_name},
            "name"
        )
        
        if existing:
            # Open existing sample request
            return {
                "success": True,
                "action": "open",
                "sample_request": existing,
                "message": f"Opening existing Sample Request: {existing}"
            }
        
        # Create new sample request
        sample_request = frappe.new_doc("Sample Request AMB")
        sample_request.batch_reference = batch_name
        sample_request.customer = getattr(batch, 'customer', None)
        sample_request.sales_order = getattr(batch, 'sales_order_related', None)
        sample_request.item = batch.item_to_manufacture or batch.current_item_code
        sample_request.batch_quantity = batch.planned_qty or batch.total_net_weight
        
        sample_request.insert()
        frappe.db.commit()
        
        return {
            "success": True,
            "action": "create",
            "sample_request": sample_request.name,
            "message": f"Created Sample Request: {sample_request.name}"
        }
        
    except Exception as e:
        frappe.log_error(f"Sample Request Creation Error: {str(e)}")
        return {"success": False, "message": str(e)}


@frappe.whitelist()
def get_sample_request(batch_name):
    """Get Sample Request for this batch if exists"""
    try:
        existing = frappe.db.get_value(
            "Sample Request AMB",
            {"batch_reference": batch_name},
            "name",
            order_by="creation desc"
        )
        
        if existing:
            return {
                "success": True,
                "sample_request": existing
            }
        
        return {
            "success": False,
            "message": "No sample request found"
        }
        
    except Exception as e:
        return {
            "success": False,
            "message": str(e)
        }


@frappe.whitelist()
def make_sample_request_from_source(source_doctype, source_name):
    """
    Create a sample request from any source doctype (Lead, Prospect, Opportunity, Quotation, Sales Order)
    Enhanced to fetch comprehensive data from source documents
    """
    try:
        # Get source document
        source_doc = frappe.get_doc(source_doctype, source_name)
        
        # Create new Sample Request AMB
        sample_request = frappe.new_doc("Sample Request AMB")
        
        # Set request_type based on source doctype
        request_type_map = {
            'Lead': 'Marketing',
            'Prospect': 'Prospect',
            'Opportunity': 'Marketing',
            'Quotation': 'Pre-sample Approved',
            'Sales Order': 'Pre-sample Approved',
            'Batch AMB': 'Representative Sample'
        }
        sample_request.request_type = request_type_map.get(source_doctype, 'Pre-sample Approved')
        sample_request.request_date = frappe.utils.nowdate()
        
        # Get item and other details from source document based on doctype
        customer_name = None
        customer = None
        contact_email = None
        contact_phone = None
        address = None
        
        if source_doctype == "Lead":
            # Customer name from Lead flat fields
            customer_name = source_doc.company_name or source_doc.lead_name

            # Party
            sample_request.party_type = 'Lead'
            sample_request.party = source_name

            # Tier 1: Lead's own flat fields
            contact_email = source_doc.email_id or None
            contact_phone = source_doc.mobile_no or getattr(source_doc, 'phone', None) or None

            if getattr(source_doc, 'city', None):
                sample_request.city = source_doc.city
            if getattr(source_doc, 'state', None):
                sample_request.state = source_doc.state
            if getattr(source_doc, 'country', None):
                sample_request.country = source_doc.country
            if getattr(source_doc, 'pincode', None):
                if hasattr(sample_request, 'pincode'):
                    sample_request.pincode = source_doc.pincode

            # Tier 2: linked Contact via Dynamic Link
            link_contacts = frappe.get_all(
                "Dynamic Link",
                filters={
                    "link_doctype": "Lead",
                    "link_name": source_name,
                    "parenttype": "Contact"
                },
                pluck="parent"
            )
            if link_contacts:
                try:
                    c = frappe.get_doc("Contact", link_contacts[0])
                    contact_email = contact_email or c.email_id
                    contact_phone = contact_phone or c.mobile_no or c.phone
                except Exception as e:
                    frappe.log_error(f"BUG-114A Contact fetch: {e}", "make_sample_request_from_source")

            # Tier 3: linked Address via Dynamic Link
            link_addresses = frappe.get_all(
                "Dynamic Link",
                filters={
                    "link_doctype": "Lead",
                    "link_name": source_name,
                    "parenttype": "Address"
                },
                pluck="parent"
            )
            if link_addresses:
                try:
                    a = frappe.get_doc("Address", link_addresses[0])
                    parts = [p for p in (a.address_line1, a.address_line2) if p]
                    if parts:
                        address = ", ".join(parts)
                    # Only fill city/state/country from Address if Lead didn't have them
                    if not getattr(source_doc, 'city', None) and a.city:
                        sample_request.city = a.city
                    if not getattr(source_doc, 'state', None) and a.state:
                        sample_request.state = a.state
                    if not getattr(source_doc, 'country', None) and a.country:
                        sample_request.country = a.country
                    if not getattr(source_doc, 'pincode', None) and a.pincode:
                        if hasattr(sample_request, 'pincode'):
                            sample_request.pincode = a.pincode
                except Exception as e:
                    frappe.log_error(f"BUG-114A Address fetch: {e}", "make_sample_request_from_source")

            # DEFAULT ITEM for Lead (no items table) - use item 0307
            default_item = frappe.get_doc('Item', '0307')
            sample_row = sample_request.append('samples', {})
            sample_row.item = '0307'
            sample_row.description = default_item.item_name
            sample_row.uom = 'Kg'
            sample_row.qty_per_sample = 0.020
            sample_row.samples_count = 8
            sample_row.total_qty = 0.160
            sample_row.container_size = '0.020'
            sample_row.container_type = 'BOL020'
            sample_row.lab_notes = '70% Aloe - 30% Gum\n3 samples of retention:\n  Sample 1 - Qty. 1 Distributor Retention\n  Sample 2 - Qty. 1 Customer Retention\n  Sample 3 - Qty. 1 Analysis'

        elif source_doctype == "Prospect":
            # Get customer name from Prospect
            customer_name = source_doc.company_name or source_doc.prospect_name
            # Set party type and party for Prospect
            sample_request.party_type = 'Prospect'
            sample_request.party = source_name
            # Get contact info from Prospect
            if hasattr(source_doc, 'email') and source_doc.email:
                contact_email = source_doc.email
            if hasattr(source_doc, 'phone') and source_doc.phone:
                contact_phone = source_doc.phone
            # Try to get address
            if hasattr(source_doc, 'address') and source_doc.address:
                address = source_doc.address
            
            # DEFAULT ITEM for Prospect (no items table) - use item 0307
            default_item = frappe.get_doc('Item', '0307')
            sample_row = sample_request.append('samples', {})
            sample_row.item = '0307'
            sample_row.description = default_item.item_name
            sample_row.uom = 'Kg'
            sample_row.qty_per_sample = 0.020
            sample_row.samples_count = 8
            sample_row.total_qty = 0.160
            sample_row.container_size = '0.020'
            sample_row.container_type = 'BOL020'
            sample_row.lab_notes = '70% Aloe - 30% Gum\n3 samples of retention:\n  Sample 1 - Qty. 1 Distributor Retention\n  Sample 2 - Qty. 1 Customer Retention\n  Sample 3 - Qty. 1 Analysis'
        
        elif source_doctype == "Opportunity":
            # Get customer name from Opportunity
            customer_name = source_doc.customer_name or source_doc.party_name
            # Set party based on opportunity_from (Lead or Customer)
            opportunity_from = getattr(source_doc, 'opportunity_from', 'Customer')
            if opportunity_from == 'Customer':
                customer = source_doc.party_name
                sample_request.party_type = 'Customer'
            else:
                # It's from a Lead
                customer = source_doc.party_name
                sample_request.party_type = 'Lead'
            sample_request.party = customer
            sample_request.opportunity = source_doc.name
            # Get contact info
            if hasattr(source_doc, 'contact_email') and source_doc.contact_email:
                contact_email = source_doc.contact_email
            if hasattr(source_doc, 'phone') and source_doc.phone:
                contact_phone = source_doc.phone
            # Get address
            if hasattr(source_doc, 'customer_address') and source_doc.customer_address:
                address = source_doc.customer_address
            
            # DEFAULT ITEM for Opportunity if no items - use item 0307
            if not (hasattr(source_doc, 'items') and source_doc.items):
                default_item = frappe.get_doc('Item', '0307')
                sample_row = sample_request.append('samples', {})
                sample_row.item = '0307'
                sample_row.description = default_item.item_name
                sample_row.uom = 'Kg'
                sample_row.qty_per_sample = 0.020
                sample_row.samples_count = 8
                sample_row.total_qty = 0.160
                sample_row.container_size = '0.020'
                sample_row.container_type = 'BOL020'
                sample_row.lab_notes = '70% Aloe - 30% Gum\n3 samples of retention:\n  Sample 1 - Qty. 1 Distributor Retention\n  Sample 2 - Qty. 1 Customer Retention\n  Sample 3 - Qty. 1 Analysis'
        
        elif source_doctype == "Quotation":
            # Get customer from Quotation
            customer_name = source_doc.party_name
            if source_doc.party_name:
                # Try to find if party_name is a customer
                customer = frappe.db.get_value("Customer", {"name": source_doc.party_name}, "name")
            sample_request.quotation = source_doc.name
            # Set party type and party
            if customer:
                sample_request.party_type = 'Customer'
                sample_request.party = customer
            # Get contact info from Quotation
            if hasattr(source_doc, 'contact_email') and source_doc.contact_email:
                contact_email = source_doc.contact_email
            if hasattr(source_doc, 'phone') and source_doc.phone:
                contact_phone = source_doc.phone
            # Get address
            if hasattr(source_doc, 'customer_address') and source_doc.customer_address:
                address = source_doc.customer_address
        
        elif source_doctype == "Sales Order":
            # Get customer from Sales Order
            customer_name = source_doc.customer_name
            customer = source_doc.customer
            sample_request.sales_order = source_doc.name
            # Set party type and party
            if customer:
                sample_request.party_type = 'Customer'
                sample_request.party = customer
            # Get contact info from Sales Order
            if hasattr(source_doc, 'contact_email') and source_doc.contact_email:
                contact_email = source_doc.contact_email
            if hasattr(source_doc, 'phone') and source_doc.phone:
                contact_phone = source_doc.phone
            # Get address
            if hasattr(source_doc, 'customer_address') and source_doc.customer_address:
                address = source_doc.customer_address
        
        # BUG-114B: Always assign email/phone/address with '' fallback
        sample_request.customer_name = customer_name or ''
        if customer:
            sample_request.customer = customer
        sample_request.email = contact_email or ''
        sample_request.phone = contact_phone or ''
        sample_request.address = address or ''
        
        # Add ALL sample rows from source document items
        if hasattr(source_doc, 'items') and source_doc.items:
            for item in source_doc.items:
                sample_row = sample_request.append("samples", {})
                sample_row.item = item.item_code
                sample_row.item_name = item.item_name
                sample_row.samples_count = 1
                sample_row.qty_per_sample = 1
                # Try to get description if available
                if hasattr(item, 'description') and item.description:
                    sample_row.description = item.description
        
        # Note: Do NOT create sample rows automatically for Leads/Prospects
        # User must manually add samples after creation since they need to select items
        # based on their analysis of the customer's needs
        
        # Fallback: If no samples were added, use default item 0307
        if not sample_request.samples:
            default_item = frappe.get_doc('Item', '0307')
            sample_row = sample_request.append('samples', {})
            sample_row.item = '0307'
            sample_row.description = default_item.item_name
            sample_row.uom = 'Kg'
            sample_row.qty_per_sample = 0.020
            sample_row.samples_count = 8
        
        sample_request.insert(ignore_permissions=True)
        frappe.db.commit()
        
        return sample_request.name
        
    except Exception as e:
        frappe.log_error(f"Error creating sample request from {source_doctype}: {str(e)}")
        frappe.throw(_("Failed to create sample request: ") + str(e))


# ============================================================
# STANDALONE HOOK FUNCTIONS (Required by hooks.py doc_events)
# These functions are called by doc_events regardless of the
# actual controller class resolution (fixes NestedSet issue)
# ============================================================

# ----------------------------------------------------------------------------------------------------------------
# TASKS-426 item E (decision 453): the rules of a new Sub-lot or Container at ITS INSERT, by any path
# ----------------------------------------------------------------------------------------------------------------
# What the hierarchy button's child takes from its parent (`create_child_batch`), as one list. A child made
# outside the button (the form's own Duplicate, a hand-filled form, an import, the API) takes the same fields,
# with the difference `_take_from_parent` describes.
CHILD_IDENTITY_FROM_PARENT = (
    "custom_golden_number",
    "custom_generated_batch_name",
    "custom_product_family",
    "custom_subfamily",
    "custom_consecutive",
)
CHILD_FIELDS_FROM_PARENT = (
    # Work Order and production
    "work_order_ref",
    "sales_order_related",
    "item_to_manufacture",
    "original_item_code",
    "current_item_code",
    "company",
    "planned_qty",
    "bom_formula",
    "tds_link",
    "sample_request_ref",
    "lote_amb_reference",
    "stock_entry_reference",
    # the lot number and its parts
    *CHILD_IDENTITY_FROM_PARENT,
    "custom_consecutive_number",
    "custom_sublot_consecutive",
    # plant and dates
    "production_plant_name",
    "production_plant",
    "custom_plant_code",
    "current_plant2",
    "target_plant",
    "wo_start_date",
    "expiry_date",
    # specification
    "tds_item_name",
    "item_code",
    "tds_info",
)
# the two item fields fall back on the parent's item to manufacture
_CHILD_ITEM_FALLBACK = ("original_item_code", "current_item_code")


def _field_default(fieldname):
    """The default a blank new lot form shows in `fieldname` (the site's meta, Property Setters included), or
    None. A value equal to it cannot be told from a field nobody touched."""
    try:
        field = frappe.get_meta("Batch AMB").get_field(fieldname)
    except Exception:
        return None
    default = getattr(field, "default", None) if field else None
    return default if isinstance(default, (str, int, float)) and default != "" else None


def _nothing_sent(fieldname, value):
    """True when a new record carries nothing of its own in `fieldname`: empty, zero, or the field's default."""
    if not value:
        return True
    default = _field_default(fieldname)
    if default is None:
        return False
    if str(value) == str(default):
        return True
    try:
        return float(value) == float(default)
    except (TypeError, ValueError):
        return False


def _take_from_parent(child, parent, keep_what_was_sent=True):
    """Fill a new child from its parent (`CHILD_FIELDS_FROM_PARENT`).

    The button (`keep_what_was_sent` False): every listed field is the parent's, as it always was.

    Any other path (TASKS-426 item E.3, the choices are in the reply):
      * the lot number and its parts (`CHILD_IDENTITY_FROM_PARENT`) are the PARENT'S, whatever arrived: a child
        carries the number of its Lot. The field is read-only on the form, so another value can only come from a
        copy or a file, and a stored number is never minted again. Kept as it arrived only on a record marked
        "Migrated" (`custom_batch_origin`) that ARRIVED with a number (TASKS-448 item C.2), whose legacy number is
        kept verbatim, and when the parent has none;
      * every other listed field is the parent's only where the record carries nothing of its own (empty, zero,
        or the field's default, which a blank form shows untouched): the items, the plant and the rest that
        a person chose on the form, or a file names, are kept. The Work Order is kept too, and since TASKS-427
        item A.6 it can only be the Lot's: `carry_lots_work_order` ran before this and refused another."""
    # TASKS-448 item C.2: a "Migrated" child keeps the number it ARRIVED with; one that arrived with none (the form's
    # Duplicate leaves the number empty, "no copy") takes its parent's, as any other child. Judged once, before the
    # loop sets the number
    migrated = str(child.get("custom_batch_origin") or "") == "Migrated"
    keeps_its_identity = not parent.get("custom_golden_number") or (
        migrated and bool(str(child.get("custom_golden_number") or "").strip())
    )
    for fieldname in CHILD_FIELDS_FROM_PARENT:
        value = parent.get(fieldname)
        if fieldname in _CHILD_ITEM_FALLBACK:
            value = value or parent.get("item_to_manufacture")
        if keep_what_was_sent:
            if fieldname in CHILD_IDENTITY_FROM_PARENT:
                if keeps_its_identity:
                    continue
            elif not _nothing_sent(fieldname, child.get(fieldname)):
                continue
        child.set(fieldname, value)


def _sibling_holds_title(doc):
    """True when a record under the same parent already holds this new record's title."""
    title, parent = doc.get("title"), doc.get("parent_batch_amb")
    if not title or not parent:
        return False
    return bool(frappe.db.get_value("Batch AMB", {"parent_batch_amb": parent, "title": title}, "name"))


# ----------------------------------------------------------------------------------------------------------------
# TASKS-427 item A.4 (decision 461): a copy of a Sub-lot or Container is a SIBLING
# ----------------------------------------------------------------------------------------------------------------
_LOT_ABOVE_FIELDS = [
    "name",
    "custom_batch_level",
    "parent_batch_amb",
    "work_order_ref",
    "work_order",
    *CHILD_IDENTITY_FROM_PARENT,
]
#: set at the insert on a new record whose `batch_id` was a sibling's and equal to that sibling's title: the
#: record's own `batch_id` is then its own title, once that is composed (`_own_batch_id`). Flags are not data.
BATCH_ID_FLAG = "batch_id_follows_title"


def lot_above(name):
    """-> the Lot (the level 1 record, `_LOT_ABOVE_FIELDS`) at the top of the chain of parents that STARTS AT lot
    record `name` (itself, when it is a Lot), or None: no such record, a chain that ends without a Lot, or one
    that turns in a circle. A plain read."""
    seen = set()
    while name and isinstance(name, str) and name not in seen:
        seen.add(name)
        row = frappe.db.get_value("Batch AMB", name, _LOT_ABOVE_FIELDS, as_dict=True)
        if not row:
            return None
        if _level_number(_level_of(row)) <= 1:
            return row
        name = row.get("parent_batch_amb")
    return None


# ----------------------------------------------------------------------------------------------------------------
# TASKS-427 item A.6 (decision 464): a Sub-lot or a Container always carries its Lot's Work Order
# ----------------------------------------------------------------------------------------------------------------
#: the two fields of a lot record that name a Work Order: the form's mandatory one, and the older one
WORK_ORDER_FIELDS = ("work_order_ref", "work_order")
#: a change of one of these on a stored record asks the rule again
_WORK_ORDER_RULE_FIELDS = (*WORK_ORDER_FIELDS, "parent_batch_amb", "custom_batch_level")


def work_order_of(row):
    """The Work Order a lot record is made on: `work_order_ref`, else the older `work_order` (the two fields
    `lot_of_work_order` reads), or None."""
    row = row or {}
    return row.get("work_order_ref") or row.get("work_order") or None


#: TASKS-448 site run, defect 2: the key in `doc.flags` by which the server's OWN paths that make a Sub-lot or a
#: Container mark it with the Work Order THEY filled into `work_order_ref` from a PLAIN read of its Lot: the
#: hierarchy button (`create_child_batch`) and "Duplicate Batch" of a Sub-lot or a Container (`duplicate_child`, so
#: also `duplicate_batch` of one). At the insert (`carry_lots_work_order(..., lock_the_lot=True)`), where the field
#: still holds that value, it is replaced by the Lot's Work Order read UNDER LOCK, before it is judged: a re-point of
#: the Lot that the insert waited for is followed, not refused as "Not its Lot's Work Order" (the TASKS-448 site run
#: refused the button's Sub-lot so). Taken off the document there. Server-only, as `MIGRATED_LOT_FLAG`: `flags` is
#: one of Frappe's RESERVED_KEYWORDS, never set from a request, so a REST, form or import child is judged on the Work
#: Order it names, as before.
LOT_WORK_ORDER_FILLED_FLAG = "amb_w_spc_lot_work_order_filled_by_the_server"


def carry_lots_work_order(doc, fill_only=False, lock_the_lot=False):
    """THE rule (decision 464), for lot record `doc` of level 2 or more: its Work Order is its LOT's, the level 1
    record at the top of its chain of parents (`lot_above`). -> the Lot's Work Order, or None when nothing was
    judged.

      * Its Work Order (`work_order_ref`) is empty: it takes its Lot's. This is what `born` did for a child of
        the hierarchy button, now for every path and against the Lot, not the record directly above.
      * It names another Work Order than its Lot's, in `work_order_ref` or in the older `work_order`: REFUSED,
        naming both. More quantity than the Work Order allows is ERPNext's overproduction allowance on the same
        Work Order and Lot; above it, a new Work Order and a new Lot (decision 464). Nothing of that is code here.
      * Its Lot names NO Work Order (a migrated Lot may have none), or no Lot is found above it (no parent, a
        broken chain): nothing is judged and nothing is filled. Whether a child of such a Lot may name a Work
        Order is not ruled; on the shipped DocType the field is mandatory, so refusing it would leave such a
        record unsavable.

    A Lot (level 1 or empty) is never judged here: it is the record that names the Work Order.

    `fill_only` (review of TASKS-427, finding 6): nothing is judged and nothing is refused; an empty
    `work_order_ref` takes its Lot's, and that is all. For a save of a stored record that changes neither its
    Work Order, its parent nor its level (`batch_amb_lot_work_order`): the older `work_order` field is left as
    stored, also where it names another Work Order than the Lot's.

    `lock_the_lot` (TASKS-448 item C.4, decision 583; the INSERT of a Sub-lot or a Container,
    `batch_amb_before_insert`): the Lot found above is read again UNDER LOCK (`SELECT ... FOR UPDATE` on its row)
    and its Work Order taken from that read. A save that re-points the Lot (B.5) holds that row from its start
    (Frappe's own lock) to its commit and carries the new Work Order down to the records under the Lot
    (`batch_amb_carry_work_order_down`): an insert under that Lot waits for it and then reads the new Work Order,
    instead of reading the old one from its snapshot and being written after the carry with it. A refusal of the
    database there (1213; 1020, snapshot isolation on: the Lot's row was changed and committed after this
    request's first read) is the insert's sentence (TASKS-448 item C.3). The insert takes the naming series' row
    BEFORE this lock (`batch_amb_before_insert`), as every lot insert takes it first. Not at a save of a Sub-lot
    or a Container: that save holds its own row (Frappe's) and would wait for the Lot's row, while a re-point of
    that Lot holds the Lot's row and waits for the Sub-lot's: a cycle.

    With `lock_the_lot`, a record the server's own path filled (`LOT_WORK_ORDER_FILLED_FLAG`, TASKS-448 site run,
    defect 2) whose `work_order_ref` is still the value filled there takes the Work Order read under lock instead,
    before it is judged. Any other record is judged on the Work Order it names: one a REST, form or import request
    sends that is not its Lot's (read under lock) is refused, as before."""
    flags = getattr(doc, "flags", None)
    filled = flags.pop(LOT_WORK_ORDER_FILLED_FLAG, None) if lock_the_lot and flags is not None else None
    if _level_number(_level_of(doc)) < 2:
        return None
    lot = lot_above(doc.get("parent_batch_amb"))
    if lock_the_lot and lot:
        said_before = _messages_now()
        try:
            lot = (
                frappe.db.get_value("Batch AMB", lot.get("name"), _LOT_ABOVE_FIELDS, as_dict=True, for_update=True)
                or lot
            )
        except _conflict_errors() as refused:
            _refuse_insert_refused_by_the_database(said_before, refused)
    wanted = work_order_of(lot)
    if not wanted:
        return None
    if filled and doc.get("work_order_ref") == filled:
        doc.set("work_order_ref", wanted)  # the server filled it from its plain read; the Lot's under lock now
    for fieldname in () if fill_only else WORK_ORDER_FIELDS:
        named = doc.get(fieldname)
        if named and named != wanted:
            frappe.throw(
                _(
                    "{0} cannot be on Work Order {1}: its Lot, {2}, is made on Work Order {3}, and a Sub-lot or a Container always carries its Lot's Work Order. Set the Work Order to {3}, or leave it empty and it is filled. Nothing has been written."
                ).format(doc.get("name") or _("This new record"), named, lot.get("name"), wanted),
                title=_("Not its Lot's Work Order"),
            )
    if not doc.get("work_order_ref"):
        doc.set("work_order_ref", wanted)
    return wanted


def _work_order_rule_is_due(doc):
    """True for an insert, and for a save that changes the Work Order, the parent or the level of a stored
    record (as the golden number fence asks only at the insert and at a change, decision 452). A stored record
    that already names another Work Order than its Lot's is NOT refused at a save that leaves these fields
    alone: no approval, hold, weighing or label of an existing record stops for it. Such records are found by
    the count query of the reply and corrected by hand; from then on the rule holds them."""
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if not before:
        return True
    return any((doc.get(f) or None) != (before.get(f) or None) for f in _WORK_ORDER_RULE_FIELDS)


def _refuse_a_lot_leaving_level_1(doc):
    """TASKS-453 item F.1 (decision 600, finding A1): A Lot stays a Lot. A save of a stored record whose STORED level
    is 1 (or empty: an empty level is level 1 everywhere in this module, `_level_of`, and a row is stored with no
    level when its insert skipped Frappe's defaults, a Data Import's `in_import` for one; the DocType's default "1"
    and the form's `set_blank_record_level` fill it on every other new record) and whose SENT level is not 1 is
    refused. A sent empty level is level 1, as stored, and is not refused.

    Why (VM3's case, REPLY-TASKS-452): the save rules judged the level SENT. A save that turned a stored Lot into a
    level 2 record skipped D.1 (`_refuse_orphaning_re_point`), "one Work Order, one Lot" (`_refuse_second_lot_at_save`)
    and the carry (`batch_amb_carry_work_order_down`), and the minter's fence (`set_batch_naming` returns for a level
    other than 1). The Work Order it left then had no level 1 record, so the look of "one Work Order, one Lot" and the
    golden number's fence (both read only level 1 records) found nothing, and its number could be minted again.
    The desk form already refuses a change of level of a stored record in the browser (`batch_amb.js`,
    `custom_batch_level`), which the REST API, `frappe.client.set_value` and a hand-made form request do not run.

    Asked FIRST in `batch_amb_lot_work_order` (`before_validate`, which Frappe runs also under `ignore_validate` and
    before the controller's `validate`, so before the minter and its fence), before D.1, the save rule and the
    carry, by every path that saves a stored record. It reads only the stored row (`get_doc_before_save`, which
    Frappe has read under lock before any hook) and the record as sent: no read and no lock of its own, so the lock
    order of B.2/B.5 is unchanged. A refusal writes nothing: Frappe writes the row (`db_update`) only after
    `run_before_save_methods`.

    Exempt: a record marked by migration code (`MIGRATED_LOT_FLAG`, decision 567; server-only, never from a request).
    Not covered, as for every rule of a save: a direct column write (`db_set`, `frappe.db.set_value`), which runs no
    document event."""
    if _is_new_record(doc) or _is_marked_migrated(doc):
        return
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if before is None or _level_of(before) != "1":
        return
    # the SENT level as sent (`_level_as_sent`), not `_level_of`: a JSON 0, false or 0.0 is a change, not level 1
    sent = _level_as_sent(doc.get("custom_batch_level"))
    if sent == "1":
        return
    frappe.throw(
        _(
            "A Lot stays a Lot. {0} is a Lot (level 1), and this save would make it level {1}. Nothing has been "
            "saved. For a Sub-lot or a Container, open the Lot it belongs under and use Create > Lot / Sub-lot / "
            "Container: that makes a new record, and {0} stays a Lot with its Work Order and its lot number."
        ).format(escape_html(doc.get("name") or ""), escape_html(sent)),
        title=_("A Lot stays a Lot"),
    )


def batch_amb_lot_work_order(doc, method=None):
    """doc_events hook on Batch AMB, `before_validate` (TASKS-427 item A.6): the rule of `carry_lots_work_order`
    at EVERY save of a stored record that changes its Work Order, its parent or its level, by any path (the form,
    `frappe.client.set_value`, an import that updates, the API, another app's `doc.save()`), and the fill of an
    empty Work Order at any save. A save that changes none of the three is NEVER refused (review of TASKS-427,
    finding 6): there the rule only fills an empty `work_order_ref` (`fill_only`), so a stored record with an
    empty `work_order_ref` and an older `work_order` that differs from its Lot's passes an approval's, a hold's
    or a withdrawal's own save; it ends with the Lot's Work Order in `work_order_ref` and its older field as it
    was. `before_validate` because Frappe runs it before the mandatory check (an empty
    Work Order is filled first) and does not skip it under `ignore_validate`. A hook, like the guard: it runs
    whichever class Frappe loads. An insert is judged earlier, in `batch_amb_before_insert`, before a name is
    taken from the series. Not covered, as for the guard: a direct column write runs no document event.

    A Lot (level 1 or empty) at the save of a stored record: "one Work Order, one Lot" when the save points it to a
    Work Order (`_refuse_second_lot_at_save`, TASKS-446 item B.5).

    TASKS-453 item F.1 (decision 600): FIRST, a stored Lot sent with another level is refused
    (`_refuse_a_lot_leaving_level_1`), so every branch below sees a stored Lot at level 1.

    TASKS-461 item K.2 (decision 614): before all of it, at every insert and every save, the Work Order of the mint
    is what the server holds, never what the request sent (`_minted_from_work_order_as_stored`); it refuses nothing."""
    _minted_from_work_order_as_stored(doc)
    if _is_new_record(doc):
        return
    _refuse_a_lot_leaving_level_1(doc)
    if _level_number(_level_of(doc)) < 2:
        _refuse_second_lot_at_save(doc)
        return
    if _work_order_rule_is_due(doc):
        carry_lots_work_order(doc)
    elif not doc.get("work_order_ref"):
        carry_lots_work_order(doc, fill_only=True)


def _records_under(lot_name):
    """-> [(name, work_order), ...] of every record under Lot `lot_name` (its Sub-lots, their Containers, and so on
    down), read level by level with a LOCKING read by the parent's index (`parent_batch_amb = %s ... FOR UPDATE`),
    each parent's children in the order of their names. A chain that turns back on itself is read once."""
    found, seen, parents = [], {lot_name}, [lot_name]
    while parents:
        below = []
        for parent in parents:
            rows = frappe.db.sql(
                """SELECT name, work_order FROM `tabBatch AMB`
                   WHERE parent_batch_amb = %s
                   ORDER BY name
                   FOR UPDATE""",
                (parent,),
            )
            for name, older in rows or ():
                if name not in seen:
                    seen.add(name)
                    found.append((name, older))
                    below.append(name)
        parents = below
    return found


def batch_amb_carry_work_order_down(doc, method=None):
    """doc_events hook on Batch AMB, `on_update` (TASKS-448 item C.4, decision 583): a save that RE-POINTS a Lot to a
    Work Order (the save judged by "one Work Order, one Lot" at `before_validate`, `_refuse_second_lot_at_save`,
    TASKS-446 item B.5) writes that Work Order to every record under the Lot, in the same transaction: the rule of
    `carry_lots_work_order` (a Sub-lot or a Container carries its Lot's Work Order), carried DOWN once the Lot's
    row is written. Until TASKS-448 a re-pointed Lot left its Sub-lots on the old Work Order (TASKS-446 delta site
    run, fact 3).

    What each record under the Lot gets (`_records_under`): `work_order_ref` the Lot's new Work Order; the older
    `work_order` too where it named the Lot's OLD one (either field of the Lot's stored row), and left as it is
    otherwise (as the rule's fill leaves it). A direct column write (`frappe.db.set_value`, `modified` moves), like
    the parent's group flag: no document event runs on those records, so no Container message, no projection and
    no Version row on them (the Lot's own save records the change).

    When it does nothing:
      * a new record (its insert; a new Lot has nothing under it), a record of level 2 or more;
      * a save that leaves the Lot's Work Order as it was (`work_order_of`: `work_order_ref`, else the older field);
      * a save that EMPTIES the Lot's Work Order: the records under it keep theirs. The rule judges nothing under
        a Lot that names no Work Order, and the field is mandatory on the form for a Native record: emptied, they
        could not be saved on the form any more. They follow the Lot again when it names a Work Order.

    Lock order of the re-point (all in its transaction): the Lot's own row (Frappe's, before any hook), the Work
    Order row(s) and the look (B.5), the Lot's row written, then the records under it, level by level. An insert of
    a Sub-lot or Container takes the naming series' row, then this Lot's row (`carry_lots_work_order(...,
    lock_the_lot=True)`), so it waits for the re-point holding nothing the re-point needs, and then reads the new
    Work Order. A refusal of the database here: the save's sentence ("save again"), no retry in a hook."""
    if _is_new_record(doc) or _level_number(_level_of(doc)) >= 2:
        return
    before = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
    if before is None:
        return
    new, old = work_order_of(doc), work_order_of(before)
    if not new or new == old:
        return
    olds = {value for value in (before.get("work_order_ref"), before.get("work_order")) if value}
    said_before = _messages_now()
    try:
        for name, older in _records_under(doc.get("name")):
            values = {"work_order_ref": new}
            if older and older in olds:
                values["work_order"] = new
            frappe.db.set_value("Batch AMB", name, values)
    except _conflict_errors() as refused:
        _refuse_save_refused_by_the_database(said_before, refused)


def duplicate_child(source_name):
    """"Duplicate Batch" of a Sub-lot or a Container (TASKS-427 item A.4, decision 461; review of TASKS-426,
    finding 6): the copy is a SIBLING of its source, born through the rules of a new record
    (`lot_quality.insert_copy` -> `born`). -> the new record's name.

    What the copy is:
      * under the SAME parent, judged as for any new child (`_refuse_wrong_parent`: it exists, the user may read
        it, it is exactly one level above); the user must also be able to read the source;
      * the golden number and its parts are its LOT's (the level 1 record above it), and so is the Work Order;
        where the Lot has none, the parent's. Until this task the copy was born with neither, and since a
        stored number is never minted again (decision 450) it never got one;
      * its title is empty here, so the insert composes the NEXT sibling title (`compose_title`), never the
        source's or another sibling's;
      * its `batch_id` is decided from the SOURCE, which is known here, not from a lookup among the siblings
        (review of TASKS-427, finding 8): where the source's `batch_id` is the source's own title, the copy's
        becomes the copy's own title once that is composed (`BATCH_ID_FLAG`, `_own_batch_id`); otherwise (the
        source has none, or one that is not its title: a hand-typed one, or an older copy that kept ITS source's)
        the copy's is empty. Never the source's;
      * ALWAYS Pending, with no status source, certificate status or deciding certificate, whatever its parent
        carries (decision 461; review of TASKS-427, finding 1: a copied Container does not inherit as one made
        by the hierarchy button does); no certificate, no certificate
        link; no barrels, no output products, no test results; ONE history row, which says "copied from
        <source>" (`lot_quality.reset_for_copy`, `born`);
      * no Sample Request link and no Stock Entry link: those name what was done with the SOURCE;
      * every other field is the source's (it is a copy), or the parent's where the source has none
        (`_take_from_parent`), as for a child made by any path but the hierarchy button.

    A refusal is the server's own message, with no Error Log row, and nothing is written. TASKS-438 item E.3
    (decision 526): refused by the database (`_conflict_errors`) anywhere in the attempt, the insert included, the
    WHOLE attempt (`_copy_child_once`) is made once more, when it is safe to end the transaction here (read before
    the attempt); refused again, the sentence that asks to press again (`_refuse_copy_refused_twice`). Not safe:
    the database's error is handed on as it is, as before. Every other error is handed on as it is."""
    may_try_again = _may_make_it_once_more()
    said_before = _messages_now()
    try:
        return _once_more_after_a_conflict(
            lambda again: _copy_child_once(source_name), may_try_again, said_before
        )
    except Exception as error:
        # TASKS-448 item C.3: the database's 1213/1020, or a hook's conversion of it (`_ends_an_attempt`)
        if not _ends_an_attempt(error) or not may_try_again:
            raise
    _refuse_copy_refused_twice(source_name)


def _copy_child_once(source_name):
    """ONE attempt of `duplicate_child` (TASKS-438 item E.3): the copy of Sub-lot or Container `source_name` is
    built from what is read now and inserted. -> its name."""
    frappe.has_permission("Batch AMB", "read", source_name, throw=True)
    source = frappe.get_doc("Batch AMB", source_name)
    parent_name = source.get("parent_batch_amb")
    _refuse_wrong_parent(_level_of(source), parent_name)
    parent = frappe.get_doc("Batch AMB", parent_name)
    lot = lot_above(parent_name) or {}
    copy = frappe.copy_doc(source)
    # TASKS-450 item D.3 (decision 593, point 6): the legacy lot link (Lote AMB) is the PARENT's, as on the form's
    # own Duplicate, where it is "no copy" (TASKS-448 second read, finding 4) and the insert fills it from the parent
    # (`_take_from_parent`). `frappe.copy_doc` copies "no copy" fields too: emptied here, it is filled the same way
    copy.set("lote_amb_reference", None)
    _take_from_parent(copy, parent)
    if lot.get("custom_golden_number"):
        for fieldname in CHILD_IDENTITY_FROM_PARENT:
            copy.set(fieldname, lot.get(fieldname))
    copy.set("work_order_ref", work_order_of(lot) or parent.get("work_order_ref"))
    # TASKS-448 site run, defect 2: read above WITHOUT a lock; the insert takes the Lot's under lock in its place
    copy.flags[LOT_WORK_ORDER_FILLED_FLAG] = copy.get("work_order_ref")
    # TASKS-397 review, finding 5: the older Work Order field stays empty, or validate's planned-quantity sync
    # reads it and adds a second history row to a copy that is to have one (decision 346)
    copy.set("work_order", None)
    copy.set("stock_entry_reference", None)
    copy.set("sample_request_ref", None)
    follows_title = bool(source.get("batch_id")) and source.get("batch_id") == source.get("title")
    copy.set("batch_id", None)
    if follows_title:
        copy.flags[BATCH_ID_FLAG] = True
    try:
        lot_quality.insert_copy(copy, source.get("name"))
    finally:
        copy.flags.pop(LOT_WORK_ORDER_FILLED_FLAG, None)  # used at the insert (`carry_lots_work_order`)
    return copy.name


def _drop_siblings_batch_id(doc):
    """A new record under a parent whose `batch_id` a record under the SAME parent already holds arrives with
    none (TASKS-427 item A.4): the form's own Duplicate does that (the field is not "no copy"), and the copies of
    the rehearsal kept their source's. ("Duplicate Batch" decides the copy's from its source and arrives here
    with none: `duplicate_child`.) Where ANY sibling that holds the arriving value has it as its own title, this
    record's becomes its own title at the same insert (`_own_batch_id`); otherwise it stays empty: no code of
    this app writes the field, so no other rule for it can be read here.

    Review of TASKS-427, finding 8: EVERY holder is read, not one. A single-row read answers in the DocType's
    sort order (newest modified first), so where two siblings already share the value (a copy of the rehearsal
    and its source) the answer depended on which of them was saved last.
    -> True when it was emptied."""
    batch_id, parent = doc.get("batch_id"), doc.get("parent_batch_amb")
    if not batch_id or not parent:
        return False
    titles = frappe.get_all(
        "Batch AMB", filters={"parent_batch_amb": parent, "batch_id": batch_id}, pluck="title"
    )
    if not titles:
        return False
    doc.set("batch_id", None)
    if batch_id in titles:
        doc.flags[BATCH_ID_FLAG] = True
    return True


def _own_batch_id(doc):
    """`before_save`, after the title was composed: the `batch_id` of a new record that arrived with a sibling's
    (`_drop_siblings_batch_id`) is the record's own title. -> True when it was written."""
    flags = getattr(doc, "flags", None)
    if not flags or not flags.pop(BATCH_ID_FLAG, None):
        return False
    title = doc.get("title")
    if not title:
        return False
    doc.set("batch_id", title)
    return True


#: what `generate_batch_code` answers the form script: "BATCH-…" (level 1, and its error text), "<code>-SUB" (level 2),
#: "<code>-CONT" (level 3)
_PROVISIONAL_CODE_RE = re.compile(r"^BATCH-.+$|^.+-(?:SUB|CONT)$", re.ASCII | re.DOTALL)


def _drop_provisional_title(doc):
    """Review of TASKS-426, finding 1. THE RULE, in one sentence: a new record whose title is, character for
    character, the provisional code that arrived with it in `custom_generated_batch_name`, in a shape
    `generate_batch_code` makes, arrives with NO title.

    Why: until this review the form script wrote that code ("BATCH-" and six random characters at level 1, the
    parent's code with "-SUB" or "-CONT" below it) into both fields of a blank new form. Before decision 450 the
    first save overwrote the title; since "the title only when it is empty" it would be kept for good. The form
    script no longer writes the title, but a browser tab that still runs the older script does until it is
    reloaded. The two fields equal AND in that shape is what only that script sends: a title a person typed is
    not also in the code field, and the form's own Duplicate carries a title that differs from its code. Emptied
    here, the title is composed at this same insert (`compose_title`). The code field is left as it arrived: it
    is replaced by the minter (level 1) or by the parent's (below it), as before.
    -> True when the title was emptied."""
    title = str(doc.get("title") or "")
    if not title or title != str(doc.get("custom_generated_batch_name") or ""):
        return False
    if not _PROVISIONAL_CODE_RE.match(title):
        return False
    doc.set("title", None)
    return True


def _refuse_a_falsy_level_at_insert(doc):
    """Second read of TASKS-453, finding 1, at an insert: a level sent as 0, false or 0.0 is no level
    (`_level_as_sent`), not a Lot. `_level_of` would judge it as a Lot, and Frappe would store it as sent, so no SQL
    look of a Lot (`IS NULL OR IN ('', '1')`) would count it afterwards. Reads the level only; None and "" keep
    Frappe's default."""
    if not doc.get("custom_batch_level") and _level_as_sent(doc.get("custom_batch_level")) != "1":
        frappe.throw(_("Choose Lot, Sub-lot or Container."))


def batch_amb_before_insert(doc, method=None):
    """doc_events hook on Batch AMB, `before_insert` (TASKS-426 item E, decision 453): THE place of the rules of
    a new record under a parent (level 2 Sub-lot, level 3 Container; a record of level 4 is judged the same way).
    Frappe runs it for every insert, whatever made the record: the hierarchy button, "Duplicate Batch", the
    form's own Duplicate, a hand-filled form, a Data Import, the REST API, another app's `doc.insert()`. It runs
    after the framework's link check and its "create" permission check, and BEFORE a name is taken from the
    series, so a refusal here consumes no name. A hook and not a class method, like the guard: it runs whichever
    class Frappe loads for this DocType.

      1. The parent is judged (`_refuse_wrong_parent`): it exists, the user may read it (not asked of an insert
         made with `ignore_permissions`), and it is exactly one level above.
         Then its Work Order is judged (TASKS-427 item A.6, `carry_lots_work_order`): empty, it is its Lot's;
         another than its Lot's is refused.
      2. A record that did not come through `lot_quality.insert_child` (the button and "Duplicate Batch" do):
         it takes from its parent what the button's child takes (`_take_from_parent`), `batch_status` "Draft"
         when it has none, and the rules of `lot_quality.born`: Pending, or what a container inherits; no
         certificate link; the history row as `insert_child` writes it, and no other (history rows that
         arrive with the record are dropped: site run of TASKS-426). A status that arrived with the record
         is discarded, not refused.
      3. A title that a record under the same parent already holds (the form's Duplicate copies its source's)
         is emptied, so that the controller composes the record's own. The same for a `batch_id` a record
         under the same parent holds (TASKS-427 item A.4, `_drop_siblings_batch_id`).
    The parent's group flag is set after the insert (`batch_amb_after_insert`).

    A Lot (level 1 or empty): one that names a Work Order is refused when that Work Order already has a Lot
    (`_refuse_second_lot_at_insert`, TASKS-444 item A3, decision 559), with the creator's locks, in its order.
    Its other rules are the minter's and the guard's. One that names a parent is refused at its save, in the
    naming step (`_refuse_lot_with_parent`, TASKS-427, decision 460).
    Not covered, as for the guard: a direct column write runs no document event.

    Before all of it, at every level: the provisional code an older form script sent as a title is not a title
    (`_drop_provisional_title`, review of TASKS-426, finding 1)."""
    _drop_provisional_title(doc)
    _refuse_a_falsy_level_at_insert(doc)
    level = _level_of(doc)
    if _level_number(level) < 2:
        # TASKS-500 item A2 (switch `amb_lot_stock_batch`, off by default): a Laboratory order gets no Lot; its
        # output keeps the powder's lot. Before any lock is taken; nothing is read with the switch off
        from amb_w_spc.sfc_manufacturing import lot_stock_batch

        lot_stock_batch.refuse_lot_of_laboratory_order(doc)
        _refuse_second_lot_at_insert(doc)
        return
    parent = doc.get("parent_batch_amb")
    _refuse_wrong_parent(level, parent, check_read=not doc.flags.get("ignore_permissions"))
    # TASKS-448 item C.3 (decision 584): the naming series' row, so that a refusal of the database there is the
    # insert's sentence and not a raw error at Frappe's naming (`_lock_the_series_row_at_the_insert`). FIRST of the
    # insert's locks (TASKS-448 item C.4): before the Lot's row below, as every lot insert takes the series row
    # first; the creator and a Lot's insert hold it while their look under lock reaches this Lot's row
    _lock_the_series_row_at_the_insert(doc)
    # TASKS-427 item A.6 (decision 464): its Lot's Work Order, or refused; before anything is taken from the
    # parent, so that an empty Work Order is the LOT's also under a Sub-lot that names another. TASKS-448 item
    # C.4 (decision 583): read from the Lot's row UNDER LOCK, so that a re-point of the Lot is waited for
    carry_lots_work_order(doc, lock_the_lot=True)
    if not lot_quality.born_before(doc):
        _take_from_parent(doc, frappe.get_doc("Batch AMB", parent))
        if not doc.get("batch_status"):
            doc.set("batch_status", "Draft")
        lot_quality.born_at_insert(doc)
    if _sibling_holds_title(doc):
        doc.set("title", None)
    # TASKS-427 item A.4: nor a `batch_id` that a record under the same parent already holds
    _drop_siblings_batch_id(doc)


def batch_amb_after_insert(doc, method=None):
    """doc_events hook on Batch AMB, `after_insert` (TASKS-426 item E): the parent of a new record becomes a
    group (bug 119J: the tree shows the children of a group only). Written once the child's row exists, by any
    path, so a refused insert leaves the parent as it was. A direct column write on the parent, as before (its
    `modified` moves; no document event on it). A refusal of the database at that read or write is the insert's
    sentence (TASKS-448 item C.3), not a raw error."""
    parent = doc.get("parent_batch_amb")
    if _level_number(_level_of(doc)) < 2 or not parent:
        return
    said_before = _messages_now()
    try:
        if not _level_number(frappe.db.get_value("Batch AMB", parent, "is_group")):
            frappe.db.set_value("Batch AMB", parent, "is_group", 1)
    except _conflict_errors() as refused:
        # TASKS-448 item C.3 (decision 584): the UPDATE of the parent's row refused by the database (1213: a save
        # of the parent waiting the other way; 1020, snapshot isolation on: the parent's row was changed and
        # committed by another request after this request's first read). The insert's sentence, no retry here.
        _refuse_insert_refused_by_the_database(said_before, refused)


def batch_amb_quality_status_guard(doc, method=None):
    """doc_events hook on Batch AMB, `before_validate` and `on_update` (TASKS-384 B3; replaces the role guard of
    TASKS-342): the quality status of a lot record, and the four fields that say where it came from, are written
    by the lot's certificate through `lot_quality.set_lot_quality_status` only. Any other change is refused for
    every role. A hook and not a class method on purpose: this DocType may be loaded as a plain NestedSet (see
    the note on `override_doctype_class` in hooks.py), in which case `BatchAMB.validate` never runs, while the
    doc_events hooks always do. What it covers and what it does not: `lot_quality.refuse_hand_change`."""
    lot_quality.refuse_hand_change(doc, method)


def batch_amb_before_rename(doc, method=None, old=None, new=None, merge=False):
    """doc_events hook on Batch AMB, `before_rename` (TASKS-388, decision 329): a merge that would move records
    out from under a hand hold, or under one, is refused for every role. A hook, like the guard, so that it runs
    whichever class Frappe loads; the class's own `NestedSet.before_rename` runs first. What it covers:
    `lot_quality.refuse_merge_under_hold`."""
    lot_quality.refuse_merge_under_hold(doc, method, old, new, merge)


def batch_amb_validate(doc, method=None):
    """Hook for validate event - ensures Golden Number is generated."""
    _set_batch_naming_on_doc(doc)


def batch_amb_before_save(doc, method=None):
    """Hook for before_save event - ensures Golden Number is generated, and (review of TASKS-426, finding 4) the
    title composed where it is empty, for a record that Frappe loaded WITHOUT the controller class: on such a
    record `BatchAMB.before_save` never runs, and until this review nothing composed the title of a Sub-lot or
    Container there, nor of a Lot that keeps the number it carries. With the class, `BatchAMB.before_save` has
    just done both, and nothing is read a second time here."""
    _set_batch_naming_on_doc(doc)
    if not isinstance(doc, BatchAMB):
        compose_title(doc)
    # TASKS-427 item A.4: a copy that arrived with its source's `batch_id` takes its own, now that it has a title
    _own_batch_id(doc)


def _set_batch_naming_on_doc(doc):
    """
    Core standalone function that works both as a hook and with NestedSet.
    It prefers the rich class method when possible, otherwise runs robust fallback logic.
    """
    # TASKS-427 item A.3 (decision 460): judged on the record AS SENT, outside the `try` below. For a record
    # loaded without the class, the class method further down runs on a copy loaded from the database, which
    # carries the stored parent and not the one this save sends.
    _refuse_lot_with_parent(doc)
    try:
        # If we have a full BatchAMB instance, use its rich method
        if isinstance(doc, BatchAMB):
            doc.set_batch_naming()
            return

        # Otherwise, ensure we have a proper document and call the method
        if not getattr(doc, 'name', None) or not frappe.db.exists("Batch AMB", doc.name):
            # We only have a partial doc (e.g. from quick entry)
            _run_golden_number_logic(doc)
            return

        # TASKS-448 second read, finding 1: judged on the record AS SENT. The copy loaded below has no record "as
        # stored when the save began", so the minter there could not see that this is the save of a stored Lot
        # whose number waits for its Work Order
        if _lot_number_waits_at_this_save(doc):
            return

        # Load full document to use the complete logic with logging
        full_doc = frappe.get_doc("Batch AMB", doc.name)
        full_doc.set_batch_naming()

        # Sync changes back to the original doc object (important for hooks)
        # TASKS-461 item K.2: and the Work Order of the mint, which the minter writes with the number
        for field in [
            "custom_golden_number", "custom_generated_batch_name", "custom_product_family",
            "custom_consecutive", "custom_subfamily", "title", MINTED_FROM_WORK_ORDER
        ]:
            if hasattr(full_doc, field):
                setattr(doc, field, getattr(full_doc, field))

    except Exception as e:
        # TASKS-426 item D: a refusal, a deadlock and a lock wait that ran out are handed on, not retried. Before,
        # a refusal was logged and the fallback refused again (a second read); and after a deadlock the fallback
        # would have carried on in a request the database had already rolled back.
        if _never_swallowed(e):
            raise
        frappe.log_error(f"Golden Number Hook Error: {str(e)}", "Batch AMB Golden Number Hook")
        # Fallback to basic logic if anything fails
        _run_golden_number_logic(doc)


def _run_golden_number_logic(doc):
    """Pure logic version (used as last resort fallback)."""
    import re
    from datetime import datetime

    level = str(
        getattr(doc, "custom_batch_level", None)
        or getattr(doc, "custombatchlevel", None)
        or "1"
    )
    if level != "1":
        return

    # TASKS-427 item A.3 (decision 460), mirror of set_batch_naming
    _refuse_lot_with_parent(doc)

    # TASKS-426 item B (decision 450), mirror of set_batch_naming: a golden number that is there is kept,
    # whatever its shape; its component fields are filled only when empty. A number is minted only when empty.
    existing_golden = _stripped_golden(doc)
    if existing_golden:
        # TASKS-426 item D (decision 452), mirror of set_batch_naming: the same fence, at the same moments
        _fence_kept_golden(doc, existing_golden)
        _apply_golden_decomposition(doc, existing_golden)
        return

    item = (
        getattr(doc, "item_to_manufacture", None)
        or getattr(doc, "itemtomanufacture", None)
        or ""
    ).strip()

    if not item:
        return

    # TASKS-448 item C.2, mirror of set_batch_naming: a Lot copied by "Duplicate Batch" waits for its Work Order
    flags = getattr(doc, "flags", None)
    if (
        flags is not None
        and flags.get("amb_w_spc_lot_copy_waits_for_its_work_order")
        and not (getattr(doc, "work_order_ref", None) or getattr(doc, "work_order", None))
    ):
        return
    # TASKS-448 second read, finding 1, mirror of set_batch_naming: the save of a stored Lot whose stored number is
    # empty and which names no Work Order mints nothing (`_lot_number_waits_at_this_save`)
    if not (getattr(doc, "work_order_ref", None) or getattr(doc, "work_order", None)):
        get_before = getattr(doc, "get_doc_before_save", None)
        before = get_before() if callable(get_before) else None
        if before is not None:
            read = before.get if callable(getattr(before, "get", None)) else (lambda f: getattr(before, f, None))
            if str(read("custom_batch_level") or "1") == "1" and not str(read("custom_golden_number") or "").strip():
                return

    from amb_w_spc.sfc_manufacturing.golden_number import (
        mint_year_yy,
        wo_tail_consecutive,
    )

    product_code = (item or "")[:4].zfill(4)
    wo_ref = (
        getattr(doc, "work_order_ref", None)
        or getattr(doc, "workorderref", None)
        or ""
    ).strip()

    # Rung 4: both components from the one minter module — the WO feeds the
    # consecutive, the MINT clock feeds the year (Q-G b / K3).
    consecutive = wo_tail_consecutive(wo_ref)
    year = mint_year_yy()

    # Plant Code Resolution
    plant_code = "1"
    direct_plant_id = getattr(doc, "production_plant_id", None)
    if direct_plant_id:
        plant_code = str(int(direct_plant_id))

    if plant_code == "1":
        plant_name = (
            getattr(doc, "production_plant_name", None)
            or getattr(doc, "productionplantname", None)
            or ""
        )
        if plant_name:
            plant_match = re.match(r"(\d+)", str(plant_name))
            if plant_match:
                plant_code = plant_match.group(1)
            else:
                plant_lower = str(plant_name).lower()
                mapping = {"mix": "1", "dry": "2", "juice": "3", "laboratory": "4", "formulated": "5"}
                for key, code in mapping.items():
                    if key in plant_lower:
                        plant_code = code
                        break

    # D1a hardened generator, flag-gated — mirror of set_batch_naming (item 1.3)
    from amb_w_spc.sfc_manufacturing.batch_projection import is_projection_enabled
    if is_projection_enabled():
        from amb_w_spc.sfc_manufacturing.golden_number import generate_golden_number
        golden_number = generate_golden_number(
            item, plant_code, year,
            exclude_batch_amb=getattr(doc, "name", None),
        )
        consecutive = golden_number[4:7]
    else:
        golden_number = f"{product_code}{consecutive}{year}{plant_code}"

    # F-1 (Rung 2): fence BEFORE the pair-write — same check, same refusal,
    # so the fallback path cannot mint what the class path would refuse.
    # TASKS-448 item C.1: which sentence a refusal of the database gets (a stored record: "save again")
    stored = not (doc.is_new() if callable(getattr(doc, "is_new", None)) else False)
    _enforce_l1_golden_fence(golden_number, doc_name=getattr(doc, "name", None), at_a_save=stored)

    doc.custom_golden_number = golden_number
    doc.custom_generated_batch_name = golden_number
    # TASKS-461 item K.2 (decision 614), mirror of set_batch_naming: the Work Order this number is minted from
    doc.custom_minted_from_work_order = wo_ref or None
    doc.custom_product_family = product_code[:2] or "00"
    doc.custom_consecutive = consecutive
    doc.custom_subfamily = product_code[2:4] or "00"
    # the title only when it is empty (decision 450), as `auto_set_title`
    if not str(getattr(doc, "title", None) or "").strip():
        doc.title = golden_number


# TASKS-500 item A1, gap 3: the whitelisted `fixed_generate_serial_numbers(batch_name, ...)`, whose only caller was the
# lot form's debug button ("Debug Test"), is removed with the button. The class method of the same name is unchanged.


# ======================================================================
#  W4a (Task #36) — Expiry derivation: E.D. = M.D. + Item.shelf_life_in_days
#  DEV-only build 2026-07-09. Rides on W1 (custom_batch_origin).
#
#  Shelf-life precedence (DOCUMENTED — flagged for Alicia, not guessed):
#    * Item.shelf_life_in_days is AUTHORITATIVE for W4a.
#    * The TDS-preservative-derived shelf life (Task #35 / W2-W3) is LQD-only;
#      POWDER carries no preservative system (Alicia 2026-05-27), so that path
#      does NOT reach 0402. For any product that could carry BOTH an
#      Item.shelf_life_in_days and a TDS-derived value, the precedence is an
#      OPEN QUESTION for Alicia — W4a uses Item.shelf_life_in_days; do NOT guess.
# ======================================================================

def _resolve_mfg_date(doc):
    """Manufacturing date (M.D.) for expiry derivation: the FIRST of these that is filled.
      1. ``wo_start_date``: the Work Order's actual start, which the record follows (its `fetch_from`; Frappe
         reads it again at every save, before `validate`, so the derivation sees this save's value);
      2. ``production_start_date``: the legacy production date of a Migrated record (no Work Order), which the
         migration populates from ``lotegen.FECHA_MFD``.
    When both are filled the Work Order's actual start is used (TASKS-426 item C states this order; it is the
    order since W4a). NO ``doc.creation`` fallback: an expiry computed off the migration date would be
    wrong, and a wrong expiry is worse than a missing one (W4a)."""
    from frappe.utils import getdate
    for fn in ("wo_start_date", "production_start_date"):
        val = getattr(doc, fn, None)
        if val:
            return getdate(val)
    return None


def compute_batch_expiry(doc, force=False):
    """W4a core: E.D. = M.D. + Item.shelf_life_in_days.
    Returns ``(expiry_date_or_None, message_or_None)``.
    - Never overwrites an explicitly-set expiry unless ``force=True`` (operator recompute).
    - Missing M.D. or shelf_life -> ``(None, <clear message>)``; NEVER defaults to 730.
    """
    from frappe.utils import add_days, cint
    existing = doc.get("expiry_date")
    if existing and not force:
        # A human/computed expiry stands — not ours to change (esp. on signed docs).
        return existing, None
    mfg = _resolve_mfg_date(doc)
    if not mfg:
        return None, _(
            "Expiry not computed: no manufacturing date (M.D.) on this batch. "
            "Native batches take it from the Work Order start; a Migrated batch "
            "needs its legacy production date (Production Start Date). "
            "Enter the Expiry Date manually if it is known.")
    item = doc.get("item_code") or doc.get("item_to_manufacture")
    if not item:
        return None, _("Expiry not computed: this batch has no item to read a shelf life from.")
    shelf = cint(frappe.db.get_value("Item", item, "shelf_life_in_days"))
    if not shelf:
        return None, _(
            "Expiry not computed: Item {0} has no Shelf Life (In Days) set. "
            "A wrong expiry is worse than a missing one — set the Item's shelf life "
            "or enter the Expiry Date manually.").format(item)
    return add_days(mfg, shelf), None


#: the two dates a release save never writes (TASKS-426 item C, decision 451)
RELEASE_HELD_DATES = ("wo_start_date", "expiry_date")


def _hold_dates_in_release_save(doc):
    """TASKS-426 item C (decision 451): inside a release save (a certificate's approval or withdrawal, a hand
    hold placed or lifted: `lot_quality.is_release_save`) the lot's Start Date and Expiry Date stay at their
    STORED values, so that the person who approves never appears as the author of a date. -> True in a release
    save (the caller then derives nothing), False in any other save.

    Why here: Frappe reads every `fetch_from` field again in `Document._validate_links`, before `validate`, in
    every save; in a release save that put the Work Order's actual start of that moment on the record, under
    the approver's name. This runs at `validate`, after that read and before the record is written, and puts
    back what the record held when the save began (`get_doc_before_save`: the row as Frappe read it, locked, at
    the start of this save). Nothing is skipped: the links are still checked and every validation still runs.
    The next ordinary save brings the Work Order's start, and derives an empty expiry.

    A release save with no stored row to read (`get_doc_before_save()` answers None: the record is being
    inserted, or the document cannot say): there is no stored value to put back, so both dates stay as the
    document carries them, and still nothing is derived (-> True)."""
    if not lot_quality.is_release_save(doc):
        return False
    get_before = getattr(doc, "get_doc_before_save", None)
    before = get_before() if callable(get_before) else None
    if before is not None:
        for fieldname in RELEASE_HELD_DATES:
            doc.set(fieldname, before.get(fieldname))
    return True


def batch_amb_expiry_hook(doc, method=None):
    """doc_events ``validate`` hook (W4a; TASKS-426 item C, decision 451).

    The Expiry Date is DERIVED ONCE, when it is empty, as start + the Item's shelf life in days, and then kept:
    a value that is there (derived before, or typed by hand) is never rewritten here. Since TASKS-426 the field
    has no `fetch_from` any more: until then Frappe copied the Work Order's actual start into it at every save,
    so on a lot with a Work Order this derivation never ran and a typed expiry was lost.
      * the start: `_resolve_mfg_date` (the Work Order's actual start, else the legacy production date);
      * no start, no item, or an Item with no shelf life: the expiry stays empty and a message says which is
        missing (`compute_batch_expiry`); never a default;
      * in a release save neither date is written: `_hold_dates_in_release_save`.
    Best-effort for the DERIVATION only: an expiry hiccup never blocks a save. The hold of a release save is asked
    BEFORE the `try` (review of TASKS-426, finding 10): a fault in it is raised, not logged. Logged, the release
    save would have gone on and written the Work Order's start of that moment under the approver's name."""
    if _hold_dates_in_release_save(doc):
        return
    try:
        if doc.get("expiry_date"):
            return  # already set (human or prior compute) — leave it
        expiry, msg = compute_batch_expiry(doc, force=False)
        if expiry:
            doc.expiry_date = expiry
        elif msg:
            frappe.msgprint(msg, title=_("Expiry Date"), indicator="orange")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "Batch AMB expiry derivation (W4a)")


@frappe.whitelist()
def recompute_batch_expiry(batch_amb):
    """W4a operator-triggered recompute (req #1): recompute E.D. from M.D. + shelf
    life EVEN IF already set. Draft-only — an expiry on a signed (submitted)
    document is not ours to change; amend it deliberately instead."""
    doc = frappe.get_doc("Batch AMB", batch_amb)
    doc.check_permission("write")
    if doc.docstatus != 0:
        frappe.throw(_(
            "Recompute Expiry only works on DRAFT batches. The expiry on a "
            "submitted/signed batch is not auto-changed — amend if it must change."))
    expiry, msg = compute_batch_expiry(doc, force=True)
    if expiry:
        doc.expiry_date = expiry
        doc.save()
        return {"expiry_date": str(expiry)}
    frappe.msgprint(msg or _("Could not compute expiry."), title=_("Expiry Date"),
                    indicator="orange")
    return {"expiry_date": None, "message": msg}
