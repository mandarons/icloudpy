"""Library base file."""

import base64
import getpass
import hashlib
import http.cookiejar as cookielib
import inspect
import json
import logging
from os import mkdir, path
from re import match
from tempfile import gettempdir
from uuid import uuid1

import srp
from requests import Session

from icloudpy import pcs, session_store
from icloudpy.exceptions import (
    ICloudPy2SARequiredException,
    ICloudPyAPIResponseException,
    ICloudPyFailedLoginException,
    ICloudPyServiceNotActivatedException,
)
from icloudpy.services import (
    AccountService,
    CalendarService,
    ContactsService,
    DriveService,
    FindMyiPhoneServiceManager,
    PhotosService,
    RemindersService,
    SharedStreamsService,
)
from icloudpy.utils import get_password_from_keyring

LOGGER = logging.getLogger(__name__)

HEADER_DATA = {
    "X-Apple-ID-Account-Country": "account_country",
    "X-Apple-ID-Session-Id": "session_id",
    "X-Apple-Session-Token": "session_token",
    "X-Apple-TwoSV-Trust-Token": "trust_token",
    "scnt": "scnt",
}


def _retry_srp_init(response):
    """Match only the transient Apple sign-in error observed in icloudpd #1530."""
    if response.status_code != 400 or "Retry-After" in response.headers:
        return False
    try:
        body = response.json()
    except ValueError:
        return False
    errors = body.get("serviceErrors") if isinstance(body, dict) else None
    return (
        isinstance(errors, list)
        and len(errors) == 1
        and isinstance(errors[0], dict)
        and str(errors[0].get("code")) == "-900007"
    )


class ICloudPyPasswordFilter(logging.Filter):
    """Password log hider."""

    def __init__(self, password):
        super().__init__(password)

    def filter(self, record):
        message = record.getMessage()
        if self.name in message:
            record.msg = message.replace(self.name, "*" * 8)
            record.args = []

        return True


