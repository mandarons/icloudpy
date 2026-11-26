"""Tests for the Shared Streams (Shared Albums) service."""

import unittest

import pytest

from icloudpy.exceptions import ICloudPyAPIResponseException, ICloudPyServiceNotActivatedException
from icloudpy.services.shared_streams import SharedChanges, SharedStreamsService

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
