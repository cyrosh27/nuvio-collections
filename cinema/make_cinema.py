"""Draw the "Cinema"-look folder covers: a TMDB backdrop, darkened, with the folder title.

Reads cinema/spec.json (written by build_collections.py in the streaming-setup project) and
writes cinema/<collection>/<slug>-cover.jpg. Entries with "wall" also get a 1920x1080
poster wall of the folder's titles (the large image), redrawn with the cover unless
"wall_rotate" is false. Entries with style "poster" get a 2:3 cover instead: a textless show
poster with the folder logo (Networks). Each folder keeps its picture for one period
(14 days); in a new period it takes the most popular title it did not use recently.
The pick is kept in cinema/state.json, so runs inside one period change nothing.
Entries with "title_logo" also get a transparent title logo for the Nuvio hero (drawn once).

Needs: Pillow, env TMDB_API_KEY (TMDB v3 API key).
Usage: python cinema/make_cinema.py [--force] [--only SLUG] [--logos]  (--logos: no TMDB key needed)
Exit 1 when a folder has no cover at all after the run.
"""
import argparse
import concurrent.futures
import datetime
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = Path(__file__).resolve().parent
SPEC = HERE / "spec.json"
STATE = HERE / "state.json"
FONT = HERE / "fonts" / "Montserrat-ExtraBold.ttf"
API = "https://api.themoviedb.org/3/"
IMG = "https://image.tmdb.org/t/p/w1280"
PERIOD_DAYS = 14
EPOCH = datetime.date(2026, 1, 5)  # a Monday
HISTORY = 12                       # titles a folder must not reuse
W, H = 960, 540
WALL_STYLE = 3                     # bump to redraw every wall once
COVER_STYLE = 2                    # bump to redraw every landscape cover once
LOGO_BOX = (220, 100)              # Nuvio Modern hero: logo fits in 220 x 100 dp

# Nuvio filter names -> TMDB /discover parameters (the ones that matter for a picture)
PARAMS = {"withGenres": "with_genres", "withoutGenres": "without_genres",
          "withKeywords": "with_keywords", "withoutKeywords": "without_keywords",
          "withOriginalLanguage": "with_original_language",
          "withOriginCountry": "with_origin_country", "withCompanies": "with_companies",
          "withNetworks": "with_networks", "watchRegion": "watch_region",
          "withWatchProviders": "with_watch_providers"}


def get(path, **params):
    params["api_key"] = os.environ["TMDB_API_KEY"]
    url = API + path + "?" + urllib.parse.urlencode(params)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def fetch_bytes(url):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 * (attempt + 1))


def results(entry, vote_steps=(500, 50, 0), pages=(1, 2)):
    """Popular TMDB results for the folder, best first."""
    src = entry["source"]
    media = src["media"]
    out = []
    if src["kind"] == "list":
        for page in pages:
            out += get(src["path"], page=page).get("results", [])
    else:
        base = {PARAMS[k]: v for k, v in src.get("filters", {}).items() if k in PARAMS and v}
        animated = "16" in base.get("with_genres", "") or "210024" in base.get("with_keywords", "")
        if not animated and not src.get("animation") and entry["slug"] != "family":  # cartoons only in animated folders
            base["without_genres"] = ",".join(filter(None, [base.get("without_genres"), "16"]))
        for min_votes in vote_steps:  # relax when a niche genre has few titles
            out = []
            for page in pages:
                out += get(f"discover/{media}", sort_by="popularity.desc", page=page,
                           **{"vote_count.gte": min_votes}, **base).get("results", [])
            if len([r for r in out if r.get("backdrop_path")]) >= 5:
                break
    return out


def candidates(entry):
    """Popular titles for the folder, best first, as (media, id, backdrop_path)."""
    media = entry["source"]["media"]
    return [(r.get("media_type", media), r["id"], r["backdrop_path"])
            for r in results(entry) if r.get("backdrop_path")]


