"""Tests for setting up and unloading the Sleeper integration."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from unittest.mock import MagicMock, call

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import RELOAD_AFTER_UPDATE_DELAY, ConfigEntryState
from homeassistant.const import CONF_USERNAME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.sleeper.api import (
    SleeperConnectionError,
    SleeperLeague,
    SleeperSportState,
)
from custom_components.sleeper.const import (
    DOMAIN,
    EVENT_DRAFT_ON_THE_CLOCK,
    EVENT_DRAFT_PICK,
    EVENT_MATCHUP_FINISHED,
    IDLE_SEASON_UPDATE_INTERVAL,
    LEAGUE_REFRESH_INTERVAL,
)
from custom_components.sleeper.coordinator import league_device_identifier

from .conftest import (
    DRAFTING_DRAFT_ID,
    LEAGUE_ID,
    PREDRAFT_LEAGUE_ID,
    TEST_USER_ID,
    async_poll,
    draft_picks_for,
    drafting_picks,
    games_fixture,
)


async def test_setup_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a config entry loads and unloads cleanly."""
    assert init_integration.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED


async def test_setup_retries_on_connection_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test setup goes into retry when Sleeper is unreachable."""
    mock_client.get_user.side_effect = SleeperConnectionError("down")
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_devices(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test the account device and the league devices linked to it."""
    account = device_registry.async_get_device_by_identifier(
        (DOMAIN, TEST_USER_ID), config_entry_id=init_integration.entry_id
    )
    assert account is not None
    assert account.name == "Test User"
    assert account.model == "Account"
    assert account.entry_type is dr.DeviceEntryType.SERVICE

    league = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, LEAGUE_ID),
        config_entry_id=init_integration.entry_id,
    )
    assert league is not None
    assert league.name == "Wombats League"
    assert league.model == "12-team NFL league"
    assert league.manufacturer == "Sleeper"
    assert league.via_device_id == account.id
    assert league.configuration_url == f"https://sleeper.com/leagues/{LEAGUE_ID}"
    assert league.identifiers == {(DOMAIN, f"{TEST_USER_ID}_{LEAGUE_ID}")}

    predraft = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, PREDRAFT_LEAGUE_ID),
        config_entry_id=init_integration.entry_id,
    )
    assert predraft is not None
    assert predraft.model == "4-team NFL league"


async def test_league_removed_and_rejoined(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    mock_leagues: tuple[SleeperLeague, ...],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a league that vanishes loses its device and entities, and returns."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    entity_id = "sensor.test_league_league_status"
    assert hass.states.get(entity_id) is not None

    # Sleeper answers with an empty list: treated as a hiccup, the leagues
    # stay as they are.
    mock_client.get_user_leagues.return_value = ()
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, PREDRAFT_LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        is not None
    )
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "pre_draft"

    # Pictures are read for unavailable entities too; they must not fail.
    mock_client.get_sport_state.side_effect = SleeperConnectionError("down")
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    state = hass.states.get("sensor.test_league_team")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE
    assert "entity_picture" not in state.attributes
    mock_client.get_sport_state.side_effect = None

    # The account left the pre-draft league.
    mock_client.get_user_leagues.return_value = mock_leagues[1:]
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, PREDRAFT_LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        is None
    )
    assert hass.states.get(entity_id) is None
    assert entity_registry.async_get(entity_id) is None
    assert hass.states.get("sensor.wombats_league_league_status") is not None

    # It rejoined: device and entities come back without a reload.
    mock_client.get_user_leagues.return_value = mock_leagues
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "pre_draft"
    assert entity_registry.async_get(entity_id) is not None
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, PREDRAFT_LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        is not None
    )


