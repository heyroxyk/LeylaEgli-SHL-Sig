"""Render sig.template.svg + data.json into leyla.svg.

The template is hand-authored and holds the design. This computes the numbers
that change and substitutes them into tokens. Two tokens carry generated markup
rather than a number, because their shape depends on the data: the ticker strip
(how many stats the current phase has) and the hometown flag (which country).

leyla.svg is written only after the rendered string passes every check in
validate(). A stale signature is harmless. A broken one appears on every post
Leyla has ever made, so the failure mode we optimise for is "refuse to write".
"""
import html
import json
import math
import pathlib
import re
import sys
import xml.etree.ElementTree as ElementTree
from decimal import Decimal, ROUND_HALF_UP

HERE = pathlib.Path(__file__).parent
TEMPLATE_PATH = HERE / "sig.template.svg"
DATA_PATH = HERE / "data.json"
LOGO_PATH = HERE / "logo.svg"
OUTPUT_PATH = HERE / "leyla.svg"

CANVAS_WIDTH = 620.0
CANVAS_HEIGHT = 200.0
BAR_MAX_TPE = 2000.0  # the TPE bar is the full canvas height

RADAR_CENTRE_X = 338.0
RADAR_CENTRE_Y = 78.0
RADAR_MAX_RADIUS = 54.0
RADAR_SCALE_MAX = 20.0

# Clockwise from the top. Order here is the order the polygon points are emitted,
# so it must match the axis captions baked into the template.
RADAR_AXES = (
    ("SKATING", ("acceleration", "agility", "speed"), -90),
    ("SENSE", ("offensiveRead", "defensiveRead", "positioning"), -30),
    ("PUCK", ("passing", "puckhandling"), 30),
    ("PHYSICAL", ("hitting", "checking", "strength", "fighting"), 90),
    ("STICK", ("stickchecking", "shotBlocking"), 150),
    ("MENTAL", ("determination", "leadership", "temperament", "professionalism"), 210),
)

LABEL_PAD = 6.0  # breathing room between a bar label and the zone edge it sits against

PHASE_LABELS = {"preseason": "PRE-SEASON", "regular": "REGULAR SEASON", "playoffs": "PLAYOFFS"}

# Ticker layout. Positions come from estimated advance widths, never from the
# rendered text, so an estimate on the generous side only widens the gaps.
TICKER_START_X = 24.0
TICKER_BASELINE = 190.4  # centres 12px Verdana Bold caps in the 28px strip
TICKER_GAP = 26.0
TICKER_SPEED = 26.0  # px per second: slow enough to read a value as it passes
LABEL_ADVANCE = 7.1  # per character of .tk-lbl, tracking included
VALUE_ADVANCE = 8.3  # per character of .tk-val and .tk-bio

# The hometown line in the identity block. With no flag drawn for the country,
# the text moves left into the flag's place.
FLAG_X, FLAG_Y, FLAG_SIZE = 39.0, 144.2, 8.0
HOME_TEXT_X_WITH_FLAG = 52.0

MIN_OUTPUT_BYTES = 24000  # a signature this small has lost the crest or the ice
SIZE_TOLERANCE = 0.10


class BuildError(Exception):
    """The signature cannot be rendered, or was rendered wrong. Never write on this."""


