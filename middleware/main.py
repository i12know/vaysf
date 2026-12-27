# main.py

import os
import sys
import argparse
import time
import datetime
import json
from typing import Optional
from loguru import logger
import schedule
from tenacity import retry, stop_after_attempt, wait_exponential
from config import Config, DATA_DIR, EXPORT_DIR
from pathlib import Path

# Add parent directory to import path
current_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.append(current_dir)

from sync.manager import SyncManager
from sync.person_aliases import PersonAliasError, load_person_aliases, resolve_chm_id
from chmeetings.backend_connector import ChMeetingsConnector  # Import for export command
from wordpress.frontend_connector import WordPressConnector   # Import for export command
from church_teams_export import ChurchTeamsExporter           # Import for export command
from season_reset import SeasonResetter                       # Import for reset-season command

def parse_args() -> argparse.Namespace:
    """Parse command-line arguments for the VAYSF middleware."""
    parser = argparse.ArgumentParser(description="Sports Fest 2026 ChMeetings Integration")
    subparsers = parser.add_subparsers(dest="command", help="Command to run", required=True)

    # Sync command
    sync_parser = subparsers.add_parser("sync", help="Sync data between systems")
    sync_parser.add_argument("--type", choices=["churches", "participants", "approvals", "validation", "full"],
                             default="full", help="Type of data to sync")
    sync_parser.add_argument("--chm-id", type=str, default=None,
                             help="Optional ChMeetings ID to target when --type is 'participants' or 'approvals'")
    sync_parser.add_argument("--excel-fallback", action="store_true",
                             help="Use Excel export instead of API for syncing approvals to ChMeetings")

    # Sync-churches command
    sync_churches_parser = subparsers.add_parser("sync-churches", help="Sync churches from Excel file")
    sync_churches_parser.add_argument("--file", default=os.path.join("data", "Church Application Form.xlsx"),
                                      help="Path to the church Excel file")

    # Group assignment command
    group_assignment_parser = subparsers.add_parser(
        "assign-groups",
        help="Assign ChMeetings people to church team groups via direct API calls",
    )
    group_assignment_parser.add_argument("--output", help="Output directory path",
                                         default=DATA_DIR)
    group_assignment_parser.add_argument(
        "--file",
        default=None,
        help="Optional path to the current-season Individual Application export "
             "used to limit assignments to this year's registrants",
    )
    group_assignment_parser.add_argument(
        "--chm-id",
        action="append",
        default=None,
        help="Limit assignment/hydration to one ChMeetings person ID. "
             "May be supplied multiple times.",
    )
    group_assignment_parser.add_argument(
        "--church-code",
        action="append",
        default=None,
        help="Limit assignment/hydration to current-season rows for one church code "
             "(for example LBC). May be supplied multiple times.",
    )
    group_assignment_parser.add_argument(
        "--dry-run", action="store_true",
        help="Preview only - show who would be assigned without making API calls",
    )

    audit_form_people_parser = subparsers.add_parser(
        "audit-form-people",
        help="Audit Individual Application rows against ChMeetings People records",
    )
    audit_form_people_parser.add_argument(
        "--file",
        default=os.path.join("data", "individual_application_forms.xlsx"),
        help="Path to the current-season Individual Application export",
    )

    repair_form_people_parser = subparsers.add_parser(
        "repair-form-people",
        help="Create missing ChMeetings People records identified by audit-form-people",
    )
    repair_form_people_parser.add_argument(
        "--file",
        default=os.path.join("data", "individual_application_forms.xlsx"),
        help="Path to the current-season Individual Application export",
    )
    repair_form_people_parser.add_argument(
        "--chm-email",
        default=None,
        help="Limit the run to a single form row by email address (for targeted testing)",
    )
    repair_mode = repair_form_people_parser.add_mutually_exclusive_group(required=True)
    repair_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview what would be created without making any ChMeetings API calls",
    )
    repair_mode.add_argument(
        "--execute",
        action="store_true",
        help="Re-check live and create ChMeetings People records for rows still missing_person",
    )

    # Team-group clearing command
    clear_team_groups_parser = subparsers.add_parser(
        "clear-team-groups",
        help="Clear memberships from ChMeetings Team XXX groups via direct API calls",
    )
    clear_team_groups_parser.add_argument(
        "--church-code",
        help="Limit the run to a single team group such as Team RPC",
    )
    clear_mode = clear_team_groups_parser.add_mutually_exclusive_group(required=True)
    clear_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview only - show who would be removed without making API calls",
    )
    clear_mode.add_argument(
        "--execute",
        action="store_true",
        help="Actually remove current members from the target Team XXX groups",
    )

    audit_team_groups_parser = subparsers.add_parser(
        "audit-team-groups",
        help="Audit ChMeetings Team XXX groups for orphaned member IDs",
    )
    audit_team_groups_parser.add_argument(
        "--church-code",
        help="Limit the audit to a single team group such as Team GAC",
    )
    audit_team_groups_parser.add_argument(
        "--remove-orphans",
        action="store_true",
        help="Remove orphaned memberships from ChMeetings after identifying them (irreversible)",
    )

    apply_aliases_parser = subparsers.add_parser(
        "apply-aliases",
        help="Retire WordPress rows for stale ChMeetings person IDs",
    )
    apply_aliases_parser.add_argument(
        "--execute",
        action="store_true",
        help="Apply the reconciliation; the default is report-only",
    )

    find_duplicates_parser = subparsers.add_parser(
        "find-duplicates",
        help="Propose likely duplicate participants for the person alias map (read-only)",
    )
    find_duplicates_parser.add_argument(
        "--output",
        help="Output xlsx path (default: data/duplicate_participants.xlsx)",
    )

    # Export command
    export_parser = subparsers.add_parser("export-church-teams", help="Export church team status reports")
    export_parser.add_argument("--church-code", help="Export for specific church code (if omitted, exports for all churches)")
    export_parser.add_argument("--output", help="Output directory path", default=EXPORT_DIR)
    export_parser.add_argument("--force-resend-pending", action="store_true",
                            help="Resend approval emails for participants with pending/pending_approval/reapproval_required status")
    export_parser.add_argument("--force-resend-validated1", action="store_true", 
                            help="Resend approval emails for 'validated' participants WITH data in Box 1-6 (under review)")
    export_parser.add_argument("--force-resend-validated2", action="store_true",
                            help="Resend approval emails for 'validated' participants with NO data in Box 1-6 (not reviewed yet)")
    export_parser.add_argument("--dry-run", action="store_true",
                            help="Show what would be resent without actually sending emails")
    export_parser.add_argument("--chm-id",
                            help="Limit force-resend operations to one ChMeetings ID")

    # Config command
    config_parser = subparsers.add_parser("config", help="Configure system settings")
    config_parser.add_argument("--validate", action="store_true", help="Validate current configuration")

    # Schedule command
    schedule_parser = subparsers.add_parser("schedule", help="Run scheduled sync jobs")
    schedule_parser.add_argument("--interval", type=int, default=Config.SYNC_INTERVAL_MINUTES,
                                 help="Interval in minutes between sync jobs")
    schedule_parser.add_argument("--daemon", action="store_true", help="Run as daemon process")

    # Test command
    test_parser = subparsers.add_parser("test", help="Test connectivity and functionality of systems")
    test_parser.add_argument("--system", choices=["chmeetings", "wordpress", "all"],
                             default="all", help="System to test")
    test_parser.add_argument("--test-type", choices=["connectivity", "churches", "email", "api-inspect", "all"],
                             default="connectivity", help="Type of test to run (connectivity, churches, email, api-inspect, or all)")
    test_parser.add_argument("--test-email", default=os.getenv("TEST_EMAIL", "PastorBumble@gmail.com"),
                             help="Email address for email test")

    # Inspect-person command
    inspect_parser = subparsers.add_parser(
        "inspect-person",
        help="Inspect a single ChMeetings person ID and any matching WordPress records",
    )
    inspect_parser.add_argument("--chm-id", type=str, required=True,
                                help="ChMeetings person ID to inspect")

    upload_photo_parser = subparsers.add_parser(
        "upload-person-photo",
        help="Upload one local image as a ChMeetings profile photo",
    )
    upload_photo_parser.add_argument("--chm-id", type=str, required=True,
                                     help="ChMeetings person ID to update")
    upload_photo_source = upload_photo_parser.add_mutually_exclusive_group(required=True)
    upload_photo_source.add_argument("--photo-file", type=str,
                                     help="Path to the local image file to upload")
    upload_photo_source.add_argument("--photo-url", type=str,
                                     help="ChMeetings-hosted form/profile photo URL to download and upload")
    upload_photo_mode = upload_photo_parser.add_mutually_exclusive_group(required=True)
    upload_photo_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate the local image and show what would be uploaded",
    )
    upload_photo_mode.add_argument(
        "--execute",
        action="store_true",
        help="Upload the image to ChMeetings and re-read the person to confirm photo presence",
    )

    approval_drift_parser = subparsers.add_parser(
        "approval-drift-history",
        help="Audit current reapproval-required participants against local approval drift logs",
    )
    approval_drift_parser.add_argument(
        "--file",
        default=None,
        help=(
            "Path to Church_Team_Status_ALL workbook. Default uses the newest "
            "Church_Team_Status_ALL_*.xlsx from EXPORT_DIR or data/."
        ),
    )
    approval_drift_parser.add_argument(
        "--logs-dir",
        default=os.path.join(current_dir, "logs"),
        help="Directory containing sportsfest_*.log files",
    )
    approval_drift_parser.add_argument(
        "--output",
        default=None,
        help="Output xlsx path. Default: EXPORT_DIR/approval_drift_history.xlsx",
    )
    approval_drift_parser.add_argument(
        "--status",
        default="reapproval_required",
        help="Current approval status to audit from Contacts-Status",
    )
    approval_drift_parser.add_argument(
        "--church-code",
        default=None,
        help="Optional church code filter, such as GAC",
    )
    approval_drift_parser.add_argument(
        "--since",
        default=None,
        help="Optional log date floor in YYYY-MM-DD format, such as 2026-07-11",
    )

    approval_drift_accept_parser = subparsers.add_parser(
        "approval-drift-accept",
        help=(
            "Accept reviewed approval drift and restore current reapproval-required "
            "participants to their prior approval status in WordPress"
        ),
    )
    approval_drift_accept_parser.add_argument(
        "--file",
        default=None,
        help=(
            "Path to Church_Team_Status_ALL workbook. Default uses the newest "
            "Church_Team_Status_ALL_*.xlsx from EXPORT_DIR or data/."
        ),
    )
    approval_drift_accept_scope = approval_drift_accept_parser.add_mutually_exclusive_group(required=True)
    approval_drift_accept_scope.add_argument(
        "--church-code",
        default=None,
        help="Accept reviewed drift for all current reapproval-required participants in one church, such as GAC",
    )
    approval_drift_accept_scope.add_argument(
        "--chm-id",
        default=None,
        help="Accept reviewed drift for one participant by ChMeetings ID",
    )
    approval_drift_accept_parser.add_argument(
        "--status",
        default="reapproval_required",
        help="Current approval status eligible for reset",
    )
    approval_drift_accept_parser.add_argument(
        "--reason",
        default=None,
        help="Operator note to append to the restored approval record",
    )
    approval_drift_accept_parser.add_argument(
        "--output",
        default=None,
        help="Output xlsx path. Default: EXPORT_DIR/approval_drift_acceptance.xlsx",
    )
    approval_drift_accept_parser.add_argument(
        "--logs-dir",
        default=os.path.join(current_dir, "logs"),
        help="Directory containing sportsfest_*.log files used to infer prior approval status",
    )
    approval_drift_accept_parser.add_argument(
        "--force-approved",
        action="store_true",
        help=(
            "Override prior-status inference and mark selected rows approved. "
            "Use only after the operator confirms approval should not return to a prior pending state."
        ),
    )
    approval_drift_accept_mode = approval_drift_accept_parser.add_mutually_exclusive_group(required=True)
    approval_drift_accept_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview which WordPress rows would be restored without changing them",
    )
    approval_drift_accept_mode.add_argument(
        "--execute",
        action="store_true",
        help="Restore selected current reapproval-required rows in WordPress",
    )

    # Reset-season command
    reset_parser = subparsers.add_parser(
        "reset-season",
        help="Archive and clear Sports Fest custom fields for all VAY-SM members"
    )
    reset_parser.add_argument("--year", type=int, required=True,
                              help="Season year to archive (e.g. 2025)")
    reset_parser.add_argument("--dry-run", action="store_true",
                              help="Preview what would be archived/reset without making any changes")
    reset_parser.add_argument("--archive-only", action="store_true",
                              help="Write archive notes only; do not reset custom fields")
    reset_parser.add_argument("--reset-only", action="store_true",
                              help="Reset custom fields only; skip writing archive notes")
    reset_parser.add_argument("--person-id", type=str, default=None,
                              help="Process a single ChMeetings person ID instead of the whole group (for testing)")
    reset_parser.add_argument("--probe", action="store_true",
                              help="Diagnostic: test what the PUT endpoint accepts for a single person (requires --person-id). "
                                   "DESTRUCTIVE: clears Sports Fest fields; use a disposable test person only")

    # Generate-badges command (Issue #77)
    badges_parser = subparsers.add_parser(
        "generate-badges",
        help="Render athlete photo-ID badges (PNG) for approved participants",
    )
    badges_parser.add_argument("--church-code", type=str, default=None,
                               help="Limit to a single church by code (e.g. RPC)")
    badges_parser.add_argument("--chm-id", type=str, default=None,
                               help="Limit to a single ChMeetings person ID")
    badges_parser.add_argument("--output", type=str, default=None,
                               help=(
                                   "Output directory for PNGs. Default writes to "
                                   "EXPORT_DIR/<church-code>/badges; explicit "
                                   "--output writes directly to that directory."
                               ))
    badges_parser.add_argument("--dry-run", action="store_true",
                               help="List who would be rendered without writing files")
    badges_parser.add_argument("--force", action="store_true",
                               help="Re-render even if a current badge file already exists")
    badges_parser.add_argument("--upload", action="store_true",
                               help="Upload generated badge PNGs to WordPress uploads after rendering")
    badges_parser.add_argument("--write-chmeetings-badge-url", action="store_true",
                               help=(
                                   "After uploading, write the hosted badge URL to the "
                                   "ChMeetings 'Sports Fest Badge URL' text field"
                               ))

    # Generate-scoresheets command (Issues #211, #250, #254, #255)
    scoresheets_parser = subparsers.add_parser(
        "generate-scoresheets",
        help="Generate blank, print-ready paper score-sheet PDFs",
    )
    scoresheets_parser.add_argument(
        "--sport",
        choices=["basketball", "bible-challenge", "soccer", "volleyball"],
        default="basketball",
        help="Sport score-sheet type to generate (default: basketball)",
    )
    scoresheets_parser.add_argument(
        "--input",
        default=None,
        help="Path to schedule_input JSON (default: EXPORT_DIR/approved_schedule_input.json, else DATA_DIR)",
    )
    scoresheets_parser.add_argument(
        "--schedule-output",
        default=None,
        help="Path to schedule_output JSON (default: EXPORT_DIR/approved_schedule_output.json, else DATA_DIR)",
    )
    scoresheets_parser.add_argument(
        "--input-xlsx",
        default=None,
        help="Optional Church_Team_Status_ALL workbook for roster names/ages",
    )
    scoresheets_parser.add_argument(
        "--logo",
        default=None,
        help="Optional logo image path (default: plugins/vaysf/assets/logo.png)",
    )
    scoresheets_parser.add_argument(
        "--score-entry-url",
        default=None,
        help="Optional coordinator score-entry page URL (default: WP_URL/coordinator-score-entry/)",
    )
    scoresheets_parser.add_argument(
        "--output",
        default=None,
        help="Output directory for generated PDFs (default: EXPORT_DIR/scoresheets)",
    )
    scoresheets_parser.add_argument(
        "--stage",
        choices=sorted(["playoff", "quarterfinal", "semifinal", "final", "3rd-place"]),
        default=None,
        help=(
            "Limit to games at this stage. 'playoff' includes quarterfinal, "
            "semifinal, final, and 3rd-place rows; the others select just one stage. "
            "Combines with --game-key as an intersection (Issue #348)."
        ),
    )
    scoresheets_parser.add_argument(
        "--game-key",
        action="append",
        default=None,
        help=(
            "Limit to one specific stable schedule game_key (e.g. BBM-QF-1). "
            "May be supplied multiple times for a small batch. Combines with "
            "--stage as an intersection (Issue #348)."
        ),
    )

    # Solve-schedule command
    solve_schedule_parser = subparsers.add_parser(
        "solve-schedule",
        help="Run CP-SAT scheduler: reads schedule_input.json, writes schedule_output.json",
    )
    solve_schedule_parser.add_argument(
        "--input",
        default=None,
        help="Path to schedule_input.json (default: DATA_DIR/schedule_input.json)",
    )
    solve_schedule_parser.add_argument(
        "--output",
        default=None,
        help="Path for schedule_output.json (default: DATA_DIR/schedule_output.json)",
    )

    # Diagnose-schedule command
    diagnose_schedule_parser = subparsers.add_parser(
        "diagnose-schedule",
        help="Explain demand/supply/control/audit pressure for a schedule attempt",
    )
    diagnose_schedule_parser.add_argument(
        "--input",
        default=None,
        help="Path to schedule_input.json (default: EXPORT_DIR/schedule_input.json)",
    )
    diagnose_schedule_parser.add_argument(
        "--schedule-output",
        default=None,
        help="Optional path to schedule_output.json (default: EXPORT_DIR/schedule_output.json if it exists)",
    )
    diagnose_schedule_parser.add_argument(
        "--output",
        default=None,
        help="Optional path for diagnostics JSON",
    )

    # Produce-schedule command
    produce_schedule_parser = subparsers.add_parser(
        "produce-schedule",
        help="Render schedule_output.json as a human-readable Excel timetable",
    )
    produce_schedule_parser.add_argument(
        "--input",
        default=None,
        dest="schedule_output",
        help="Path to schedule_output.json (default: DATA_DIR/schedule_output.json)",
    )
    produce_schedule_parser.add_argument(
        "--constraint",
        default=None,
        dest="schedule_input",
        help="Path to schedule_input.json (default: DATA_DIR/schedule_input.json)",
    )
    produce_schedule_parser.add_argument(
        "--output",
        default=None,
        help="Output path for xlsx (default: EXPORT_DIR/VAYSF_Schedule_YYYY-MM-DD.xlsx)",
    )

    # Publish-schedule command
    publish_schedule_parser = subparsers.add_parser(
        "publish-schedule",
        help="Diff schedule_output.json against the published WordPress schedule and upsert by game_key",
    )
    publish_schedule_parser.add_argument(
        "--input",
        default=None,
        help="Path to schedule_input.json (default: EXPORT_DIR/schedule_input.json, else DATA_DIR)",
    )
    publish_schedule_parser.add_argument(
        "--schedule-output",
        default=None,
        help="Path to schedule_output.json (default: EXPORT_DIR/schedule_output.json, else DATA_DIR)",
    )
    publish_mode = publish_schedule_parser.add_mutually_exclusive_group(required=True)
    publish_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview new/changed/cancelled/unchanged/completed-conflict games; no WordPress writes",
    )
    publish_mode.add_argument(
        "--execute",
        action="store_true",
        help="Upsert new and changed future games to WordPress by stable game_key",
    )
    publish_schedule_parser.add_argument(
        "--force-cancel",
        action="store_true",
        help="Also mark future games missing from the new schedule as cancelled (requires --execute)",
    )
    publish_schedule_parser.add_argument(
        "--allow-partial",
        action="store_true",
        help="Allow publishing a PARTIAL/unscheduled schedule_output.json. "
             "Default is to block incomplete schedules.",
    )
    publish_schedule_parser.add_argument(
        "--output",
        default=None,
        help="Optional path for the publish audit summary JSON",
    )

    # Build-schedule-workbook command
    build_workbook_parser = subparsers.add_parser(
        "build-schedule-workbook",
        help="Build the offline schedule planning workbook from schedule_input.json",
    )
    build_workbook_parser.add_argument(
        "--input-json",
        default=None,
        help="Path to schedule_input.json (default: sibling of --input-xlsx, else EXPORT_DIR/schedule_input.json, else DATA_DIR/schedule_input.json)",
    )
    build_workbook_parser.add_argument(
        "--input-xlsx",
        default=None,
        help="Path to an exported Church_Team_Status_ALL workbook for Roster/Validation context (optional; defaults to the newest matching workbook beside schedule_input.json or in EXPORT_DIR)",
    )
    build_workbook_parser.add_argument(
        "--output",
        default=None,
        help="Output path for xlsx (default: EXPORT_DIR/Schedule_Workbook_YYYY-MM-DD.xlsx)",
    )
    build_workbook_parser.add_argument(
        "--pool-assignments",
        default=None,
        help="Optional path to the persisted pool_assignments.json sidecar (default: pool_assignments.json beside the workbook output)",
    )

    assign_pools_parser = subparsers.add_parser(
        "assign-pools",
        help="Recompute Pool-Assignment placements from an edited Schedule_Workbook workbook",
    )
    assign_pools_parser.add_argument(
        "--workbook",
        required=True,
        help="Path to Schedule_Workbook_*.xlsx containing the editable Pool-Assignment tab",
    )
    assign_pools_parser.add_argument(
        "--output",
        default=None,
        help="Optional output workbook path (default: update the input workbook in place)",
    )
    assign_pools_parser.add_argument(
        "--pool-assignments",
        default=None,
        help="Optional path to the persisted pool_assignments.json sidecar (default: pool_assignments.json beside the output workbook)",
    )

    import_matchups_parser = subparsers.add_parser(
        "import-team-matchups",
        help="Validate/import the 2026 manual team-sport matchup workbook",
    )
    import_matchups_parser.add_argument(
        "--workbook",
        "--file",
        dest="workbook",
        default=None,
        help=(
            "Path to manual matchup workbook; --file is an alias "
            "(default: data/2026-VAY-Lottery-Drawing_Team-Assignment(ALL-TEAM-SPORTS)_template.xlsx)"
        ),
    )
    import_matchups_parser.add_argument(
        "--input-xlsx",
        default=None,
        help="Optional Church_Team_Status_ALL workbook for roster-vs-matchup validation",
    )
    import_matchups_parser.add_argument(
        "--output",
        default=None,
        help="Output sidecar path (default: EXPORT_DIR/manual_team_matchups.json)",
    )
    import_matchups_parser.add_argument(
        "--sheet",
        action="append",
        default=None,
        help=(
            "Active worksheet to import. May be supplied multiple times; "
            "default is BB_round2, MVB, WVB, SOC, BC."
        ),
    )

    import_master_schedule_parser = subparsers.add_parser(
        "import-master-schedule",
        help="Import the 2026 visual main schedule workbook as fixed schedule overrides",
    )
    import_master_schedule_parser.add_argument(
        "--workbook",
        "--file",
        dest="workbook",
        default=None,
        help=(
            "Path to the master schedule workbook; --file is an alias "
            "(default: data/VAY2026_Main_Schedule_draft_4.xlsx)"
        ),
    )
    import_master_schedule_parser.add_argument(
        "--schedule-input",
        default=None,
        help=(
            "Optional schedule_input.json used to validate workbook game/resource "
            "mapping (default: EXPORT_DIR/schedule_input.json)"
        ),
    )
    import_master_schedule_parser.add_argument(
        "--output",
        default=None,
        help="Output sidecar path (default: EXPORT_DIR/manual_schedule_overrides.json)",
    )

    import_match_overrides_parser = subparsers.add_parser(
        "import-match-schedule-overrides",
        help=(
            "Import Loc's authoritative BB/MVB/WVB team-code matchups from the "
            "visual main schedule workbook"
        ),
    )
    import_match_overrides_parser.add_argument(
        "--workbook",
        "--file",
        dest="workbook",
        default=None,
        help=(
            "Path to the visual match schedule workbook; --file is an alias "
            "(default: data/VAY2026_Main_Schedule_draft_12.xlsx)"
        ),
    )
    import_match_overrides_parser.add_argument(
        "--events",
        default=None,
        help="Comma-separated event codes to import (default: BB,MVB,WVB)",
    )
    import_match_overrides_parser.add_argument(
        "--input-xlsx",
        default=None,
        help="Optional Church_Team_Status_ALL workbook for roster-vs-matchup validation",
    )
    import_match_overrides_parser.add_argument(
        "--schedule-input",
        default=None,
        help=(
            "Optional schedule_input.json used to cross-reference generated pool "
            "games (default: EXPORT_DIR/schedule_input.json)"
        ),
    )
    import_match_overrides_parser.add_argument(
        "--output",
        default=None,
        help="Output sidecar/audit path (default: EXPORT_DIR/match_schedule_overrides.json)",
    )
    dry_run_group = import_match_overrides_parser.add_mutually_exclusive_group(required=True)
    dry_run_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and validate only; write the audit JSON but never the sidecar",
    )
    dry_run_group.add_argument(
        "--execute",
        action="store_true",
        help="Write the match_schedule_overrides.json sidecar when validation is clean",
    )

    approved_games_parser = subparsers.add_parser(
        "import-approved-games",
        help=(
            "Import approved preliminary games from the 2026 schedule workbooks "
            "and emit publish-schedule-ready JSON artifacts"
        ),
    )
    approved_games_parser.add_argument(
        "--main-schedule",
        default=None,
        help="Path to Loc's approved main schedule workbook (default: data/VAY2026_Main_Schedule_draft_12.xlsx)",
    )
    approved_games_parser.add_argument(
        "--badminton",
        default=None,
        help="Path to the approved badminton schedule workbook",
    )
    approved_games_parser.add_argument(
        "--soccer",
        default=None,
        help="Path to the approved soccer schedule workbook",
    )
    approved_games_parser.add_argument(
        "--table-tennis",
        default=None,
        help="Path to the approved table tennis schedule workbook",
    )
    approved_games_parser.add_argument(
        "--venue-input",
        default=None,
        help=(
            "Optional reconciled venue_input.xlsx path for audit provenance. "
            "Resource validation uses --schedule-input resources."
        ),
    )
    approved_games_parser.add_argument(
        "--schedule-input",
        default=None,
        help=(
            "schedule_input.json used for generated-game/resource context "
            "(default: EXPORT_DIR/schedule_input.json)"
        ),
    )
    approved_games_parser.add_argument(
        "--input-xlsx",
        default=None,
        help=(
            "Optional Church_Team_Status_ALL workbook for Table Tennis source-vs-roster "
            "validation; defaults to the newest workbook beside --output/EXPORT_DIR."
        ),
    )
    approved_games_parser.add_argument(
        "--output",
        default=None,
        help="Sidecar/audit path (default: EXPORT_DIR/approved_schedule_games*.json)",
    )
    approved_games_parser.add_argument(
        "--publish-input",
        default=None,
        help="Output path for publish-ready schedule_input JSON",
    )
    approved_games_parser.add_argument(
        "--publish-output",
        default=None,
        help="Output path for publish-ready schedule_output JSON",
    )
    approved_games_parser.add_argument(
        "--waive-table-tennis-discrepancy",
        action="store_true",
        help="Allow --execute despite the known U35 SBC/FVC table-tennis source discrepancy",
    )
    approved_mode = approved_games_parser.add_mutually_exclusive_group(required=True)
    approved_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and validate only; write an audit JSON but no publish artifacts",
    )
    approved_mode.add_argument(
        "--execute",
        action="store_true",
        help="Write approved_schedule_games.json and publish-ready JSON artifacts when validation is clean",
    )

    optimize_parser = subparsers.add_parser(
        "optimize-approved-schedule",
        help=(
            "Experiment: repair the approved preliminary schedule with CP-SAT, moving as "
            "few games as possible to cut shared-athlete conflicts (Issue #218)"
        ),
    )
    optimize_parser.add_argument(
        "--input",
        default=None,
        help="schedule_input.json built from the reconciled venues (default: EXPORT_DIR/schedule_input.json)",
    )
    optimize_parser.add_argument(
        "--baseline",
        default=None,
        help="Approved games with baseline placements (default: EXPORT_DIR/approved_schedule_games.json)",
    )
    optimize_parser.add_argument(
        "--comparison",
        default=None,
        help="Baseline-vs-optimized comparison JSON (default: EXPORT_DIR/optimized_schedule_comparison.json)",
    )
    optimize_parser.add_argument(
        "--output",
        default=None,
        help="Optimized schedule JSON, written on --execute (default: EXPORT_DIR/optimized_schedule_output.json)",
    )
    optimize_parser.add_argument(
        "--workbook",
        default=None,
        help="Comparison workbook, written on --execute (default: EXPORT_DIR/VAYSF_Optimized_Schedule_YYYY-MM-DD.xlsx)",
    )
    optimize_parser.add_argument(
        "--repair-events",
        nargs="+",
        default=None,
        metavar="EVENT",
        help="Sports whose preliminary games may move (default: Basketball, Men's and Women's Volleyball, Bible Challenge)",
    )
    optimize_parser.add_argument(
        "--allow-cross-day",
        action="store_true",
        help="Let a game move to another day its sport already plays on (default: same day only)",
    )
    optimize_parser.add_argument(
        "--max-move-minutes",
        type=int,
        default=None,
        help="Largest time change allowed for any one game",
    )
    optimize_parser.add_argument(
        "--max-moves",
        type=int,
        default=None,
        help="Largest number of games allowed to move",
    )
    optimize_parser.add_argument(
        "--movement-priority",
        choices=["time,court", "court,time"],
        default="time,court",
        help="After the move count: minimize minutes moved before court changes (default), or the reverse",
    )
    optimize_parser.add_argument(
        "--rest-policy",
        choices=["no_worse", "strict", "ignore"],
        default="no_worse",
        help="Back-to-back games: no more than the baseline (default), none at all, or unconstrained",
    )
    optimize_parser.add_argument(
        "--rest-window-minutes",
        type=int,
        default=0,
        help="A team's games count as back-to-back when the gap is at most this many minutes (default: 0)",
    )
    optimize_parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help=(
            "Time budget in seconds for the whole solve; the move frontier gets the same "
            "again (default: SCHEDULE_SOLVER_TIMEOUT or 90)"
        ),
    )
    optimize_parser.add_argument(
        "--no-frontier",
        action="store_true",
        help="Skip the table of best conflict totals for each smaller move budget",
    )
    optimize_mode = optimize_parser.add_mutually_exclusive_group(required=True)
    optimize_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Audit the baseline, solve, and write only the comparison JSON",
    )
    optimize_mode.add_argument(
        "--execute",
        action="store_true",
        help="Also write the optimized schedule JSON and comparison workbook (never the official files)",
    )

    reconcile_parser = subparsers.add_parser(
        "reconcile-approved-schedules",
        help=(
            "Fold the approved Main/Badminton/Soccer/Table Tennis schedules into "
            "venue_input.xlsx so the scheduler only sees operationally valid windows (Issue #216)"
        ),
    )
    reconcile_parser.add_argument(
        "--main-schedule",
        default=None,
        help="Approved main schedule workbook (default: data/VAY2026_Main_Schedule_draft_12.xlsx)",
    )
    reconcile_parser.add_argument("--badminton", default=None, help="Approved badminton schedule workbook")
    reconcile_parser.add_argument("--soccer", default=None, help="Approved soccer schedule workbook")
    reconcile_parser.add_argument("--table-tennis", default=None, help="Approved table tennis schedule workbook")
    reconcile_parser.add_argument(
        "--venue-input",
        default=None,
        help="venue_input.xlsx to reconcile (default: data/venue_input.xlsx)",
    )
    reconcile_parser.add_argument(
        "--audit",
        default=None,
        help="Audit JSON path (default: EXPORT_DIR/approved_schedule_reconciliation.audit.json)",
    )
    reconcile_parser.add_argument(
        "--waive-table-tennis-discrepancy",
        action="store_true",
        help="Allow --execute despite the U35 roster/schedule discrepancy (operator approval required)",
    )
    reconcile_mode = reconcile_parser.add_mutually_exclusive_group(required=True)
    reconcile_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse, reconcile, and write the audit JSON only; venue_input.xlsx is not touched",
    )
    reconcile_mode.add_argument(
        "--execute",
        action="store_true",
        help="Back up and atomically rewrite venue_input.xlsx when validation has no errors",
    )

    # Generate-venue-template command
    venue_template_parser = subparsers.add_parser(
        "generate-venue-template",
        help="Create (or regenerate) the blank venue input template for Pod-Resource-Estimate",
    )
    venue_template_parser.add_argument(
        "--output",
        default=None,
        help="Output path for the template xlsx (default: data/SportsFest_2026_Venue_Input_Template.xlsx)",
    )

    # Check-consent command
    check_consent_parser = subparsers.add_parser(
        "check-consent",
        help="Match consent-form export rows to participants and auto-check the consent checklist box",
    )
    check_consent_parser.add_argument(
        "--file",
        required=True,
        help="Path to the consent-form export xlsx file",
    )
    check_consent_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview matches and write the audit xlsx without updating ChMeetings",
    )
    check_consent_parser.add_argument(
        "--church-code",
        help="Limit the run to a single church code such as RPC",
    )

    investigate_consent_parser = subparsers.add_parser(
        "investigate-consent-404s",
        help="Investigate consent rows whose stored ChMeetings IDs now return 404",
    )
    investigate_consent_parser.add_argument(
        "--log-file",
        help="Path to a sportsfest_YYYYMMDD.log file (default: newest file in middleware/logs)",
    )
    investigate_consent_parser.add_argument(
        "--output",
        help="Output xlsx path (default: data/consent_404_investigation.xlsx)",
    )

    # Forms API diagnostic (read-only)
    forms_api_parser = subparsers.add_parser(
        "check-forms-api",
        help="Read-only check of the ChMeetings Forms API; prints counts, never answers",
    )
    forms_api_parser.add_argument(
        "--org-id",
        required=True,
        help="ChMeetings organization ID the API key must act on; any other is refused",
    )
    forms_api_parser.add_argument(
        "--form-id",
        type=int,
        help="Also read this form's fields and submissions (default: only list the forms)",
    )
    forms_api_parser.add_argument(
        "--compare-file",
        help="Then compare counts with this local Excel export of the same form (needs --form-id)",
    )

    args = parser.parse_args()
    if args.command == "check-forms-api" and args.compare_file is not None and args.form_id is None:
        parser.error("check-forms-api --compare-file needs --form-id")
    return args


