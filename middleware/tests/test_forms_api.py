"""Forms API connector reads and the check-forms-api diagnostic (mock only).

Every name, email and ID here is made up.
"""

import pandas as pd
import pytest
import requests
from loguru import logger

import main
from chmeetings.backend_connector import (
    ChMeetingsConnector, ChMeetingsPermissionError, ChMeetingsReadError,
)
from forms_api_check import run_forms_api_check

SECRET = "Nguyễn Thử Nghiệm"  # stands for any participant answer
FORM = {"id": 412, "name": "Mẫu Đơn Test", "status": "open", "submissions_count": 2,
        "is_anonymous": False, "is_submissions_hidden": False}
FIELDS = [
    {"field_id": 1, "field_name": "Your Name", "field_type": "name"},
    {"field_id": 2, "field_name": "Tên  phụ huynh ", "field_type": "text"},
    {"field_id": 3, "field_name": "Waiver", "field_type": "file"},
    {"field_id": 4, "field_name": "Fee", "field_type": "payment"},
]


class FakeResponse:
    def __init__(self, status=200, body=None, text=""):
        self.status_code, self.body, self.text = status, body, text

    def json(self):
        if self.body is None:
            raise ValueError(f"not JSON: {self.text}")
        return self.body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(self.text)


def page_of(items, total):
    return FakeResponse(body={
        "status_code": 200, "errors": None, "data": items,
        "paging": {"total_count": total, "page": 1, "page_size": 100},
    })


def fields_response(fields=FIELDS):
    return FakeResponse(body={"status_code": 200, "errors": None,
                              "data": {"sections": [{"section_id": None, "fields": fields}]}})


def submission(sid, person=None, parent=SECRET, waiver="signed.pdf"):
    return {
        "id": sid, "form_id": 412, "person": person,
        "answers": [
            {"field_id": 1, "field_type": "name",
             "value": {"first_name": SECRET, "last_name": None}},
            {"field_id": 2, "field_type": "text", "value": parent},
            {"field_id": 3, "field_type": "file", "value": waiver,
             "download_url": "https://test.chmeetings.com/file"},
        ],
    }


SUBMISSIONS = [submission(11, person={"id": 5, "first_name": SECRET}),
               submission(10, parent="N/A", waiver=None)]


@pytest.fixture
def api(mocker):
    """A connector whose GETs are served from a list; any write or extra GET fails."""
    mocker.patch("chmeetings.backend_connector.Config.CHM_API_URL", "https://test.chmeetings.com/")
    mocker.patch("chmeetings.backend_connector.Config.CHM_API_KEY", "test_api_key")
    mocker.patch("chmeetings.backend_connector.time.sleep")
    connector = ChMeetingsConnector()
    connector.queue, connector.calls = [], []

    def fake_get(url, **kwargs):
        connector.calls.append((url, dict(kwargs.get("params") or {})))
        item = connector.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    mocker.patch.object(connector.session, "get", side_effect=fake_get)
    for verb in ("post", "put", "patch", "delete"):
        mocker.patch.object(connector.session, verb,
                            side_effect=AssertionError("write attempted"))
    return connector


@pytest.fixture
def log():
    lines = []
    sink = logger.add(lambda message: lines.append(str(message)), level="TRACE")
    yield lines
    logger.remove(sink)


# --- Connector -------------------------------------------------------------

def test_submissions_read_every_page_and_keep_diacritics(api):
    records = [submission(i) for i in range(150, 0, -1)]
    api.queue = [page_of(records[:100], 150), page_of(records[100:], "150")]
    assert api.get_form_submissions(412) == records
    assert [(params["page"], params["page_size"]) for _, params in api.calls] == [(1, 100), (2, 100)]
    assert api.calls[0][0] == "https://test.chmeetings.com/api/v1/forms/412/submissions"


def test_a_real_empty_list_is_empty(api):
    api.queue = [page_of([], 0)]
    assert api.get_forms() == []


def test_fields_are_flattened_across_sections(api):
    api.queue = [FakeResponse(body={"status_code": 200, "data": {"sections": [
        {"fields": FIELDS[:1]}, {"fields": FIELDS[1:]}]}})]
    assert api.get_form_fields(412) == FIELDS


