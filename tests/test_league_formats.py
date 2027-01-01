"""Test chopped leagues and the leagues played during the NFL playoffs."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta
import logging
from typing import Any
from unittest.mock import MagicMock, call

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sleeper.api import (
    SleeperConnectionError,
    SleeperGame,
    SleeperLeague,
    SleeperMatchup,
    SleeperProjection,
    SleeperRoster,
    SleeperSportState,
)
from custom_components.sleeper.const import (
    DOMAIN,
    IDLE_SEASON_UPDATE_INTERVAL,
    LEAGUE_REFRESH_INTERVAL,
    LIVE_UPDATE_INTERVAL,
)
from custom_components.sleeper.coordinator import (
    SleeperCoordinator,
    league_device_identifier,
)
from custom_components.sleeper.models import SleeperLeagueData

from .conftest import (
    LEAGUE_ID,
    PREDRAFT_LEAGUE_ID,
    TEST_USER_ID,
    async_poll,
    matchups_for,
    rosters_for,
)

CHOPPED_LEAGUE_ID = "1262207133378695168"
PLAYOFF_LEAGUE_ID = "1444738487050829824"
OPPONENT_KEYS = (
    "record",
    "points_against",
    "opponent_points",
    "opponent_projected_points",
    "win_probability",
    "opponent",
)
CHOP_KEYS = ("chop_status", "chop_margin", "projected_chop_margin")

# The settings that tell the formats apart, as Sleeper answers them.
CHOPPED = {"type": 3, "waiver_type": 2, "waiver_budget": 1000}
PLAYOFF_POINTS = {"type": 0, "playoff_format": 1, "playoff_week_start": 0}
PLAYOFF_CHOPPED = {
    "type": 0,
    "playoff_format": 2,
    "playoff_week_start": 0,
    "waiver_type": 2,
    "waiver_budget": 200,
}


def _league(
    league_id: str, settings: dict[str, Any], teams: int, **changes: Any
) -> SleeperLeague:
    """Return a league of some format."""
    return SleeperLeague.from_json(
        {
            "league_id": league_id,
            "name": "Format League",
            "status": "in_season",
            "season": "2026",
            "season_type": "regular",
            "sport": "nfl",
            "total_rosters": teams,
            "settings": {"num_teams": teams, **settings},
            "scoring_settings": {"rush_yd": 0.1},
            "roster_positions": ["RB", "BN"],
            **changes,
        }
    )


def _rosters(
    league_id: str, teams: int, eliminated: dict[int, int] | None = None
) -> tuple[SleeperRoster, ...]:
    """Return rosters 1 to ``teams``; the account owns roster 1.

    A chopped team is left without players and with empty starting slots.
    """
    out = eliminated or {}
    return tuple(
        SleeperRoster.from_json(
            {
                "roster_id": number,
                "league_id": league_id,
                "owner_id": TEST_USER_ID if number == 1 else f"owner{number}",
                "players": [] if number in out else [f"p{number}"],
                "starters": ["0"] if number in out else [f"p{number}"],
                "settings": {
                    "fpts": 100 + number,
                    "waiver_position": number,
                    **({"eliminated": out[number]} if number in out else {}),
                },
            }
        )
        for number in range(1, teams + 1)
    )


def _matchups(
    points: Iterable[float], *, with_ids: bool = True
) -> tuple[SleeperMatchup, ...]:
    """Return the scores of rosters 1, 2, ...; each has its own matchup ID."""
    return tuple(
        SleeperMatchup.from_json(
            {
                "roster_id": number,
                "matchup_id": number if with_ids else None,
                "points": value,
                "starters": [f"p{number}"],
                "starters_points": [value],
                "players_points": {f"p{number}": value},
            }
        )
        for number, value in enumerate(points, start=1)
    )


def _data(
    league: SleeperLeague,
    points: Iterable[float] = (),
    *,
    eliminated: dict[int, int] | None = None,
    week: int = 1,
    with_ids: bool = True,
) -> SleeperLeagueData:
    """Return the data of a league in which the account owns roster 1."""
    rosters = _rosters(league.league_id, league.num_teams, eliminated)
    return SleeperLeagueData(
        league=league,
        rosters=rosters,
        users=(),
        matchups=_matchups(points, with_ids=with_ids),
        week=week,
        my_roster=rosters[0],
    )


def _game(status: str, teams: tuple[str, str] = ("BUF", "MIA")) -> SleeperGame:
    """Return a game."""
    return SleeperGame.from_json(
        {
            "game_id": "-".join(teams),
            "status": status,
            "metadata": {
                "away_team": teams[0],
                "home_team": teams[1],
                "quarter_num": 3,
                "time_remaining": "15:00",
            },
        }
    )


@pytest.mark.parametrize(
    ("settings", "season_type", "chopped", "playoff", "head_to_head", "waivers"),
    [
        ({"type": 0}, "regular", False, False, True, True),
        ({"type": 2}, None, False, False, True, True),
        (CHOPPED, "regular", True, False, False, True),
        (PLAYOFF_POINTS, "post", False, True, False, False),
        (PLAYOFF_CHOPPED, "post", True, True, False, True),
        # The playoff format of a regular league says nothing about chopping.
        ({"type": 0, "playoff_format": 2}, "regular", False, False, True, True),
        ({"type": None}, "regular", False, False, True, True),
    ],
)
def test_league_format(
    settings: dict[str, Any],
    season_type: str | None,
    chopped: bool,
    playoff: bool,
    head_to_head: bool,
    waivers: bool,
) -> None:
    """Test the format is read from the league's settings and season type."""
    league = _league("1", settings, 4, season_type=season_type)

    assert league.is_chopped is chopped
    assert league.is_playoff_league is playoff
    assert league.is_head_to_head is head_to_head
    assert league.has_waivers is waivers


