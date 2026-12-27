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

ORG = "9001"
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
    def __init__(self, status=200, body=None, text="", headers=None):
        self.status_code, self.body, self.text = status, body, text
        self.headers = {"ChMeetings-Organization-Id": ORG} if headers is None else headers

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
        # Every Forms GET must have a finite timeout and must not follow redirects.
        assert all(seconds > 0 for seconds in kwargs["timeout"])
        assert kwargs["allow_redirects"] is False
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
    assert api.get_form_submissions(412, ORG) == records
    assert [(params["page"], params["page_size"]) for _, params in api.calls] == [(1, 100), (2, 100)]
    assert api.calls[0][0] == "https://test.chmeetings.com/api/v1/forms/412/submissions"


def test_a_real_empty_list_is_empty(api):
    api.queue = [page_of([], 0)]
    assert api.get_forms(ORG) == []


def test_fields_are_flattened_across_sections(api):
    api.queue = [FakeResponse(body={"status_code": 200, "data": {"sections": [
        {"fields": FIELDS[:1]}, {"fields": FIELDS[1:]}]}})]
    assert api.get_form_fields(412, ORG) == FIELDS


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
    pytest.param([page_of([{"id": 1}], 2), requests.ReadTimeout(SECRET)], id="timeout"),
    pytest.param([FakeResponse(302, {"status_code": 200, "data": []})], id="302"),
    pytest.param([FakeResponse(308, {"status_code": 200, "data": []})], id="308"),
    pytest.param([FakeResponse(429)] * 7, id="429 exhausted"),
])
def test_incomplete_reads_raise(api, pages):
    api.queue = list(pages)
    with pytest.raises(ChMeetingsReadError) as caught:
        api.get_form_submissions(412, ORG)
    assert SECRET not in str(caught.value)
    assert not api.queue


@pytest.mark.parametrize("data", [None, [], {}, {"sections": None}, {"sections": [{}]},
                                  {"sections": [{"fields": [{"field_name": "no id"}]}]}])
def test_malformed_fields_raise(api, data):
    api.queue = [FakeResponse(body={"status_code": 200, "data": data})]
    with pytest.raises(ChMeetingsReadError):
        api.get_form_fields(412, ORG)


@pytest.mark.parametrize("status, text, expected", [
    (401, "", "401"),
    (403, "This API key lacks the 'forms:read' scope.", "lacks the forms:read scope"),
    (403, SECRET, "Disable Admin View of Submissions"),
])
def test_permission_failures_raise_without_quoting_the_body(api, status, text, expected):
    api.queue = [FakeResponse(status, None, text)]
    with pytest.raises(ChMeetingsPermissionError, match=expected) as caught:
        api.get_forms(ORG)
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("headers", [
    {}, {"ChMeetings-Organization-Id": ""}, {"ChMeetings-Organization-Id": "7777"},
])
def test_wrong_or_missing_organization_is_refused_before_the_body_is_read(api, mocker, headers):
    response = page_of([FORM], 1)
    response.headers = headers
    read_body = mocker.patch.object(response, "json")
    api.queue = [response]
    with pytest.raises(ChMeetingsReadError, match="the data was not used") as caught:
        api.get_forms(ORG)
    read_body.assert_not_called()
    assert "7777" not in str(caught.value) and ORG not in str(caught.value)


def test_organization_is_checked_on_every_page_and_endpoint(api):
    other = {"ChMeetings-Organization-Id": "7777"}
    second = page_of([{"id": 2}], 2)
    second.headers = other
    api.queue = [page_of([{"id": 1}], 2), second]
    with pytest.raises(ChMeetingsReadError, match="different organization"):
        api.get_form_submissions(412, ORG)
    fields = fields_response()
    fields.headers = other
    api.queue = [fields]
    with pytest.raises(ChMeetingsReadError, match="different organization"):
        api.get_form_fields(412, ORG)


@pytest.mark.parametrize("missing", ["", " ", None])
def test_no_request_is_sent_without_an_expected_organization(api, missing):
    with pytest.raises(ChMeetingsReadError, match="organization ID is required"):
        api.get_forms(missing)
    assert api.calls == []


def test_other_connector_reads_are_unchanged(api, mocker):
    get = mocker.patch.object(api.session, "get", return_value=FakeResponse(200, {"data": {"id": 1}}, headers={}))
    assert api.get_person("1") == {"id": 1}
    assert get.call_args.kwargs == {}


