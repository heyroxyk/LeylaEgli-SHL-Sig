"""Tests for the signature pipeline.

Run with either:
    python -m unittest test_build -v
    python -m pytest test_build.py -v

The validators get mutation tests as well as happy-path ones. A check that only
ever sees good input proves nothing; each one here is also shown a deliberately
broken signature and required to catch it.

No test touches the network. The API-shape tests feed fetch.py fabricated
payloads directly.
"""
import json
import pathlib
import re
import unittest
from unittest import mock

import build
import fetch

HERE = pathlib.Path(__file__).parent

# The attribute set that produced the polygon recorded in EXPECTED_RADAR.
ATTRIBUTES = {
    "screening": 5, "gettingOpen": 12, "passing": 14, "puckhandling": 14,
    "shootingAccuracy": 13, "shootingRange": 11, "offensiveRead": 14, "checking": 10,
    "hitting": 5, "positioning": 14, "stickchecking": 14, "shotBlocking": 11,
    "faceoffs": 5, "defensiveRead": 14, "acceleration": 15, "agility": 15,
    "balance": 13, "speed": 15, "stamina": 15, "strength": 14, "fighting": 5,
    "aggression": 5, "bravery": 10, "determination": 15, "teamPlayer": 15,
    "leadership": 15, "temperament": 15, "professionalism": 15,
}

EXPECTED_RADAR = "338.0,45.5 370.7,67.1 370.7,104.9 338.0,109.0 308.8,102.9 302.9,65.8"


def load_template():
    return (HERE / "sig.template.svg").read_text(encoding="utf-8")


def load_data():
    return json.loads((HERE / "data.json").read_text(encoding="utf-8"))


def load_line():
    """The stat line for the phase data.json currently shows."""
    stats = load_data()["stats"]
    return stats[stats["phase"]]


def load_mark():
    return (HERE / "logo.svg").read_text(encoding="utf-8")


def load_body():
    """The crest body as validate() sees it: fetched, trimmed, ready to splice."""
    return build.mark_geometry(load_mark())[0]


def render_current():
    return build.build(load_template(), load_data(), load_mark())


# A crest small enough to read in a failure message, shaped like the real ones:
# a nested <svg> with its own viewBox, fills carried in style attributes, and a
# band of lettering that presentation rules are expected to drop.
STUB_MARK = (
    '<svg viewBox="0 0 100 100" id="Stub_Club" xmlns="http://www.w3.org/2000/svg">'
    '<path style="fill:#0bd3d3" d="M10 5 L90 5 L90 60 L10 60 Z"/>'
    '<path style="fill:#f499c2" d="M20 20 C30 10 70 10 80 20 L80 40 L20 40 Z"/>'
    '<path style="fill:#fff" d="M15 70 L85 70 L85 88 L15 88 Z"/>'
    "</svg>"
)


class RoundingTests(unittest.TestCase):
    def test_rounds_half_away_from_zero(self):
        # PHYSICAL 8.5 puts a radar vertex at exactly 100.95. Banker's rounding
        # would give 100.9 and silently shift the polygon off the design.
        self.assertEqual(build.round1(100.95), 101.0)
        self.assertEqual(build.round1(57.75), 57.8)

    def test_formats_to_one_decimal(self):
        self.assertEqual(build.fmt1(253.89), "253.9")
        self.assertEqual(build.fmt1(338), "338.0")


class RadarTests(unittest.TestCase):
    def test_reproduces_the_known_polygon(self):
        points = build.radar_points(ATTRIBUTES)
        rendered = " ".join(f"{build.fmt1(x)},{build.fmt1(y)}" for x, y in points)
        self.assertEqual(rendered, EXPECTED_RADAR)

    def test_full_ratings_reach_the_outer_ring(self):
        maxed = {name: 20 for name in ATTRIBUTES}
        top_x, top_y = build.radar_points(maxed)[0]
        self.assertAlmostEqual(top_x, 338.0, places=4)
        self.assertAlmostEqual(top_y, 86.0 - 54.0, places=4)

    def test_missing_attribute_is_named(self):
        incomplete = {k: v for k, v in ATTRIBUTES.items() if k != "agility"}
        with self.assertRaises(build.BuildError) as caught:
            build.radar_points(incomplete)
        self.assertIn("agility", str(caught.exception))