def test_chopped_week() -> None:
    """Test a week of a chopped league, with teams chopped before."""
    data = _data(
        _league("1", CHOPPED, 5),
        [90.5, 80.25, 0.0, 120.0, 0.0],
        eliminated={3: 1, 5: 2},
        week=3,
    )

    assert data.chop_status == "alive"
    assert data.teams_left == 3
    assert data.teams_to_chop == 1
    # Against the lowest of the teams still in, not the 0 points of the others.
    assert data.chop_margin == 10.25
    assert data.opponent_matchup is None
    assert data.matchup_result is None
    assert not data.on_bye
    # Alive by points first, then the ones that were chopped last.
    assert [roster.roster_id for roster in data.standings] == [4, 2, 1, 5, 3]
    assert data.rank == 3


def test_in_the_chop_zone() -> None:
    """Test the margin is negative by what the team is short of."""
    data = _data(_league("1", CHOPPED, 3), [70.0, 80.25, 120.0])

    assert data.chop_margin == -10.25


def test_team_chopped_this_week() -> None:
    """Test the week's result stands once Sleeper has chopped the team."""
    league = _league("1", CHOPPED, 3)
    data = _data(league, [70.0, 80.0, 90.0], eliminated={1: 2}, week=2)

    assert data.chop_status == "chopped"
    assert data.chop_margin == -10.0
    assert data.my_starters == ()

    # In the next week it is not part of it any more.
    data = _data(league, [0.0, 80.0, 90.0], eliminated={1: 2}, week=3)

    assert data.my_matchup is None
    assert data.chop_margin is None
    assert data.relevant_matchups == ()
    assert data.rank == 3


def test_champion() -> None:
    """Test the last team left."""
    league = _league("1", CHOPPED, 3, status="complete")
    data = _data(league, eliminated={2: 1, 3: 2}, week=3)

    assert data.chop_status == "champion"
    assert data.teams_to_chop is None
    assert data.chop_margin is None
    assert data.rank == 1


def test_no_chop_status() -> None:
    """Test leagues without one: not started, without a team, not chopped."""
    assert _data(_league("1", CHOPPED, 3, status="drafting")).chop_status is None
    assert _data(_league("1", {"type": 0}, 3)).chop_status is None
    data = replace(_data(_league("1", CHOPPED, 3), [1.0, 2.0, 3.0]), my_roster=None)
    assert data.chop_status is None
    assert data.chop_margin is None


