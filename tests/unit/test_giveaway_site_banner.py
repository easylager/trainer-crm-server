"""Полоска «Розыгрыш коньков» на публичных страницах сайта."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.application.giveaway_site_banner import giveaway_banner_html, inject_giveaway_banner
from src.shared.config import Settings

MINSK = timezone(timedelta(hours=3))
DURING = datetime(2026, 12, 25, 12, 0, tzinfo=MINSK)
AFTER = datetime(2027, 1, 22, 0, 0, tzinfo=MINSK)


def _settings(**kw) -> Settings:
    base = {
        "client_bot_username": "glide_client_bot",
        "giveaway_banner_enabled": True,
        "giveaway_starts_at": "2026-12-20T00:00:00+03:00",
        "giveaway_ends_at": "2027-01-21T23:59:59+03:00",
    }
    base.update(kw)
    return Settings(**base)


def test_banner_links_to_client_bot_giveaway() -> None:
    html = giveaway_banner_html(now=DURING, settings=_settings())
    assert 'href="https://t.me/glide_client_bot?start=giveaway"' in html
    assert 'target="_blank" rel="noopener"' in html
    assert "Розыгрыш коньков" in html
    assert "glide_giveaway_banner_dismissed_v1" in html
    assert "/static/webapp/giveaway-thumb.jpg?v=1" in html
    assert "—" not in html


def test_banner_hidden_when_flag_off_or_after_deadline_or_no_bot() -> None:
    assert giveaway_banner_html(now=DURING, settings=_settings(giveaway_banner_enabled=False)) == ""
    assert giveaway_banner_html(now=AFTER, settings=_settings()) == ""
    assert giveaway_banner_html(now=DURING, settings=_settings(client_bot_username=None)) == ""


def test_banner_injected_once_after_style_b_body(monkeypatch) -> None:
    monkeypatch.setenv("CLIENT_BOT_USERNAME", "glide_client_bot")
    monkeypatch.setenv("GIVEAWAY_ENDS_AT", "2099-01-01T00:00:00+03:00")
    monkeypatch.delenv("GIVEAWAY_BANNER_ENABLED", raising=False)
    page = '<html><body class="b"><main>x</main></body></html>'
    out = inject_giveaway_banner(page)
    assert out.count('id="glide-giveaway-banner"') == 1
    assert out.index("<body") < out.index("glide-giveaway-banner") < out.index("<main>")
    assert inject_giveaway_banner(out) == out
    other = "<html><body><p>x</p></body></html>"
    assert inject_giveaway_banner(other) == other


def test_banner_not_injected_when_disabled(monkeypatch) -> None:
    monkeypatch.setenv("GIVEAWAY_BANNER_ENABLED", "false")
    page = '<html><body class="b"><main>x</main></body></html>'
    assert inject_giveaway_banner(page) == page