def _resolve_build_schedule_input_path(
    input_json: Optional[str],
    input_xlsx: Optional[str],
) -> Path:
    """Resolve the schedule_input.json path for build-schedule-workbook.

    Prefer the explicit CLI arg, then the sibling of an explicitly provided ALL
    workbook, then the normal export directory, and finally DATA_DIR as a
    backward-compatible fallback.
    """
    if input_json:
        return Path(input_json)

    if input_xlsx:
        sibling = Path(input_xlsx).with_name("schedule_input.json")
        if sibling.exists():
            return sibling

    export_candidate = Path(EXPORT_DIR) / "schedule_input.json"
    if export_candidate.exists():
        return export_candidate

    return DATA_DIR / "schedule_input.json"


def _find_latest_all_workbook(directory: Path) -> Optional[Path]:
    """Return the newest Church_Team_Status_ALL workbook in a directory, if any."""
    candidates = [
        path for path in Path(directory).glob("Church_Team_Status_ALL*.xlsx")
        if path.is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda path: path.stat().st_mtime)


def _resolve_build_schedule_context_xlsx(
    input_xlsx: Optional[str],
    schedule_input_path: Path,
) -> Optional[Path]:
    """Resolve the ALL workbook used for roster/validation planning context.

    Prefer an explicit CLI arg. Otherwise, auto-detect the newest
    Church_Team_Status_ALL workbook beside the chosen schedule_input.json, then
    fall back to the newest one in EXPORT_DIR.
    """
    if input_xlsx:
        return Path(input_xlsx)

    sibling_candidate = _find_latest_all_workbook(schedule_input_path.parent)
    if sibling_candidate:
        return sibling_candidate

    export_dir = Path(EXPORT_DIR)
    if export_dir != schedule_input_path.parent:
        export_candidate = _find_latest_all_workbook(export_dir)
        if export_candidate:
            return export_candidate

    return None


