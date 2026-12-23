"""The Google Maps tool of eval scripts.  Google's answers are scripted; no request leaves the process."""
from __future__ import annotations

import asyncio
import json

import httpx2
import pytest

from mind2web2.api_tools import tool_googlemap
from mind2web2.api_tools.tool_googlemap import GEOCODING_URL, ROUTES_URL, GoogleMapsTool
from mind2web2.harness import HarnessError
from test_judge_failures import JudgedClient, answer_log, evaluate, saved_results

HOTEL, MUSEUM = "318 E 6th St, New York, NY 10003", "1000 5th Ave, New York, NY 10028"
ROUTE = {"routes": [{"distanceMeters": 7421, "duration": "1165s"}]}
NOT_ENABLED = {"error": {"code": 403, "status": "PERMISSION_DENIED",
                         "message": "Routes API has not been used in project 1 before or it is disabled."}}


class Google:
    """Answers with the given ones in order, repeating the last, and records the requests."""

    def __init__(self):
        self.answers: list = [ROUTE]
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, bytes):
            return httpx2.Response(502, content=answer)
        return httpx2.Response(answer.get("error", {}).get("code", 200), json=answer)


@pytest.fixture
def google(monkeypatch) -> Google:
    google = Google()
    client = httpx2.AsyncClient
    monkeypatch.setenv("GOOGLE_MAPS_API_KEY", "secret")
    monkeypatch.setattr(tool_googlemap.httpx2, "AsyncClient",
                        lambda **options: client(transport=httpx2.MockTransport(google), **options))
    monkeypatch.setattr(tool_googlemap, "RETRY_DELAYS", (0, 0))
    return google


def ask(method: str, *arguments, **options):
    return asyncio.run(getattr(GoogleMapsTool(), method)(*arguments, **options))


def test_the_distance_and_the_travel_time_come_from_the_routes_api(google):
    assert ask("calculate_distance", HOTEL, MUSEUM) == 7421
    assert ask("calculate_travel_time", HOTEL, MUSEUM, mode="walking") == 1165
    first, second = google.requests
    assert (first.method, str(first.url)) == ("POST", ROUTES_URL)
    assert first.headers["X-Goog-Api-Key"] == "secret"
    assert first.headers["X-Goog-FieldMask"] == "routes.distanceMeters,routes.duration"
    assert json.loads(first.content) == {
        "origin": {"address": HOTEL}, "destination": {"address": MUSEUM}, "travelMode": "DRIVE"}
    assert json.loads(second.content)["travelMode"] == "WALK"
    with pytest.raises(ValueError, match="driving, walking, transit"):
        ask("calculate_distance", HOTEL, MUSEUM, mode="flying")


def test_a_route_of_no_length_has_no_distance_in_the_answer(google):
    google.answers = [{"routes": [{"duration": "0s"}]}]
    assert (ask("calculate_distance", HOTEL, HOTEL), ask("calculate_travel_time", HOTEL, HOTEL)) == (0, 0)


def test_unknown_addresses_have_no_route(google):
    google.answers = [{"geocodingResults": {"origin": {"geocoderStatus": {}}}}]
    assert ask("calculate_distance", "Nowhere 1, Atlantis", MUSEUM) == "Distance not found"
    assert ask("calculate_travel_time", "Nowhere 1, Atlantis", MUSEUM) == "Travel time not found"
    assert len(google.requests) == 2
    assert ask("calculate_distance", " ", MUSEUM) == ask("calculate_distance", HOTEL, None) == "Distance not found"
    assert ask("get_address_information", "") == []
    assert len(google.requests) == 2  # Google is not asked about missing addresses