@pytest.mark.parametrize("pages", [
    pytest.param([page_of([{"id": 1}], 2), page_of([], 2)], id="ends early"),
    pytest.param([page_of([{"id": 1}], 2), page_of([{"id": 1}], 2)], id="repeated record"),
    pytest.param([page_of([{"id": 1}], 2), page_of([{"id": 2}], 3)], id="total changed"),
    pytest.param([page_of([{"id": 1}, {"id": 2}], 1)], id="more than total"),
    pytest.param([page_of([{"id": 1}], None)], id="no total"),
    pytest.param([page_of(["x"], 1)], id="malformed record"),
    pytest.param([page_of(None, 0)], id="null data"),
    pytest.param([page_of([{"id": 1}], 2), FakeResponse(500)], id="second page fails"),
    pytest.param([page_of([{"id": 1}], 2), requests.ConnectionError(SECRET)], id="network"),
    pytest.param([FakeResponse(200, None, "<html>")], id="not JSON"),
    pytest.param([FakeResponse(200, {"status_code": 403, "errors": ["x"], "data": []})],
                 id="error envelope"),
    pytest.param([FakeResponse(404)], id="404"),
    pytest.param([FakeResponse(429)] * 7, id="429 exhausted"),
])
def test_incomplete_reads_raise(api, pages):
    api.queue = list(pages)
    with pytest.raises(ChMeetingsReadError) as caught:
        api.get_form_submissions(412)
    assert SECRET not in str(caught.value)
    assert not api.queue


@pytest.mark.parametrize("data", [None, [], {}, {"sections": None}, {"sections": [{}]},
                                  {"sections": [{"fields": [{"field_name": "no id"}]}]}])
def test_malformed_fields_raise(api, data):
    api.queue = [FakeResponse(body={"status_code": 200, "data": data})]
    with pytest.raises(ChMeetingsReadError):
        api.get_form_fields(412)


@pytest.mark.parametrize("status, text, expected", [
    (401, "", "401"),
    (403, "This API key lacks the 'forms:read' scope.", "lacks the forms:read scope"),
    (403, SECRET, "Disable Admin View of Submissions"),
])
def test_permission_failures_raise_without_quoting_the_body(api, status, text, expected):
    api.queue = [FakeResponse(status, None, text)]
    with pytest.raises(ChMeetingsPermissionError, match=expected) as caught:
        api.get_forms()
    assert SECRET not in str(caught.value)


def test_disabled_api_raises(api):
    api.use_api = False
    with pytest.raises(ChMeetingsReadError):
        api.get_forms()


# --- Diagnostic ------------------------------------------------------------

def write_export(path, parents=(SECRET, "N/A"), heading="Tên phụ huynh"):
    pd.DataFrame({
        "Submission Date": ["2027-01-02"] * len(parents),
        "Your Name": [SECRET] * len(parents),
        heading: list(parents),
        "Waiver": ["signed.pdf"] + [None] * (len(parents) - 1),
    }).to_excel(path, index=False)
    return str(path)


def queue_form(api):
    api.queue = [page_of([FORM], 1), fields_response(), page_of(SUBMISSIONS, 2)]


def test_default_run_only_lists_forms(api, log):
    api.queue = [page_of([FORM], 1)]
    assert run_forms_api_check(api) is True
    assert len(api.calls) == 1
    assert "Mẫu Đơn Test" in "".join(log)


def test_form_check_reports_counts_and_never_answers(api, log):
    queue_form(api)
    assert run_forms_api_check(api, form_id=412) is True
    text = "".join(log)
    assert "2 submission(s) read, 1 linked to a person, 1 not linked" in text
    assert "Waiver [file]: filled in 1" in text
    assert "do not show that any consent form was signed" in text
    for private in (SECRET, "signed.pdf", "download", "/file"):
        assert private not in text
    assert all(not url.endswith("/file") for url, _ in api.calls)


