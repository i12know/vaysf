# chmeetings/backend-connector.py

import os
import mimetypes
import requests
import time
from pathlib import Path
from typing import BinaryIO, Dict, List, Optional, Union, Any
from urllib.parse import urljoin
from loguru import logger

from config import Config

class ChMeetingsAPIError(Exception):
    """Exception raised for ChMeetings API errors."""
    pass


class ChMeetingsReadError(ChMeetingsAPIError):
    """Raised when a ChMeetings read cannot be completed safely."""
    pass


class ChMeetingsPermissionError(ChMeetingsReadError):
    """Raised when ChMeetings refuses a read (HTTP 401 or 403)."""
    pass


# Fields returned by GET /api/v1/people/{id} that must NOT be sent in
# PUT /api/v1/people/{id}.  Sending them causes HTTP 400 or 500 errors:
#   - full_name      : computed by the server from first + last name
#   - photo          : managed via a separate upload endpoint
#   - created_on /
#     updated_on     : server-managed timestamps (read-only)
#   - family         : related-record array, not a writable person field
#   - is_archived /
#     archived_at    : managed via archive/unarchive actions, not PUT
# first_name, last_name, id, additional_fields are passed as explicit
# parameters and are always excluded here too.
PERSON_PUT_EXCLUDE = frozenset({
    "id", "first_name", "last_name",
    "full_name",
    "photo",
    "created_on", "updated_on",
    "family",
    "is_archived", "archived_at",
    "additional_fields",
})

# Fields accepted by UpdatePersonDto.  GET /people/{id} can return additional
# read-only or relationship fields; sending those can make the API reject the
# whole body as unparseable before normal validation runs.
PERSON_PUT_WRITABLE_FIELDS = frozenset({
    "middle_name",
    "nick_name",
    "native_name",
    "email",
    "birth_date",
    "mobile",
    "do_not_text",
    "do_not_email",
    "facebook",
    "gender",
    "social_status",
    "engagement_date",
    "marriage_date",
    "job_title",
    "work_place",
    "qualification",
    "education_level",
    "school",
    "father_name",
    "church",
    "is_deacon",
    "rank",
    "bishop_donor",
    "baptism_date",
    "baptism_location",
    "grade",
    "graduation_year",
    "telephone",
    "talents_and_hobbies",
    "address",
})

PERSON_PUT_DATE_FIELDS = frozenset({
    "birth_date",
    "engagement_date",
    "marriage_date",
    "baptism_date",
})

# ChMeetings publishes conflicting rate-limit numbers as of 2026-07: the
# Developer API Guide (updated 2026-07-08) says "100 requests per second"
# while the Configure Webhooks help article (updated 2026-04-02) says "100
# requests per 20s". Design to the conservative reading per
# vay-chmeetings-skill 0.1.5 §4: 100 req/20s ~= 5 req/s sustained. If
# ChMeetings reconciles their docs, update this constant (and this note) to
# match the primary source.
#
# Every bulk ChMeetings-call loop should pace its inter-call sleep from this
# one constant rather than a scattered hardcoded literal (issue #296).
CHM_MIN_REQUEST_INTERVAL_SECONDS = 0.2  # 1 / 5 req/s

# Bounded exponential backoff for HTTP 429 in _api_request(): 2s -> 60s cap,
# 6 retries max, per the same conservative guidance.
CHM_429_RETRY_WAITS_SECONDS = [2, 4, 8, 16, 32, 60]

# (connect, read) seconds for the Forms reads. The other methods set no timeout.
CHM_FORMS_TIMEOUT_SECONDS = (10, 60)

# Response header naming the organization a call acted on (December 2026 spec).
CHM_ORGANIZATION_HEADER = "ChMeetings-Organization-Id"