def _resolve_pool_assignments_sidecar_path(
    explicit_path: Optional[str],
    workbook_or_output_path: Path,
) -> Path:
    """Resolve the pool_assignments.json sidecar path for workbook workflows."""
    if explicit_path:
        return Path(explicit_path)
    from schedule_workbook import ScheduleWorkbookBuilder
    return ScheduleWorkbookBuilder._pool_assignments_sidecar_path(
        Path(workbook_or_output_path).parent
    )


def _default_schedule_json_path(filename: str) -> Path:
    """Return the default runtime schedule JSON path.

    run-schedule.bat uses EXPORT_DIR when it is configured, so the interactive
    CLI should point at the same schedule_input/output files.
    """
    return Path(EXPORT_DIR) / filename if EXPORT_DIR else DATA_DIR / filename

@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))
def run_sync(manager: SyncManager, sync_type: str = "full", chm_id: Optional[str] = None,
             excel_fallback: bool = False) -> bool:
    """Run synchronization process with retry logic.

    Args:
        manager: SyncManager instance to use.
        sync_type: Type of sync to perform (churches, participants, approvals, validation, full).
        chm_id: Optional ChMeetings ID of a single participant to sync.
        excel_fallback: If True, use Excel export for approval sync instead of API.

    Returns:
        bool: True if successful, False otherwise.
    """
    logger.info(f"Running {sync_type} synchronization")
    if chm_id and sync_type == "participants":
        logger.info(f"Targeting single participant with ChMeetings ID: {chm_id}")

    try:
        if not manager.authenticate():
            logger.error("Authentication failed")
            return False
        if sync_type == "churches":
            excel_path = os.path.join("data", "Church Application Form.xlsx")
            if not os.path.exists(excel_path):
                logger.error(f"Excel file not found at {excel_path}")
                return False
            return manager.sync_churches_from_excel(excel_path)
        elif sync_type == "participants":
            # Pass chm_id to the manager's sync_participants method
            return manager.sync_participants(chm_id=chm_id)
        elif sync_type == "approvals":
            if chm_id:
                # Same resolution as the participant choke point: an operator
                # who types a retired ID gets the work done on the canonical
                # person. Strict load on purpose; a malformed map is reported by
                # the PersonAliasError handler below instead of being guessed.
                canonical_id = resolve_chm_id(chm_id, load_person_aliases())
                if canonical_id != str(chm_id).strip():
                    logger.info(
                        f"[VAY SM] Alias: stale chm_id {chm_id} resolved to {canonical_id}"
                    )
                chm_id = canonical_id
            success1 = manager.generate_approvals(chm_id_to_target=chm_id)
            success2 = manager.sync_approvals_to_chmeetings(
                chm_id_to_target=chm_id,
                use_excel_fallback=excel_fallback,
            )
            return success1 and success2
        elif sync_type == "validation":
            return manager.validate_data()
        elif sync_type == "full":
            # For a 'full' sync, we generally don't sync a single participant by ID,
            # so chm_id is typically None here. If a chm_id were passed for 'full',
            # the current SyncManager.run_full_sync doesn't use it.
            # If you need 'full' sync to also be capable of targeting a specific CHM ID
            # for its participant sync portion, SyncManager.run_full_sync would need adjustment.
            # For now, assuming chm_id is primarily for direct 'participants' sync type.
            if chm_id:
                logger.warning("Warning: --chm-id is provided with --type=full. The participant sync portion of the full sync will currently run for all, not the specific ID.")
            stats = manager.run_full_sync() # run_full_sync internally calls manager.sync_participants without an ID.
            logger.info(f"Full sync completed with stats: {stats}")
            return True
        else:
            logger.error(f"Invalid sync type: {sync_type}")
            return False
    except PersonAliasError as e:
        # Ordered ahead of the generic handler on purpose. A malformed alias map
        # is operator error with a known cause, so it is reported as a plain
        # message naming the file and the parse problem rather than the traceback
        # the generic handler would log.
        logger.error(f"Refusing to sync: {e}")
        logger.error(
            f"Fix the alias map at {Config.PERSON_ALIASES_FILE} and rerun. "
            "Commands that do not consume the alias map, such as sync-churches, "
            "are unaffected."
        )
        return False
    except Exception as e:
        logger.exception(f"Sync failed: {e}")
        return False
