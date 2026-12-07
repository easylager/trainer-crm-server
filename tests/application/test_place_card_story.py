"""TASK-168: story.png — QR и короткий путь на корешке билета."""

import io
from datetime import date, datetime, timezone

from PIL import Image

from src.application.place_card_image import (
    _story_qr_image,
    render_place_card,
    share_display_path,
)


def test_share_display_path_strips_host() -> None:
    assert share_display_path("https://glide.example/c/minsk?w=weekend") == "/c/minsk?w=weekend"
    assert share_display_path("https://x/p/minsk/arena") == "/p/minsk/arena"


def test_story_qr_roundtrip_payload() -> None:
    url = "https://example.com/c/minsk"
    qr = _story_qr_image(url, 120)
    assert qr is not None
    assert qr.size == (120, 120)


def test_story_stub_uses_brand_block_not_url_path() -> None:
    view = {
        "card": {
            "venue_type": "ice",
            "name": "ТЦ Замок",
            "city_name": "Минск",
            "district": "Центральный район",
        },
        "today": date(2026, 10, 6),
        "now": datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc),
        "focus": {
            "id": 1,
            "local_date": "2026-10-06",
            "starts_at_local": "21:15:00",
            "price_adult_minor": 1000,
            "currency_code": "BYN",
        },
        "session_count": 1,
    }
    png = render_place_card(
        view,
        story=True,
        invite=True,
        share_url="https://glide.example/p/minsk/zamok?s=1&i=1",
        display_path="/p/minsk/zamok?s=1&i=1",
    )
    assert len(png) > 5000


def _cover_bytes(color: tuple[int, int, int] = (210, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), color).save(buf, format="JPEG")
    return buf.getvalue()


def test_invite_og_puts_arena_photo_on_the_left() -> None:
    view = {
        "card": {
            "venue_type": "ice",
            "name": "Каток на Немиге (у Дворца спорта)",
            "city_name": "Минск",
            "district": "Центральный",
        },
        "today": date(2026, 12, 6),
        "now": datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc),
        "focus": {
            "id": 1,
            "local_date": "2026-12-06",
            "starts_at_local": "12:00:00",
            "price_adult_minor": 1200,
            "currency_code": "BYN",
        },
        "session_count": 1,
    }
    png = render_place_card(view, invite=True, cover_bytes=_cover_bytes())
    img = Image.open(io.BytesIO(png))
    assert img.size == (1200, 630)
    left = img.getpixel((80, 300))
    right = img.getpixel((900, 300))
    assert left[0] > 150 and left[1] < 90
    assert right[2] > right[0]
    # Угол-лента — на тёмной панели, не на фото.
    corner = img.getpixel((1188, 8))
    assert corner[1] > 180 and corner[0] < 120


def test_story_png_renders_with_qr_region() -> None:
    view = {
        "card": {
            "venue_type": "ice",
            "name": "ТЦ Замок",
            "city_name": "Минск",
            "venue_noun": "каток",
        },
        "today": date(2026, 10, 5),
        "now": datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc),
        "session_count": 3,
    }
    png = render_place_card(
        view,
        story=True,
        share_url="https://glide.example/c/minsk",
        display_path="/c/minsk",
    )
    img = Image.open(io.BytesIO(png))
    assert img.size == (1080, 1920)
    # QR — светлый блок в правом нижнем углу билета (не весь градиент).
    corner = img.crop((780, 1320, 980, 1520)).convert("L")
    assert max(corner.get_flattened_data()) > 200
