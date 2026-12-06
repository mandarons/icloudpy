"""Shared Streams (Shared Albums) service."""

import base64
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlparse

from icloudpy.exceptions import ICloudPyAPIResponseException
from icloudpy.services.photos import PhotoAsset

LOGGER = logging.getLogger(__name__)

CLIENT_BUILD_NUMBER = "2434Project28"
CLIENT_MASTERING_NUMBER = "2434B20"
DEFAULT_HOST = "p108"
REQUEST_TIMEOUT = 180
MAX_HOST_MOVES = 3
VIEW_BATCH_SIZE = 10
ASSET_PAGE_SIZE = 500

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
    """An entry's keys and its ``attributes``' keys, lower-cased. ``attributes`` win."""
    merged = {k.lower(): v for k, v in entry.items()}
    attributes = entry.get("attributes")
    if isinstance(attributes, dict):
        merged.update({k.lower(): v for k, v in attributes.items()})
    return merged


def _first(lowered, *keys):
    return next((lowered[key] for key in keys if lowered.get(key) not in (None, "")), None)


def _to_datetime(value):
    """A UTC datetime from epoch milliseconds, epoch seconds or ISO text. None when it is none of those.

    A number out of range is None too: one album with a bad date must not stop the listing.
    """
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
        try:
            return datetime.fromtimestamp(value / 1000.0 if value >= 1e11 else value, tz=UTC)
        # PEP 758 (Python 3.14): catches all three; ruff format drops the brackets.
        except OverflowError, OSError, ValueError:
            return None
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
        # Albums shared with us carry their owner's details in getchanges, our own albums do not.
        # The view's ownerdsid settles it once views() has run.
        self.owned = "personid" not in lowered and "firstname" not in lowered
        self.owner_first_name = lowered.get("firstname") or None
        self.owner_person_id = lowered.get("personid")
        self.subscribed = _to_datetime(lowered.get("subscriptiondate"))
        self.created = _to_datetime(_first(lowered, *self.CREATED_KEYS))
        # Filled by SharedStreamsService.views().
        self.name = None
        self.ctag = None

    def assets(self, page_size=ASSET_PAGE_SIZE):
        """Yields the album's assets, a page at a time.

        Raises on any page error. A caller that has seen some assets must still treat the album as failed.
        """
        if not self.token:
            raise ICloudPyAPIResponseException("Shared album has no location to list from")
        offset = 0
        masters = {}
        waiting = {}  # master recordName -> assets whose master has not arrived yet
        unreadable = 0
        while True:
            # The limit is the end of the window, not its size: it grows with the offset.
            body = {"albumguid": self.guid, "offset": str(offset), "limit": str(offset + page_size)}
            self.host, data = self._service._post(self.host, self.token, "webgetassets", body)
            records = data.get("records")
            if not isinstance(records, list):
                raise ICloudPyAPIResponseException("Shared album page came back without records")
            masters.update({r["recordName"]: r for r in records if r.get("recordType") == "CPLMaster"})
            assets = [r for r in records if r.get("recordType") == "CPLAsset"]
            for record in assets:
                reference = (record.get("fields") or {}).get("masterRef", {}).get("value")
                if isinstance(reference, dict) and reference.get("recordName"):
                    waiting.setdefault(reference["recordName"], []).append(record)
                else:
                    unreadable += 1
            # A pair can be split by a page boundary, so match against every master seen so far.
            for name in [name for name in waiting if name in masters]:
                for record in waiting.pop(name):
                    yield SharedAsset(self._service, masters[name], record)
            if len(assets) < page_size:
                if waiting or unreadable:
                    raise ICloudPyAPIResponseException("Shared album listing has assets without their master")
                return
            offset += page_size

    def _apply_view(self, entry):
        lowered = _lowered(entry)
        self.name = _first(lowered, *self.NAME_KEYS)
        self.ctag = lowered.get("albumctag")
        if lowered.get("ownerdsid") is not None:
            self.owned = str(lowered["ownerdsid"]) == str(self._service.dsid)
        if self.created is None:
            self.created = _to_datetime(_first(lowered, *self.CREATED_KEYS))

    def __repr__(self):
        return f"<{type(self).__name__}: guid={self.guid}>"


