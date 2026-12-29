import json
from datetime import date
from unittest.mock import Mock

import pytest
import httpx
from pydantic_core import Url

from kptncook.api import KptnCookClient, RECIPE_RESOLUTION_TIMEOUT, looks_like_uid
from kptncook.config import settings


def test_client_to_url():
    base_url = Url(
        "https://mobile.kptncook.com"
    )  # make sure urljoin works with pydantic URLs
    client = KptnCookClient(base_url=base_url)
    assert client.to_url("/recipes") == "https://mobile.kptncook.com/recipes"
    assert client.to_url("recipes") == "https://mobile.kptncook.com/recipes"


def test_client_reuses_injected_httpx_client():
    shared_client = httpx.Client()
    client = KptnCookClient(
        base_url="https://mobile.kptncook.com",
        api_key="test-key",
        client=shared_client,
    )

    assert client._client is shared_client

    shared_client.close()


def test_resolve_recipe_summaries_uses_bounded_timeout(monkeypatch):
    seen = {}
    client = KptnCookClient(base_url="https://mobile.kptncook.com", api_key="test-key")

    def fake_post(path, **kwargs):
        seen["path"] = path
        seen["timeout"] = kwargs.get("timeout")
        request = httpx.Request("POST", client.to_url(path))
        return httpx.Response(200, request=request, json=[])

    monkeypatch.setattr(client, "post", fake_post)

    recipes = client.resolve_recipe_summaries([("oid", "635a68635100007500061cd7")])

    assert recipes == []
    assert seen["path"] == "/recipes/search?kptnkey=test-key&lang=de"
    assert seen["timeout"] == RECIPE_RESOLUTION_TIMEOUT


@pytest.mark.parametrize(
    "lang, sent", [("de", "de"), ("en", "en"), (" FR ", "fr"), ("it", "en")]
)
def test_full_recipes_are_requested_in_the_configured_language(monkeypatch, lang, sent):
    monkeypatch.setattr(settings, "kptncook_lang", lang)
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = KptnCookClient("https://api.example", api_key="synthetic", client=http)
        client.list_today()
        client.resolve_recipe_summaries([("oid", "0" * 24)])

    today, resolved = requests
    assert today.url.path.startswith("/recipes/de/")
    assert resolved.url.path == "/recipes/search"
    for request in requests:
        assert dict(request.url.params) == {"kptnkey": "synthetic", "lang": sent}


def test_resolve_recipe_summaries_uses_one_date_for_the_batch(monkeypatch):
    before_midnight = date(2026, 1, 1)
    after_midnight = date(2026, 1, 2)
    clock = Mock()
    clock.today.side_effect = [before_midnight, after_midnight]
    monkeypatch.setattr("kptncook.api.date", clock)
    ids = ["0" * 24, "1" * 24]
    payload = [{"_id": {"$oid": oid}} for oid in ids]
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    ) as http:
        client = KptnCookClient("https://api.example", api_key="synthetic", client=http)
        entries = client.resolve_recipe_summaries([("oid", oid) for oid in ids])

    assert [entry.date for entry in entries] == [before_midnight, before_midnight]
    clock.today.assert_called_once_with()


@pytest.mark.parametrize(
    "uid, expected_valid",
    [
        ("", False),  # too short
        ("1234567", True),  # 7 digits
        ("12345678", True),  # 8 digits
        ("123456789", False),  # too long
        ("#345d+&", False),  # invalid characters
    ],
)
def test_looks_like_uid(uid, expected_valid):
    assert looks_like_uid(uid) == expected_valid


@pytest.mark.parametrize("malformed", [[], ["Token123"], True, 123, 1.25, "", "  "])
def test_summary_search_skips_malformed_id_values_and_tries_aliases(malformed):
    payloads = []

    def respond(request):
        assert request.url.path == "/recipes/search"
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json=[])

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = KptnCookClient("https://api.example", api_key="synthetic", client=http)
        client.resolve_recipe_summaries(
            [
                {"identifier": malformed, "uid": "Valid123"},
                {"uid": malformed, "recipe": {"_id": {"$oid": "a" * 24}}},
                {"identifier": "opaque-id"},
            ]
        )

        assert payloads == [
            [{"uid": "Valid123"}, {"identifier": "a" * 24}, {"identifier": "opaque-id"}]
        ]

        payloads.clear()
        assert (
            client.resolve_recipe_summaries(
                [
                    {"uid": malformed},
                    {"identifier": {"unknown": "Valid123"}},
                    ("oid", malformed),
                ]
            )
            == []
        )
        assert payloads == []