@pytest.mark.parametrize("queue", [
    [FakeResponse(403, None, "forms:read")],
    [page_of([], 0)],                       # the form is not in the list
    [page_of([FORM], 1), FakeResponse(403)],
    [page_of([FORM], 1), fields_response(), page_of(SUBMISSIONS[:1], 2), page_of([], 2)],
    [page_of([FORM], 1), fields_response(), page_of([{"id": 1, "answers": None}], 1)],
])
def test_excel_is_not_opened_until_the_api_read_succeeds(api, mocker, queue):
    read_excel = mocker.patch("forms_api_check.pd.read_excel")
    api.queue = list(queue)
    assert run_forms_api_check(api, form_id=412, compare_file="export.xlsx") is False
    read_excel.assert_not_called()


def test_matching_export_agrees(api, log, tmp_path):
    queue_form(api)
    path = write_export(tmp_path / "export.xlsx")
    assert run_forms_api_check(api, form_id=412, compare_file=path) is True
    text = "".join(log)
    assert "Counts agree on 3 field(s)" in text
    assert "Export columns not compared: 1" in text
    assert SECRET not in text


@pytest.mark.parametrize("parents, expected", [
    ((SECRET, None), "DIFFERENT Tên phụ huynh: API 2, export 1"),
    ((SECRET,), "Rows: API 2, export 1"),
])
def test_different_export_fails(api, log, tmp_path, parents, expected):
    queue_form(api)
    path = write_export(tmp_path / "export.xlsx", parents)
    assert run_forms_api_check(api, form_id=412, compare_file=path) is False
    assert expected in "".join(log)


def test_wrong_file_fails_without_printing_its_contents(api, log, tmp_path):
    path = tmp_path / "export.xlsx"
    pd.DataFrame([[SECRET, "a"], [SECRET, "b"], [SECRET, "c"]]).to_excel(
        path, index=False, header=False)
    queue_form(api)
    assert run_forms_api_check(api, form_id=412, compare_file=str(path)) is False
    assert "nothing was compared" in "".join(log)
    assert SECRET not in "".join(log)


def test_repeated_names_are_not_paired(api, log, tmp_path):
    twice = FIELDS + [{"field_id": 9, "field_name": "Waiver", "field_type": "text"}]
    api.queue = [page_of([FORM], 1), fields_response(twice), page_of(SUBMISSIONS, 2)]
    path = write_export(tmp_path / "export.xlsx")
    assert run_forms_api_check(api, form_id=412, compare_file=path) is True
    assert "Counts agree on 2 field(s)" in "".join(log)


@pytest.mark.parametrize("content", [None, b"not a workbook"])
def test_unreadable_export_fails(api, log, tmp_path, content):
    path = tmp_path / "export.xlsx"
    if content is not None:
        path.write_bytes(content)
    queue_form(api)
    assert run_forms_api_check(api, form_id=412, compare_file=str(path)) is False
    assert "Could not read the Excel export" in "".join(log)


def test_empty_export_of_an_empty_form_agrees(api, tmp_path):
    api.queue = [page_of([FORM], 1), fields_response(), page_of([], 0)]
    path = tmp_path / "export.xlsx"
    pd.DataFrame(columns=["Your Name", "Waiver"]).to_excel(path, index=False)
    assert run_forms_api_check(api, form_id=412, compare_file=str(path)) is True


# --- Command line ----------------------------------------------------------

@pytest.mark.parametrize("result, code", [(True, 0), (False, 1)])
def test_command_passes_options_and_exit_code(monkeypatch, mocker, result, code):
    connector = mocker.patch("main.ChMeetingsConnector")
    check = mocker.patch("forms_api_check.run_forms_api_check", return_value=result)
    monkeypatch.setattr("sys.argv", ["main.py", "check-forms-api", "--form-id", "412",
                                     "--compare-file", "x.xlsx"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == code
    check.assert_called_once_with(connector.return_value.__enter__.return_value,
                                  form_id=412, compare_file="x.xlsx")


def test_compare_file_needs_a_form_id(monkeypatch):
    monkeypatch.setattr("sys.argv", ["main.py", "check-forms-api", "--compare-file", "x.xlsx"])
    with pytest.raises(SystemExit) as stopped:
        main.parse_args()
    assert stopped.value.code == 2
