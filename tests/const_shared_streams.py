"""Shared Albums test constants.

Made-up data in the shapes the sharedstreams service returns. No real names,
ids, hosts or tokens.
"""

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
