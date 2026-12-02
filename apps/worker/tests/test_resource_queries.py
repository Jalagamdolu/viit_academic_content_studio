"""Search queries for a unit (resource curation)."""

from __future__ import annotations

from viit_worker.resources.sources import WikipediaClient
from viit_worker.workflows.resource_curate import unit_queries


def test_unit_queries_are_the_title_then_two_topics() -> None:
    unit = {
        "title": "Trees",
        "topics": [{"title": "Binary trees"}, {"title": "Binary search trees"}, {"title": "x"}],
    }
    assert unit_queries(unit) == ["Trees", "Binary trees", "Binary search trees"]


def test_wikipedia_gets_two_searches_per_unit() -> None:
    assert WikipediaClient.queries_per_unit == 2  # Wikimedia: ~10 searches a minute
