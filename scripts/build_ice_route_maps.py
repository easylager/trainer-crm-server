"""Build the ice route WebPs offline (no extra runtime dependencies).

Source: © OpenStreetMap contributors, https://www.openstreetmap.org/copyright
Download https://download.geofabrik.de/europe/belarus-latest.osm.pbf separately.
Run with Node, Python 3.12, osmium 4.4 and Pillow 13, e.g.
    python scripts/build_ice_route_maps.py belarus-latest.osm.pbf
Set MAP_FONT and MAP_FONT_BOLD to local Cyrillic TTF files outside macOS.
"""

import json
import math
import os
import re
import subprocess
import sys
from collections import defaultdict
from math import cos, floor, radians
from pathlib import Path

import osmium
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
W, H = 356, 320
S = 6  # supersample strokes, then export @2x
REGULAR = os.environ.get("MAP_FONT", "/System/Library/Fonts/Supplemental/Arial.ttf")
BOLD = os.environ.get("MAP_FONT_BOLD", "/System/Library/Fonts/Supplemental/Arial Bold.ttf")

# Use the actual UI layout to leave space around markers on the maps.
LAYOUT = """
const { routeMap, detailMap, FRAMES } = require('./static/webapp/ice-route/model.js');
const centers = require('./tests/fixtures/ice_route_centers.json');
const rows = require('./data/ice-route.json').map(r => ({ ...r, rink_id: r.id, center: centers[r.id] }));
const boxes = {};
function reserve(map) {
  if (!map) return;
  boxes[map.file] = map.pins.map(p => [p.left, p.top, p.left + p.width, p.top + 36]);
}
for (const city of new Set(rows.map(r => r.city))) {
  const map = routeMap(city, rows.filter(r => r.city === city));
  reserve(map);
  for (const p of map.pins) if (p.rows.length > 1) reserve(detailMap(p.rows));
}
console.log(JSON.stringify([FRAMES, boxes]));
"""


def project(frame, lat, lon):
    _, cy, cx, km = frame
    scale = W * 111.3 / km
    return (round(W / 2 + (lon - cx) * cos(radians(cy)) * scale, 2), round(H / 2 + (cy - lat) * scale, 2))


def cells(x, y):
    return floor(x * 5), floor(y * 5)