# END --- Modified run_sync function in main.py ---

def validate_config() -> bool:
    """Validate system configuration."""
    logger.info("Validating configuration")
    valid = Config.validate()
    if valid:
        logger.info("Configuration is valid")
    else:
        logger.error("Configuration validation failed")
    return valid

def run_scheduled_sync(interval: int, daemon: bool = False) -> None:
    """Run sync jobs at scheduled intervals."""
    logger.info(f"Starting scheduled sync with {interval}-minute intervals")
    with SyncManager() as manager:
        schedule.every(interval).minutes.do(run_sync, manager=manager, sync_type="full")
        if daemon:
            logger.info("Running as daemon process")
            run_sync(manager, "full")  # Initial run
            while True:
                try:
                    schedule.run_pending()
                    time.sleep(min(60, interval * 60))
                except KeyboardInterrupt:
                    logger.info("Scheduled sync interrupted by user")
                    break
                except Exception as e:
                    logger.exception(f"Scheduled sync error: {e}")
        else:
            logger.info("Running scheduled tasks once")
            schedule.run_all()

def test_connectivity(system: str = "all", test_type: str = "connectivity", test_email: str = "PastorBumble@gmail.com") -> bool:
    """Test connectivity and functionality to ChMeetings and/or WordPress."""
    logger.info(f"Testing {test_type} for {system}")
    success = True

    if system in ["chmeetings", "all"]:
        from chmeetings.backend_connector import ChMeetingsConnector
        logger.info("Testing ChMeetings functionality")
        try:
            with ChMeetingsConnector() as connector:
                if test_type in ["connectivity", "all"]:
                    if connector.authenticate():
                        logger.info("Successfully connected to ChMeetings")
                    else:
                        logger.error("Failed to connect to ChMeetings")
                        success = False

                if test_type == "api-inspect":
                    import json
                    if not connector.authenticate():
                        logger.error("Cannot inspect API - authentication failed")
                        success = False
                    else:
                        # 1. Dump field definitions
                        logger.info("=" * 60)
                        logger.info("FIELD DEFINITIONS (GET /api/v1/people/fields)")
                        logger.info("=" * 60)
                        fields = connector.get_fields()
                        if fields:
                            sections = fields.get("sections", []) if isinstance(fields, dict) else fields
                            for section in (sections if isinstance(sections, list) else []):
                                logger.info(f"  Section: {section.get('title', '(untitled)')} (id={section.get('section_id')})")
                                for field in section.get("fields", []):
                                    opts = field.get("options", [])
                                    opts_str = f" options={[(o.get('id'), o.get('name')) for o in opts]}" if opts else ""
                                    logger.info(f"    field_id={field.get('field_id')} | name={field.get('field_name')!r} | type={field.get('field_type')}{opts_str}")
                        else:
                            logger.warning("No field definitions returned")

                        # 1b. Cross-reference CHM_FIELDS against the live API.
                        # Custom labels are checked against /people/fields; core profile
                        # keys (config.CHM_CORE_FIELD_KEYS) against a real person response,
                        # so the sample people are fetched here, before the mapping check.
                        from config import CHM_FIELDS, CHM_CORE_FIELD_KEYS
                        from field_inspector import (
                            STATUS_MISSING, STATUS_NOT_CHECKED, STATUS_NOT_OBSERVED, STATUS_OK,
                            extract_custom_field_names, validate_chm_fields,
                        )
                        sample_people = []
                        try:
                            _resp = connector._api_request("GET", "api/v1/people", params={
                                "include_additional_fields": True,
                                "include_family_members": False,
                                "include_organizations": False,
                                "page_size": 2, "page": 1,
                            })
                            _resp.raise_for_status()
                            sample_people = connector._extract_data(_resp.json())
                        except Exception as e:
                            logger.error(f"Could not fetch sample people: {e}")
                            success = False

                        custom_field_names = None
                        if fields:
                            custom_field_names = extract_custom_field_names(
                                fields.get("sections", []) if isinstance(fields, dict) else fields
                            )

                        logger.info("=" * 60)
                        logger.info("FIELD MAPPING VALIDATION (CHM_FIELDS vs live API)")
                        logger.info("=" * 60)
                        checks = validate_chm_fields(
                            CHM_FIELDS, CHM_CORE_FIELD_KEYS, custom_field_names, sample_people[:2]
                        )
                        for check in checks:
                            kind = "core person key" if check.is_core else "custom field"
                            label = f"CHM_FIELDS[{check.key!r}] = {check.expected!r} ({kind})"
                            if check.status == STATUS_OK:
                                logger.info(f"  OK  {label}")
                            elif check.status == STATUS_MISSING:
                                logger.warning(f"  MISSING  {label} - NOT found in API field definitions!")
                            elif check.status == STATUS_NOT_OBSERVED:
                                logger.warning(f"  NOT OBSERVED  {label} - absent from sampled person responses")
                            else:
                                why = ("no sample person returned" if check.is_core
                                       else "no field definitions returned")
                                logger.warning(f"  NOT CHECKED  {label} - {why}")
                        n_missing = sum(c.status == STATUS_MISSING for c in checks)
                        n_unchecked = sum(c.status == STATUS_NOT_CHECKED for c in checks)
                        n_unobserved = sum(c.status == STATUS_NOT_OBSERVED for c in checks)
                        if n_missing:
                            logger.warning("  Some CHM_FIELDS did not match. Update config.py CHM_FIELDS if field names changed.")
                        if n_unchecked:
                            logger.warning(f"  {n_unchecked} CHM_FIELDS could not be checked.")
                        if not n_missing and not n_unchecked and not n_unobserved:
                            logger.info("  All CHM_FIELDS matched successfully.")

                        # 2. List groups
                        logger.info("=" * 60)
                        logger.info("GROUPS (GET /api/v1/groups)")
                        logger.info("=" * 60)
                        groups = connector.get_groups()
                        for g in groups:
                            logger.info(f"  id={g.get('id')} | name={g.get('name')}")
                        logger.info(f"  Total: {len(groups)} groups")

                        # 3. Fetch 2 sample people with additional_fields (single page, no full pagination)
                        logger.info("=" * 60)
                        logger.info("SAMPLE PEOPLE (GET /api/v1/people?include_additional_fields=true&page_size=2&page=1)")
                        logger.info("=" * 60)
                        # (already fetched above for the field mapping check)
                        for person in sample_people[:2]:
                            logger.info(f"--- Person: {person.get('first_name', '?')} {person.get('last_name', '?')} (id={person.get('id', person.get('person_id', '?'))}) ---")
                            logger.info(f"  Keys: {list(person.keys())}")
                            af = person.get("additional_fields", [])
                            if af:
                                logger.info(f"  additional_fields ({len(af)} fields):")
                                for f in af[:5]:
                                    logger.info(f"    {json.dumps(f)}")
                                if len(af) > 5:
                                    logger.info(f"    ... and {len(af) - 5} more fields")
                            else:
                                logger.info("  additional_fields: (empty or not present)")

                        # 4. Fetch one person by ID if we have any
                        if sample_people:
                            pid = sample_people[0].get("id", sample_people[0].get("person_id"))
                            if pid:
                                logger.info("=" * 60)
                                logger.info(f"SINGLE PERSON (GET /api/v1/people/{pid})")
                                logger.info("=" * 60)
                                single = connector.get_person(str(pid))
                                if single:
                                    logger.info(f"  Keys: {list(single.keys())}")
                                    af = single.get("additional_fields", [])
                                    logger.info(f"  additional_fields: {len(af) if isinstance(af, list) else 'N/A'} fields")
                                    if af and isinstance(af, list):
                                        for f in af[:3]:
                                            logger.info(f"    {json.dumps(f)}")
                                else:
                                    logger.warning(f"  Could not fetch person {pid}")
        except Exception as e:
            logger.error(f"ChMeetings test failed: {e}")
            success = False

    if system in ["wordpress", "all"]:
        from wordpress.frontend_connector import WordPressConnector
        logger.info("Testing WordPress functionality")
        try:
            with WordPressConnector() as connector:
                if test_type == "connectivity":
                    churches = connector.get_churches()
                    if churches is not None:
                        logger.info(f"Successfully connected to WordPress: Retrieved {len(churches)} churches")
                    else:
                        logger.error("Failed to connect to WordPress")
                        success = False
                elif test_type == "churches":
                    test_church = {
                        "church_name": "Test Church API",
                        "church_code": "API",
                        "pastor_name": "Pastor Test",
                        "pastor_email": "pastor@testchurch.org",
                        "pastor_phone": "555-123-4567",
                        "church_rep_name": "Rep Test",
                        "church_rep_email": "rep@testchurch.org",
                        "church_rep_phone": "555-987-6543",
                        "sports_ministry_level": 2
                    }
                    new_church = connector.create_church(test_church)
                    if new_church:
                        logger.info(f"Created church: {new_church.get('church_id')}")
                    else:
                        logger.error("Failed to create church")
                        success = False
                    church_by_code = connector.get_church_by_code("API")
                    if church_by_code:
                        logger.info(f"Retrieved church by code: {church_by_code['church_name']}")
                    else:
                        logger.error("Failed to get church by code")
                        success = False
                    update_data = {"church_name": "Updated Test Church API", "sports_ministry_level": 3}
                    updated_church = connector.update_church_by_code("API", update_data)
                    if updated_church:
                        logger.info(f"Updated church: {updated_church['church_name']}")
                    else:
                        logger.error("Failed to update church by code")
                        success = False
                elif test_type == "email":
                    current_time = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    email_data = {
                        "to": test_email,
                        "subject": "Test Email from Sports Fest API",
                        "message": f"""
                        <h2>Sports Fest Email Test</h2>
                        <p>This is a test email sent via the middleware.</p>
                        <p>Time of test: {current_time}</p>
                        """,
                        "from_email": "SportsFest Staff <info@sportsfest.vayhub.us>"
                    }
                    result = connector.send_email(**email_data)
                    if result.get("success", False):
                        logger.info(f"Email sent successfully to {test_email}")
                    else:
                        logger.error(f"Failed to send email: {result.get('message', 'Unknown error')}")
                        success = False
                elif test_type == "all":
                    churches = connector.get_churches()
                    if churches is not None:
                        logger.info(f"Successfully connected to WordPress: Retrieved {len(churches)} churches")
                    else:
                        logger.error("Failed to connect to WordPress")
                        success = False
                    test_church = {
                        "church_name": "Test Church API",
                        "church_code": "API",
                        "pastor_name": "Pastor Test",
                        "pastor_email": "pastor@testchurch.org",
                        "pastor_phone": "555-123-4567",
                        "church_rep_name": "Rep Test",
                        "church_rep_email": "rep@testchurch.org",
                        "church_rep_phone": "555-987-6543",
                        "sports_ministry_level": 2
                    }
                    new_church = connector.create_church(test_church)
                    if new_church:
                        logger.info(f"Created church: {new_church.get('church_id')}")
                    else:
                        logger.error("Failed to create church")
                        success = False
                    church_by_code = connector.get_church_by_code("API")
                    if church_by_code:
                        logger.info(f"Retrieved church by code: {church_by_code['church_name']}")
                    else:
                        logger.error("Failed to get church by code")
                        success = False
                    update_data = {"church_name": "Updated Test Church API", "sports_ministry_level": 3}
                    updated_church = connector.update_church_by_code("API", update_data)
                    if updated_church:
                        logger.info(f"Updated church: {updated_church['church_name']}")
                    else:
                        logger.error("Failed to update church by code")
                        success = False
                    current_time = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    email_data = {
                        "to": test_email,
                        "subject": "Test Email from Sports Fest API",
                        "message": f"""
                        <h2>Sports Fest Email Test</h2>
                        <p>This is a test email sent via the middleware.</p>
                        <p>Time of test: {current_time}</p>
                        """,
                        "from_email": "SportsFest Staff <info@sportsfest.vayhub.us>"
                    }
                    result = connector.send_email(**email_data)
                    if result.get("success", False):
                        logger.info(f"Email sent successfully to {test_email}")
                    else:
                        logger.error(f"Failed to send email: {result.get('message', 'Unknown error')}")
                        success = False
        except Exception as e:
            logger.error(f"WordPress test failed: {e}")
            success = False

    return success


