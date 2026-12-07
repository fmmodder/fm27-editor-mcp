#!/usr/bin/env python3
"""Declarative pyramid + entity compiler for FM27 editor XML.

Compiles a nation bundle directory containing:
  - pyramid.json   declarative league tiers, regional sub-divisions, pro/rel,
                   cups, reserve leagues, dates, prize/TV curves
  - cities.csv     optional city creations/updates
  - stadiums.csv   optional stadium creations/updates
  - comps.csv      optional extra competition creations/updates
  - clubs.csv      optional club creations/updates

into a single FM27 importable XML carrying BOTH `<record id="rule_group">` +
`<list id="files">` AND `<list id="db_changes">`. Any new league/regional
division in `pyramid.json` is automatically minted as a real named comp (table 25)
in `db_changes` via DbChangesCompiler before being referenced in `league_comps`,
`division_levels`, or club `Cdvi` fields.

Usage:
    python3 tools/pyramid_compiler.py compile examples/new_caledonia/pyramid.json -o out.xml
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db_changes_compiler as dcc  # noqa: E402
import db_index  # noqa: E402
import fmf_tree  # noqa: E402
import schema_cache  # noqa: E402
from fm27_editor_mcp import paths  # noqa: E402

MONTH_TOKENS = {
    1: "jan", 2: "feb", 3: "mar", 4: "apr", 5: "may", 6: "jun",
    7: "jul", 8: "aug", 9: "sep", 10: "oct", 11: "nov", 12: "dec",
}
MONTH_NUMS = {v: k for k, v in MONTH_TOKENS.items()}

DEFAULT_REFERENCE = None


def _check_season_update_day(
    day: int,
    month: str | int,
    season_end: dt.date | None = None,
) -> tuple[int, str]:
    if isinstance(month, int) or (isinstance(month, str) and month.isdigit()):
        m_num = int(month)
    else:
        m_num = MONTH_NUMS[str(month).strip().lower()[:3]]
    if m_num not in MONTH_TOKENS:
        raise ValueError(f"invalid month: {month!r}")
    if season_end is not None:
        lo = season_end - dt.timedelta(days=2)
        hi = season_end + dt.timedelta(days=35)
        cand_years = {lo.year, hi.year}
        if not any(lo <= dt.date(y, m_num, day) <= hi for y in cand_years):
            raise ValueError(
                f"season_update_day {day} {MONTH_TOKENS[m_num]} outside FM27 post-season window "
                f"{lo.isoformat()} – {hi.isoformat()}"
            )
    else:
        probe = dt.date(2026, m_num, day)
        lo, hi = dt.date(2026, 5, 20), dt.date(2026, 8, 20)
        if not (lo <= probe <= hi):
            raise ValueError(
                f"season_update_day {probe.isoformat()} outside FM27 window 20 May – 20 Aug"
            )
    return day, MONTH_TOKENS[m_num]


def _date_attrs(d: dict | str) -> tuple[int, int, int]:
    if isinstance(d, str):
        parsed = dt.date.fromisoformat(d)
        return parsed.day, parsed.month, parsed.year
    m = d["month"]
    m_num = int(m) if (isinstance(m, int) or str(m).isdigit()) else MONTH_NUMS[str(m).strip().lower()[:3]]
    return int(d["day"]), m_num, int(d["year"])


# League stages (divisions + U20 leagues); user: 5 subs from 11 on the bench, 3 stoppages. Cups and the
# Lower Division regional groups keep their own rules.
LEAGUE_STAGE_SUBS = "five_from_eleven_max_three_stoppages"


def _render_prize_money(prizes: list[int], currency: int = 24) -> str:
    if not prizes:
        return '\t\t\t\t<list id="prize_money"/>'
    rows = []
    for pos, cash in enumerate(prizes, start=1):
        rows.append(
            "\t\t\t\t\t<record>\n"
            f'\t\t\t\t\t\t<integer id="position" value="{pos}"/>\n'
            f'\t\t\t\t\t\t<integer id="cash" value="{int(cash)}"/>\n'
            f'\t\t\t\t\t\t<unsigned id="currency" value="{currency}"/>\n'
            "\t\t\t\t\t</record>"
        )
    return '\t\t\t\t<list id="prize_money">\n' + "\n".join(rows) + "\n\t\t\t\t</list>"


def _render_league_comp(
    tier: dict,
    comp_id: int,
    up_to: int | None,
    down_to: int | None,
    season_start: tuple[int, int, int],
    season_end: tuple[int, int, int],
    rng: random.Random,
    advanced_mode: bool = False,
) -> str:
    has_subs = False if advanced_mode else bool(tier.get("children"))
    min_t = int(tier["teams"])
    max_t = int(tier.get("max_teams", min_t))
    rounds = int(tier.get("rounds", 2))
    up = int(tier.get("promotion_places", 0))
    down = int(tier.get("relegation_places", 0))
    init_tv = float(tier.get("initial_tv_money", 0.0))
    day_tok = str(tier.get("match_day", "sat")).lower()
    kickoff = int(tier.get("kickoff", 1500))
    subs_rule = str(tier.get("subs_rules", "three_from_seven"))
    sd, sm, sy = season_start
    ed, em, ey = season_end
    use_rules = "active_comp" if advanced_mode else "not_in_game"

    lines = [
        "\t\t\t<record>",
        f'\t\t\t\t<unsigned id="competition" value="{comp_id}"/>',
        f'\t\t\t\t<string id="use_game_rules" value="{use_rules}"/>',
        f'\t\t\t\t<boolean id="has_sub_divisions" value="{"true" if has_subs else "false"}"/>',
        '\t\t\t\t<string id="type" value="league"/>',
        f'\t\t\t\t<integer id="minimum_number_teams" value="{min_t}"/>',
        f'\t\t\t\t<integer id="maximum_number_teams" value="{max_t}"/>',
    ]
    if advanced_mode:
        if up_to is not None:
            lines.append(f'\t\t\t\t<integer id="upper_division" value="{up_to}"/>')
        if down_to is not None:
            lines.append(f'\t\t\t\t<integer id="lower_division" value="{down_to}"/>')
    lines.extend([
        '\t\t\t\t<boolean id="use_specified_fixtures" value="false"/>',
        f'\t\t\t\t<integer id="number_rounds" value="{rounds}"/>',
        '\t\t\t\t<string id="priority" value="league_low"/>',
        '\t\t\t\t<integer id="promotion_places" value="{up}"/>'.format(up=up),
        f'\t\t\t\t<integer id="relegation_places" value="{down}"/>',
        '\t\t\t\t<boolean id="b_teams_cannot_be_promoted" value="false"/>',
        '\t\t\t\t<boolean id="c_teams_cannot_be_promoted" value="false"/>',
        _render_prize_money(tier.get("prize_money") or []),
    ])
    if not advanced_mode:
        lines.extend([
            '\t\t\t\t<record id="promotion">',
            f'\t\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            f'\t\t\t\t\t<integer id="number_places" value="{up}"/>',
        ])
        if up > 0 and up_to is not None:
            lines.extend(
                [
                    '\t\t\t\t\t<record id="competition">',
                    f'\t\t\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
                    f'\t\t\t\t\t\t<large id="competition" value="{up_to}"/>',
                    '\t\t\t\t\t</record>',
                ]
            )
        lines.append('\t\t\t\t</record>')

        lines.extend(
            [
                '\t\t\t\t<record id="relegation">',
                f'\t\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
                f'\t\t\t\t\t<integer id="number_places" value="{down}"/>',
            ]
        )
        if down > 0 and down_to is not None:
            lines.extend(
                [
                    '\t\t\t\t\t<record id="competition">',
                    f'\t\t\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
                    f'\t\t\t\t\t\t<large id="competition" value="{down_to}"/>',
                    '\t\t\t\t\t</record>',
                ]
            )
        lines.append('\t\t\t\t</record>')
    lines.extend(
        [
            '\t\t\t\t<boolean id="b_teams_cannot_be_promoted_if_main_team_is_2_divisions_above" value="false"/>',
            '\t\t\t\t<list id="sort_rules"/>',
            f'\t\t\t\t<real id="initial_tv_money" value="{init_tv:.6f}"/>',
            '\t\t\t\t<real id="parachute_money" value="0.000000"/>',
            f'\t\t\t\t<date id="start_date" day="{sd}" month="{sm}" year="{sy}" time="0"/>',
            f'\t\t\t\t<date id="end_date" day="{ed}" month="{em}" year="{ey}" time="0"/>',
            '\t\t\t\t<record id="match_days">',
            f'\t\t\t\t\t<string id="day_of_week" value="{day_tok}"/>',
            f'\t\t\t\t\t<integer id="time" value="{kickoff}"/>',
            '\t\t\t\t</record>',
            '\t\t\t\t<boolean id="can_play_on_xmas_day" value="false"/>',
            '\t\t\t\t<list id="tv_dates"/>',
            '\t\t\t\t<list id="league_fixtures"/>',
            '\t\t\t\t<list id="opening_league_fixtures"/>',
            '\t\t\t\t<list id="closing_league_fixtures"/>',
            f'\t\t\t\t<string id="subs_rules" value="{subs_rule}"/>',
            '\t\t\t\t<list id="match_fixture_rules"/>',
            '\t\t\t\t<list id="squad_fixture_rules"/>',
        ]
    )

    if has_subs:
        children = tier["children"]
        lines.append('\t\t\t\t<list id="child_competitions">')
        for ch in children:
            c_min = int(ch["teams"])
            c_max = int(ch.get("max_teams", c_min))
            lines.extend(
                [
                    '\t\t\t\t\t<record>',
                    f'\t\t\t\t\t\t<unsigned id="competition" value="{ch["_dbid"]}"/>',
                    '\t\t\t\t\t\t<string id="use_game_rules" value="not_in_game"/>',
                    '\t\t\t\t\t\t<string id="type" value="league"/>',
                    f'\t\t\t\t\t\t<integer id="minimum_number_teams" value="{c_min}"/>',
                    f'\t\t\t\t\t\t<integer id="maximum_number_teams" value="{c_max}"/>',
                    f'\t\t\t\t\t\t<integer id="number_rounds" value="{int(ch.get("rounds", rounds))}"/>',
                    '\t\t\t\t\t\t<integer id="promotion_places" value="0"/>',
                    '\t\t\t\t\t\t<integer id="relegation_places" value="0"/>',
                    '\t\t\t\t\t</record>',
                ]
            )
        lines.append('\t\t\t\t</list>')
        po = tier.get("top_playoff")
        if po:
            lines.extend(
                [
                    '\t\t\t\t<record id="top_playoff">',
                    '\t\t\t\t\t<string id="type" value="cup"/>',
                    f'\t\t\t\t\t<integer id="number_places" value="{int(po["number_places"])}"/>',
                    f'\t\t\t\t\t<integer id="promotion_places" value="{int(po["promotion_places"])}"/>',
                    f'\t\t\t\t\t<integer id="number_legs" value="{int(po.get("number_legs", 2))}"/>',
                    '\t\t\t\t</record>',
                ]
            )

    lines.append("\t\t\t</record>")
    return "\n".join(lines)


def _render_cup_comp(
    cup: dict,
    default_time: int = 1500,
    resolved_dbid: int | None = None,
    use_game_rules: str = "not_in_game",
) -> str:
    name = cup["name"]
    nteams = int(cup["teams"])
    rounds = cup.get("rounds") or []
    team_sources = cup.get("team_sources") or []
    comp_dbid = cup.get("dbid") or resolved_dbid
    lines = [
        "\t\t\t<record>",
        f'\t\t\t\t<string id="type" value={quoteattr(str(cup.get("type", "cup")))}/>',
        f'\t\t\t\t<string id="name" value={quoteattr(name)}/>',
    ]
    if comp_dbid:
        lines.append(f'\t\t\t\t<unsigned id="competition" value="{int(comp_dbid)}"/>')
    lines.extend([
        f'\t\t\t\t<integer id="number_teams" value="{nteams}"/>',
        f'\t\t\t\t<string id="use_game_rules" value="{use_game_rules}"/>',
        '\t\t\t\t<string id="format" value="cup"/>',
    ])
    if team_sources:
        lines.append('\t\t\t\t<list id="teams">')
        for ts in team_sources:
            lines.append("\t\t\t\t\t<record>")
            lines.append(f'\t\t\t\t\t\t<string id="id" value={quoteattr(str(ts["id"]))}/>')
            if ts.get("competition"):
                lines.append(f'\t\t\t\t\t\t<unsigned id="competition" value="{int(ts["competition"])}"/>')
            if ts.get("number_teams") is not None:
                lines.append(f'\t\t\t\t\t\t<integer id="number_teams" value="{int(ts["number_teams"])}"/>')
            lines.append("\t\t\t\t\t</record>")
        lines.append('\t\t\t\t</list>')
    else:
        lines.append('\t\t\t\t<list id="teams"/>')
    lines.extend([
        '\t\t\t\t<list id="requirements"/>',
        '\t\t\t\t<integer id="qualifying_rounds" value="0"/>',
    ])
    if rounds:
        lines.append('\t\t\t\t<list id="rounds">')
        for r in rounds:
            d, m, y = _date_attrs(r["date"])
            lines.extend(
                [
                    "\t\t\t\t\t<record>",
                    f'\t\t\t\t\t\t<integer id="number_matches" value="{int(r["matches"])}"/>',
                    f'\t\t\t\t\t\t<integer id="number_extra_teams" value="{int(r["extra_teams"])}"/>',
                    f'\t\t\t\t\t\t<date id="date" day="{d}" month="{m}" year="{y}" time="0"/>',
                    f'\t\t\t\t\t\t<integer id="time" value="{int(r.get("time", default_time))}"/>',
                    "\t\t\t\t\t</record>",
                ]
            )
        lines.append("\t\t\t\t</list>")
    else:
        lines.append('\t\t\t\t<list id="rounds"/>')
    lines.append("\t\t\t</record>")
    return "\n".join(lines)


def _render_active_comp_cup_stub(comp_dbid: int) -> str:
    return "\n".join([
        "\t\t\t<record>",
        f'\t\t\t\t<integer id="competition" value="{int(comp_dbid)}"/>',
        '\t\t\t\t<string id="use_game_rules" value="active_comp"/>',
        '\t\t\t\t<string id="type" value="cup"/>',
        '\t\t\t\t<list id="match_fixture_rules"/>',
        "\t\t\t</record>",
    ])


def _render_advanced_reserve_types() -> str:
    return "\n".join([
        '\t\t<record id="reserve_type_1">',
        '\t\t\t<unsigned id="id" value="1920169009"/>',
        '\t\t\t<string id="reserve_leagues" value="custom"/>',
        '\t\t\t<string id="type" value="u21"/>',
        '\t\t\t<list id="cup_comps"/>',
        '\t\t\t<list id="league_comps"/>',
        '\t\t</record>',
        '\t\t<record id="reserve_type_2">',
        '\t\t\t<unsigned id="id" value="1920169010"/>',
        '\t\t\t<string id="reserve_leagues" value="custom"/>',
        '\t\t\t<string id="type" value="u18"/>',
        '\t\t\t<list id="cup_comps"/>',
        '\t\t\t<list id="league_comps"/>',
        '\t\t</record>',
    ])



def _render_reserve_rules(rsrl_cfg: dict) -> str:
    bits = rsrl_cfg.get("reserve_teams", 2101)
    if isinstance(bits, list):
        flag_map = {
            "create_reserves": 1, "create_youth_u21_teams": 2, "create_b_teams": 4,
            "create_u19s": 8, "create_u21s": 16, "create_u18s": 32, "create_u20s": 64,
            "create_2_teams": 1024, "reserve_teams_use_main_team_stadium": 2048,
            "create_u23s": 4096, "create_u17s": 8192,
        }
        bits = sum(flag_map[b] if isinstance(b, str) else int(b) for b in bits)
    lines = [
        '\t\t<record id="rsrl">',
        f'\t\t\t<integer id="reserve_teams" value="{int(bits)}"/>',
        f'\t\t\t<string id="reserve_team_type" value={quoteattr(rsrl_cfg.get("reserve_team_type", "first_youth_team_disabled"))}/>',
        f'\t\t\t<string id="b_club_types" value={quoteattr(rsrl_cfg.get("b_club_types", "create_b_clubs"))}/>',
    ]
    for opt_k in ("u18_team_type", "u21_team_type", "u23_team_type", "u20_team_type", "u19_team_type", "u17_team_type"):
        if rsrl_cfg.get(opt_k):
            lines.append(f'\t\t\t<string id={quoteattr(opt_k)} value={quoteattr(str(rsrl_cfg[opt_k]))}/>')
    rleagues = rsrl_cfg.get("reserve_leagues") or []
    if rleagues:
        lines.append('\t\t\t<list id="reserve_leagues">')
        for rl in rleagues:
            lines.extend([
                '\t\t\t\t<record>',
                f'\t\t\t\t\t<string id="name" value={quoteattr(rl["name"])}/>',
                f'\t\t\t\t\t<string id="reserve_teams" value={quoteattr(rl["reserve_teams"])}/>',
                f'\t\t\t\t\t<string id="type" value={quoteattr(rl.get("type", "create_from_comp"))}/>',
            ])
            if rl.get("competition"):
                lines.append(f'\t\t\t\t\t<unsigned id="competition" value="{int(rl["competition"])}"/>')
            if rl.get("rsid"):
                lines.append(f'\t\t\t\t\t<unsigned id="rsid" value="{int(rl["rsid"])}"/>')
            if rl.get("number_teams") is not None:
                nt = int(rl["number_teams"])
                lines.append(f'\t\t\t\t\t<integer id="number_teams" value="{nt}"/>')
                lines.append(f'\t\t\t\t\t<integer id="minimum_number_teams" value="{int(rl.get("minimum_number_teams", nt))}"/>')
                lines.append(f'\t\t\t\t\t<integer id="maximum_number_teams" value="{int(rl.get("maximum_number_teams", nt))}"/>')
            lines.append(f'\t\t\t\t\t<integer id="number_rounds" value="{int(rl.get("number_rounds", 2))}"/>')
            sd = rl.get("start_date", {"day": 1, "month": "dec"})
            ed = rl.get("end_date", {"day": 31, "month": "oct"})
            lines.extend([
                '\t\t\t\t\t<record id="start_date">',
                f'\t\t\t\t\t\t<integer id="day_of_month" value="{int(sd["day"])}"/>',
                f'\t\t\t\t\t\t<string id="month" value={quoteattr(str(sd["month"]))}/>',
                '\t\t\t\t\t</record>',
                '\t\t\t\t\t<record id="end_date">',
                f'\t\t\t\t\t\t<integer id="day_of_month" value="{int(ed["day"])}"/>',
                f'\t\t\t\t\t\t<string id="month" value={quoteattr(str(ed["month"]))}/>',
                '\t\t\t\t\t</record>',
                f'\t\t\t\t\t<string id="match_day_rule" value={quoteattr(rl.get("match_day_rule", "day_before"))}/>',
                f'\t\t\t\t\t<boolean id="use_teams_in_reserve_cup" value="{"true" if rl.get("use_teams_in_reserve_cup", True) else "false"}"/>',
                f'\t\t\t\t\t<boolean id="copy_main_fixtures" value="{"true" if rl.get("copy_main_fixtures", True) else "false"}"/>',
                '\t\t\t\t</record>',
            ])
        lines.append('\t\t\t</list>')
    lines.append('\t\t</record>')
    return "\n".join(lines)


def validate_pyramid_config(cfg: dict) -> None:
    tiers = cfg.get("tiers") or []
    if not tiers:
        raise ValueError("pyramid config requires at least one tier")
    sd = dt.date(*_date_attrs(cfg["season_start"])[::-1])
    ed = dt.date(*_date_attrs(cfg["season_end"])[::-1])
    if sd > ed:
        raise ValueError(f"season_start {sd} > season_end {ed}")
    _check_season_update_day(
        int(cfg["season_update_day"]["day"]), cfg["season_update_day"]["month"], season_end=ed
    )

    # Balance check across adjacent tiers
    for idx in range(len(tiers) - 1):
        upper = tiers[idx]
        lower = tiers[idx + 1]
        down = int(upper.get("relegation_places", 0))
        if lower.get("children"):
            po = lower.get("top_playoff") or {}
            up = int(po.get("promotion_places", lower.get("promotion_places", 0)))
        else:
            up = int(lower.get("promotion_places", 0))
        if down != up:
            raise ValueError(
                f"unbalanced pro/rel between tier {idx+1} ({upper['name']}, down={down}) "
                f"and tier {idx+2} ({lower['name']}, up={up})"
            )

    # Cup knockout round arithmetic check
    for cup in cfg.get("cups") or []:
        rounds = cup.get("rounds") or []
        if rounds:
            carried = 0
            for r in rounds:
                m = int(r["matches"])
                ext = int(r["extra_teams"])
                if carried + ext != m * 2:
                    raise ValueError(
                        f"cup {cup['name']!r}: carried({carried}) + extra({ext}) != 2*matches({m})"
                    )
                carried = m
            if carried != 1:
                raise ValueError(f"cup {cup['name']!r} must end at final (1 match), got {carried}")


def _node(tag: str, kids: list | None = None, **attrs) -> tuple:
    return (tag, attrs, kids)


def _emit(node: tuple, depth: int) -> list[str]:
    tag, attrs, kids = node
    a = "".join(f" {k}={quoteattr(str(v))}" for k, v in attrs.items())
    pad = "\t" * depth
    if not kids:
        return [f"{pad}<{tag}{a}/>"]
    return [f"{pad}<{tag}{a}>", *(ln for k in kids for ln in _emit(k, depth + 1)), f"{pad}</{tag}>"]


def _I(i, v): return _node("integer", id=i, value=int(v))
def _S(i, v): return _node("string", id=i, value=v)
def _B(i, v): return _node("boolean", id=i, value="true" if v else "false")
def _L(i, kids=None): return _node("list", kids, id=i)
def _R(i, kids): return _node("record", kids, id=i) if i else _node("record", kids)
def _stgn(i, n): return _R(i, [_node("large", id="stgn", value=n * 4294967297), _I("DBID", n)])


# Cup round / group-stage money, DFB-Pokal (Germany export) and England D8 shapes: a cash record whose
# `id` is the editor's field code, amount + currency (7, as every money row in this file).
CASH_IDS = {"winner_prize_money": 2003726458, "loser_prize_money": 1819504762,
            "win_prize_money": 1819766906, "draw_prize_money": 1685221498}


def _cash(field: str, amount: int, currency: int = 7) -> tuple:
    return _node("record", [_node("unsigned", id="id", value=CASH_IDS[field]), _I("cash", amount),
                            _node("unsigned", id="currency", value=currency)], id=field)


def _round_prizes(prizes) -> list:
    """(winner, loser) of one knockout round -> winner/loser prize money records."""
    if not prizes:
        return []
    return [_cash("winner_prize_money", prizes[0]), _cash("loser_prize_money", prizes[1])]


def _knockout_round(name: int, teams: int, entering: int, dates: list, kickoff: int,
                    previous: int | None, flags=(), tail=(), stadium: str = "home",
                    draw_rules: str | None = None, prizes: tuple | None = None) -> tuple:
    """One cup round in the shape that survived the season roll in game.

    Every round owns a draw_date (stage setup day for the first, the previous round after):
    cup-draw news is built from it at the roll, and a round without one is the crash shape.
    `dates` holds one date per leg.
    """
    def match(i, d, rules):
        return _R(i, [_I("day_of_month", d.day), _S("month", MONTH_TOKENS[d.month]), _I("year", d.year),
                      _I("time", kickoff), _S("match_rules", rules)])
    legs = len(dates)
    rnd = [
        _stgn("stage_name", name), _I("number_teams", teams), _I("number_extra_teams", entering),
        _I("number_matches", teams // 2),
        _R("draw_date", [_B("draw_date_to_stage_setup_day", True)] if previous is None
           else [_stgn("previous_round_name", previous), _I("day_offset", 1)]),
        match("date", dates[0], "" if legs == 2 else "extra_time, pen"),
        _I("number_legs", legs), _I("number_replays", 0), _S("stadium_rules", stadium),
        *([_S("draw_rules", draw_rules)] if draw_rules and stadium == "home" else []),
        *_round_prizes(prizes),
        _B("round_use_squad_numbers", True), *flags,
    ]
    if legs == 2:
        rnd.append(match("date_2", dates[1], "extra_time, pen"))
    return _R(None, [*rnd, *tail])


def _rules_identity(cfg: dict | None) -> tuple[str, int, str | None]:
    """gender / branch / SubF from cfg. Omitted keys stay male / 0 / None so a men's file is unchanged."""
    cfg = cfg or {}
    gender = str(cfg.get("gender") or "male")
    if gender not in ("male", "female"):
        raise ValueError(f"rules gender must be male or female, got {gender!r}")
    branch = 0 if cfg.get("branch") is None else int(cfg["branch"])
    subf = cfg.get("SubF")
    return gender, branch, (str(subf) if subf else None)


