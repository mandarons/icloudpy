# Changelog

All notable changes to iCloudPy are documented here. Release notes for every
release, including older ones, are on the
[GitHub Releases page](https://github.com/mandarons/icloudpy/releases).

## [Unreleased]

### Added

- Advanced Data Protection (ADP) support. An ADP account keeps its iCloud
  data end-to-end encrypted, so a web session cannot read it until Apple
  releases per-service encryption (PCS) cookies to that session — and Apple
  does that only after the user approves a prompt on a trusted device.
  `api.pcs_required_for(service)` reports, without a request, whether a
  service advertises `pcsRequired`; `api.ensure_pcs(service, on_waiting=…,
  timeout=…)` runs Apple's three-step flow and returns a `PCSResult`.
  `on_waiting` fires once, just before the first blocking poll, so a caller
  can tell its user to approve the prompt; `interrupt` keeps a daemon
  responsive. Failures raise `ICloudPyPCSRequiredException` subclasses that
  name the cause (web access off, session cannot request access, timeout,
  wrong `appName`). Every PCS request is shaped the way Apple's web client
  shapes it — the client build numbers in the query string and a per-attempt
  `workflowUuid` in a `text/plain` JSON body — because a request without them
  is answered `422` with an empty body. A rejected request reports its own
  shape (parameter, body-key and cookie *names*, never values), so a failure
  can be pasted into a report without exposing account data. The service
  session now sends the browser `User-Agent` from sign-in onward (as icloudpd
  does), so SRP sign-in, `accountLogin` and PCS calls share one client
  fingerprint; a custom `PCSTarget` lets callers unlock other PCS-protected
  services; `http_timeout` bounds each HTTP request, and the default wait is
  now 120 seconds with a 3-second poll. A partial cookie set is logged and
  accepted, while zero expected cookies still raises
  `ICloudPyPCSAppNameMismatchException` (now a subclass of
  `ICloudPyPCSRequiredException`). Network failures raise
  `ICloudPyPCSConnectionException`, an error payload or response headers from
  `requestWebAccessState` are reported instead of being read as an unknown
  state, and the failure shape includes header names and client build numbers.
  The web-access-disabled message now names the iOS 26 setting (`Allow Data
  Access` under iCloud → iCloud.com). This is **not**
  unattended support: approval recurs
  whenever the cookies expire
  ([#20](https://github.com/mandarons/icloudpy/issues/20)).
- `api.terms_update_needed` and `api.repair_needed` surface Apple's
  `termsUpdateNeeded` / `isRepairNeeded` flags, which otherwise show up only
  as an unexplained data-access failure.

### Fixed

- The session file and the cookie jar are written atomically, with a
  merge-on-write for cookies. Two instances share one cookie directory in a
  container (the sync loop and the web UI), and each used to rewrite the whole
  jar from its own memory, so a cookie one of them had just obtained could be
  erased by a stale copy of the other.
- Both files are now created owner-readable only (`0600`). The `.session`
  file, which holds the session and trust tokens, was previously created with
  the process umask (`0644` in a default container).
- Drive: downloading a file whose contents are JSON (for example, a document
  containing `error` or `reason` fields) returns the file instead of raising
  `ICloudPyAPIResponseException`, and streamed downloads no longer consume the
  response body before the caller reads it. Failed data-token transfers keep
  the session's retry behaviour and the library's exception type with Apple's
  error detail ([#238](https://github.com/mandarons/icloudpy/pull/238)).

## [0.13.0] - 2026-12-29

### Added

- Shared Albums: `api.shared_albums` lists the Shared Albums the account owns or
  subscribes to, and the photos and videos in each. `changes()` returns the
  albums with what changed since a saved `rootctag`, `views()` fills in each
  album's name and change tag, and `SharedAlbum.assets()` yields `SharedAsset`
  objects with the same `filename`, `versions` and `download()` as `PhotoAsset`.
  A page that fails raises rather than reading as an empty album. Accounts
  without the service raise `ICloudPyServiceNotActivatedException`, as the other
  services do ([#230](https://github.com/mandarons/icloudpy/pull/230)).

### Fixed

- Sign-in: send the `X-Apple-Frame-Id` header, matching `X-Apple-OAuth-State`,
  and retry the initial SRP request once when Apple responds with HTTP 400 and
  service error `-900007` (without `Retry-After`), using a fresh challenge and
  updated session headers. This addresses the HTTP 503 and
  `RuntimeError: Bad username or password` failures during sign-in
  ([#231](https://github.com/mandarons/icloudpy/pull/231)).
- CLI: a service-side sign-in failure such as HTTP 503 is reported with its
  service error and HTTP status instead of `Bad username or password`, and the
  stored keyring password is left untouched
  ([#235](https://github.com/mandarons/icloudpy/issues/235),
  [#237](https://github.com/mandarons/icloudpy/pull/237)).

## [0.12.0] - 2026-10-25

### Added

- Drive: `api.drive.get_recent_docs()` lists the recently opened iCloud Drive
  documents, newest first, as `DriveNode` objects, so `name`, `size`, the date
  properties and `open()` work as they do for any other drive node. It lists the
  main Drive zone by default; pass `zone="_all_"` to ask for every zone. Apple
  caps the listing and reports `MORE_AVAILABLE` when it does; the returned
  `RecentDocs` list exposes `status`, `more_available` and a `next_page` cursor,
  and `get_recent_docs(next_page=...)` continues from it
  ([#135](https://github.com/mandarons/icloudpy/issues/135),
  [#209](https://github.com/mandarons/icloudpy/pull/209)).

### Changed

- Python 3.14 is now the minimum supported version. 3.10 reached end of life
  on 2026-10-01, and the floor also moves past the still-supported 3.11-3.13
  deliberately: 3.14 is what CI and the devcontainer image run, so the
  supported range matches what is tested. `python_requires`, the classifiers,
  the README badge and the Ruff target all move together.
- Refreshed the pinned runtime and test dependencies to their latest releases,
  and bumped the GitHub Actions, Allure CLI and pre-commit hook revisions.
- Dependabot now also tracks the `github-actions` and `devcontainers`
  ecosystems, not just `pip`.
- Consolidated the Python toolchain on Ruff: linting, import sorting,
  pyupgrade-style rewrites and formatting now run through Ruff, replacing
  Black, isort, autoflake, pyupgrade and flake8. Removed the unused `pytz`
  and `certifi` pins (the latter is a `requests` dependency), plus `IPython`
  and the explicit `coverage` pin that `pytest-cov` already provides.

### Fixed

- Photos: `PhotoAsset.versions` now reads each version from the `CPLAsset`
  record first and falls back to `CPLMaster` per version. Apple stores the
  edited rendition (`resJPEGFull*`) on the asset record and the
  originals/alternates on the master record, so consulting only the master hid
  every edit: an edited photo reported `original`/`medium`/`thumb` and no
  `full` version, and consumers could not download the edit at all
  ([icloud-docker#292](https://github.com/mandarons/icloud-docker/issues/292)).
  Unedited photos are unchanged (no `full` version). Because the lookup is per
  version key, an edited asset's `medium`, `thumb` and Live Photo
  `live_video_*` renditions also come from the asset record and therefore
  describe the edit; edited movies expose the edited video as the video
  `full` ([#206](https://github.com/mandarons/icloudpy/pull/206)).

## [0.11.0] - 2026-10-17

### Added

- Photos: `ICloudPyService(..., photos_require_finished_index=False)` opens
  Photos while Apple is still indexing a library, instead of raising
  `ICloudPyServiceNotActivatedException`. Apple can report a library as
  indexing for weeks while listing it in full, and until now a consumer could
  not open it at all and backed up nothing meanwhile. The option covers the
  primary library and every library from `libraries`; each exposes
  `indexing_state` (`RUNNING`, `FINISHED`, ...) so a consumer can keep
  downloading while treating the listing as possibly incomplete. The default
  is unchanged (`True`), and `indexing_state` is a snapshot taken when the
  library is opened, not refreshed (#202).
- Photos: `PhotoAsset.zone_id` -- the CloudKit zone an asset belongs to, so a
  consumer re-fetching an asset's records can address the right library. An
  asset built without one falls back to the service's zone, as before (#201).

### Changed

- `ZONE_NOT_FOUND` now raises `ICloudPyLibraryUnavailableException` instead of
  `ICloudPyServiceNotActivatedException` -- including for the primary library
  (`api.photos`). Handlers catching `ICloudPyServiceNotActivatedException`
  specifically no longer see that code; both types remain subclasses of
  `ICloudPyAPIResponseException`, so broad handlers are unaffected. See the
  isolation entry under Fixed (#192).
- CI: Allure report generation no longer builds a Docker image from
  `public.ecr.aws` on every job. Anonymous pulls there are quota-limited per
  IP, and GitHub's shared runner IPs exhausted that quota, failing the report
  step after the tests had already passed. A local composite action downloads
  the same pinned Allure CLI (2.44.0) from Maven Central and reproduces the
  output contract; when the tests died before writing results, report
  generation is skipped with a warning instead of masking the failure with an
  infrastructure error (#203).
- Runtime dependency bump: `pytz` 2026.5.
- Development tooling bumps: `ruff` 0.17.0, `black` 26.10.1, `coverage` 7.16.2,
  `allure-pytest` 2.16.2.

### Fixed

- Photos: one broken library (CloudKit zone) no longer takes down the others.
  Library enumeration now skips zones Apple rejects outright with
  `400 Index has invalid data` or `ZONE_NOT_FOUND`, and non-photo `CMM-*`
  zones, logging a warning instead of crashing the whole call. Any later
  zone-scoped failure
  raises the new `ICloudPyLibraryUnavailableException` (a subclass of
  `ICloudPyAPIResponseException`, naming the zone), so consumers can skip the
  failing library and continue with the rest. A failed `zones/list` now
  surfaces the original error instead of `UnboundLocalError` (#179).
  One boundary of that isolation is worth stating explicitly:
  - A library that is still _indexing_ is not covered: it keeps raising
    `ICloudPyServiceNotActivatedException` from the first access, so one
    unfinished index still fails the whole `libraries` call (an unfinished
    index is an account-wide wait, unchanged from previous releases). Pass
    `photos_require_finished_index=False` to open it anyway.
- Photos: `PhotoAsset.delete()` now addresses the photo's own library. Every
  asset was handed the `PhotosService`, whose zone is always `PrimarySync`, so
  deleting a photo from any other library (a Shared Library, say) targeted a
  record that does not exist there (#201).
- Photos: an album with no zone now falls back to `{"zoneName": "PrimarySync"}`
  rather than the bare string `"PrimarySync"`, the shape its zone lookups and
  `delete()` expect (#201).

## [0.10.0] - 2026-09-29

### Added

- Sign-in for Apple IDs protected by a hardware security key (#174). Once
  security keys are enrolled, Apple stops issuing 6-digit codes and returns a
  WebAuthn challenge instead; the new API completes it:
  - `ICloudPyService.security_key_challenge` -- the pending challenge, or `None`
  - `ICloudPyService.confirm_security_key(assertion=None, device=None)` --
    sign with an attached FIDO2 key (or submit an assertion built elsewhere)
  - `ICloudPyService.sign_security_key_challenge(challenge, device)` -- sign
    without submitting
  - `ICloudPyService.fido2_devices` -- attached FIDO2 devices
  - `icloudpy.base.build_security_key_assertion(response, rp_id, request_id=None)`
    -- turn a WebAuthn `AuthenticatorAssertionResponse` into Apple's payload
  - New optional extra: `pip install "icloudpy[security-key]"` installs `fido2`.
    The dependency stays optional -- it is only imported when a challenge is
    signed locally.
- README: new "Hardware security keys" section, and the 2SA/2FA example now
  branches between a security key and a 6-digit code.

### Fixed

- Drive downloads now forward `timeout` to the `by_id` metadata lookup as well
  as to the data transfer, so a stalled lookup can no longer hang a worker
  thread forever (#186). `stream` is intentionally not forwarded to the lookup.

### Changed

- Minimum supported Python version is now 3.10, matching the CI runtime and the
  README badge. `python_requires` previously declared `>=3.8`, but the pinned
  runtime dependencies already required 3.10 (`requests` 2.34, `click` 8.5,
  `tzlocal` 5.4), and pyupgrade now enforces `--py310-plus` instead of
  `--py39-plus`.
- CI now also runs on changes to `setup.py`, `MANIFEST.in`, `README.md` and
  `CHANGELOG.md`; those paths were filtered out before, so packaging and
  documentation changes shipped without a test run.
- Documentation: `DriveNode.open()`'s `timeout` support is now documented; the
  README's 2SA/2FA sample was modernized to Python 3, and it now notes that the
  `icloud` CLI does not support security-key accounts yet.
- Runtime dependency bumps: `requests` 2.34.2, `click` 8.5.0, `tzlocal` 5.4.4,
  `pytz` 2026.4, `certifi` 2026.7.22.
- Development: `AGENTS.md` added; CI tooling updates (ruff, black, coverage,
  pre-commit, setuptools, build, allure-pytest, pytest).

## [0.9.0] - 2026-05-31

### Added

- Surface the Live Photo `.mov` pair via `versions` (#139).
- `PhotoAlbum.iter_chunks` -- fixed-size batches for bounded-memory bulk
  download (#140).

### Fixed

- Trigger the 2FA push notification on iOS 26.4+, resolving an auth stall
  (#138).

**Full changelog**: https://github.com/mandarons/icloudpy/compare/v0.9.0...HEAD