def generate_venue_template(output_path: Optional[Path] = None) -> bool:
    """Create (or regenerate) the blank venue input template xlsx.

    Writes a Venue-Input sheet with column headers and example rows pre-filled
    with the Available Slots formula so staff can adjust times and see the cell
    update automatically.
    """
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill, Font, Alignment
    from openpyxl.utils import get_column_letter
    from schedule_workbook import ScheduleWorkbookBuilder
    from config import (
        DATA_DIR, VENUE_TEMPLATE_FILENAME,
        POD_RESOURCE_TYPE_TENNIS, POD_RESOURCE_TYPE_PICKLEBALL,
        POD_RESOURCE_TYPE_TABLE_TENNIS, POD_RESOURCE_TYPE_BADMINTON,
        GYM_RESOURCE_TYPE_BASKETBALL, GYM_RESOURCE_TYPE_VOLLEYBALL,
        SCHEDULE_SKETCH_COLOR_HEADER, SCHEDULE_SKETCH_COLOR_SECTION,
    )

    if output_path is None:
        output_path = DATA_DIR / VENUE_TEMPLATE_FILENAME

    wb = Workbook()

    # ── Venue-Input sheet ──────────────────────────────────────────────────────
    ws = wb.active
    ws.title = "Venue-Input"

    # Columns: Day is new (col 5); Exclusive Venue Group added at end before Notes
    headers = [
        "Pod Name", "Venue Name", "Resource Type", "Quantity",
        "Day",
        "Date", "Start Time", "Last Start Time", "Slot Minutes",
        "Available Slots", "Exclusive Venue Group", "Contact", "Cost", "Notes",
    ]
    # Column letter helpers (1-based)
    # D=Quantity(4), G=Start Time(7), H=Last Start Time(8), I=Slot Minutes(9), J=Available Slots(10)

    header_fill = PatternFill("solid", fgColor=SCHEDULE_SKETCH_COLOR_HEADER)
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx, header in enumerate(headers, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    # Example rows: (pod, venue, resource_type, qty, day, date, start_hr, last_hr, slot_min, excl_group, contact, cost, notes)
    examples = [
        ("Main Gym",             "Church Main Gym",  GYM_RESOURCE_TYPE_BASKETBALL, 1, "Sat-1", "2026-07-18", 8,  20, 60, "Main Gym", "TBD", "TBD", "BB or VB — set Gym-Modes"),
        ("Main Gym",             "Church Main Gym",  GYM_RESOURCE_TYPE_VOLLEYBALL, 2, "Sat-1", "2026-07-18", 8,  20, 60, "Main Gym", "TBD", "TBD", "BB or VB — set Gym-Modes"),
        ("North OC Tennis Pod",  "City Park",        POD_RESOURCE_TYPE_TENNIS,     4, "Sun-1", "2026-07-19", 13, 18, 60, "",         "TBD", "TBD", "Staff verified usable"),
        ("Pickleball Pod A",     "Community Center", POD_RESOURCE_TYPE_PICKLEBALL, 6, "Sun-1", "2026-07-19", 13, 18, 45, "",         "TBD", "TBD", "Includes 35+"),
        ("Indoor Table Pod",     "Church Hall",      POD_RESOURCE_TYPE_TABLE_TENNIS, 6, "Sun-2", "2026-07-26", 18, 21, 30, "",       "TBD", "TBD", "Includes 35+"),
        ("Badminton Pod",        "School Gym",       POD_RESOURCE_TYPE_BADMINTON,  4, "Sun-2", "2026-07-26", 18, 21, 45, "",         "TBD", "TBD", "Staff verified usable"),
    ]

    for row_idx, ex in enumerate(examples, start=2):
        pod, venue, rtype, qty, day, date, start_hr, last_hr, slot_min, excl_group, contact, cost, notes = ex
        # Col positions: 1=Pod,2=Venue,3=ResourceType,4=Qty,5=Day,6=Date,7=StartTime,8=LastStart,9=SlotMin,10=AvailSlots,11=ExclGroup,12=Contact,13=Cost,14=Notes
        row_vals = [pod, venue, rtype, qty, day, date, start_hr, last_hr, slot_min, None, excl_group, contact, cost, notes]
        for col_idx, val in enumerate(row_vals, start=1):
            if col_idx == 10:  # Available Slots — formula; D=col4, G=col7, H=col8, I=col9
                cell = ws.cell(
                    row=row_idx, column=col_idx,
                    value=f"=D{row_idx}*(((H{row_idx}-G{row_idx})*60/I{row_idx})+1)",
                )
            else:
                ws.cell(row=row_idx, column=col_idx, value=val)

    # Column widths
    col_widths = [22, 22, 24, 10, 8, 12, 12, 16, 14, 16, 22, 16, 10, 28]
    for i, w in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # Help note below examples
    note_row = len(examples) + 3
    ws.cell(
        row=note_row, column=1,
        value=(
            "Available Slots formula: =D*(((H-G)*60/I)+1) "
            "where D=Quantity, G=Start Time (decimal hour), H=Last Start Time (decimal hour), I=Slot Minutes. "
            "Day: use Sat-1, Sun-1, Sat-2, or Sun-2.  "
            "Exclusive Venue Group: same label on all rows sharing a physical gym (e.g. 'Main Gym'). "
            "Leave blank for standalone courts.  Add one row per resource type per day."
        ),
    )

    # ── Gym-Modes sheet ───────────────────────────────────────────────────────
    gm_ws = wb.create_sheet(title="Gym-Modes")

    gm_headers = [
        "Gym Name", "Basketball Courts", "Volleyball Courts",
        "Badminton Courts", "Pickleball Courts", "Soccer Fields",
    ]
    for col_idx, header in enumerate(gm_headers, start=1):
        cell = gm_ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")

    gm_examples = [
        ("Main Gym",   1, 2, 0, 0, 0),
        ("Side Gym",   0, 0, 4, 2, 0),
    ]
    for row_idx, ex in enumerate(gm_examples, start=2):
        for col_idx, val in enumerate(ex, start=1):
            gm_ws.cell(row=row_idx, column=col_idx, value=val)

    gm_col_widths = [22, 20, 20, 18, 18, 14]
    for i, w in enumerate(gm_col_widths, start=1):
        gm_ws.column_dimensions[get_column_letter(i)].width = w

    gm_note_row = len(gm_examples) + 3
    gm_ws.cell(
        row=gm_note_row, column=1,
        value=(
            "One row per physical gym that can switch between sport modes.  "
            "Gym Name must match the Exclusive Venue Group value in Venue-Input.  "
            "Enter the number of courts each mode provides.  Use 0 if a mode is not available."
        ),
    )

    # ── Playoff-Slots sheet (stub) ─────────────────────────────────────────────
    ps_ws = wb.create_sheet(title="Playoff-Slots")
    ps_headers = ["game_id", "event", "stage", "resource_id", "slot"]
    for col_idx, header in enumerate(ps_headers, start=1):
        cell = ps_ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center")
    ps_col_widths = [18, 30, 8, 18, 14]
    for i, w in enumerate(ps_col_widths, start=1):
        ps_ws.column_dimensions[get_column_letter(i)].width = w
    ps_ws.cell(
        row=3, column=1,
        value=(
            "Add one row per playoff game (QF, Semi, Final, 3rd).  "
            "resource_id and slot must match generated values — see SCHEDULE-HOW-TO.md."
        ),
    )

    try:
        ScheduleWorkbookBuilder._stamp_known_tab_statuses(wb)
        wb.save(output_path)
        logger.info(f"Venue input template written to: {output_path}")
        return True
    except OSError as e:
        logger.error(f"Failed to write venue template to {output_path}: {e}")
        return False


def _log_json_block(title: str, payload) -> None:
    """Log structured JSON payloads in a readable block."""
    logger.info("=" * 60)
    logger.info(title)
    logger.info("=" * 60)
    logger.info(json.dumps(payload, indent=2, ensure_ascii=False, default=str))


def inspect_person(chm_id: str) -> bool:
    """Inspect one ChMeetings person ID and related WordPress records.

    This is intentionally read-only and operator-friendly. If the ChMeetings
    record is gone, it still looks for any matching WordPress participant so we
    can identify who the stale ID used to belong to.
    """
    logger.info(f"Inspecting ChMeetings person ID: {chm_id}")
    found_any = False

    with ChMeetingsConnector() as chm_connector:
        if not chm_connector.authenticate():
            logger.error("Failed to authenticate with ChMeetings for inspect-person")
        else:
            person = chm_connector.get_person(chm_id)
            if person:
                found_any = True
                _log_json_block(f"ChMeetings person {chm_id}", person)
            elif chm_connector.last_get_person_status == "not_found":
                logger.warning(f"ChMeetings person {chm_id} returned 404 Not Found.")
            else:
                logger.warning(f"Could not retrieve ChMeetings person {chm_id}. Check logs above for details.")

    with WordPressConnector() as wp_connector:
        participants = wp_connector.get_participants(
            params={"chmeetings_id": chm_id, "per_page": 100}
        )

        if not participants:
            logger.info(f"No WordPress participants found with chmeetings_id={chm_id}.")
            return found_any

        found_any = True
        _log_json_block(f"WordPress participants matching chmeetings_id={chm_id}", participants)

        for participant in participants:
            wp_participant_id = participant.get("participant_id")
            if not wp_participant_id:
                continue

            rosters = wp_connector.get_rosters(params={"participant_id": wp_participant_id})
            approvals = wp_connector.get_approvals(params={"participant_id": wp_participant_id})
            validation_issues = wp_connector.get_validation_issues(params={"participant_id": wp_participant_id})

            _log_json_block(f"WordPress rosters for participant_id={wp_participant_id}", rosters)
            _log_json_block(f"WordPress approvals for participant_id={wp_participant_id}", approvals)
            _log_json_block(
                f"WordPress validation issues for participant_id={wp_participant_id}",
                validation_issues,
            )

    return found_any
    
def main() -> None:
    """Main entry point for the VAYSF middleware."""
    args = parse_args()
    logger.info(f"Executing command: {args.command}")

# START --- Modified main() function's sync block in main.py ---
    if args.command == "sync":
        # Retrieve chm_id from args. It will be None if not provided.
        participant_chm_id = args.chm_id if hasattr(args, 'chm_id') else None

        # Optional: Add a check or warning if --chm-id is used with a sync type other than 'participants'  or 'approvals'
        if participant_chm_id and args.type not in ["participants", "approvals"]: # Ensure "approvals" is in this list
            logger.warning(f"--chm-id '{participant_chm_id}' was provided with sync type '{args.type}'. "
                           "The --chm-id argument is only used when --type is 'participants' or 'approvals'. "
                           "The specified ID will be ignored for this operation.")
            # Reset to None if not applicable to ensure run_sync behaves as expected for other types or let run_sync handle the warning as implemented above.
            # For clarity here, if it's not for 'participants', it shouldn't be passed as a specific ID.
            # However, run_sync already has a conditional warning for 'full' type.
            # Let's pass it and let run_sync decide.

        excel_fallback = args.excel_fallback if hasattr(args, 'excel_fallback') else False
        manager = SyncManager()
        with manager:
            # Pass the participant_chm_id and excel_fallback to run_sync
            success = run_sync(manager, args.type, chm_id=participant_chm_id, excel_fallback=excel_fallback)
# END --- Modified main() function's sync block in main.py ---
    elif args.command == "sync-churches":
        if not os.path.exists(args.file):
            logger.error(f"Excel file not found at {args.file}")
            success = False
        else:
            with SyncManager() as manager:
                success = manager.sync_churches_from_excel(args.file)  # Fixed
    elif args.command == "assign-groups":
        from group_assignment import assign_people_to_church_team_groups
        dry_run = getattr(args, "dry_run", False)
        success = assign_people_to_church_team_groups(
            dry_run=dry_run,
            source_file=getattr(args, "file", None),
            chm_ids=getattr(args, "chm_id", None),
            church_codes=getattr(args, "church_code", None),
        )
        if success:
            if dry_run:
                logger.info("Dry-run complete. Check data/church_team_assignments.xlsx for the preview.")
            else:
                logger.info("Group assignment complete. Check data/church_team_assignments.xlsx for the audit log.")
    elif args.command == "audit-form-people":
        from group_assignment import audit_form_people
        if not os.path.exists(args.file):
            logger.error(f"Individual Application export not found at {args.file}")
            success = False
        else:
            success = audit_form_people(args.file)
            if success:
                logger.info("Form/People audit complete. Check data/form_people_audit.xlsx for the audit log.")
    elif args.command == "repair-form-people":
        from group_assignment import repair_form_people
        if not os.path.exists(args.file):
            logger.error(f"Individual Application export not found at {args.file}")
            success = False
        else:
            counts = repair_form_people(
                args.file,
                dry_run=args.dry_run,
                chm_email=args.chm_email,
                execute=args.execute,
            )
            success = counts is not None and counts.get("errored", 0) == 0
            if args.dry_run:
                logger.info(
                    f"Dry-run complete — would create {counts.get('dry_run', 0)}, "
                    f"skip {counts.get('skipped_matched', 0)} already-matched, "
                    f"block {counts.get('blocked', 0)}. "
                    "Check data/form_people_repair.xlsx for details."
                )
            else:
                logger.info(
                    f"Repair complete — created {counts.get('created', 0)}, "
                    f"skipped {counts.get('skipped_matched', 0)} already-matched, "
                    f"blocked {counts.get('blocked', 0)}, "
                    f"errored {counts.get('errored', 0)}. "
                    "Check data/form_people_repair.xlsx for details."
                )
    elif args.command == "clear-team-groups":
        from group_assignment import clear_team_groups
        success = clear_team_groups(
            church_code=args.church_code,
            dry_run=args.dry_run,
            execute=args.execute,
        )
        if success:
            if args.dry_run:
                logger.info("Dry-run complete. Check data/team_group_clearing_audit.xlsx for the preview.")
            else:
                logger.info("Team-group clearing complete. Check data/team_group_clearing_audit.xlsx for the audit log.")
    elif args.command == "audit-team-groups":
        from group_assignment import audit_team_groups
        success = audit_team_groups(church_code=args.church_code,
                                    remove_orphans=args.remove_orphans)
        if success:
            logger.info("Team-group audit complete. Check data/team_group_orphan_audit.xlsx for the audit log.")
    elif args.command == "apply-aliases":
        from sync.alias_reconciler import apply_aliases
        success = apply_aliases(execute=args.execute)
    elif args.command == "find-duplicates":
        from sync.duplicate_finder import DuplicateFinder

        # WordPress only, and only reads: this command proposes (guardrail G3).
        with WordPressConnector() as wp_conn:
            summary = DuplicateFinder(wp_conn).run(output_file=args.output)
            success = summary["error"] == 0
    elif args.command == "export-church-teams":
        output_path = Path(args.output) 
        try:
            output_path.mkdir(parents=True, exist_ok=True)
            logger.info(f"Report output directory set to: {output_path.resolve()}")
        except OSError as e:
            logger.error(f"Failed to create report output directory {output_path}: {e}")
            success = False
        else:
            try:
                # ChurchTeamsExporter is a context manager
                with ChurchTeamsExporter() as exporter: 
                    success = exporter.generate_reports( 
                        target_church_code=args.church_code,
                        output_dir=output_path,
                        force_resend_pending=args.force_resend_pending,
                        force_resend_validated1=args.force_resend_validated1,
                        force_resend_validated2=args.force_resend_validated2,
                        dry_run=args.dry_run,
                        target_resend_chm_id=args.chm_id,
                    )
                if success: 
                    logger.info(f"Church team reports generated successfully in {output_path.resolve()}.")
                else:
                    logger.error("Failed to generate church team reports (exporter returned False).")
            except Exception as e:
                logger.error(f"An exception occurred during report export: {e}", exc_info=True)
                success = False
    elif args.command == "solve-schedule":
        from scheduler import run_solve_schedule
        input_path = Path(args.input) if args.input else DATA_DIR / "schedule_input.json"
        output_path = Path(args.output) if args.output else DATA_DIR / "schedule_output.json"
        exit_code = run_solve_schedule(input_path, output_path)
        sys.exit(exit_code)
    elif args.command == "diagnose-schedule":
        from schedule_diagnostics import run_diagnose_schedule
        input_path = Path(args.input) if args.input else _default_schedule_json_path("schedule_input.json")
        if args.schedule_output:
            schedule_output_path = Path(args.schedule_output)
        else:
            default_output = _default_schedule_json_path("schedule_output.json")
            schedule_output_path = default_output if default_output.exists() else None
        diagnostics_path = Path(args.output) if args.output else None
        exit_code = run_diagnose_schedule(
            input_path,
            schedule_output_path=schedule_output_path,
            output_path=diagnostics_path,
        )
        sys.exit(exit_code)
    elif args.command == "produce-schedule":
        from schedule_workbook import ScheduleWorkbookBuilder
        so_path = Path(args.schedule_output) if args.schedule_output else DATA_DIR / "schedule_output.json"
        si_path = Path(args.schedule_input)  if args.schedule_input  else DATA_DIR / "schedule_input.json"
        if args.output:
            out_path = Path(args.output)
        else:
            today = datetime.date.today().strftime("%Y-%m-%d")
            out_path = Path(EXPORT_DIR) / f"VAYSF_Schedule_{today}.xlsx"
        from schedule_contracts import (
            ScheduleContractError,
            validate_output_against_input,
            validate_schedule_input,
            validate_schedule_output,
        )
        try:
            parsed: dict[str, dict] = {}
            for label, json_path in (
                ("schedule_output", so_path), ("schedule_input", si_path),
            ):
                try:
                    parsed[label] = json.loads(json_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    # Surface a damaged event-week file as a controlled
                    # contract failure, not a traceback.
                    raise ScheduleContractError(
                        json_path.name, [f"not valid JSON: {exc}"]
                    ) from exc
            so_data = parsed["schedule_output"]
            si_data = parsed["schedule_input"]
            for warning in validate_schedule_input(si_data):
                logger.warning(f"schedule_input contract: {warning}")
            for warning in validate_schedule_output(so_data):
                logger.warning(f"schedule_output contract: {warning}")
            for warning in validate_output_against_input(so_data, si_data):
                logger.warning(f"schedule_output contract: {warning}")
        except FileNotFoundError as exc:
            logger.error(f"export-schedule: required file not found — {exc.filename}")
            success = False
        except ScheduleContractError as exc:
            logger.error(
                f"produce-schedule: {exc.file_label} failed contract validation "
                f"with {len(exc.errors)} error(s):"
            )
            for violation in exc.errors:
                logger.error(f"  - {violation}")
            success = False
        else:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            ScheduleWorkbookBuilder.write_schedule_output_workbook(
                out_path, so_data, si_data
            )
            logger.info(f"Schedule Excel written to: {out_path.resolve()}")
            success = True
    elif args.command == "publish-schedule":
        from schedule_publisher import run_publish_schedule
        input_path = Path(args.input) if args.input else _default_schedule_json_path("schedule_input.json")
        schedule_output_path = Path(args.schedule_output) if args.schedule_output else _default_schedule_json_path("schedule_output.json")
        if args.force_cancel and not args.execute:
            logger.error("publish-schedule: --force-cancel requires --execute")
            sys.exit(1)
        with WordPressConnector() as wp_conn:
            exit_code = run_publish_schedule(
                schedule_input_path=input_path,
                schedule_output_path=schedule_output_path,
                wp_connector=wp_conn,
                dry_run=args.dry_run,
                force_cancel=args.force_cancel,
                allow_partial=args.allow_partial,
                audit_output_path=Path(args.output) if args.output else None,
            )
        sys.exit(exit_code)
    elif args.command == "build-schedule-workbook":
        from schedule_workbook import ScheduleWorkbookBuilder
        si_path = _resolve_build_schedule_input_path(
            args.input_json,
            args.input_xlsx,
        )
        if args.output:
            out_path = Path(args.output)
        else:
            today = datetime.date.today().strftime("%Y-%m-%d")
            out_path = Path(EXPORT_DIR) / f"Schedule_Workbook_{today}.xlsx"
        try:
            schedule_input = json.loads(si_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            logger.error(f"build-schedule-workbook: schedule_input.json not found at {si_path}")
            success = False
        else:
            builder = ScheduleWorkbookBuilder()
            context_xlsx = _resolve_build_schedule_context_xlsx(
                args.input_xlsx,
                si_path,
            )
            if context_xlsx:
                logger.info(
                    f"build-schedule-workbook: using roster context workbook {context_xlsx}"
                )
            else:
                logger.warning(
                    "build-schedule-workbook: no Church_Team_Status_ALL workbook found; "
                    "Venue-Estimator / pod planning tabs will be empty until one is available."
                )
            roster_rows, validation_rows = builder.read_roster_validation_rows(
                context_xlsx
            )
            out_path.parent.mkdir(parents=True, exist_ok=True)
            pool_assignments_path = _resolve_pool_assignments_sidecar_path(
                args.pool_assignments,
                out_path,
            )
            builder.write_schedule_workbook(
                out_path,
                roster_rows,
                validation_rows,
                schedule_input,
                venue_input_path=None,
                pool_assignment_path=pool_assignments_path,
            )
            logger.info(f"Schedule workbook written to: {out_path.resolve()}")
            success = True
    elif args.command == "assign-pools":
        from schedule_workbook import ScheduleWorkbookBuilder

        workbook_path = Path(args.workbook)
        output_path = Path(args.output) if args.output else workbook_path
        pool_assignments_path = _resolve_pool_assignments_sidecar_path(
            args.pool_assignments,
            output_path,
        )
        if not workbook_path.exists():
            logger.error(f"assign-pools: workbook not found at {workbook_path}")
            success = False
        else:
            builder = ScheduleWorkbookBuilder()
            builder.refresh_pool_assignments(
                workbook_path,
                output_path=output_path,
                sidecar_path=pool_assignments_path,
            )
            logger.info(f"Pool assignments refreshed in: {output_path.resolve()}")
            success = True
    elif args.command == "import-team-matchups":
        from schedule_workbook import ScheduleWorkbookBuilder
        from scheduling import manual_matchups

        workbook_path = (
            Path(args.workbook)
            if args.workbook
            else manual_matchups.default_workbook_path(DATA_DIR)
        )
        output_path = (
            Path(args.output)
            if args.output
            else manual_matchups.default_sidecar_path(Path(EXPORT_DIR))
        )
        builder = ScheduleWorkbookBuilder()
        context_xlsx = Path(args.input_xlsx) if args.input_xlsx else None
        if context_xlsx is None:
            context_xlsx = _find_latest_all_workbook(output_path.parent)
            if context_xlsx is None and Path(EXPORT_DIR) != output_path.parent:
                context_xlsx = _find_latest_all_workbook(Path(EXPORT_DIR))

        roster_rows = None
        if context_xlsx:
            logger.info(f"import-team-matchups: using roster context workbook {context_xlsx}")
            roster_rows, _validation_rows = builder.read_roster_validation_rows(context_xlsx)
        else:
            logger.warning(
                "import-team-matchups: no Church_Team_Status_ALL workbook found; "
                "team-code validation against the roster will be skipped."
            )

        payload = manual_matchups.build_manual_matchup_payload(
            workbook_path,
            roster_rows=roster_rows,
            active_sheets=args.sheet,
        )
        for line in manual_matchups.summarize_payload_for_log(payload):
            logger.info(line)
        validation = payload.get("validation", {}) or {}
        for warning in validation.get("warnings", []) or []:
            logger.warning(f"manual matchup validation: {warning}")
        errors = validation.get("errors", []) or []
        if errors:
            logger.error(
                f"manual matchup validation failed with {len(errors)} error(s):"
            )
            for error in errors:
                logger.error(f"  - {error}")
            success = False
        else:
            manual_matchups.write_manual_matchup_sidecar(payload, output_path)
            logger.info(f"Manual team matchup sidecar written to: {output_path.resolve()}")
            success = True
    elif args.command == "import-master-schedule":
        from scheduling import master_schedule

        workbook_path = (
            Path(args.workbook)
            if args.workbook
            else master_schedule.default_workbook_path(DATA_DIR)
        )
        output_path = (
            Path(args.output)
            if args.output
            else master_schedule.default_sidecar_path(Path(EXPORT_DIR))
        )
        schedule_input_path = (
            Path(args.schedule_input)
            if args.schedule_input
            else _default_schedule_json_path("schedule_input.json")
        )

        if not workbook_path.exists():
            logger.error(f"import-master-schedule: workbook not found at {workbook_path}")
            success = False
        else:
            games = resources = None
            if schedule_input_path.exists():
                try:
                    schedule_input = json.loads(
                        schedule_input_path.read_text(encoding="utf-8")
                    )
                except json.JSONDecodeError as exc:
                    logger.error(
                        f"import-master-schedule: schedule_input.json is not valid JSON "
                        f"at {schedule_input_path}: {exc}"
                    )
                    success = False
                else:
                    games = schedule_input.get("games", []) or []
                    resources = schedule_input.get("resources", []) or []
                    logger.info(
                        "import-master-schedule: validating against "
                        f"{schedule_input_path} ({len(games)} game(s), "
                        f"{len(resources)} resource(s))"
                    )
                    success = True
            else:
                logger.warning(
                    "import-master-schedule: no schedule_input.json found at "
                    f"{schedule_input_path}; writing parse-only sidecar."
                )
                success = True

            if success:
                payload = master_schedule.build_master_schedule_payload(
                    workbook_path,
                    games=games,
                    resources=resources,
                )
                for line in master_schedule.summarize_payload_for_log(payload):
                    logger.info(line)
                diagnostics = payload.get("diagnostics", {}) or {}
                for warning in diagnostics.get("warnings", []) or []:
                    logger.warning(f"master schedule import: {warning}")
                validation = payload.get("validation", {}) or {}
                for warning in validation.get("warnings", []) or []:
                    logger.warning(f"master schedule validation: {warning}")
                errors = list(diagnostics.get("errors", []) or [])
                errors.extend(validation.get("errors", []) or [])
                if errors:
                    logger.error(
                        f"master schedule import failed with {len(errors)} error(s):"
                    )
                    for error in errors:
                        logger.error(f"  - {error}")
                    success = False
                else:
                    master_schedule.write_master_schedule_sidecar(payload, output_path)
                    logger.info(
                        "Manual schedule override sidecar written to: "
                        f"{output_path.resolve()}"
                    )
                    success = True
    elif args.command == "import-match-schedule-overrides":
        from schedule_workbook import ScheduleWorkbookBuilder
        from scheduling import match_schedule_overrides

        workbook_path = (
            Path(args.workbook)
            if args.workbook
            else match_schedule_overrides.default_workbook_path(DATA_DIR)
        )
        events = (
            [code.strip().upper() for code in args.events.split(",") if code.strip()]
            if args.events
            else list(match_schedule_overrides.DEFAULT_EVENT_CODES)
        )
        default_audit_path = Path(EXPORT_DIR) / "match_schedule_overrides.audit.json"
        output_path = (
            Path(args.output)
            if args.output
            else (
                default_audit_path
                if args.dry_run
                else match_schedule_overrides.default_sidecar_path(Path(EXPORT_DIR))
            )
        )
        schedule_input_path = (
            Path(args.schedule_input)
            if args.schedule_input
            else _default_schedule_json_path("schedule_input.json")
        )

        if not workbook_path.exists():
            logger.error(f"import-match-schedule-overrides: workbook not found at {workbook_path}")
            success = False
        else:
            context_xlsx = Path(args.input_xlsx) if args.input_xlsx else None
            if context_xlsx is None:
                context_xlsx = _find_latest_all_workbook(output_path.parent)
                if context_xlsx is None and Path(EXPORT_DIR) != output_path.parent:
                    context_xlsx = _find_latest_all_workbook(Path(EXPORT_DIR))
            roster_rows = None
            if context_xlsx:
                logger.info(f"import-match-schedule-overrides: using roster context workbook {context_xlsx}")
                builder = ScheduleWorkbookBuilder()
                roster_rows, _validation_rows = builder.read_roster_validation_rows(context_xlsx)
            else:
                logger.warning(
                    "import-match-schedule-overrides: no Church_Team_Status_ALL workbook found; "
                    "team-code validation against the roster will be skipped."
                )

            games = resources = None
            if schedule_input_path.exists():
                try:
                    schedule_input = json.loads(schedule_input_path.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    logger.error(
                        f"import-match-schedule-overrides: schedule_input.json is not valid JSON "
                        f"at {schedule_input_path}: {exc}"
                    )
                    success = False
                else:
                    games = schedule_input.get("games", []) or []
                    resources = schedule_input.get("resources", []) or []
                    logger.info(
                        "import-match-schedule-overrides: cross-referencing against "
                        f"{schedule_input_path} ({len(games)} game(s), {len(resources)} resource(s))"
                    )
                    success = True
            else:
                logger.warning(
                    "import-match-schedule-overrides: no schedule_input.json found at "
                    f"{schedule_input_path}; pairings will be created from the visual schedule "
                    "without cross-referencing generated pool games."
                )
                success = True

            if success:
                payload = match_schedule_overrides.build_match_schedule_overrides_payload(
                    workbook_path,
                    events=events,
                    roster_rows=roster_rows,
                    games=games,
                    resources=resources,
                )
                for line in match_schedule_overrides.summarize_payload_for_log(payload):
                    logger.info(line)
                diagnostics = payload.get("diagnostics", {}) or {}
                for warning in diagnostics.get("unmapped_cells", []) or []:
                    logger.warning(f"match schedule overrides: {warning}")
                validation = payload.get("validation", {}) or {}
                for warning in validation.get("warnings", []) or []:
                    logger.warning(f"match schedule overrides validation: {warning}")
                errors = list(diagnostics.get("errors", []) or [])
                errors.extend(validation.get("errors", []) or [])
                if errors:
                    logger.error(
                        f"match schedule overrides import found {len(errors)} error(s):"
                    )
                    for error in errors:
                        logger.error(f"  - {error}")

                if args.dry_run:
                    match_schedule_overrides.write_match_schedule_overrides_sidecar(payload, output_path)
                    logger.info(f"Match schedule overrides audit written to: {output_path.resolve()}")
                    success = not errors
                elif errors:
                    success = False
                else:
                    match_schedule_overrides.write_match_schedule_overrides_sidecar(payload, output_path)
                    logger.info(f"Match schedule overrides sidecar written to: {output_path.resolve()}")
                    success = True
    elif args.command == "import-approved-games":
        from schedule_workbook import ScheduleWorkbookBuilder
        from schedule_contracts import (
            ScheduleContractError,
            validate_output_against_input,
            validate_schedule_input,
            validate_schedule_output,
        )
        from scheduling import approved_games

        main_schedule_path = (
            Path(args.main_schedule)
            if args.main_schedule
            else approved_games.default_main_schedule_path(DATA_DIR)
        )
        badminton_path = (
            Path(args.badminton)
            if args.badminton
            else approved_games.default_badminton_path(DATA_DIR)
        )
        soccer_path = (
            Path(args.soccer)
            if args.soccer
            else approved_games.default_soccer_path(DATA_DIR)
        )
        table_tennis_path = (
            Path(args.table_tennis)
            if args.table_tennis
            else approved_games.default_table_tennis_path(DATA_DIR)
        )
        schedule_input_path = (
            Path(args.schedule_input)
            if args.schedule_input
            else _default_schedule_json_path("schedule_input.json")
        )
        output_path = (
            Path(args.output)
            if args.output
            else (
                approved_games.default_audit_path(Path(EXPORT_DIR))
                if args.dry_run
                else approved_games.default_sidecar_path(Path(EXPORT_DIR))
            )
        )
        publish_input_path = (
            Path(args.publish_input)
            if args.publish_input
            else approved_games.default_publish_input_path(Path(EXPORT_DIR))
        )
        publish_output_path = (
            Path(args.publish_output)
            if args.publish_output
            else approved_games.default_publish_output_path(Path(EXPORT_DIR))
        )
        context_xlsx = Path(args.input_xlsx) if args.input_xlsx else None
        if context_xlsx is None:
            context_xlsx = _find_latest_all_workbook(output_path.parent)
            if context_xlsx is None and Path(EXPORT_DIR) != output_path.parent:
                context_xlsx = _find_latest_all_workbook(Path(EXPORT_DIR))

        roster_rows = None
        if context_xlsx:
            logger.info(f"import-approved-games: using roster context workbook {context_xlsx}")
            builder = ScheduleWorkbookBuilder()
            roster_rows, _validation_rows = builder.read_roster_validation_rows(context_xlsx)
        else:
            logger.warning(
                "import-approved-games: no Church_Team_Status_ALL workbook found; "
                "Table Tennis source-vs-roster validation will be skipped."
            )

        try:
            schedule_input = json.loads(schedule_input_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            logger.error(f"import-approved-games: schedule_input.json not found at {schedule_input_path}")
            success = False
        except json.JSONDecodeError as exc:
            logger.error(
                f"import-approved-games: schedule_input.json is not valid JSON "
                f"at {schedule_input_path}: {exc}"
            )
            success = False
        else:
            logger.info(
                "import-approved-games: validating against "
                f"{schedule_input_path} ({len(schedule_input.get('games', []) or [])} game(s), "
                f"{len(schedule_input.get('resources', []) or [])} resource(s))"
            )
            payload = approved_games.build_approved_games_payload(
                main_schedule_path=main_schedule_path,
                badminton_path=badminton_path,
                soccer_path=soccer_path,
                table_tennis_path=table_tennis_path,
                venue_input_path=Path(args.venue_input) if args.venue_input else None,
                schedule_input=schedule_input,
                roster_rows=roster_rows,
                roster_context_path=context_xlsx,
                waive_table_tennis_discrepancy=args.waive_table_tennis_discrepancy,
            )
            for line in approved_games.summarize_payload_for_log(payload):
                logger.info(line)
            validation = payload.get("validation", {}) or {}
            for warning in validation.get("warnings", []) or []:
                logger.warning(f"approved games validation: {warning}")
            errors = list(validation.get("errors", []) or [])

            if not errors:
                publish_input = payload["publish_artifacts"]["schedule_input"]
                publish_output = payload["publish_artifacts"]["schedule_output"]
                try:
                    for warning in validate_schedule_input(publish_input):
                        logger.warning(f"approved publish input contract: {warning}")
                    for warning in validate_schedule_output(publish_output):
                        logger.warning(f"approved publish output contract: {warning}")
                    for warning in validate_output_against_input(publish_output, publish_input):
                        logger.warning(f"approved publish artifacts contract: {warning}")
                except ScheduleContractError as exc:
                    errors.append(str(exc))

            if errors:
                logger.error(f"approved games import found {len(errors)} error(s):")
                for error in errors:
                    logger.error(f"  - {error}")

            if args.dry_run:
                approved_games.write_json(payload, output_path)
                logger.info(f"Approved games audit written to: {output_path.resolve()}")
                success = not errors
            elif errors:
                success = False
            else:
                approved_games.write_json(payload, output_path)
                approved_games.write_json(
                    payload["publish_artifacts"]["schedule_input"],
                    publish_input_path,
                )
                approved_games.write_json(
                    payload["publish_artifacts"]["schedule_output"],
                    publish_output_path,
                )
                logger.info(f"Approved games sidecar written to: {output_path.resolve()}")
                logger.info(f"Approved publish schedule_input written to: {publish_input_path.resolve()}")
                logger.info(f"Approved publish schedule_output written to: {publish_output_path.resolve()}")
                success = True
    elif args.command == "optimize-approved-schedule":
        from scheduling import approved_games, schedule_repair

        export_base = Path(EXPORT_DIR) if EXPORT_DIR else DATA_DIR
        repair_kwargs = {}
        if args.timeout is not None:
            repair_kwargs["timeout_seconds"] = args.timeout
        exit_code = schedule_repair.run_optimize_approved_schedule(
            input_path=(
                Path(args.input) if args.input
                else _default_schedule_json_path("schedule_input.json")
            ),
            baseline_path=(
                Path(args.baseline) if args.baseline
                else approved_games.default_sidecar_path(export_base)
            ),
            comparison_path=(
                Path(args.comparison) if args.comparison
                else schedule_repair.default_comparison_path(export_base)
            ),
            output_path=(
                Path(args.output) if args.output
                else schedule_repair.default_output_path(export_base)
            ),
            workbook_path=(
                Path(args.workbook) if args.workbook
                else schedule_repair.default_workbook_path(export_base)
            ),
            execute=args.execute,
            repair_events=args.repair_events,
            allow_cross_day=args.allow_cross_day,
            max_move_minutes=args.max_move_minutes,
            max_moves=args.max_moves,
            movement_priority=args.movement_priority,
            rest_policy=args.rest_policy,
            rest_window_minutes=args.rest_window_minutes,
            frontier=not args.no_frontier,
            **repair_kwargs,
        )
        sys.exit(exit_code)
    elif args.command == "reconcile-approved-schedules":
        from scheduling import approved_games, approved_reconciliation

        venue_input_path = (
            Path(args.venue_input)
            if args.venue_input
            else approved_reconciliation.default_venue_input_path(DATA_DIR)
        )
        audit_path = (
            Path(args.audit)
            if args.audit
            else approved_reconciliation.default_audit_path(Path(EXPORT_DIR) if EXPORT_DIR else DATA_DIR)
        )
        payload = approved_reconciliation.build_reconciliation_payload(
            main_schedule_path=(
                Path(args.main_schedule) if args.main_schedule
                else approved_games.default_main_schedule_path(DATA_DIR)
            ),
            badminton_path=(
                Path(args.badminton) if args.badminton
                else approved_games.default_badminton_path(DATA_DIR)
            ),
            soccer_path=(
                Path(args.soccer) if args.soccer
                else approved_games.default_soccer_path(DATA_DIR)
            ),
            table_tennis_path=(
                Path(args.table_tennis) if args.table_tennis
                else approved_games.default_table_tennis_path(DATA_DIR)
            ),
            venue_input_path=venue_input_path,
            waive_table_tennis_discrepancy=args.waive_table_tennis_discrepancy,
        )
        for line in approved_reconciliation.summarize_payload_for_log(payload):
            logger.info(line)
        issues = payload.get("issues", {}) or {}
        for warning in issues.get("warnings", []) or []:
            logger.warning(f"reconcile-approved-schedules: {warning['message']}")
        errors = issues.get("errors", []) or []
        for error in errors:
            logger.error(f"reconcile-approved-schedules: {error['message']}")
        approved_reconciliation.write_audit(payload, audit_path)
        logger.info(f"Reconciliation audit written to: {audit_path.resolve()}")

        if args.dry_run:
            success = not errors
            if not errors:
                logger.info("Dry run clean; rerun with --execute to update venue_input.xlsx.")
        elif errors:
            logger.error(
                f"reconcile-approved-schedules: {len(errors)} error(s); venue_input.xlsx was NOT changed."
            )
            success = False
        else:
            result = approved_reconciliation.apply_reconciliation(payload, venue_input_path)
            if result["changed"]:
                logger.info(f"Backup written to: {result['backup']}")
                logger.info(f"Reconciled venue input written to: {venue_input_path.resolve()}")
            else:
                logger.info("venue_input.xlsx already matches the approved schedules; nothing to change.")
            success = True
    elif args.command == "generate-venue-template":
        out = Path(args.output) if args.output else None
        success = generate_venue_template(out)
        if success:
            logger.info("Venue input template created. Copy it to data/venue_input.xlsx, fill in your pod details, then re-run export-church-teams.")
    elif args.command == "config":
        success = validate_config()
    elif args.command == "schedule":
        run_scheduled_sync(args.interval, args.daemon)
        success = True  # No exit until interrupted
    elif args.command == "test":
        success = test_connectivity(args.system, args.test_type, args.test_email)
    elif args.command == "inspect-person":
        success = inspect_person(args.chm_id)
    elif args.command == "upload-person-photo":
        from photo_repair import upload_person_photo

        summary = upload_person_photo(
            args.chm_id,
            photo_file=args.photo_file,
            photo_url=args.photo_url,
            dry_run=args.dry_run,
            execute=args.execute,
        )
        if args.dry_run:
            success = bool(summary["validated"])
        else:
            success = bool(summary["uploaded"] and summary["confirmed_photo"])
    elif args.command == "approval-drift-history":
        from approval_drift_history import find_latest_status_workbook, run as run_drift_history

        workbook_path = Path(args.file) if args.file else find_latest_status_workbook(
            Path(EXPORT_DIR),
            DATA_DIR,
        )
        if not workbook_path:
            logger.error(
                "approval-drift-history: no Church_Team_Status_ALL_*.xlsx workbook found; "
                "pass --file explicitly."
            )
            success = False
        else:
            output_path = (
                Path(args.output)
                if args.output
                else Path(EXPORT_DIR) / "approval_drift_history.xlsx"
            )
            try:
                summary = run_drift_history(
                    workbook_path=workbook_path,
                    logs_dir=Path(args.logs_dir),
                    output_path=output_path,
                    status=args.status,
                    church_code=args.church_code,
                    since=args.since,
                )
            except Exception as exc:
                logger.error(f"approval-drift-history failed: {exc}")
                success = False
            else:
                logger.info(
                    "approval-drift-history: "
                    f"{summary['participants']} participant(s), "
                    f"{summary['participants_with_history']} with local drift history, "
                    f"{summary['rows']} audit row(s)"
                )
                logger.info(f"Approval drift history written to: {summary['output']}")
                success = True
    elif args.command == "approval-drift-accept":
        from approval_drift_history import accept_reviewed_drift, find_latest_status_workbook

        workbook_path = Path(args.file) if args.file else find_latest_status_workbook(
            Path(EXPORT_DIR),
            DATA_DIR,
        )
        if not workbook_path:
            logger.error(
                "approval-drift-accept: no Church_Team_Status_ALL_*.xlsx workbook found; "
                "pass --file explicitly."
            )
            success = False
        else:
            output_path = (
                Path(args.output)
                if args.output
                else Path(EXPORT_DIR) / "approval_drift_acceptance.xlsx"
            )
            try:
                with WordPressConnector() as wp_conn:
                    summary = accept_reviewed_drift(
                        wordpress_connector=wp_conn,
                        workbook_path=workbook_path,
                        output_path=output_path,
                        church_code=args.church_code,
                        chm_id=args.chm_id,
                        status=args.status,
                        reason=args.reason,
                        execute=args.execute,
                        logs_dir=Path(args.logs_dir),
                        force_approved=args.force_approved,
                    )
            except Exception as exc:
                logger.error(f"approval-drift-accept failed: {exc}")
                success = False
            else:
                mode = "execute" if args.execute else "dry-run"
                logger.info(
                    f"approval-drift-accept ({mode}): "
                    f"{summary['targets']} target(s), "
                    f"{summary['accepted']} accepted, "
                    f"{summary['would_accept']} would_accept, "
                    f"{summary['skipped']} skipped/blocked, "
                    f"{summary['errors']} error(s)"
                )
                logger.info(f"Approval drift acceptance audit written to: {summary['output']}")
                success = summary["errors"] == 0
    elif args.command == "reset-season":
        if args.archive_only and args.reset_only:
            logger.error("--archive-only and --reset-only are mutually exclusive.")
            success = False
        elif args.probe:
            if not args.person_id:
                logger.error("--probe requires --person-id.")
                success = False
            else:
                with ChMeetingsConnector() as chm_conn, WordPressConnector() as wp_conn:
                    resetter = SeasonResetter(chm_conn, wp_conn)
                    success = resetter.probe_put_endpoint(args.person_id)
        else:
            with ChMeetingsConnector() as chm_conn, WordPressConnector() as wp_conn:
                resetter = SeasonResetter(chm_conn, wp_conn)
                success = resetter.run(
                    args.year,
                    dry_run=args.dry_run,
                    archive_only=args.archive_only,
                    reset_only=args.reset_only,
                    person_id=args.person_id,
                )
    elif args.command == "generate-badges":
        from badges import BadgeGenerator, BadgeRunner
        from pathlib import Path as _Path

        output_dir = _Path(args.output) if args.output else _Path(EXPORT_DIR)
        church_subdirs = args.output is None
        try:
            generator = BadgeGenerator(
                output_dir=output_dir,
                church_subdirs=church_subdirs,
            )
        except ValueError as exc:
            logger.error(f"Badge configuration error: {exc}")
            success = False
        else:
            with ChMeetingsConnector() as chm_conn, WordPressConnector() as wp_conn:
                runner = BadgeRunner(chm_conn, wp_conn, generator)
                success = runner.run(
                    church_code=args.church_code,
                    chm_id=args.chm_id,
                    dry_run=args.dry_run,
                    force=args.force,
                    upload=args.upload,
                    write_chmeetings_badge_url=args.write_chmeetings_badge_url,
                )
    elif args.command == "generate-scoresheets":
        from schedule_workbook import ScheduleWorkbookBuilder
        from scoresheets import (
            ScoreSheetError,
            enrich_roster_photos_from_workbook,
            load_roster_birthdates_from_workbook,
            write_basketball_scoresheets_pdf,
            write_bible_challenge_scoresheets_pdf,
            write_soccer_scoresheets_pdf,
            write_volleyball_scoresheets_pdf,
        )

        writer_by_sport = {
            "basketball": write_basketball_scoresheets_pdf,
            "bible-challenge": write_bible_challenge_scoresheets_pdf,
            "soccer": write_soccer_scoresheets_pdf,
            "volleyball": write_volleyball_scoresheets_pdf,
        }
        writer = writer_by_sport.get(args.sport)
        if writer is None:
            logger.error(f"generate-scoresheets: unsupported sport {args.sport!r}")
            success = False
        else:
            input_path = (
                Path(args.input)
                if args.input
                else _default_schedule_json_path("approved_schedule_input.json")
            )
            schedule_output_path = (
                Path(args.schedule_output)
                if args.schedule_output
                else _default_schedule_json_path("approved_schedule_output.json")
            )
            output_dir = Path(args.output) if args.output else Path(EXPORT_DIR) / "scoresheets"
            logo_path = Path(args.logo) if args.logo else None
            score_entry_base_url = args.score_entry_url
            context_xlsx = Path(args.input_xlsx) if args.input_xlsx else None
            if context_xlsx is None:
                context_xlsx = _find_latest_all_workbook(input_path.parent)
                if context_xlsx is None and Path(EXPORT_DIR) != input_path.parent:
                    context_xlsx = _find_latest_all_workbook(Path(EXPORT_DIR))

            roster_rows = []
            roster_birthdates = {}
            if context_xlsx:
                logger.info(f"generate-scoresheets: using roster context workbook {context_xlsx}")
                roster_rows, _validation_rows = ScheduleWorkbookBuilder.read_roster_validation_rows(context_xlsx)
                roster_rows = enrich_roster_photos_from_workbook(roster_rows, context_xlsx)
                # For the duplicate warning only; roster rows are not changed.
                roster_birthdates = load_roster_birthdates_from_workbook(context_xlsx)
            else:
                logger.warning(
                    "generate-scoresheets: no Church_Team_Status_ALL workbook found; "
                    f"{args.sport} roster tables will include blank writable rows."
                )

            try:
                pdf_path, page_count = writer(
                    schedule_input_path=input_path,
                    schedule_output_path=schedule_output_path,
                    output_dir=output_dir,
                    roster_rows=roster_rows,
                    roster_birthdates=roster_birthdates,
                    logo_path=logo_path,
                    score_entry_base_url=score_entry_base_url,
                    stage=args.stage,
                    game_keys=args.game_key,
                )
            except ScoreSheetError as exc:
                logger.error(f"generate-scoresheets: {exc}")
                success = False
            else:
                logger.info(
                    f"{args.sport.title()} score sheets written to: {pdf_path.resolve()} "
                    f"({page_count} page(s))"
                )
                success = True
    elif args.command == "check-consent":
        if not os.path.exists(args.file):
            logger.error(f"Consent export file not found at {args.file}")
            success = False
        else:
            from sync.consent_checker import ConsentChecker

            with ChMeetingsConnector() as chm_conn, WordPressConnector() as wp_conn:
                checker = ConsentChecker(chm_conn, wp_conn)
                summary = checker.run(
                    args.file,
                    dry_run=args.dry_run,
                    church_code=args.church_code,
                )
                success = summary["api_error"] == 0
    elif args.command == "investigate-consent-404s":
        from sync.consent_404_investigator import Consent404Investigator

        with ChMeetingsConnector() as chm_conn, WordPressConnector() as wp_conn:
            investigator = Consent404Investigator(chm_conn, wp_conn)
            summary = investigator.run(
                log_file=args.log_file,
                output_file=args.output,
            )
            success = summary["api_error"] == 0
    elif args.command == "check-forms-api":
        from forms_api_check import run_forms_api_check

        with ChMeetingsConnector() as chm_conn:
            success = run_forms_api_check(
                chm_conn,
                args.org_id,
                form_id=args.form_id,
                compare_file=args.compare_file,
            )
    else:
        logger.error(f"Unknown command: {args.command}")
        success = False

    sys.exit(0 if success else 1)

if __name__ == "__main__":
    main()