@pytest.mark.parametrize(
    ("teams", "week", "alive", "chops", "margin"),
    [
        # Numbers from Sleeper's help page; roster n scores n points, the
        # account's roster 50.
        (12, 1, 12, 4, 45.0),
        (12, 2, 8, 4, 45.0),
        (12, 3, 4, 2, 47.0),
        (12, 4, 2, 1, 48.0),
        (8, 2, 5, 1, 48.0),
        (5, 1, 5, 1, 48.0),
        # Sizes and weeks Sleeper has not published anything for.
        (4, 1, 4, None, None),
        (12, 5, 2, None, None),
        # Nobody left to chop.
        (12, 2, 4, 0, None),
    ],
)
def test_playoff_chop(
    teams: int, week: int, alive: int, chops: int | None, margin: float | None
) -> None:
    """Test how many teams of a playoff league are chopped in each round."""
    data = _data(
        _league("1", PLAYOFF_CHOPPED, teams, season_type="post"),
        [50.0, *(float(number) for number in range(2, teams + 1))],
        eliminated=dict.fromkeys(range(alive + 1, teams + 1), week - 1),
        week=week,
    )

    assert data.teams_to_chop == chops
    assert data.chop_margin == margin


@pytest.mark.parametrize("with_ids", [True, False])
def test_playoff_points(with_ids: bool) -> None:
    """Test a playoff league that adds up points, whatever the matchup IDs."""
    data = _data(
        _league("1", PLAYOFF_POINTS, 4, season_type="post"),
        [50.0, 60.0, 70.0, 80.0],
        with_ids=with_ids,
    )

    assert data.my_matchup is not None
    assert data.my_matchup.score == 50.0
    assert data.opponent_matchup is None
    assert data.relevant_matchups == (data.my_matchup,)
    assert not data.on_bye
    assert data.chop_status is None
    assert data.teams_to_chop is None
    assert data.rank == 4


def test_projected_chop_margin() -> None:
    """Test the projected margin counts what the line-ups have to come."""
    data = _data(_league("1", CHOPPED, 3), [10.0, 30.0, 40.0])
    data = replace(
        data,
        projections={
            player_id: SleeperProjection.from_json(
                {"player_id": player_id, "team": "BUF", "stats": {"rush_yd": yards}}
            )
            for player_id, yards in (("p1", 300), ("p2", 100), ("p3", 0))
        },
        games={"BUF": _game("pre_game")},
    )

    assert data.chop_margin == -20.0
    # 40 projected against 40 and 40.
    assert data.projected_chop_margin == 0.0
    # The games of all teams still in matter.
    assert [game.game_id for game in data.matchup_games] == ["BUF-MIA"]


def test_week_without_projections() -> None:
    """Test a week Sleeper has no projections for."""
    data = replace(
        _data(_league("1", CHOPPED, 2), [10.0, 30.0]),
        projections={},
        games={"BUF": _game("in_game")},
    )

    assert data.my_outlook is None
    assert data.projected_chop_margin is None

    # Once the games are over, the points are what was scored.
    data = replace(data, games={"BUF": _game("complete")})

    assert data.my_outlook is not None
    assert data.my_outlook.projected == 10.0
    assert data.projected_chop_margin == -20.0


def _serve(
    mock_client: MagicMock,
    points: dict[str, Iterable[float]],
    eliminated: dict[int, int] | None = None,
) -> None:
    """Answer requests for the format leagues, and the fixtures' for others."""

    def rosters(league_id: str) -> tuple[SleeperRoster, ...]:
        if league_id not in points:
            return rosters_for(league_id)
        return _rosters(league_id, len(tuple(points[league_id])), eliminated)

    def matchups(league_id: str, week: int) -> tuple[SleeperMatchup, ...]:
        if league_id not in points:
            return matchups_for(league_id, week)
        return _matchups(points[league_id])

    mock_client.get_rosters.side_effect = rosters
    mock_client.get_matchups.side_effect = matchups


async def _async_setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration."""
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


def _entity_id(hass: HomeAssistant, league_id: str, key: str) -> str | None:
    """Return the entity ID of a league's sensor, if it exists."""
    return er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{TEST_USER_ID}_{league_id}_{key}"
    )