def poster_wall(posters, dest, WW=1920, WH=1080):
    """Slanted, staggered wall of posters fading into black on the left (same look as the
    streaming backdrops)."""
    pw, ph, gap, cols, rows = 210, 315, 18, 11, 7
    wall = Image.new("RGB", (cols * (pw + gap), rows * (ph + gap)), (10, 10, 12))
    def load(name):
        data = fetch_bytes("https://image.tmdb.org/t/p/w342" + name)
        return name, Image.open(io.BytesIO(data)).convert("RGB").resize((pw, ph))

    need = list(dict.fromkeys(posters[i % len(posters)] for i in range(rows * cols)))
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        cache = dict(pool.map(load, need))
    i = 0
    for r in range(rows):
        for c in range(cols):
            name = posters[i % len(posters)]
            off = (ph // 2) if c % 2 else 0
            wall.paste(cache[name], (c * (pw + gap), r * (ph + gap) - off))
            i += 1
    wall = wall.rotate(14, resample=Image.BICUBIC, expand=True, fillcolor=(10, 10, 12))
    cx, cy = wall.width // 2, wall.height // 2
    img = wall.crop((cx - WW // 2 + 260, cy - WH // 2, cx + WW // 2 + 260, cy + WH // 2))
    img = Image.blend(img, Image.new("RGB", (WW, WH), (0, 0, 0)), 0.45)
    fade = Image.linear_gradient("L").rotate(-90).resize((WW, WH))  # 255 left -> 0 right
    fade = fade.point(lambda v: int(255 * max(0.0, (v / 255 - 0.3) / 0.7) ** 0.8))
    img = Image.composite(Image.new("RGB", (WW, WH), (8, 8, 10)), img, fade)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.jpg")
    img.save(tmp, quality=86, optimize=True)
    os.replace(tmp, dest)


def cover_ok(entry, st):
    return entry.get("style") == "poster" or st.get("cover_style") == COVER_STYLE


def wall_ok(entry, st):
    return "wall" not in entry or ((HERE.parent / entry["wall"]).exists()
                                   and st.get("wall_style") == WALL_STYLE)


def draw_wall(entry, st):
    found = results(entry, vote_steps=(0,), pages=(1, 2, 3))
    posters = list(dict.fromkeys(r["poster_path"] for r in found if r.get("poster_path")))
    if len(posters) < 4:
        raise RuntimeError(f"only {len(posters)} posters for the wall")
    poster_wall(posters[:40], HERE.parent / entry["wall"])  # no title: Nuvio shows the logo
    st["wall_style"] = WALL_STYLE


def textless_backdrop(media, tmdb_id, fallback):
    try:
        data = get(f"{media}/{tmdb_id}/images", include_image_language="null")
        backs = sorted(data.get("backdrops", []), key=lambda b: -b.get("vote_average", 0))
        if backs:
            return backs[0]["file_path"]
    except Exception:
        pass
    return fallback


def draw_title(im, title, cx, cy, max_w, size, align="center"):
    """Cinema title: bold letter-spaced capitals with a soft shadow. Centred on (cx, cy) with
    a short line above, or (align="left") starting at cx with a vertical bar on its left.
    Sizes scale from the 64 px cover title."""
    text = title.upper()
    k = size / 64
    spacing = max(2, round(6 * k))
    font = ImageFont.truetype(str(FONT), size)

    def width(f, sp):
        return sum(f.getlength(c) for c in text) + sp * (len(text) - 1)

    while width(font, spacing) > max_w and size > 30:
        size -= 2
        spacing = max(2, size // 11)
        font = ImageFont.truetype(str(FONT), size)
    k = size / 64
    x0 = cx if align == "left" else cx - width(font, spacing) / 2
    y = cy - font.getmetrics()[0] / 2

    shadow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    sd, x = ImageDraw.Draw(shadow), x0
    for c in text:
        sd.text((x, y + 3 * k), c, font=font, fill=(0, 0, 0, 200))
        x += font.getlength(c) + spacing
    shadow = shadow.filter(ImageFilter.GaussianBlur(6 * k))
    im.paste(shadow, (0, 0), shadow)
    d, x = ImageDraw.Draw(im), x0
    for c in text:
        d.text((x, y), c, font=font, fill=(245, 245, 245))
        x += font.getlength(c) + spacing
    if align == "left":
        top, bottom = y + font.getbbox("H")[1], y + font.getbbox("H")[3]
        d.line([(x0 - 22 * k, top), (x0 - 22 * k, bottom)], fill=(235, 235, 235),
               width=max(4, round(6 * k)))
    else:
        d.line([(cx - 14 * k, y - 16 * k), (cx + 14 * k, y - 16 * k)], fill=(230, 230, 230),
               width=max(2, round(2 * k)))


def draw_logo(title, dest, size=160):
    """Transparent title logo for the Nuvio hero: the cover's letter-spaced capitals, split
    over lines so that it fills Nuvio's 220 x 100 logo box as much as possible."""
    words = title.upper().split()
    font = ImageFont.truetype(str(FONT), size)
    spacing = max(2, size // 11)

    def width(text):
        return sum(font.getlength(c) for c in text) + spacing * (len(text) - 1)

    line_h = round(size * 1.08)
    layouts = [[" ".join(words)]]
    for i in range(1, len(words)):
        layouts.append([" ".join(words[:i]), " ".join(words[i:])])
    for i in range(1, len(words)):
        for j in range(i + 1, len(words)):
            layouts.append([" ".join(words[:i]), " ".join(words[i:j]), " ".join(words[j:])])

    def shown(lines):  # glyph height on the TV for this layout
        w, h = max(width(t) for t in lines), line_h * len(lines)
        return size * min(LOGO_BOX[0] / w, LOGO_BOX[1] / h)

    lines = max(layouts, key=shown)
    w, pad = round(max(width(t) for t in lines)), round(size * 0.25)
    im = Image.new("RGBA", (w + 2 * pad, line_h * len(lines) + 2 * pad), (0, 0, 0, 0))
    text_layer = Image.new("RGBA", im.size, (0, 0, 0, 0))
    td = ImageDraw.Draw(text_layer)
    for n, t in enumerate(lines):
        x = pad  # left-aligned: Nuvio puts the logo at the left edge
        for c in t:
            td.text((x, pad + n * line_h), c, font=font, fill=(245, 245, 245, 255))
            x += font.getlength(c) + spacing
    shadow = Image.new("RGBA", im.size, (0, 0, 0, 0))
    shadow.putalpha(text_layer.getchannel("A").point(lambda v: v * 190 // 255))
    shadow = shadow.filter(ImageFilter.GaussianBlur(size * 0.06))
    im.alpha_composite(shadow, (0, round(size * 0.03)))
    im.alpha_composite(text_layer)
    im = im.crop(im.getchannel("A").point(lambda v: 255 if v > 8 else 0).getbbox())
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest, optimize=True)


def textless_poster(media, tmdb_id):
    try:
        data = get(f"{media}/{tmdb_id}/images", include_image_language="null")
        posters = sorted(data.get("posters", []), key=lambda b: -b.get("vote_average", 0))
        return posters[0]["file_path"] if posters else None
    except Exception:
        return None


def draw_poster(entry, media, tmdb_id, back, dest, PW=600, PH=900):
    """2:3 cover: a show's textless poster (or its backdrop, cropped), darkened towards the
    bottom, with the folder logo in the middle."""
    path = textless_poster(media, tmdb_id)
    im = Image.open(io.BytesIO(fetch_bytes(IMG + (path or back)))).convert("RGB")
    s = max(PW / im.width, PH / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    left, top = (im.width - PW) // 2, (im.height - PH) // 2
    im = im.crop((left, top, left + PW, top + PH))
    black = Image.new("RGB", (PW, PH), (0, 0, 0))
    im = Image.blend(im, black, 0.15)
    shade = Image.linear_gradient("L").resize((PW, PH))  # 0 top -> 255 bottom
    shade = shade.point(lambda v: int(200 * max(0.0, (v / 255 - 0.35) / 0.65)))
    im = Image.composite(black, im, shade)
    if entry.get("logo") and (HERE.parent / entry["logo"]).exists():
        logo = Image.open(HERE.parent / entry["logo"]).convert("RGBA")
        logo = logo.crop(logo.getbbox() or (0, 0, logo.width, logo.height))
        k = min(PW * 0.72 / logo.width, PH * 0.20 / logo.height)
        logo = logo.resize((round(logo.width * k), round(logo.height * k)), Image.LANCZOS)
        x, y = (PW - logo.width) // 2, round(PH * 0.58 - logo.height / 2)
        glow = Image.new("L", (PW, PH), 0)
        glow.paste(logo.getchannel("A"), (x, y))
        glow = glow.filter(ImageFilter.GaussianBlur(18)).point(lambda v: int(v * 0.8))
        im = Image.composite(black, im, glow)
        im.paste(logo, (x, y), logo)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.jpg")
    im.save(tmp, quality=88, optimize=True)
    os.replace(tmp, dest)


def draw(photo_bytes, title, dest):
    im = Image.open(io.BytesIO(photo_bytes)).convert("RGB")
    s = max(W / im.width, H / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    left, top = (im.width - W) // 2, (im.height - H) // 2
    im = im.crop((left, top, left + W, top + H))
    black = Image.new("RGB", (W, H), (0, 0, 0))
    im = Image.blend(im, black, 0.12)
    shade = Image.new("L", (W, H), 0)  # dark corner behind the title, bottom left
    ImageDraw.Draw(shade).ellipse([-W * 0.45, H * 0.45, W * 0.75, H * 1.55], fill=215)
    shade = shade.filter(ImageFilter.GaussianBlur(110))
    im = Image.composite(black, im, shade)

    draw_title(im, title, W * 0.08, H * 0.82, W * 0.62, 56, align="left")

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.jpg")
    im.save(tmp, quality=88, optimize=True)
    os.replace(tmp, dest)  # never leave a half-written cover


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="new picture for every folder now")
    ap.add_argument("--only", help="one folder slug")
    ap.add_argument("--logos", action="store_true", help="only draw missing title logos")
    args = ap.parse_args()

    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    for entry in spec:  # title logos depend only on the title: draw the missing ones
        if entry.get("title_logo") and not (HERE.parent / entry["title_logo"]).exists():
            draw_logo(entry["title"], HERE.parent / entry["title_logo"])
    if args.logos:
        return
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    period = (datetime.date.today() - EPOCH).days // PERIOD_DAYS
    changed, missing = 0, []

    def is_due(entry):
        st = state.get(f"{entry['collection']}/{entry['slug']}", {})
        return (args.force or st.get("period") != period
                or not (HERE.parent / entry["path"]).exists()
                or not wall_ok(entry, st) or not cover_ok(entry, st))

    # a picture is used by one folder only: keep the picks of folders that stay as they are
    taken = {state[f"{e['collection']}/{e['slug']}"].get("pick") for e in spec
             if not is_due(e) and f"{e['collection']}/{e['slug']}" in state}

    for entry in spec:
        if args.only and entry["slug"] != args.only:
            continue
        key = f"{entry['collection']}/{entry['slug']}"
        dest = HERE.parent / entry["path"]
        st = state.setdefault(key, {"history": []})
        if not is_due(entry):
            continue
        try:
            pool = candidates(entry)
            if not pool:
                raise RuntimeError("no titles with a picture")
            used = set(st["history"])
            pool = [c for c in pool if f"{c[0]}:{c[1]}" not in taken] or pool
            fresh = [c for c in pool if f"{c[0]}:{c[1]}" not in used]
            if (not fresh and dest.exists() and wall_ok(entry, st) and cover_ok(entry, st)
                    and not args.force):
                st["period"] = period  # nothing new to show: keep the current cover
                taken.add(st.get("pick"))
                continue
            media, tmdb_id, back = (fresh or pool)[0]
            if (not dest.exists() or st.get("pick") != f"{media}:{tmdb_id}"
                    or not cover_ok(entry, st)):
                if entry.get("style") == "poster":
                    draw_poster(entry, media, tmdb_id, back, dest)
                else:
                    path = textless_backdrop(media, tmdb_id, back)
                    draw(fetch_bytes(IMG + path), entry["title"], dest)
                    st["cover_style"] = COVER_STYLE
                changed += 1
                if "wall" in entry and entry.get("wall_rotate", True):
                    draw_wall(entry, st)
            if not wall_ok(entry, st):
                draw_wall(entry, st)
            st.update(period=period, pick=f"{media}:{tmdb_id}")
            taken.add(st["pick"])
            st["history"] = ([st["pick"]] + [h for h in st["history"] if h != st["pick"]])[:HISTORY]
        except Exception as e:  # one folder failing must not stop the others
            print(f"{key}: {e}", file=sys.stderr)
        if not dest.exists() or ("wall" in entry and not (HERE.parent / entry["wall"]).exists()):
            missing.append(key)

    STATE.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    print(f"period {period}: {changed} covers drawn, {len(missing)} missing")
    if missing:
        print("missing: " + ", ".join(missing), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
