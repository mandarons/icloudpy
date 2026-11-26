"""Shared Streams (Shared Albums) service."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlparse

from icloudpy.exceptions import ICloudPyAPIResponseException

LOGGER = logging.getLogger(__name__)

CLIENT_BUILD_NUMBER = "2434Project28"
CLIENT_MASTERING_NUMBER = "2434B20"
DEFAULT_HOST = "p108"
REQUEST_TIMEOUT = 180
MAX_HOST_MOVES = 3
VIEW_BATCH_SIZE = 10

# Apple answers "this album lives on another host" with HTTP 330 and the new
# host in this header. The 330 body is not JSON.
HOST_MOVED_STATUS = 330
HOST_HEADER = "X-Apple-MMe-Host"


def _host_label(netloc):
    """The first label of ``p42-sharedstreams.icloud.com:443``, which is ``p42``."""
    return netloc.split("-")[0].split(".")[0] or None


def _ids(entries):
    """Album ids from a change list, whose items are ids or dicts carrying one."""
    ids = set()
    for entry in entries or []:
        guid = entry.get("albumguid") if isinstance(entry, dict) else entry
        if guid:
            ids.add(guid)
    return ids


def _is_album(entry):
    return isinstance(entry, dict) and bool(entry.get("albumguid"))


def _lowered(entry):
    """An entry's keys and its ``attributes``' keys, lower-cased. Top-level keys win."""
    attributes = entry.get("attributes")
    merged = {k.lower(): v for k, v in attributes.items()} if isinstance(attributes, dict) else {}
    merged.update({k.lower(): v for k, v in entry.items()})
    return merged


def _first(lowered, *keys):
    return next((lowered[key] for key in keys if lowered.get(key) not in (None, "")), None)


def _to_datetime(value):
    """A UTC datetime from epoch milliseconds, epoch seconds or ISO text. None when it is none of those."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if isinstance(value, int | float):
        # Apple counts milliseconds; anything below 1e11 is too small to be one (year 1973).
        return datetime.fromtimestamp(value / 1000.0 if value >= 1e11 else value, tz=UTC)
    return None


class SharedAlbum:
    """One shared album: where it lives, who owns it, and what Apple calls it."""

    CREATED_KEYS = ("creationdate", "createdate", "created", "datecreated")
    NAME_KEYS = ("name", "albumname")

    def __init__(self, service, entry):
        self._service = service
        self.guid = entry["albumguid"]
        location = urlparse(entry.get("albumlocation") or "")
        # The album's own host, and the token that stands in for the account id in its asset calls.
        self.host = _host_label(location.netloc) or service.host
        parts = [part for part in location.path.split("/") if part]
        self.token = parts[0] if parts else None
        lowered = _lowered(entry)
        # Albums shared with us carry their owner's details, our own albums do not.
        self.owned = not any(key.lower().startswith("owner") for key in entry)
        self.owner_first_name = lowered.get("ownerfirstname")
        self.created = _to_datetime(_first(lowered, *self.CREATED_KEYS))
        # Filled by SharedStreamsService.views().
        self.name = None
        self.ctag = None

    def _apply_view(self, entry):
        lowered = _lowered(entry)
        self.name = _first(lowered, *self.NAME_KEYS)
        self.ctag = lowered.get("albumctag")
        if self.created is None:
            self.created = _to_datetime(_first(lowered, *self.CREATED_KEYS))

    def __repr__(self):
        return f"<{type(self).__name__}: guid={self.guid}>"


@dataclass
class SharedChanges:
    """The answer to ``getchanges``."""

    albums: list[SharedAlbum] = field(default_factory=list)
    rootctag: str | None = None
    changed_ids: set[str] = field(default_factory=set)


class SharedStreamsService:
    """The 'Shared Streams' service, which holds the household's Shared Albums."""

    def __init__(self, service_root, session, params):
        self.session = session
        self.dsid = params["dsid"]
        self.params = {
            "clientBuildNumber": CLIENT_BUILD_NUMBER,
            "clientMasteringNumber": CLIENT_MASTERING_NUMBER,
            "clientId": params.get("clientId") or str(uuid.uuid4()),
            "dsid": self.dsid,
        }
        self.host = _host_label(urlparse(service_root).netloc) or DEFAULT_HOST

    def _post(self, host, path_id, endpoint, body):
        """POST to a host, following 330 moves. Returns the host that answered and the JSON."""
        for _ in range(MAX_HOST_MOVES):
            url = f"https://{host}-sharedstreams.icloud.com/{path_id}/sharedstreams/{endpoint}"
            response = self.session.post(url, params=self.params, json=body, timeout=REQUEST_TIMEOUT)
            if response.status_code != HOST_MOVED_STATUS:
                return host, response.json()
            moved = response.headers.get(HOST_HEADER)
            if not moved:
                raise ICloudPyAPIResponseException("Shared albums host moved without saying where", HOST_MOVED_STATUS)
            host = _host_label(moved)
        raise ICloudPyAPIResponseException("Shared albums host kept moving", HOST_MOVED_STATUS)

    def post(self, path_id, endpoint, body, host=None):
        """POST to the service's host (or ``host``) and return the JSON.

        A move to another host is remembered for later calls, unless the call was for one album's own host.
        """
        answered, data = self._post(host or self.host, path_id, endpoint, body)
        if host is None:
            self.host = answered
        return data

    def views(self, albums):
        """Fills in each album's name and change tag, ten albums per call, each batch on its own host.

        An album the reply leaves out keeps ``ctag=None``, which callers read as "list it again".
        """
        by_host = {}
        for album in albums:
            by_host.setdefault(album.host, []).append(album)
        for host, group in by_host.items():
            for start in range(0, len(group), VIEW_BATCH_SIZE):
                batch = group[start : start + VIEW_BATCH_SIZE]
                body = {"albumguids": [album.guid for album in batch]}
                answered, data = self._post(host, self.dsid, "webgetalbumview", body)
                entries = {entry["albumguid"]: entry for entry in data.get("albums") or [] if _is_album(entry)}
                for album in batch:
                    album.host = answered
                    if album.guid in entries:
                        album._apply_view(entries[album.guid])

    def changes(self, rootctag=None):
        """Lists the albums and what changed since ``rootctag``."""
        data = self.post(self.dsid, "getchanges", {"rootctag": rootctag})
        return SharedChanges(
            albums=[SharedAlbum(self, entry) for entry in data.get("albums") or [] if _is_album(entry)],
            rootctag=data.get("rootctag") or rootctag,
            changed_ids=_ids(data.get("albumstatechanges")) | _ids(data.get("sharinginfochanges")),
        )