class BarGeometryTests(unittest.TestCase):
    """The bar is the left edge: 200px is 2000 TPE, so 10 TPE per pixel."""

    def test_derives_heights_from_tpe(self):
        bar = build.bar_geometry(819, 425)
        self.assertEqual(bar["TPE_TOTAL_H"], "81.9")
        self.assertEqual(bar["TPE_APPLIED_H"], "42.5")

    def test_fills_stand_on_the_bottom_edge(self):
        bar = build.bar_geometry(819, 425)
        self.assertEqual(bar["TPE_TOTAL_Y"], "118.1")
        self.assertEqual(bar["TPE_APPLIED_Y"], "157.5")

    def test_head_tracks_the_total_not_the_applied(self):
        self.assertEqual(build.bar_geometry(1000, 100)["TPE_HEAD_Y"], "100.0")

    def test_labels_sit_against_their_zone_edges(self):
        bar = build.bar_geometry(819, 425)
        self.assertEqual(bar["TPE_APPLIED_LABEL"], "425")
        self.assertEqual(bar["TPE_APPLIED_LABEL_Y"], "163.5")  # 157.5 + 6 padding, reading down
        self.assertEqual(bar["TPE_TOTAL_LABEL"], "819 TPE")
        self.assertEqual(bar["TPE_TOTAL_LABEL_Y"], "112.1")  # 118.1 - 6 padding, reading up
        self.assertEqual(bar["TPE_TOTAL_ANCHOR"], "start")

    def test_short_applied_zone_evicts_its_label(self):
        # 40 applied TPE is a 4px zone, too small to hold "40". It joins the total.
        bar = build.bar_geometry(300, 40)
        self.assertEqual(bar["TPE_APPLIED_LABEL"], "")
        self.assertIn("40 APPLIED", bar["TPE_TOTAL_LABEL"])
        self.assertIn("300 TPE", bar["TPE_TOTAL_LABEL"])

    def test_a_full_bar_moves_the_total_inside_the_fill(self):
        """At 1950 TPE the head is 5px from the top: no room above it for the label."""
        bar = build.bar_geometry(1950, 1900)
        self.assertEqual(bar["TPE_TOTAL_ANCHOR"], "end")
        self.assertEqual(bar["TPE_TOTAL_INK"], "tpeOn")
        self.assertEqual(bar["TPE_APPLIED_LABEL"], "")

    def test_every_total_and_applied_split_places_its_labels_on_canvas(self):
        """Sweeps the whole range, including a big total with little applied."""
        for total in range(0, 2001, 7):
            for applied in range(0, total + 1, 37):
                bar = build.bar_geometry(total, applied)
                svg = "".join(
                    f'<text class="tpeLbl" text-anchor="{anchor}" '
                    f'transform="translate(10.3 {y}) rotate(-90)">{text}</text>'
                    for anchor, y, text in (
                        ("end", bar["TPE_APPLIED_LABEL_Y"], bar["TPE_APPLIED_LABEL"]),
                        (bar["TPE_TOTAL_ANCHOR"], bar["TPE_TOTAL_LABEL_Y"], bar["TPE_TOTAL_LABEL"]),
                    )
                )
                self.assertEqual(build.check_labels_fit(svg), [], (total, applied))

    def test_rejects_applied_above_total(self):
        with self.assertRaises(build.BuildError):
            build.bar_geometry(400, 500)

    def test_rejects_total_past_the_bar_maximum(self):
        with self.assertRaises(build.BuildError):
            build.bar_geometry(2400, 1000)


class FormattingTests(unittest.TestCase):
    def test_parses_portal_height_form(self):
        self.assertEqual(build.format_height("6ft 1in"), "6\u20191\u201d")
        self.assertEqual(build.format_height("5ft 11in"), "5\u201911\u201d")

    def test_rejects_unfamiliar_height(self):
        with self.assertRaises(build.BuildError):
            build.format_height("185cm")

    def test_averages_time_on_ice_per_game(self):
        self.assertEqual(build.format_toi(96107, 66), "24:16")
        self.assertEqual(build.format_toi(9151, 66), "2:19")

    def test_pads_seconds(self):
        self.assertEqual(build.format_toi(1205, 5), "4:01")

    def test_zero_games_shows_zero_rather_than_failing(self):
        """A call-up before her first game still gets a signature."""
        self.assertEqual(build.format_toi(0, 0), "0:00")

    def items(self, **changes):
        return dict(build.counting_items(dict(load_line(), **changes)))

    def test_signs_plus_minus(self):
        self.assertEqual(self.items(plusMinus=-7)["+/-"], "-7")
        self.assertEqual(self.items(plusMinus=21)["+/-"], "+21")

    def test_shooting_percentage_survives_zero_shots(self):
        self.assertEqual(self.items(shotsOnGoal=0, goals=0)["S%"], "0.0")

    def test_takeaway_differential_is_signed(self):
        self.assertEqual(self.items(takeaways=81, giveaways=22)["TK-GV"], "+59")
        self.assertEqual(self.items(takeaways=9, giveaways=21)["TK-GV"], "-12")

    def test_takeaways_and_differential_recover_giveaways(self):
        """The ticker drops raw giveaways only because these two reconstruct them."""
        items = self.items()
        self.assertEqual(int(items["TK"]) - int(items["TK-GV"]), load_line()["giveaways"])

    def test_escapes_markup_in_api_text(self):
        self.assertEqual(build.esc('A&B <"x">'), "A&amp;B &lt;&quot;x&quot;&gt;")


