"""Tests for the Shared Streams (Shared Albums) service."""

import unittest
from datetime import UTC, datetime

import pytest

from icloudpy.exceptions import ICloudPyAPIResponseException, ICloudPyServiceNotActivatedException
from icloudpy.services.shared_streams import SharedAlbum, SharedChanges, SharedStreamsService

from . import ICloudPyServiceMock, ResponseMock
from .const import AUTHENTICATED_USER, VALID_PASSWORD
from .const_shared_streams import (
    ALBUM_BEACH,
    ALBUM_HIKE,
    DSID,
    GETCHANGES_OK,
    TOKEN_BEACH,
    TOKEN_HIKE,
)

ROOT = "https://p31-sharedstreams.icloud.com:443"
MOVED = {"X-Apple-MMe-Host": "p42-sharedstreams.icloud.com"}


class FakeSession:
    """Plays back queued responses and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def make_service(*responses, root=ROOT):
    session = FakeSession(*responses)
    service = SharedStreamsService(root, session, {"clientId": "client-1", "dsid": DSID})
    return service, session


class SharedStreamsServiceTests(unittest.TestCase):
    """The service, its host and the 330 redirect."""

    def test_changes_lists_albums_and_cursor(self):
        service, session = make_service(ResponseMock(GETCHANGES_OK))
        changes = service.changes()
        assert isinstance(changes, SharedChanges)
        assert [a.guid for a in changes.albums] == [ALBUM_BEACH, ALBUM_HIKE]
        assert changes.rootctag == "ctag-root-1"
        assert changes.changed_ids == {ALBUM_BEACH, ALBUM_HIKE}
        url, kwargs = session.calls[0]
        assert url == f"https://p31-sharedstreams.icloud.com/{DSID}/sharedstreams/getchanges"
        assert kwargs["json"] == {"rootctag": None}

    def test_changes_sends_the_cursor(self):
        service, session = make_service(ResponseMock({"albums": []}))
        changes = service.changes("ctag-root-0")
        assert session.calls[0][1]["json"] == {"rootctag": "ctag-root-0"}
        assert changes.albums == []
        assert changes.rootctag == "ctag-root-0"
        assert changes.changed_ids == set()

    def test_albums_carry_their_own_host_and_token(self):
        service, _ = make_service(ResponseMock(GETCHANGES_OK))
        beach, hike = service.changes().albums
        assert (beach.host, beach.token) == ("p42", TOKEN_BEACH)
        assert (hike.host, hike.token) == ("p77", TOKEN_HIKE)

    def test_album_without_location_uses_the_service_host(self):
        service, _ = make_service(ResponseMock({"albums": [{"albumguid": ALBUM_BEACH}]}))
        album = service.changes().albums[0]
        assert album.host == "p31"
        assert album.token is None

    def test_album_repr_names_the_guid(self):
        service, _ = make_service(ResponseMock(GETCHANGES_OK))
        assert repr(service.changes().albums[0]) == f"<SharedAlbum: guid={ALBUM_BEACH}>"

    def test_entries_without_a_guid_are_skipped(self):
        service, _ = make_service(ResponseMock({"albums": [{"albumlocation": "x"}, "junk", {"albumguid": ALBUM_HIKE}]}))
        assert [a.guid for a in service.changes().albums] == [ALBUM_HIKE]

    def test_330_moves_to_the_advertised_host(self):
        service, session = make_service(
            ResponseMock({}, status_code=330, headers=MOVED),
            ResponseMock({"albums": []}),
            ResponseMock({"albums": []}),
        )
        service.changes()
        assert session.calls[0][0].startswith("https://p31-sharedstreams.icloud.com/")
        assert session.calls[1][0].startswith("https://p42-sharedstreams.icloud.com/")
        service.changes()
        assert session.calls[2][0].startswith("https://p42-sharedstreams.icloud.com/")

    def test_330_loop_gives_up_after_three(self):
        service, session = make_service(*[ResponseMock({}, status_code=330, headers=MOVED) for _ in range(5)])
        with pytest.raises(ICloudPyAPIResponseException):
            service.changes()
        assert len(session.calls) == 3

    def test_330_without_a_host_header_raises(self):
        service, session = make_service(ResponseMock({}, status_code=330))
        with pytest.raises(ICloudPyAPIResponseException):
            service.changes()
        assert len(session.calls) == 1

    def test_params_carry_dsid_and_client_ids(self):
        service, session = make_service(ResponseMock({"albums": []}))
        service.changes()
        params = session.calls[0][1]["params"]
        assert params["dsid"] == DSID
        assert params["clientId"] == "client-1"
        assert params["clientBuildNumber"] == "2434Project28"
        assert params["clientMasteringNumber"] == "2434B20"
        assert session.calls[0][1]["timeout"] == 180

    def test_client_id_is_made_up_when_absent(self):
        session = FakeSession()
        service = SharedStreamsService(ROOT, session, {"dsid": DSID})
        assert service.params["clientId"]

    def test_host_defaults_to_p108(self):
        service, _ = make_service(root="")
        assert service.host == "p108"


class ViewSession(FakeSession):
    """Answers webgetalbumview for whichever guids the request names."""

    def __init__(self, known=None):
        super().__init__()
        self.known = known

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        guids = kwargs["json"]["albumguids"]
        return ResponseMock(
            {
                "albums": [
                    {"albumguid": g, "albumctag": f"ctag-{g}", "attributes": {"name": f"Album {g}"}}
                    for g in guids
                    if self.known is None or g in self.known
                ]
            }
        )


def make_albums(service, count_by_host):
    entries = []
    for host, count in count_by_host.items():
        for n in range(count):
            guid = f"{host}-album-{n}"
            entries.append(
                {
                    "albumguid": guid,
                    "albumlocation": f"https://{host}-sharedstreams.icloud.com/tok-{guid}/sharedstreams/",
                }
            )
    return [SharedAlbum(service, entry) for entry in entries]


class SharedAlbumDetailsTests(unittest.TestCase):
    """Owner, creation date, names and tags."""

    def album(self, **extra):
        service, _ = make_service()
        return SharedAlbum(service, {"albumguid": ALBUM_BEACH, **extra})

    def test_album_created_date_parsed(self):
        album = self.album(creationdate=1700000000000)
        assert album.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)

    def test_album_created_date_read_from_attributes_and_iso_text(self):
        album = self.album(attributes={"createDate": "2023-11-14T22:13:20Z"})
        assert album.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)

    def test_album_created_date_none_when_absent_or_unreadable(self):
        assert self.album().created is None
        assert self.album(creationdate="not a date").created is None
        assert self.album(creationdate=True).created is None

    def test_subscribed_album_carries_owner_first_name(self):
        album = self.album(ownerfirstname="Sam", ownerlastname="Rivers")
        assert album.owned is False
        assert album.owner_first_name == "Sam"

    def test_subscribed_album_without_a_first_name(self):
        album = self.album(owneremail="sam@example.invalid")
        assert album.owned is False
        assert album.owner_first_name is None

    def test_own_album_has_no_owner(self):
        album = self.album()
        assert album.owned is True
        assert album.owner_first_name is None
        assert album.name is None
        assert album.ctag is None

    def test_views_batch_by_host_ten_at_a_time(self):
        session = ViewSession()
        service = SharedStreamsService(ROOT, session, {"dsid": DSID})
        albums = make_albums(service, {"p42": 12, "p77": 11})
        service.views(albums)
        assert len(session.calls) == 4
        sizes = [len(kwargs["json"]["albumguids"]) for _, kwargs in session.calls]
        assert sorted(sizes) == [1, 2, 10, 10]
        for url, kwargs in session.calls:
            assert f"/{DSID}/sharedstreams/webgetalbumview" in url
            hosts = {g.split("-")[0] for g in kwargs["json"]["albumguids"]}
            assert len(hosts) == 1
            assert url.startswith(f"https://{hosts.pop()}-sharedstreams.icloud.com/")
        assert all(a.ctag == f"ctag-{a.guid}" and a.name == f"Album {a.guid}" for a in albums)

    def test_view_missing_album_keeps_ctag_none(self):
        session = ViewSession(known={"p42-album-0"})
        service = SharedStreamsService(ROOT, session, {"dsid": DSID})
        first, second = make_albums(service, {"p42": 2})
        service.views([first, second])
        assert first.ctag == "ctag-p42-album-0"
        assert second.ctag is None
        assert second.name is None

    def test_view_fills_name_from_albumname_and_created_when_missing(self):
        service, _ = make_service(
            ResponseMock(
                {
                    "albums": [
                        {"albumguid": ALBUM_BEACH, "albumctag": "t1", "albumname": "Beach Week", "created": 1700000000}
                    ]
                }
            )
        )
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH})
        service.views([album])
        assert album.name == "Beach Week"
        assert album.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)

    def test_view_keeps_the_created_date_getchanges_gave(self):
        service, _ = make_service(ResponseMock({"albums": [{"albumguid": ALBUM_BEACH, "created": 1}]}))
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH, "creationdate": 1700000000000})
        service.views([album])
        assert album.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)

    def test_view_follows_a_host_move_for_the_batch(self):
        service, session = make_service(
            ResponseMock({}, status_code=330, headers=MOVED),
            ResponseMock({"albums": [{"albumguid": ALBUM_BEACH, "albumctag": "t1"}]}),
        )
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH})
        service.views([album])
        assert album.host == "p42"
        assert album.ctag == "t1"
        assert service.host == "p31"

    def test_view_skips_junk_entries(self):
        service, _ = make_service(ResponseMock({"albums": ["junk", {"albumguid": "other"}]}))
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH})
        service.views([album])
        assert album.ctag is None


class SharedAlbumsPropertyTests(unittest.TestCase):
    """api.shared_albums."""

    def test_property_builds_the_service_once(self):
        api = ICloudPyServiceMock(AUTHENTICATED_USER, VALID_PASSWORD)
        service = api.shared_albums
        assert isinstance(service, SharedStreamsService)
        assert service.host == "p31"
        assert service.params["dsid"]
        assert api.shared_albums is service

    def test_property_raises_when_not_advertised(self):
        api = ICloudPyServiceMock(AUTHENTICATED_USER, VALID_PASSWORD)
        del api._webservices["sharedstreams"]
        with pytest.raises(ICloudPyServiceNotActivatedException):
            api.shared_albums  # noqa: B018