def _state(hass: HomeAssistant, league_id: str, key: str) -> Any:
    """Return the state object of a league's sensor."""
    entity_id = _entity_id(hass, league_id, key)
    assert entity_id is not None, key
    state = hass.states.get(entity_id)
    assert state is not None, key
    return state


async def test_chopped_league_sensors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a chopped league has sensors for the chop and none for opponents."""
    mock_client.get_user_leagues.return_value = (
        _league(CHOPPED_LEAGUE_ID, CHOPPED, 3),
    )
    _serve(mock_client, {CHOPPED_LEAGUE_ID: [90.0, 80.0, 100.0]})
    # An earlier version created a sensor about the opponent.
    mock_config_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_USER_ID}_{CHOPPED_LEAGUE_ID}_win_probability",
        config_entry=mock_config_entry,
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    for key in OPPONENT_KEYS:
        assert _entity_id(hass, CHOPPED_LEAGUE_ID, key) is None, key
    status = _state(hass, CHOPPED_LEAGUE_ID, "chop_status")
    assert status.state == "alive"
    assert status.attributes["teams_left"] == 3
    assert status.attributes["teams_to_chop"] == 1
    assert status.attributes["chopped_week"] is None
    assert _state(hass, CHOPPED_LEAGUE_ID, "chop_margin").state == "10.0"
    assert _state(hass, CHOPPED_LEAGUE_ID, "matchup_points").state == "90.0"
    assert _state(hass, CHOPPED_LEAGUE_ID, "waiver_budget_remaining").state == "1000"
    device = dr.async_get(hass).async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, CHOPPED_LEAGUE_ID),
        config_entry_id=mock_config_entry.entry_id,
    )
    assert device is not None
    assert device.model == "3-team NFL chopped league"

    # Sleeper chops the account's team.
    _serve(mock_client, {CHOPPED_LEAGUE_ID: [70.0, 80.0, 100.0]}, {1: 1})
    await async_poll(hass, freezer, IDLE_SEASON_UPDATE_INTERVAL)

    status = _state(hass, CHOPPED_LEAGUE_ID, "chop_status")
    assert status.state == "chopped"
    assert status.attributes["chopped_week"] == 1
    assert _state(hass, CHOPPED_LEAGUE_ID, "rank").state == "3"
    assert _state(hass, CHOPPED_LEAGUE_ID, "starters_out").state == STATE_UNKNOWN


async def test_projections_of_all_teams(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_sport_state: SleeperSportState,
) -> None:
    """Test a chopped league needs the projections of every team still in."""
    mock_client.get_sport_state.return_value = replace(mock_sport_state, week=2)
    mock_client.get_user_leagues.return_value = (
        _league(CHOPPED_LEAGUE_ID, CHOPPED, 3),
    )
    _serve(mock_client, {CHOPPED_LEAGUE_ID: [90.0, 80.0, 0.0]}, {3: 1})
    await _async_setup(hass, mock_config_entry)

    assert mock_client.get_projections.await_args is not None
    assert mock_client.get_projections.await_args.args[3] == ["p1", "p2"]


async def test_live_while_other_teams_play(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: MagicMock
) -> None:
    """Test a game without an own starter is followed in a chopped league."""
    mock_client.get_user_leagues.return_value = (
        _league(CHOPPED_LEAGUE_ID, CHOPPED, 2),
    )
    _serve(mock_client, {CHOPPED_LEAGUE_ID: [90.0, 80.0]})
    mock_client.get_projections.return_value = {
        "p2": SleeperProjection.from_json(
            {"player_id": "p2", "team": "BUF", "stats": {}}
        )
    }
    mock_client.get_games.return_value = (_game("in_game"),)
    await _async_setup(hass, mock_config_entry)

    coordinator: SleeperCoordinator = mock_config_entry.runtime_data
    assert coordinator.update_interval == LIVE_UPDATE_INTERVAL


@pytest.fixture
def playoff_league(mock_client: MagicMock) -> SleeperLeague:
    """Add a playoff league that adds up points to the account."""
    league = _league(PLAYOFF_LEAGUE_ID, PLAYOFF_POINTS, 4, season_type="post")
    mock_client.get_user_playoff_leagues.return_value = (league,)
    _serve(mock_client, {PLAYOFF_LEAGUE_ID: [50.0, 60.0, 70.0, 80.0]})
    return league


@pytest.mark.usefixtures("playoff_league")
async def test_playoff_league(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_sport_state: SleeperSportState,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test each league has matchups only in the season type it is played in."""
    await _async_setup(hass, mock_config_entry)

    mock_client.get_user_playoff_leagues.assert_awaited_once_with(TEST_USER_ID, "2026")
    coordinator: SleeperCoordinator = mock_config_entry.runtime_data
    assert set(coordinator.data.leagues) == {
        LEAGUE_ID,
        PREDRAFT_LEAGUE_ID,
        PLAYOFF_LEAGUE_ID,
    }
    for key in (*OPPONENT_KEYS, *CHOP_KEYS, "waiver_position"):
        assert _entity_id(hass, PLAYOFF_LEAGUE_ID, key) is None, key
    # The draft can be over before the NFL playoffs start.
    assert mock_client.get_matchups.await_args_list == [call(LEAGUE_ID, 1)]
    assert _state(hass, PLAYOFF_LEAGUE_ID, "matchup_points").state == STATE_UNKNOWN

    mock_client.get_matchups.reset_mock()
    mock_client.get_sport_state.return_value = replace(
        mock_sport_state, season_type="post", week=2
    )
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)

    assert mock_client.get_matchups.await_args_list == [call(PLAYOFF_LEAGUE_ID, 2)]
    assert _state(hass, PLAYOFF_LEAGUE_ID, "matchup_points").state == "50.0"
    device = dr.async_get(hass).async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, PLAYOFF_LEAGUE_ID),
        config_entry_id=mock_config_entry.entry_id,
    )
    assert device is not None
    assert device.model == "4-team NFL playoff league"