class SharedAsset:
    """A photo or video in a shared album, with the same surface as ``PhotoAsset``.

    Apple stores shared-album photos at about 2048 px and videos at 720p, so these are not the
    contributor's originals. Fields on both records come wrapped as ``{"value": ...}``.
    """

    # Rendition name -> field prefix, all on the master record. "original" is added in ``versions``.
    VERSION_LOOKUP = {
        "full": "resJPEGFull",
        "large": "resJPEGLarge",
        "medium": "resJPEGMed",
        "thumb": "resJPEGThumb",
        "video_medium": "resVidMed",
        "video_small": "resVidSmall",
        "live_video": "resOriginalVidCompl",
    }
    JPEG_VERSIONS = ("thumb", "medium", "large", "full")

    def __init__(self, service, master_record, asset_record):
        self._service = service
        self._master_record = master_record
        self._asset_record = asset_record
        self._versions = None

    def _master(self, key):
        return self._master_record["fields"].get(key, {}).get("value")

    def _asset(self, key):
        return self._asset_record["fields"].get(key, {}).get("value")

    @property
    def id(self):
        """Gets the id, which is the master record's name."""
        return self._master_record["recordName"]

    @property
    def filename(self):
        """Gets the file name, or None when Apple sent none or it cannot be decoded."""
        encoded = self._master("filenameEnc")
        if encoded is None:
            return None
        try:
            return base64.b64decode(encoded).decode("utf-8")
        except ValueError:
            return None

    @property
    def created(self):
        """Gets the capture time (UTC), or None when Apple sent none."""
        return _to_datetime(self._master("originalCreationDate"))

    @property
    def added_date(self):
        """Gets the date it was added to the album (UTC), or None when Apple sent none."""
        return _to_datetime(self._asset("addedDate"))

    @property
    def size(self):
        """Gets the size of the original version, or None when there is none."""
        original = self.versions.get("original")
        return original["size"] if original else None

    @property
    def item_type(self):
        """Returns 'image' or 'movie'.

        Reads the Apple UTI, then the file extension, then which renditions exist: a medium video without
        a Live Photo companion is a movie.
        """
        uti = self._master("itemType")
        if uti in PhotoAsset.ITEM_TYPES:
            return PhotoAsset.ITEM_TYPES[uti]
        lower = (self.filename or "").lower()
        if lower.endswith((".mov", ".mp4", ".m4v", ".avi", ".3gp")):
            return "movie"
        if lower.endswith((".heic", ".heif", ".png", ".jpg", ".jpeg", ".tif", ".tiff")):
            return "image"
        fields = self._master_record["fields"]
        return "movie" if "resVidMedRes" in fields and "resOriginalVidComplRes" not in fields else "image"

    def _version(self, prefix):
        fields = self._master_record["fields"]
        value = fields.get(f"{prefix}Res", {}).get("value")
        # A rendition Apple is still processing has no size or URL yet. It does not exist for us.
        if not isinstance(value, dict) or value.get("size") is None or not value.get("downloadURL"):
            return None
        return {
            "filename": self.filename,
            "width": fields.get(f"{prefix}Width", {}).get("value"),
            "height": fields.get(f"{prefix}Height", {}).get("value"),
            "size": value["size"],
            "url": value["downloadURL"],
            "type": fields.get(f"{prefix}FileType", {}).get("value"),
        }

    @property
    def versions(self):
        """Gets the renditions Apple holds, by name.

        ``original`` is the still's ``resOriginalRes``. For a movie it is the medium video, or the small one
        when that is all Apple kept. A rendition without a size or URL is left out.
        """
        if self._versions is None:
            self._versions = {}
            for name, prefix in self.VERSION_LOOKUP.items():
                version = self._version(prefix)
                if version:
                    self._versions[name] = version
            prefixes = ("resVidMed", "resVidSmall") if self.item_type == "movie" else ("resOriginal",)
            original = next(filter(None, map(self._version, prefixes)), None)
            if original:
                self._versions["original"] = original
        return self._versions

    @property
    def fingerprint(self):
        """Gets Apple's fingerprint of the original, or None."""
        return self._master("resOriginalFingerprint")

    @property
    def contributed_by(self):
        """Gets the id of the person who added it to the album, or None."""
        return self._asset("contributedBy")

    @property
    def position(self):
        """Gets its position in the album, or None."""
        return self._asset("assetPosition")

    @property
    def live_video(self):
        """Gets the Live Photo's video version, or None for anything else."""
        return self.versions.get("live_video")

    @property
    def thumbnail_url(self):
        """Gets the thumbnail's URL, falling back to the smallest JPEG rendition, or None."""
        jpegs = [self.versions[name] for name in self.JPEG_VERSIONS if name in self.versions]
        if "thumb" in self.versions:
            return self.versions["thumb"]["url"]
        return min(jpegs, key=lambda version: version["size"])["url"] if jpegs else None

    def download(self, version="original", **kwargs):
        """Returns the file as a streamed response, or None when there is no such version."""
        if version not in self.versions:
            return None
        return self._service.session.get(self.versions[version]["url"], stream=True, **kwargs)

    def __repr__(self):
        return f"<{type(self).__name__}: id={self.id}>"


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

    @staticmethod
    def _json(response):
        """The JSON object of an answer. An error status or anything else is never an empty result."""
        if not response.ok:
            raise ICloudPyAPIResponseException(response.reason, response.status_code)
        try:
            data = response.json()
        except ValueError as err:
            raise ICloudPyAPIResponseException("Shared albums answered with something other than JSON") from err
        if not isinstance(data, dict):
            raise ICloudPyAPIResponseException("Shared albums answered with an unexpected shape")
        return data

    def _post(self, host, path_id, endpoint, body):
        """POST to a host, following 330 moves. Returns the host that answered and the JSON."""
        for _ in range(MAX_HOST_MOVES):
            url = f"https://{host}-sharedstreams.icloud.com/{path_id}/sharedstreams/{endpoint}"
            response = self.session.post(url, params=self.params, json=body, timeout=REQUEST_TIMEOUT)
            if response.status_code != HOST_MOVED_STATUS:
                return host, self._json(response)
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
        if not isinstance(data.get("albums"), list):
            raise ICloudPyAPIResponseException("Shared albums answered without an album list")
        return SharedChanges(
            albums=[SharedAlbum(self, entry) for entry in data["albums"] if _is_album(entry)],
            rootctag=data.get("rootctag") or rootctag,
            changed_ids=_ids(data.get("albumstatechanges")) | _ids(data.get("sharinginfochanges")),
        )
