# forms_api_check.py
"""Read-only diagnostic for the ChMeetings Forms API (``check-forms-api``).

Answers three questions, in this order, and stops at the first failure:

1. Can this API key list forms, and does it act on the expected organization?
2. With a form ID: can it read that form's fields and every submission?
3. With an Excel export as well: do the counts agree?

It makes only GET requests, downloads no files and writes nothing except the
normal log. Submissions hold personal details of participants, including
minors, so it reports counts, form names and field names only. Never log an
answer, a name or a submission from this module.

A submission is not proof of a signature: ChMeetings does not return Signature
fields. Nothing here may be used to mark a consent form as signed.
"""

from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
from loguru import logger

from chmeetings.backend_connector import ChMeetingsConnector, ChMeetingsReadError


def _is_filled(value: Any) -> bool:
    """True when an answer or an Excel cell holds something."""
    if isinstance(value, dict):  # name and address answers
        return any(_is_filled(part) for part in value.values())
    if value is None or (isinstance(value, float) and pd.isna(value)) or value is pd.NaT:
        return False
    return str(value).strip() != ""


def _label(value: Any) -> str:
    """Field name or column heading with whitespace collapsed, for matching."""
    return " ".join(str(value if value is not None else "").split())


def _count_answers(submissions: List[Dict[str, Any]]) -> Counter:
    """Count, per field ID, the submissions that filled that field."""
    filled: Counter = Counter()
    for submission in submissions:
        answers = submission.get("answers")
        if not isinstance(answers, list) or any(
            not isinstance(answer, dict) or answer.get("field_id") is None
            for answer in answers
        ):
            raise ChMeetingsReadError("A submission came back without readable answers")
        filled.update({
            str(answer["field_id"]) for answer in answers if _is_filled(answer.get("value"))
        })
    return filled


def _compare_with_export(
    path: str,
    fields: List[Dict[str, Any]],
    filled: Counter,
    submission_count: int,
) -> bool:
    """Compare counts with an Excel export. True only when they all agree."""
    try:
        # keep_default_na=False: a typed "N/A" or "None" is an answer, not a blank.
        # header=None: pandas would otherwise rename a repeated heading.
        # An open file, not the path: pandas would download a URL.
        with open(path, "rb") as export:
            sheet = pd.read_excel(export, header=None, dtype=object, keep_default_na=False)
        headings, *rows = sheet.values.tolist()
    except Exception as e:  # pandas/openpyxl raise many types for a bad file
        logger.error(f"Could not read the Excel export ({type(e).__name__})")
        return False

    headings = [_label(heading) for heading in headings]
    rows = [row for row in rows if any(_is_filled(cell) for cell in row)]
    agrees = len(rows) == submission_count
    logger.info(f"Rows: API {submission_count}, export {len(rows)}")

    # Only a name used once on each side can be paired safely. Payment fields
    # have no answer: ChMeetings returns the payment separately.
    names = Counter(_label(field.get("field_name")) for field in fields)
    compared = 0
    for field in fields:
        name = _label(field.get("field_name"))
        if (
            not name
            or names[name] != 1
            or headings.count(name) != 1
            or field.get("field_type") == "payment"
        ):
            logger.info(f"  not compared (no single matching export column): {name}")
            continue
        compared += 1
        column = headings.index(name)
        api_count = filled[str(field["field_id"])]
        export_count = sum(_is_filled(row[column]) for row in rows)
        if api_count != export_count:
            agrees = False
            logger.warning(f"  DIFFERENT {name}: API {api_count}, export {export_count}")
    # Headings are counted, not printed: in a wrong or headerless file the first
    # row could be a participant.
    logger.info(f"Export columns not compared: {len(headings) - compared}")

    if not compared:
        logger.error("No form field matched an export column, so nothing was compared")
        return False
    if agrees:
        logger.info(
            f"Counts agree on {compared} field(s). Values were not compared, so this does "
            "not show that the answers are the same."
        )
    else:
        logger.error(
            "Counts differ. Check that the export is of the same form and is current "
            "before treating this as an API problem."
        )
    return agrees


def run_forms_api_check(
    chm: ChMeetingsConnector,
    expected_org_id: str,
    form_id: Optional[int] = None,
    compare_file: Optional[str] = None,
) -> bool:
    """Run the diagnostic. True only when every requested step completed and agreed."""
    if compare_file is not None and not Path(compare_file).is_file():
        logger.error("--compare-file must be an existing local file")
        return False
    try:
        forms = chm.get_forms(expected_org_id)
        logger.info(f"Forms API is available to this key, on the expected organization: {len(forms)} form(s)")
        for form in forms:
            logger.info(
                f"  form {form['id']}: {form.get('name')} | status={form.get('status')} | "
                f"submissions={form.get('submissions_count')} | "
                f"anonymous={form.get('is_anonymous')} | "
                f"submissions hidden={form.get('is_submissions_hidden')}"
            )
        if form_id is None:
            return True

        if str(form_id) not in {str(form["id"]) for form in forms}:
            logger.error(f"Form {form_id} is not in the list above")
            return False

        fields = chm.get_form_fields(form_id, expected_org_id)
        submissions = chm.get_form_submissions(form_id, expected_org_id)
        filled = _count_answers(submissions)
    except ChMeetingsReadError as e:
        logger.error(f"Forms API check stopped: {e}")
        return False

    linked = sum(1 for submission in submissions if submission.get("person"))
    logger.info(
        f"Form {form_id}: {len(submissions)} submission(s) read, {linked} linked to a person, "
        f"{len(submissions) - linked} not linked"
    )
    for field in fields:
        logger.info(
            f"  {_label(field.get('field_name'))} [{field.get('field_type')}]: "
            f"filled in {filled[str(field['field_id'])]}"
        )
    logger.warning(
        "Signature fields are not returned by the API. These counts do not show that any "
        "consent form was signed."
    )

    if compare_file is None:
        return True
    return _compare_with_export(compare_file, fields, filled, len(submissions))
