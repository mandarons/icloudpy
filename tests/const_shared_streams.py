"""Shared Albums test constants.

Made-up data in the shapes the sharedstreams service returns. No real names,
ids, hosts or tokens.
"""

import base64

DSID = "10000000001"

ALBUM_BEACH = "11111111-1111-4111-8111-111111111111"
ALBUM_HIKE = "22222222-2222-4222-8222-222222222222"

TOKEN_BEACH = "B0beachtoken"
TOKEN_HIKE = "B0hiketoken"

GETCHANGES_OK = {
    "rootctag": "ctag-root-1",
    "albums": [
        {
            "albumguid": ALBUM_BEACH,
            "albumlocation": f"https://p42-sharedstreams.icloud.com/{TOKEN_BEACH}/sharedstreams/",
            "personid": "20000000001",
        },
        {
            "albumguid": ALBUM_HIKE,
            "albumlocation": f"https://p77-sharedstreams.icloud.com/{TOKEN_HIKE}/sharedstreams/",
            "personid": "20000000002",
            "ownerfirstname": "Sam",
        },
    ],
    "albumstatechanges": [ALBUM_BEACH],
    "sharinginfochanges": [{"albumguid": ALBUM_HIKE}, ALBUM_BEACH],
}

CREATED_MS = 1700000000000
ADDED_MS = 1700003600000
PERSON_SAM = "20000000001"


def _res(url, size, width=None, height=None, file_type=None, prefix="resOriginal"):
    """The fields one rendition adds to a CPLMaster."""
    fields = {f"{prefix}Res": {"value": {"size": size, "downloadURL": url}, "type": "ASSETID"}}
    if width:
        fields[f"{prefix}Width"] = {"value": width}
        fields[f"{prefix}Height"] = {"value": height}
    if file_type:
        fields[f"{prefix}FileType"] = {"value": file_type}
    return fields


def master_record(name, filename, *, uti="public.jpeg", renditions=None, created=CREATED_MS, fingerprint="fp-1"):
    """A CPLMaster. ``renditions`` are (prefix, size, width, height, file_type) tuples."""
    fields = {"itemType": {"value": uti}}
    if filename is not None:
        fields["filenameEnc"] = {"value": base64.b64encode(filename.encode()).decode()}
    if created is not None:
        fields["originalCreationDate"] = {"value": created}
    if fingerprint is not None:
        fields["resOriginalFingerprint"] = {"value": fingerprint}
    for prefix, size, width, height, file_type in renditions or []:
        fields.update(_res(f"https://cvws.example.invalid/{name}/{prefix}", size, width, height, file_type, prefix))
    return {"recordName": name, "recordType": "CPLMaster", "fields": fields}


def asset_record(name, master_name, *, contributor=PERSON_SAM, position=1, added=ADDED_MS):
    """A CPLAsset pointing at its master."""
    fields = {
        "masterRef": {"value": {"recordName": master_name, "zoneID": {"zoneName": "SharedSync"}}},
        "contributedBy": {"value": contributor},
        "assetPosition": {"value": position},
    }
    if added is not None:
        fields["addedDate"] = {"value": added}
    return {"recordName": name, "recordType": "CPLAsset", "fields": fields}


def photo_pair(n, filename=None, **kwargs):
    """A still photo as the two records Apple sends, plus the fingerprint it carries."""
    renditions = [
        ("resOriginal", 1000 + n, 2048, 1536, "public.jpeg"),
        ("resJPEGThumb", 10, 256, 192, "public.jpeg"),
    ]
    master = master_record(
        f"master-{n}", filename or f"IMG_{n:04d}.JPG", renditions=renditions, fingerprint=f"fp-{n}", **kwargs
    )
    return [master, asset_record(f"asset-{n}", f"master-{n}", position=n)]
