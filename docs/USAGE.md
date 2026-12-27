# Usage Specifications

This guide provides instructions for using the Sports Fest ChMeetings Integration system, including the Windows middleware and WordPress plugin.

## Table of Contents

- [Running Tests](#running-tests)
  - [Mock Mode (Default)](#mock-mode-default)
  - [Live Mode](#live-mode)
  - [Live Group Membership Tests](#live-group-membership-tests)
  - [Full Live Tests](#full-live-tests)
- [Windows Middleware](#windows-middleware)
  - [Running Synchronization Tasks](#running-synchronization-tasks)
  - [Exporting Church Team Reports](#exporting-church-team-reports)
  - [Exporting VAYSF Forms from ChMeetings](#exporting-vaysf-forms-from-chmeetings)
  - [Processing Consent Forms](#processing-consent-forms)
  - [Checking the ChMeetings Forms API](#checking-the-chmeetings-forms-api)
  - [Investigating Consent 404s](#investigating-consent-404s)
  - [Season Reset (Year-End Archive and Field Clear)](#season-reset-year-end-archive-and-field-clear)
  - [Church Team Group Assignment](#church-team-group-assignment)
  - [Auditing Team Groups for Orphaned Members](#auditing-team-groups-for-orphaned-members)
  - [Clearing Seasonal Team Groups](#clearing-seasonal-team-groups)
  - [Inspecting a Single Person](#inspecting-a-single-person)
  - [Scheduled Syncs](#scheduled-syncs)
  - [Testing and Configuration](#testing-and-configuration)
- [WordPress Plugin](#wordpress-plugin)
  - [Admin Dashboard](#admin-dashboard)
  - [Managing Churches](#managing-churches)
  - [Managing Participants](#managing-participants)
  - [Managing Rosters](#managing-rosters)
  - [Handling Validation Issues](#handling-validation-issues)
  - [Pastor Approval Process](#pastor-approval-process)
- [ChMeetings Setup](#chmeetings-setup)
  - [Forms Configuration](#forms-configuration)
  - [Group Structure](#group-structure)
- [Complete Workflow](#complete-workflow)
  - [Before Sports Fest](#before-sports-fest)
  - [During Registration Period](#during-registration-period)
  - [Final Preparations](#final-preparations)
  - [After Sports Fest](#after-sports-fest)

## Running Tests

The middleware ships with a pytest-based test suite covering all connectors and sync logic. Tests run in two modes: **mock** (fast, no credentials) and **live** (hits real APIs).

All commands below assume you are in the `vaysf/middleware/` directory.

### Environment Variables for Testing

| Variable | Default | Description |
|----------|---------|-------------|
| `LIVE_TEST` | `false` | Set to `true` to run all tests against live APIs |
| `LIVE_MUTATION_TESTS` | `false` | Set to `true` to allow tests that write to real ChMeetings or WordPress data |
| `FULL_LIVE_TEST` | `false` | Set to `true` to also run the full participant sync (~570 people, takes several minutes) |
| `CHM_TEST_GROUP_ID` | _(none)_ | ChMeetings group ID for live group membership round-trip tests |
| `CHM_TEST_PERSON_ID` | _(none)_ | ChMeetings person ID for live group membership round-trip tests |

### Mock Mode (Default)

No credentials required. All external API calls are intercepted by mock objects.

```bash
pytest tests/ -v
```

Expected result: `27 passed, 5 skipped` (skipped tests require live mode).

### Live Mode

Requires valid `.env` with `CHM_API_URL`, `CHM_API_KEY`, `WP_URL`, and `WP_API_KEY`.

Important: `LIVE_TEST=true` targets real ChMeetings and WordPress systems. Pytest prints a large startup warning banner in this mode. Tests that write data are skipped unless `LIVE_MUTATION_TESTS=true` is also set.

**Windows CMD:**
```cmd
set LIVE_TEST=true && pytest tests/ -v -s
```

**Windows PowerShell:**
```powershell
$env:LIVE_TEST="true"; pytest tests/ -v -s
```

Expected result: most tests pass; `test_sync_participants` is skipped unless `FULL_LIVE_TEST=true` is also set.

### Live Group Membership Tests

`test_add_person_to_group` and `test_remove_person_from_group` perform a self-cleaning round-trip: add a person to a group, confirm they appear in `get_group_people()`, then remove them and confirm they're gone. These tests are skipped unless `LIVE_TEST=true`, `LIVE_MUTATION_TESTS=true`, `CHM_TEST_GROUP_ID`, and `CHM_TEST_PERSON_ID` are all set.

**How to find the IDs:**
- **Group ID**: From the ChMeetings group URL - e.g., `?gid=999847` -> use `999847`
- **Person ID**: From a member's profile URL - e.g., `.../MemberDashboard/3692903` -> use `3692903`

**Windows CMD:**
```cmd
set LIVE_TEST=true
set LIVE_MUTATION_TESTS=true
set CHM_TEST_GROUP_ID=999847
set CHM_TEST_PERSON_ID=3692903
pytest tests/test_chmeetings_connector.py::test_add_person_to_group tests/test_chmeetings_connector.py::test_remove_person_from_group -v -s
```

**Warning:** Use a disposable test group/person. These tests write to the real system. If they crash mid-way the person may remain in the group and need to be removed manually.

### Full Live Tests

Includes `test_sync_participants`, which processes all registered participants and takes several minutes. This is a real write path into WordPress and therefore also requires `LIVE_MUTATION_TESTS=true`.

**Windows CMD:**
```cmd
set LIVE_TEST=true && set LIVE_MUTATION_TESTS=true && set FULL_LIVE_TEST=true && pytest tests/ -v -s
```

For details on what each API call does and how the response format changed in 2026, see [CHMEETINGS_API_MIGRATION.md](CHMEETINGS_API_MIGRATION.md).

---

## Windows Middleware

### Running Synchronization Tasks

The middleware provides several synchronization commands through the `main.py` script:

#### Full Synchronization

To run a complete synchronization of all data:

```bash
python main.py sync --type full
```

This will perform:
- Church synchronization from Excel
- Participant synchronization from ChMeetings
- Validation and roster creation
- Approval token generation
- Approval sync to ChMeetings

#### Churches Sync

To sync only church data from an Excel file:

```bash
python main.py sync-churches --file "data/Church Application Form.xlsx"
```

You can specify a different Excel file if needed:

```bash
python main.py sync-churches --file "path/to/your/excel/file.xlsx"
```

#### Participants Sync

To sync all participants:

```bash
python main.py sync --type participants
```

##### Sync Single Participant

To sync only one participant (for debugging or retries), provide their ChMeetings ID:

```bash
python main.py sync --type participants --chm-id 1234567
```

This will fetch and sync only the participant with ID 1234567 from ChMeetings. Note: The `--chm-id` option works only with `--type participants`.

##### Late Racquet Overrides

Late new racquet registrations are blocked after the inclusive early-bird deadline in `REGISTRATION_DEADLINE`. The cutoff now follows the same season date logic as athlete fee calculation:

- if the athlete already exists in WordPress, the middleware uses `sf_participants.created_at` as that athlete's season registration date
- if the athlete has not been synced into WordPress yet, the middleware uses the current sync date for that first create
- after a participant is first seen late, later re-syncs stay blocked unless you add an explicit override
- the middleware interprets WordPress `created_at` in `WORDPRESS_CREATED_AT_TIMEZONE` and converts it into `BUSINESS_TIMEZONE` before comparing it to the deadline; keep these two `.env` values aligned with your WordPress server and your Sports Fest business timezone

For rare approved exceptions, create an ignored local file such as
`middleware/data/late_racquet_overrides.local.json`, set
`LATE_RACQUET_OVERRIDES_FILE=data/late_racquet_overrides.local.json` in
`middleware/.env`, and add the athlete's ChMeetings ID:

```json
{
  "3633885": {
    "enabled": true,
    "sports": ["Badminton"],
    "approved_by": "Bumble / A. Loc",
    "reason": "Late men's doubles exception"
  }
}
```

- use the ChMeetings ID as the JSON key
- omit `sports` or leave it empty to allow all racquet sports for that athlete
- keep this file for one-off approved exceptions only; normal late racquet registrations should remain blocked
- do not commit real override entries; the repo is public and the override file
  can contain ChMeetings IDs and approval notes

After saving the file, rerun a targeted participant sync:

```bash
python main.py sync --type participants --chm-id 3633885
```

##### Canonical Person Aliases

When an operator has confirmed that one ChMeetings person ID is a duplicate of
another, put the stale-to-canonical mapping in the git-ignored local file
`middleware/data/person_aliases.local.json`. That is the default location; an
`.env` written before this feature needs no new line. `PERSON_ALIASES_FILE` in
`.env` overrides it, and a relative value is resolved against the `middleware/`
folder, not the folder the command was started from. Never put real entries in
the tracked `data/person_aliases.json`: it is only an example of the format and
is not read.

Every load logs where it looked and what it found, for example
`[VAY SM] Loaded 3 person alias(es) from <path>` or
`[VAY SM] Loaded 0 person aliases (file not found at <path>)`. Check that line
on the first run on any new machine: the file is not in git, so it does not
travel with a clone.

```json
{
  "3634002": {
    "canonical_chm_id": "3633885",
    "reason": "duplicate registration",
    "confirmed_by": "Bumble",
    "confirmed_on": "2026-07-20"
  }
}
```

###### Finding Duplicates to Alias (`find-duplicates`)

You do not have to spot duplicates by eye. `find-duplicates` compares every
live WordPress participant with every other one and writes a workbook of pairs
that look like one person, each with an alias entry ready to paste:

```bash
python main.py find-duplicates
python main.py find-duplicates --output "data/duplicates_review.xlsx"
```

**It proposes; it never merges.** The command reads WordPress participants and
rosters. It does not contact ChMeetings, makes no WordPress change, and never
edits the alias file. The only thing it writes is
`data/duplicate_participants.xlsx` (git-ignored, overwritten on each run).

What is compared: rows whose status is `merged`, rows whose ChMeetings ID is
already a key in the alias file, and rows without a numeric ChMeetings ID are
skipped. Every other pair is scored with the same rule
`investigate-consent-404s` uses — birthdate 33, email 27, phone 24, name 16 —
except that names are compared without diacritics, so `Ngọc Lê` and `Ngoc Le`
count as the same name. The workbook always shows names as registered.

The workbook has three sheets:

- **Proposals** — pairs offered as a merge.
  - `Strength` is `strong` (score 49 or more *and* a matching birthdate or
    name) or `possible` (a matching name plus one shared contact).
  - `Canonical ...` / `Stale ...` columns show both rows. The canonical row is
    picked from WordPress data only: approved, then has rosters, then most
    recent update. `Canonical Pick Basis` says which rule decided.
  - `Review Notes` lists what to check: names that differ, names that match
    only without diacritics, differing birthdates or churches, a phone or email
    shared by several participants, consent on file for the stale row only.
  - `Alias Map Snippet` is one alias entry on one line.
- **Not Proposed** — pairs that share contact details but are not offered as a
  merge, with the reason. A shared phone and email with no matching birthdate
  or name is what siblings and a parent registering several children look like,
  so those pairs never get a snippet. Neither does a pair with different names
  *and* different recorded genders (brother/sister twins). A pair with the same
  name and different genders is on `Proposals` instead: that is usually a gender
  typed wrong on one registration. Its `Review Notes` say so; fix the gender in
  ChMeetings before applying the alias.
- **How To Use** — these steps, inside the workbook.

To act on a proposal:

1. Decide whether the two rows are one person. A pair with different names but
   the same birthdate, phone and email can be one person under two names; it can
   also be twins. The data cannot tell those apart.
2. Check the direction. The canonical ID must be the record that is still live
   in ChMeetings, and `find-duplicates` does not look there. `apply-aliases`
   does: it looks up every canonical ID in ChMeetings and skips an entry whose
   canonical ID is not found (see below), so a reversed entry is caught before
   anything is written. Looking first is still quicker than pasting, running
   and fixing:

   ```bash
   python main.py inspect-person --chm-id <CANONICAL_ID>
   python main.py inspect-person --chm-id <STALE_ID>
   ```

   If the proposed canonical ID is the one that returns 404, swap the two IDs
   in the entry before saving it.
3. Paste the snippet inside the outer `{ }` of
   `data/person_aliases.local.json`, with a comma between entries, and fill in
   `confirmed_by` and `confirmed_on`. A stale ID may be listed only once; the
   loader rejects a repeat.
4. Run `python main.py apply-aliases`, review its audit workbook, then run
   `python main.py apply-aliases --execute` (below).
5. If `Review Notes` said consent is on file for the stale row only, rerun
   `check-consent` afterwards so the signed form is credited to the canonical
   person. A confirmed merge does not require a new guardian signature.

If the alias file exists but will not parse, `find-duplicates` stops without
reading WordPress: it cannot tell which IDs you have already aliased.

###### Duplicate Warnings in Scoresheets, Badges and the Export

Three commands watch for a duplicate that has no alias yet and say so in the
log. They only warn: **every row is still printed or exported exactly as it
would have been**, in the same order, so paper matches data.

| Command | Warns when |
|---|---|
| `generate-scoresheets` | two rows on one team's roster (per event) have the same name and birthdate |
| `generate-badges` | two approved athletes of one church have the same name and birthdate |
| `export-church-teams` | two people in one church's export have the same name and birthdate |

The line looks like this and names both ChMeetings IDs (no name or birthdate is
written to the log):

```text
[VAY SM] Possible duplicate person in Basketball score sheets, team RPC: ChMeetings IDs 3633885 and 3634002 have the same name and birthdate. Both rows were kept; the output was not changed. Run 'python main.py find-duplicates' to review the pair.
```

"Same name" is the `find-duplicates` comparison, so `Ngọc Lê` and `Ngoc Le`
match; the two rows must be under two different ChMeetings IDs. Twins (same
birthdate, different names) and two people who share a name but not a birthdate
do not trigger it. A pair the alias file already resolves is not reported.

`generate-scoresheets` reads birthdates from the `Contacts-Status` tab of the
same `Church_Team_Status_ALL` workbook it takes rosters from (the `Roster` tab
has none). If that tab is missing, the log says the check was skipped.

To clear a warning, follow "Finding Duplicates to Alias" above, then regenerate
the output.

###### Applying Aliases (`apply-aliases`)

Preview the WordPress cleanup first. This makes no API changes. Every run,
preview or `--execute`, writes its own workbook
`data/alias_reconciliation_<YYYYMMDD_HHMMSS>_audit.xlsx` and never overwrites an
earlier one, so the report from the `--execute` run is still there after you
rerun to confirm:

```bash
python main.py apply-aliases
```

**The canonical ID is checked in ChMeetings first.** Before an entry is
reported on or applied — in the preview and with `--execute` alike —
`apply-aliases` looks up the entry's canonical ID in ChMeetings (one read per
canonical ID; nothing is written to ChMeetings). The audit workbook's
`Canonical In ChMeetings` column shows the answer:

| `Canonical In ChMeetings` | `Outcome` | What happens |
|---|---|---|
| `yes` | as before (`would_reconcile`, `reconciled`, …) | The entry proceeds. |
| `not found` | `canonical_not_in_chmeetings` | Skipped; nothing written. The entry is probably reversed: the stale ID may be the live one. Run `inspect-person` on both IDs, fix the alias file, rerun. |
| `could not verify` | `canonical_unverified` | Skipped; nothing written. ChMeetings could not be reached, or returned an error. Rerun; the entry is not applied until the lookup succeeds. |

A skipped entry also has its reason in `Skipped Because`, makes the command
exit non-zero, and does not stop the other entries. "Not found" means the VAY
SM key cannot see that person: deleted, merged away, or moved to another
ChMeetings tenant. Each lookup is logged with a `request_id` that is also in
the workbook's `ChM Check Request ID` column. This check is why a wrong
direction no longer reaches WordPress; `inspect-person` remains the way to see
*which* ID is live when an entry is skipped.

**Precondition for the first `--execute`: the new plugin is live on the site.**
The guards that keep a `merged` row retired (pastor email link, "Resend Email",
statistics and the public participants list) ship in plugin **1.1.15**. Install
`plugins/vaysf.zip` and confirm the Plugins screen in WordPress shows version
1.1.15 or later *before* running `apply-aliases --execute` for the first time.
On an older plugin, a pastor's old email link or the admin resend button can
set a tombstoned participant back to `approved`.

After reviewing the audit, retire the stale participant, approval, roster, and
open validation-issue rows:

```bash
python main.py apply-aliases --execute
```

Keep the alias permanently so future participant syncs resolve the stale ID
before fetching ChMeetings.

Read the `Approval Mismatch` column before closing the workbook. `yes` means the
stale row was pastor-approved and the canonical row is not: the approval is not
carried over, so that athlete needs a new pastor approval. On a later run the
stale row already reads `merged`; the column then says `possible` when its old
approval row still records a pastor decision date (set for a denial as well as
an approval) and the canonical row is still not approved.

**Reversing an alias.** A tombstone is reversible, but only by hand: no command
un-merges a row, and sync refuses to touch a `merged` row on its own (it logs a
`[VAY SM]` warning and counts the participant as an error). `apply-aliases` also
refuses to act when the *canonical* row is itself `merged` (outcome
`canonical_is_merged`, nothing written, non-zero exit) — that is what you see if
you flip an already-executed entry from `A → B` to `B → A`. To undo an executed
alias `A → B` and bring row A back:

1. Remove the `A` entry from the alias file. Do not add the reversed entry yet.
2. Restore A's participant row and its approval row from `merged` to `pending`.
   From `middleware/`, in interactive Python (IDs come from the audit workbook):

   ```python
   from wordpress.frontend_connector import WordPressConnector
   with WordPressConnector() as wp:
       wp.update_participant(<A_wp_participant_id>, {"approval_status": "pending"})
       for approval in wp.get_approvals(params={"participant_id": <A_wp_participant_id>}):
           wp.update_approval(approval["approval_id"], {"approval_status": "pending"})
   ```

3. Run `python main.py sync --type participants --chm-id <A>`. This recomputes
   A's status and recreates its rosters; validation issues reopen on the next
   `sync --type validation`.
4. The pastor approval is **not** restored. Once A reaches `pending_approval`,
   use "Resend Email" on the Approvals admin page so the pastor gets a fresh
   link, then regenerate A's badge after approval.
5. Only if B is the real duplicate: now add `B → A` to the alias file and run
   `apply-aliases`, review the audit, then `apply-aliases --execute`.

**If the alias file is malformed.** A missing alias file is normal and simply
means no aliases are configured. An *existing* file that will not parse is
treated as operator error and fails closed, because identity data cannot be
guessed — silently continuing would let sync recreate a person you had already
retired. Specifically:

- `apply-aliases` and participant sync (`sync --type participants`) refuse to
  run and report the file path and the parse problem.
- `sync --type full` validates the alias map **before performing any sub-step**,
  so a bad file cannot leave the season half-synced with churches written and
  participants not.
- Commands that do not consume the alias map remain available, including
  `sync-churches`, `export-church-teams`, and the scheduling commands.

Fix the file rather than removing the mapping.

The loader also rejects, with the same plain message: a stale ID listed twice
(JSON would otherwise keep only the last line), an ID that is not all digits,
and a file that is not UTF-8 (for example UTF-16 written by PowerShell `>`).
A UTF-8 byte-order mark is accepted.

The alias map is re-read at the start of every participant or full sync, so an
alias added between two scheduled runs takes effect on the next run. You do not
need to restart a long-running `python main.py schedule --daemon` process after
editing the file.

#### Approvals Sync

To sync approved participants to ChMeetings (adds them to the approved group via API):

```bash
python main.py sync --type approvals
```

By default, this uses the ChMeetings API to add approved participants directly to the designated group (configured via `APPROVED_GROUP_NAME` in `.env`). If the API approach is unavailable or you prefer the legacy Excel export workflow, use the `--excel-fallback` flag:

```bash
python main.py sync --type approvals --excel-fallback
```

The Excel fallback generates an import-ready file that can be manually imported into ChMeetings.

#### Validation

To run validation without other sync operations:

```bash
python main.py sync --type validation
```

This command recalculates non-individual validation issues from the current
WordPress participant/roster data. That includes both `TEAM` and `CHURCH`
issues. It does not pull fresh people from ChMeetings, does not change
approvals, and does not create rosters. It is primarily used to refresh
church-level roster warnings such as:

- non-member quota violations
- reciprocal doubles partner warnings
- ambiguous doubles partner-name warnings

It also performs a conservative self-heal for stale participant-scoped issues:
- if an open `INDIVIDUAL` WordPress validation issue points to a participant whose
  `chmeetings_id` now returns `404 Not Found` from ChMeetings, the issue is
  auto-resolved during validation sync
- this is meant for deleted/re-registered records, so old orphaned validation
  issues do not keep appearing in later church-team workbooks

### Exporting Church Team Reports

Generate Excel reports showing church teams, participants, and their registration/approval status:

```bash
python main.py export-church-teams
```

This will generate reports for all churches in the system, pulling data from both ChMeetings and WordPress.

To generate a report for a specific church:

```bash
python main.py export-church-teams --church-code ABC
```

Where `ABC` is the 3-letter church code.

By default, reports are saved to the export directory (`EXPORT_DIR`) configured in your `.env` file. You can override the output location for a specific run:

```bash
python main.py export-church-teams --output "path/to/custom/directory"
```

For normal church-rep sharing, set `EXPORT_DIR` in `middleware/.env` to your
shared Google Drive folder so `run-me.bat` and `export-church-teams` write the
reports there automatically. Example:

```env
EXPORT_DIR=G:\Shared drives\RP Google Drive\VAY\SportsFest\VAYSF-data
```

The Excel reports contain:
- List of all participants with their details
- Sports and formats they're registered for
- Approval status
- **Registration Date (WP)** - WordPress sports-fest registration timestamp (2026-MM-DD format)
- **Athlete Fee** per participant - deadline-based pricing:
  - $35 for sports athletes (primary or secondary sport) registered before 2026-05-16
  - $60 for sports athletes registered on/after 2026-05-16 (late registration fee)
  - $20 for Other Events only athletes (no deadline increase)
  - blank for Church Rep / VAY SM Staff (non-athletes)
- **Total Athlete Fees** per church on the Summary tab
- Any missing requirements or validation issues
- Summary statistics for the church

The generated workbook includes these operator-focused tabs:

- `Summary`: church-level counts for participants, approvals, open individual `ERROR`s, open TEAM `ERROR`s, and warnings
- `Contacts-Status`: participant directory plus open individual `ERROR` counts
- `Roster`: roster rows with `Open_TEAM_Issue_Count (WP)` and `Open_TEAM_Issue_Desc (WP)`
- `Multi-Sport-Matrix`: one row per participant with stable sport columns for conflict checks. Values are `Primary`, `Secondary`, `Other`, or blank. This tab is included in both all-church and single-church exports.
- `Validation-Issues`: one row per open WordPress validation issue, including `INDIVIDUAL`, `TEAM`, and `CHURCH` issues

The `Validation-Issues` tab is based on the current ChMeetings Team-group
snapshot. Open `INDIVIDUAL` issues tied only to older orphaned WordPress
participant records are filtered out so the workbook stays aligned with the
current participant list.

For doubles partner validation, the export intentionally reports a few
different cases:

- `missing_doubles_partner` (`INDIVIDUAL`, `ERROR`): the participant left the partner field blank
- `doubles_partner_unmatched` (`TEAM`, `WARNING`): a named partner was not reciprocally matched for that same church and event
- short-name ambiguity help: if someone typed a short partner name like `Janice`
  and there is one likely same-event full-name match, the warning can suggest
  `use full name, perhaps Janice Vu`
- reverse partner hint on missing-partner rows: if a participant left the
  partner field blank but one same-event player uniquely points back to them,
  the `Validation-Issues` tab can append a hint such as `perhaps Dean Nguyen
  listed you as partner`; this hint can be inferred from the current roster
  rows and, when needed, from existing TEAM partner-warning rows

#### Leveraging Church Export for Mass Resending Pastoral Approval Emails 
##### Dry run to see what would happen
python main.py export-church-teams --force-resend-pending --dry-run

##### Actually resend to pending participants
python main.py export-church-teams --force-resend-pending
python main.py export-church-teams --force-resend-validated1 (still under review - any Box 1-6)
python main.py export-church-teams --force-resend-validated2 (no review yet - no Box 1-6)

##### Resend to specific church
python main.py export-church-teams --church-code TLC --force-resend-pending

### Exporting VAYSF Forms from ChMeetings

ChMeetings does not currently expose these form-submission exports through the
public API. The `chrome_export_vaysf_forms.py` operator helper attaches to a
dedicated, already-authenticated Chrome session and exports both forms in
parallel:

- Consent Form
- Individual Application Form

This is a browser-based fallback for obtaining the source workbooks. It is not
part of the scheduled API synchronization path.

From Command Prompt, start a dedicated Chrome debugging profile:

```cmd
"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="S:\MyPrj\vay\vaysf\middleware\temp\chrome-profile"
```

Do not enable Chrome Sync for this profile. On the first run, sign in to the VAY
SM tenant at `https://vay.chmeetings.com/` and leave that Chrome window open.
The dedicated profile preserves the ChMeetings login between runs without
placing Chrome profile files in `middleware/data/`.

Install the middleware requirements if needed:

```cmd
cd /d S:\MyPrj\vay\vaysf\middleware
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Run both exports:

```cmd
cd /d S:\MyPrj\vay\vaysf\middleware
.venv\Scripts\python.exe chrome_export_vaysf_forms.py
```

The script opens two temporary tabs, starts both exports, waits up to 15 minutes
for each download, and then closes those tabs. It writes:

```text
middleware\data\consent_forms.xlsx
middleware\data\individual_application_forms.xlsx
```

Existing files with those names are replaced. Keep the debugging Chrome window
open until both `File saved to:` messages appear.

### Processing Consent Forms

Participants receive a link to the Consent Form in their registration confirmation email. Once the church rep has exported completed consent form responses from ChMeetings, the middleware can match each response to a participant record and automatically check the consent checklist box (Box 6) on their ChMeetings profile.

**Basic usage - process all churches:**

```bash
python main.py check-consent --file "data/consent_forms.xlsx"
```

**Dry run - preview matches and write audit file without updating ChMeetings:**

```bash
python main.py check-consent --file "data/consent_forms.xlsx" --dry-run
```

**Limit to one church:**

```bash
python main.py check-consent --file "data/consent_forms.xlsx" --church-code RPC
```

The command writes an audit workbook (`data/consent_check_audit.xlsx`) on every run, including both matched and unmatched rows so you can investigate any gaps.

> **Manual verification:** If a participant's consent form does not auto-link in ChMeetings (per ChMeetings ticket #11991 - linking only works when name and email match exactly), check the Forms section separately and connect the form manually before re-running `check-consent`.

### Checking the ChMeetings Forms API

`check-forms-api` is a read-only diagnostic for the Forms API that ChMeetings
published in December 2026. It shows whether our API key can use it. Nothing in
`daily-run.bat`, `check-consent` or `assign-groups` uses this API or this command.

Run the steps in order. Each one makes live ChMeetings reads. `<ORG_ID>` is the
ID of the VAY SM organization, the `id` that ChMeetings returns from
`GET /api/v1/organizations`. Confirm it separately, and do not commit it.

```bash
# 1. Can the key list forms? Reads no submissions. Note the ID of the form.
python main.py check-forms-api --org-id <ORG_ID>

# 2. Can it read one form's fields and all its submissions?
python main.py check-forms-api --org-id <ORG_ID> --form-id <FORM_ID>

# 3. Optional: compare counts with a fresh Excel export of the same form
python main.py check-forms-api --org-id <ORG_ID> --form-id <FORM_ID> --compare-file "data/consent_forms.xlsx"
```

- It prints form names, field names and counts. It does not print answers or
  people's names, download submitted files, or write a report.
- If ChMeetings answers for another organization, or does not say which one,
  the command stops without using the data.
- `--compare-file` must be a file on this computer, not a web address.
- The read is not a snapshot. If one submission is added and another removed
  while it runs, the total stays the same and the change can go unnoticed.
- A refused, failed or partial read stops the command with an error and exit
  code 1. It is never reported as zero submissions. The Excel file is opened
  only after the API read has completed.
- Step 3 compares the number of rows and how many are filled in for each field.
  It does **not** compare the answers themselves. Any difference gives exit code
  1; first check that the export is current. Fields without one matching column
  are listed as not compared. Expect that for the Name field, which the export
  splits into First Name and Last Name.

> **Not proof of consent:** ChMeetings does not return signature fields. A
> submission found by this command does not show that the form was signed.

### Investigating Consent 404s

If `check-consent` reports `api_error` rows like `Could not retrieve ChMeetings person ... while processing consent row ...`, use the investigation command to turn those stale IDs into a review workbook:

```bash
python main.py investigate-consent-404s
```

This command:
- reads the newest `middleware/logs/sportsfest_YYYYMMDD.log` by default
- extracts each consent-row `404` case
- loads current WordPress participants and current live ChMeetings people
- looks for likely re-registrations under a new ChMeetings ID using exact matches on email, phone, birthdate, and full name
- writes `data/consent_404_investigation.xlsx` with:
  - `Cases` sheet: one row per stale ID, including the likely outcome (`likely_reregistered_synced`, `likely_reregistered_not_synced`, `likely_deleted_or_removed`, etc.)
  - `Candidates` sheet: every matching replacement candidate from WordPress or ChMeetings, with score and match basis

To target a specific log file:

```bash
python main.py investigate-consent-404s --log-file "logs/sportsfest_20260519.log"
```

You can also run the helper batch file from `middleware/`:

```bash
run-consent-404-investigation.bat
run-consent-404-investigation.bat --log-file "S:\MyDownloads\Screenpresso\sportsfest_20260519.log"
```

Use this workflow to separate:
- athletes who were probably re-registered under a new ChMeetings ID
- athletes who may still exist in ChMeetings but have not been re-synced into WordPress yet
- athletes whose old record was likely deleted or removed with no current replacement found

### Season Reset (Year-End Archive and Field Clear)

Before each new registration period opens, all Sports Fest custom fields on
every VAY-SM member's ChMeetings profile must be archived and cleared.  The
`reset-season` command handles this automatically.

**Prerequisites**

- Set `VAYSM_GROUP_ID` in your `.env` file to the ChMeetings group ID for
  the VAY-SM member group.
- Ensure `CHM_API_KEY` and `WP_API_KEY` are configured so the middleware can
  reach both ChMeetings and WordPress.

**Commands**

```bash
# Dry run - show what would be archived and reset, make no changes
python main.py reset-season --year 2025 --dry-run

# Archive 2025 data as ChMeetings profile notes, then clear all custom fields
python main.py reset-season --year 2025

# Archive only - write notes but do not clear fields
python main.py reset-season --year 2025 --archive-only

# Reset only - clear fields without writing archive notes
python main.py reset-season --year 2025 --reset-only

# Test against a single person before running on the full group
python main.py reset-season --year 2025 --person-id <PERSON_ID>
python main.py reset-season --year 2025 --person-id <PERSON_ID> --dry-run

# Diagnostic: probe what the PUT endpoint accepts (DESTRUCTIVE: disposable test person only)
python main.py reset-season --year 2025 --probe --person-id <DISPOSABLE_TEST_PERSON_ID>
```

`--probe` sends clearing values: P3 to P6 clear Sports Fest fields, P5 clears
all of them, and no archive note is written first. Run it only on a fictional
profile created for the test, kept out of every `Team XXX` group; see
[SEASON_TRANSITION.md](SEASON_TRANSITION.md) Phase 0, live checklist step 5.

### Generating Athlete Badges

Render a printable/displayable photo-ID badge (PNG, 1080×1920 portrait) for
each approved athlete. The badge shows the athlete's photo, name, church,
sport(s), and athlete ID, with a reserved QR-code slot. Staff and church reps
use it for visual identity verification before games (Issue #77).

By default this is still a local-render workflow: badges are written under
`EXPORT_DIR/<church-code>/badges/` so each church's folder can be shared from
Google Drive. Add `--upload` when the generated PNGs should also be hosted by
WordPress under `wp-content/uploads/vaysf/badges/`. With the standard
production export directory, an RPC badge path looks like:

```text
G:\Shared drives\RP Google Drive\VAY\SportsFest\VAYSF-data\RPC\badges\RPC_3139537_ab12cd34.png
```

WordPress hosting is handled by the plugin's authenticated
`POST /wp-json/vaysf/v1/badges` endpoint. ChMeetings `<img>` write-back remains
a deliberate follow-up; the QR carries the same ChMeetings person ID payload
confirmed by mobile scan testing during badge review.

Set a private, stable filename salt in `middleware/.env` before running the
command. It must be at least 16 characters:

```dotenv
BADGE_FILENAME_SALT=replace-with-a-private-random-value
```

```bash
# Render badges for all approved athletes
python main.py generate-badges

# Preview who would be rendered without writing any files
python main.py generate-badges --dry-run

# Preview local render + WordPress hosting without writing or uploading
python main.py generate-badges --dry-run --upload

# Render locally and upload/rewrite the public WordPress badge PNGs
python main.py generate-badges --force --upload

# Limit to a single church
python main.py generate-badges --church-code RPC

# Render a single athlete by ChMeetings ID (for spot-checking layout)
python main.py generate-badges --chm-id 3139537

# Re-render even when the content fingerprint says a badge is current
python main.py generate-badges --force

# Write directly to a custom flat output directory for scratch reviews
python main.py generate-badges --output "path/to/badges"
```

Only participants with `approval_status == "approved"` and a valid
`chmeetings_id` get a badge. A badge existing means the athlete is eligible.
Payment status is intentionally **not** an eligibility filter in the current
real-world workflow because reliable payment information is not available yet;
pastor approval is the operative signal.

Athlete text (name, church, sport) is read from WordPress; the profile photo is
pulled from the ChMeetings person record, falling back to an
initials-on-colour placeholder when no usable photo exists, so missing photos
are obvious to staff at review. The production template owns the upper event
artwork/title area, and the renderer adds dark-mode identity, QR, and event
cards in the lower safe zone. The lower card content uses bold light text for
readability on the dark surfaces. If the athlete's ChMeetings Profile does not
have Box 2 consent checked (`Consent Form Signed by Self or Parents`), the
athlete-name card turns red while keeping the name text white for scanner-line
review, and the QR card prints a small black `Consent Form Needed` tag. Athletes
under 18 by the same event-date age calculation used in church exports also get
a small black `Minor` tag under the QR code. Each PNG has a SHA-256 render
fingerprint, so name, sport, consent status, minor status, photo, template,
font, or layout changes regenerate the badge automatically. `--force` remains
available for manual rebuilds.

**Fonts:** the Windows deployment uses Arial/Consolas fallbacks with Vietnamese
coverage; Linux uses Liberation/DejaVu. Optional Inter and JetBrains Mono files
can be placed in `middleware/fonts/` for branding consistency (see
`fonts/README.md`). The generator fails rather than emit unreadable missing
glyphs when no supported scalable font exists. The old placeholder generator
remains available at `python templates/build_placeholder.py` for development
fallbacks, but production badges should use the committed branded
`templates/badge_template.png`.

### Church Team Group Assignment

Use the assignment command to add people with a Church Team code into their
matching `Team XXX` group directly via the ChMeetings API:

```bash
python main.py assign-groups
```

Preview the changes without making API calls:

```bash
python main.py assign-groups --dry-run
```

This command writes an audit workbook to `data/church_team_assignments.xlsx`
on every run.

### Clearing Seasonal Team Groups

Use the clearing command during season transition to remove current members
from `Team XXX` groups without deleting the groups themselves.

Preview one church first:

```bash
python main.py clear-team-groups --church-code RPC --dry-run
```

Then execute for that church:

```bash
python main.py clear-team-groups --church-code RPC --execute
```

When ready, preview all team groups:

```bash
python main.py clear-team-groups --dry-run
```

Then execute for all team groups:

```bash
python main.py clear-team-groups --execute
```

Notes:
- Only groups matching the `TEAM_PREFIX` pattern (for example `Team RPC`) are targeted.
- Approved, staff, and volunteer groups are never touched by this command.
- Empty groups are treated as a clean no-op.
- Orphaned membership rows that return DELETE `404` are logged as `already absent` and do not fail the run.
- The audit workbook is written to `data/team_group_clearing_audit.xlsx`.
- Group Leaders remain assigned to the group after members are cleared; that is expected.

### Inspecting One ChMeetings Person ID

Use this command when you need to debug one ChMeetings ID without running a
full participant sync:

```bash
python main.py inspect-person --chm-id 3628898
```

This command:
- fetches the raw ChMeetings person record if it still exists
- reports a clean `404 Not Found` if the ChMeetings record is gone
- looks for any matching WordPress participant with the same `chmeetings_id`
- prints any matching WordPress participant, roster, approval, and validation-issue data

This is useful when a Team-group membership looks stale and you need to confirm
whether the person still exists in ChMeetings, WordPress, both, or neither.

It is also the first diagnostic for approval-sync `404` errors. ChMeetings
profile merges retire the old person ID but can leave a WordPress participant
and unsynced approval pointing at it. If the current participant export contains
an exact identity match under a different live ChMeetings ID, classify the old
ID as a stale merge reference rather than an API outage. Compare the old and
replacement WordPress approval records before cleanup; differing approval or
`synced_to_chmeetings` values require reconciliation.

### Auditing Team Groups for Orphaned IDs

Use this command when `export-church-teams` or `sync --type participants`
reports Team-group members whose ChMeetings person records return `404`:

```bash
python main.py audit-team-groups --church-code GAC
```

To audit all Team groups:

```bash
python main.py audit-team-groups
```

This command:
- reads the current memberships in each `Team XXX` group
- checks each membership ID with `GET /people/{id}`
- flags rows as orphaned when the Team-group membership exists but the person record is gone
- looks for any matching WordPress participant with the same `chmeetings_id`
- writes the audit workbook to `data/team_group_orphan_audit.xlsx`

This is the safest way to confirm stale Team-group memberships before manually
cleaning them up in ChMeetings.

**Recommended run order**

Before running on the full VAY-SM group, test with a single person and a small
church team first:

```bash
# 1. Probe - verify the PUT endpoint accepts clearing values (should all pass).
#    DESTRUCTIVE and writes no archive note: use a disposable test person only.
python main.py reset-season --year 2025 --probe --person-id <DISPOSABLE_TEST_PERSON_ID>

# 2. Single person - confirm archive note and field clear look correct
python main.py reset-season --year 2025 --person-id <any_person_id>

# 3. Small group - set VAYSM_GROUP_ID to a small church team group ID
set VAYSM_GROUP_ID=<small_group_id>
python main.py reset-season --year 2025 --dry-run
python main.py reset-season --year 2025

# 4. Full run - restore VAYSM_GROUP_ID to the real VAY-SM group
set VAYSM_GROUP_ID=<vaysm_group_id>
python main.py reset-season --year 2025
```

**What the command does**

1. **Fetches** all members of the VAY-SM ChMeetings group (`VAYSM_GROUP_ID`).
2. **Archive step** (skipped with `--reset-only`): for each member, reads their
   2025 participant record from WordPress (`sf_participants`) and writes a
   structured note to their ChMeetings profile, e.g.:

   > Sports Fest 2025 Archive - 2026-04-14 | Team: RPC | Primary: Badminton (Singles) | Secondary: Bible Challenge - Mixed Team | Member: Yes | Pastor Approved: approved | Checklist: 1[Y] 2[Y] 3[Y] 4[Y] 5[Y] 6[N]

   Archive notes are idempotent - re-running will not create duplicate notes.

3. **Reset step** (skipped with `--archive-only`): calls
   `PUT /api/v1/people/{id}` to clear all Sports Fest and Church Rep
   Verification custom fields (dropdowns -> `null`, checkboxes -> `[]`,
   text fields -> `null`). The full person profile is included in the
   request to preserve standard fields (email, mobile, birthdate, etc.)
   that would otherwise be wiped by the PUT full-replace semantics.

**Fields cleared**

Sports Fest section (section 116139): My role is, Church Team, Church
membership question, Primary Sport, Primary Racquet Format, Primary Racquet
Partner, Secondary Sport, Secondary Racquet Format, Secondary Racquet Partner,
Other Events, Age Verification, Parent/Guardian name/email/phone, Additional
Info.

Church Rep Verification section (section 116188): Completion Check List,
Notes on Progress.

**Timing**

Run this command **before the new Individual Participant Application Form goes
live** — typically at or before the Church Registration Deadline for the
upcoming year.

### Church Group Assignment Export

Assign participants to their church team groups in ChMeetings directly via API:

```bash
# Preview who would be assigned (no API calls made)
python main.py assign-groups --dry-run

# Live: assign unassigned participants to their Team groups
python main.py assign-groups

# Limit the run to the current-season Individual Application export
python main.py assign-groups --file "data/individual_application_forms.xlsx" --dry-run

# Audit current-season form rows against ChMeetings People records
python main.py audit-form-people --file "data/individual_application_forms.xlsx"
```

This command:
- Scans ChMeetings for participants with a "Church Team" additional field who are not yet in their `Team [Code]` group
- Calls `add_person_to_group()` directly for each unassigned participant - no Excel import step required
- Writes `data/church_team_assignments.xlsx` as an audit log (in both live and dry-run modes); the `Outcome` column shows `added`, `failed`, `missing_group`, or `dry_run` per person
- When `--file` is provided, also writes `data/form_people_audit.xlsx` and warns about Individual Application rows that do not match any visible ChMeetings People record
- Logs a warning and skips any church code that has no matching group in ChMeetings (e.g. `Team OTHER` if that group doesn't exist)
- Safe to re-run - participants already in their group are detected during identification and skipped

> **Current-season filter:** When `--file` is provided, only registrants present in that Individual Application export are considered for assignment; this is useful after a season reset when older ChMeetings people still retain stale church-team values.

> **Missing People audit:** `audit-form-people` is diagnostic only. It does not create ChMeetings People records; it identifies form submissions that cannot be assigned to Team groups because the API has no matching person ID.

#### Creating missing People: `repair-form-people`

```bash
python main.py repair-form-people --file "data/individual_application_forms.xlsx" --dry-run
python main.py repair-form-people --file "data/individual_application_forms.xlsx" --execute
```

`repair-form-people` re-checks each form row against live ChMeetings People and creates the ones still missing, then adds them to their `Team [Code]` group; it writes `data/form_people_repair.xlsx` in both modes. Before it creates anyone (dry run included), it also compares every row it would create with the WordPress participants that `apply-aliases` has retired (`merged`), so a retired person is not recreated under a new ChMeetings ID. A row that matches one by birthdate or name plus another field is reported as `blocked_merged_identity`: nothing is created and no group is changed, and `Outcome Detail` names the merged WordPress `participant_id`, its ChMeetings ID and the match basis. **What to do next:** decide whether the row is the merged person. If it is, add an alias entry for that ID (see `find-duplicates` and `apply-aliases`) instead of creating anyone; if it is a different person, the blocker is a false positive and the row needs a look before the command is rerun by hand. A row that shares only an email and phone with a retired person (siblings often do) is created as usual, with a note in `Outcome Detail` naming the retired participant. If WordPress cannot be read, the whole run is refused and nothing is created; fix the connection and rerun.

> **Note:** Close `church_team_assignments.xlsx` in Excel before running, or you will see a warning that the audit file could not be written (the API calls still complete successfully).
After assigning participants to their Team groups, run the approval sync to add approved participants to the `2025 Sports Fest` group:

```bash
python main.py sync --type approvals
```

### Auditing Team Groups for Orphaned Members

Over time, ChMeetings group memberships can contain person IDs that no longer resolve to a live person record (deleted or merged accounts). The `audit-team-groups` command identifies these orphaned IDs so you can clean them up.

**Audit all Team groups (review only - no changes):**

```bash
python main.py audit-team-groups
```

**Audit a single church team:**

```bash
python main.py audit-team-groups --church-code GAC
```

The command writes an audit workbook to `data/team_group_orphan_audit.xlsx` listing every orphaned ID, the group it was found in, and lookup status.

**Remove orphaned memberships from ChMeetings:**

```bash
python main.py audit-team-groups --remove-orphans
```

Run the plain audit first to review the workbook, then re-run with `--remove-orphans` to delete the stale memberships. The flag combines with `--church-code` for targeted cleanup:

```bash
python main.py audit-team-groups --church-code GAC --remove-orphans
```

The summary log will confirm how many were removed (e.g., `Removed: 21/21 orphaned membership(s).`). After cleanup, future `export-church-teams` runs will no longer log 404 warnings for those IDs.

> During `export-church-teams`, orphaned IDs are silently skipped and a summary warning is logged per church (e.g., `Team GAC: skipped 10 orphaned member IDs - [...]`). Run `audit-team-groups` after seeing those warnings to get the full list, then use `--remove-orphans` to clean up.

### Inspecting a Single Person

For debugging, you can pull the full ChMeetings profile and any matching WordPress participant record for one person by their ChMeetings ID:

```bash
python main.py inspect-person --chm-id 3139537
```

This prints all standard and custom fields from ChMeetings alongside the WordPress approval status, validation issues, and roster entries - useful when a participant's data looks inconsistent between the two systems.

### Scheduled Syncs

For automatic synchronization at regular intervals:

```bash
# Run sync every 60 minutes
python main.py schedule --interval 60

# Run as a background process (daemon)
python main.py schedule --interval 60 --daemon
```

To set up as a Windows scheduled task:

1. Create a batch file (e.g., `run-sync.bat`):
   ```
   @echo off
   cd %USERPROFILE%\vaysf-middleware
   call venv\Scripts\activate
   python main.py sync --type full
   ```

2. Use Windows Task Scheduler to run this batch file at desired intervals.

### Testing and Configuration

#### Testing Connectivity

To test system connectivity:

```bash
# Test all connections
python main.py test --system all --test-type connectivity

# Test only WordPress connection
python main.py test --system wordpress --test-type connectivity

# Test only ChMeetings connection
python main.py test --system chmeetings --test-type connectivity
```

To test email functionality:

```bash
python main.py test --system wordpress --test-type email --test-email "test@example.com"
```

#### Inspecting ChMeetings API Fields

To inspect ChMeetings custom field definitions and verify that your configured field mappings match what the API returns:

```bash
python main.py test --system chmeetings --test-type api-inspect
```

This will:
- Retrieve all custom field definitions from ChMeetings via the `get_fields()` API
- Cross-reference each field in `CHM_FIELDS` (in `config.py`) against the live API response
- Report OK or MISSING for each expected field name

This is useful after ChMeetings updates or when setting up a new environment to ensure field names haven't changed.

#### Validating Configuration

Verify your configuration file by running:

```bash
python main.py config --validate
```

This will check that all required environment variables and settings are properly set and will report any issues.

## WordPress Plugin

### Admin Dashboard

After logging into WordPress admin, navigate to the Sports Fest menu in the sidebar to access:

- **Dashboard**: Overview of statistics and quick actions
- **Churches**: Church management and approval status
- **Participants**: Participant management and approval status
- **Rosters**: Sport roster management
- **Approvals**: Pastor approval token management
- **Validation**: Validation issue tracking and resolution
- **Settings**: System configuration

### WordPress Sports Fest Roles

The plugin registers restricted WordPress roles for Sports Fest operations:

- **Sports Fest Admin** (`sf2025_admin`) - full Sports Fest administration.
- **Sports Fest Manager** (`sf2025_manager`) - read/write Sports Fest operations.
- **Sports Fest Viewer** (`sf2025_viewer`) - read-only Sports Fest access.
- **Sports Fest Coordinator** (`sf2025_coordinator`) - event-day result submission.

The internal capability names intentionally keep the older `sf2025_` prefix for
the 2026 release. Renaming role or capability slugs immediately before Sports
Fest would create avoidable migration risk.

For event-day score entry, create an individual WordPress account for each sport
coordinator and assign the **Sports Fest Coordinator** role. This role grants
normal WordPress login access plus `sf2025_submit_results`, but not broad
Sports Fest wp-admin access or `sf2025_write`. Per-sport authorization is
handled separately by the result-entry workflow so a coordinator can be limited
to only the sports they oversee.

Coordinator sport authorization is schedule-driven. The selectable sports/events
should come from the distinct `event` values in the currently published
`sf_schedules` rows, not from a hard-coded WordPress list. This keeps annual
Sports Fest changes safe: if Soccer is renamed, removed, or replaced by a new
sport, the coordinator options follow the schedule published by the middleware.
ChMeetings remains the source of truth for coordinator identity/contact data;
WordPress stores event-day access and authorized schedule events in user meta.

To configure a coordinator after the approved schedule has been published:

1. In WordPress, go to **Users** and open the coordinator account.
2. Assign the **Sports Fest Coordinator** role if it is not already assigned.
3. In **Sports Fest Result Authorization**, select the published schedule
   events this person may submit scores for.
4. Click **Update User**.

The checkbox list is empty until a schedule has been published into
`sf_schedules`. If a future season changes the official events, republish the
schedule first and then review coordinator assignments; saved event names that
no longer appear in the current schedule are shown as stale authorization.

The same event authorization also scopes the WordPress **Bible Verses** editor.
Accounts with `sf2025_manage_bible_verses` can create, read, update, deactivate,
and delete verse rows only for their assigned published events, while Sports
Fest Admins, Sports Fest Managers, and WordPress Administrators can manage all
published events. Verse editor data is stored in the `vaysf_bible_verse_sets`
WordPress option and can be exported as JSON compatible with
`middleware/config/bible_verse_sets.json`. No revision history is kept for verse
edits or deletes.

### Generating Basketball And Volleyball Score Sheets

After the approved schedule artifacts have been created, generate the printable
basketball paper score sheets from the middleware directory:

```powershell
python main.py generate-scoresheets --sport basketball
```

To generate Volleyball score sheets for both MVB and WVB:

```powershell
python main.py generate-scoresheets --sport volleyball
```

By default the command reads `approved_schedule_input.json` and
`approved_schedule_output.json` from `EXPORT_DIR` (falling back to `DATA_DIR`)
and writes a combined PDF to `EXPORT_DIR/scoresheets`. To point at explicit
files:

```powershell
python main.py generate-scoresheets --sport basketball `
  --input "G:\Shared drives\RP Google Drive\VAY\SportsFest\VAYSF-data\approved_schedule_input.json" `
  --schedule-output "G:\Shared drives\RP Google Drive\VAY\SportsFest\VAYSF-data\approved_schedule_output.json" `
  --input-xlsx "G:\Shared drives\RP Google Drive\VAY\SportsFest\VAYSF-data\Church_Team_Status_ALL_2026-07-13.xlsx" `
  --score-entry-url "https://sportsfest.vayhub.us/coordinator-score-entry/"
```

Each basketball game renders as one letter-size PDF page with the committed VAY
Sports Ministry logo from `plugins/vaysf/assets/logo.png` in the upper-left
corner, the `game_key`, schedule/court, final-score boxes, referee blanks,
opening prayer verse, comments/signature lines, and a QR code that opens the
coordinator score-entry page for that stable `game_key`.

When `--input-xlsx` points to the current `Church_Team_Status_ALL` workbook, the
basketball roster tables include up to 15 athletes per team. Each row prints a
profile photo from the workbook's Excel `IMAGE()` formula when available, the
athlete name, age, a blank line for the referee to write the jersey number, and
five foul bubbles. If a team has more than 15 eligible athletes, the sheet prints
the first 15 and logs a truncation note on the page.

By default the QR URL uses `WP_URL` from `.env` and appends
`/coordinator-score-entry/?action=score&game_key=<game_key>`; use
`--score-entry-url` only when printing against a staging or alternate site. If no
roster workbook is available, the command still generates printable sheets with
blank roster lines.

Volleyball score sheets use the same schedule artifacts, logo, QR-code target,
and optional roster workbook. Each MVB/WVB game renders as one letter-size page
with two normal set lanes, an optional tiebreaker lane, referee blanks, opening
prayer verse, comments/signature lines, and compact roster blocks for up to 20
athletes per team. Volleyball roster rows include photo/name/age when available;
there are no jersey-number or foul columns.

### Coordinator Score Entry Dashboard

After the schedule is published and a coordinator has authorized events, the
coordinator can open:

```text
https://sportsfest.vayhub.us/coordinator-score-entry/
```

The page requires a normal WordPress login and `sf2025_submit_results`. It then
shows only the latest published, non-cancelled schedule rows whose `event`
matches the user's `vaysf_authorized_events` list.

The dashboard has three views:

- **Needs Results**: assigned games from today or earlier with no result row yet.
- **Submitted Today**: assigned games whose result was submitted or corrected by
  this user today.
- **Assigned Games**: all currently published games assigned to this coordinator.

For WordPress Administrators, **Sports Fest Admins**, and **Sports Fest
Managers**, **Submitted Today** shows all submitted/corrected results today
across the events visible to that account. For ordinary coordinators, it remains
limited to the results submitted by that coordinator account.

Use the **Event filter** dropdown above the tabs to show all assigned events or
one assigned event at a time. The filter governs the counts shown inside
**Needs Results**, **Submitted Today**, and **Assigned Games**. This is
especially useful for manager/admin accounts. WordPress Administrators,
**Sports Fest Admins**, and **Sports Fest Managers** automatically have all
published events available in this dashboard; ordinary coordinators are limited
to their `vaysf_authorized_events` assignments. The dropdown submits immediately
when the selection changes.

For simple two-team Basketball/Soccer-style games, coordinators can click
**Enter Score**, enter both team scores, certify the score, and submit. The
plugin writes the current row to `sf_results`, appends a history row to
`sf_result_revisions`, and marks the schedule row `reported`. If a score is
opened again, the button changes to **Edit Score** and the next save appends a
new revision without deleting the previous one.

Bible Challenge games use the same page with three score boxes, one for each
team in the scheduled match. The highest score is recorded as the winner; tied
highest scores preserve multiple winner keys for later review.

Bible Challenge score sheets load their scripture reference set from
`middleware/config/bible_verse_sets.json`. The active 2026 set is keyed as
`bc_2026`, locked to `bible-challenge`, and is intentionally stored outside the
PDF drawing code so future seasons or sports can add their own verse sets
without changing the renderer.

Volleyball Men and Women games use the same page with set-based entry. Set 1
and Set 2 are required for both teams. The tiebreaker row is optional for
preliminary/pool matches because Sports Fest house rules allow a 1-1 split
match. The form includes a **Strict rule** checkbox that requires a tiebreaker
winner when the first two sets split; this should be used for playoff-style
matches or any match where the referee requires one winner. The form does not
enforce a strict win-by-2 rule, so capped scores such as `25-24` or time-capped
scores such as `21-18` are allowed. The set-by-set scores are stored in the
result JSON. Split matches store no winner key; decided matches record the
winner from sets won.

The score form also accepts an optional **Score sheet scan** upload after the
numeric score fields. Accepted files are PDF, JPEG, and PNG up to 32 MB. The
score is saved first; if the scan upload fails, the score remains recorded and
the scan can be attached later by editing the same match. Uploaded scans are
stored in the protected `uploads/vaysf/result-scans/` area, linked to the
specific result revision in `sf_result_files`, and are never exposed through the
public schedule/results display.

After a scan is uploaded, authorized users see protected **View** and
**Download** links on the same score-entry form. WordPress Administrators,
**Sports Fest Admins**, and **Sports Fest Managers** can view all score-sheet
scans. Ordinary coordinators can view scans only for games they are authorized
to submit.

Racquet sport scoring and standings/advancement calculation are separate
event-day slices. Their games remain visible on the dashboard but the score form
button stays disabled until the matching sport-specific form exists.

Coordinators do not need to remember the URL. Any account with
`sf2025_submit_results` sees a **Sports Fest Score Entry** widget on the normal
WordPress Dashboard with an **Open Score Entry Dashboard** button. The same link
also appears on that user's WordPress Profile page.

### Public Live Schedule and Advancement Display

Two shortcodes show spectator-facing, read-only event-day information on any
public page — no login required:

```text
[vaysf_live_schedule event="Basketball" day="2026-07-18" venue="Small Gym" refresh="25"]
[vaysf_advancement event="Basketball" refresh="60"]
```

All attributes are optional. `refresh` is the auto-poll interval in seconds;
set it to `0` to disable auto-refresh and render a static table.

`[vaysf_live_schedule]` shows the currently published, non-cancelled schedule
in time order with the current status (`Scheduled`, `Reported`, `Official`, or
`Under Review`) and, once a coordinator has submitted a result, the score.
Scores never appear before a result exists. A GET-based filter form (sport,
day, church, and an "Upcoming games only" checkbox) sits above the table and
works without JavaScript; a small polling script re-fetches and reconciles the
full row set (adding/removing rows, not just patching status/score cells) for
spectators who leave the page open.

Checking "Upcoming games only" restricts the table to games with
`scheduled_time` between 60 minutes before the current site time and the end
of the current day (site timezone) — the 60-minute grace period keeps a
delayed or currently-running game from disappearing the moment its scheduled
start time passes, and the end-of-day cap keeps the view from spilling into
tomorrow's or later games. It overrides an embed's `lookback_minutes`
attribute (which has no upper bound) when checked. Unchecking it restores the
embed's configured behavior. The form also writes the visitor's sport/day/church/
upcoming-only selections to a first-party `vaysf_schedule_prefs` browser
cookie (JSON, 30-day expiry, `SameSite=Lax`) so a later visit to the same page
with no query string restores their last view. The cookie holds only filter
selections — no participant data, scores, or identifiers — and is functional/
preference-only, not analytics or cross-site tracking.

`[vaysf_advancement]` shows confirmed Semifinal/Final matchups: a game appears
here once an admin has filled in at least one team slot on that Semifinal/Final
schedule row after deciding the pool-play qualifiers (see
`docs/EVENT_DAY_RESULTS_WORKFLOW_RFC.md` §6.3). There is no separate
advancement-confirmation step beyond editing that schedule row.

Both shortcodes are backed by public, unauthenticated REST endpoints
(`GET /wp-json/vaysf/v1/public/schedule` and `GET /wp-json/vaysf/v1/public/advancement`,
matching the existing public insurance-link pattern) that exclude scoresheet
file paths, coordinator/submitter identities, internal notes, and revision
history.

**Not included yet:** a `[vaysf_standings]` shortcode and the RFC's
discrepancy-averaging display. Standings need per-sport rules configuration
that does not exist yet; discrepancy detection needs the submission flow to
distinguish an independent second report from an ordinary correction, which it
does not do today. Both are follow-up work.

### Managing Churches

The Churches page displays all participating churches with their details:

- **Add Church**: Manually add a church (usually done via sync)
- **Edit Church**: Update church details including pastor and rep info
- **View Participants**: Filter participants by church
- **Church Sync**: Trigger church sync from Excel

### Managing Participants

The Participants page shows all registered participants:

- **Filter Options**: Filter by church, approval status, or sport
- **Edit Participant**: Update participant details
- **View Approvals**: Check approval status
- **Participant Sync**: Trigger participant sync from ChMeetings

Church representatives can be identified by the "Church Rep" role in the system.

### Managing Rosters

The Rosters page manages sport roster entries:

- **Filter Options**: Filter by church, sport, or format
- **Add Roster Entry**: Manually add roster entry
- **Edit Roster Entry**: Update roster details
- **Delete Roster Entry**: Remove participant from a sport

### Handling Validation Issues

The Validation Issues page helps identify and resolve participant eligibility issues:

- **Filter Options**: Filter by church, severity, rule level, or sport
- **Severity Levels**: ERROR (blocks participation), WARNING (informational)
- **Resolution**: Mark issues as resolved once addressed
- **Bulk Actions**: Resolve or reopen multiple issues at once

Common validation issues include:
- Age restrictions (too young/old for a sport)
- Gender mismatches (wrong gender for gender-specific sports)
- Missing consent forms
- Missing profile photos
- Missing doubles partner names (`ERROR`)
- Doubles partner reciprocity or name-matching warnings (`WARNING`)

For doubles issues, use this interpretation:

- `Partner name required ...` means the participant must fill in the partner
  field on their own registration
- `... did not reciprocally list ...` means both participants should review the
  same doubles event and make sure they list each other
- `... ambiguous; use full name ...` means the short partner name was not
  precise enough; ask the participant to enter the full partner name
- `perhaps <Full Name> listed you as partner` is an export-time hint derived
  from the current church roster, intended to help church reps resolve blank
  partner fields faster

### Pastor Approval Process

The Approval workflow works as follows:

1. Participant registers in ChMeetings
2. Church Rep verifies their eligibility
3. Middleware generates approval token
4. WordPress sends approval email to pastor
5. Pastor clicks approve/deny link in email
6. WordPress records decision
7. Middleware syncs approval status back to ChMeetings

The Approvals page allows you to:
- View pending/completed approvals
- Resend approval emails
- Generate new tokens
- Check token expiry dates

## ChMeetings Setup

### Forms Configuration

Three primary forms are needed in ChMeetings:

#### Church Application Form

Fields required:
- Church Name
- Church Code (3-letter code)
- Pastor Name
- Pastor Email
- Pastor Phone Number
- Church Rep Name
- Church Rep Email
- Church Rep Phone
- Sports Ministry Level (1-6)

#### Individual Application Form

Fields required:
- First Name
- Last Name
- Gender
- Church Team (dropdown of 3-letter codes)
- Would the team's Senior Pastor say that you belong to his church? (Yes/No)
- Mobile Phone
- Email
- My role is (Athlete/Participant, Church Rep, VAY SM Staff)
- Birthdate
- Primary Sport
- Primary Racquet Sport Format (if applicable)
- Primary Racquet Sport Partner (if applicable)
- Secondary Sport
- Secondary Racquet Sport Format (if applicable)
- Secondary Racquet Sport Partner (if applicable)
- Other Events
- Photo (upload field)

#### Consent Form

Required sections:
- Liability Release and Assumption of Risk
- Medical Release & Disclaimer
- Media/Photo Release
- Behavior/Conduct Agreement
- Confirmation & Signature
- For minors: Parent/Guardian information and signature

### Checking Consent Forms

Upon completion of the Individual Application Form, user will receive an email confirmation with the https://bit.ly/vaysm-consent link to the Consent Form. The church rep will need to verify the consent form manually:

1. **Use the People Record panel in ChMeetings** - Linked forms appear automatically in each participant's record if their name and email match exactly. This allows for quick verification of consent form completion.

2. **Form-link caveat** - Per ChMeetings ticket #11991: automatic linking only works when the registrant already exists at the same level and contact information matches exactly; otherwise a manual form link is required. For participants whose forms don't automatically link, check the Forms section separately and manually connect them.

### Group Structure

ChMeetings group structure should include:

1. Team Groups (named "Team XYZ" where XYZ is the church code)
2. Approved participants group (configured via `APPROVED_GROUP_NAME` in `.env`, e.g., "2026 Sports Fest")

Church Reps should be assigned as group leaders for their respective teams.

## Complete Workflow

### Before Sports Fest

1. **Initial Setup**
   - Install and configure the WordPress plugin
   - Set up the Windows middleware
   - Create forms in ChMeetings
   - Configure groups in ChMeetings

2. **Church Registration**
   - Churches submit applications via the Church Application Form
   - Collect Excel export of churches
   - Run church sync to WordPress
   - Verify church data in WordPress admin

### During Registration Period

1. **Participant Registration**
   - Participants register via Individual Application Form
   - Church Reps verify participant information
   - Run regular participant syncs to WordPress
   - Check validation issues in WordPress admin
   - Resolve validation issues with Church Reps
   - Regularly run the group assignment export (`assign-groups`) to assign participants into their church teams, and import those assignments in ChMeetings

2. **Approval Process**
   - Generate approval tokens for validated participants
   - Pastors receive approval emails and make decisions
   - Track approval status in WordPress admin
   - Follow up on pending approvals

### Final Preparations

1. **Roster Finalization**
   - Verify all rosters are complete
   - Confirm all validation issues are resolved
   - Ensure all participants have pastor approval
   - Sync approved participants to ChMeetings
   - Generate final Church Team Status reports (`export-church-teams`) for each church to review their roster and participant statuses
   - Provide these reports to church representatives for a final verification before the event (via Google Drive shared files)

2. **Data Export**
   - Export participant lists for event check-in
   - Export rosters for competition organizers
   - Generate reports for VAY-SM Staff

### After Sports Fest

1. **Data Collection**
   - Record competition results
   - Document participation statistics

2. **System Cleanup**
   - Archive all members' data and clear all Sports Fest custom fields:
     `python main.py reset-season --year 2025`
   - Verify a few profiles in ChMeetings to confirm archive notes were written
     and fields are cleared
   - Prepare system for next year (see [SEASON_TRANSITION.md](SEASON_TRANSITION.md))
