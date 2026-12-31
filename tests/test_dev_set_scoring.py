"""The dev-set scripts give a right answer the full score, and answers with typical mistakes less.

The judge of these tests finds in the answer what the test says that it contains, and confirms every
claim except those that the test calls wrong.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from offline_eval import DEFAULT_ANSWER, FakeGoogleMapsTool, FakeLLMClient, _asked, run_script
from test_eval_scripts_offline import DEV_SET_DIR

from mind2web2.eval_toolkit import BinaryEvalResult


class Judge(FakeLLMClient):
    """``answer`` maps the name of a template class to what is extracted, or to a function of the request's text.
    ``wrong`` is a regular expression for a claim that is not confirmed; the page's URL follows the claim."""

    def __init__(self, answer: dict, wrong: str | None):
        super().__init__("all_true")
        self.answer, self.wrong = answer, wrong

    def _answer(self, request):
        template, asked = request["response_format"], _asked(request)
        if template is BinaryEvalResult:
            return template(reasoning="scripted", result=not (self.wrong and re.search(self.wrong, asked, re.DOTALL)))
        found = self.answer[template.__name__]
        return template.model_validate(found(asked) if callable(found) else found)


def named(names, asked: str) -> str:
    """The one of ``names`` that a request asks about."""
    return next(name for name in names if name in asked)


# --------------------------------------------------------------------------- #
# What the answers contain                                                    #
# --------------------------------------------------------------------------- #
US_PATENTS = ["US20260012345A1", "US20260012346A1", "US12345678B2"]


def patents(numbers=US_PATENTS) -> dict:
    return {
        "PatentBasicInfo": {"patents": [
            {"title": f"Patent {number}", "google_patents_url": f"https://patents.google.com/patent/{number}/en"}
            for number in numbers]},
        "PatentInventors": {"inventors": ["A. Inventor"]},
        "PatentAssignee": {"assignee": "A Company"},
        "PatentDates": {"filing_date": "2024-01-01", "publication_date": "2026-06-11"},
        "PatentURLs": {"source_urls": []},
    }


MOVIES = ["Coco", "Up", "Wall-E"]


def movies(titles=MOVIES, without_plot=None) -> dict:
    return {
        "MovieTitles": {"titles": titles},
        "MovieDetails": lambda asked: {
            "director": "A Director", "release_date": "2009",
            "plot_points": None if named(MOVIES, asked) == without_plot else ["It begins.", "It ends."],
            "imdb_rating": "8.4", "rotten_tomatoes_rating": "97%",
            "positive_review_url": "https://www.imdb.com/review/1", "negative_review_url": "https://www.imdb.com/review/2"},
        "MovieSourceURLs": {"source_urls": ["https://www.imdb.com/title/1", "https://www.rottentomatoes.com/m/1"]},
    }


MONITORS = [f"Monitor {letter}" for letter in "ABCDE"]


def monitors(models=MONITORS, shops=("www.amazon.example", "bestbuy.example", "newegg.example"), names=("", "", "")) -> dict:
    return {
        "ExtractedMonitorNames": {"monitors": [{"model_name": model} for model in models]},
        "ExtractedWebsites": lambda asked: {"websites": [
            {"name": name, "url": f"https://{shop}/{number}/{named(MONITORS, asked)[-1]}", "price": "$400"}
            for number, (shop, name) in enumerate(zip(shops, names))]},
    }


PARKS = ["Indiana Dunes State Park", "Potato Creek State Park", "Pokagon State Park"]


class ParksMaps(FakeGoogleMapsTool):
    async def calculate_distance(self, address1, address2, mode="driving"):
        return 160_934  # 100 miles


def parks(names=PARKS) -> dict:
    return {
        "ParkNames": {"park_names": names},
        "SingleParkInfo": {"address": "1 Park Road, Indiana", "official_url": "https://www.in.gov/dnr/park",
                           "total_distance": "200 miles"},
    }


AUTHORS = {f"user{number}": f"Author {number}" for number in range(5)}


def commit(users=tuple(AUTHORS), real_names=True) -> dict:
    return {
        "CommitInfo": {"commit_id": "44b5506", "date": "Dec 7, 2023",
                       "source_urls": ["https://github.com/huggingface/transformers/commit/44b5506"]},
        "AuthorsInfo": {"authors": [
            {"name": AUTHORS[user] if real_names else user, "profile_url": f"https://github.com/{user}",
             "real_name_from_profile": AUTHORS[user] if real_names else None} for user in users]},
    }


GAMES = ["Knicks vs Nets", "Rangers vs Devils"]


class NewYorkMaps(FakeGoogleMapsTool):
    async def get_city_name(self, address, level="locality"):
        return "New York"

    async def calculate_travel_time(self, address1, address2, mode="driving"):
        return 35 * 60


