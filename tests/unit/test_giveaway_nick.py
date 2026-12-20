"""Нормализация и формат Instagram-ника для конкурса Glide x JUSTSKATE.BY."""

from __future__ import annotations

import pytest

from src.application.giveaway import GiveawayError, normalize_instagram_nick


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("Glide.By", "glide.by"),
        ("@JustSkate.BY", "justskate.by"),
        ("  @nick_name  ", "nick_name"),
        ("instagram.com/Some.User", "some.user"),
        ("https://www.instagram.com/Some.User/", "some.user"),
        ("http://instagram.com/foo_bar?hl=ru", "foo_bar"),
        ("www.instagram.com/abc", "abc"),
        ("@instagram.com/Mixed", "mixed"),
        ("bad nick", "badnick"),
    ],
)
def test_normalize_instagram_nick(raw: str, want: str) -> None:
    assert normalize_instagram_nick(raw) == want


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "@",
        "bad!nick",
        "too.long." + ("a" * 30),
        ".startsdot",
        "endsdot.",
        "double..dot",
        "кириллица",
        "instagram.com/",
        "https://instagram.com/p/AbCdEf/",
        "https://www.instagram.com/reel/xyz/",
        "instagram.com/reels/abc",
        "https://instagram.com/stories/glide.by/123",
        "instagram.com/explore",
        "instagram.com/tv/abc",
        "instagram.com/accounts/login",
        "instagram.com/direct/inbox",
        "instagram.com/about",
        "instagram.com/legal",
        "p",
        "reel",
    ],
)
def test_normalize_instagram_nick_rejects_bad_format(raw: str) -> None:
    with pytest.raises(GiveawayError):
        normalize_instagram_nick(raw)


def test_normalize_instagram_nick_empty_asks_for_nick() -> None:
    with pytest.raises(GiveawayError) as err:
        normalize_instagram_nick("   ")
    assert str(err.value) == "Напиши свой ник в Instagram."