class PhaseTests(unittest.TestCase):
    """The ticker and its label follow whichever phase fetch.py chose."""

    # Fixed rather than read from data.json, which carries these only while the
    # regular season is the phase on show.
    ADVANCED = {"CFPct": 55.3, "FFPct": 55.9, "PDO": 99.5,
                "GF60": 4.9, "GA60": 3.9, "SF60": 38.3, "SA60": 29.8}

    def data_in(self, phase, advanced=False, **changes):
        committed = load_data()
        line = {k: v for k, v in load_line().items() if k != "advanced"}
        line.update(changes)
        if advanced:
            line["advanced"] = self.ADVANCED
        stats = {"season": 92, "team": "TBB", "league": "SHL", "phase": phase, phase: line}
        return {**committed, "stats": stats}

    def build(self, data):
        return build.build(load_template(), data, load_mark())

    def test_each_phase_names_itself_with_the_season(self):
        for phase, label in (("preseason", "S92 PRE-SEASON"), ("regular", "S92 REGULAR SEASON"),
                             ("playoffs", "S92 PLAYOFFS")):
            self.assertIn(f">{label}</text>", self.build(self.data_in(phase, phase == "regular")))

    def test_possession_and_rate_metrics_show_only_with_regular_season(self):
        """PDO over four games is luck, not talent."""
        self.assertIn(">PDO<", self.build(self.data_in("regular", advanced=True)))
        for phase in ("preseason", "playoffs"):
            self.assertNotIn(">PDO<", self.build(self.data_in(phase)))

    def test_an_unplayed_season_still_builds(self):
        zeroes = {field: 0 for field in fetch.PHASE_FIELDS}
        self.assertIn(">0:00</tspan>", self.build(self.data_in("regular", **zeroes)))

    def test_rejects_an_unknown_phase(self):
        with self.assertRaises(build.BuildError):
            build.season_label({"season": 92, "phase": "allstar", "allstar": {}})

    def test_rejects_a_phase_with_no_figures(self):
        with self.assertRaises(build.BuildError):
            build.season_label({"season": 92, "phase": "playoffs"})


class TickerTests(unittest.TestCase):
    def items(self):
        return [(label, value, "tk-val") for label, value in build.counting_items(load_line())]

    def test_second_copy_starts_exactly_one_loop_later(self):
        markup, loop = build.ticker_markup(self.items())
        xs = [float(x) for x in re.findall(r'<text x="([0-9.]+)"', markup)]
        half = len(xs) // 2
        for first, second in zip(xs[:half], xs[half:]):
            self.assertAlmostEqual(second - first, loop, delta=0.11)

    def test_loop_css_matches_the_laid_out_strip(self):
        svg = render_current()
        tokens = build.ticker_tokens(load_data()["stats"], load_data()["player"])
        self.assertIn(f"translateX(-{tokens['TICKER_LOOP']}px)", svg)
        self.assertIn(f"animation:run {tokens['TICKER_SECONDS']}s linear infinite", svg)

    def test_pace_is_constant_however_long_the_strip(self):
        tokens = build.ticker_tokens(load_data()["stats"], load_data()["player"])
        speed = float(tokens["TICKER_LOOP"]) / float(tokens["TICKER_SECONDS"])
        self.assertAlmostEqual(speed, build.TICKER_SPEED, places=1)

    def test_a_strip_narrower_than_the_canvas_is_refused(self):
        """The loop would show an empty gap before the second copy arrives."""
        with self.assertRaises(build.BuildError):
            build.ticker_markup([("GP", "1", "tk-val")])

    def test_the_draft_class_closes_the_strip(self):
        tokens = build.ticker_tokens(load_data()["stats"], load_data()["player"])
        self.assertIn(f'>S{load_data()["player"]["draftSeason"]}</tspan>', tokens["TICKER_ITEMS"])