def extract(path, frames):
    geo = {f[0]: defaultdict(list) for f in frames.values()}
    grid = defaultdict(list)
    # Coarse spatial index to avoid projecting every way into every city.
    for name, (_, cy, cx, km) in frames.items():
        if not name:
            continue
        for x in range(floor((cx - km / 100) * 5) - 1, floor((cx + km / 100) * 5) + 2):
            for y in range(floor((cy - km / 200) * 5) - 1, floor((cy + km / 200) * 5) + 2):
                grid[x, y].append(frames[name])

    roads = {
        "motorway": "highway",
        "trunk": "highway",
        "primary": "main",
        "secondary": "main",
        "tertiary": "street",
        "unclassified": "lane",
        "residential": "lane",
        "living_street": "lane",
    }
    areas = {
        "forest": "green",
        "park": "park",
        "wood": "green",
        "garden": "park",
        "village_green": "park",
        "grass": "grass",
        "recreation_ground": "park",
        "water": "water",
        "reservoir": "water",
        "riverbank": "water",
        "residential": "block",
        "industrial": "block",
        "commercial": "block",
        "retail": "block",
    }
    fp = (
        osmium.FileProcessor(path)
        .with_locations()
        .with_areas(osmium.filter.KeyFilter("natural", "leisure", "landuse", "boundary", "waterway"))
        .with_filter(
            osmium.filter.KeyFilter(
                "natural", "leisure", "landuse", "highway", "waterway", "railway", "boundary", "place", "building"
            )
        )
    )
    for ob in fp:
        t = ob.tags
        country = False
        if ob.is_node():
            if t.get("place") not in ("city", "town", "suburb", "neighbourhood", "quarter", "village"):
                continue
            kind = t["place"]
            paths = [[ob]]
        elif ob.is_area():
            if t.get("boundary") == "administrative" and t.get("admin_level") in ("2", "4"):
                if t.get("admin_level") == "2" and t.get("ISO3166-1") != "BY":
                    continue
                kind = "border" + t["admin_level"]
                country = True
            else:
                kind = areas.get(t.get("natural") or t.get("landuse") or t.get("leisure") or t.get("waterway"))
            if not kind:
                continue
            paths = ob.outer_rings()
        elif ob.is_way():
            kind = roads.get(t.get("highway"))
            if t.get("railway") == "rail" and not t.get("service"):
                kind = "rail"
            if t.get("waterway") in ("river", "canal"):
                kind = "river"
            if "building" in t:
                kind = "building"
            if t.get("highway") in ("footway", "service"):
                kind = t["highway"]
            if not kind:
                continue
            country = kind in ("highway", "river") and (
                kind == "highway"
                or t.get("name:ru")
                in (
                    "Днепр",
                    "Березина",
                    "Неман",
                    "Припять",
                    "Западная Двина",
                    "Сож",
                    "Свислочь",
                    "Западный Буг",
                    "Вилия",
                )
            )
            paths = [ob.nodes]
        else:
            continue
        for nodes in paths:
            if not nodes or not nodes[0].location.valid():
                continue
            nearby = grid.get(cells(nodes[0].lon, nodes[0].lat), [])
            if country and kind.startswith("border"):
                nearby = [frames[""]]
            elif country:
                nearby = nearby + [frames[""]]
            if not nearby:
                continue
            for f in nearby:
                key = f[0]
                if kind in ("building", "footway", "service") and f[3] >= 2.5:
                    continue
                if key != "by":
                    x, y = project(f, nodes[0].lat, nodes[0].lon)
                    if not (-90 < x < W + 90 and -90 < y < H + 90) and len(nodes) < 35:
                        continue
                pts = [project(f, n.lat, n.lon) for n in nodes if n.location.valid()]
                if not pts:
                    continue
                xs, ys = zip(*pts)
                if max(xs) < 0 or min(xs) > W or max(ys) < 0 or min(ys) > H:
                    continue
                if kind in areas.values() and (max(xs) - min(xs)) * (max(ys) - min(ys)) < 8:
                    continue
                geo[key][kind].append((t.get("name:ru") or t.get("name", ""), pts))
    return geo


