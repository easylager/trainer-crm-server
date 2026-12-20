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
    ],
)
def test_normalize_instagram_nick_rejects_bad_format(raw: str) -> None:
    with pytest.raises(GiveawayError):
        normalize_instagram_nick(raw)