class HometownTests(unittest.TestCase):
    def test_switzerland_gets_its_flag(self):
        tokens = build.hometown_tokens("Zug, Switzerland")
        self.assertIn("#d52b1e", tokens["HOME_FLAG"])
        self.assertEqual(tokens["HOME_X"], "52")

    def test_an_unlisted_country_shows_no_flag_and_closes_the_gap(self):
        tokens = build.hometown_tokens("Oslo, Norway")
        self.assertEqual(tokens["HOME_FLAG"], "")
        self.assertEqual(tokens["HOME_X"], "39")


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.template = load_template()
        self.body = load_body()
        self.svg = render_current()
        tokens = build.build_tokens(load_data())
        self.generated = tokens["TICKER_ITEMS"] + tokens["HOME_FLAG"]

    def validate(self, svg):
        return build.validate(svg, self.template, self.body, self.generated)

    def test_a_clean_build_validates(self):
        self.assertEqual(self.validate(self.svg), [])

    def test_output_parses_as_xml(self):
        import xml.etree.ElementTree as ElementTree
        ElementTree.fromstring(self.svg)  # raises on failure

    def test_catches_malformed_xml(self):
        errors = self.validate(self.svg.replace("</svg>", ""))
        self.assertTrue(any("well-formed XML" in e for e in errors), errors)

    def test_no_tokens_remain(self):
        self.assertNotIn("{{", self.svg)

    def test_catches_a_leftover_token(self):
        broken = self.svg.replace('<g class="tpe">', '{{FORGOTTEN}}<g class="tpe">')
        self.assertNotEqual(broken, self.svg, "mutation did not apply")
        errors = self.validate(broken)
        self.assertTrue(any("unsubstituted tokens" in e for e in errors), errors)

    def test_render_refuses_a_token_nothing_supplies(self):
        with self.assertRaises(build.BuildError) as caught:
            build.render("<svg>{{NOT_A_REAL_TOKEN}}</svg>", {"NAME": "x"})
        self.assertIn("NOT_A_REAL_TOKEN", str(caught.exception))

    def test_motion_blocks_survive(self):
        for required, _ in build.REQUIRED_CSS:
            self.assertIn(required, self.svg)

    def test_the_palette_does_not_follow_the_reader(self):
        """Fixed dark on purpose, not an oversight.

        prefers-color-scheme reports the reader's OS, never the theme of the
        page the signature is posted on, and an SVG embedded through [img] can
        never learn the latter: it renders isolated, so page CSS does not
        inherit in, scripts do not run, and blend modes composite against the
        SVG's own canvas.
        """
        self.assertNotIn("@media (prefers-color-scheme", self.svg)
        self.assertIn("--accent:#0ad2d2", self.svg)

    def test_catches_a_lost_reduced_motion_block(self):
        broken = self.svg.replace("@media (prefers-reduced-motion: reduce)", "@media print")
        errors = self.validate(broken)
        self.assertTrue(any("reduced motion" in e for e in errors), errors)

    def test_logo_survives(self):
        self.assertEqual(build.check_logo(self.svg, self.body), [])

    def test_catches_an_eaten_logo(self):
        broken = re.sub(r'\sd="[^"]+"', ' d="M0,0"', self.svg)
        errors = self.validate(broken)
        self.assertTrue(any("club mark was eaten" in e for e in errors), errors)

    def test_output_size_is_sane(self):
        size = len(self.svg.encode("utf-8"))
        self.assertGreater(size, build.MIN_OUTPUT_BYTES)

    def test_catches_a_collapsed_output(self):
        errors = self.validate("<svg></svg>")
        self.assertTrue(any("below the" in e for e in errors), errors)

    def test_bar_fills_stand_on_the_bottom_edge(self):
        self.assertEqual(build.check_bar_geometry(self.svg), [])

    def test_catches_a_fill_floating_off_the_bottom(self):
        tpe = load_data()["player"]["totalTPE"]
        height = build.fmt1(tpe / 10)
        broken = self.svg.replace(f'height="{height}" fill="var(--accent2)"', 'height="50.0" fill="var(--accent2)"')
        self.assertNotEqual(broken, self.svg, "mutation did not apply")
        errors = build.check_bar_geometry(broken)
        self.assertTrue(any("tpeTotal" in e and "bottom edge" in e for e in errors), errors)

    def test_bar_labels_stay_on_canvas(self):
        self.assertEqual(build.check_labels_fit(self.svg), [])

    def label(self, anchor, y, text):
        return (f'<text class="tpeLbl tpeInk" text-anchor="{anchor}" '
                f'transform="translate(10.3 {y}) rotate(-90)">{text}</text>')

    def test_catches_a_label_running_off_the_top(self):
        svg = self.label("start", "20.0", "1169 TPE") + self.label("end", "150.0", "")
        errors = build.check_labels_fit(svg)
        self.assertTrue(any("above the canvas" in e for e in errors), errors)

    def test_catches_a_label_running_off_the_bottom(self):
        svg = self.label("end", "180.0", "1169 TPE") + self.label("end", "150.0", "")
        errors = build.check_labels_fit(svg)
        self.assertTrue(any("below the canvas" in e for e in errors), errors)

    def test_build_raises_rather_than_returning_bad_markup(self):
        gutted = self.template.replace("@media (prefers-reduced-motion: reduce)", "@media print")
        with self.assertRaises(build.BuildError):
            build.build(gutted, load_data(), load_mark())