async def test_empty_league_list_and_back(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    mock_leagues: tuple[SleeperLeague, ...],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an empty league list keeps the leagues, and their devices at a start."""
    mock_client.get_user_leagues.return_value = ()
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    assert init_integration.runtime_data.data.leagues.keys() == {
        LEAGUE_ID,
        PREDRAFT_LEAGUE_ID,
    }
    state = hass.states.get("sensor.wombats_league_record")
    assert state is not None
    assert state.state == "0-0"
    # The list is asked for again with the next hourly refresh, not sooner.
    requests = mock_client.get_user_leagues.await_count
    await async_poll(hass, freezer, IDLE_SEASON_UPDATE_INTERVAL)
    assert mock_client.get_user_leagues.await_count == requests

    # After a restart there are no leagues to keep: the entities have no
    # data, but the devices and with them the entities' settings stay.
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.runtime_data.data.leagues == {}
    assert (
        dr.async_get(hass).async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        is not None
    )
    state = hass.states.get("sensor.wombats_league_record")
    assert state is not None
    assert state.state == STATE_UNAVAILABLE

    mock_client.get_user_leagues.return_value = mock_leagues
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)

    state = hass.states.get("sensor.wombats_league_record")
    assert state is not None
    assert state.state == "0-0"
    assert "does not generate unique IDs" not in caplog.text


RENEWED_LEAGUE_ID = "1500000000000000000"


def _leagues_by_season(
    mock_client: MagicMock, seasons: dict[str, tuple[SleeperLeague, ...]]
) -> None:
    """Make the client answer with the leagues of the season asked for."""
    mock_client.get_user_leagues.side_effect = lambda user_id, season: seasons.get(
        season, ()
    )


async def test_league_carried_into_the_next_season(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    mock_leagues: tuple[SleeperLeague, ...],
    mock_sport_state: SleeperSportState,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a league keeps its device and entities across the season change."""
    entity_id = "sensor.wombats_league_league_status"
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    device = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, LEAGUE_ID),
        config_entry_id=mock_config_entry.entry_id,
    )
    assert device is not None
    # An entity another integration attached to the device is left alone.
    helper = entity_registry.async_get_or_create(
        "sensor", "template", "helper", device_id=device.id
    )

    # Sleeper moves on to the next league season. Nobody has renewed a
    # league yet: last season's leagues stay.
    mock_client.get_sport_state.return_value = replace(
        mock_sport_state, season_type="off", league_season="2027"
    )
    _leagues_by_season(mock_client, {"2026": mock_leagues})
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    assert mock_config_entry.runtime_data.data.leagues.keys() == {
        LEAGUE_ID,
        PREDRAFT_LEAGUE_ID,
    }
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "in_season"

    # The commissioner renews one league: it takes over the device and the
    # entities of its predecessor, the other league is still last season's.
    renewed = replace(
        mock_leagues[1],
        league_id=RENEWED_LEAGUE_ID,
        previous_league_id=LEAGUE_ID,
        season="2027",
        status="pre_draft",
        draft_id=None,
    )
    _leagues_by_season(mock_client, {"2026": mock_leagues, "2027": (renewed,)})
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data.data.leagues.keys() == {
        RENEWED_LEAGUE_ID,
        PREDRAFT_LEAGUE_ID,
    }
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, LEAGUE_ID),
            config_entry_id=mock_config_entry.entry_id,
        )
        is None
    )
    moved = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, RENEWED_LEAGUE_ID),
        config_entry_id=mock_config_entry.entry_id,
    )
    assert moved is not None
    assert moved.id == device.id
    assert moved.configuration_url == f"https://sleeper.com/leagues/{RENEWED_LEAGUE_ID}"
    entry = entity_registry.async_get(entity_id)
    assert entry is not None
    assert entry.device_id == device.id
    assert entry.unique_id == f"{TEST_USER_ID}_{RENEWED_LEAGUE_ID}_league_status"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "pre_draft"
    assert state.attributes["season"] == "2027"
    assert hass.states.get(f"{entity_id}_2") is None
    assert entity_registry.async_get(helper.entity_id) == helper
    assert hass.states.get("sensor.test_league_league_status") is not None
    assert "does not generate unique IDs" not in caplog.text

    # The new season is played: the league nobody renewed is over.
    mock_client.get_sport_state.return_value = replace(
        mock_sport_state, season="2027", league_season="2027"
    )
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    assert mock_config_entry.runtime_data.data.leagues.keys() == {RENEWED_LEAGUE_ID}
    assert hass.states.get("sensor.test_league_league_status") is None
    assert hass.states.get(entity_id) is not None