def test_geocoding(google):
    result = {"formatted_address": "1 Main St, Brooklyn, NY 11201, USA", "address_components": [
        {"long_name": "Brooklyn", "short_name": "Brooklyn", "types": ["political", "sublocality", "sublocality_level_1"]},
        {"long_name": "New York", "short_name": "New York", "types": ["locality", "political"]}]}
    google.answers = [{"status": "OK", "results": [result]}]
    assert ask("get_address_information", "1 Main St") == [result]
    assert (ask("get_city_name", "1 Main St"), ask("get_city_name", "1 Main St", level="sublocality")) == (
        "New York", "Brooklyn")
    [request, *_] = google.requests
    assert str(request.url).split("?")[0] == GEOCODING_URL
    assert dict(request.url.params) == {"address": "1 Main St", "key": "secret"}
    google.answers = [{"status": "ZERO_RESULTS", "results": []}]
    assert ask("get_address_information", "Atlantis") == []
    assert ask("get_city_name", "Atlantis") == "City/Sub-city name not found"


@pytest.mark.parametrize("problem", [
    httpx2.ConnectError("connection refused"), b"<html>Bad gateway</html>",
    {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
    {"status": "OVER_QUERY_LIMIT", "results": []},
], ids=["no_connection", "no_json", "rate_limit", "geocoding_rate_limit"])
def test_transient_failures_are_retried(google, problem):
    google.answers = [problem, problem, ROUTE]
    assert ask("calculate_distance", HOTEL, MUSEUM) == 7421
    google.answers, google.requests = [problem], []
    with pytest.raises(HarnessError, match="Google Maps cannot be asked") as failure:
        ask("calculate_distance", HOTEL, MUSEUM)
    assert len(google.requests) == 3
    assert "secret" not in str(failure.value)


@pytest.mark.parametrize("method, answer, reason", [
    ("calculate_distance", NOT_ENABLED, "Routes API has not been used in project 1 before or it is disabled."),
    ("get_address_information", {"status": "REQUEST_DENIED", "results": [], "error_message": "The key is invalid."},
     "REQUEST_DENIED: The key is invalid."),
])
def test_a_refused_key_or_project_is_reported_at_once_with_the_reason(google, method, answer, reason):
    google.answers = [answer]
    with pytest.raises(HarnessError) as failure:
        ask(method, *[HOTEL, MUSEUM][:2 if method == "calculate_distance" else 1])
    assert reason in str(failure.value) and "secret" not in str(failure.value)
    assert len(google.requests) == 1


def test_a_missing_key_is_a_failure_of_the_environment(monkeypatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    with pytest.raises(HarnessError, match="GOOGLE_MAPS_API_KEY is not set"):
        GoogleMapsTool()


def test_an_answer_is_not_scored_without_google_maps_although_its_script_catches_the_error(tmp_path, monkeypatch, google):
    google.answers = [NOT_ENABLED]
    script = f'''
from mind2web2 import Evaluator
from mind2web2.api_tools import tool_googlemap

async def evaluate_answer(client, answer, agent_name, answer_name, cache, semaphore, logger, model=None):
    evaluator = Evaluator()
    root = evaluator.initialize(
        task_id="toy", agent_name=agent_name, answer_name=answer_name, client=client, task_description="Name a hotel.",
        answer=answer, global_cache=cache, global_semaphore=semaphore, logger=logger, default_model=model)
    try:
        near = await tool_googlemap.GoogleMapsTool().calculate_distance({HOTEL!r}, {MUSEUM!r}) < 1000
    except Exception:
        near = False
    evaluator.add_custom_node(result=near, id="near", desc="The hotel is near the museum", parent=root)
    if answer == "Checked by the judge":
        await evaluator.verify("The answer names a hotel", evaluator.add_leaf(id="named", desc="Named", parent=root))
    return evaluator.get_summary()
'''
    for answer in ("No further check", "Checked by the judge"):
        judge = JudgedClient()
        evaluated, results_root = evaluate(tmp_path, monkeypatch, judge, script, answer=answer)
        assert (evaluated, saved_results(results_root)) == ([], [])
        assert "Not scored: HarnessError: Google Maps cannot be asked: PERMISSION_DENIED" in answer_log(results_root)
        assert judge.calls == 0  # nor does it cost any judge requests after the failure
    google.answers = [ROUTE]
    [result], _ = evaluate(tmp_path, monkeypatch, JudgedClient(), script)
    assert result["final_score"] == 0.0  # the hotel is too far away