def test_disabled_api_raises(api):
    api.use_api = False
    with pytest.raises(ChMeetingsReadError):
        api.get_forms(ORG)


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
    assert run_forms_api_check(api, ORG) is True
    assert len(api.calls) == 1
    assert "Mẫu Đơn Test" in "".join(log)


def test_form_check_reports_counts_and_never_answers(api, log):
    queue_form(api)
    assert run_forms_api_check(api, ORG, form_id=412) is True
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
def test_excel_is_not_opened_until_the_api_read_succeeds(api, mocker, tmp_path, queue):
    read_excel = mocker.patch("forms_api_check.pd.read_excel")
    api.queue = list(queue)
    path = write_export(tmp_path / "export.xlsx")
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=path) is False
    assert api.calls
    read_excel.assert_not_called()


def test_matching_export_agrees(api, log, tmp_path):
    queue_form(api)
    path = write_export(tmp_path / "export.xlsx")
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=path) is True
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
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=path) is False
    assert expected in "".join(log)


def test_wrong_file_fails_without_printing_its_contents(api, log, tmp_path):
    path = tmp_path / "export.xlsx"
    pd.DataFrame([[SECRET, "a"], [SECRET, "b"], [SECRET, "c"]]).to_excel(
        path, index=False, header=False)
    queue_form(api)
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=str(path)) is False
    assert "nothing was compared" in "".join(log)
    assert SECRET not in "".join(log)


def test_repeated_names_are_not_paired(api, log, tmp_path):
    twice = FIELDS + [{"field_id": 9, "field_name": "Waiver", "field_type": "text"}]
    api.queue = [page_of([FORM], 1), fields_response(twice), page_of(SUBMISSIONS, 2)]
    path = write_export(tmp_path / "export.xlsx")
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=path) is True
    assert "Counts agree on 2 field(s)" in "".join(log)


def test_unreadable_export_fails(api, log, tmp_path):
    path = tmp_path / "export.xlsx"
    path.write_bytes(b"not a workbook")
    queue_form(api)
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=str(path)) is False
    assert "Could not read the Excel export" in "".join(log)


@pytest.mark.parametrize("path", [
    "https://example.com/export.xlsx", "file:///tmp/export.xlsx", "s3://bucket/export.xlsx",
    "no-such-file.xlsx", ".", "",
])
def test_compare_file_must_be_an_existing_local_file(api, mocker, log, path):
    read_excel = mocker.patch("forms_api_check.pd.read_excel")
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=path) is False
    assert "must be an existing local file" in "".join(log)
    read_excel.assert_not_called()
    assert api.calls == []


def test_empty_export_of_an_empty_form_agrees(api, tmp_path):
    api.queue = [page_of([FORM], 1), fields_response(), page_of([], 0)]
    path = tmp_path / "export.xlsx"
    pd.DataFrame(columns=["Your Name", "Waiver"]).to_excel(path, index=False)
    assert run_forms_api_check(api, ORG, form_id=412, compare_file=str(path)) is True


# --- Command line ----------------------------------------------------------

@pytest.mark.parametrize("result, code", [(True, 0), (False, 1)])
def test_command_passes_options_and_exit_code(monkeypatch, mocker, result, code):
    connector = mocker.patch("main.ChMeetingsConnector")
    check = mocker.patch("forms_api_check.run_forms_api_check", return_value=result)
    monkeypatch.setattr("sys.argv", ["main.py", "check-forms-api", "--org-id", ORG,
                                     "--form-id", "412", "--compare-file", "x.xlsx"])
    with pytest.raises(SystemExit) as stopped:
        main.main()
    assert stopped.value.code == code
    check.assert_called_once_with(connector.return_value.__enter__.return_value, ORG,
                                  form_id=412, compare_file="x.xlsx")


@pytest.mark.parametrize("options", [
    [],                                             # no organization ID
    ["--org-id", ORG, "--compare-file", "x.xlsx"],  # no form ID
])
def test_required_options(monkeypatch, options):
    monkeypatch.setattr("sys.argv", ["main.py", "check-forms-api", *options])
    with pytest.raises(SystemExit) as stopped:
        main.parse_args()
    assert stopped.value.code == 2