@pytest.mark.usefixtures("playoff_league")
async def test_playoff_league_lookup_failing(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing lookup keeps the known leagues and their devices."""
    caplog.set_level(logging.INFO)
    await _async_setup(hass, mock_config_entry)
    mock_client.get_user_playoff_leagues.side_effect = SleeperConnectionError("down")
    for _ in range(2):
        await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)

    assert _state(hass, PLAYOFF_LEAGUE_ID, "rank").state != STATE_UNAVAILABLE
    assert caplog.text.count("Could not look up the playoff leagues: down") == 1

    # Not even known after a restart: the device has to stay.
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator: SleeperCoordinator = mock_config_entry.runtime_data
    assert set(coordinator.data.leagues) == {LEAGUE_ID, PREDRAFT_LEAGUE_ID}
    assert _state(hass, PLAYOFF_LEAGUE_ID, "rank").state == STATE_UNAVAILABLE

    mock_client.get_user_playoff_leagues.side_effect = None
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)

    assert "The playoff leagues can be looked up again" in caplog.text
    assert _state(hass, PLAYOFF_LEAGUE_ID, "rank").state != STATE_UNAVAILABLE


async def test_playoff_league_does_not_replace_a_regular_one(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    playoff_league: SleeperLeague,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a playoff league made from a league does not take its device."""
    mock_client.get_user_playoff_leagues.return_value = ()
    await _async_setup(hass, mock_config_entry)
    mock_client.get_user_playoff_leagues.return_value = (
        replace(playoff_league, previous_league_id=LEAGUE_ID),
    )
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL + timedelta(seconds=1))

    coordinator: SleeperCoordinator = mock_config_entry.runtime_data
    assert {LEAGUE_ID, PLAYOFF_LEAGUE_ID} <= set(coordinator.data.leagues)
    assert _entity_id(hass, LEAGUE_ID, "rank") != _entity_id(
        hass, PLAYOFF_LEAGUE_ID, "rank"
    )


@pytest.mark.usefixtures("playoff_league")
async def test_playoff_leagues_in_the_offseason(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_sport_state: SleeperSportState,
) -> None:
    """Test last season's playoff leagues stay until the next season."""
    mock_client.get_sport_state.return_value = replace(
        mock_sport_state, season_type="off", league_season="2027"
    )
    await _async_setup(hass, mock_config_entry)

    assert mock_client.get_user_playoff_leagues.await_args_list == [
        call(TEST_USER_ID, "2027"),
        call(TEST_USER_ID, "2026"),
    ]