def _set_disabled(
    device_registry: dr.DeviceRegistry,
    entry: MockConfigEntry,
    league_id: str,
    disabled_by: dr.DeviceEntryDisabler | None,
) -> None:
    """Disable or enable the device of a league like the user does."""
    device = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, league_id),
        config_entry_id=entry.entry_id,
    )
    assert device is not None
    device_registry.async_update_device(device.id, disabled_by=disabled_by)


async def test_disabled_league(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a league with a disabled device is left alone until it is enabled."""
    entity_id = "sensor.test_league_last_pick"
    picks = async_capture_events(hass, EVENT_DRAFT_PICK)
    _set_disabled(
        device_registry,
        init_integration,
        PREDRAFT_LEAGUE_ID,
        dr.DeviceEntryDisabler.USER,
    )
    await hass.async_block_till_done()
    mock_client.reset_mock()
    mock_client.get_draft_picks.side_effect = lambda draft_id: (
        drafting_picks(9)
        if draft_id == DRAFTING_DRAFT_ID
        else draft_picks_for(draft_id)
    )
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)

    # Nothing is requested for it, the other league goes on.
    assert mock_client.get_rosters.await_args_list == [call(LEAGUE_ID)]
    assert mock_client.get_league_users.await_args_list == [call(LEAGUE_ID)]
    mock_client.get_draft.assert_not_awaited()
    coordinator = init_integration.runtime_data
    assert coordinator.data.leagues.keys() == {LEAGUE_ID}
    assert coordinator.disabled_leagues == {PREDRAFT_LEAGUE_ID}
    assert hass.states.get(entity_id) is None
    assert hass.states.get("sensor.wombats_league_record") is not None

    # A restart does not bring it back.
    await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(entity_id) is None

    # Enabled again, Home Assistant reloads the entry after 30 seconds. The
    # picks made meanwhile are not news.
    _set_disabled(device_registry, init_integration, PREDRAFT_LEAGUE_ID, None)
    await hass.async_block_till_done()
    await async_poll(hass, freezer, timedelta(seconds=RELOAD_AFTER_UPDATE_DELAY + 1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.runtime_data.data.leagues.keys() == {
        LEAGUE_ID,
        PREDRAFT_LEAGUE_ID,
    }
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.attributes["pick_no"] == 9
    assert picks == []


async def test_league_enabled_between_two_polls(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a poll before the reload does not report what was missed either."""
    coordinator = init_integration.runtime_data
    events = [
        async_capture_events(hass, event)
        for event in (
            EVENT_DRAFT_PICK,
            EVENT_DRAFT_ON_THE_CLOCK,
            EVENT_MATCHUP_FINISHED,
        )
    ]
    for league_id in (LEAGUE_ID, PREDRAFT_LEAGUE_ID):
        _set_disabled(
            device_registry,
            init_integration,
            league_id,
            dr.DeviceEntryDisabler.USER,
        )
    await coordinator.async_refresh()
    # An account without any enabled league is fine, too.
    assert coordinator.last_update_success is True
    assert coordinator.data.leagues == {}

    mock_client.get_draft_picks.side_effect = lambda draft_id: (
        drafting_picks(9)
        if draft_id == DRAFTING_DRAFT_ID
        else draft_picks_for(draft_id)
    )
    mock_client.get_games.return_value = tuple(
        replace(game, status="complete") for game in games_fixture()
    )
    for league_id in (LEAGUE_ID, PREDRAFT_LEAGUE_ID):
        _set_disabled(device_registry, init_integration, league_id, None)
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert coordinator.data.leagues.keys() == {LEAGUE_ID, PREDRAFT_LEAGUE_ID}
    assert events == [[], [], []]


async def test_disabled_league_stays_disabled_when_renewed(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    mock_leagues: tuple[SleeperLeague, ...],
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the next season of a disabled league is not followed either."""
    _set_disabled(
        device_registry, init_integration, LEAGUE_ID, dr.DeviceEntryDisabler.USER
    )
    renewed = replace(
        mock_leagues[1], league_id=RENEWED_LEAGUE_ID, previous_league_id=LEAGUE_ID
    )
    mock_client.get_user_leagues.return_value = (mock_leagues[0], renewed)
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)

    coordinator = init_integration.runtime_data
    assert coordinator.league_ids == {PREDRAFT_LEAGUE_ID, RENEWED_LEAGUE_ID}
    assert coordinator.disabled_leagues == {RENEWED_LEAGUE_ID}
    assert coordinator.data.leagues.keys() == {PREDRAFT_LEAGUE_ID}
    assert hass.states.get("sensor.wombats_league_record") is None


async def test_renewed_league_with_a_device_of_its_own(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    mock_leagues: tuple[SleeperLeague, ...],
    device_registry: dr.DeviceRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a renewed league that has a device already does not take another.

    Without a device of the predecessor there is nothing to hand over, and
    with both devices the predecessor's is left to be removed.
    """
    renewed = replace(
        mock_leagues[0], league_id=RENEWED_LEAGUE_ID, previous_league_id="1"
    )
    mock_client.get_user_leagues.return_value = (*mock_leagues, renewed)
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    device = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, RENEWED_LEAGUE_ID),
        config_entry_id=init_integration.entry_id,
    )
    assert device is not None

    mock_client.get_user_leagues.return_value = (
        mock_leagues[1],
        replace(renewed, previous_league_id=PREDRAFT_LEAGUE_ID),
    )
    await async_poll(hass, freezer, LEAGUE_REFRESH_INTERVAL)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert init_integration.runtime_data.data.leagues.keys() == {
        LEAGUE_ID,
        RENEWED_LEAGUE_ID,
    }
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, RENEWED_LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        == device
    )
    assert (
        device_registry.async_get_device_by_identifier(
            league_device_identifier(TEST_USER_ID, PREDRAFT_LEAGUE_ID),
            config_entry_id=init_integration.entry_id,
        )
        is None
    )