def draw(key, g, reserved, out):
    by = key == "by"
    city = key in ("minsk", "gomel", "grodno")
    im = Image.new("RGB", (W * S, H * S), "#edf4fa" if by else "#f2f4f3")
    d = ImageDraw.Draw(im)

    def layer(name, color, width=0):
        for _, p in g.get(name, []):
            if len(p) < (2 if width else 3):
                continue
            xy = [(int(x * S), int(y * S)) for x, y in p]
            if width:
                d.line(xy, fill=color, width=round(width * S), joint="curve")
            else:
                d.polygon(xy, fill=color)

    if by:
        layer("border2", "#daf0e4")
        layer("highway", "#fff", 1.7)
        layer("river", "#abdbf5", 1.4)
        layer("border4", "#a9cac2", 1)
        layer("border2", "#7cb7b0", 1.4)
    else:
        for k, color in [
            ("block", "#e5eaf0"),
            ("grass", "#dfefdf"),
            ("green", "#cce8d4"),
            ("park", "#c2e7cd"),
            ("water", "#a1d9f6"),
        ]:
            layer(k, color)
        layer("river", "#a1d9f6", 1.5 if city else 2)
        layer("rail", "#c4d0dc", 1.3)
        layer("rail", "#f6fafc", 0.45)
        layer("building", "#d3dee7")
        for _, p in g.get("building", []):
            if len(p) >= 3:
                xy = [(int(x * S), int(y * S)) for x, y in p]
                d.line(xy + xy[:1], fill="#b9c8d5", width=round(0.45 * S), joint="curve")
        layer("footway", "#ffffff", 1.4)
        layer("service", "#ffffff", 2.4)
        layer("lane", "#ffffff", 0.75 if city else 1.2)
        roads = [("street", 1.7), ("main", 2.4), ("highway", 3.5)]
        for k, width in roads:
            layer(k, "#cdd6e2", width + 0.9)
        for k, width in roads:
            layer(k, "#fff" if k != "highway" else "#fff6df", width)
        # Area and street names.
        # Подписи не ставим вплотную к плашкам катков и их точкам.
        margin = 7
        near_pins = [
            (left - margin, t - margin, r + margin, b + margin) for left, t, r, b in reserved
        ]
        used = [(0, 297, 95, 320)]

        def label(text, x, y, size, color, strong=False, rotate=0):
            font = ImageFont.truetype(BOLD if strong else REGULAR, round(size * S))
            tw = font.getlength(text) / S
            w, h = (tw + 6) / 2, (size + 6) / 2
            a = math.radians(rotate)
            bw = abs(math.cos(a)) * w + abs(math.sin(a)) * h
            bh = abs(math.cos(a)) * h + abs(math.sin(a)) * w
            if x < bw + 4 or x > W - bw - 4 or y < bh + 3 or y > H - bh - 3:
                return False
            if any(
                x - bw < r and x + bw > left and y - bh < b and y + bh > t for left, t, r, b in near_pins
            ):
                return False
            if any(
                x - bw < r + 9 and x + bw > left - 9 and y - bh < b + 19 and y + bh > t - 19 for left, t, r, b in used
            ):
                return False
            tag = Image.new("RGBA", (round(2 * S * w), round(2 * S * h)))
            ImageDraw.Draw(tag).text(
                (w * S, h * S), text, fill=color, stroke_fill="#ffffffdf", stroke_width=S, anchor="mm", font=font
            )
            tag = tag.rotate(-rotate, expand=True, resample=Image.Resampling.BICUBIC)
            im.paste(tag, (int(S * x - tag.width / 2), int(S * y - tag.height / 2)), tag)
            used.append((x - bw, y - bh, x + bw, y + bh))
            return True

        for n, p in g.get("city", []) + g.get("town", []):
            if n:
                label(n, *p[0], 13, "#78889e", True)
        streets = defaultdict(list)
        for k in ["main", "highway", "street", "lane"]:
            for n, p in g.get(k, []):
                if not n or len(p) < 2:
                    continue
                streets[n].extend(p)
        for n, p in sorted(streets.items(), key=lambda pair: len(pair[1]), reverse=True):
            text = re.sub(r"улица | улица|проспект | проспект|переулок | бульвар", "", n)
            text = text.strip()
            if not text or len(text) > 20 or text.isdigit():
                continue
            xs, ys = zip(*p)
            if max(max(xs) - min(xs), max(ys) - min(ys)) < 58:
                continue
            x, y = p[len(p) // 2]
            if not (0 < x < W and 0 < y < H):
                continue
            other = next(((u, v) for u, v in p if 18 < math.hypot(u - x, v - y) < 38), None)
            if other:
                a = math.degrees(math.atan2(other[1] - y, other[0] - x))
                label(text, x, y, 10.5, "#798aa0", False, (a + 90) % 180 - 90)
            if len(used) >= 9:
                break
        for k in ("suburb", "quarter", "neighbourhood", "village"):
            for n, p in g.get(k, []):
                if len(used) >= 13:
                    break
                if n and len(n) < 17 and not any(c.isdigit() for c in n):
                    label(n.upper(), *p[0], 9, "#8298a6", True)

    im = im.resize((W * 2, H * 2), Image.Resampling.LANCZOS)
    im.save(out / (key + ".webp"), quality=80, method=6)


def main():
    frames, boxes = json.loads(subprocess.check_output(["node", "-e", LAYOUT], cwd=ROOT))
    output = ROOT / "static/webapp/ice-route/maps"
    output.mkdir(exist_ok=True)
    for key, layers in extract(sys.argv[1], frames).items():
        draw(key, layers, boxes.get(f"maps/{key}.webp", []), output)


if __name__ == "__main__":
    main()
