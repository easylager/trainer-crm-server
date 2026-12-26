"""Карточка для участников конкурса. Запуск: python -m scripts.render_giveaway_idea."""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

STATIC = Path(__file__).resolve().parents[1] / "static"
OUTPUT = STATIC / "webapp/giveaway-idea.jpg"


def _font(name: str, size: int, weight: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(str(STATIC / "fonts" / f"{name}-wght.ttf"), size)
    font.set_variation_by_axes([weight])
    return font


def render(output: Path = OUTPUT) -> None:
    with Image.open(STATIC / "webapp/giveaway-banner.jpg") as poster:
        image = poster.convert("RGB")

    # Сохраняем коньки и лёд с постера, закрываем старый заголовок.
    panel = Image.new("RGB", image.size, "#f5f9fc")
    mask = Image.new("L", image.size, 255)
    ImageDraw.Draw(mask).polygon(
        [(845, 0), (845, 292), (822, 331), (721, 437), (721, 593), (0, 593), (0, 720), (1280, 720), (1280, 0)],
        fill=0,
    )
    # Мягкий переход на фоне, чёткая граница у коньков.
    soft = mask.filter(ImageFilter.GaussianBlur(9))
    soft.paste(mask.crop((0, 160, 1280, 580)), (0, 160))
    image.paste(panel, mask=soft)
    draw = ImageDraw.Draw(image)
    teal = "#00b8b9"
    ink = "#101921"
    draw.polygon([(0, 0), (262, 0), (0, 102)], fill=teal)
    draw.text((64, 119), "Glide × JUSTSKATE.BY", font=_font("Unbounded", 44, 850), fill=teal, anchor="lt")
    draw.text((58, 213), "+1 шанс", font=_font("Unbounded", 108, 850), fill=ink, anchor="lt")
    draw.text((64, 357), "За идею для сервиса", font=_font("GolosText", 60, 650), fill=ink, anchor="lt")
    draw.rounded_rectangle((64, 473, 476, 554), radius=22, fill="#ffbf16")
    draw.text((270, 513), "До 22 января", font=_font("GolosText", 42, 800), fill=ink, anchor="mm")
    image.save(output, quality=95, subsampling=0)


if __name__ == "__main__":
    render()