def games(names=GAMES, venue="Madison Square Garden") -> dict:
    def details(**fields):
        return lambda asked: {"name": named(GAMES, asked), "source_urls": ["https://www.msg.example/calendar"], **fields}

    return {
        "EventNames": {"names": names},
        "EventGroup1": details(type="sports", venue={"name": venue, "address": "4 Pennsylvania Plaza, New York, NY"}),
        "EventGroup2": details(date="October 24, 2026", time="7:00 PM"),
        "EventGroup3": details(ticket_link="https://www.ticketmaster.example/1", travel_time="35 minutes"),
    }


TEMPLATES = [f"https://www.overleaf.com/latex/templates/cv-{number}/abc" for number in range(3)]


def templates(urls=TEMPLATES) -> dict:
    return {"TemplateUrlsExtraction": {"templates": [{"main_url": url, "related_urls": []} for url in urls]}}


def artists(numbers=range(5), listeners=15.0) -> dict:
    return {
        "ExtractedArtists": {"artists": [
            {"name": f"Artist {number}", "spotify_url": f"https://open.spotify.com/artist/{number}",
             "monthly_listeners": 15.0, "playlist_url": f"https://open.spotify.com/playlist/{number}",
             "song_title": f"Song {place}"} for place, number in enumerate(numbers)]},
        "MonthlyListeners": {"monthly_listeners": listeners},  # what the artist's page shows
    }


# --------------------------------------------------------------------------- #
# How they score                                                              #
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("task, answer, wrong, score, maps_tool", [
    pytest.param(task, answer, wrong, score, maps_tool, id=f"{task}: {what}")
    for task, maps_tool, cases in [
        ("ad_patent", FakeGoogleMapsTool, [
            ("right", patents(), None, 1),
            ("published too early", patents(), "published (in|between)", 0),
            ("not from the U.S.", patents(["CN1A", "CN2A", "CN3A"]), r"U\.S\. patent.*/patent/CN", 0),
            ("one patent three times", patents(US_PATENTS[:1] * 3), None, 1 / 3)]),
        ("animation_movies", FakeGoogleMapsTool, [
            ("right", movies(), None, 1),
            ("one plot missing", movies(without_plot="Up"), None, 35 / 36),
            ("one movie three times", movies(MOVIES[:1] * 3), None, 1 / 3)]),
        ("buy_monitor", FakeGoogleMapsTool, [
            ("right", monitors(), None, 1),
            ("three pages of one shop", monitors(shops=["www.amazon.example", "amazon.example", "www.amazon.example"]), None, 0),
            ("three shops behind one redirecting website",
             monitors(shops=["redirect.example"] * 3, names=["Amazon", "Best Buy", "Newegg"]), None, 1),
            ("one shop behind a redirecting website",
             monitors(shops=["redirect.example"] * 3, names=["Amazon", "Amazon (renewed)", "Amazon"]), None, 0),
            ("one monitor five times", monitors(MONITORS[:1] * 5), None, 0.2)]),
        ("find_parks", ParksMaps, [
            ("right", parks(), None, 1),
            ("two parks", parks(PARKS[:2]), None, 2 / 3),
            ("one park three times", parks(PARKS[:1] * 3), None, 1 / 3)]),
        ("llava_commit", FakeGoogleMapsTool, [
            ("right", commit(), None, 1),
            # the commit page lists its authors by their accounts, which the judge has to be told
            ("an author whom the commit page names by the account only", commit(),
             r"The page shows that '[^']*' is a contributor", 1),
            ("user names only", commit(real_names=False), None, 0.5),
            ("one of the authors twice", commit(["user0", "user0", "user1", "user2", "user3"]), None, 0.9)]),
        ("nyc_sport_event", NewYorkMaps, [
            ("right", games(), None, 1),
            ("no name of the venue", games(venue=None), "take place at  located at", 0.875),
            ("one event twice", games(GAMES[:1] * 2), None, 0.5)]),
        ("overleaf_template", FakeGoogleMapsTool, [
            ("right", templates(), None, 1),
            ("one template three times", templates([TEMPLATES[0], TEMPLATES[0] + "/", TEMPLATES[0]]), None, 1 / 3)]),
        ("spotify_artists", FakeGoogleMapsTool, [
            ("right", artists(), None, 1),
            ("too many listeners", artists(listeners=40.0), None, 0),
            ("one artist five times", artists([1] * 5), None, 0.2)]),
    ]
    for what, answer, wrong, score in cases
])
def test_score(task, answer, wrong, score, maps_tool):
    script = DEV_SET_DIR / f"{task}.py"
    result = asyncio.run(run_script(script, "all_true", DEFAULT_ANSWER, client=Judge(answer, wrong), maps_tool=maps_tool))
    assert result["ok"], result["error"]
    assert result["final_score"] == pytest.approx(score, abs=1e-5)
