"""Tests for the Shared Streams (Shared Albums) service."""

import unittest
from datetime import UTC, datetime

import pytest

from icloudpy.exceptions import ICloudPyAPIResponseException, ICloudPyServiceNotActivatedException
from icloudpy.services.shared_streams import SharedAlbum, SharedAsset, SharedChanges, SharedStreamsService

from . import ICloudPyServiceMock, ResponseMock
from .const import AUTHENTICATED_USER, VALID_PASSWORD
from .const_shared_streams import (
    ALBUM_BEACH,
    ALBUM_HIKE,
    DSID,
    GETCHANGES_OK,
    PERSON_SAM,
    TOKEN_BEACH,
    TOKEN_HIKE,
    asset_record,
    master_record,
    photo_pair,
)

ROOT = "https://p31-sharedstreams.icloud.com:443"
MOVED = {"X-Apple-MMe-Host": "p42-sharedstreams.icloud.com"}


class FakeSession:
    """Plays back queued responses and records each request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        return self._next(url, kwargs)

    def get(self, url, **kwargs):
        return self._next(url, kwargs)

    def _next(self, url, kwargs):
        self.calls.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            # The real session raises on an error status.
            raise response
        return response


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

    def test_changes_without_an_album_list_raises(self):
        for body in ({}, {"albums": None}, {"albums": "x"}):
            service, _ = make_service(ResponseMock(body))
            with pytest.raises(ICloudPyAPIResponseException):
                service.changes()

    def test_changes_error_status_raises(self):
        service, _ = make_service(ResponseMock({"albums": []}, status_code=403))
        with pytest.raises(ICloudPyAPIResponseException) as caught:
            service.changes()
        assert caught.value.code == 403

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
        assert self.album(creationdate=9e18).created is None, "out of range must not stop the listing"
        assert self.album(creationdate=float("nan")).created is None

    def test_subscribed_album_carries_owner_first_name(self):
        album = self.album(firstname="Sam", lastname="Rivers", personid="20000000001", subscriptiondate=1700000000000)
        assert album.owned is False
        assert album.owner_first_name == "Sam"
        assert album.owner_person_id == "20000000001"
        assert album.subscribed == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)

    def test_subscribed_album_without_a_first_name(self):
        album = self.album(personid="20000000001", firstname="")
        assert album.owned is False
        assert album.owner_first_name is None
        assert album.subscribed is None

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

    def test_view_ownerdsid_settles_owned(self):
        mine = {"albumguid": ALBUM_BEACH, "ownerdsid": int(DSID)}
        theirs = {"albumguid": ALBUM_HIKE, "ownerdsid": "20000000001"}
        service, _ = make_service(ResponseMock({"albums": [mine, theirs]}))
        # getchanges said "subscribed" for the first and said nothing for the second.
        first = SharedAlbum(service, {"albumguid": ALBUM_BEACH, "personid": "x", "firstname": "Sam"})
        second = SharedAlbum(service, {"albumguid": ALBUM_HIKE})
        service.views([first, second])
        assert first.owned is True
        assert second.owned is False

    def test_view_without_ownerdsid_keeps_the_getchanges_guess(self):
        service, _ = make_service(ResponseMock({"albums": [{"albumguid": ALBUM_BEACH}]}))
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH, "personid": "x"})
        service.views([album])
        assert album.owned is False

    def test_attributes_win_over_top_level_for_name_and_created(self):
        album = self.album(name="Top", created=1, attributes={"name": "Beach Week", "creationDate": 1700000000000})
        assert album.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
        service, _ = make_service(
            ResponseMock({"albums": [{"albumguid": ALBUM_BEACH, "name": "Top", "attributes": {"name": "Beach Week"}}]})
        )
        named = SharedAlbum(service, {"albumguid": ALBUM_BEACH})
        service.views([named])
        assert named.name == "Beach Week"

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


def records_response(*pairs):
    return ResponseMock({"records": [record for pair in pairs for record in pair]})


def make_album(*responses):
    service, session = make_service(*responses)
    album = SharedAlbum(
        service,
        {
            "albumguid": ALBUM_BEACH,
            "albumlocation": f"https://p42-sharedstreams.icloud.com/{TOKEN_BEACH}/sharedstreams/",
        },
    )
    return album, session


def make_asset(*renditions, uti="public.jpeg", filename="IMG_0001.JPG", **master_kwargs):
    service, _ = make_service()
    master = master_record("master-1", filename, uti=uti, renditions=renditions, **master_kwargs)
    return SharedAsset(service, master, asset_record("asset-1", "master-1"))


class SharedAssetListingTests(unittest.TestCase):
    """SharedAlbum.assets paging and pairing."""

    def test_limit_is_cumulative(self):
        album, session = make_album(
            records_response(*[photo_pair(n) for n in range(500)]),
            records_response(photo_pair(500)),
        )
        assets = list(album.assets())
        assert len(assets) == 501
        first, second = (kwargs["json"] for _, kwargs in session.calls)
        assert first == {"albumguid": ALBUM_BEACH, "offset": "0", "limit": "500"}
        assert second == {"albumguid": ALBUM_BEACH, "offset": "500", "limit": "1000"}
        url = session.calls[0][0]
        assert url == f"https://p42-sharedstreams.icloud.com/{TOKEN_BEACH}/sharedstreams/webgetassets"

    def test_stops_on_short_page(self):
        album, session = make_album(records_response(photo_pair(1), photo_pair(2)))
        assert [a.id for a in album.assets(page_size=3)] == ["master-1", "master-2"]
        assert len(session.calls) == 1

    def test_empty_album_makes_one_call(self):
        album, session = make_album(ResponseMock({"records": []}))
        assert list(album.assets()) == []
        assert len(session.calls) == 1

    def test_pairs_assets_with_masters(self):
        leftover_master = [master_record("master-9", "IMG_0009.JPG")]
        album, _ = make_album(records_response(photo_pair(1), leftover_master, [{"recordType": "X"}]))
        assert [a.id for a in album.assets()] == ["master-1"]

    def test_pair_split_across_a_page_boundary_is_yielded(self):
        first, second = photo_pair(1), photo_pair(2)
        album, session = make_album(
            records_response([first[0], first[1], second[1]]),
            records_response([second[0]]),
        )
        assert [a.id for a in album.assets(page_size=2)] == ["master-1", "master-2"]
        assert len(session.calls) == 2

    def test_asset_whose_master_never_arrives_raises(self):
        album, _ = make_album(records_response(photo_pair(1), [asset_record("asset-8", "master-missing")]))
        pages = album.assets()
        assert next(pages).id == "master-1"
        with pytest.raises(ICloudPyAPIResponseException):
            next(pages)

    def test_asset_without_a_usable_master_ref_raises(self):
        bad = {"recordName": "asset-7", "recordType": "CPLAsset", "fields": {"masterRef": {"value": "oops"}}}
        none = {"recordName": "asset-6", "recordType": "CPLAsset", "fields": {}}
        for orphan in (bad, none):
            album, _ = make_album(records_response(photo_pair(1), [orphan]))
            with pytest.raises(ICloudPyAPIResponseException):
                list(album.assets(page_size=5))

    def test_error_status_with_a_json_body_raises(self):
        album, _ = make_album(ResponseMock({"unexpected": True}, status_code=503))
        with pytest.raises(ICloudPyAPIResponseException) as caught:
            list(album.assets())
        assert caught.value.code == 503

    def test_an_empty_answer_on_a_later_page_raises(self):
        album, _ = make_album(records_response(photo_pair(1), photo_pair(2)), ResponseMock({}))
        pages = album.assets(page_size=2)
        assert [next(pages).id, next(pages).id] == ["master-1", "master-2"]
        with pytest.raises(ICloudPyAPIResponseException):
            next(pages)

    def test_an_answer_that_is_not_a_json_object_raises(self):
        for response in (ResponseMock(["records"]), ResponseMock(None)):
            album, _ = make_album(response)
            with pytest.raises(ICloudPyAPIResponseException):
                list(album.assets())

    def test_an_answer_that_is_not_json_raises(self):
        class NotJson(ResponseMock):
            def json(self, **kwargs):
                raise ValueError("no json")

        album, _ = make_album(NotJson({}))
        with pytest.raises(ICloudPyAPIResponseException):
            list(album.assets())

    def test_page_error_raises(self):
        album, _ = make_album(
            records_response(photo_pair(1), photo_pair(2)),
            ICloudPyAPIResponseException("Gateway Time-out", 504),
        )
        pages = album.assets(page_size=2)
        assert next(pages).id == "master-1"
        assert next(pages).id == "master-2"
        with pytest.raises(ICloudPyAPIResponseException):
            next(pages)

    def test_a_host_move_is_followed_and_remembered(self):
        album, session = make_album(
            ResponseMock({}, status_code=330, headers={"X-Apple-MMe-Host": "p55-sharedstreams.icloud.com"}),
            records_response(photo_pair(1)),
        )
        assert len(list(album.assets())) == 1
        assert session.calls[1][0].startswith("https://p55-sharedstreams.icloud.com/")
        assert album.host == "p55"

    def test_album_without_a_token_raises(self):
        service, session = make_service()
        album = SharedAlbum(service, {"albumguid": ALBUM_BEACH})
        with pytest.raises(ICloudPyAPIResponseException):
            list(album.assets())
        assert session.calls == []


class SharedAssetTests(unittest.TestCase):
    """SharedAsset, field by field."""

    def test_surface_of_a_photo(self):
        service, _ = make_service()
        master, asset = photo_pair(3)
        photo = SharedAsset(service, master, asset)
        assert photo.id == "master-3"
        assert photo.filename == "IMG_0003.JPG"
        assert photo.created == datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
        assert photo.added_date == datetime(2023, 11, 14, 23, 13, 20, tzinfo=UTC)
        assert photo.size == 1003
        assert photo.item_type == "image"
        assert photo.fingerprint == "fp-3"
        assert photo.contributed_by == PERSON_SAM
        assert photo.position == 3
        assert photo.live_video is None
        assert photo.thumbnail_url == "https://cvws.example.invalid/master-3/resJPEGThumb"
        assert repr(photo) == "<SharedAsset: id=master-3>"
        original = photo.versions["original"]
        assert original == {
            "filename": "IMG_0003.JPG",
            "width": 2048,
            "height": 1536,
            "size": 1003,
            "url": "https://cvws.example.invalid/master-3/resOriginal",
            "type": "public.jpeg",
        }
        assert photo.versions is photo.versions

    def test_filename_decodes_base64(self):
        assert make_asset(filename="Beach Week é.HEIC").filename == "Beach Week é.HEIC"

    def test_filename_missing_or_unreadable_is_none(self):
        assert make_asset(filename=None).filename is None
        service, _ = make_service()
        master, asset = photo_pair(1)
        master["fields"]["filenameEnc"] = {"value": "//4="}
        assert SharedAsset(service, master, asset).filename is None

    def test_missing_dates_are_none(self):
        service, _ = make_service()
        master = master_record("m", "a.jpg", created=None)
        asset = asset_record("a", "m", added=None)
        photo = SharedAsset(service, master, asset)
        assert photo.created is None
        assert photo.added_date is None

    def test_live_photo_has_video(self):
        photo = make_asset(
            ("resOriginal", 500, 2048, 1536, "public.heic"),
            ("resOriginalVidCompl", 900, 1280, 720, "com.apple.quicktime-movie"),
            uti="public.heic",
        )
        assert photo.item_type == "image"
        assert photo.live_video["size"] == 900
        assert photo.live_video["url"].endswith("resOriginalVidCompl")
        assert photo.versions["original"]["size"] == 500

    def test_movie_original_is_medium_video(self):
        movie = make_asset(
            ("resOriginal", 50, 640, 360, "public.jpeg"),
            ("resVidMed", 7000, 1280, 720, "com.apple.quicktime-movie"),
            ("resVidSmall", 3000, 640, 360, "com.apple.quicktime-movie"),
            uti="com.apple.quicktime-movie",
            filename="MVI_0001.MOV",
        )
        assert movie.item_type == "movie"
        assert movie.versions["original"]["url"].endswith("resVidMed")
        assert movie.size == 7000
        assert movie.versions["video_small"]["size"] == 3000

    def test_item_type_falls_back_to_the_extension_then_the_renditions(self):
        assert make_asset(uti="x", filename="clip.mp4").item_type == "movie"
        assert make_asset(uti="x", filename="shot.PNG").item_type == "image"
        video = ("resVidMed", 1, None, None, None)
        assert make_asset(video, uti="x", filename="mystery.bin").item_type == "movie"
        assert (
            make_asset(video, ("resOriginalVidCompl", 1, None, None, None), uti="x", filename="m.bin").item_type
            == "image"
        )
        assert make_asset(uti="x", filename=None).item_type == "image"

    def test_movie_with_only_a_small_video_uses_it_as_original(self):
        movie = make_asset(
            ("resVidSmall", 3000, 640, 360, "com.apple.quicktime-movie"),
            uti="com.apple.quicktime-movie",
            filename="MVI_0002.MOV",
        )
        assert movie.versions["original"]["url"].endswith("resVidSmall")
        assert movie.size == 3000

    def test_movie_prefers_medium_over_small(self):
        movie = make_asset(("resVidSmall", 3, 1, 1, None), ("resVidMed", 7, 1, 1, None), uti="public.mpeg-4")
        assert movie.versions["original"]["size"] == 7

    def test_rendition_still_processing_does_not_exist(self):
        for broken in ({"value": {"downloadURL": "https://x.invalid/a"}}, {"value": {"size": 5}}, {"value": None}, {}):
            service, _ = make_service()
            master, asset = photo_pair(1)
            master["fields"]["resOriginalRes"] = broken
            photo = SharedAsset(service, master, asset)
            assert photo.size is None
            assert "original" not in photo.versions
            assert photo.download() is None
            assert photo.thumbnail_url is not None

    def test_movie_falls_back_to_small_when_medium_is_processing(self):
        movie = make_asset(("resVidSmall", 3, 1, 1, None), uti="public.mpeg-4")
        movie._master_record["fields"]["resVidMedRes"] = {"value": {"size": 7}}
        assert movie.versions["original"]["size"] == 3

    def test_size_is_none_without_an_original(self):
        assert make_asset().size is None
        assert make_asset().versions == {}

    def test_thumbnail_falls_back_to_the_smallest_jpeg(self):
        photo = make_asset(
            ("resOriginal", 1000, 2048, 1536, "public.jpeg"),
            ("resJPEGLarge", 800, 1600, 1200, "public.jpeg"),
            ("resJPEGMed", 300, 640, 480, "public.jpeg"),
        )
        assert photo.thumbnail_url.endswith("resJPEGMed")
        assert make_asset(("resOriginal", 1000, 2048, 1536, "public.jpeg")).thumbnail_url is None

    def test_download_uses_plain_get_with_stream(self):
        service, session = make_service(ResponseMock({}))
        master, asset = photo_pair(1)
        photo = SharedAsset(service, master, asset)
        response = photo.download(timeout=30)
        assert response is not None
        url, kwargs = session.calls[0]
        assert url == "https://cvws.example.invalid/master-1/resOriginal"
        assert kwargs == {"stream": True, "timeout": 30}

    def test_download_of_a_missing_version_is_none(self):
        service, session = make_service()
        master, asset = photo_pair(1)
        assert SharedAsset(service, master, asset).download("live_video") is None
        assert session.calls == []