def _render_cup(cup: dict, dbid: int, top_division: int, comp_uid, start_month: int, base_year: int, branch: int = 0) -> str:
    """A minted cup as one knockout stage. Never used for cups the base database already rules."""
    def comp(i, cdbid): return _R(i, [_node("large", id="competition", value=comp_uid(cdbid)), _I("DBID", cdbid)])
    rounds = cup["rounds"]
    dates = [[_adv_cal_date(r[key], start_month, base_year)
              for key in ("date", "date_2") if key in r] for r in rounds]
    # ponytail: Quarter-final/Semi-final/Final names are read from working exports; rounds before
    # them reuse SI stage names 6..10 whose labels are unconfirmed. Upgrade: read lang_db.dat.
    names = [6, 7, 8, 9, 10][: max(0, len(rounds) - 3)] + [17, 18, 20][-min(3, len(rounds)):]
    sources = cup.get("team_sources") or [
        {"id": "get_best_division_teams", "competition": top_division, "number_teams": cup["teams"]}]
    start_date, end_date = dates[0][0], dates[-1][-1]
    record = _R(None, [
        _S("file_type", "comp"), _I("branch", branch), _I("version", 999), _I("year", base_year), _I("year_interval", 1),
        _S("type", cup.get("type", "cup")), _B("comp_inactive", False), _I("base_year", base_year),
        _R("date_range", [_S("start_month", MONTH_TOKENS[start_date.month]), _I("start_year_offset", start_date.year - base_year),
                          _S("end_month", MONTH_TOKENS[end_date.month]), _I("end_year_offset", end_date.year - base_year)]),
        comp("competition", dbid), _I("level", 0),
        _L("stages", [_R(None, [
            _S("id", "cup "), _I("index", 0), _S("type", "cup"), _I("number_teams", cup["teams"]),
            _L("teams", [_R(None, [
                _S("id", ts["id"]),
                *([comp("competition", int(ts["competition"]))] if ts.get("competition") else []),
                *([_I("maximum_number_teams", ts["number_teams"])] if ts.get("number_teams") is not None else []),
            ]) for ts in sources]),
            _L("rounds", [
                _knockout_round(names[ri], int(r["matches"]) * 2, int(r["extra_teams"]), dates[ri],
                                int(r.get("time", 1500)), names[ri - 1] if ri else None,
                                stadium=r.get("stadium", "home"), draw_rules=cup.get("draw_rules"),
                                prizes=r.get("prizes"))
                for ri, r in enumerate(rounds)]),
            # cfg draw_rules (Germany DFB-Pokal shape: shared_round_data + each home-venue round), e.g.
            # away_team_can_buy_home_advantage = the visiting side may pay to switch the tie to its ground.
            _R("shared_round_data", [_S("subs_rules", "five_from_nine_max_three_stoppages"),
                                     _S("priority", "national_cup_low"), _S("stadium_rules", "home"),
                                     *([_S("draw_rules", cup["draw_rules"])] if cup.get("draw_rules") else [])]),
            _L("requirements"), _L("fate_actions"),
        ])]),
    ])
    return "\n".join(_emit(record, 2))


# Stage-name DBIDs read from working exports: knockout rounds by teams entering, and the
# promotion play-off main stage used by the Iran regional tier.
ROUND_STGN = {8: 17, 4: 18, 2: 20}
PLAYOFF_STGN = 117


def regional_playoff_plan(tier: dict) -> dict:
    """Group-stage + play-off arithmetic for a tier whose children are regional groups."""
    sizes = [int(ch["teams"]) for ch in tier["children"]]
    ng = len(sizes)
    po = tier.get("top_playoff") or {}
    places = int(po.get("number_places", 0))
    po_promo = int(po.get("promotion_places", 0))
    legs = int(po.get("number_legs", 1))
    direct = max(0, int(tier.get("promotion_places", 0)) - po_promo)
    name = tier["name"]
    # ponytail: only the measured case is rendered — equal groups, promotion through the play-off,
    # no relegation. Uneven groups, automatic promotion and relegation need ranking_level_info
    # bands that no working export shows yet; add them from a control, not by guessing.
    if len(set(sizes)) > 1:
        raise ValueError(f"{name}: regional groups must be the same size, got {sizes}")
    if direct or int(tier.get("relegation_places", 0)):
        raise ValueError(f"{name}: a regional tier supports play-off promotion only")
    if places % ng or direct % ng:
        raise ValueError(f"{name}: play-off places ({places}) and direct promotion ({direct}) must divide by {ng} groups")
    round_teams = []
    n = places
    while n > po_promo:
        if n not in ROUND_STGN:
            raise ValueError(f"{name}: no verified stage name for a {n}-team play-off round")
        round_teams.append(n)
        n //= 2
    if places and n != po_promo:
        raise ValueError(f"{name}: {places} play-off teams cannot halve down to {po_promo} promoted")
    if legs not in (1, 2):
        raise ValueError(f"{name}: play-off legs must be 1 or 2, got {legs}")
    return {
        "sizes": sizes, "groups": ng, "total": sum(sizes), "per_group": places // ng, "places": places,
        "playoff_promoted": po_promo, "direct_per_group": direct // ng, "promoted": direct + po_promo,
        "legs": legs, "round_teams": round_teams,
    }


