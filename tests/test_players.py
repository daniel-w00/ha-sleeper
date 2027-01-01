"""Tests for the shared player cache."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sleeper.api import (
    SleeperConnectionError,
    SleeperMalformedAnswerError,
)
from custom_components.sleeper.const import (
    DOMAIN,
    IDLE_SEASON_UPDATE_INTERVAL,
    PLAYERS_MAX_AGE,
    PLAYERS_RETRY_INTERVAL,
)
from custom_components.sleeper.players import PLAYERS_KEY, SleeperPlayers

from .conftest import async_poll, load_json_fixture, players_fixture

STORAGE_KEY = f"{DOMAIN}.players_nfl"


def _stored(age: timedelta) -> dict[str, Any]:
    """Return storage contents of a player list fetched ``age`` ago."""
    return {
        "version": 1,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {
            "fetched": (dt_util.utcnow() - age).isoformat(),
            "players": load_json_fixture("players.json"),
        },
    }


async def test_download_on_first_setup(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    hass_storage: dict[str, Any],
) -> None:
    """Test the player list is downloaded once and stored."""
    mock_client.get_players.assert_awaited_once()
    players = hass.data[PLAYERS_KEY]
    assert players.name("11560") == "Caleb Williams"
    assert players.name("nobody") == "nobody"
    assert players.get("nobody") is None
    assert not players.stale
    stored = hass_storage[STORAGE_KEY]["data"]
    assert stored["players"]["PIT"]["last_name"] == "Steelers"
    assert dt_util.parse_datetime(stored["fetched"]) is not None

    # A second account shares the list instead of downloading it again.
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
    mock_client.get_players.assert_awaited_once()
    assert second.runtime_data.players is players


async def test_removed_with_the_last_account(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    hass_storage: dict[str, Any],
) -> None:
    """Test the stored player list goes when the last account is deleted."""
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Other",
        unique_id="987654321",
        data={CONF_USERNAME: "other"},
    )
    second.add_to_hass(hass)
    await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    await hass.config_entries.async_remove(init_integration.entry_id)
    await hass.async_block_till_done()
    assert STORAGE_KEY in hass_storage
    assert PLAYERS_KEY in hass.data

    await hass.config_entries.async_remove(second.entry_id)
    await hass.async_block_till_done()
    assert STORAGE_KEY not in hass_storage
    assert PLAYERS_KEY not in hass.data


async def test_loaded_from_storage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    hass_storage: dict[str, Any],
) -> None:
    """Test a fresh stored copy avoids the download."""
    hass_storage[STORAGE_KEY] = _stored(timedelta(hours=1))
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.get_players.assert_not_awaited()
    assert hass.data[PLAYERS_KEY].name("1466") == "Travis Kelce"


async def test_stale_storage_is_refreshed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    hass_storage: dict[str, Any],
) -> None:
    """Test a stored copy older than a day is downloaded again."""
    hass_storage[STORAGE_KEY] = _stored(PLAYERS_MAX_AGE + timedelta(minutes=1))
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.get_players.assert_awaited_once()


async def test_daily_refresh(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the list is downloaded again once it is a day old."""
    await async_poll(hass, freezer, IDLE_SEASON_UPDATE_INTERVAL)
    mock_client.get_players.assert_awaited_once()

    await async_poll(hass, freezer, PLAYERS_MAX_AGE)
    assert mock_client.get_players.await_count == 2


async def test_download_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed download does not break setup and is retried hourly."""
    mock_client.get_players.side_effect = SleeperConnectionError("down")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert "Could not download the Sleeper player list" in caplog.text
    mock_client.get_players.assert_awaited_once()
    # Names fall back to IDs, starters are still listed.
    state = hass.states.get("sensor.wombats_league_matchup_points")
    assert state is not None
    assert state.attributes["starters"][0]["player"] == "11560"

    # No retry within the retry interval, even though the list is stale, and
    # no extra entity update beyond the poll's own.
    coordinator = mock_config_entry.runtime_data
    with patch.object(
        coordinator,
        "async_update_listeners",
        wraps=coordinator.async_update_listeners,
    ) as update_listeners:
        await async_poll(hass, freezer, IDLE_SEASON_UPDATE_INTERVAL)
        mock_client.get_players.assert_awaited_once()
        assert update_listeners.call_count == 1

        # A successful retry writes the entities again with the names.
        mock_client.get_players.side_effect = None
        await async_poll(hass, freezer, PLAYERS_RETRY_INTERVAL)
        assert mock_client.get_players.await_count == 2
        assert update_listeners.call_count == 3
    state = hass.states.get("sensor.wombats_league_matchup_points")
    assert state is not None
    assert state.attributes["starters"][0]["player"] == "Caleb Williams"


async def test_unexpected_download_failure_waits_too(
    hass: HomeAssistant,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a failure other than a SleeperError does not retry on every call."""
    mock_client.get_players.side_effect = RuntimeError("boom")
    players = SleeperPlayers(hass, "nfl")

    with pytest.raises(RuntimeError):
        await players.async_refresh_if_stale()
    await players.async_refresh_if_stale()
    mock_client.get_players.assert_awaited_once()

    freezer.tick(PLAYERS_RETRY_INTERVAL)
    mock_client.get_players.side_effect = None
    await players.async_refresh_if_stale()
    assert mock_client.get_players.await_count == 2
    assert not players.stale


async def test_empty_answer_keeps_the_list(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test an unreadable daily refresh keeps the names and is retried hourly."""
    players = init_integration.runtime_data.players
    mock_client.get_players.side_effect = SleeperMalformedAnswerError("empty")
    await async_poll(hass, freezer, PLAYERS_MAX_AGE)
    assert mock_client.get_players.await_count == 2
    assert players.name("11560") == "Caleb Williams"

    await async_poll(hass, freezer, IDLE_SEASON_UPDATE_INTERVAL)
    assert mock_client.get_players.await_count == 2
    await async_poll(hass, freezer, PLAYERS_RETRY_INTERVAL)
    assert mock_client.get_players.await_count == 3


async def test_no_download_while_the_setup_fails(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test a setup that fails does not start the download, a later one does."""
    mock_client.get_sport_state.side_effect = SleeperConnectionError("down")
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_client.get_players.assert_not_awaited()

    mock_client.get_sport_state.side_effect = None
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_client.get_players.assert_awaited_once()


async def test_setup_does_not_wait_for_the_download(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test the entities appear while the player list is still downloading."""
    downloaded = asyncio.Event()
    players = players_fixture()

    async def _slow_download() -> dict[str, Any]:
        await downloaded.wait()
        return players

    mock_client.get_players.side_effect = _slow_download
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    state = hass.states.get("sensor.wombats_league_matchup_points")
    assert state is not None
    assert state.attributes["starters"][0]["player"] == "11560"

    # A poll while the download runs does not start a second one. It is
    # refreshed directly: waiting for a scheduled poll would also wait for
    # the download this test is holding up.
    await mock_config_entry.runtime_data.async_refresh()
    mock_client.get_players.assert_awaited_once()

    downloaded.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    state = hass.states.get("sensor.wombats_league_matchup_points")
    assert state is not None
    assert state.attributes["starters"][0]["player"] == "Caleb Williams"
