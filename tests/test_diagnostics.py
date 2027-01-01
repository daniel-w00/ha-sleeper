"""Tests for the Sleeper diagnostics."""

from __future__ import annotations

from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator
from syrupy.assertion import SnapshotAssertion

from custom_components.sleeper.api import SleeperConnectionError, SleeperRoster

from .conftest import LEAGUE_ID, TEST_USER_ID, rosters_for


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the diagnostics of an account, without IDs and names."""
    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics == snapshot


async def test_diagnostics_of_a_failed_setup(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test the diagnostics name the reason of a failed setup, without IDs."""
    assert await async_setup_component(hass, "diagnostics", {})
    mock_client.get_user_leagues.side_effect = SleeperConnectionError(
        f"HTTP 500 for https://api.sleeper.app/v1/user/{TEST_USER_ID}/leagues"
    )
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, mock_config_entry
    )

    assert diagnostics == {
        "state": "setup_retry",
        "reason": "Error communicating with Sleeper: HTTP 500 for "
        "https://api.sleeper.app/v1/user/**REDACTED**/leagues",
    }


async def test_diagnostics_with_a_failing_league(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test the diagnostics name the error of a league that is left out."""

    def _rosters(league_id: str) -> tuple[SleeperRoster, ...]:
        if league_id == LEAGUE_ID:
            raise SleeperConnectionError(f"HTTP 500 for league/{league_id}")
        return rosters_for(league_id)

    mock_client.get_rosters.side_effect = _rosters
    await init_integration.runtime_data.async_refresh()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    leagues, failures = diagnostics["leagues"], diagnostics["league_failures"]
    assert isinstance(leagues, list)
    assert isinstance(failures, list)
    assert len(leagues) == 1
    (failure,) = failures
    assert isinstance(failure, dict)
    assert failure["error"] == (
        "SleeperConnectionError('HTTP 500 for league/**REDACTED**')"
    )


async def test_diagnostics_after_a_failed_update(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
    mock_client: MagicMock,
) -> None:
    """Test the diagnostics name the error of the last update, without IDs."""
    mock_client.get_sport_state.side_effect = SleeperConnectionError(
        f"HTTP 500 for https://api.sleeper.app/v1/league/{LEAGUE_ID}/rosters"
    )
    await init_integration.runtime_data.async_refresh()

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics["last_update_success"] is False
    exception = diagnostics["last_exception"]
    assert isinstance(exception, str)
    assert "Error communicating with Sleeper: HTTP 500 for" in exception
    assert "/league/**REDACTED**/rosters" in exception
    assert LEAGUE_ID not in exception
