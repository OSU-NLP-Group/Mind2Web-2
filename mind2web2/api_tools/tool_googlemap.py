"""Google Maps for eval scripts: geocoding, and the distance and the travel time between two addresses.

The environment variable ``GOOGLE_MAPS_API_KEY`` holds the key of a Google
Cloud project in which the Routes API and the Geocoding API are enabled.
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional, Tuple, Union

import httpx2

from ..harness import HarnessError

log = logging.getLogger(__name__)

GEOCODING_URL = "https://maps.googleapis.com/maps/api/geocode/json"
ROUTES_URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
RETRY_DELAYS = (1, 2, 4, 8, 16)
"""Seconds to wait before each further attempt when Google does not answer, or asks to try again."""

_TRAVEL_MODES = {"driving": "DRIVE", "walking": "WALK", "transit": "TRANSIT"}


NO_KEY = "GOOGLE_MAPS_API_KEY is not set, and the eval script of this task needs Google Maps"


def key() -> str:
    """The key of the Google Maps Platform in the environment, or "" if there is none."""
    return os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()


class GoogleMapsTool:
    """What Google Maps knows about addresses.

    For an address that it does not know, and for two addresses without a route
    between them, the methods return a message instead of a number or name, which
    a script counts against the answer.  When Google Maps cannot be asked, for
    example because the key is invalid, an API is not enabled, or the quota is
    used up, they raise :class:`~mind2web2.harness.HarnessError`, and the answer
    is not scored, also if the script catches the error.
    """

    def __init__(self) -> None:
        self._key = key()
        if not self._key:
            raise HarnessError(NO_KEY)

    async def get_city_name(self, address: str, level: str = "locality") -> str:
        """The name of the city of an address, or with the level ``"sublocality"`` of the part of the city."""
        if level not in ("locality", "sublocality"):
            raise ValueError(f"The level must be 'locality' or 'sublocality', not {level!r}")
        for result in (await self.get_address_information(address))[:1]:
            for component in result["address_components"]:
                if level in component["types"]:
                    return component["long_name"]
        return "City/Sub-city name not found"

    async def get_address_information(self, address: str) -> List[Dict[str, Any]]:
        """The results of geocoding an address, the best one first; none if Google Maps does not know it."""
        if not (address or "").strip():
            return []
        answer = await self._ask("GET", GEOCODING_URL, params={"address": address, "key": self._key})
        return answer["results"]

    async def calculate_distance(self, address1: str, address2: str, mode: str = "driving") -> Union[int, str]:
        """The meters from one address to the other when ``"driving"``, ``"walking"``, or using ``"transit"``."""
        route = await self._route(address1, address2, mode)
        return "Distance not found" if route is None else route.get("distanceMeters", 0)

    async def calculate_travel_time(self, address1: str, address2: str, mode: str = "driving") -> Union[int, str]:
        """The seconds from one address to the other when ``"driving"``, ``"walking"``, or using ``"transit"``.

        The time for driving is that without traffic.
        """
        route = await self._route(address1, address2, mode)
        return "Travel time not found" if route is None else round(float(route.get("duration", "0s").rstrip("s")))

    async def _route(self, origin: str, destination: str, mode: str) -> Optional[Dict[str, Any]]:
        """The best route's ``distanceMeters`` and ``duration`` (``"165s"``), or ``None`` if there is no route."""
        if mode not in _TRAVEL_MODES:
            raise ValueError(f"The mode must be one of {', '.join(_TRAVEL_MODES)}, not {mode!r}")
        if not (origin or "").strip() or not (destination or "").strip():
            return None
        answer = await self._ask(
            "POST", ROUTES_URL,
            headers={"X-Goog-Api-Key": self._key, "X-Goog-FieldMask": "routes.distanceMeters,routes.duration"},
            json={"origin": {"address": origin}, "destination": {"address": destination},
                  "travelMode": _TRAVEL_MODES[mode]})
        routes = answer.get("routes")
        log.debug(f"Google Maps: {mode} from {origin!r} to {destination!r}: {routes[0] if routes else 'no route'}")
        return routes[0] if routes else None

    @staticmethod
    async def _ask(method: str, url: str, **request: Any) -> Dict[str, Any]:
        """What Google Maps answers to a request."""
        problem = ""
        for delay in (0, *RETRY_DELAYS):
            await asyncio.sleep(delay)
            try:
                async with httpx2.AsyncClient(timeout=30) as client:
                    response = await client.request(method, url, **request)
                answer = dict(response.json())
            except (httpx2.HTTPError, TypeError, ValueError) as exc:  # no response, or not a JSON object
                problem, transient = f"{type(exc).__name__}: {exc}", True
            else:
                problem, transient = _problem(answer)
                if not problem:
                    return answer
            if not transient:
                break
        log.error(f"Google Maps cannot be asked, so the answer will not be scored: {problem}")
        raise HarnessError(f"Google Maps cannot be asked: {problem}")


def _problem(answer: Dict[str, Any]) -> Tuple[str, bool]:
    """Why Google Maps refused a request, empty if it did not, and whether the same request may succeed later."""
    if "error" in answer:  # of the Routes API
        error = answer["error"]
        return f"{error.get('status')}: {error.get('message')}", error.get("code") == 429 or error.get("code", 0) >= 500
    status = answer.get("status", "OK")  # of the Geocoding API
    if status in ("OK", "ZERO_RESULTS"):
        return "", False
    return f"{status}: {answer.get('error_message', 'no reason given')}", status in ("OVER_QUERY_LIMIT", "UNKNOWN_ERROR")
