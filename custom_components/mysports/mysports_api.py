"""
MySports API Wrapper for Home Assistant Integration
"""

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any
import requests
import base64
import time
import logging

_LOGGER = logging.getLogger(__name__)


class MySportsAuthError(Exception):
    """Raised when authentication fails permanently (invalid credentials)."""

    pass


class MySportsConnectionError(Exception):
    """Raised when network/connection problems occur."""

    pass


class MySportsAPI:
    """API Wrapper for MySports Platform"""

    def __init__(self, username: str, password: str):
        """
        Initialize MySports API

        Args:
            username: MySports username/email
            password: MySports password
        """
        self.username = username
        self.password = password
        self.base_url = "https://www.mysports.com"
        self.session = requests.Session()

        # Setup Basic Auth
        auth_string = f"{username}:{password}"
        auth_bytes = auth_string.encode("ascii")
        base64_auth = base64.b64encode(auth_bytes).decode("ascii")

        # Browser headers required for API access
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
                "Accept": "*/*",
                "Accept-Language": "de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7",
                "Authorization": f"Basic {base64_auth}",
                "Content-Type": "application/json",
                "sec-ch-ua": '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
                "sec-ch-ua-mobile": "?0",
                "sec-ch-ua-platform": '"Windows"',
                "sec-fetch-dest": "empty",
                "sec-fetch-mode": "cors",
                "sec-fetch-site": "same-origin",
                "x-nox-client-type": "WEB",
                "x-nox-web-context": "utm_source=google&utm_medium=organic",
            }
        )

        # Session state
        self.is_authenticated = False
        self.session_expires_at = None
        self._request_retries = 3
        self._retry_delay = 1
        self._last_error = None

    def _make_request(
        self, method: str, url: str, **kwargs
    ) -> Optional[requests.Response]:
        """
        Make HTTP request with retry logic

        Args:
            method: HTTP method (GET, POST)
            url: Request URL
            **kwargs: Additional requests arguments

        Returns:
            Response object or None if all retries fail
        """
        for attempt in range(self._request_retries):
            try:
                response = self.session.request(method, url, timeout=30, **kwargs)

                # Don't retry on client errors (except 401)
                if 400 <= response.status_code < 500 and response.status_code != 401:
                    return response

                # Retry on server errors or 401
                if response.status_code >= 500 or response.status_code == 401:
                    if attempt < self._request_retries - 1:
                        time.sleep(self._retry_delay * (attempt + 1))
                        continue

                return response

            except requests.RequestException as e:
                self._last_error = str(e)
                if attempt < self._request_retries - 1:
                    time.sleep(self._retry_delay * (attempt + 1))
                    continue
                _LOGGER.error(
                    "Request failed after %d attempts: %s", self._request_retries, e
                )
                return None

        return None

    def login(self) -> None:
        """
        Perform login with Basic Auth.
        Raises:
            MySportsAuthError: when credentials are invalid (HTTP 401 or 403)
            MySportsConnectionError: when network issues occur
        """
        # Check existing session
        if self.is_authenticated and self.session_expires_at:
            if datetime.now() < self.session_expires_at:
                if self._check_session_valid():
                    return

        login_url = f"{self.base_url}/login"
        payload = {"username": self.username, "password": self.password}

        try:
            response = self._make_request("POST", login_url, json=payload)
        except requests.RequestException as e:
            raise MySportsConnectionError(f"Login request failed: {e}") from e

        if response is None:
            raise MySportsConnectionError("No response received during login")

        if response.status_code in (401, 403):
            raise MySportsAuthError("Invalid credentials")
        if response.status_code != 200:
            raise MySportsConnectionError(
                f"Login failed with status {response.status_code}"
            )

        self.is_authenticated = True
        self.session_expires_at = datetime.now() + timedelta(days=7)
        self._last_error = None

    def _check_session_valid(self) -> bool:
        """Check if current session is still valid"""
        if not self.is_authenticated:
            return False

        try:
            response = self._make_request("GET", f"{self.base_url}/v1/me/info")
        except requests.RequestException:
            return False

        if not response:
            return False

        if response.status_code == 401:
            self.is_authenticated = False
            return False

        return response.status_code == 200

    def _ensure_authenticated(self) -> None:
        """
        Ensure we have a valid session.
        Raises:
            MySportsAuthError: when credentials are invalid
            MySportsConnectionError: when network issues occur
        """
        if self.is_authenticated and self.session_expires_at:
            if datetime.now() < self.session_expires_at and self._check_session_valid():
                return

        # login() will raise appropriate exceptions
        self.login()

    def get_user_info(self) -> Optional[Dict[str, Any]]:
        """
        Get user information

        Returns:
            Dict with user info or None on error

        Raises:
            MySportsAuthError: When authentication fails permanently
            MySportsConnectionError: When network issues occur
        """
        self._ensure_authenticated()

        try:
            response = self._make_request("GET", f"{self.base_url}/v1/me/info")
        except requests.RequestException as e:
            raise MySportsConnectionError(
                f"Network error getting user info: {e}"
            ) from e

        if not response:
            raise MySportsConnectionError("No response when getting user info")

        if response.status_code == 401:
            # Session expired, try re-authentication once
            self.is_authenticated = False
            self._ensure_authenticated()
            response = self._make_request("GET", f"{self.base_url}/v1/me/info")
            if not response:
                raise MySportsConnectionError("No response after re-authentication")
            if response.status_code == 401:
                raise MySportsAuthError("Invalid credentials after re-authentication")

        if response.status_code != 200:
            raise MySportsConnectionError(
                f"Failed to get user info: HTTP {response.status_code}"
            )

        return response.json() if response else None

    def get_studios(self) -> List[Dict[str, Any]]:
        """
        Get connected studios with logo URL

        Returns:
            List of studios with id, name, primary status, logo_url, etc.
        """
        user_info = self.get_user_info()
        if not user_info or "studioConnects" not in user_info:
            return []

        studios = []
        for studio in user_info["studioConnects"]:
            studio_info = {
                "id": studio.get("studioId"),
                "name": studio.get("studioName"),
                "primary": studio.get("primary", False),
                "tenant": studio.get("tenant"),
                "tracking_enabled": studio.get("trackingEnabled", False),
                "logo_url": None,
            }

            if studio.get("studioLogo") and "url" in studio["studioLogo"]:
                studio_info["logo_url"] = studio["studioLogo"]["url"]

            studios.append(studio_info)

        return studios

    def get_utilization(self, studio_id: int) -> Optional[int]:
        """
        Get active check-in count for a studio.
        Automatically re-authenticates if session expired.

        Args:
            studio_id: Studio ID

        Returns:
            Number of active people or None on error

        Raises:
            MySportsAuthError: When authentication fails permanently (wrong credentials)
            MySportsConnectionError: When network issues occur
        """
        try:
            self._ensure_authenticated()
        except (MySportsAuthError, MySportsConnectionError):
            # Let them bubble up to the caller
            raise

        endpoint = (
            f"{self.base_url}/nox/v1/studios/{studio_id}/utilization/v2/active-checkin"
        )
        try:
            response = self._make_request("GET", endpoint)
        except requests.RequestException as e:
            raise MySportsConnectionError(
                f"Network error during utilization request: {e}"
            ) from e

        if response is None:
            # No response – treat as connection error
            raise MySportsConnectionError("No response when fetching utilization")

        if response.status_code == 401:
            # Session expired, try re-authentication once
            try:
                self.login()
            except MySportsAuthError:
                raise MySportsAuthError("Re-authentication failed, credentials invalid")
            except MySportsConnectionError as e:
                raise MySportsConnectionError(
                    f"Network error during re-authentication: {e}"
                ) from e

            try:
                response = self._make_request("GET", endpoint)
            except requests.RequestException as e:
                raise MySportsConnectionError(f"Network error during retry: {e}") from e

            if response is None:
                raise MySportsConnectionError("No response when retrying utilization")
            if response.status_code == 401:
                raise MySportsAuthError("Invalid credentials after re-authentication")

        if response.status_code != 200:
            # Non-200 response – treat as connection error (unless it's auth, already handled)
            raise MySportsConnectionError(
                f"Utilization query failed: HTTP {response.status_code}"
            )

        try:
            data = response.json()
            if "value" in data:
                return data["value"]
            elif "activeCheckins" in data:
                return len(data["activeCheckins"])
            elif "count" in data:
                return data["count"]
            else:
                _LOGGER.warning("Unknown utilization response format: %s", data.keys())
                return None
        except (KeyError, ValueError) as e:
            _LOGGER.error("Failed to parse utilization data: %s", e)
            return None

    def get_primary_studio_utilization(self) -> Optional[int]:
        """
        Get utilization for primary studio

        Returns:
            Number of active people or None
        """
        studios = self.get_studios()
        if not studios:
            _LOGGER.warning("No studios found")
            return None

        primary = next((s for s in studios if s.get("primary")), studios[0])
        _LOGGER.debug("Using studio: %s (ID: %s)", primary["name"], primary["id"])
        return self.get_utilization(primary["id"])

    def get_all_studios_utilization(self) -> Dict[str, Any]:
        """
        Get utilization for all studios

        Returns:
            Dictionary with studio utilization data
        """
        studios = self.get_studios()
        results = {"timestamp": datetime.now().isoformat(), "studios": []}

        for studio in studios:
            utilization = self.get_utilization(studio["id"])
            results["studios"].append(
                {
                    "id": studio["id"],
                    "name": studio["name"],
                    "primary": studio["primary"],
                    "logo_url": studio.get("logo_url"),
                    "active_checkins": utilization if utilization is not None else -1,
                    "available": utilization is not None,
                }
            )

        return results

    def get_courses(
        self, start_date: datetime, end_date: datetime, organization_unit_ids: List[int]
    ) -> List[Dict[str, Any]]:
        """
        Fetch courses for given time range and organization units.

        Args:
            start_date: Start date (inclusive)
            end_date: End date (inclusive)
            organization_unit_ids: List of studio/organization unit IDs

        Returns:
            List of course objects as returned by the API

        Raises:
            MySportsAuthError: When authentication fails permanently
            MySportsConnectionError: When network issues occur
        """
        self._ensure_authenticated()

        start_str = start_date.strftime("%Y-%m-%d")
        end_str = end_date.strftime("%Y-%m-%d")

        url = f"{self.base_url}/nox/v2/bookableitems/courses/with-canceled"
        params = {
            "startDate": start_str,
            "endDate": end_str,
            "employeeIds": "",
            "organizationUnitIds": ",".join(str(uid) for uid in organization_unit_ids),
        }

        try:
            response = self._make_request("GET", url, params=params)
        except requests.RequestException as e:
            raise MySportsConnectionError(
                f"Network error while fetching courses: {e}"
            ) from e

        if response is None:
            raise MySportsConnectionError("No response when fetching courses")

        if response.status_code == 401:
            # Session expired, try re-authentication once
            try:
                self.login()
            except MySportsAuthError:
                raise MySportsAuthError("Re-authentication failed for courses")
            except MySportsConnectionError as e:
                raise MySportsConnectionError(
                    f"Network error during re-authentication for courses: {e}"
                ) from e

            try:
                response = self._make_request("GET", url, params=params)
            except requests.RequestException as e:
                raise MySportsConnectionError(
                    f"Network error while retrying courses: {e}"
                ) from e

            if response is None:
                raise MySportsConnectionError("No response when retrying courses")
            if response.status_code == 401:
                raise MySportsAuthError("Invalid credentials for courses")

        if response.status_code != 200:
            raise MySportsConnectionError(
                f"Failed to fetch courses: HTTP {response.status_code}"
            )

        try:
            data = response.json()
            if isinstance(data, list):
                return data
            else:
                _LOGGER.warning("Unexpected courses response format: %s", type(data))
                return []
        except ValueError as e:
            _LOGGER.error("Failed to parse courses JSON: %s", e)
            return []

    def logout(self) -> None:
        """Clear session and reset authentication"""
        self.session = requests.Session()
        self.is_authenticated = False
        self.session_expires_at = None
        self._last_error = None