class ICloudPySession(Session):
    """iCloud session."""

    def __init__(self, service):
        self.service = service
        Session.__init__(self)

    def request(self, method, url, **kwargs):  # pylint: disable=arguments-differ
        raw_download = kwargs.pop("_raw_download", False)
        # Charge logging to the right service endpoint
        callee = inspect.stack()[2]
        module = inspect.getmodule(callee[0])
        request_logger = logging.getLogger(module.__name__).getChild("http")
        if self.service.password_filter not in request_logger.filters:
            request_logger.addFilter(self.service.password_filter)

        request_logger.debug(f"{method} {url} {kwargs.get('data', '')}")

        has_retried = kwargs.get("retried")
        kwargs.pop("retried", None)
        response = super().request(method, url, **kwargs)

        content_type = response.headers.get("Content-Type", "").split(";")[0]
        json_mimetypes = ["application/json", "text/json"]

        for header, value in HEADER_DATA.items():
            if response.headers.get(header):
                session_arg = value
                self.service.session_data.update(
                    {session_arg: response.headers.get(header)},
                )

        # Persist session data and cookies atomically, merging cookies another
        # instance may have written in the meantime (see session_store). Both
        # files carry credentials, so both are written 0600.
        session_store.save_session_files(self.service)

        if not response.ok and (content_type not in json_mimetypes or response.status_code in [421, 450, 500]):
            try:
                # pylint: disable=W0212
                fmip_url = self.service._get_webservice_url("findme")
                if has_retried is None and response.status_code == 450 and fmip_url in url:
                    # Handle re-authentication for Find My iPhone
                    LOGGER.debug("Re-authenticating Find My iPhone service")
                    try:
                        self.service.authenticate(True, "find")
                    except ICloudPyAPIResponseException:
                        LOGGER.debug("Re-authentication failed")
                    kwargs["retried"] = True
                    kwargs["_raw_download"] = raw_download
                    return self.request(method, url, **kwargs)
            except Exception:
                pass

            if has_retried is None and response.status_code in [421, 450, 500]:
                api_error = ICloudPyAPIResponseException(
                    response.reason,
                    response.status_code,
                    retry=True,
                )
                request_logger.debug(api_error)
                kwargs["retried"] = True
                kwargs["_raw_download"] = raw_download
                return self.request(method, url, **kwargs)

            self._raise_error(response.status_code, response.reason)

        # A JSON document is file content, even when it contains API error keys.
        # Return successful downloads untouched; failures were handled above and
        # keep the session's retry behaviour and exception types.
        if raw_download and response.ok:
            return response

        if content_type not in json_mimetypes:
            return response

        try:
            data = response.json()
        except:  # noqa: E722
            request_logger.warning("Failed to parse response with JSON mimetype")
            return response

        request_logger.debug(data)

        if isinstance(data, dict):
            reason = data.get("errorMessage")
            reason = reason or data.get("reason")
            reason = reason or data.get("errorReason")
            if not reason and isinstance(data.get("error"), str):
                reason = data.get("error")
            if not reason and data.get("error"):
                reason = "Unknown reason"

            code = data.get("errorCode")
            if not code and data.get("serverErrorCode"):
                code = data.get("serverErrorCode")

            if reason:
                self._raise_error(code, reason)

        return response

    def _raise_error(self, code, reason):
        if self.service.requires_2sa and reason == "Missing X-APPLE-WEBAUTH-TOKEN cookie":
            raise ICloudPy2SARequiredException(self.service.user["apple_id"])
        if code in ("ZONE_NOT_FOUND", "AUTHENTICATION_FAILED"):
            reason = reason + ". Please log into https://icloud.com/ to manually finish setting up your iCloud service"
            api_error = ICloudPyServiceNotActivatedException(reason, code)
            LOGGER.error(api_error)

            raise api_error
        if code == "ACCESS_DENIED":
            reason = (
                reason + ".  Please wait a few minutes then try again."
                "The remote servers might be trying to throttle requests."
            )
        if code in [421, 450, 500]:
            reason = "Authentication required for Account."

        api_error = ICloudPyAPIResponseException(reason, code)
        LOGGER.error(api_error)
        raise api_error

    # Public method to resolve linting error
    def raise_error(self, code, reason):
        return self._raise_error(code=code, reason=reason)


# Apple serves its sign-in widget from here, so this is the origin a browser
# reports when signing a challenge for it.
SECURITY_KEY_ORIGIN = "https://idmsa.apple.com"

# Apple answers an accepted security key assertion with 409, alongside the
# ordinary success codes. 250 is its own "two-factor completed".
SECURITY_KEY_ACCEPTED_STATUSES = frozenset({200, 204, 250, 409})


def _b64_decode(value):
    """Decode Apple's base64, which is unpadded and may use either alphabet."""
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64_encode(value):
    """Encode bytes the way Apple's own client does."""
    return base64.b64encode(value).decode("ascii")


def build_security_key_assertion(response, rp_id, request_id=None):
    """Build the payload Apple expects from a WebAuthn assertion response.

    ``response`` is a ``fido2`` ``AuthenticatorAssertionResponse`` or any
    object exposing the same ``response`` and ``raw_id`` attributes.

    The challenge is taken from ``clientData`` rather than passed in, which
    keeps the value signed and the value declared in step.
    """
    client_data = bytes(response.response.client_data)
    challenge = json.loads(client_data).get("challenge", "")
    user_handle = response.response.user_handle

    return {
        "challenge": challenge.replace("-", "+").replace("_", "/"),
        "clientData": _b64_encode(client_data),
        "signatureData": _b64_encode(bytes(response.response.signature)),
        "authenticatorData": _b64_encode(bytes(response.response.authenticator_data)),
        "userHandle": _b64_encode(bytes(user_handle)).rstrip("=") if user_handle else "",
        "credentialID": _b64_encode(bytes(response.raw_id)),
        "rpId": rp_id,
        "requestId": request_id or "",
    }