class CommittedOutputTests(unittest.TestCase):
    def test_leyla_svg_matches_a_fresh_build(self):
        """leyla.svg is generated. If this fails, someone hand-edited it."""
        committed = (HERE / "leyla.svg").read_text(encoding="utf-8")
        self.assertEqual(
            committed,
            render_current(),
            "leyla.svg differs from a build of the committed template and data. "
            "Re-run build.py; do not edit leyla.svg by hand.",
        )


class FetchShapeTests(unittest.TestCase):
    def player_payload(self, **overrides):
        record = {
            "name": "Leyla Egli", "position": "Right Defense", "handedness": "Right",
            "height": "6ft 1in", "weight": 178, "birthplace": "Zug, Switzerland",
            "jerseyNumber": 76, "draftSeason": 87, "totalTPE": 819, "appliedTPE": 425,
            "bankedTPE": 394, "currentLeague": "SMJHL", "currentTeamID": 7,
            "attributes": dict(ATTRIBUTES),
            "indexRecords": [{"leagueID": 1, "indexID": 3192, "startSeason": 86}],
        }
        record.update(overrides)
        return [record]

    def test_accepts_a_well_formed_payload(self):
        with mock.patch.object(fetch, "get_json", return_value=self.player_payload()):
            player = fetch.fetch_player()
        self.assertEqual(player["totalTPE"], 819)

    def test_rejects_more_than_one_record(self):
        doubled = self.player_payload() * 2
        with mock.patch.object(fetch, "get_json", return_value=doubled):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_player()
        self.assertIn("want exactly 1", str(caught.exception))

    def test_rejects_an_empty_response(self):
        with mock.patch.object(fetch, "get_json", return_value=[]):
            with self.assertRaises(fetch.ShapeError):
                fetch.fetch_player()

    def test_names_every_missing_field_at_once(self):
        payload = self.player_payload()
        del payload[0]["totalTPE"]
        del payload[0]["birthplace"]
        with mock.patch.object(fetch, "get_json", return_value=payload):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_player()
        message = str(caught.exception)
        self.assertIn("totalTPE", message)
        self.assertIn("birthplace", message)

    def test_rejects_a_string_where_a_number_belongs(self):
        with mock.patch.object(fetch, "get_json", return_value=self.player_payload(totalTPE="819")):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_player()
        self.assertIn("totalTPE", str(caught.exception))

    def test_rejects_a_dropped_attribute(self):
        payload = self.player_payload()
        del payload[0]["attributes"]["speed"]
        with mock.patch.object(fetch, "get_json", return_value=payload):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_player()
        self.assertIn("speed", str(caught.exception))

    def test_rejects_an_attribute_out_of_range(self):
        payload = self.player_payload()
        payload[0]["attributes"]["speed"] = 44
        with mock.patch.object(fetch, "get_json", return_value=payload):
            with self.assertRaises(fetch.ShapeError):
                fetch.fetch_player()

    def test_rejects_an_unknown_league(self):
        payload = self.player_payload(currentLeague="ECHL")
        with mock.patch.object(fetch, "get_json", return_value=payload):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_player()
        self.assertIn("ECHL", str(caught.exception))

    def test_prefers_the_current_league(self):
        player = self.player_payload()[0]
        player["indexRecords"] = [
            {"leagueID": 3, "indexID": 1407}, {"leagueID": 1, "indexID": 3192},
        ]
        self.assertEqual(fetch.find_stats_source(player), ("SMJHL", 1, 3192))

    def test_falls_back_when_the_new_league_has_no_record_yet(self):
        """A call-up joins a club before the index knows she is in that league."""
        player = self.player_payload(currentLeague="SHL", currentTeamID=6)[0]
        player["indexRecords"] = [
            {"leagueID": 1, "indexID": 3192}, {"leagueID": 2, "indexID": 1579},
        ]
        with mock.patch.object(fetch, "get_json", return_value=[{"PlayerID": 1, "Name": "Someone"}]):
            self.assertEqual(fetch.find_stats_source(player), ("SMJHL", 1, 3192))

    def test_finds_the_new_league_in_the_index_before_the_portal_links_it(self):
        """S90: the index had her as SHL 5886 while the portal still listed only SMJHL."""
        player = self.player_payload(currentLeague="SHL", currentTeamID=6)[0]
        roster = [{"PlayerID": 3245, "Name": "Emil Egli"}, {"PlayerID": 5886, "Name": "Leyla Egli"}]
        with mock.patch.object(fetch, "get_json", return_value=roster) as called:
            self.assertEqual(fetch.find_stats_source(player), ("SHL", 0, 5886))
        self.assertIn("playerSearch?league=0", called.call_args.args[0])

    def test_an_ambiguous_name_is_not_trusted(self):
        player = self.player_payload(currentLeague="SHL", currentTeamID=6)[0]
        roster = [{"PlayerID": 5886, "Name": "Leyla Egli"}, {"PlayerID": 9999, "Name": "Leyla Egli"}]
        with mock.patch.object(fetch, "get_json", return_value=roster):
            self.assertEqual(fetch.find_stats_source(player), ("SMJHL", 1, 3192))

    def test_a_linked_record_skips_the_search(self):
        player = self.player_payload()[0]
        with mock.patch.object(fetch, "get_json") as called:
            fetch.find_stats_source(player)
        called.assert_not_called()

    def test_the_new_league_wins_the_moment_it_has_a_record(self):
        player = self.player_payload(currentLeague="SHL", currentTeamID=6)[0]
        player["indexRecords"] = [
            {"leagueID": 1, "indexID": 3192}, {"leagueID": 0, "indexID": 4100},
        ]
        self.assertEqual(fetch.find_stats_source(player), ("SHL", 0, 4100))

    def test_a_national_side_never_stands_in_for_a_club_season(self):
        player = self.player_payload(currentLeague="SHL", currentTeamID=6)[0]
        player["indexRecords"] = [{"leagueID": 2, "indexID": 1579}]
        with mock.patch.object(fetch, "get_json", return_value=[]), self.assertRaises(fetch.ShapeError) as caught:
            fetch.find_stats_source(player)
        self.assertIn("club league", str(caught.exception))

    def test_reads_the_single_team_endpoint(self):
        team = {"id": 7, "name": "Detroit Falcons", "abbreviation": "DET"}
        with mock.patch.object(fetch, "get_json", return_value=team):
            self.assertEqual(fetch.fetch_team(7, 1)["name"], "Detroit Falcons")

    def test_rejects_a_team_that_is_not_the_one_asked_for(self):
        team = {"id": 4, "name": "Anchorage Armada", "abbreviation": "ANC"}
        with mock.patch.object(fetch, "get_json", return_value=team):
            with self.assertRaises(fetch.ShapeError) as caught:
                fetch.fetch_team(7, 1)
        self.assertIn("got 4", str(caught.exception))

    def stats_payload(self, **overrides):
        record = {
            "season": 89, "team": "DET", "gamesPlayed": 66, "goals": 11, "assists": 51, "points": 62,
            "plusMinus": 21, "pim": 50, "hits": 129, "shotsBlocked": 86, "takeaways": 81,
            "giveaways": 22, "shotsOnGoal": 157, "timeOnIce": 96107, "ppPoints": 19,
            "shPoints": 3, "ppTimeOnIce": 9313, "shTimeOnIce": 9151,
            "advancedStats": {"CFPct": 55.3, "FFPct": 55.9, "PDO": 99.5,
                              "GF60": 4.9, "GA60": 3.9, "SF60": 38.3, "SA60": 29.8},
        }
        record.update(overrides)
        return record

    def fetch_with(self, regular, playoffs, preseason=()):
        """fetch_stats asks the index for each phase in season order."""
        with mock.patch.object(fetch, "get_json", side_effect=[list(preseason), regular, playoffs]):
            return fetch.fetch_stats(3192, 1)

    def test_takes_the_newest_played_season(self):
        stats = self.fetch_with(
            [self.stats_payload(season=88), self.stats_payload(season=89)], []
        )
        self.assertEqual(stats["season"], 89)
        self.assertEqual(stats["phase"], "regular")

    def test_only_the_shown_phase_is_kept(self):
        stats = self.fetch_with([self.stats_payload(season=89)], [])
        self.assertIn("regular", stats)
        self.assertNotIn("playoffs", stats)
        self.assertNotIn("preseason", stats)

    def test_playoffs_take_over_from_game_one(self):
        stats = self.fetch_with(
            [self.stats_payload(season=89)],
            [self.stats_payload(season=89, gamesPlayed=1, points=1)],
        )
        self.assertEqual(stats["phase"], "playoffs")
        self.assertEqual(stats["playoffs"]["gamesPlayed"], 1)
        self.assertNotIn("regular", stats)

    def test_playoffs_with_no_games_do_not_take_over(self):
        """Between the regular season ending and game one, the regular season stays."""
        stats = self.fetch_with(
            [self.stats_payload(season=89)], [self.stats_payload(season=89, gamesPlayed=0)]
        )
        self.assertEqual(stats["phase"], "regular")

    def test_a_run_survives_the_offseason(self):
        """Nothing newer has been played, so S89's run stays on the sig."""
        stats = self.fetch_with(
            [self.stats_payload(season=89), self.stats_payload(season=90, gamesPlayed=0)],
            [self.stats_payload(season=89, gamesPlayed=4)],
        )
        self.assertEqual((stats["season"], stats["phase"]), (89, "playoffs"))

    def test_a_missed_postseason_keeps_the_regular_season(self):
        stats = self.fetch_with(
            [self.stats_payload(season=89)], [self.stats_payload(season=88, gamesPlayed=21)]
        )
        self.assertEqual((stats["season"], stats["phase"]), (89, "regular"))

    def test_preseason_takes_over_once_the_new_season_starts(self):
        stats = self.fetch_with(
            [self.stats_payload(season=89)],
            [self.stats_payload(season=89, gamesPlayed=4)],
            preseason=[self.stats_payload(season=90, gamesPlayed=2)],
        )
        self.assertEqual((stats["season"], stats["phase"]), (90, "preseason"))

    def test_the_first_regular_season_game_ends_the_preseason(self):
        stats = self.fetch_with(
            [self.stats_payload(season=90, gamesPlayed=1)],
            [],
            preseason=[self.stats_payload(season=90, gamesPlayed=7)],
        )
        self.assertEqual((stats["season"], stats["phase"]), (90, "regular"))

    def test_advanced_metrics_are_kept_for_the_regular_season_only(self):
        regular = self.fetch_with([self.stats_payload(season=89)], [])
        self.assertIn("advanced", regular["regular"])
        playoffs = self.fetch_with(
            [self.stats_payload(season=89)], [self.stats_payload(season=89, gamesPlayed=4)]
        )
        self.assertNotIn("advanced", playoffs["playoffs"])

    def test_rejects_missing_advanced_stats(self):
        with self.assertRaises(fetch.ShapeError) as caught:
            self.fetch_with([self.stats_payload(advancedStats={"CFPct": 55.3})], [])
        self.assertIn("PDO", str(caught.exception))

    def test_a_playoff_line_needs_no_advanced_stats(self):
        stats = self.fetch_with(
            [self.stats_payload(season=89)],
            [self.stats_payload(season=89, gamesPlayed=4, advancedStats=None)],
        )
        self.assertEqual(stats["phase"], "playoffs")

    def test_an_unplayed_record_still_names_the_season(self):
        stats = self.fetch_with([self.stats_payload(season=90, gamesPlayed=0)], [])
        self.assertEqual((stats["season"], stats["phase"]), (90, "regular"))

    def test_an_unplayed_record_needs_no_advanced_stats(self):
        stats = self.fetch_with(
            [self.stats_payload(season=90, gamesPlayed=0, advancedStats=None)], []
        )
        self.assertNotIn("advanced", stats["regular"])

    def test_rejects_an_empty_stats_response(self):
        with self.assertRaises(fetch.ShapeError):
            self.fetch_with([], [])

    def test_every_phase_is_requested_by_its_full_name(self):
        with mock.patch.object(
            fetch, "get_json", side_effect=[[], [self.stats_payload(season=89)], []]
        ) as called:
            fetch.fetch_stats(3192, 1)
        phases = [call.args[0].rsplit("type=", 1)[-1] for call in called.call_args_list]
        self.assertEqual(phases, [fetch.PRESEASON, fetch.REGULAR, fetch.PLAYOFFS])