async def test_two_accounts_in_one_league(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a second account in the same league gets its own league device."""
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        unique_id="987654321",
        data={CONF_USERNAME: "other"},
    )
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.LOADED

    first_device = device_registry.async_get_device_by_identifier(
        league_device_identifier(TEST_USER_ID, LEAGUE_ID),
        config_entry_id=init_integration.entry_id,
    )
    second_device = device_registry.async_get_device_by_identifier(
        league_device_identifier("987654321", LEAGUE_ID),
        config_entry_id=second.entry_id,
    )
    assert first_device is not None
    assert second_device is not None
    assert first_device.id != second_device.id
    assert first_device.name == second_device.name == "Wombats League"
    second_account = device_registry.async_get_device_by_identifier(
        (DOMAIN, "987654321"), config_entry_id=second.entry_id
    )
    assert second_account is not None
    assert second_device.via_device_id == second_account.id
    assert first_device.config_entries == {init_integration.entry_id}
    assert second_device.config_entries == {second.entry_id}
    # Entities of the second account are separate as well.
    assert hass.states.get("sensor.wombats_league_rank_2") is not None


async def test_stale_account_entities_removed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the account sensors of earlier versions are removed on setup."""
    mock_config_entry.add_to_hass(hass)
    for key in ("week", "season", "season_type"):
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            f"{TEST_USER_ID}_{key}",
            config_entry=mock_config_entry,
            suggested_object_id=f"test_user_nfl_{key}",
        )
    stale = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{TEST_USER_ID}_{LEAGUE_ID}_record",
        config_entry=mock_config_entry,
    )
    assert entity_registry.async_get("sensor.test_user_nfl_week") is not None

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    for key in ("week", "season", "season_type"):
        assert entity_registry.async_get(f"sensor.test_user_nfl_{key}") is None
    # Entities that still exist keep their registry entry.
    assert entity_registry.async_get(stale.entity_id) is not None
    assert hass.states.get(stale.entity_id) is not None