class ChMeetingsConnector:
    """Connector for ChMeetings API."""

    def __init__(self, use_api: bool = True):
        self.api_url = Config.CHM_API_URL
        self.api_key = Config.CHM_API_KEY
        self.use_api = use_api
        self.last_group_membership_delete_status: Optional[str] = None
        self.last_get_people_status: Optional[str] = None
        self.last_get_person_status: Optional[str] = None
        self.last_get_groups_status: Optional[str] = None
        self.last_get_group_people_status: Optional[str] = None
        self.session = requests.Session()
        # Set headers with API key (new API uses lowercase "apikey")
        self.session.headers.update({
            "accept": "application/json",
            "apikey": self.api_key
        })

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _extract_data(self, response_json: Any) -> Any:
        """Extract data from the new API response wrapper.

        Handles both new format: {"status_code": 200, "paging": {...}, "data": [...]}
        and old format: [...] or {"data": [...]}
        """
        if isinstance(response_json, list):
            return response_json
        if isinstance(response_json, dict):
            if "data" in response_json:
                return response_json["data"]
        return response_json

    def _get_paging(self, response_json: Any) -> Optional[Dict[str, Any]]:
        """Extract paging info from new API response, if present."""
        if isinstance(response_json, dict):
            return response_json.get("paging")
        return None

    def _api_request(self, method: str, url_suffix: str, **kwargs) -> requests.Response:
        """Execute an HTTP request with automatic 429 retry.

        Backoff schedule is CHM_429_RETRY_WAITS_SECONDS (2s -> 60s cap, 6
        retries max) — see the module-level comment for why.

        Raises requests.RequestException on network errors or after exhausting
        retries on HTTP 429.  Callers are responsible for checking other
        non-2xx status codes via response.raise_for_status() or by inspecting
        response.status_code directly.
        """
        retry_waits = CHM_429_RETRY_WAITS_SECONDS
        url = urljoin(self.api_url, url_suffix)
        http_fn = getattr(self.session, method.lower())
        for attempt in range(len(retry_waits) + 1):
            response = http_fn(url, **kwargs)
            if response.status_code == 429:
                if attempt < len(retry_waits):
                    wait = retry_waits[attempt]
                    logger.warning(
                        f"[VAY SM] Rate limited (429) on {method.upper()} {url_suffix}. "
                        f"Waiting {wait}s (retry {attempt + 1}/{len(retry_waits)})..."
                    )
                    time.sleep(wait)
                    continue
                logger.warning(
                    f"[VAY SM] Rate limited (429) on {method.upper()} {url_suffix}: "
                    f"exhausted all {len(retry_waits)} retries."
                )
                response.raise_for_status()
            return response
        return response  # unreachable but satisfies linters

    # ------------------------------------------------------------------ #
    # Public API methods                                                   #
    # ------------------------------------------------------------------ #

    def authenticate(self) -> bool:
        """Verify API key works by testing a simple request. Returns True if successful."""
        if not self.use_api:
            logger.error("API usage is disabled")
            return False
        try:
            response = self._api_request(
                "GET", "api/v1/people",
                params={"page": 1, "page_size": 1,
                        "include_additional_fields": False,
                        "include_family_members": False,
                        "include_organizations": False}
            )
            response.raise_for_status()
            data = response.json()
            # New API returns status_code in wrapper
            if isinstance(data, dict) and data.get("status_code") == 200:
                logger.info("API key verified successfully with ChMeetings API (new API format)")
            elif isinstance(data, dict) and "data" in data:
                logger.info("API key verified successfully with ChMeetings API")
            else:
                logger.info("API key verified (response format unrecognized, but HTTP 200 OK)")
            return True
        except requests.RequestException as e:
            logger.error(f"API key verification failed: {str(e)}")
            return False

    def get_people(self, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        Get people records from ChMeetings.

        Args:
            params: Query parameters (include_additional_fields, name, mobile, email, etc.)

        Returns:
            List of people records
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            self.last_get_people_status = "failed"
            return []

        all_people = []
        page = 1
        params = params or {}
        # Respect caller's page_size if provided, default to 100
        page_size = params.pop("page_size", 100)
        # Default to including additional fields for backward compat with sync
        params.setdefault("include_additional_fields", True)
        params.setdefault("include_family_members", False)
        params.setdefault("include_organizations", False)

        while True:
            params.update({
                "page": page,
                "page_size": page_size,
                "include_additional_fields": True,
                "include_family_members": False,
            })
            try:
                response = self._api_request("GET", "api/v1/people", params=params)
                response.raise_for_status()
                raw = response.json()
                people = self._extract_data(raw)
                if not isinstance(people, list):
                    people = []
                all_people.extend(people)

                # Use paging.total_count if available for proper pagination
                paging = self._get_paging(raw)
                if paging and "total_count" in paging:
                    total = paging["total_count"]
                    logger.info(f"Fetched page {page}: {len(people)} people (total: {total})")
                    if len(all_people) >= total:
                        break
                else:
                    logger.info(f"Fetched page {page}: {len(people)} people")
                    if len(people) < page_size:
                        break
                page += 1
            except requests.RequestException as e:
                self.last_get_people_status = "failed"
                logger.error(f"Failed to get people on page {page}: {str(e)}")
                raise ChMeetingsReadError(
                    f"Failed to complete ChMeetings people read on page {page}"
                ) from e

        self.last_get_people_status = "ok"
        return all_people

    def get_person(self, person_id: str) -> Optional[Dict[str, Any]]:
        """
        Get a specific person record from ChMeetings.

        Args:
            person_id: The person ID

        Returns:
            Person record or None. Inspect ``last_get_person_status`` to
            distinguish ``not_found`` from other failures.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            self.last_get_person_status = "failed"
            return None
        try:
            response = self._api_request("GET", f"api/v1/people/{person_id}")
            if response.status_code == 404:
                self.last_get_person_status = "not_found"
                logger.debug(
                    f"Person {person_id} not found in ChMeetings "
                    f"(GET {response.url} returned 404)."
                )
                return None
            response.raise_for_status()
            raw = response.json()
            self.last_get_person_status = "ok"
            # New API may return person directly or wrapped in data
            return self._extract_data(raw)
        except requests.RequestException as e:
            self.last_get_person_status = "failed"
            logger.error(f"Failed to get person {person_id}: {str(e)}")
            return None

    def get_groups(self, params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """
        Get groups from ChMeetings.

        Args:
            params: Query parameters

        Returns:
            List of group records
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            self.last_get_groups_status = "failed"
            return []
        try:
            response = self._api_request("GET", "api/v1/groups", params=params)
            response.raise_for_status()
            raw = response.json()
            data = self._extract_data(raw)
            self.last_get_groups_status = "ok"
            return data if isinstance(data, list) else []
        except requests.RequestException as e:
            self.last_get_groups_status = "failed"
            logger.error(f"Failed to get groups: {str(e)}")
            return []

    def get_group_people(self, group_id: str) -> List[Dict[str, Any]]:
        """
        Get people in a specific group from ChMeetings.

        Args:
            group_id: The group ID

        Returns:
            List of people in the group
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            self.last_get_group_people_status = "failed"
            return []
        try:
            response = self._api_request(
                "GET", "api/v1/groups/people",
                params={"group_ids": group_id}
            )
            response.raise_for_status()
            raw = response.json()
            data = self._extract_data(raw)
            self.last_get_group_people_status = "ok"
            return data if isinstance(data, list) else []
        except requests.RequestException as e:
            self.last_get_group_people_status = "failed"
            logger.error(f"Failed to get people in group {group_id}: {str(e)}")
            return []

    def get_fields(self) -> Optional[Dict[str, Any]]:
        """
        Get custom member field definitions from ChMeetings.
        Returns sections with fields and their options (for mapping field_id to field_name).
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return None
        try:
            response = self._api_request("GET", "api/v1/people/fields")
            response.raise_for_status()
            raw = response.json()
            return self._extract_data(raw)
        except requests.RequestException as e:
            logger.error(f"Failed to get member fields: {str(e)}")
            return None

    def add_person_to_group(self, group_id: str, person_id: str) -> bool:
        """
        Add a person to a ChMeetings group.

        Returns True if successful.
        Note: 201 = newly added, 200 = already a member — both are success.

        Args:
            group_id: The group ID
            person_id: The person ID to add
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return False
        try:
            response = self._api_request(
                "POST", f"api/v1/groups/{group_id}/memberships",
                json={"person_id": person_id}
            )
            response.raise_for_status()
            logger.info(
                f"Added person {person_id} to group {group_id} "
                f"(status {response.status_code})"
            )
            return True
        except requests.RequestException as e:
            logger.error(f"Failed to add person {person_id} to group {group_id}: {e}")
            return False

    def remove_person_from_group(self, group_id: str, person_id: str, not_found_ok: bool = False) -> bool:
        """
        Remove a person from a ChMeetings group.

        Returns True if successful. Optionally treats 404 as success when the
        caller only needs the person to no longer be a member.

        Args:
            group_id: The group ID
            person_id: The person ID to remove
            not_found_ok: If True, a 404 is treated as "already absent" instead
                of a hard failure. Useful for cleaning up orphaned memberships.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            self.last_group_membership_delete_status = "failed"
            return False
        try:
            response = self._api_request(
                "DELETE", f"api/v1/groups/{group_id}/memberships/{person_id}"
            )
            if response.status_code == 404 and not_found_ok:
                self.last_group_membership_delete_status = "already_absent"
                logger.warning(
                    f"Person {person_id} was already absent from group {group_id} "
                    f"(DELETE returned 404; likely orphaned membership)."
                )
                return True
            response.raise_for_status()
            self.last_group_membership_delete_status = "removed"
            logger.info(f"Removed person {person_id} from group {group_id}")
            return True
        except requests.RequestException as e:
            self.last_group_membership_delete_status = "failed"
            logger.error(f"Failed to remove person {person_id} from group {group_id}: {e}")
            return False

    def get_person_notes(self, person_id: str) -> List[Dict[str, Any]]:
        """
        Retrieve existing notes from a person's ChMeetings profile.

        Calls GET /api/v1/people/{person_id}/notes.

        Args:
            person_id: ChMeetings person ID.

        Returns:
            List of note dicts (each has at least a ``note`` key), or empty
            list on failure.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return []
        try:
            response = self._api_request("GET", f"api/v1/people/{person_id}/notes")
            response.raise_for_status()
            data = response.json()
            notes = data if isinstance(data, list) else data.get("data", [])
            logger.debug(f"Retrieved {len(notes)} note(s) for person {person_id}")
            return notes
        except requests.RequestException as e:
            logger.error(f"Failed to get notes for person {person_id}: {str(e)}")
            return []

    def get_member_fields(self) -> List[Dict[str, Any]]:
        """
        Retrieve all custom field definitions from ChMeetings.

        Calls GET /api/v1/people/fields and returns the full list of field
        definitions, each containing field_id, field_name, field_type, and
        available options.

        Returns:
            List of field definition dicts, or empty list on failure.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return []
        try:
            response = self._api_request("GET", "api/v1/people/fields")
            response.raise_for_status()
            raw = response.json()
            # Peel top-level API wrapper {"status_code":..., "data": ...}
            if isinstance(raw, dict) and "data" in raw:
                inner = raw["data"]
            else:
                inner = raw
            # Extract fields from flat list or sections-based structure
            if isinstance(inner, list):
                fields = inner
            elif isinstance(inner, dict) and "sections" in inner:
                fields = [f for section in inner["sections"] for f in section.get("fields", [])]
            else:
                fields = []
            logger.info(f"Retrieved {len(fields)} custom field definitions")
            return fields
        except requests.RequestException as e:
            logger.error(f"Failed to get member fields: {str(e)}")
            return []

    def add_member_note(self, person_id: str, note_text: str) -> bool:
        """
        Write a note to a person's ChMeetings profile.

        Calls POST /api/v1/people/{person_id}/notes.

        Args:
            person_id: ChMeetings person ID.
            note_text: Plain-text note content to store on the profile.

        Returns:
            True if the note was created successfully, False otherwise.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return False
        try:
            response = self._api_request(
                "POST", f"api/v1/people/{person_id}/notes",
                json={"note": note_text}
            )
            response.raise_for_status()
            logger.info(f"Added note to person {person_id}")
            return True
        except requests.RequestException as e:
            logger.error(f"Failed to add note to person {person_id}: {str(e)}")
            return False

    def create_person(
        self,
        first_name: str,
        last_name: str,
        email: Optional[str] = None,
        mobile: Optional[str] = None,
        additional_fields: Optional[List[Dict[str, Any]]] = None,
        extra_fields: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Create a new ChMeetings People record.

        Calls POST /api/v1/people.  Returns the created person dict (which
        includes the new ``id`` / ``person_id``) on success, or None on failure.

        Args:
            first_name: Person's first name (required by the API).
            last_name: Person's last name (required by the API).
            email: Primary email address.
            mobile: Mobile phone number (raw; ChMeetings accepts various formats).
            additional_fields: SF custom field payloads — every item must include
                ``field_type``.
            extra_fields: Optional additional standard profile fields (e.g. gender,
                birth_date).  Read-only fields (full_name, photo, etc.) are silently
                excluded.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return None

        payload: Dict[str, Any] = {"first_name": first_name, "last_name": last_name}
        if email:
            payload["email"] = email
        if mobile:
            payload["mobile"] = mobile
        if extra_fields:
            for k, v in extra_fields.items():
                if k not in PERSON_PUT_EXCLUDE and k not in {"first_name", "last_name", "email", "mobile"}:
                    payload[k] = v
        if additional_fields:
            payload["additional_fields"] = additional_fields

        try:
            logger.debug(
                f"create_person POST for {first_name!r} {last_name!r} with "
                f"{len(additional_fields or [])} additional field(s)"
                f"{' and extra standard fields' if extra_fields else ''}"
            )
            response = self._api_request("POST", "api/v1/people", json=payload)
            if not response.ok:
                logger.error(
                    f"Failed to create person {first_name!r} {last_name!r}: "
                    f"HTTP {response.status_code} — {response.text}"
                )
                return None
            raw = response.json()
            person = self._extract_data(raw)
            if not isinstance(person, dict):
                logger.error(
                    f"create_person: unexpected response type {type(person)} for "
                    f"{first_name!r} {last_name!r}"
                )
                return None
            person_id = person.get("id") or person.get("person_id")
            logger.info(
                f"Created ChMeetings person {first_name!r} {last_name!r} (id={person_id})"
            )
            return person
        except requests.RequestException as e:
            logger.error(f"Failed to create person {first_name!r} {last_name!r}: {e}")
            return None


    def upload_person_photo(
        self,
        person_id: Union[str, int],
        photo: Union[str, os.PathLike[str], bytes, BinaryIO],
        *,
        filename: Optional[str] = None,
        content_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Upload or replace a ChMeetings People profile photo.

        Calls POST /api/v1/people/{person_id}/photo, which ChMeetings exposed
        in July 2026 for the missing-person repair workflow tracked in #175.
        The endpoint is multipart/form-data using the ``file`` form field and
        returns the updated person/photo payload on success.  ``photo`` may be
        a filesystem path, raw bytes, or an already-open binary file object.

        Args:
            person_id: ChMeetings person ID whose profile photo should be set.
            photo: Local image path, image bytes, or binary file object.
            filename: Optional filename for byte/file-object uploads.  Path
                uploads default to the path basename.
            content_type: Optional MIME type.  If omitted, it is guessed from
                the filename and defaults to application/octet-stream.

        Returns:
            The unwrapped response payload when the upload succeeds, or None on
            failure.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return None

        close_after = False
        file_obj: BinaryIO
        resolved_filename = filename

        try:
            if isinstance(photo, (str, os.PathLike)):
                photo_path = Path(photo)
                resolved_filename = resolved_filename or photo_path.name
                file_obj = photo_path.open("rb")
                close_after = True
            elif isinstance(photo, bytes):
                from io import BytesIO

                resolved_filename = resolved_filename or "profile-photo.jpg"
                file_obj = BytesIO(photo)
                close_after = True
            else:
                file_obj = photo
                resolved_filename = resolved_filename or getattr(photo, "name", "profile-photo.jpg")
                resolved_filename = os.path.basename(str(resolved_filename))

            content_type = (
                content_type
                or mimetypes.guess_type(str(resolved_filename))[0]
                or "application/octet-stream"
            )

            logger.info(f"Uploading ChMeetings profile photo for person {person_id}")
            response = self._api_request(
                "POST",
                f"api/v1/people/{person_id}/photo",
                files={"file": (resolved_filename, file_obj, content_type)},
            )
            if not response.ok:
                logger.error(
                    f"Failed to upload profile photo for person {person_id}: "
                    f"HTTP {response.status_code}"
                )
                return None
            raw = response.json()
            uploaded = self._extract_data(raw)
            if isinstance(uploaded, dict):
                return uploaded
            logger.error(
                f"upload_person_photo: unexpected response type {type(uploaded)} "
                f"for person {person_id}"
            )
            return None
        except (OSError, requests.RequestException, ValueError) as e:
            logger.error(f"Failed to upload profile photo for person {person_id}: {e}")
            return None
        finally:
            if close_after and "file_obj" in locals():
                file_obj.close()

    def update_person(
        self,
        person_id: str,
        first_name: str,
        last_name: str,
        additional_fields: List[Dict[str, Any]],
        *,
        method: str = "PUT",
        extra_person_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Update a person's profile including custom field values.

        PUT is a full-replace operation on the ChMeetings API: standard
        person fields not present in the body will be cleared.  Pass
        ``extra_person_data`` (the full dict from ``get_person()``) so that
        all writable standard fields are preserved.

        Read-only and server-managed fields returned by ``get_person()``
        (timestamps, computed fields, related-record arrays) are
        automatically excluded from the payload to avoid HTTP 500 errors.

        Args:
            person_id: ChMeetings person ID.
            first_name: Person's first name (required by the API).
            last_name: Person's last name (required by the API).
            additional_fields: List of custom field update dicts.
                Every item **must** include ``field_type``.
            method: HTTP method to use — "PUT" (default).
            extra_person_data: Full person dict from ``get_person()``; used
                to populate all writable standard fields in the PUT body.

        Returns:
            True if the update succeeded, False otherwise.
        """
        if not self.use_api:
            logger.error("API usage is disabled")
            return False

        payload: Dict[str, Any] = {"first_name": first_name, "last_name": last_name}
        if extra_person_data:
            for k, v in extra_person_data.items():
                if k not in PERSON_PUT_WRITABLE_FIELDS:
                    continue
                if k in PERSON_PUT_DATE_FIELDS and v == "":
                    continue
                if k == "address" and isinstance(v, dict):
                    # The API rejects the 'country' key with HTTP 400:
                    # "Changing country is not allowed."
                    # Strip it so the rest of the address is preserved.
                    v = {ak: av for ak, av in v.items() if ak != "country"}
                payload[k] = v
        payload["additional_fields"] = additional_fields

        try:
            field_ids = [field.get("field_id") for field in additional_fields]
            logger.debug(
                f"update_person [{method}] for {person_id}: "
                f"{len(additional_fields)} additional field(s), field_ids={field_ids}"
            )
            logger.trace(f"update_person [{method}] payload for {person_id}: {payload}")
            response = self._api_request(method, f"api/v1/people/{person_id}", json=payload)
            if not response.ok:
                logger.error(
                    f"Failed to update person {person_id} [{method}]: "
                    f"HTTP {response.status_code} — {response.text}"
                )
                return False
            logger.info(f"Updated person {person_id} with {len(additional_fields)} field(s) via {method}")
            return True
        except requests.RequestException as e:
            logger.error(f"Failed to update person {person_id} [{method}]: {str(e)}")
            return False

    # ------------------------------------------------------------------ #
    # Forms (read-only)                                                    #
    # ------------------------------------------------------------------ #
    #
    # Published in the December 2026 spec under the `forms:read` scope; not yet
    # verified against the VAY SM tenant. Unlike the older read methods, these
    # never return an empty result for a failed or partial read: they raise.
    # Error messages never quote a response body, because a submission holds
    # personal details of participants, including minors.
    #
    # Every method takes the organization ID the caller expects, and refuses a
    # response from any other organization before reading its body.

    def _forms_get(
        self,
        url_suffix: str,
        expected_org_id: str,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """GET a Forms endpoint and return its checked response envelope.

        Redirects are not followed: requests would resend the custom ``apikey``
        header to wherever the redirect points.

        Raises:
            ChMeetingsPermissionError: on HTTP 401 or 403.
            ChMeetingsReadError: on any other failure or malformed response.
        """
        if not self.use_api:
            raise ChMeetingsReadError("ChMeetings API usage is disabled")
        expected_org_id = str(expected_org_id or "").strip()
        if not expected_org_id:
            raise ChMeetingsReadError("An expected ChMeetings organization ID is required")
        try:
            response = self._api_request(
                "GET",
                url_suffix,
                params=params,
                timeout=CHM_FORMS_TIMEOUT_SECONDS,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            # Covers timeouts, network errors and a 429 that outlasted every retry.
            raise ChMeetingsReadError(
                f"GET {url_suffix} did not complete ({type(e).__name__})"
            ) from None

        status = response.status_code
        if status == 401:
            raise ChMeetingsPermissionError(
                f"GET {url_suffix} returned 401: the API key is missing, unknown, "
                "revoked or expired"
            )
        if status == 403:
            if "forms:read" in (response.text or ""):
                reason = "the API key lacks the forms:read scope"
            else:
                reason = (
                    "access refused. Check that Forms is on for the account, that the form "
                    "does not have 'Disable Admin View of Submissions' on, and that the "
                    "account and API key are active"
                )
            raise ChMeetingsPermissionError(f"GET {url_suffix} returned 403: {reason}")
        if status == 404:
            raise ChMeetingsReadError(
                f"GET {url_suffix} returned 404: the form is not visible to this API key, "
                "or this endpoint is not available"
            )
        if 300 <= status < 400:
            raise ChMeetingsReadError(
                f"GET {url_suffix} returned a redirect (HTTP {status}), which was not followed"
            )
        if status != 200:
            raise ChMeetingsReadError(f"GET {url_suffix} returned HTTP {status}")

        # The IDs are left out of the message: copying the returned one into the
        # command would defeat the check.
        organization = response.headers.get(CHM_ORGANIZATION_HEADER)
        if not organization:
            raise ChMeetingsReadError(
                f"GET {url_suffix} did not say which organization it read; the data was not used"
            )
        if organization.strip() != expected_org_id:
            raise ChMeetingsReadError(
                f"GET {url_suffix} read a different organization from the one expected; "
                "the data was not used. Check which API key is configured"
            )

        try:
            raw = response.json()
        except ValueError:
            raise ChMeetingsReadError(f"GET {url_suffix} did not return JSON") from None
        if (
            not isinstance(raw, dict)
            or raw.get("data") is None
            or raw.get("errors")
            or raw.get("status_code", 200) != 200
        ):
            raise ChMeetingsReadError(f"GET {url_suffix} returned an unexpected response")
        return raw

    def _forms_get_all(self, url_suffix: str, expected_org_id: str) -> List[Dict[str, Any]]:
        """Read every page of a Forms list, or raise if the read is incomplete.

        The lists are newest first, so a record added or removed during the
        read shifts the later pages. A changed total or a repeated ID therefore
        means records may have been missed.

        This is not a snapshot: a change that leaves the total the same (one
        record added and another removed) can go unnoticed.
        """
        records: Dict[str, Dict[str, Any]] = {}
        expected: Optional[int] = None
        page = 1
        while expected is None or len(records) < expected:
            if page > 1:
                time.sleep(CHM_MIN_REQUEST_INTERVAL_SECONDS)
            raw = self._forms_get(url_suffix, expected_org_id, params={"page": page, "page_size": 100})
            items = raw["data"]
            try:
                total = int((self._get_paging(raw) or {})["total_count"])
            except (KeyError, TypeError, ValueError):
                raise ChMeetingsReadError(
                    f"GET {url_suffix} page {page} has no usable paging.total_count"
                ) from None
            if expected is None:
                expected = total
            elif total != expected:
                raise ChMeetingsReadError(
                    f"GET {url_suffix} changed during the read "
                    f"(total {expected} became {total}); run it again"
                )
            if not isinstance(items, list) or any(
                not isinstance(item, dict) or item.get("id") is None for item in items
            ):
                raise ChMeetingsReadError(f"GET {url_suffix} page {page} has malformed records")
            before = len(records)
            records.update({str(item["id"]): item for item in items})
            if len(records) != before + len(items):
                raise ChMeetingsReadError(
                    f"GET {url_suffix} page {page} repeats a record; the list may have "
                    "changed during the read. Run it again"
                )
            if len(records) > expected or (not items and len(records) < expected):
                raise ChMeetingsReadError(
                    f"GET {url_suffix} is incomplete: read {len(records)} of {expected} records"
                )
            page += 1
        logger.info(
            f"[VAY SM] GET {url_suffix}: read {len(records)} of {expected} record(s) "
            f"in {page - 1} page(s)"
        )
        return list(records.values())

    def get_forms(self, expected_org_id: str) -> List[Dict[str, Any]]:
        """Return every form visible to the API key (GET /api/v1/forms)."""
        return self._forms_get_all("api/v1/forms", expected_org_id)

    def get_form_fields(
        self, form_id: Union[str, int], expected_org_id: str
    ) -> List[Dict[str, Any]]:
        """Return a form's current fields in display order.

        Calls GET /api/v1/forms/{form_id}/fields. ChMeetings leaves Signature
        fields out of this list.
        """
        url_suffix = f"api/v1/forms/{form_id}/fields"
        data = self._forms_get(url_suffix, expected_org_id)["data"]
        sections = data.get("sections") if isinstance(data, dict) else None
        fields: List[Dict[str, Any]] = []
        for section in sections if isinstance(sections, list) else [None]:
            section_fields = section.get("fields") if isinstance(section, dict) else None
            if not isinstance(section_fields, list) or any(
                not isinstance(field, dict) or field.get("field_id") is None
                for field in section_fields
            ):
                raise ChMeetingsReadError(f"GET {url_suffix} returned malformed fields")
            fields.extend(section_fields)
        return fields

    def get_form_submissions(
        self, form_id: Union[str, int], expected_org_id: str
    ) -> List[Dict[str, Any]]:
        """Return every listed submission of a form, newest first.

        Calls GET /api/v1/forms/{form_id}/submissions. The records hold personal
        details: do not log them.

        A submission is not proof of a signature. ChMeetings does not return
        Signature fields, so this must not be used on its own to treat a
        consent form as signed. Submissions whose payment failed are not listed.
        """
        return self._forms_get_all(f"api/v1/forms/{form_id}/submissions", expected_org_id)

    def close(self):
        """Close connections and clean up resources."""
        self.session.close()

    def __enter__(self):
        """Context manager entry point."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit point."""
        self.close()