class ClubMarkTests(unittest.TestCase):
    """The crest is fetched markup, so the build has to reason about it."""

    def test_reads_the_viewbox_and_body(self):
        name, view_box, body = build.read_mark(STUB_MARK)
        self.assertEqual(name, "Stub_Club")
        self.assertEqual(view_box, [0.0, 0.0, 100.0, 100.0])
        self.assertIn("<path", body)
        self.assertNotIn("<svg", body)

    def test_rejects_a_mark_without_a_viewbox(self):
        with self.assertRaises(build.BuildError) as caught:
            build.read_mark('<svg id="X"><path d="M0 0 L1 1"/></svg>')
        self.assertIn("viewBox", str(caught.exception))

    def test_rejects_markup_that_is_not_an_svg(self):
        with self.assertRaises(build.BuildError):
            build.read_mark("not markup at all")

    def placement(self, markup):
        _, tokens = build.mark_geometry(markup)
        match = re.search(r"translate\(([-\d.]+),([-\d.]+)\) scale\(([\d.]+)\)",
                          tokens["MARK_TRANSFORM"])
        return (float(g) for g in match.groups())

    def test_the_mark_is_centred_in_its_column(self):
        dx, dy, scale = self.placement(load_mark())
        _, view_box, _ = build.read_mark(load_mark())
        self.assertAlmostEqual(dx + view_box[2] * scale / 2, build.MARK_CENTRE_X, places=1)
        self.assertAlmostEqual(dy + view_box[3] * scale / 2, build.MARK_CENTRE_Y, places=1)

    def test_the_mark_is_fitted_by_its_longer_side(self):
        _, _, scale = self.placement(load_mark())
        _, view_box, _ = build.read_mark(load_mark())
        box = build.MARK_PRESENTATION["Tampa_Bay"]["box"]
        self.assertAlmostEqual(max(view_box[2], view_box[3]) * scale, box, places=1)

    def test_an_unlisted_club_falls_back_to_the_default_size(self):
        _, _, scale = self.placement(STUB_MARK)
        self.assertAlmostEqual(100.0 * scale, build.DEFAULT_PRESENTATION["box"], places=1)

    def test_the_whole_lockup_reaches_the_output(self):
        """Nothing is trimmed now: the wordmark IS the club name on the card."""
        svg = render_current()
        body = load_body()
        self.assertEqual(build.check_logo(svg, body), [])
        self.assertEqual(body.count("<path"), build.read_mark(load_mark())[2].count("<path"))

    def test_a_missing_marker_is_caught(self):
        with self.assertRaises(build.BuildError):
            build.splice_mark("<svg></svg>", "<path/>")

    def test_an_eaten_crest_is_caught(self):
        self.assertTrue(build.check_logo("<svg></svg>", load_body()))

    def test_the_card_does_not_repeat_the_club_name(self):
        """The lockup carries its own wordmark; a text copy said it twice."""
        svg = render_current()
        self.assertNotIn('class="team"', svg)

    def test_the_club_is_still_in_the_accessible_name(self):
        svg = render_current()
        label = re.search(r'aria-label="([^"]*)"', svg).group(1)
        self.assertIn(load_data()["team"]["name"], label)
        self.assertIn(load_data()["player"]["currentLeague"], label)


class DataFileTests(unittest.TestCase):
    def test_data_json_is_byte_stable(self):
        """An unchanged API must produce an unchanged file, or the cron commits daily."""
        raw = (HERE / "data.json").read_text(encoding="utf-8")
        rewritten = json.dumps(json.loads(raw), indent=2, sort_keys=True) + "\n"
        self.assertEqual(raw, rewritten)

    def test_data_json_carries_every_attribute(self):
        self.assertEqual(set(load_data()["attributes"]), set(fetch.ATTRIBUTES))

    def test_stats_carry_exactly_the_phase_they_show(self):
        stats = load_data()["stats"]
        self.assertIn(stats["phase"], fetch.PHASE_ORDER)
        self.assertGreaterEqual(set(stats[stats["phase"]]), set(fetch.PHASE_FIELDS))
        others = set(fetch.PHASE_ORDER) - {stats["phase"]}
        self.assertFalse(others & set(stats), "only the shown phase belongs in data.json")
        # Advanced metrics are regular-season only, by design.
        self.assertEqual("advanced" in stats[stats["phase"]], stats["phase"] == fetch.REGULAR)


if __name__ == "__main__":
    unittest.main(verbosity=2)