def _render_regional_tier(
    tier: dict,
    level: int,
    dbid: int,
    up_to: int | None,
    comp_uid,
    season_start: dt.date,
    season_end: dt.date,
    start_year: int,
    breaks: list | None = None,
    branch: int = 0,
) -> str:
    """One division comp: a `regs` group stage (one group per child comp) feeding a `prom` cup stage.

    Shape follows the working exports, not invention: the group stage, its group_data, per-position
    ranking levels, top_playoff and the same-comp `get_qualified_teams` play-off are the Iran level-2
    comp; the multi-round, two-legged round layout with a draw_date on every round is the England
    level-1 play-off. Qualifiers must come from a stage of THIS comp: child comps have no rules file,
    so a play-off fed from them resolves no teams and the game dies building cup-draw news at the roll.
    """
    plan = regional_playoff_plan(tier)
    ng, sizes, q, legs = plan["groups"], plan["sizes"], plan["per_group"], plan["legs"]
    DOW = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
    kickoff = int(tier.get("kickoff", 1500))

    I, S, B, L, R, stgn = _I, _S, _B, _L, _R, _stgn
    def comp(i, cdbid): return R(i, [_node("large", id="competition", value=comp_uid(cdbid)), I("DBID", cdbid)])
    def day(i, d): return R(i, [S("day_of_week", DOW[d.weekday()]), I("day_of_month", d.day),
                                S("month", MONTH_TOKENS[d.month]), I("year", d.year)])

    # Dates run on the editor's base-year calendar. The play-off takes the last weeks of the
    # season, one week per leg, and the group stage stops the week before it starts.
    slots = len(plan["round_teams"]) * legs
    last = season_end - dt.timedelta(days=3)
    slot_dates = [last - dt.timedelta(days=7 * (slots - 1 - k)) for k in range(slots)]
    regs_end = (slot_dates[0] if slots else season_end) - dt.timedelta(days=7 if slots else 0)

    rules = tier.get("group_rules") or "north_to_south"

    ranking = []
    def span(i, first, count):  # a ranking level row covering `count` consecutive levels
        return R(i, [I("current", first)] + ([I("high", first), I("low", first + count - 1)] if count > 1 else []))

    for pos in range(sizes[0]):
        if pos < q:  # play-off places: one level per group, settled by the cup rounds
            ranking.append(R(None, [I("team", pos), I("current", pos * ng), I("high", pos * ng), I("low", pos * ng + ng - 1)]))
        else:
            ranking.append(R(None, [I("team", pos), I("current", q * ng + pos - q)]))

    regs = [
        S("id", "regs"), I("index", 0), S("type", "group"),
        L("sort_rules", [_node("string", value=v) for v in (
            "points", "own_match", "goal_difference_own_match", "goals_for_own_match", "goal_difference", "goals_for")]),
        S("subs_rules", "five_from_nine_max_three_stoppages"), S("priority", "league_low"),
        L("requirements"),
        L("teams", [R(None, [S("id", "get_division_teams")])]),
        L("schedule", [R(None, [
            day("start_date", season_start), day("end_date", regs_end), S("check_clashes", "domestic"),
            L("match_days", [R(None, [S("day_of_week", str(tier.get("match_day", "sat")).lower()), I("time", kickoff)])]),
            *([L("break_periods", [R(None, [day("start_date", a), day("end_date", b), B("block_postponed_matches", True)])
                                    for a, b in breaks])] if breaks else []),
        ])]),
        L("ranking_levels", ranking),
        I("number_teams", plan["total"]), I("number_groups", ng), S("group_rules", rules), S("group_name_type", "no_names"),
        L("group_data", [
            R(None, [L("schedule"), comp("competition", int(ch["_dbid"])), I("group_index", g), I("number_group_teams", sizes[g])])
            for g, ch in enumerate(tier["children"])
        ]),
        I("number_rounds", int(tier.get("rounds", 2))), B("top_team_are_champions", False),
        S("league_rules", "no_promotion_for_b_teams"),
    ]
    if plan["promoted"] and up_to is not None:
        regs.append(R("promotion", [I("number_places", plan["direct_per_group"]), comp("competition", up_to),
                                    I("min_places", plan["promoted"]), I("max_places", plan["promoted"])]))
    stages = [R(None, regs)]  # regs is extended below; the node holds the same list

    if plan["places"]:
        regs.append(R("top_playoff", [I("number_places", q), stgn("next_stage_main_stage_name", PLAYOFF_STGN), I("stage", 1)]))
        if "use_seedings" in rules:  # drawn groups: pots of one team per group by last season's position
            pots = [R(None, [S("sort_stage_teams", "asc_last_position")])]
            for k in range(-(-plan["total"] // ng)):
                pots.append(R(None, [I("top_position", k * ng), I("bottom_position", min(plan["total"], (k + 1) * ng) - 1), I("seeding", k)]))
            regs.append(L("team_list_changes", pots))

        rounds, fates = [], []
        for ri, n in enumerate(plan["round_teams"]):
            is_last = ri == len(plan["round_teams"]) - 1
            name = ROUND_STGN[n]
            rounds.append(_knockout_round(
                name, n, n if ri == 0 else 0, slot_dates[ri * legs:(ri + 1) * legs], kickoff,
                ROUND_STGN[plan["round_teams"][ri - 1]] if ri else None,
                flags=[B("dont_process_as_champions", True)],
                tail=([span("winner_ranking_levels", 0, n // 2)] if is_last else []) + [span("loser_ranking_levels", n // 2, n // 2)],
            ))

            def fate(team, new_fate, extra=()): return R(None, [
                S("type", "set_league_fate"), S("team", team), S("new_fate", new_fate), B("search_child_comps", False),
                S("stage", "regs"), stgn("stage_name", name), *extra])
            if is_last and up_to is not None:
                fates.append(fate("winner", "promoted", [comp("next_division", up_to)]))
            fates.append(fate("loser", "none"))

        stages.append(R(None, [
            S("id", "prom"), I("index", 1), stgn("stage_name", PLAYOFF_STGN), I("number_teams", plan["places"]),
            L("teams", [R(None, [S("id", "get_qualified_teams"), S("stage", "regs"),
                                 stgn("next_stage_main_stage_name", PLAYOFF_STGN)])]),
            S("type", "cup"),
            L("rounds", rounds),
            R("shared_round_data", [S("subs_rules", "five_from_nine_max_three_stoppages_and_extra_time_sub"),
                                    S("priority", "league_low"), S("stadium_rules", "home")]),
            L("requirements", [R(None, [B("process_early_finish", False), S("stage", "regs")])]),
            L("fate_actions", fates),
        ]))

    # The editor sums number_teams over these levels and rejects the comp unless it equals the
    # team count ("Number of teams in competition (57) doesn't match expected number of teams from
    # rankings (36)"). Play-off levels hold one team each; every later level holds one per group.
    covered = []

    def band(kind, first, count, teams, extra=()):
        covered.append(teams * count)
        return R(None, [I("number_teams", teams), S("type", kind), I("top_level", first), I("bottom_level", first + count - 1), *extra])
    po_levels, rest = q * ng, sizes[0] - q
    level_info = []
    if plan["playoff_promoted"]:
        level_info.append(band("promotion", 0, plan["playoff_promoted"], 1))
    if po_levels > plan["playoff_promoted"]:
        level_info.append(band("stage_achievement", plan["playoff_promoted"], po_levels - plan["playoff_promoted"], 1,
                               [stgn("main_stage_name", PLAYOFF_STGN)]))
    top, mid = rest // 3, rest // 3
    for kind, first, count in (("top_half_finish", po_levels, top), ("mid_table_finish", po_levels + top, mid),
                               ("be_competitive", po_levels + top + mid, rest - top - mid)):
        if count:
            level_info.append(band(kind, first, count, ng))
    assert sum(covered) == plan["total"], f"{tier['name']}: ranking levels cover {sum(covered)} teams, comp has {plan['total']}"

    overlaps = season_end.year > season_start.year
    record = R(None, [
        I("version", 999), S("type", "division"), I("level", level), I("year", season_start.year), I("year_interval", 1),
        I("base_year", season_start.year), I("start_year", start_year), I("discipline_index", 0),
        R("date_range", [S("start_month", MONTH_TOKENS[season_start.month]), I("start_year_offset", 0),
                         S("end_month", MONTH_TOKENS[season_end.month]), I("end_year_offset", 1 if overlaps else 0)]),
        I("fixture_rules_index", 0), S("file_type", "comp"), comp("competition", dbid),
        L("stages", stages),
        I("last_day_of_season_stage_index", len(stages) - 1),
        L("ranking_level_info", level_info),
        I("branch", branch), B("comp_inactive", False),
    ])
    return "\n".join(_emit(record, 2))


def _render_advanced_files(
    tiers: list[dict],
    cups: list[dict],
    nation_dbid: int,
    nation_uid: int,
    s_day: int,
    s_mon: str,
    s_start: tuple[int, int, int],
    s_end: tuple[int, int, int],
    comp_map: dict,
    comp_uids: dict[int, int],
    div_levels: list[str],
    reserve_rules: dict | None,
    rng: random.Random,
    cal: dict | None = None,
) -> list[str]:
    """Emit FM27 pure-acmp Advanced Rules (<list id='files'>) aligned to verified AFC_Iran/AFC_NK + ENG_D8."""
    sd, sm, sy = s_start
    ed, em, ey = s_end
    MONTH_NAMES = {1:"jan",2:"feb",3:"mar",4:"apr",5:"may",6:"jun",7:"jul",8:"aug",9:"sep",10:"oct",11:"nov",12:"dec"}
    DOW_NAMES = {0:"mon",1:"tue",2:"wed",3:"thu",4:"fri",5:"sat",6:"sun"}
    sm_str = MONTH_NAMES[sm]
    em_str = MONTH_NAMES[em]
    base_year = 2000
    overlaps_years = em < sm
    start_dow = DOW_NAMES[dt.date(base_year, sm, sd).weekday()]
    end_dow = DOW_NAMES[dt.date(base_year + (1 if overlaps_years else 0), em, ed).weekday()]

    def _comp_fk_rec(tag_id: str, cdbid: int) -> str:
        cuid = comp_uids.get(int(cdbid), int(cdbid))
        return f'<record id="{tag_id}"><large id="competition" value="{cuid}"/><integer id="DBID" value="{int(cdbid)}"/></record>'

    cal = cal or {}
    plgn, branch, subf = _rules_identity(cal)

    def _cal_date(mmdd: str) -> dt.date:
        # Base-year calendar: months before the season's start month fall in the next year.
        m, d = (int(x) for x in mmdd.split("-"))
        return dt.date(base_year + (1 if m < sm else 0), m, d)

    def _date_rec(tag_id: str, d: dt.date, extra: str = "") -> str:
        return (f'<record id="{tag_id}">{extra}<string id="day_of_week" value="{DOW_NAMES[d.weekday()]}"/>'
                f'<integer id="day_of_month" value="{d.day}"/><string id="month" value="{MONTH_NAMES[d.month]}"/>'
                f'<integer id="year" value="{d.year}"/></record>')

    # League breaks (Iran/NK division shape: schedule.break_periods, no games in between).
    league_breaks = [(_cal_date(b["start"]), _cal_date(b["end"])) for b in cal.get("league_breaks") or []]
    break_periods_xml = (
        '<list id="break_periods">' + "".join(
            f'<record>{_date_rec("start_date", a)}{_date_rec("end_date", b)}'
            '<boolean id="block_postponed_matches" value="true"/></record>' for a, b in league_breaks)
        + "</list>") if league_breaks else ""

    # Transfer windows (AFC_Iran nation shape, dates inline instead of named fixture dates).
    tw_xml = ['\t\t\t<list id="transfer_windows">']
    for k, w in enumerate(cal.get("transfer_windows") or []):
        tw_xml.append(
            "\t\t\t\t<record>"
            + _date_rec("start_date", _cal_date(w["start"]), '<unsigned id="id" value="1937007732"/>')
            + _date_rec("end_date", _cal_date(w["end"]), '<unsigned id="id" value="1701733492"/>')
            + f'<string id="description" value="tw{k + 1:02d}"/><string id="window_type" value="normal"/>'
            + "</record>")
    tw_xml.append("\t\t\t</list>")

    date_range_xml = (
        '\t\t\t<record id="date_range">'
        f'<string id="start_month" value="{sm_str}"/><integer id="start_year_offset" value="0"/>'
        f'<string id="end_month" value="{em_str}"/><integer id="end_year_offset" value="{1 if overlaps_years else 0}"/>'
        '</record>'
    )

    # Collect all competitions tracked by Advanced Rules nation record
    comp_refs: list[int] = []
    req_teams_xml: list[str] = []
    # Foreign-player squad rules (cfg foreign_rules.max_foreign), on every fixture rule. "Foreign"
    # excludes the nation's "Nations Treated as Non-Foreign" list (Nnfr, db_changes), so max_foreign=0
    # admits only locals + those nations (SI NK shape: all_foreign_players_in_squad less_than 0).
    fr_cfg = (cal or {}).get("foreign_rules") or {}

    def _rule_xml(rtype: str, value: int, cmp_type: str) -> str:
        return "\n".join([
            "\t\t\t\t\t\t<record>",
            f'\t\t\t\t\t\t\t<string id="type" value={quoteattr(rtype)}/>',
            f'\t\t\t\t\t\t\t<string id="compare_type" value="{cmp_type}"/>',
            f'\t\t\t\t\t\t\t<integer id="value" value="{value}"/>',
            "\t\t\t\t\t\t</record>",
        ])

    foreign_rules: list[str] = []
    youth_foreign_rules: list[str] = []
    if fr_cfg.get("max_foreign") is not None:
        mf = int(fr_cfg["max_foreign"])
        foreign_rules = [_rule_xml("all_foreign_players_in_squad", mf, "less_than"),
                         _rule_xml("all_foreign_players_in_match_squad", mf, "less_than")]
        # Reserve/youth rules take MATCH-squad types only (Iran U21 shape). Any squad-list type forces
        # squad_selection_value, i.e. a registered squad per comp, and a newly promoted club's reserve
        # side then has none: "Maebong Reserves has no squad selected for DPR Korea Premier Reserves
        # League match on 27/11/2027" (T11). So no min_squad_size floor here either.
        youth_foreign_rules = [_rule_xml("all_foreign_players_in_match_squad", mf, "less_than")]

    def _registration_any_time_xml() -> str:
        # AFC_Iran "- League" registration period shape: one date range covering the whole year
        # (1 Jan -> 1 Jan) with no max squad cap, registration open at any time (deadline flag token
        # allow_registration_at_any_time, schema enum 256; Iran uses ..._within_window).
        if not (reserve_rules or {}).get("registration_any_time"):
            return ""
        flags = "allow_any_numbers, free_transfers_can_be_registered, new_players_can_be_registered_any_time, players_can_be_deregistered_any_time_if_squad_too_full_for_new_player"
        return "\n".join([
            '\t\t\t\t\t<record id="squad_number_registration_periods">',
            '\t\t\t\t\t\t<unsigned id="id" value="1936618096"/>',
            '\t\t\t\t\t\t<list id="squad_numbers_date_range">',
            "\t\t\t\t\t\t\t<record>",
            '\t\t\t\t\t\t\t\t<integer id="max_squad_size" value="99"/>',
            '\t\t\t\t\t\t\t\t<record id="squad_numbers_date_range_start_date"><unsigned id="id" value="1936880484"/><string id="day_of_week" value="sat"/><integer id="day_of_month" value="1"/><string id="month" value="jan"/><integer id="year" value="2000"/></record>',
            '\t\t\t\t\t\t\t\t<record id="squad_numbers_date_range_end_date"><unsigned id="id" value="1936876900"/><integer id="day_of_month" value="1"/><string id="month" value="jan"/><integer id="year" value="2000"/><string id="day_of_week" value="sat"/></record>',
            '\t\t\t\t\t\t\t\t<list id="squad_selection_rules"/>',
            '\t\t\t\t\t\t\t\t<string id="deadline_date_flags" value="allow_registration_at_any_time"/>',
            f'\t\t\t\t\t\t\t\t<string id="squad_number_flags" value="{flags}"/>',
            "\t\t\t\t\t\t\t</record>",
            "\t\t\t\t\t\t</list>",
            "\t\t\t\t\t</record>",
        ])

    fix_rules_xml: list[str] = [
        "\n".join([
            "\t\t\t\t<record>",
            '\t\t\t\t\t<string id="name" value="- League"/>',
            '\t\t\t\t\t<integer id="highest_division_level" value="0"/>',
            f'\t\t\t\t\t<integer id="lowest_division_level" value="{max(0, len(tiers) - 1)}"/>',
            *([_registration_any_time_xml()] if _registration_any_time_xml() else []),
            # First-team squad floor (cfg reserve_rules.first_team_min_squad) + foreign rules, SI NK
            # "- League" shape.
            # SI NK / AFC_Iran "- League": a division match rule with squad rules MUST carry
            # squad_selection_value, or Editor 27 says "Match rules in <nation> does not have a valid
            # squad selection value" (T2..T9: floor + foreign rules on "- League" without it).
            *(lambda rules: [
                '\t\t\t\t\t<string id="squad_selection_value" value="domestic_division"/>',
                '\t\t\t\t\t<list id="squad_selection_rules">', *rules, "\t\t\t\t\t</list>",
            ] if rules else [])([
                *([_rule_xml("min_squad_size", int(reserve_rules["first_team_min_squad"]) - 1, "more_than")]
                  if (reserve_rules or {}).get("first_team_min_squad") else []),
                *foreign_rules,
            ]),
            '\t\t\t\t\t<boolean id="use_squad_numbers" value="true"/>',
            '\t\t\t\t\t<boolean id="trialists_can_play_in_competitive_fixtures" value="false"/>',
            "\t\t\t\t</record>",
        ])
    ]
    for lvl, tier in enumerate(tiers):
        dbid = int(tier["_dbid"])
        comp_refs.append(dbid)
        # Working control: a regional tier is counted through its child comps and the parent gets no
        # row. A parent row makes the editor disable the whole nation ("Require 14 teams ... found
        # only 57"), and the children stay out of `competitions` because they have no rules file.
        counted = [(int(ch['_dbid']), int(ch['teams'])) for ch in tier.get('children') or []] or [(dbid, int(tier['teams']))]
        for cdb, cnt in counted:
            # Nation-wide rows have no nation element (nation != -1). Female files tag them so
            # Editor does not count the men's clubs against the women's divisions.
            row = [
                _node('large', id='competition', value=cdb),
                _node('boolean', id='ignore_minor_teams', value='false'),
                _node('boolean', id='use_min_or_max', value='false'),
                _node('boolean', id='next_season', value='false'),
                _node('integer', id='number_teams', value=cnt),
            ]
            if plgn == "female":
                row.append(_node('string', id='PLgn', value='female'))
            req_teams_xml.append(chr(10).join(_emit(_node('record', row), 4)))

    top_dbid = int(tiers[0]["_dbid"])
    start_dates_xml = [
        "\n".join([
            "\t\t\t\t<record>",
            f'\t\t\t\t\t<string id="type" value="{s_rule}"/>',
            '\t\t\t\t\t<integer id="base_year_offset" value="0"/>',
            '\t\t\t\t\t<boolean id="base_year_interval" value="false"/>',
            f'\t\t\t\t\t{_comp_fk_rec("competition", top_dbid)}',
            "\t\t\t\t</record>",
        ])
        for s_rule in ("early_preseason", "late_preseason", "start_of_season")
    ]

    for rc in cal.get("raw_cups") or []:
        comp_refs.append(int(rc["dbid"]))
    resolved_cups: list[tuple[dict, int | None]] = []
    for c in cups:
        c_dbid = c.get("dbid")
        if not c_dbid and c["name"] in comp_map:
            c_dbid = comp_map[c["name"]][0]
        if c_dbid:
            comp_refs.append(int(c_dbid))
        resolved_cups.append((c, int(c_dbid) if c_dbid else None))

    # Reserve/youth settings & leagues live inside files[0] in pure acmp mode
    # Youth leagues with their own rules file (reserve_leagues type=custom, England/Germany shape).
    # Each gets an age fixture rule copied from AFC_Iran's "U21" rule (no over-age players in the
    # match squad) and a league stage fed by the parent division's teams of that reserve type.
    youth_leagues: list[dict] = []
    age_rule_index: dict[str, int] = {}
    def _squad_rule(rtype: str, value: int, cmp_type: str) -> str:
        return "\n".join([
            "\t\t\t\t\t\t<record>",
            f'\t\t\t\t\t\t\t<string id="type" value={quoteattr(rtype)}/>',
            f'\t\t\t\t\t\t\t<string id="compare_type" value="{cmp_type}"/>',
            f'\t\t\t\t\t\t\t<integer id="value" value="{value}"/>',
            "\t\t\t\t\t\t</record>",
        ])

    def _fixture_rule(name: str, rules: list[str]) -> str:
        # SI NK / AFC_Iran: a rule with any squad-list rule (min/max_squad_size, *_in_squad) carries
        # squad_selection_value; rules with only *_in_match_squad types (Iran U21, cups) do not.
        # Missing it: "Match rules in <nation> does not have a valid squad selection value" (T9, T10).
        needs_ssv = any('value="min_squad_size"' in r or '_in_squad"' in r for r in rules)
        return "\n".join([
            "\t\t\t\t<record>",
            f'\t\t\t\t\t<string id="name" value={quoteattr(name)}/>',
            *(['\t\t\t\t\t<string id="squad_selection_value" value="domestic_division"/>'] if needs_ssv else []),
            *([_registration_any_time_xml()] if needs_ssv and _registration_any_time_xml() else []),
            '\t\t\t\t\t<list id="squad_selection_rules">',
            *rules,
            "\t\t\t\t\t</list>",
            '\t\t\t\t\t<boolean id="use_squad_numbers" value="true"/>',
            '\t\t\t\t\t<boolean id="trialists_can_play_in_competitive_fixtures" value="false"/>',
            "\t\t\t\t</record>",
        ])

    # Reserves get their own rule only when there is something to put in it; with no rules they share
    # "- League" (index 0), which since T2 carries a registered-squad floor that reserves must not get.
    reserve_rule_index = 0
    if youth_foreign_rules and any(rl.get("type") == "create_from_comp" for rl in (reserve_rules or {}).get("reserve_leagues") or []):
        reserve_rule_index = len(fix_rules_xml)
        fix_rules_xml.append(_fixture_rule("Reserves", youth_foreign_rules))
    for rl in (reserve_rules or {}).get("reserve_leagues") or []:
        if rl.get("type") != "custom":
            continue
        y = dict(rl)
        y["_dbid"] = int(comp_map[y["competition"]][0]) if isinstance(y["competition"], str) else int(y["competition"])
        # "less_than N" = at most N (SI NK: all_foreign_players_in_squad less_than 0 = none).
        if y["age_rule"] not in age_rule_index:
            age_rule_index[y["age_rule"]] = len(fix_rules_xml)
            fix_rules_xml.append(_fixture_rule(y["age_rule_name"], [_squad_rule(y["age_rule"], int(y.get("age_rule_max", 0)), "less_than"), *youth_foreign_rules]))
        y["_fixture_rules_index"] = age_rule_index[y["age_rule"]]
        # Not in the nation competitions list: the reserve entry already registers it, and listing it
        # too ran the league twice (44 games each for a 2-round league of 12, test R3). England does
        # the same: its custom u21 comps appear only in reserve_leagues and required_teams.
        youth_leagues.append(y)

    reserve_xml: list[str] = []
    if reserve_rules:
        bits = reserve_rules.get("reserve_teams", 2101)
        if isinstance(bits, list):
            reserve_str = ", ".join(str(b) for b in bits if isinstance(b, str))
        else:
            reserve_str = str(bits)
        if reserve_str:
            reserve_xml.append(f'\t\t\t<string id="reserve_teams" value={quoteattr(reserve_str)}/>')
        for opt_k in ("reserve_team_type", "b_club_types", "u18_team_type", "u21_team_type", "u23_team_type", "u20_team_type", "u19_team_type", "u17_team_type"):
            if reserve_rules.get(opt_k):
                reserve_xml.append(f'\t\t\t<string id={quoteattr(opt_k)} value={quoteattr(str(reserve_rules[opt_k]))}/>')
        rleagues = reserve_rules.get("reserve_leagues") or []
        if rleagues:
            reserve_xml.append('\t\t\t<list id="reserve_leagues">')
            for rl in rleagues:
                if rl.get("type") == "custom":
                    # England u19 custom entry: rsid points at a competition with its own rules file.
                    ydb = int(comp_map[rl["competition"]][0]) if isinstance(rl["competition"], str) else int(rl["competition"])
                    reserve_xml.extend([
                        '\t\t\t\t<record>',
                        f'\t\t\t\t\t<string id="reserve_teams" value={quoteattr(rl["reserve_teams"])}/>',
                        '\t\t\t\t\t<string id="type" value="custom"/>',
                        (f'\t\t\t\t\t<record id="rsid"><unsigned id="id" value="1920166244"/>'
                         f'<large id="competition" value="{comp_uids.get(ydb, ydb)}"/><integer id="DBID" value="{ydb}"/></record>'
                         if rl.get("fake") else f'\t\t\t\t\t{_comp_fk_rec("rsid", ydb)}'),
                        '\t\t\t\t\t<string id="version" value="fm"/>',
                        '\t\t\t\t\t<boolean id="use_teams_in_reserve_cup" value="false"/>',
                        f'\t\t\t\t\t<record id="start_date"><unsigned id="id" value="1937007732"/><integer id="day_of_month" value="{sd}"/><string id="month" value="{sm_str}"/></record>',
                        f'\t\t\t\t\t<record id="end_date"><unsigned id="id" value="1701733492"/><integer id="day_of_month" value="{ed}"/><string id="month" value="{em_str}"/></record>',
                        # No match_day_rule/match_days here: the comp's own stage schedules the games.
                        # With both (England shape), Editor Test Rules said every U20 side "played more
                        # than the max number of games" by 13/3/2027 (tests R, R2).
                        '\t\t\t\t</record>',
                    ])
                    continue
                # create_from_comp: AFC_Iran u21 shape (fixtures copied from the division each season).
                # competition_2 names the minted reserve competition; schema field, no SI control.
                c2 = rl.get("competition_2")
                if isinstance(c2, str):
                    c2 = comp_map[c2][0]
                reserve_xml.extend([
                    '\t\t\t\t<record>',
                    f'\t\t\t\t\t<string id="reserve_teams" value={quoteattr(rl["reserve_teams"])}/>',
                    '\t\t\t\t\t<string id="type" value="create_from_comp"/>',
                    '\t\t\t\t\t<string id="version" value="fm"/>',
                    f'\t\t\t\t\t{_comp_fk_rec("competition", int(rl["competition"]))}',
                    *([f'\t\t\t\t\t{_comp_fk_rec("competition_2", int(c2))}'] if c2 else []),
                    f'\t\t\t\t\t<integer id="fixture_rules_index" value="{int(rl.get("fixture_rules_index", reserve_rule_index))}"/>',
                    '\t\t\t\t\t<integer id="discipline_index" value="0"/>',
                    f'\t\t\t\t\t<string id="match_day_rule" value={quoteattr(rl.get("match_day_rule", "day_before"))}/>',
                    '\t\t\t\t\t<boolean id="copy_main_fixtures" value="true"/>',
                    '\t\t\t\t\t<boolean id="use_teams_in_reserve_cup" value="false"/>',
                    '\t\t\t\t</record>',
                ])

            reserve_xml.append('\t\t\t</list>')
        else:
            reserve_xml.append('\t\t\t<list id="reserve_leagues"/>')
    else:
        reserve_xml.extend([
            '\t\t\t<list id="reserve_leagues"/>',
            '\t\t\t<string id="reserve_teams" value=""/>',
        ])

    # 1. Nation record
    nat_lines = [
        "\t\t<record>",
        '\t\t\t<integer id="version" value="999"/>',
        '\t\t\t<string id="file_type" value="nation"/>',
        f'\t\t\t<large id="nation" value="{nation_dbid}"/>',
        '\t\t\t<record id="season_update_day">',
        f'\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
        f'\t\t\t\t<integer id="day_of_month" value="{s_day}"/>',
        f'\t\t\t\t<string id="month" value="{s_mon}"/>',
        "\t\t\t</record>",
        '\t\t\t<list id="division_levels">',
        "\n".join(div_levels),
        "\t\t\t</list>",
        '\t\t\t<list id="competitions">',
        *[f'\t\t\t\t<record>{_comp_fk_rec("competition", cid)}</record>' for cid in comp_refs],
        "\t\t\t</list>",
        '\t\t\t<list id="fixture_rules">',
        "\n".join(fix_rules_xml),
        "\t\t\t</list>",
        '\t\t\t<list id="discipline_rules">',
        "\t\t\t\t<record>",
        '\t\t\t\t\t<string id="name" value="default"/>',
        '\t\t\t\t\t<record id="accumulative_method">',
        '\t\t\t\t\t\t<string id="type" value="yellow_cards"/>',
        '\t\t\t\t\t\t<string id="sequence" value="2_3_4"/>',
        '\t\t\t\t\t\t<list id="games_banned_list"><integer value="1"/></list>',
        "\t\t\t\t\t</record>",
        '\t\t\t\t\t<record id="ban_info">',
        '\t\t\t\t\t\t<string id="ban_scope" value="all_comps_in_nation"/>',
        '\t\t\t\t\t\t<string id="start_date" value="immediate"/>',
        "\t\t\t\t\t</record>",
        '\t\t\t\t\t<record id="red_card_info">',
        '\t\t\t\t\t\t<string id="red_card_rule" value="x_match_per_red_card"/>',
        '\t\t\t\t\t\t<integer id="games_banned" value="1"/>',
        "\t\t\t\t\t</record>",
        "\t\t\t\t</record>",
        "\t\t\t</list>",
        '\t\t\t<list id="required_teams">',
        "\n".join(req_teams_xml),
        "\t\t\t</list>",
        f'\t\t\t<integer id="year" value="{base_year}"/>',
        '\t\t\t<integer id="default_division_level" value="0"/>',
        '\t\t\t<integer id="late_preseason_preparation_days" value="15"/>',
        '\t\t\t<integer id="preseason_preparation_days" value="30"/>',
        '\t\t\t<integer id="weekend_default_fixture_time" value="1500"/>',
        '\t\t\t<integer id="midweek_default_fixture_time" value="1900"/>',
        '\t\t\t<list id="season_windows">',
        "\t\t\t\t<record>",
        '\t\t\t\t\t<record id="start_date">',
        f'\t\t\t\t\t\t<string id="day_of_week" value="{start_dow}"/>',
        f'\t\t\t\t\t\t<integer id="day_of_month" value="{sd}"/>',
        f'\t\t\t\t\t\t<string id="month" value="{sm_str}"/>',
        f'\t\t\t\t\t\t<integer id="year" value="{base_year}"/>',
        "\t\t\t\t\t</record>",
        *((f'\t\t\t\t\t{_date_rec("end_date", _cal_date(cal["season_window_end"]))}',) if cal.get("season_window_end") else (
        '\t\t\t\t\t<record id="end_date">',
        f'\t\t\t\t\t\t<string id="day_of_week" value="{end_dow}"/>',
        f'\t\t\t\t\t\t<integer id="day_of_month" value="{ed}"/>',
        f'\t\t\t\t\t\t<string id="month" value="{em_str}"/>',
        f'\t\t\t\t\t\t<integer id="year" value="{base_year + (1 if overlaps_years else 0)}"/>',
        "\t\t\t\t\t</record>")),
        '\t\t\t\t\t<integer id="highest_division_level" value="-1"/>',
        '\t\t\t\t\t<integer id="lowest_division_level" value="-1"/>',
        "\t\t\t\t</record>",
        "\t\t\t</list>",
        '\t\t\t<record id="transfer_rules">',
        f'\t\t\t\t<string id="main_contract_end_month" value="{em_str}"/>',
        '\t\t\t\t<boolean id="free_transfers_can_join_outside_window" value="true"/>',
        '\t\t\t\t<boolean id="loan_players_can_join_outside_window" value="false"/>',
        '\t\t\t\t<integer id="youth_regen_min_age" value="14"/>',
        '\t\t\t\t<integer id="youth_contract_max_age" value="19"/>',
        '\t\t\t\t<integer id="full_contract_min_age" value="17"/>',
        '\t\t\t\t<boolean id="has_trial_day" value="false"/>',
        '\t\t\t\t<boolean id="uses_bosman_rules" value="false"/>',
        '\t\t\t\t<boolean id="amateur_players_can_join_outside_window" value="true"/>',
        "\t\t\t</record>",
        '\t\t\t<list id="loan_rules">',
        '\t\t\t\t<record><string id="type" value="expiry_date"/><string id="player_type" value="all_players"/><string id="expiry_dates" value="end_of_season, until_next_transfer_window, end_of_next_season"/></record>',
        "\t\t\t</list>",
        '\t\t\t<list id="start_date_rules">',
        "\n".join(start_dates_xml),
        "\t\t\t</list>",
        *(tw_xml if cal.get("transfer_windows") else ['\t\t\t<list id="transfer_windows"/>']),
        *reserve_xml,
        f'\t\t\t<integer id="branch" value="{branch}"/>',
        f'\t\t\t<string id="PLgn" value="{plgn}"/>',
        *([f'\t\t\t<string id="SubF" value={quoteattr(subf)}/>'] if subf else []),
        "\t\t</record>",
    ]

    acmp_records: list[str] = ["\n".join(nat_lines)]

    def _tv_dates_xml(rows: list[dict], day_tok: str) -> str:
        # SI North Korea Premier shape: stage schedule tv_dates, national TV, one record per slot.
        if not rows:
            return ""
        out = ['\t\t\t\t\t\t\t<list id="tv_dates">']
        for r in rows:
            out.extend([
                "\t\t\t\t\t\t\t\t<record>",
                f'\t\t\t\t\t\t\t\t\t<integer id="number_matches" value="{int(r.get("number_matches", 1))}"/>',
                f'\t\t\t\t\t\t\t\t\t<string id="tv_type" value={quoteattr(r.get("tv_type", "national"))}/>',
                f'\t\t\t\t\t\t\t\t\t<string id="matches_type" value={quoteattr(r["matches_type"])}/>',
                f'\t\t\t\t\t\t\t\t\t<string id="day_of_week" value={quoteattr(r.get("day_of_week", day_tok))}/>',
                f'\t\t\t\t\t\t\t\t\t<string id="new_day_of_week" value={quoteattr(r.get("new_day_of_week", day_tok))}/>',
                "\t\t\t\t\t\t\t\t</record>",
            ])
        out.append("\t\t\t\t\t\t\t</list>")
        return "\n".join(out)

    def _stage_prize_xml(prizes: list[int], currency: int) -> str:
        # Germany Bundesliga shape: stage prize_money, 0-based final position, cash + currency.
        if not prizes:
            return ""
        out = ['\t\t\t\t\t<list id="prize_money">']
        for pos, cash in enumerate(prizes):
            out.append(
                f'\t\t\t\t\t\t<record><integer id="position" value="{pos}"/><integer id="cash" value="{int(cash)}"/>'
                f'<unsigned id="currency" value="{currency}"/></record>'
            )
        out.append("\t\t\t\t\t</list>")
        return "\n".join(out)

    def _acmp_league_stage(
        comp_dbid: int,
        nteams: int,
        rounds: int,
        day_tok: str,
        kickoff: int,
        up: int,
        up_to: int | None,
        down: int,
        down_to: int | None,
        teams_xml: str = '<list id="teams"><record><string id="id" value="get_division_teams"/></record></list>',
        team_range: tuple[int, int] | None = None,
        tv_xml: str = "",
        prize_xml: str = "",
        league_end: str | None = None,
        bottom_playoff: dict | None = None,
        top_playoff: dict | None = None,
    ) -> str:
        if league_end:
            st_ed, st_em_num, _ = _date_attrs(league_end)
            st_em = MONTH_TOKENS[st_em_num]
        else:
            st_ed = ed
            st_em = em_str
            st_em_num = MONTH_NUMS[st_em]
        st_end_dow = DOW_NAMES[dt.date(base_year + (1 if st_em_num < sm else 0), st_em_num, st_ed).weekday()]
        st_lines = [
            "\t\t\t\t<record>",
            '\t\t\t\t\t<string id="id" value="leag"/>',
            '\t\t\t\t\t<integer id="index" value="0"/>',
            '\t\t\t\t\t<string id="type" value="league"/>',
            f'\t\t\t\t\t<integer id="number_rounds" value="{rounds}"/>',
            '\t\t\t\t\t<list id="sort_rules">',
            '\t\t\t\t\t\t<string value="goal_difference"/>',
            '\t\t\t\t\t\t<string value="goals_for"/>',
            '\t\t\t\t\t\t<string value="games_won"/>',
            "\t\t\t\t\t</list>",
            '\t\t\t\t\t<string id="priority" value="league_low"/>',
            '\t\t\t\t\t<boolean id="top_team_are_champions" value="true"/>',
            (f'\t\t\t\t\t<integer id="minimum_number_teams" value="{team_range[0]}"/>'
             f'<integer id="maximum_number_teams" value="{team_range[1]}"/>' if team_range
             else f'\t\t\t\t\t<integer id="number_teams" value="{nteams}"/>'),
            f'\t\t\t\t\t{teams_xml}',
            '\t\t\t\t\t<list id="schedule">',
            "\t\t\t\t\t\t<record>",
            '\t\t\t\t\t\t\t<record id="start_date">',
            f'\t\t\t\t\t\t\t\t<string id="day_of_week" value="{start_dow}"/>',
            f'\t\t\t\t\t\t\t\t<integer id="day_of_month" value="{sd}"/>',
            f'\t\t\t\t\t\t\t\t<string id="month" value="{sm_str}"/>',
            f'\t\t\t\t\t\t\t\t<integer id="year" value="{base_year}"/>',
            "\t\t\t\t\t\t\t</record>",
            '\t\t\t\t\t\t\t<record id="end_date">',
            f'\t\t\t\t\t\t\t\t<string id="day_of_week" value="{st_end_dow}"/>',
            f'\t\t\t\t\t\t\t\t<integer id="day_of_month" value="{st_ed}"/>',
            f'\t\t\t\t\t\t\t\t<string id="month" value="{st_em}"/>',
            f'\t\t\t\t\t\t\t\t<integer id="year" value="{base_year + (1 if st_em_num < sm else 0)}"/>',
            "\t\t\t\t\t\t\t</record>",
            '\t\t\t\t\t\t\t<string id="check_clashes" value="domestic"/>',
            '\t\t\t\t\t\t\t<list id="match_days">',
            f'\t\t\t\t\t\t\t\t<record><string id="day_of_week" value="{day_tok}"/><integer id="time" value="{kickoff}"/></record>',
            "\t\t\t\t\t\t\t</list>",
            *([f'\t\t\t\t\t\t\t{break_periods_xml}'] if break_periods_xml else []),
            *([tv_xml] if tv_xml else []),
            "\t\t\t\t\t\t</record>",
            "\t\t\t\t\t</list>",
        ]
        if up > 0 and up_to is not None:
            tp_n = int(top_playoff.get("places", 0)) if top_playoff else 0
            st_lines.extend([
                '\t\t\t\t\t<record id="promotion">',
                f'\t\t\t\t\t\t<integer id="number_places" value="{up}"/>',
                *([f'\t\t\t\t\t\t<integer id="min_places" value="{up}"/>',
                   f'\t\t\t\t\t\t<integer id="max_places" value="{up + tp_n}"/>'] if tp_n else []),
                f'\t\t\t\t\t\t{_comp_fk_rec("competition", up_to)}',
                "\t\t\t\t\t</record>",
            ])
        if top_playoff and up_to is not None:
            tp_n = int(top_playoff.get("places", 1))
            st_lines.extend([
                '\t\t\t\t\t<record id="top_playoff">',
                f'\t\t\t\t\t\t<integer id="number_places" value="{tp_n}"/>',
                '\t\t\t\t\t\t<record id="next_stage_main_stage_name"><large id="stgn" value="1026497183983"/><integer id="DBID" value="239"/></record>',
                f'\t\t\t\t\t\t{_comp_fk_rec("competition", up_to)}',
                f'\t\t\t\t\t\t{_comp_fk_rec("joint_competition", comp_dbid)}',
                '\t\t\t\t\t\t<integer id="stage" value="1"/>',
                "\t\t\t\t\t</record>",
            ])
        if down > 0 and down_to is not None:
            bp_n = int(bottom_playoff.get("places", 0)) if bottom_playoff else 0
            st_lines.extend([
                '\t\t\t\t\t<record id="relegation">',
                f'\t\t\t\t\t\t<integer id="number_places" value="{down}"/>',
                *([f'\t\t\t\t\t\t<integer id="min_places" value="{down}"/>',
                   f'\t\t\t\t\t\t<integer id="max_places" value="{down + bp_n}"/>'] if bp_n else []),
                f'\t\t\t\t\t\t{_comp_fk_rec("competition", down_to)}',
                "\t\t\t\t\t</record>",
            ])
        if bottom_playoff and down_to is not None:
            bp_n = int(bottom_playoff.get("places", 1))
            st_lines.extend([
                '\t\t\t\t\t<record id="bottom_playoff">',
                '\t\t\t\t\t\t<integer id="stage" value="1"/>',
                '\t\t\t\t\t\t<record id="next_stage_main_stage_name"><large id="stgn" value="1026497183983"/><integer id="DBID" value="239"/></record>',
                f'\t\t\t\t\t\t<integer id="number_places" value="{bp_n}"/>',
                f'\t\t\t\t\t\t{_comp_fk_rec("competition", comp_dbid)}',
                f'\t\t\t\t\t\t{_comp_fk_rec("joint_competition", down_to)}',
                "\t\t\t\t\t</record>",
            ])
        st_lines.append('\t\t\t\t\t<list id="requirements"/>')
        st_lines.append('\t\t\t\t\t<list id="ranking_levels"/>')
        if prize_xml:
            st_lines.append(prize_xml)
        st_lines.append('\t\t\t\t\t<boolean id="store_league_history" value="true"/>')
        st_lines.append('\t\t\t\t\t<boolean id="store_league_history_store_stage_name" value="false"/>')
        st_lines.append(f'\t\t\t\t\t<string id="subs_rules" value="{LEAGUE_STAGE_SUBS}"/>')
        st_lines.append("\t\t\t\t</record>")
        return "\n".join(st_lines)

    # 2. Divisions + Regional Parent/Children
    for i, tier in enumerate(tiers):
        dbid = int(tier["_dbid"])
        up_to = int(tiers[i - 1]["_dbid"]) if i > 0 else None
        down_to = int(tiers[i + 1]["_dbid"]) if i + 1 < len(tiers) else None
        day_tok = str(tier.get("match_day", "sat")).lower()
        kickoff = int(tier.get("kickoff", 1500))
        rounds = int(tier.get("rounds", 2))
        up = int(tier.get("promotion_places", 0))
        down = int(tier.get("relegation_places", 0))
        children = tier.get("children") or []

        if children:
            reg_xml = _render_regional_tier(
                tier, i, dbid, up_to, lambda c: comp_uids.get(int(c), int(c)),
                dt.date(base_year, sm, sd), dt.date(base_year + (1 if overlaps_years else 0), em, ed), sy,
                league_breaks, branch=branch,
            )
            levels = tier.get("final_rankings_prize") or []
            if levels:
                # England division shape: comp final_rankings, one row per ranking level with a prize
                # record (England writes cash 0; a nonzero amount here is this build's own choice). A cash-type
                # record carries no currency (England cup winner_prize_money), so amounts are GBP.
                fr = ['\t\t\t<list id="final_rankings">']
                for lvl, cash in enumerate(levels):
                    fr.append(
                        f'\t\t\t\t<record><integer id="final_rankings_level" value="{lvl}"/>'
                        f'<record id="prize_money"><unsigned id="id" value="1886550637"/><integer id="cash" value="{int(cash)}"/>'
                        '</record></record>'
                    )
                fr.append("\t\t\t</list>")
                cut = reg_xml.rindex("\n\t\t</record>")
                reg_xml = reg_xml[:cut] + "\n" + "\n".join(fr) + reg_xml[cut:]
            acmp_records.append(reg_xml)
        else:
            bp_cfg = tier.get("bottom_playoff")
            tp_cfg = tier.get("top_playoff")
            plof_stage_xml = ""
            if bp_cfg and down_to is not None:
                bp_n = int(bp_cfg.get("places", 1))
                n_po_teams = bp_n * 2
                d1, m1, y1 = _date_attrs(bp_cfg["date_leg1"])
                d2, m2, y2 = _date_attrs(bp_cfg["date_leg2"])
                dt1 = dt.date(base_year + (1 if m1 < sm else 0), m1, d1)
                dt2 = dt.date(base_year + (1 if m2 < sm else 0), m2, d2)
                dow1 = DOW_NAMES[dt1.weekday()]
                dow2 = DOW_NAMES[dt2.weekday()]
                plof_stage_xml = "\n".join([
                    "\t\t\t\t<record>",
                    '\t\t\t\t\t<string id="id" value="plof"/>',
                    '\t\t\t\t\t<integer id="index" value="1"/>',
                    '\t\t\t\t\t<record id="stage_name"><large id="stgn" value="1026497183983"/><integer id="DBID" value="239"/></record>',
                    '\t\t\t\t\t<string id="type" value="cup"/>',
                    f'\t\t\t\t\t<integer id="number_teams" value="{n_po_teams}"/>',
                    '\t\t\t\t\t<list id="teams">',
                    '\t\t\t\t\t\t<record>',
                    '\t\t\t\t\t\t\t<string id="id" value="get_qualified_teams"/>',
                    '\t\t\t\t\t\t\t<integer id="stage" value="0"/>',
                    '\t\t\t\t\t\t\t<record id="next_stage_main_stage_name"><large id="stgn" value="1026497183983"/><integer id="DBID" value="239"/></record>',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("joint_competition", down_to)}',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("next_stage_competition", dbid)}',
                    '\t\t\t\t\t\t</record>',
                    '\t\t\t\t\t\t<record>',
                    '\t\t\t\t\t\t\t<string id="id" value="get_qualified_teams"/>',
                    '\t\t\t\t\t\t\t<integer id="stage" value="0"/>',
                    '\t\t\t\t\t\t\t<record id="next_stage_main_stage_name"><large id="stgn" value="1026497183983"/><integer id="DBID" value="239"/></record>',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("joint_competition", down_to)}',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("next_stage_competition", dbid)}',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("competition", down_to)}',
                    '\t\t\t\t\t\t</record>',
                    '\t\t\t\t\t\t<record>',
                    '\t\t\t\t\t\t\t<string id="id" value="get_inactive_lower_division_playoff_teams"/>',
                    f'\t\t\t\t\t\t\t{_comp_fk_rec("competition", down_to)}',
                    f'\t\t\t\t\t\t\t<integer id="number_playoff_teams" value="{bp_n}"/>',
                    f'\t\t\t\t\t\t\t<integer id="number_promoted_teams" value="{down}"/>',
                    f'\t\t\t\t\t\t\t<integer id="maximum_number_teams_overall" value="{n_po_teams}"/>',
                    '\t\t\t\t\t\t</record>',
                    '\t\t\t\t\t</list>',
                    '\t\t\t\t\t<list id="rounds">',
                    '\t\t\t\t\t\t<record>',
                    '\t\t\t\t\t\t\t<record id="stage_name"><large id="stgn" value="85899345940"/><integer id="DBID" value="20"/></record>',
                    f'\t\t\t\t\t\t\t<integer id="number_teams" value="{n_po_teams}"/>',
                    f'\t\t\t\t\t\t\t<integer id="number_extra_teams" value="{n_po_teams}"/>',
                    f'\t\t\t\t\t\t\t<integer id="number_matches" value="{bp_n}"/>',
                    '\t\t\t\t\t\t\t<integer id="next_round_for_winner" value="-1"/>',
                    '\t\t\t\t\t\t\t<integer id="next_round_for_loser" value="-1"/>',
                    '\t\t\t\t\t\t\t<integer id="number_legs" value="2"/>',
                    '\t\t\t\t\t\t\t<integer id="number_replays" value="0"/>',
                    '\t\t\t\t\t\t\t<string id="stadium_rules" value="home"/>',
                    '\t\t\t\t\t\t\t<boolean id="dont_process_as_champions" value="true"/>',
                    '\t\t\t\t\t\t\t<record id="draw_date"><boolean id="draw_date_to_stage_setup_day" value="true"/></record>',
                    '\t\t\t\t\t\t\t<list id="dates">',
                    f'\t\t\t\t\t\t\t\t<record><record id="date"><string id="day_of_week" value="{dow1}"/><integer id="day_of_month" value="{dt1.day}"/><string id="month" value="{MONTH_TOKENS[dt1.month]}"/><integer id="year" value="{dt1.year}"/></record><integer id="time" value="{kickoff}"/></record>',
                    f'\t\t\t\t\t\t\t\t<record><record id="date"><string id="day_of_week" value="{dow2}"/><integer id="day_of_month" value="{dt2.day}"/><string id="month" value="{MONTH_TOKENS[dt2.month]}"/><integer id="year" value="{dt2.year}"/></record><integer id="time" value="{kickoff}"/><string id="match_rules" value="extra_time, pen"/></record>',
                    '\t\t\t\t\t\t\t</list>',
                    '\t\t\t\t\t\t</record>',
                    '\t\t\t\t\t</list>',
                    '\t\t\t\t\t<record id="shared_round_data">',
                    f'\t\t\t\t\t\t<string id="subs_rules" value="{LEAGUE_STAGE_SUBS}"/>',
                    '\t\t\t\t\t\t<string id="priority" value="league_low"/>',
                    '\t\t\t\t\t\t<string id="stadium_rules" value="home"/>',
                    '\t\t\t\t\t</record>',
                    '\t\t\t\t\t<list id="requirements">',
                    '\t\t\t\t\t\t<record><boolean id="process_early_finish" value="false"/><integer id="stage" value="0"/></record>',
                    f'\t\t\t\t\t\t<record><boolean id="process_early_finish" value="false"/>{_comp_fk_rec("competition", down_to)}<integer id="stage" value="0"/></record>',
                    '\t\t\t\t\t</list>',
                    '\t\t\t\t\t<list id="fate_actions">',
                    f'\t\t\t\t\t\t<record><string id="type" value="set_league_fate"/><integer id="team" value="0"/><string id="new_fate" value="none"/><boolean id="search_child_comps" value="false"/><integer id="stage" value="0"/><record id="stage_name"><large id="stgn" value="85899345940"/><integer id="DBID" value="20"/></record>{_comp_fk_rec("competition", dbid)}</record>',
                    f'\t\t\t\t\t\t<record><string id="type" value="set_league_fate"/><integer id="team" value="1"/><string id="new_fate" value="relegated"/><boolean id="search_child_comps" value="false"/><integer id="stage" value="0"/><record id="stage_name"><large id="stgn" value="85899345940"/><integer id="DBID" value="20"/></record>{_comp_fk_rec("competition", dbid)}</record>',
                    f'\t\t\t\t\t\t<record><string id="type" value="set_league_fate"/><integer id="team" value="0"/><string id="new_fate" value="promoted"/><boolean id="search_child_comps" value="false"/><integer id="stage" value="0"/><record id="stage_name"><large id="stgn" value="85899345940"/><integer id="DBID" value="20"/></record>{_comp_fk_rec("competition", down_to)}</record>',
                    f'\t\t\t\t\t\t<record><string id="type" value="set_league_fate"/><integer id="team" value="1"/><string id="new_fate" value="none"/><boolean id="search_child_comps" value="false"/><integer id="stage" value="0"/><record id="stage_name"><large id="stgn" value="85899345940"/><integer id="DBID" value="20"/></record>{_comp_fk_rec("competition", down_to)}</record>',
                    '\t\t\t\t\t</list>',
                    f'\t\t\t\t\t{_comp_fk_rec("joint_competition", down_to)}',
                    "\t\t\t\t</record>",
                ])
            d_lines = [
                "\t\t<record>",
                '\t\t\t<integer id="version" value="999"/>',
                '\t\t\t<string id="type" value="division"/>',
                f'\t\t\t<integer id="level" value="{i}"/>',
                f'\t\t\t<integer id="year" value="{base_year}"/>',
                '\t\t\t<integer id="year_interval" value="1"/>',
                f'\t\t\t<integer id="base_year" value="{base_year}"/>',
                f'\t\t\t<integer id="start_year" value="{sy}"/>',
                '\t\t\t<integer id="discipline_index" value="0"/>',
                date_range_xml,
                f'\t\t\t<integer id="fixture_rules_index" value="0"/>',
                '\t\t\t<string id="file_type" value="comp"/>',
                f'\t\t\t{_comp_fk_rec("competition", dbid)}',
                '\t\t\t<list id="stages">',
                _acmp_league_stage(dbid, int(tier["teams"]), rounds, day_tok, kickoff, up, up_to, down, down_to,
                                   tv_xml=_tv_dates_xml(tier.get("tv_dates") or [], day_tok),
                                   prize_xml=_stage_prize_xml(tier.get("prize_money") or [], int(tier.get("currency", 7))),
                                   league_end=tier.get("league_end"),
                                   bottom_playoff=bp_cfg, top_playoff=tp_cfg),
                *([plof_stage_xml] if plof_stage_xml else []),
                "\t\t\t</list>",
                *(['\t\t\t<boolean id="should_fixture_still_be_televised" value="true"/>'] if tier.get("tv_dates") else []),
                *([
                    '\t\t\t<list id="initial_tv_money">',
                    f'\t\t\t\t<record><string id="type" value="each_team"/><integer id="cash" value="{int(tier["initial_tv_money"])}"/>'
                    f'<unsigned id="currency" value="{int(tier.get("currency", 7))}"/></record>',
                    "\t\t\t</list>",
                ] if tier.get("initial_tv_money") else []),
                # Cash per televised match. A number = one flat rate (England Premier League shape); a list
                # of {cash, min_rep, max_rep} = reputation bands (Germany shape; the band is picked by the
                # two clubs' combined reputation, so rising clubs move into better-paid bands).
                *([
                    '\t\t\t<list id="match_tv_money">',
                    *[f'\t\t\t\t<record><integer id="cash" value="{int(b["cash"])}"/>'
                      f'<unsigned id="currency" value="{int(tier.get("currency", 7))}"/>'
                      + (f'<integer id="minimum_reputation" value="{int(b["min_rep"])}"/>' if b.get("min_rep") is not None else "")
                      + (f'<integer id="maximum_reputation" value="{int(b["max_rep"])}"/>' if b.get("max_rep") is not None else "")
                      + '</record>'
                      for b in (tier["match_tv_money"] if isinstance(tier["match_tv_money"], list)
                                else [{"cash": tier["match_tv_money"]}])],
                    "\t\t\t</list>",
                ] if tier.get("match_tv_money") else []),
                f'\t\t\t<integer id="branch" value="{branch}"/>',
                '\t\t\t<boolean id="comp_inactive" value="false"/>',
                "\t\t</record>",
            ]
            acmp_records.append("\n".join(d_lines))

    # 2b. Youth leagues (custom reserve leagues): the stage takes the parent division's teams of
    # one reserve type each season, so a club's side follows it up and down. Team count is a range
    # (England u21_division shape).
    for y in youth_leagues:
        # cfg "registered": the stage takes the comp's own registered_teams (EFL Trophy shape: club first
        # teams plus chosen sides by reserve_type_1). The list is filled by the caller, which knows the uids
        # of clubs created in db_changes; the compiler writes it empty.
        if y.get("registered"):
            teams_xml = '<list id="teams"><record><string id="id" value="get_registered_teams"/><integer id="info" value="0"/></record></list>'
        else:
            teams_xml = (
                '<list id="teams"><record><string id="id" value="get_division_teams"/>'
                f'{_comp_fk_rec("competition", int(y["source"]))}'
                f'<integer id="reserve_type_1" value="{int(y["reserve_type"])}"/>'
                '<string id="use_higher_team_type" value="no_fallback"/>'
                '<boolean id="ignore_disabled_teams" value="true"/></record></list>'
            )
        acmp_records.append("\n".join([
            "\t\t<record>",
            '\t\t\t<integer id="version" value="999"/>',
            f'\t\t\t<string id="type" value={quoteattr(y["comp_type"])}/>',
            '\t\t\t<integer id="level" value="0"/>',
            f'\t\t\t<integer id="year" value="{base_year}"/>',
            '\t\t\t<integer id="year_interval" value="1"/>',
            f'\t\t\t<integer id="base_year" value="{base_year}"/>',
            f'\t\t\t<integer id="start_year" value="{sy}"/>',
            '\t\t\t<integer id="discipline_index" value="0"/>',
            date_range_xml,
            f'\t\t\t<integer id="fixture_rules_index" value="{y["_fixture_rules_index"]}"/>',
            '\t\t\t<string id="actual_comp_flags" value="reserve_teams_cant_opt_out"/>',
            *(['\t\t\t<string id="description" value="fake comp"/>',
               '\t\t\t<boolean id="is_league_fixtures" value="false"/>',
               '\t\t\t<list id="valid_years"><record><boolean id="comp_fake" value="true"/></record></list>']
              if y.get("fake") else []),
            '\t\t\t<string id="file_type" value="comp"/>',
            f'\t\t\t{_comp_fk_rec("competition", y["_dbid"])}',
            '\t\t\t<list id="stages">',
            _acmp_league_stage(y["_dbid"], int(y["teams"]), int(y.get("rounds", 2)), y["match_day"],
                               int(y["kickoff"]), 0, None, 0, None, teams_xml=teams_xml,
                               team_range=(2, int(y["teams"]))),
            "\t\t\t</list>",
            f'\t\t\t<integer id="branch" value="{branch}"/>',
            '\t\t\t<boolean id="comp_inactive" value="false"/>',
            *(['\t\t\t<list id="registered_teams"/>'] if y.get("registered") else []),
            "\t\t</record>",
        ]))

    # 3. Cups. raw_cups are whole comp files built by the caller from SI's own export (group + knockout
    # cups such as the Torch Cup), passed through verbatim.
    # cfg cup_neutral_stadium: rounds the cups play at the "national" stadium are pinned to this ground
    # instead (England D8 shape: comp-level fixture_stadiums + round stadium_rules=ask_competition), so the
    # nation's national stadium is left for the national team.
    pin = cal.get("cup_neutral_stadium")
    def _pinned(xml: str) -> str:
        if not pin:
            return xml
        out = re.sub(r'<string id="stadium_rules" value="national"\s*/>', '<string id="stadium_rules" value="ask_competition"/>', xml)
        if out == xml:
            return xml
        m = re.search(r'\n(\t+)<boolean id="comp_inactive" value="false"\s*/>', out)
        assert m, "cup file without comp_inactive"
        t = m.group(1)
        block = "\n".join([
            f'{t}<list id="fixture_stadiums">', f"{t}\t<record>", f'{t}\t\t<record id="stadium">',
            f'{t}\t\t\t<unsigned id="id" value="1936749428"/>',
            f'{t}\t\t\t<large id="stad" value="{int(pin["uid"])}"/>', f'{t}\t\t\t<integer id="DBID" value="{int(pin["dbid"])}"/>',
            f"{t}\t\t</record>", f'{t}\t\t<list id="home_team"/>', f'{t}\t\t<list id="away_team"/>', f"{t}\t</record>",
            f"{t}</list>"])
        return out[:m.end()] + "\n" + block + out[m.end():]
    for rc in cal.get("raw_cups") or []:
        acmp_records.append(_pinned(rc["xml"]))
    for c, c_dbid in resolved_cups:
        if c_dbid:
            acmp_records.append(_pinned(_render_cup(
                c, c_dbid, int(tiers[0]["_dbid"]), lambda x: comp_uids.get(int(x), int(x)), sm, base_year, branch)))

    return acmp_records


def _with_gate_receipts(xml_doc: str, split: dict | None) -> str:
    """cfg gate_receipts {"home_team", "away_team", "neutral": (home, away)}: Gate Receipt Rules on every comp
    file (England D8 list shape), one row per stage by the stage's own index. Rounds at a neutral ground
    (stadium_rules ask_competition / national / neutral) get a sub-stage row with the neutral split; a stage
    made only of such rounds gets the neutral split outright. No list = FM splits the gate."""
    if not split:
        return xml_doc
    neutral_rules = {"ask_competition", "national", "neutral"}
    def row(ind, idx, h, a, sub=None):
        sub_xml = ""
        if sub is not None:
            sub_xml = "".join(f'<{c.tag} id="{c.get("id")}" value="{c.get("value")}"/>' for c in sub)
            sub_xml = f'<record id="sub_stage_name">{sub_xml}</record>'
        return f'{ind}\t<record><integer id="index" value="{idx}"/>{sub_xml}<integer id="home_team" value="{h}"/><integer id="away_team" value="{a}"/></record>\n'
    lists = []
    for rec in ET.fromstring(xml_doc).iter("record"):
        ft = rec.find("string[@id='file_type']")
        if ft is None or ft.get("value") != "comp":
            continue
        rows = []
        for k, st in enumerate(rec.find("list[@id='stages']") or []):
            idx = int(st.find("integer[@id='index']").get("value")) if st.find("integer[@id='index']") is not None else k
            rnds = list(st.find("list[@id='rounds']") or [])
            neutral = [r for r in rnds if (sr := r.find("string[@id='stadium_rules']")) is not None and sr.get("value") in neutral_rules]
            if rnds and len(neutral) == len(rnds):
                rows.append((idx, *split["neutral"], None))
                continue
            rows.append((idx, split["home_team"], split["away_team"], None))
            rows += [(idx, *split["neutral"], r.find("record[@id='stage_name']")) for r in neutral]
        lists.append(rows or [(0, split["home_team"], split["away_team"], None)])
    tags = list(re.finditer(r'(\t*)<string id="file_type" value="comp"\s*/>\n', xml_doc))
    assert len(tags) == len(lists), (len(tags), len(lists))
    for m, rows in reversed(list(zip(tags, lists))):
        ind = m.group(1)
        body = "".join(row(ind, *r) for r in rows)
        xml_doc = xml_doc[:m.end()] + f'{ind}<list id="gate_receipts">\n{body}{ind}</list>\n' + xml_doc[m.end():]
    return xml_doc


def _with_raw_db_changes(db_changes_xml: str, raw: list[str]) -> str:
    """Append editor-shaped db_changes records verbatim (cfg raw_db_changes): for tables or client
    fields the entity compiler does not cover, copied from a real editor export (awards, nation
    national-team attendance)."""
    if not raw:
        return db_changes_xml
    i = db_changes_xml.rstrip().rfind("</list>")
    assert i > 0, "db_changes list not closed"
    return db_changes_xml[:i].rstrip() + "\n" + "\n".join(r.rstrip("\n") for r in raw) + "\n\t" + db_changes_xml[i:]


def _bind_tier_dbids(tiers: list[dict]) -> None:
    for tier in tiers:
        if tier.get("dbid") is None:
            raise ValueError(f"tier {tier.get('name')!r} needs an explicit dbid")
        tier["_dbid"] = int(tier["dbid"])
        for ch in tier.get("children") or []:
            if ch.get("dbid") is None:
                raise ValueError(f"child {ch.get('name')!r} needs an explicit dbid")
            ch["_dbid"] = int(ch["dbid"])


def _render_womens_files(
    cfg: dict,
    entity_map: dict,
    nation_dbid: int,
    nation_uid: int,
    s_day: int,
    s_mon: str,
    s_start: tuple[int, int, int],
    s_end: tuple[int, int, int],
    rng: random.Random,
    index_path: Path | None,
) -> list[str]:
    """Second nation file (PLgn=female) plus its comp files, appended after the men's files."""
    w = cfg["womens"]
    tiers = w["tiers"]
    _bind_tier_dbids(tiers)
    comp_map = entity_map.get("comp", {})
    comp_uids: dict[int, int] = {int(pair[0]): int(pair[1]) for pair in comp_map.values()}
    needed: list[int] = []
    for tier in tiers:
        needed.append(int(tier["_dbid"]))
        needed.extend(int(ch["_dbid"]) for ch in tier.get("children") or [])
    for cup in w.get("cups") or []:
        if cup.get("dbid"):
            needed.append(int(cup["dbid"]))
    for rl in (w.get("reserve_rules") or {}).get("reserve_leagues") or []:
        for key in ("competition", "competition_2"):
            val = rl.get(key)
            if isinstance(val, int) or (isinstance(val, str) and str(val).isdigit()):
                needed.append(int(val))
    for dbid in needed:
        if dbid not in comp_uids:
            hit = db_index.get_by_dbid("comp", dbid, index_path=index_path)
            if hit:
                comp_uids[dbid] = int(hit["uid"])
    div_levels = [
        "\n".join([
            "\t\t\t\t<record>",
            f'\t\t\t\t\t<large id="competition" value="{tier["_dbid"]}"/>',
            '\t\t\t\t\t<list id="verf"><string value="27.0.0"/></list>',
            "\t\t\t\t</record>",
        ])
        for tier in tiers
    ]
    cal = {k: v for k, v in cfg.items() if k != "womens"}
    cal.update(w)
    cal["raw_cups"] = list(w.get("raw_cups") or [])
    return _render_advanced_files(
        tiers,
        list(w.get("cups") or []),
        nation_dbid,
        nation_uid,
        s_day,
        s_mon,
        s_start,
        s_end,
        comp_map,
        comp_uids,
        div_levels,
        w.get("reserve_rules"),
        rng,
        cal,
    )


def _resolve_comp_ref(
    ref: int | str,
    comp_name_to_dbid: dict[str, int],
    nation_dbid: int,
    idx_path: Path,
) -> int:
    if isinstance(ref, int) or (isinstance(ref, str) and ref.strip().isdigit()):
        return int(ref)
    key = str(ref).strip().lower()
    if key in comp_name_to_dbid:
        return comp_name_to_dbid[key]
    if idx_path.exists():
        hits = db_index.lookup("comp", str(ref).strip(), nation_dbid=nation_dbid, index_path=idx_path)
        exact = [h for h in hits if h["name"].lower() == key or (h.get("short_name") or "").lower() == key]
        if exact:
            return int(exact[0]["dbid"])
        if hits:
            return int(hits[0]["dbid"])
    raise ValueError(f"could not resolve competition reference: {ref!r}")


def _index_divisions_known(idx_path: Path) -> bool:
    """True only when the SQLite index exists and exposes division_dbid (empty is known; missing is not)."""
    if not idx_path.exists():
        return False
    import sqlite3

    conn = sqlite3.connect(str(idx_path))
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
        return "division_dbid" in cols
    finally:
        conn.close()


def _resolve_club_update_dbid(
    ent: dict,
    attrs: dict,
    nation_dbid: int,
    idx_path: Path,
) -> int | None:
    """Resolve an update club identity like DbChangesCompiler (dbid / match / name)."""
    if ent.get("dbid") is not None:
        return int(ent["dbid"])
    target = ent.get("match") or attrs.get("name") or attrs.get("Cnam")
    if target is None:
        return None
    if isinstance(target, int) or (isinstance(target, str) and str(target).strip().isdigit()):
        return int(str(target).strip())
    if not idx_path.exists():
        return None
    name = str(target).strip()
    gender = int(ent.get("gender") or 0)
    hits = db_index.lookup(
        "club", name, nation_dbid=nation_dbid, gender=gender, limit=5, index_path=idx_path
    )
    exact = [
        h
        for h in hits
        if h["name"].lower() == name.lower() or (h.get("short_name") or "").lower() == name.lower()
    ]
    pick = exact[0] if exact else (hits[0] if len(hits) == 1 else None)
    if pick is None and nation_dbid is not None:
        hits2 = db_index.lookup("club", name, gender=gender, limit=5, index_path=idx_path)
        exact2 = [
            h
            for h in hits2
            if h["name"].lower() == name.lower() or (h.get("short_name") or "").lower() == name.lower()
        ]
        if len(exact2) == 1:
            pick = exact2[0]
    return int(pick["dbid"]) if pick else None


def _adv_cal_date(raw, start_month: int, base_year: int = 2000) -> dt.date:
    """Match advanced renderer calendar: base year 2000 with month-before-start rollover."""
    d, m, _y = _date_attrs(raw)
    return dt.date(base_year + (1 if m < start_month else 0), m, d)


def verify_semantics(
    cfg: dict,
    tiers: list[dict],
    entities: list[dict],
    comp_name_to_dbid: dict[str, int],
    nation_dbid: int,
    idx_path: Path,
) -> dict:
    """L2.5 pre-compile semantic validator catching team-count, cup, pro/rel, date, and gender faults."""
    errors: list[str] = []
    warnings: list[str] = []
    if nation_dbid in db_index.ENGINE_BLOCKED_NATIONS:
        reason = db_index.ENGINE_BLOCKED_NATIONS[nation_dbid]
        slots = ", ".join(str(k) for k in db_index.CLEAN_EXTINCT_NATION_SLOTS)
        errors.append(
            f"nation_dbid {nation_dbid} is engine-blocked ({reason}); use a clean extinct "
            f"nation slot instead ({slots})"
        )
    division_counts: dict[str, dict] = {}
    has_index = idx_path.exists()
    divisions_known = _index_divisions_known(idx_path)

    # Track club division mutations from entities (updates only when a division field is present)
    club_new_div: dict[int, int | None] = {}
    created_in_div: dict[int, list[str]] = {}
    for ent in entities:
        tbl = ent.get("table") or ent.get("type")
        if tbl != "club":
            continue
        mode = ent.get("mode") or ent.get("action") or "update"
        attrs = ent.get("attrs") or ent.get("columns") or {}
        # Flat entity keys outside reserved metadata (same as DbChangesCompiler)
        reserved = {
            "table", "type", "mode", "action", "match", "dbid", "uid", "rdui",
            "dcty", "nation", "gender", "attrs", "columns",
        }
        flat_attrs = {k: v for k, v in ent.items() if k not in reserved and k not in attrs}
        attrs = {**flat_attrs, **attrs}
        has_div_field = "division" in attrs or "Cdvi" in attrs
        div_raw = attrs.get("division", attrs.get("Cdvi"))
        div_dbid: int | None = None
        if div_raw is not None and str(div_raw).strip() != "":
            try:
                div_dbid = _resolve_comp_ref(div_raw, comp_name_to_dbid, nation_dbid, idx_path)
            except ValueError:
                div_dbid = None
        if mode == "create":
            if div_dbid is not None:
                cname = attrs.get("name") or attrs.get("Cnam") or "(new club)"
                created_in_div.setdefault(div_dbid, []).append(str(cname))
        elif has_div_field:
            cdbid = _resolve_club_update_dbid(ent, attrs, nation_dbid, idx_path)
            if cdbid is not None:
                club_new_div[int(cdbid)] = div_dbid

    # Map division DBID -> configured team capacity
    div_capacity: dict[int, int] = {}
    all_divs: list[tuple[str, int, int, bool]] = []  # (name, dbid, expected_teams, is_minted)
    for tier in tiers:
        if tier.get("children"):
            for ch in tier["children"]:
                if ch.get("_dbid") and ch.get("teams") is not None:
                    d = int(ch["_dbid"])
                    t = int(ch["teams"])
                    div_capacity[d] = t
                    all_divs.append((ch["name"], d, t, bool(ch.get("create"))))
            if tier.get("_dbid"):
                div_capacity[int(tier["_dbid"])] = sum(int(ch.get("teams", 0)) for ch in tier["children"])
        elif tier.get("_dbid") and tier.get("teams") is not None:
            d = int(tier["_dbid"])
            t = int(tier["teams"])
            div_capacity[d] = t
            all_divs.append((tier["name"], d, t, bool(tier.get("create"))))

    # 1. Effective division team count: always compare when base is known; unknown ≠ zero
    for dname, ddbid, expected, is_minted in all_divs:
        if not is_minted and not divisions_known:
            division_counts[str(ddbid)] = {
                "name": dname,
                "required": expected,
                "status": "unknown",
            }
            continue
        base_rows = [] if is_minted else db_index.get_division_clubs(ddbid, index_path=idx_path)
        base_map = {int(r["dbid"]): r["name"] for r in base_rows}
        moved_out = {cid for cid in base_map if cid in club_new_div and club_new_div[cid] != ddbid}
        moved_in = {cid for cid, target in club_new_div.items() if target == ddbid and cid not in base_map}
        created = created_in_div.get(ddbid, [])
        effective_count = len(base_map) - len(moved_out) + len(moved_in) + len(created)
        division_counts[str(ddbid)] = {
            "name": dname,
            "required": expected,
            "status": "known",
            "base": len(base_map),
            "moved_out": len(moved_out),
            "moved_in": len(moved_in),
            "created": len(created),
            "effective": effective_count,
        }
        if effective_count != expected:
            untouched = [f"{cid} ({nm})" for cid, nm in sorted(base_map.items()) if cid not in club_new_div]
            extra_hint = ""
            if untouched and effective_count > expected:
                extra_hint = f"; untouched base-DB clubs still in division: {', '.join(untouched[:10])}"
            errors.append(
                f"division {dname!r} ({ddbid}): requires {expected} teams, effective count is {effective_count}"
                f" (base={len(base_map)}, moved_out={len(moved_out)}, moved_in={len(moved_in)}, created={len(created)})"
                f"{extra_hint}"
            )

    # 2. Cup team-source capacity check
    top_dbid = int(tiers[0]["_dbid"]) if tiers and tiers[0].get("_dbid") else None
    div_source_ids = {"get_division_teams", "get_best_division_teams", "get_random_division_teams"}
    for cup in cfg.get("cups") or []:
        req_teams = int(cup["teams"])
        sources = cup.get("team_sources") or (
            [{"id": "get_best_division_teams", "competition": top_dbid, "number_teams": req_teams}]
            if top_dbid is not None
            else []
        )
        if sources and all(ts.get("id") in div_source_ids and ts.get("competition") is not None for ts in sources):
            total_avail = 0
            known_all = True
            for ts in sources:
                c_dbid = int(ts["competition"])
                cap = div_capacity.get(c_dbid)
                if cap is None and divisions_known:
                    cap = len(db_index.get_division_clubs(c_dbid, index_path=idx_path))
                if cap is None:
                    known_all = False
                    break
                if ts["id"] == "get_division_teams":
                    total_avail += cap
                else:
                    n_req = int(ts["number_teams"]) if ts.get("number_teams") is not None else cap
                    total_avail += min(n_req, cap)
            if known_all and total_avail < req_teams:
                errors.append(
                    f"cup {cup['name']!r}: requires {req_teams} teams, but team_sources can supply at most {total_avail}"
                )

    # 3. Flat adjacent automatic pro/rel + paired advanced playoffs
    _sd, sm, _sy = _date_attrs(cfg["season_start"])
    season_start_cal = _adv_cal_date(cfg["season_start"], sm)
    season_end_cal = _adv_cal_date(cfg["season_end"], sm)
    for i in range(len(tiers) - 1):
        upper, lower = tiers[i], tiers[i + 1]
        if upper.get("children") or lower.get("children"):
            continue
        rel = int(upper.get("relegation_places", 0))
        pro = int(lower.get("promotion_places", 0))
        if rel != pro:
            errors.append(
                f"pro/rel mismatch between {upper['name']!r} (relegation_places={rel}) "
                f"and {lower['name']!r} (promotion_places={pro})"
            )
        bp = upper.get("bottom_playoff")
        tp = lower.get("top_playoff")
        if not bp and not tp:
            continue
        if not (isinstance(bp, dict) and isinstance(tp, dict)):
            errors.append(
                f"unpaired flat playoff between {upper['name']!r} and {lower['name']!r}: "
                f"need both upper.bottom_playoff and lower.top_playoff"
            )
            continue
        bp_n = int(bp.get("places", 0))
        tp_n = int(tp.get("places", 0))
        if bp_n <= 0 or tp_n <= 0 or bp_n != tp_n:
            errors.append(
                f"playoff places mismatch between {upper['name']!r} (bottom_playoff.places={bp_n}) "
                f"and {lower['name']!r} (top_playoff.places={tp_n}); need same positive places"
            )
        else:
            stage_teams = bp_n + tp_n
            u_cap = int(upper.get("teams") or 0)
            l_cap = int(lower.get("teams") or 0)
            u_need = rel + bp_n
            l_need = pro + tp_n
            if u_cap < u_need or l_cap < l_need or stage_teams != bp_n * 2:
                errors.append(
                    f"playoff stage source capacity between {upper['name']!r} and {lower['name']!r}: "
                    f"stage needs {bp_n * 2} teams (places={bp_n}), "
                    f"upper supplies {u_cap} for need {u_need}, lower supplies {l_cap} for need {l_need}"
                )
            if "date_leg1" not in bp or "date_leg2" not in bp:
                errors.append(
                    f"playoff dates for {upper['name']!r}/{lower['name']!r}: "
                    "both date_leg1 and date_leg2 are required for a two-legged playoff"
                )
            else:
                u_end = _adv_cal_date(upper.get("league_end") or cfg["season_end"], sm)
                l_end = _adv_cal_date(lower.get("league_end") or cfg["season_end"], sm)
                leg1 = _adv_cal_date(bp["date_leg1"], sm)
                leg2 = _adv_cal_date(bp["date_leg2"], sm)
                if not (u_end < leg1 and l_end < leg1):
                    errors.append(
                        f"playoff dates for {upper['name']!r}/{lower['name']!r}: "
                        f"both league_end ({u_end.isoformat()}, {l_end.isoformat()}) must precede leg1 {leg1.isoformat()}"
                    )
                if not (leg1 < leg2):
                    errors.append(
                        f"playoff dates for {upper['name']!r}/{lower['name']!r}: "
                        f"leg1 {leg1.isoformat()} must precede leg2 {leg2.isoformat()}"
                    )
                if not (season_start_cal <= leg1 and leg2 <= season_end_cal):
                    errors.append(
                        f"playoff dates for {upper['name']!r}/{lower['name']!r}: "
                        f"legs [{leg1.isoformat()}, {leg2.isoformat()}] outside season "
                        f"[{season_start_cal.isoformat()}, {season_end_cal.isoformat()}]"
                    )

    # 4. Cup round dates inside season window (absolute calendar years)
    csd, csm, csy = _date_attrs(cfg["season_start"])
    ced, cem, cey = _date_attrs(cfg["season_end"])
    season_start_d = dt.date(csy, csm, csd)
    season_end_d = dt.date(cey, cem, ced)
    for cup in cfg.get("cups") or []:
        for ri, rnd in enumerate(cup.get("rounds") or []):
            round_dates = {}
            for key in ("date", "date_2"):
                if key not in rnd:
                    continue
                rd, rm, ry = _date_attrs(rnd[key])
                rdate = dt.date(ry, rm, rd)
                round_dates[key] = rdate
                if not (season_start_d <= rdate <= season_end_d):
                    errors.append(
                        f"cup {cup['name']!r} round {ri + 1} {key} {rdate.isoformat()} outside season "
                        f"[{season_start_d.isoformat()}, {season_end_d.isoformat()}]"
                    )
            if len(round_dates) == 2 and round_dates["date"] >= round_dates["date_2"]:
                errors.append(
                    f"cup {cup['name']!r} round {ri + 1}: date {round_dates['date'].isoformat()} "
                    f"must precede date_2 {round_dates['date_2'].isoformat()}"
                )

    # 5. Gender alignment for explicitly assigned existing clubs
    want_gender = 1 if str(cfg.get("gender", "male")).lower() == "female" else 0
    if has_index and club_new_div:
        tier_dbids = {d for _, d, _, _ in all_divs}
        for cid, target in club_new_div.items():
            if target not in tier_dbids:
                continue
            hit = db_index.get_by_dbid("club", cid, index_path=idx_path)
            if hit is not None and int(hit.get("gender", 0)) != want_gender:
                errors.append(
                    f"club {cid} ({hit['name']!r}) has gender={hit['gender']}, "
                    f"expected {want_gender} ({cfg.get('gender', 'male')}) for division {target}"
                )

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "division_counts": division_counts,
    }


def compile_bundle(
    config_path: Path,
    output_path: Path | None = None,
    index_path: Path | None = None,
    seed: int = 42,
    strict_semantics: bool = True,
) -> dict:
    """Compile a declarative pyramid.json + sibling entity CSVs into FM27 import XML."""
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    validate_pyramid_config(cfg)

    bundle_dir = config_path.parent
    rng = random.Random(seed)
    idx_path = index_path or paths.db_index_path()
    compiler = dcc.DbChangesCompiler(index_path=idx_path, rng=rng)

    # 1. Resolve nation DBID
    nation_dbid, _ = compiler._resolve_entity("nation", cfg["nation"])

    # 2. Load sibling CSV entities (cities, stadiums) before minting pyramid comps,
    # and keep comps.csv AFTER comp_creates so db_changes creates 2000590541..548 in strict order.
    entities: list[dict] = []
    for tbl, fname, mode_key in (
        ("city", "cities.csv", "cities_mode"),
        ("stadium", "stadiums.csv", "stadiums_mode"),
    ):
        p = bundle_dir / fname
        if p.exists():
            entities.extend(
                dcc.load_csv_entities(tbl, p, mode=cfg.get(mode_key, "create"), nation=nation_dbid)
            )
    csv_comps: list[dict] = []
    comps_p = bundle_dir / "comps.csv"
    if comps_p.exists():
        csv_comps = dcc.load_csv_entities("comp", comps_p, mode=cfg.get("comps_mode", "create"), nation=nation_dbid)

    # 3. Mint or resolve every tier & child competition
    tiers = cfg["tiers"]
    comp_creates: list[dict] = []
    for t_idx, tier in enumerate(tiers, start=1):
        if tier.get("dbid") and not tier.get("create"):
            tier["_dbid"] = int(tier["dbid"])
        else:
            # Try resolving existing comp in this nation unless create=True
            resolved = None
            if not tier.get("create"):
                hits = db_index.lookup("comp", tier["name"], nation_dbid=nation_dbid, index_path=idx_path)
                exact = [h for h in hits if h["name"].lower() == tier["name"].lower()]
                if exact:
                    resolved = int(exact[0]["dbid"])
            if resolved is not None:
                tier["_dbid"] = resolved
            else:
                new_id = db_index.allocate_free_dbids(
                    "comp",
                    1,
                    start_after=compiler.next_dbid_cursor.get("comp"),
                    index_path=idx_path,
                )[0]
                compiler.next_dbid_cursor["comp"] = new_id
                tier["_dbid"] = new_id
                comp_creates.append(
                    {
                        "table": "comp",
                        "mode": "create",
                        "dbid": new_id,
                        "nation": nation_dbid,
                        "attrs": {
                            "name": tier["name"],
                            "short_name": tier.get("short_name", tier["name"][:25]),
                            "nation": nation_dbid,
                            "level": t_idx,
                            "reputation": int(tier.get("reputation", max(10, 150 - t_idx * 25))),
                        },
                    }
                )
        for ch in tier.get("children") or []:
            if ch.get("dbid") and not ch.get("create"):
                ch["_dbid"] = int(ch["dbid"])
            else:
                new_cid = db_index.allocate_free_dbids(
                    "comp",
                    1,
                    start_after=compiler.next_dbid_cursor.get("comp"),
                    index_path=idx_path,
                )[0]
                compiler.next_dbid_cursor["comp"] = new_cid
                ch["_dbid"] = new_cid
                comp_creates.append(
                    {
                        "table": "comp",
                        "mode": "create",
                        "dbid": new_cid,
                        "nation": nation_dbid,
                        "attrs": {
                            "name": ch["name"],
                            "short_name": ch.get("short_name", ch["name"][:25]),
                            "nation": nation_dbid,
                            "parent_comp": tier["_dbid"],
                            "level": t_idx,
                            **({"reputation": int(ch["reputation"])} if ch.get("reputation") is not None else {}),
                        },
                    }
                )

    entities.extend(comp_creates)
    entities.extend(csv_comps)

    # 4. Load clubs.csv (after competitions exist in batch!)
    clubs_csv = bundle_dir / "clubs.csv"
    if clubs_csv.exists():
        club_mode = cfg.get("clubs_mode", "update")
        entities.extend(dcc.load_csv_entities("club", clubs_csv, mode=club_mode, nation=nation_dbid))
    if cfg.get("entities"):
        entities.extend(cfg["entities"])

    db_changes_xml, entity_map = compiler.compile_xml(entities)

    # Resolve any named competition references inside cup team_sources
    comp_map = entity_map.get("comp", {})
    comp_name_to_dbid: dict[str, int] = {}
    for cname, (cdbid, _cuid) in comp_map.items():
        comp_name_to_dbid[cname.strip().lower()] = int(cdbid)
    for tier in tiers:
        for obj in [tier, *(tier.get("children") or [])]:
            if obj.get("_dbid"):
                comp_name_to_dbid[obj["name"].strip().lower()] = int(obj["_dbid"])
                if obj.get("short_name"):
                    comp_name_to_dbid[obj["short_name"].strip().lower()] = int(obj["_dbid"])
    for c in (cfg.get("cups") or []):
        for ts in (c.get("team_sources") or []):
            if ts.get("competition") is not None:
                ts["competition"] = _resolve_comp_ref(ts["competition"], comp_name_to_dbid, nation_dbid, idx_path)

    # L2.5 semantic verification (team counts, cup capacity, pro/rel, dates, gender)
    sem_res = verify_semantics(cfg, tiers, entities, comp_name_to_dbid, nation_dbid, idx_path)
    if strict_semantics and not sem_res["ok"]:
        raise ValueError("semantic validation failed:\n  - " + "\n  - ".join(sem_res["errors"]))

    # 5. Build rule_group + files XML
    s_start = _date_attrs(cfg["season_start"])
    s_end = _date_attrs(cfg["season_end"])
    s_day, s_mon = _check_season_update_day(
        int(cfg["season_update_day"]["day"]),
        cfg["season_update_day"]["month"],
        season_end=dt.date(s_end[2], s_end[1], s_end[0]),
    )

    advanced_mode = cfg.get("rules_mode") == "advanced"
    nation_hit = db_index.get_by_dbid("nation", nation_dbid, index_path=idx_path)
    nation_uid = int(nation_hit["uid"]) if nation_hit else nation_dbid

    league_xmls = []
    for i, tier in enumerate(tiers):
        up_to = tiers[i - 1]["_dbid"] if i > 0 else None
        down_to = tiers[i + 1]["_dbid"] if i + 1 < len(tiers) else None
        league_xmls.append(
            _render_league_comp(
                tier, tier["_dbid"], up_to, down_to, s_start, s_end, rng, advanced_mode=advanced_mode
            )
        )

    comp_map = entity_map.get("comp", {})
    comp_uids: dict[int, int] = {int(db): int(u) for db, u in comp_map.values()}
    for tier in tiers:
        for obj in [tier, *(tier.get("children") or [])]:
            dbid = int(obj["_dbid"])
            if dbid not in comp_uids:
                hit = db_index.get_by_dbid("comp", dbid, index_path=idx_path)
                if hit:
                    comp_uids[dbid] = int(hit["uid"])
    for c in (cfg.get("cups") or []):
        c_dbid = c.get("dbid")
        if not c_dbid and c["name"] in comp_map:
            c_dbid = comp_map[c["name"]][0]
        if c_dbid and int(c_dbid) not in comp_uids:
            hit = db_index.get_by_dbid("comp", int(c_dbid), index_path=idx_path)
            if hit:
                comp_uids[int(c_dbid)] = int(hit["uid"])

    cup_xmls = []
    for c in (cfg.get("cups") or []):
        c_dbid = c.get("dbid")
        if not c_dbid and c["name"] in comp_map:
            c_dbid = comp_map[c["name"]][0]
        if advanced_mode:
            if c_dbid:
                cup_xmls.append(_render_active_comp_cup_stub(int(c_dbid)))
        else:
            cup_xmls.append(_render_cup_comp(c, resolved_dbid=c_dbid))

    div_levels = []
    for tier in tiers:
        row = [
            "\t\t\t\t<record>",
            f'\t\t\t\t\t<large id="competition" value="{tier["_dbid"]}"/>',
            '\t\t\t\t\t<list id="verf"><string value="27.0.0"/></list>',
        ]
        row.append("\t\t\t\t</record>")
        div_levels.append("\n".join(row))

    desc = escape(cfg.get("description", f"{cfg['nation']} compiled pyramid"))
    author = escape(cfg.get("author", "fm27-editor-mcp"))
    now = dt.datetime.now()

    rule_group_lines: list[str] = []
    if not advanced_mode:
        rule_group_lines = [
            '\t<record id="rule_group">',
            f'\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            '\t\t<boolean id="use_game_rules" value="false"/>',
            '\t\t<record id="season_update_day">',
            f'\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            f'\t\t\t<integer id="day_of_month" value="{s_day}"/>',
            f'\t\t\t<string id="month" value="{s_mon}"/>',
            "\t\t</record>",
            f'\t\t<date id="start_date" day="{s_start[0]}" month="{s_start[1]}" year="{s_start[2]}" time="0"/>',
            f'\t\t<date id="end_date" day="{s_end[0]}" month="{s_end[1]}" year="{s_end[2]}" time="0"/>',
            f'\t\t<unsigned id="nation" value="{nation_dbid}"/>',
            '\t\t<list id="transfer_windows"/>',
            '\t\t<boolean id="uses_bosman_rules" value="false"/>',
            '\t\t<record id="discipline_rules">',
            f'\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            '\t\t\t<record id="accumulative_method">',
            f'\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            '\t\t\t\t<string id="sequence" value="2_3_4"/>',
            '\t\t\t\t<integer id="games_banned" value="1"/>',
            '\t\t\t\t<string id="start_date" value="immediate"/>',
            "\t\t\t</record>",
            '\t\t\t<record id="red_card_info">',
            f'\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            '\t\t\t\t<string id="red_card_rule" value="x_match_per_red_card"/>',
            '\t\t\t\t<integer id="games_banned" value="1"/>',
            "\t\t\t</record>",
            "\t\t</record>",
            '\t\t<list id="league_comps">',
            "\n".join(league_xmls),
            "\t\t</list>",
            '\t\t<list id="cup_comps">' if cup_xmls else '\t\t<list id="cup_comps"/>',
            *(["\n".join(cup_xmls), "\t\t</list>"] if cup_xmls else []),
            '\t\t<boolean id="free_transfers_can_join_outside_window" value="true"/>',
            '\t\t<boolean id="loan_players_can_join_outside_window" value="false"/>',
            '\t\t<list id="secondary_league_comps"/>',
            *([_render_reserve_rules(cfg["reserve_rules"])] if cfg.get("reserve_rules") else []),
            "\t</record>",
        ]

    if advanced_mode:
        file_records = _render_advanced_files(
            tiers,
            cfg.get("cups") or [],
            nation_dbid,
            nation_uid,
            s_day,
            s_mon,
            s_start,
            s_end,
            comp_map,
            comp_uids,
            div_levels,
            cfg.get("reserve_rules"),
            rng,
            cfg,
        )
        if cfg.get("womens"):
            file_records.extend(_render_womens_files(
                cfg, entity_map, nation_dbid, nation_uid, s_day, s_mon, s_start, s_end, rng, idx_path,
            ))
    else:
        g, br, subf = _rules_identity(cfg)
        file_records = [
            "\t\t<record>",
            '\t\t\t<string id="file_type" value="nation"/>',
            f'\t\t\t<integer id="nation" value="{nation_dbid}"/>',
            '\t\t\t<record id="season_update_day">',
            f'\t\t\t\t<unsigned id="id" value="{rng.randint(100000000, 2000000000)}"/>',
            f'\t\t\t\t<integer id="day_of_month" value="{s_day}"/>',
            f'\t\t\t\t<string id="month" value="{s_mon}"/>',
            "\t\t\t</record>",
            '\t\t\t<list id="division_levels">',
            "\n".join(div_levels),
            "\t\t\t</list>",
            f'\t\t\t<integer id="branch" value="{br}"/>',
            '\t\t\t<string id="version" value="1"/>',
            f'\t\t\t<string id="PLgn" value="{g}"/>',
            *([f'\t\t\t<string id="SubF" value={quoteattr(subf)}/>'] if subf else []),
            "\t\t</record>",
        ]

    xml_doc = "\n".join(
        [
            "<record>",
            '\t<list id="verf">',
            '\t\t<string value="27.0.0"/>',
            "\t</list>",
            '\t<integer id="XSvC" value="50"/>',
            '\t<string id="EdBr" value="fm27-rel-04-update1"/>',
            f'\t<date id="EdDt" day="{now.day}" month="{now.month}" year="{now.year}" time="{now.hour:02d}{now.minute:02d}"/>',
            '\t<integer id="version" value="3756"/>',
            '\t<integer id="rule_group_version" value="1687"/>',
            '\t<boolean id="beta" value="false"/>',
            '\t<string id="orvs" value="2700"/>',
            '\t<string id="svvs" value="2700"/>',
            f'\t<string id="description" value="{desc}"/>',
            f'\t<string id="author" value="{author}"/>',
            *rule_group_lines,
            '\t<list id="files">',
            *file_records,
            "\t</list>",
            '\t<string id="EDvb" value="1"/>',
            '\t<string id="EDfb" value=""/>',
            _with_raw_db_changes(db_changes_xml, cfg.get("raw_db_changes") or []).rstrip("\n"),
            "</record>\n",
        ]
    )

    xml_doc = _with_gate_receipts(xml_doc, cfg.get("gate_receipts"))

    # 6. Validate XML well-formedness + rules tree (tags, types, ranges, envelope)
    ET.fromstring(xml_doc)
    rules_only = re.sub(
        r'\t<list id="db_changes">.*?</list>\n',
        '\t<list id="db_changes"/>\n',
        xml_doc,
        flags=re.S,
    )
    import tempfile
    import os
    fd, tmp_rules = tempfile.mkstemp(suffix=".xml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(rules_only)
        tree_res = fmf_tree.check_file(Path(tmp_rules), fmf_tree.load_tree())
    finally:
        os.unlink(tmp_rules)

    # `currency`, `DBID`, and `stgn` are sub-tags serialized by FM27 Editor inside `cash`,
    # FK `<record id="competition">`, and `<record id="stage_name">` wrappers.
    # `id_1`/`id_2` name fixture dates inside SI's own cup files (format.fmf has them as quoted ids).
    # `registered_teams` is filled after compile (School League). Prize and reserve tags below are the
    # record/integer shape SI's own cup and reserve files use; the schema lists the scalar form only.
    _si_unknown = ("currency", "DBID", "stgn", "id_1", "id_2", "registered_teams")
    _si_tags = {
        ("prize_money", "record"), ("reserve_type_1", "integer"),
        ("win_prize_money", "record"), ("draw_prize_money", "record"),
        ("winner_prize_money", "record"), ("loser_prize_money", "record"),
    }
    real_unknown = [u for u in tree_res["unknown_ids"] if u not in _si_unknown]
    real_wrong = [w for w in tree_res["wrong_tag"] if (w["id"], w["tag"]) not in _si_tags]
    ok = (
        not real_unknown
        and not real_wrong
        and not tree_res["range_errors"]
        and not tree_res["enum_used_as_id"]
    )
    tree_res["unknown_ids"] = real_unknown
    tree_res["wrong_tag"] = real_wrong
    tree_res["ok"] = ok

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(xml_doc, encoding="utf-8")

    return {
        "ok": ok and sem_res["ok"],
        "nation_dbid": nation_dbid,
        "tiers": len(tiers),
        "minted_comps": len(comp_creates),
        "entities": {k: len(v) for k, v in entity_map.items()},
        "semantic_check": sem_res,
        "tree_check": tree_res,
        "xml": xml_doc if output_path is None else str(output_path),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("compile", help="Compile pyramid.json bundle -> FM27 import XML")
    p.add_argument("config", type=Path)
    p.add_argument("-o", "--output", type=Path, required=True)
    p.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    res = compile_bundle(args.config, args.output, seed=args.seed)
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["ok"] else 1)