class ICloudPyService:
    """
    A base authentication class for the iCloud service. Handles the
    authentication required to access iCloud services.

    Usage:
        from src import ICloudPyService
        icloudpy = ICloudPyService('username@apple.com', 'password')
        icloudpy.iphone.location()
    """

    def __init__(
        self,
        apple_id,
        password=None,
        cookie_directory=None,
        verify=True,
        client_id=None,
        with_family=True,
        auth_endpoint="https://idmsa.apple.com/appleauth/auth",
        # For China, use "https://www.icloud.com.cn"
        home_endpoint="https://www.icloud.com",
        # For China, use "https://setup.icloud.com.cn/setup/ws/1"
        setup_endpoint="https://setup.icloud.com/setup/ws/1",
        photos_require_finished_index=True,
    ):
        if password is None:
            password = get_password_from_keyring(apple_id)

        self.user = {"accountName": apple_id, "password": password}
        self.data = {}
        self.params = {}
        self.client_id = client_id or (f"auth-{str(uuid1()).lower()}")
        self.with_family = with_family
        self.auth_endpoint = auth_endpoint
        self.home_endpoint = home_endpoint
        self.setup_endpoint = setup_endpoint
        # False opens Photos while Apple is still indexing a library; see
        # PhotoLibrary for what that means for its listings.
        self.photos_require_finished_index = photos_require_finished_index

        self.password_filter = ICloudPyPasswordFilter(password)
        LOGGER.addFilter(self.password_filter)

        if cookie_directory:
            self._cookie_directory = path.expanduser(path.normpath(cookie_directory))
            if not path.exists(self._cookie_directory):
                mkdir(self._cookie_directory, 0o700)
        else:
            topdir = path.join(gettempdir(), "icloudpy")
            self._cookie_directory = path.join(topdir, getpass.getuser())
            if not path.exists(topdir):
                mkdir(topdir, 0o777)
            if not path.exists(self._cookie_directory):
                mkdir(self._cookie_directory, 0o700)

        LOGGER.debug("Using session file %s", self.session_path)

        self.session_data = {}
        try:
            with open(self.session_path, encoding="utf-8") as session_f:
                self.session_data = json.load(session_f)
        except:  # noqa: E722
            LOGGER.info("Session file does not exist")
        if self.session_data.get("client_id"):
            self.client_id = self.session_data.get("client_id")
            self.params["clientId"] = self.client_id
        else:
            self.session_data.update({"client_id": self.client_id})
            self.params["clientId"] = self.client_id

        self.session = ICloudPySession(self)
        self.session.verify = verify
        # Match the working clients: use the browser fingerprint from the very
        # first sign-in request onward, not just on the PCS calls. A session
        # created under ``python-requests`` can be refused when it later asks
        # the setup service for web access (HTTP 422).
        self.session.headers.update(
            {
                "Origin": self.home_endpoint,
                "Referer": f"{self.home_endpoint}/",
                "User-Agent": pcs.USER_AGENT,
            },
        )

        cookiejar_path = self.cookiejar_path
        self.session.cookies = cookielib.LWPCookieJar(filename=cookiejar_path)
        if path.exists(cookiejar_path):
            try:
                self.session.cookies.load(ignore_discard=True, ignore_expires=True)
                LOGGER.debug("Read cookies from %s", cookiejar_path)
            except:  # noqa: E722
                # Most likely a pickled cookiejar from earlier versions.
                # The cookiejar will get replaced with a valid one after
                # successful authentication.
                LOGGER.warning("Failed to read cookiejar %s", cookiejar_path)

        self.authenticate()

        self._drive = None
        self._photos = None
        self._shared_albums = None

    def authenticate(self, force_refresh=False, service=None):
        """
        Handles authentication, and persists cookies so that
        subsequent logins will not cause additional e-mails from Apple.
        """

        login_successful = False
        if self.session_data.get("session_token") and not force_refresh:
            LOGGER.debug("Checking session token validity")
            try:
                self.data = self._validate_token()
                login_successful = True
            except ICloudPyAPIResponseException:
                LOGGER.debug("Invalid authentication token, will log in from scratch.")

        if not login_successful and service is not None:
            app = self.data["apps"][service]
            if "canLaunchWithOneFactor" in app and app["canLaunchWithOneFactor"] is True:
                LOGGER.debug(
                    "Authenticating as %s for %s",
                    self.user["accountName"],
                    service,
                )

                try:
                    self._authenticate_with_credentials_service(service)
                    login_successful = True
                except Exception as error:
                    LOGGER.debug(
                        "Could not log into service. Attempting brand new login. %s",
                        str(error),
                    )

        if not login_successful:
            LOGGER.debug("Authenticating as %s", self.user["accountName"])

            class SrpPassword:
                def __init__(self, password: str):
                    self.password = password

                def set_encrypt_info(
                    self,
                    salt: bytes,
                    iterations: int,
                    key_length: int,
                ):
                    self.salt = salt
                    self.iterations = iterations
                    self.key_length = key_length

                def encode(self):
                    password_hash = hashlib.sha256(
                        self.password.encode("utf-8"),
                    ).digest()
                    return hashlib.pbkdf2_hmac(
                        "sha256",
                        password_hash,
                        salt,
                        iterations,
                        key_length,
                    )

            srp_password = SrpPassword(self.user["password"])
            srp.rfc5054_enable()
            srp.no_username_in_x()
            # A second init needs a fresh SRP challenge and the updated session headers.
            for attempt in range(2):
                headers = self._get_auth_headers()

                if self.session_data.get("scnt"):
                    headers["scnt"] = self.session_data.get("scnt")

                if self.session_data.get("session_id"):
                    headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

                usr = srp.User(
                    self.user["accountName"],
                    srp_password,
                    hash_alg=srp.SHA256,
                    ng_type=srp.NG_2048,
                )

                uname, a_bytes = usr.start_authentication()

                data = {
                    "a": base64.b64encode(a_bytes).decode(),
                    "accountName": uname,
                    "protocols": ["s2k", "s2k_fo"],
                }

                try:
                    response = self.session.post(
                        f"{self.auth_endpoint}/signin/init",
                        data=json.dumps(data),
                        headers=headers,
                    )
                    if attempt == 0 and _retry_srp_init(response):
                        LOGGER.debug(
                            "Retrying SRP initialization after HTTP %s error -900007",
                            response.status_code,
                        )
                        continue
                    response.raise_for_status()
                    break
                except ICloudPyAPIResponseException as error:
                    msg = "Failed to initiate srp authentication."
                    raise ICloudPyFailedLoginException(msg, error) from error

            body = response.json()

            salt = base64.b64decode(body["salt"])
            b = base64.b64decode(body["b"])
            c = body["c"]
            iterations = body["iteration"]
            key_length = 32
            srp_password.set_encrypt_info(salt, iterations, key_length)

            m1 = usr.process_challenge(salt, b)
            m2 = usr.H_AMK

            data = {
                "accountName": uname,
                "c": c,
                "m1": base64.b64encode(m1).decode(),
                "m2": base64.b64encode(m2).decode(),
                "rememberMe": True,
                "trustTokens": [],
            }

            if self.session_data.get("trust_token"):
                data["trustTokens"] = [self.session_data.get("trust_token")]

            try:
                self.session.post(
                    f"{self.auth_endpoint}/signin/complete",
                    params={"isRememberMeEnabled": "true"},
                    data=json.dumps(data),
                    headers=headers,
                )
            except ICloudPyAPIResponseException as error:
                msg = "Invalid email/password combination."
                raise ICloudPyFailedLoginException(msg, error) from error

            self._authenticate_with_token()

        self._webservices = self.data["webservices"]

        LOGGER.debug("Authentication completed successfully")

    def _authenticate_with_token(self):
        """Authenticate using session token."""
        data = {
            "accountCountryCode": self.session_data.get("account_country"),
            "dsWebAuthToken": self.session_data.get("session_token"),
            "extended_login": True,
            "trustToken": self.session_data.get("trust_token", ""),
        }

        try:
            req = self.session.post(
                f"{self.setup_endpoint}/accountLogin",
                data=json.dumps(data),
            )
            self.data = req.json()
        except ICloudPyAPIResponseException as error:
            msg = "Invalid authentication token."
            raise ICloudPyFailedLoginException(msg, error) from error

    def _authenticate_with_credentials_service(self, service):
        """Authenticate to a specific service using credentials."""
        data = {
            "appName": service,
            "apple_id": self.user["accountName"],
            "password": self.user["password"],
        }

        try:
            self.session.post(
                f"{self.setup_endpoint}/accountLogin",
                data=json.dumps(data),
            )

            self.data = self._validate_token()
        except ICloudPyAPIResponseException as error:
            msg = "Invalid email/password combination."
            raise ICloudPyFailedLoginException(msg, error) from error

    def _validate_token(self):
        """Checks if the current access token is still valid."""
        LOGGER.debug("Checking session token validity")
        try:
            req = self.session.post(f"{self.setup_endpoint}/validate", data="null")
            LOGGER.debug("Session token is still valid")
            return req.json()
        except ICloudPyAPIResponseException as err:
            LOGGER.debug("Invalid authentication token")
            raise err

    def _get_auth_headers(self, overrides=None):
        headers = {
            "Accept": "application/json, text/javascript",
            "Content-Type": "application/json",
            "X-Apple-OAuth-Client-Id": "d39ba9916b7251055b22c7f910e2ea796ee65e98b2ddecea8f5dde8d9d1a815d",
            "X-Apple-OAuth-Client-Type": "firstPartyAuth",
            "X-Apple-OAuth-Redirect-URI": "https://www.icloud.com",
            "X-Apple-OAuth-Require-Grant-Code": "true",
            "X-Apple-OAuth-Response-Mode": "web_message",
            "X-Apple-OAuth-Response-Type": "code",
            "X-Apple-OAuth-State": self.client_id,
            "X-Apple-Frame-Id": self.client_id,
            "X-Apple-Widget-Key": "d39ba9916b7251055b22c7f910e2ea796ee65e98b2ddecea8f5dde8d9d1a815d",
        }
        if overrides:
            headers.update(overrides)
        return headers

    @property
    def cookiejar_path(self):
        """Get path for cookiejar file."""
        return path.join(
            self._cookie_directory,
            "".join([c for c in self.user.get("accountName") if match(r"\w", c)]),
        )

    @property
    def session_path(self):
        """Get path for session data file."""
        return path.join(
            self._cookie_directory,
            "".join([c for c in self.user.get("accountName") if match(r"\w", c)]) + ".session",
        )

    @property
    def requires_2sa(self):
        """Returns True if two-step authentication is required."""
        return self.data.get("dsInfo", {}).get("hsaVersion", 0) >= 1 and (
            self.data.get("hsaChallengeRequired", False) or not self.is_trusted_session
        )

    @property
    def requires_2fa(self):
        """Returns True if two-factor authentication is required."""
        return self.data["dsInfo"].get("hsaVersion", 0) == 2 and (
            self.data.get("hsaChallengeRequired", False) or not self.is_trusted_session
        )

    @property
    def is_trusted_session(self):
        """Returns True if the session is trusted."""
        return self.data.get("hsaTrustedBrowser", False)

    @property
    def trusted_devices(self):
        """Returns devices trusted for two-step authentication."""
        request = self.session.get(
            f"{self.setup_endpoint}/listDevices",
            params=self.params,
        )
        return request.json().get("devices")

    def send_verification_code(self, device):
        """Requests that a verification code is sent to the given device."""
        data = json.dumps(device)
        request = self.session.post(
            f"{self.setup_endpoint}/sendVerificationCode",
            params=self.params,
            data=data,
        )
        return request.json().get("success", False)

    def validate_verification_code(self, device, code):
        """Verifies a verification code received on a trusted device."""
        device.update({"verificationCode": code, "trustBrowser": True})
        data = json.dumps(device)

        try:
            self.session.post(
                f"{self.setup_endpoint}/validateVerificationCode",
                params=self.params,
                data=data,
            )
        except ICloudPyAPIResponseException as error:
            if error.code == -21669:
                # Wrong verification code
                return False
            raise

        self.trust_session()

        return not self.requires_2sa

    def trigger_2fa_push_notification(self):
        """Asks Apple to push a 2FA verification code to trusted devices.

        Apple's auth flow (changed around iOS 26 / early 2026) requires a PUT
        to ``/verify/trusteddevice/securitycode`` (no body) to initiate code
        delivery to trusted devices. Without this step, the user is prompted
        for a code but no code is ever pushed to any device — auth stalls.

        Callers should invoke this method before prompting the user for the
        2FA code (i.e., right after ``requires_2fa`` returns True). Failure
        is non-fatal — a code may still arrive via SMS or another path.

        See: https://github.com/mandarons/icloud-docker/issues/426
        Ported from icloud_photos_downloader PR #1335.

        :returns: True if the push request succeeded, False otherwise.
        """
        headers = self._get_auth_headers({"Accept": "application/json"})

        if self.session_data.get("scnt"):
            headers["scnt"] = self.session_data.get("scnt")

        if self.session_data.get("session_id"):
            headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

        try:
            response = self.session.put(
                f"{self.auth_endpoint}/verify/trusteddevice/securitycode",
                headers=headers,
            )
            if not (200 <= response.status_code < 300):
                LOGGER.debug(
                    "2FA push notification trigger returned status %s",
                    response.status_code,
                )
                return False
            LOGGER.debug("2FA push notification triggered.")
            return True
        except Exception as error:  # network, SSL, or Apple API errors are all non-fatal here
            LOGGER.debug("Failed to trigger 2FA push notification: %s", error)
            return False

    def validate_2fa_code(self, code):
        """Verifies a verification code received via Apple's 2FA system (HSA2)."""
        data = {"securityCode": {"code": code}}

        headers = self._get_auth_headers({"Accept": "application/json"})

        if self.session_data.get("scnt"):
            headers["scnt"] = self.session_data.get("scnt")

        if self.session_data.get("session_id"):
            headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

        try:
            self.session.post(
                f"{self.auth_endpoint}/verify/trusteddevice/securitycode",
                data=json.dumps(data),
                headers=headers,
            )
        except ICloudPyAPIResponseException as error:
            if error.code == -21669:
                # Wrong verification code
                LOGGER.error("Code verification failed.")
                return False
            raise

        LOGGER.debug("Code verification successful.")

        self.trust_session()
        return not self.requires_2sa

    @property
    def security_key_challenge(self):
        """Apple's pending WebAuthn challenge, or None if it is not asking for one.

        Returned when the account has security keys enrolled, in which case
        Apple issues this instead of delivering a 6-digit code. The dict
        carries ``challenge``, ``keyHandles`` and ``rpId``.
        """
        headers = self._get_auth_headers({"Accept": "application/json"})
        if self.session_data.get("scnt"):
            headers["scnt"] = self.session_data.get("scnt")
        if self.session_data.get("session_id"):
            headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

        try:
            response = self.session.get(self.auth_endpoint, headers=headers)
            challenge = response.json().get("fsaChallenge")
        except (ICloudPyAPIResponseException, ValueError) as error:
            LOGGER.debug("Could not read security key challenge: %s", error)
            return None

        if not (challenge and challenge.get("challenge") and challenge.get("keyHandles")):
            return None
        return challenge

    @property
    def fido2_devices(self):
        """Attached FIDO2 devices.

        Empty when the optional ``fido2`` package is not installed.
        """
        try:
            from fido2.hid import CtapHidDevice
        except ImportError:
            LOGGER.debug("fido2 is not installed; no local devices available.")
            return []
        return list(CtapHidDevice.list_devices())

    def confirm_security_key(self, assertion=None, device=None):
        """Complete two-factor authentication with a security key.

        Signs the pending challenge with an attached FIDO2 device and
        submits the result. Pass ``assertion`` to submit one that has
        already been built -- by ``sign_security_key_challenge`` or by any
        other means -- in which case no device is used.

        Returns True when the session no longer requires a second factor.
        """
        if assertion is None:
            challenge = self.security_key_challenge
            if not challenge:
                msg = "Apple is not requesting a security key."
                raise ICloudPyFailedLoginException(msg)
            if device is None:
                devices = self.fido2_devices
                if not devices:
                    msg = "No FIDO2 device found."
                    raise ICloudPyFailedLoginException(msg)
                device = devices[0]
            assertion = self.sign_security_key_challenge(challenge, device)

        headers = self._get_auth_headers({"Accept": "application/json"})
        if self.session_data.get("scnt"):
            headers["scnt"] = self.session_data.get("scnt")
        if self.session_data.get("session_id"):
            headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

        try:
            response = self.session.post(
                f"{self.auth_endpoint}/verify/security/key",
                data=json.dumps(assertion),
                headers=headers,
            )
            status = response.status_code
        except ICloudPyAPIResponseException as error:
            status = error.code

        if status not in SECURITY_KEY_ACCEPTED_STATUSES:
            LOGGER.error("Security key verification failed (%s).", status)
            return False

        LOGGER.debug("Security key verification successful.")
        self.trust_session()
        return not self.requires_2sa

    def sign_security_key_challenge(self, challenge, device):
        """Sign ``challenge`` with ``device`` and return the assertion payload.

        Requires the ``fido2`` package and a physical touch on the key. The
        result is accepted by ``confirm_security_key``.
        """
        from fido2.client import DefaultClientDataCollector, Fido2Client
        from fido2.webauthn import (
            PublicKeyCredentialDescriptor,
            PublicKeyCredentialRequestOptions,
            PublicKeyCredentialType,
            UserVerificationRequirement,
        )

        rp_id = challenge.get("rpId") or "apple.com"
        client = Fido2Client(
            device,
            client_data_collector=DefaultClientDataCollector(SECURITY_KEY_ORIGIN),
        )
        options = PublicKeyCredentialRequestOptions(
            challenge=_b64_decode(challenge["challenge"]),
            rp_id=rp_id,
            allow_credentials=[
                PublicKeyCredentialDescriptor(
                    id=_b64_decode(handle),
                    type=PublicKeyCredentialType("public-key"),
                )
                for handle in challenge["keyHandles"]
            ],
            user_verification=UserVerificationRequirement("discouraged"),
        )
        result = client.get_assertion(options).get_response(0)
        return build_security_key_assertion(result, rp_id, challenge.get("requestId"))

    def trust_session(self):
        """Request session trust to avoid user log in going forward."""
        headers = self._get_auth_headers()

        if self.session_data.get("scnt"):
            headers["scnt"] = self.session_data.get("scnt")

        if self.session_data.get("session_id"):
            headers["X-Apple-ID-Session-Id"] = self.session_data.get("session_id")

        try:
            self.session.get(
                f"{self.auth_endpoint}/2sv/trust",
                headers=headers,
            )
            self._authenticate_with_token()
            return True
        except ICloudPyAPIResponseException:
            LOGGER.error("Session trust failed.")
            return False

    def _get_webservice_url(self, ws_key):
        """Get webservice URL, raise an exception if not exists."""
        if self._webservices.get(ws_key) is None:
            raise ICloudPyServiceNotActivatedException(
                "Webservice not available",
                ws_key,
            )
        return self._webservices[ws_key]["url"]

    @property
    def devices(self):
        """Returns all devices."""
        service_root = self._get_webservice_url("findme")
        return FindMyiPhoneServiceManager(
            service_root,
            self.session,
            self.params,
            self.with_family,
        )

    @property
    def iphone(self):
        """Returns the iPhone."""
        return self.devices[0]

    @property
    def account(self):
        """Gets the 'Account' service."""
        service_root = self._get_webservice_url("account")
        return AccountService(service_root, self.session, self.params)

    @property
    def photos(self):
        """Gets the 'Photo' service."""
        if not self._photos:
            service_root = self._get_webservice_url("ckdatabasews")
            self._photos = PhotosService(
                service_root,
                self.session,
                self.params,
                require_finished_index=self.photos_require_finished_index,
            )
        return self._photos

    @property
    def shared_albums(self):
        """Gets the 'Shared Albums' service."""
        if not self._shared_albums:
            service_root = self._get_webservice_url("sharedstreams")
            self._shared_albums = SharedStreamsService(
                service_root,
                self.session,
                {**self.params, "dsid": self.data["dsInfo"]["dsid"]},
            )
        return self._shared_albums

    @property
    def calendar(self):
        """Gets the 'Calendar' service."""
        service_root = self._get_webservice_url("calendar")
        return CalendarService(service_root, self.session, self.params)

    @property
    def contacts(self):
        """Gets the 'Contacts' service."""
        service_root = self._get_webservice_url("contacts")
        return ContactsService(service_root, self.session, self.params)

    @property
    def reminders(self):
        """Gets the 'Reminders' service."""
        service_root = self._get_webservice_url("reminders")
        return RemindersService(service_root, self.session, self.params)

    @property
    def drive(self):
        """Gets the 'Drive' service."""
        if not self._drive:
            self._drive = DriveService(
                service_root=self._get_webservice_url("drivews"),
                document_root=self._get_webservice_url("docws"),
                session=self.session,
                params=self.params,
            )
        return self._drive

    def pcs_required_for(self, service):
        """Whether ``service`` needs a per-service encryption cookie.

        Reads ``webservices.<key>.pcsRequired`` from account data already in
        hand, so it costs no request. True means "this service wants a PCS
        cookie"; it does **not** by itself prove Advanced Data Protection is
        enabled -- a partial web session sets it too.

        Args:
            service: ``"photos"``, ``"drive"``, or a :class:`icloudpy.pcs.PCSTarget`.

        Returns:
            bool: Whether Apple advertises a PCS cookie for the service.
        """
        return pcs.pcs_required(self, service)

    def ensure_pcs(self, service, **kwargs):
        """Acquire the per-service encryption cookies an ADP account needs.

        Blocks while the user approves on a trusted device unless the cookies
        are already held, so it is never called from a property getter: the
        caller decides when to wait and what to tell the user meanwhile.

        Args:
            service: ``"photos"``, ``"drive"``, or a :class:`icloudpy.pcs.PCSTarget`.
            **kwargs: Forwarded to :func:`icloudpy.pcs.ensure_pcs`
                (``on_waiting``, ``interrupt``, ``timeout``,
                ``max_attempts``, ``interval``, ``http_timeout``).

        Returns:
            icloudpy.pcs.PCSResult: Status of the attempt.

        Raises:
            icloudpy.exceptions.ICloudPyPCSRequiredException: A subclass
                naming the specific cause.
        """
        return pcs.ensure_pcs(self, service, **kwargs)

    @property
    def terms_update_needed(self) -> bool:
        """Whether Apple requires updated iCloud terms before the account works.

        Pending terms are invisible in a ``423`` and surface later as a
        ``requestPCS`` failure, so this is worth reporting at sign-in.
        """
        data = self.data if isinstance(self.data, dict) else {}
        return bool(data.get("termsUpdateNeeded"))

    @property
    def repair_needed(self) -> bool:
        """Whether Apple wants the account repaired at icloud.com first."""
        data = self.data if isinstance(self.data, dict) else {}
        return bool(data.get("isRepairNeeded"))

    def __unicode__(self):
        return f"iCloud API: {self.user.get('accountName')}"

    def __str__(self):
        return self.__unicode__()

    def __repr__(self):
        return f"<{str(self)}>"