def round1(value):
    """Round half away from zero, so 100.95 gives 101.0 rather than banker's 100.9."""
    return float(Decimal(repr(float(value))).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def fmt1(value):
    return f"{round1(value):.1f}"


def trim(value, places):
    """Shortest CSS-safe form: 21 rather than 21.00, 14.167 rather than 14.16700."""
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return text or "0"


def text_width(text, size=9.0, tracking=1.0):
    """Rough advance width for the .tpeLbl face.

    Verdana Bold digits and caps run near 0.62em and the class adds 1px of
    tracking per character. Only used to decide whether a label fits its zone,
    so an approximation with headroom is enough.
    """
    return len(text) * (size * 0.62 + tracking)


def esc(text):
    """API strings land in XML text and attributes; none may be read as markup."""
    return html.escape(str(text), quote=True)


def format_height(raw):
    match = re.fullmatch(r"\s*(\d+)\s*ft\s*(\d+)\s*in\s*", raw)
    if not match:
        raise BuildError(f"cannot parse height {raw!r}; expected a form like '6ft 1in'")
    return f"{match.group(1)}\u2019{match.group(2)}\u201d"


def format_toi(total_seconds, games):
    # A call-up before her first game has a stats row of zeroes; show it as such.
    if games <= 0:
        return "0:00"
    per_game = round(total_seconds / games)
    return f"{per_game // 60}:{per_game % 60:02d}"


def radar_points(attributes):
    """Return [(x, y), ...] for the six grouped averages, plotted on a 0-20 scale."""
    points = []
    for name, keys, angle in RADAR_AXES:
        missing = [k for k in keys if k not in attributes]
        if missing:
            raise BuildError(f"radar axis {name} needs {', '.join(missing)}")
        average = sum(attributes[k] for k in keys) / len(keys)
        radius = RADAR_MAX_RADIUS * average / RADAR_SCALE_MAX
        radians = math.radians(angle)
        points.append(
            (
                RADAR_CENTRE_X + radius * math.cos(radians),
                RADAR_CENTRE_Y + radius * math.sin(radians),
            )
        )
    return points


# --------------------------------------------------------------------------
# TPE bar: the left edge, filling bottom-up. Labels run bottom-to-top, so a
# label's length is measured along y.
# --------------------------------------------------------------------------

def bar_geometry(total_tpe, applied_tpe):
    """Heights and label placement for the vertical TPE bar.

    Applied TPE is the solid cyan fill, banked is the pink running on to the
    head, and the head is the total. Banked is never labelled; it is the gap.
    """
    if applied_tpe > total_tpe:
        raise BuildError(f"applied TPE {applied_tpe} exceeds total {total_tpe}")
    if total_tpe > BAR_MAX_TPE:
        raise BuildError(
            f"total TPE {total_tpe} overflows the {BAR_MAX_TPE:.0f} bar; the design needs rescaling"
        )

    total_h = round1(CANVAS_HEIGHT * total_tpe / BAR_MAX_TPE)
    applied_h = round1(CANVAS_HEIGHT * applied_tpe / BAR_MAX_TPE)
    head_y = round1(CANVAS_HEIGHT - total_h)
    applied_top = round1(CANVAS_HEIGHT - applied_h)

    applied_label = str(applied_tpe)
    short_total = f"{total_tpe} TPE"
    long_total = f"{total_tpe} TPE \u00b7 {applied_tpe} APPLIED"

    def fits_above(label):
        return head_y - LABEL_PAD - text_width(label) >= 0

    def fits_inside(label):
        return head_y + LABEL_PAD + text_width(label) <= CANVAS_HEIGHT

    # The usual case: applied reads inside the cyan, the total above the head.
    applied_fits = applied_h >= text_width(applied_label) + 2 * LABEL_PAD
    if applied_fits and fits_above(short_total):
        total_label, total_inside = short_total, False
    else:
        # Either the cyan is too short for its number, or the head is too near
        # the top for the total. The applied label gives way and the total
        # carries the applied figure if there is room, inside the fill (reading
        # down in fill-coloured ink) when there is none above. "N TPE" alone is
        # at most 58px, so one of its two placements always fits the 200px bar.
        applied_label = ""
        placements = [(label, inside) for label in (long_total, short_total)
                      for inside in (False, True)]
        total_label, total_inside = next(
            (label, inside) for label, inside in placements
            if (fits_inside if inside else fits_above)(label)
        )

    return {
        "TPE_TOTAL_Y": fmt1(head_y),
        "TPE_TOTAL_H": fmt1(total_h),
        "TPE_APPLIED_Y": fmt1(applied_top),
        "TPE_APPLIED_H": fmt1(applied_h),
        "TPE_HEAD_Y": fmt1(head_y),
        "TPE_APPLIED_LABEL": applied_label,
        "TPE_APPLIED_LABEL_Y": fmt1(applied_top + LABEL_PAD),
        "TPE_TOTAL_LABEL": total_label,
        "TPE_TOTAL_LABEL_Y": fmt1(head_y + LABEL_PAD if total_inside else head_y - LABEL_PAD),
        "TPE_TOTAL_ANCHOR": "end" if total_inside else "start",
        "TPE_TOTAL_INK": "tpeOn" if total_inside else "tpeInk",
    }


# --------------------------------------------------------------------------
# ticker
# --------------------------------------------------------------------------

def counting_items(line):
    """Figures that mean the same thing over four games as over sixty-six.

    Goals, hits and blocks are facts about what happened. They are simply small
    when the sample is small, which is honest. Contrast advanced_items below.
    """
    games = line["gamesPlayed"]
    shots = line["shotsOnGoal"]
    shooting_pct = (line["goals"] / shots * 100) if shots else 0.0
    return [
        ("GP", str(games)),
        ("G", str(line["goals"])),
        ("A", str(line["assists"])),
        ("PTS", str(line["points"])),
        ("+/-", f"{line['plusMinus']:+d}"),
        ("PIM", str(line["pim"])),
        ("SOG", str(shots)),
        ("S%", fmt1(shooting_pct)),
        ("HITS", str(line["hits"])),
        ("BLK", str(line["shotsBlocked"])),
        ("TK", str(line["takeaways"])),
        # Shown instead of raw giveaways. Takeaways and this net recover the
        # giveaway count exactly, so the ticker loses nothing by carrying it.
        ("TK-GV", f"{line['takeaways'] - line['giveaways']:+d}"),
        ("ATOI", format_toi(line["timeOnIce"], games)),
        ("PPP", str(line["ppPoints"])),
        ("SHP", str(line["shPoints"])),
    ]


def advanced_items(line):
    """Possession and rate metrics, which estimate true talent rather than record events.

    fetch.py stores these for the regular season only. Over a short run PDO
    regresses to 100 by construction, so a four-game 113.3 describes luck.
    """
    advanced = line.get("advanced")
    if not advanced:
        return []
    return [
        ("CF%", fmt1(advanced["CFPct"])),
        ("FF%", fmt1(advanced["FFPct"])),
        ("PDO", fmt1(advanced["PDO"])),
        ("GF/60", fmt1(advanced["GF60"])),
        ("GA/60", fmt1(advanced["GA60"])),
        ("SF/60", fmt1(advanced["SF60"])),
        ("SA/60", fmt1(advanced["SA60"])),
    ]


def phase_line(stats):
    phase = stats.get("phase")
    if phase not in PHASE_LABELS:
        raise BuildError(f"stats phase {phase!r} is not one of {', '.join(PHASE_LABELS)}")
    if phase not in stats:
        raise BuildError(f"stats name phase {phase!r} but carry no {phase!r} block")
    return phase, stats[phase]


def item_width(label, value):
    return len(label) * LABEL_ADVANCE + 5 + len(value) * VALUE_ADVANCE


def ticker_markup(items):
    """The scrolling strip as markup, plus the loop length it was laid out to.

    Two copies sit one loop apart and the CSS slides the pair left by exactly
    one loop, so the end frame matches the start. That only holds while one copy
    is at least as wide as the canvas, or the strip's tail would show a gap.
    """
    positions, cursor = [], TICKER_START_X
    for label, value, _ in items:
        positions.append(cursor)
        cursor += item_width(label, value) + TICKER_GAP
    loop = cursor - TICKER_START_X
    if loop < CANVAS_WIDTH:
        raise BuildError(
            f"ticker strip is {loop:.0f}px, narrower than the {CANVAS_WIDTH:.0f}px canvas; "
            "the loop would show a gap"
        )

    lines = []
    for copy in (0, 1):
        for (label, value, kind), x in zip(items, positions):
            x += copy * loop
            lines.append(
                f'<text x="{fmt1(x)}" y="{TICKER_BASELINE}"><tspan class="tk-lbl">{esc(label)}</tspan>'
                f'<tspan dx="5" class="{kind}">{esc(value)}</tspan></text>'
            )
            separator_x = x + item_width(label, value) + TICKER_GAP / 2 - 2
            lines.append(
                f'<text class="tk-sep" x="{fmt1(separator_x)}" y="{TICKER_BASELINE - 1:.1f}">\u2022</text>'
            )
    return "\n".join(lines), loop


def ticker_tokens(stats, player):
    _, line = phase_line(stats)
    items = [(label, value, "tk-val") for label, value in counting_items(line) + advanced_items(line)]
    items.append(("DRAFT", f"S{player['draftSeason']}", "tk-bio"))
    markup, loop = ticker_markup(items)
    return {
        "TICKER_ITEMS": markup,
        "TICKER_LOOP": fmt1(loop),
        "TICKER_SECONDS": trim(loop / TICKER_SPEED, 2),
    }


def season_label(stats):
    phase, _ = phase_line(stats)
    return f"S{stats['season']} {PHASE_LABELS[phase]}"


# --------------------------------------------------------------------------
# hometown flag
# --------------------------------------------------------------------------

def swiss_flag(x, y, size):
    unit = size / 32
    cross = (
        f"M{trim(x + 13 * unit, 3)} {trim(y + 6 * unit, 3)}h{trim(6 * unit, 3)}v{trim(7 * unit, 3)}"
        f"h{trim(7 * unit, 3)}v{trim(6 * unit, 3)}h{trim(-7 * unit, 3)}v{trim(7 * unit, 3)}"
        f"h{trim(-6 * unit, 3)}v{trim(-7 * unit, 3)}h{trim(-7 * unit, 3)}v{trim(-6 * unit, 3)}"
        f"h{trim(7 * unit, 3)}z"
    )
    return (
        f'<rect x="{trim(x, 2)}" y="{trim(y, 2)}" width="{trim(size, 2)}" height="{trim(size, 2)}" '
        f'rx="1" fill="#d52b1e"/><path d="{cross}" fill="#fff"/>'
    )


# Only the flags this signature has needed so far. A country not listed simply
# shows no flag; the hometown text slides left into its place.
FLAGS = {"Switzerland": swiss_flag}


def hometown_tokens(birthplace):
    country = birthplace.rsplit(",", 1)[-1].strip()
    draw = FLAGS.get(country)
    return {
        "HOME_FLAG": draw(FLAG_X, FLAG_Y, FLAG_SIZE) if draw else "",
        "HOME_X": trim(HOME_TEXT_X_WITH_FLAG if draw else FLAG_X, 2),
        "BIRTHPLACE": esc(birthplace.upper()),
    }


# --------------------------------------------------------------------------
# club mark
#
# The crest is fetched into logo.svg from the league's sprite stack, so it
# changes on its own when she is traded. All that is left to decide is how
# large it sits, which cannot be automatic: the leagues draw their marks to
# wildly different proportions, some a compact crest and some a wide lockup.
# --------------------------------------------------------------------------

MARK_CENTRE_X = 535.0
MARK_CENTRE_Y = 76.0

# Fitted by the artwork's longer side. Tampa Bay's lockup carries its own
# wordmark, and 132 is the size at which its smaller line stays legible.
MARK_PRESENTATION = {"Tampa_Bay": {"box": 132.0}}
DEFAULT_PRESENTATION = {"box": 120.0}


def read_mark(markup):
    """Split the fetched crest into its viewBox and its drawable body."""
    opening = re.match(r"<svg\b[^>]*>", markup.strip())
    if not opening:
        raise BuildError("logo.svg does not start with an <svg> element")
    view_box = re.search(r'viewBox="([^"]+)"', opening.group(0))
    if not view_box:
        raise BuildError("logo.svg has no viewBox, so the mark cannot be scaled")
    numbers = [float(n) for n in view_box.group(1).split()]
    if len(numbers) != 4 or numbers[2] <= 0 or numbers[3] <= 0:
        raise BuildError(f"logo.svg viewBox {view_box.group(1)!r} is not a usable box")
    identifier = re.search(r'\sid="([^"]+)"', opening.group(0))
    body = markup.strip()[len(opening.group(0)) : markup.strip().rindex("</svg>")]
    return identifier.group(1) if identifier else "", numbers, body


def mark_geometry(markup):
    """Where the fetched crest sits, and how large."""
    name, view_box, body = read_mark(markup)
    presentation = MARK_PRESENTATION.get(name, DEFAULT_PRESENTATION)
    _, _, width, height = view_box
    scale = presentation["box"] / max(width, height)
    return body, {
        "MARK_TRANSFORM": (
            f"translate({fmt1(MARK_CENTRE_X - width * scale / 2)},"
            f"{fmt1(MARK_CENTRE_Y - height * scale / 2)}) scale({trim(scale, 5)})"
        )
    }


def splice_mark(svg, body):
    """Drop the fetched crest in after token substitution.

    Deliberately last: the crest is markup from another system, and doing this
    after rendering means nothing inside it can ever be mistaken for a token.
    """
    marker = "<!--CLUB_MARK-->"
    if svg.count(marker) != 1:
        raise BuildError(f"template needs exactly one {marker}, found {svg.count(marker)}")
    return svg.replace(marker, body)


# --------------------------------------------------------------------------
# tokens and rendering
# --------------------------------------------------------------------------

def build_tokens(data):
    player = data["player"]
    team = data["team"]
    stats = data["stats"]

    tokens = {
        "ARIA_LABEL": esc(
            f"{player['name']}, number {player['jerseyNumber']}, "
            f"{player['position']}, {team['name']}, {player['currentLeague']}"
        ),
        "NUMBER": str(player["jerseyNumber"]),
        "NAME": esc(player["name"].upper()),
        "POSITION": esc(player["position"].upper()),
        "HEIGHT": format_height(player["height"]),
        "WEIGHT": str(player["weight"]),
        "SHOOTS": esc(player["handedness"].upper()),
        "SEASON_LABEL": season_label(stats),
    }
    tokens.update(hometown_tokens(player["birthplace"]))
    tokens.update(bar_geometry(player["totalTPE"], player["appliedTPE"]))
    tokens.update(ticker_tokens(stats, player))

    points = radar_points(data["attributes"])
    tokens["RADAR_POINTS"] = " ".join(f"{fmt1(x)},{fmt1(y)}" for x, y in points)
    for index, (x, y) in enumerate(points, start=1):
        tokens[f"RADAR_X{index}"] = fmt1(x)
        tokens[f"RADAR_Y{index}"] = fmt1(y)
    return tokens


def render(template, tokens):
    unknown = set(re.findall(r"\{\{(\w+)\}\}", template)) - set(tokens)
    if unknown:
        raise BuildError(f"template uses tokens nothing supplies: {', '.join(sorted(unknown))}")
    rendered = template
    for name, value in tokens.items():
        rendered = rendered.replace("{{" + name + "}}", value)
    return rendered


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------

def _rect_attributes(svg, css_class):
    match = re.search(r'<rect[^>]*class="' + css_class + r'"[^>]*>', svg)
    if not match:
        return None
    found = dict(re.findall(r'\s(y|height)="([0-9.]+)"', match.group(0)))
    return (float(found["y"]), float(found["height"])) if len(found) == 2 else None


def check_bar_geometry(svg):
    """Both fills must stand on the bottom edge, and applied cannot outgrow total.

    The bar grows by scaling from the bottom, so a rect that stops short of the
    edge animates from the wrong place and then sits floating in the strip.
    """
    errors, heights = [], {}
    for css_class in ("tpeTotal", "tpeApp"):
        geometry = _rect_attributes(svg, css_class)
        if geometry is None:
            errors.append(f"{css_class}: rect with y and height not found")
            continue
        y, height = geometry
        heights[css_class] = height
        if abs(y + height - CANVAS_HEIGHT) > 0.11:
            errors.append(
                f"{css_class}: y={y} + height={height} ends at {y + height:.1f}, "
                f"not the {CANVAS_HEIGHT:.0f} bottom edge"
            )
    if len(heights) == 2 and heights["tpeApp"] > heights["tpeTotal"]:
        errors.append(f"applied fill {heights['tpeApp']} is taller than the total {heights['tpeTotal']}")
    return errors


LABEL_PATTERN = re.compile(
    r'<text class="tpeLbl[^"]*" text-anchor="(start|end)" '
    r'transform="translate\([0-9.]+ ([-0-9.]+)\) rotate\(-90\)">([^<]*)</text>'
)


def check_labels_fit(svg):
    """A bar label that runs off the top or bottom would be clipped by the viewBox.

    Rotated -90, a start-anchored label runs up from its point and an
    end-anchored one runs down from it.
    """
    errors, found = [], 0
    for anchor, y_text, text in LABEL_PATTERN.findall(svg):
        found += 1
        if not text.strip():
            continue
        y, length = float(y_text), text_width(text)
        top, bottom = (y - length, y) if anchor == "start" else (y, y + length)
        if top < 0:
            errors.append(f"bar label {text!r} reaches y={top:.1f}, above the canvas")
        if bottom > CANVAS_HEIGHT:
            errors.append(f"bar label {text!r} reaches y={bottom:.1f}, below the canvas")
    if found != 2:
        errors.append(f"expected 2 bar labels, found {found}")
    return errors


def check_logo(svg, body):
    """The crest must arrive in the output substantially intact.

    Measured against the mark actually fetched rather than a fixed byte count,
    so the check keeps working when she changes club and the new crest is a
    different size entirely.
    """
    want = sum(len(d) for d in re.findall(r'<path[^>]*\sd="([^"]+)"', body))
    got = sum(len(d) for d in re.findall(r'<path[^>]*\sd="([^"]+)"', svg))
    if not want:
        return ["the fetched club mark has no path data at all"]
    if got < want:
        return [
            f"output carries {got} bytes of path data against {want} in the fetched "
            "mark; the club mark was eaten"
        ]
    return []


REQUIRED_CSS = (
    ("@media (prefers-reduced-motion: reduce)", "reduced motion block"),
    ("@keyframes growY", "TPE bar keyframes"),
    ("@keyframes run", "ticker keyframes"),
    ("@keyframes flow", "number colour-flow keyframes"),
    ("@keyframes bloom", "radar bloom keyframes"),
)


def validate(svg, template, body, generated):
    """Return a list of reasons this SVG must not be written. Empty means good.

    generated is the markup the build wrote into tokens, which the size check
    has to count alongside the template and the crest.
    """
    errors = []

    try:
        ElementTree.fromstring(svg)
    except ElementTree.ParseError as exc:
        errors.append(f"output is not well-formed XML: {exc}")

    leftover = sorted(set(re.findall(r"\{\{\w*\}?\}?", svg)))
    if leftover:
        errors.append(f"unsubstituted tokens remain: {', '.join(leftover)}")

    errors.extend(check_bar_geometry(svg))
    for required, label in REQUIRED_CSS:
        if required not in svg:
            errors.append(f"{label} did not survive the build ({required!r} missing)")

    errors.extend(check_logo(svg, body))
    errors.extend(check_labels_fit(svg))

    size = len(svg.encode("utf-8"))
    if size < MIN_OUTPUT_BYTES:
        errors.append(f"output is {size} bytes, below the {MIN_OUTPUT_BYTES} floor")

    reference = sum(len(part.encode("utf-8")) for part in (template, body, generated))
    drift = abs(size - reference) / reference
    if drift > SIZE_TOLERANCE:
        errors.append(
            f"output is {size} bytes against an expected {reference} "
            f"(template, mark and generated markup), a {drift:.0%} change; over the "
            f"{SIZE_TOLERANCE:.0%} tolerance"
        )
    return errors


def build(template, data, mark_markup):
    """Render and validate. Raises BuildError rather than returning bad markup."""
    body, mark_tokens = mark_geometry(mark_markup)
    tokens = build_tokens(data)
    tokens.update(mark_tokens)
    svg = splice_mark(render(template, tokens), body)
    generated = tokens["TICKER_ITEMS"] + tokens["HOME_FLAG"]
    errors = validate(svg, template, body, generated)
    if errors:
        raise BuildError("refusing to write leyla.svg:\n  - " + "\n  - ".join(errors))
    return svg


def main():
    try:
        template = TEMPLATE_PATH.read_text(encoding="utf-8")
        data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        mark = LOGO_PATH.read_text(encoding="utf-8")
        svg = build(template, data, mark)
    except (OSError, json.JSONDecodeError, KeyError, BuildError) as exc:
        print(f"build failed: {exc}", file=sys.stderr)
        return 1

    OUTPUT_PATH.write_text(svg, encoding="utf-8", newline="\n")
    print(f"wrote leyla.svg, {len(svg.encode('utf-8'))} bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
