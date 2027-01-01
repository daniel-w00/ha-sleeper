"""Data update coordinator for the Sleeper integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, override

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    DRAFT_STATUS_COMPLETE,
    DRAFT_STATUS_PRE_DRAFT,
    GAME_STATUS_IN_GAME,
    GAME_STATUS_PRE_GAME,
    SleeperClient,
    SleeperDraft,
    SleeperDraftPick,
    SleeperError,
    SleeperGame,
    SleeperLeague,
    SleeperLeagueUser,
    SleeperMalformedAnswerError,
    SleeperMatchup,
    SleeperNotFoundError,
    SleeperProjection,
    SleeperSportState,
    SleeperTradedPick,
    SleeperUser,
)
from .const import (
    DEFAULT_SPORT,
    DOMAIN,
    DRAFT_START_GRACE_PERIOD,
    DRAFT_UPDATE_INTERVAL,
    EMPTY_SLOT_PLAYER_ID,
    EVENT_DRAFT_ON_THE_CLOCK,
    EVENT_DRAFT_PICK,
    EVENT_MATCHUP_FINISHED,
    EVENT_PLAYER_SCORED,
    GAMES_REFRESH_INTERVAL,
    IDLE_OFFSEASON_UPDATE_INTERVAL,
    IDLE_SEASON_UPDATE_INTERVAL,
    KICKOFF_GRACE_PERIOD,
    LEAGUE_PLAYING_STATUSES,
    LEAGUE_REFRESH_INTERVAL,
    LEAGUE_STATUSES,
    LIVE_GRACE_PERIOD,
    LIVE_UPDATE_INTERVAL,
    NOTABLE_POINTS_DELTA,
    PROJECTIONS_REFRESH_INTERVAL,
    SCORING_SEASON_TYPES,
)
from .models import SleeperData, SleeperLeagueData, SleeperPointsChange
from .players import SleeperPlayers


def league_device_identifier(user_id: str, league_id: str) -> tuple[str, str]:
    """Return the device registry identifier of a league device.

    League devices are per account: two accounts in the same league get two
    devices, each linked to its own account device.
    """
    return (DOMAIN, f"{user_id}_{league_id}")


_LOGGER = logging.getLogger(__name__)

type SleeperConfigEntry = ConfigEntry[SleeperCoordinator]


async def _or_error[T](request: Awaitable[T]) -> T | SleeperError:
    """Return the answer of a request, or its error instead of raising it."""
    try:
        return await request
    except SleeperError as err:
        return err


@dataclass(frozen=True, slots=True)
class SleeperLeagueFailure:
    """A league whose data cannot be loaded, since when and why."""

    since: datetime
    error: SleeperError


class SleeperCoordinator(DataUpdateCoordinator[SleeperData]):
    """Fetch data from Sleeper for one user account.

    Every poll fetches the sport state plus rosters and matchups of each
    league. The league list, league members and the user profile are cheap
    to keep but change rarely, so they are refreshed only hourly or when
    Sleeper moves to a new league season.

    A league gets a new ID every season. Its device and entities are kept
    across seasons: until the league is renewed, last season's league stays,
    and the renewed league takes over its device.

    A league that fails to load is left out of the data, which makes its
    entities unavailable; the other leagues go on. Only when none can be
    loaded the whole update fails.

    A league whose device the user disabled is not fetched at all, so it
    fires no events and does not affect the update interval.
    """

    config_entry: SleeperConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SleeperConfigEntry,
        players: SleeperPlayers,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} {config_entry.title}",
            update_interval=IDLE_SEASON_UPDATE_INTERVAL,
        )
        if TYPE_CHECKING:
            assert config_entry.unique_id is not None
        self.sport: str = DEFAULT_SPORT
        self.client = SleeperClient(async_get_clientsession(hass), sport=self.sport)
        self.players = players
        self.user_id: str = config_entry.unique_id
        self._user: SleeperUser | None = None
        self._leagues: tuple[SleeperLeague, ...] = ()
        self._league_users: dict[str, tuple[SleeperLeagueUser, ...]] = {}
        self._league_season: str | None = None
        # Whether the last attempt to look up the playoff leagues failed.
        self._playoff_leagues_failed = False
        self._leagues_refreshed: datetime | None = None
        # (league_id, week, roster_id) -> matchup points of the last poll
        self._last_points: dict[tuple[str, int, int], float] = {}
        # league_id -> draft; draft_id -> its picks and trades
        self._drafts: dict[str, SleeperDraft] = {}
        self._draft_picks: dict[str, tuple[SleeperDraftPick, ...]] = {}
        self._traded_picks: dict[str, tuple[SleeperTradedPick, ...]] = {}
        # Leagues whose members and draft are due for the hourly reload.
        self._details_due: set[str] = set()
        # league_id -> why the last poll could not load the league
        self.league_failures: dict[str, SleeperLeagueFailure] = {}
        # Leagues the last poll skipped because their device is disabled.
        self.disabled_leagues: frozenset[str] = frozenset()
        # League statuses this version does not know, to log each only once.
        self._unknown_statuses: set[str] = set()
        # Drafts whose last answer could not be read.
        self._malformed_drafts: set[str] = set()
        # draft_id -> time of the last pick, highest pick number and pick on
        # the clock as of the last poll
        self._last_picked: dict[str, datetime | None] = {}
        self._last_pick_no: dict[str, int] = {}
        self._last_on_the_clock: dict[str, int | None] = {}
        # When matchup points or draft picks last changed between two polls.
        self._last_activity: datetime | None = None
        # (league_id, week, roster_id, player_id) -> points of the last poll
        self._last_player_points: dict[tuple[str, int, int, str], float] = {}
        # league_id -> biggest change of the last poll that had any
        self._last_big_play: dict[str, SleeperPointsChange] = {}
        # league_id -> week and whether the account's matchup was over, as of
        # the last poll that knew its games
        self._matchup_finished: dict[str, tuple[int, bool]] = {}
        # league_id -> week of a matchup that was over for the first time at the
        # last poll; its event waits for the final points of the next one
        self._matchup_finishing: dict[str, int] = {}
        # Bus events of the running poll, fired once the entities are written.
        self._pending_events: list[tuple[str, dict[str, Any]]] = []
        # The running background download of the player list, if any.
        self._players_refresh: asyncio.Task[None] | None = None
        # Whether the last attempt to load projections and games failed.
        self._projections_failed = False
        # The week the projections and games below are of; the projections
        # requested, the ones that cannot change any more, the time of the
        # last full refresh of the others, and the games with their time.
        self._projections_week: tuple[str, str, int] | None = None
        self._projections: dict[str, SleeperProjection] = {}
        self._projections_requested: set[str] = set()
        self._final_projections: set[str] = set()
        self._projections_fetched: datetime | None = None
        self._games: tuple[SleeperGame, ...] | None = None
        self._games_fetched: datetime | None = None

    @override
    async def _async_update_data(self) -> SleeperData:
        """Fetch the latest data from Sleeper."""
        now = dt_util.utcnow()
        try:
            state = await self.client.get_sport_state()
            if self._leagues_need_refresh(now, state):
                await self._async_refresh_leagues(now, state)
        except SleeperError as err:
            raise UpdateFailed(f"Error communicating with Sleeper: {err}") from err
        fetched = await self._async_fetch_all_leagues(now, state)
        # Not before: a failed setup cancels the download, and every retry of
        # the setup would start it all over.
        if self.players.stale:
            self._async_schedule_player_refresh()
        leagues = await self._async_add_projections(
            now, state, {data.league.league_id: data for data in fetched}
        )

        if TYPE_CHECKING:
            assert self._user is not None
        finished = self._detect_finished_matchups(leagues)
        self._update_interval_for(now, state, leagues)
        leagues = self._detect_points_changes(leagues)
        leagues = self._detect_new_picks(leagues)
        for data in leagues.values():
            self._queue_scoring_events(data)
            self._queue_draft_events(data)
            if data.league.league_id in finished:
                self._queue_matchup_finished(data)
        return SleeperData(user=self._user, state=state, leagues=leagues)

    @callback
    def _queue_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Fire a bus event once the entities are written."""
        self._pending_events.append((event_type, data))

    @callback
    @override
    def async_update_listeners(self) -> None:
        """Write the entities, then fire the events of the poll.

        In this order an automation that runs on an event finds the values
        that go with it in the entities, not the ones of the poll before.
        """
        super().async_update_listeners()
        events, self._pending_events = self._pending_events, []
        for event_type, data in events:
            self.hass.bus.async_fire(event_type, data)

    @property
    def league_ids(self) -> frozenset[str]:
        """Return the account's leagues, also the failing and disabled ones."""
        return frozenset(league.league_id for league in self._leagues)

    def _leagues_need_refresh(self, now: datetime, state: SleeperSportState) -> bool:
        """Return whether the league list is missing, stale or from an old season."""
        return (
            self._leagues_refreshed is None
            or now - self._leagues_refreshed >= LEAGUE_REFRESH_INTERVAL
            or self._league_season != state.league_season
        )

    async def _async_refresh_leagues(
        self, now: datetime, state: SleeperSportState
    ) -> None:
        """Reload the user profile and the league list.

        The members and the draft of each league follow when the poll fetches
        the league, so that a failure only concerns that league.
        """
        self._user, leagues = await asyncio.gather(
            self.client.get_user(self.user_id),
            self._async_fetch_leagues(state),
        )
        if self._async_migrate_renewed_leagues(leagues):
            # The entry is being reloaded; until then the poll goes on with
            # the leagues it has.
            return
        if not leagues and self._leagues:
            # Far more likely a hiccup than the account leaving every league
            # at once: keep the leagues and ask again at the next refresh.
            _LOGGER.debug("Sleeper answered with no leagues, keeping the known ones")
            self._league_season = state.league_season
            self._leagues_refreshed = now
            return
        self._leagues = leagues
        self._details_due = {league.league_id for league in leagues}
        self._warn_about_unknown_statuses()
        self._league_season = state.league_season
        self._leagues_refreshed = now
        _LOGGER.debug(
            "Loaded %d leagues for season %s", len(leagues), state.league_season
        )
        self._async_remove_stale_league_devices()

    async def _async_fetch_leagues(
        self, state: SleeperSportState
    ) -> tuple[SleeperLeague, ...]:
        """Fetch the leagues of the league season and the ones not renewed yet.

        Sleeper moves to the next league season months before most
        commissioners renew their league. Until then a league is missing
        from the new season's list, so last season's league is kept in its
        place. Once the new season is being played, a league that was not
        renewed is over, and only the season's own leagues count.
        """
        if (
            state.season_type in SCORING_SEASON_TYPES
            and state.season == state.league_season
        ):
            leagues, playoff_leagues = await asyncio.gather(
                self.client.get_user_leagues(self.user_id, state.league_season),
                self._async_fetch_playoff_leagues(state.league_season),
            )
            return (*leagues, *playoff_leagues)
        leagues, previous, playoff_leagues = await asyncio.gather(
            self.client.get_user_leagues(self.user_id, state.league_season),
            self.client.get_user_leagues(self.user_id, state.previous_league_season),
            self._async_fetch_playoff_leagues(
                state.league_season, state.previous_league_season
            ),
        )
        renewed = {league.league_id for league in leagues} | {
            league.previous_league_id for league in leagues
        }
        return (
            *leagues,
            *(league for league in previous if league.league_id not in renewed),
            *playoff_leagues,
        )

    async def _async_fetch_playoff_leagues(
        self, *seasons: str
    ) -> tuple[SleeperLeague, ...]:
        """Fetch the leagues of some seasons that are played in the NFL playoffs.

        Only the undocumented GraphQL API knows them. Should it fail, the
        account's other leagues go on, with the playoff leagues known so far.
        """
        try:
            results = await asyncio.gather(
                *(
                    self.client.get_user_playoff_leagues(self.user_id, season)
                    for season in seasons
                )
            )
        except SleeperError as err:
            if not self._playoff_leagues_failed:
                _LOGGER.warning("Could not look up the playoff leagues: %s", err)
                self._playoff_leagues_failed = True
            return tuple(
                league
                for league in self._leagues
                if league.is_playoff_league and league.season in seasons
            )
        if self._playoff_leagues_failed:
            _LOGGER.info("The playoff leagues can be looked up again")
            self._playoff_leagues_failed = False
        return tuple(league for leagues in results for league in leagues)

    @callback
    def _async_migrate_renewed_leagues(
        self, leagues: tuple[SleeperLeague, ...]
    ) -> bool:
        """Hand the devices of last season's leagues over to the renewed ones.

        The device and its entities are identified by the league ID, which
        is new every season. Moving them to the new ID keeps entity IDs,
        history, settings and everything that refers to the device. It only
        follows one renewal: a league renewed twice while Home Assistant was
        not running starts with a new device.

        Entities that are set up cannot change their league, so while the
        entry is loaded it is reloaded instead and the hand-over happens in
        the first refresh of the new setup. Returns whether that is the case.
        """
        device_registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        for league in leagues:
            # A playoff league made from a regular one does not replace it.
            if (
                previous_id := league.previous_league_id
            ) is None or league.is_playoff_league:
                continue
            identifier = league_device_identifier(self.user_id, league.league_id)
            device = device_registry.async_get_device_by_identifier(
                league_device_identifier(self.user_id, previous_id),
                config_entry_id=entry_id,
            )
            if device is None or device_registry.async_get_device_by_identifier(
                identifier, config_entry_id=entry_id
            ):
                continue
            if self.config_entry.state is ConfigEntryState.LOADED:
                _LOGGER.debug("League %s was renewed, reloading", league.name)
                self.hass.config_entries.async_schedule_reload(entry_id)
                return True
            _LOGGER.debug("Moving the device of league %s to its renewal", league.name)
            device_registry.async_update_device(device.id, new_identifiers={identifier})
            old_prefix = f"{self.user_id}_{previous_id}_"
            new_prefix = f"{self.user_id}_{league.league_id}_"
            for entity in er.async_entries_for_device(
                entity_registry, device.id, include_disabled_entities=True
            ):
                # Other integrations can attach entities to the device.
                if entity.platform == DOMAIN and entity.unique_id.startswith(
                    old_prefix
                ):
                    entity_registry.async_update_entity(
                        entity.entity_id,
                        new_unique_id=new_prefix
                        + entity.unique_id.removeprefix(old_prefix),
                    )
        return False

    def _warn_about_unknown_statuses(self) -> None:
        """Log league statuses the league status sensor has no state for."""
        for league in self._leagues:
            if league.status in LEAGUE_STATUSES:
                continue
            if league.status not in self._unknown_statuses:
                _LOGGER.warning(
                    "League %s has the unknown status %r, please report this",
                    league.name,
                    league.status,
                )
                self._unknown_statuses.add(league.status)

    async def _async_refresh_league_details(self, league: SleeperLeague) -> None:
        """Reload the members and the draft of one league."""
        self._league_users[league.league_id] = await self.client.get_league_users(
            league.league_id
        )
        await self._async_refresh_draft(league)
        self._details_due.discard(league.league_id)

    @callback
    def _async_schedule_player_refresh(self) -> None:
        """Download the player list in the background.

        The list is over 10 MB and only supplies names, positions and injury
        statuses. Waiting for it would hold up the first poll, and with it
        the entities, for no gain: the entities are written again as soon as
        it has arrived.
        """
        if self._players_refresh is not None and not self._players_refresh.done():
            return
        self._players_refresh = self.config_entry.async_create_background_task(
            self.hass, self._async_refresh_players(), f"{DOMAIN} player list"
        )

    async def _async_refresh_players(self) -> None:
        """Refresh the shared player list and rewrite the entities."""
        try:
            await self.players.async_refresh_if_stale()
        except SleeperError as err:
            # Player names are a nicety: a failed download must not fail a poll.
            _LOGGER.warning("Could not download the Sleeper player list: %s", err)
            return
        # Within the retry interval of a failed download nothing was fetched,
        # so there is nothing new to write.
        if self.players.stale:
            return
        self.async_update_listeners()

    @callback
    def _async_remove_stale_league_devices(self) -> None:
        """Remove the devices of leagues the account is no longer part of.

        Removing a device also removes its entities. Without any league
        nothing is removed: an empty list at the first refresh is far more
        likely a hiccup than the account having left every league at once.
        Nor is anything while the playoff leagues cannot be looked up, which
        would make them look like leagues the account has left.
        """
        if not self._leagues or self._playoff_leagues_failed:
            return
        keep = {
            (DOMAIN, self.user_id),
            *(
                league_device_identifier(self.user_id, league.league_id)
                for league in self._leagues
            ),
        }
        device_registry = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        ):
            if device.identifiers and not device.identifiers & keep:
                _LOGGER.debug("Removing device of stale league %s", device.name)
                device_registry.async_remove_device(device.id)

    async def _async_refresh_draft(self, league: SleeperLeague) -> None:
        """Load the draft of a league with its picks and trades.

        A finished draft never changes, so once all its picks are loaded it
        is kept and not requested again. Some can be missing at first: the
        CDN caches the draft and its picks separately.
        """
        cached = self._drafts.pop(league.league_id, None)
        if league.draft_id is None:
            return
        if cached is not None and cached.draft_id == league.draft_id:
            # Also what is left should the new answer be malformed.
            self._drafts[league.league_id] = cached
            picks = self._draft_picks.get(cached.draft_id, ())
            if (
                cached.status == DRAFT_STATUS_COMPLETE
                and len(picks) >= cached.total_picks
            ):
                return
        try:
            await self._async_load_draft(league, league.draft_id, with_trades=True)
        except SleeperNotFoundError:
            _LOGGER.debug("League %s has no draft %s", league.name, league.draft_id)
            self._drafts.pop(league.league_id, None)

    async def _async_load_draft(
        self, league: SleeperLeague, draft_id: str, *, with_trades: bool
    ) -> None:
        """Request a draft and, once it has started, its picks and trades.

        They are stored together or not at all: a running draft without its
        picks would be back at the first pick, and a finished one is never
        requested again. A malformed answer only concerns this league, so it
        leaves the draft as it was instead of failing the whole account.
        ``with_trades`` loads the trades before the draft has started, too.
        """
        picks: tuple[SleeperDraftPick, ...] | None = None
        trades: tuple[SleeperTradedPick, ...] | None = None
        try:
            draft = await self.client.get_draft(draft_id)
            started = draft.status != DRAFT_STATUS_PRE_DRAFT
            if started:
                picks = await self.client.get_draft_picks(draft_id)
            if started or with_trades:
                trades = await self.client.get_draft_traded_picks(draft_id)
        except SleeperMalformedAnswerError as err:
            if draft_id not in self._malformed_drafts:
                _LOGGER.warning(
                    "Could not read the draft of league %s: %s", league.name, err
                )
                self._malformed_drafts.add(draft_id)
            return
        if draft_id in self._malformed_drafts:
            _LOGGER.info("The draft of league %s can be read again", league.name)
            self._malformed_drafts.discard(draft_id)
        self._drafts[league.league_id] = draft
        if picks is not None:
            self._draft_picks[draft_id] = picks
        if trades is not None:
            self._traded_picks[draft_id] = trades

    async def _async_fetch_draft(
        self, league: SleeperLeague, *, refreshed: bool
    ) -> tuple[
        SleeperDraft | None,
        tuple[SleeperDraftPick, ...],
        tuple[SleeperTradedPick, ...],
    ]:
        """Fetch the draft state of a league that is not in season yet.

        Until the draft is complete, the draft object is reloaded every poll
        to notice when it starts, pauses and finishes. Once it has started,
        the picks and trades are reloaded too; the poll in which it turns
        complete fetches the final picks a last time. ``refreshed`` tells that
        the same poll has reloaded the draft already.
        """
        if (draft := self._drafts.get(league.league_id)) is None:
            return None, (), ()
        if draft.status != DRAFT_STATUS_COMPLETE and not refreshed:
            try:
                await self._async_load_draft(league, draft.draft_id, with_trades=False)
            except SleeperNotFoundError:
                _LOGGER.debug("Draft %s of %s is gone", draft.draft_id, league.name)
                del self._drafts[league.league_id]
                return None, (), ()
            draft = self._drafts[league.league_id]
        return (
            draft,
            self._draft_picks.get(draft.draft_id, ()),
            self._traded_picks.get(draft.draft_id, ()),
        )

    async def _async_fetch_all_leagues(
        self, now: datetime, state: SleeperSportState
    ) -> list[SleeperLeagueData]:
        """Fetch the enabled leagues and return the ones that could be loaded.

        One league takes three requests; fetching the leagues in parallel
        keeps a poll as short as its slowest league.
        """
        self._async_update_disabled_leagues()
        leagues = [
            league
            for league in self._leagues
            if league.league_id not in self.disabled_leagues
        ]
        results = await asyncio.gather(
            *(self._async_try_league(league, state) for league in leagues)
        )
        fetched: list[SleeperLeagueData] = []
        failures: dict[str, SleeperLeagueFailure] = {}
        for league, result in zip(leagues, results, strict=True):
            if isinstance(result, SleeperLeagueData):
                fetched.append(result)
                continue
            known = self.league_failures.get(league.league_id)
            failures[league.league_id] = SleeperLeagueFailure(
                since=now if known is None else known.since, error=result
            )
        if failures and not fetched:
            error = next(iter(failures.values())).error
            raise UpdateFailed(f"Error communicating with Sleeper: {error}") from error
        for league in leagues:
            failure = failures.get(league.league_id)
            failed_before = league.league_id in self.league_failures
            if failure is not None and not failed_before:
                _LOGGER.warning(
                    "Could not load league %s: %s", league.name, failure.error
                )
            elif failure is None and failed_before:
                _LOGGER.info("League %s can be loaded again", league.name)
        self.league_failures = failures
        return fetched

    @callback
    def _async_update_disabled_leagues(self) -> None:
        """Find the leagues whose device the user disabled.

        What the last poll knew about them is forgotten. Otherwise everything
        that happened meanwhile would be reported once they are enabled again.
        """
        device_registry = dr.async_get(self.hass)
        disabled: set[str] = set()
        for league in self._leagues:
            device = device_registry.async_get_device_by_identifier(
                league_device_identifier(self.user_id, league.league_id),
                config_entry_id=self.config_entry.entry_id,
            )
            if device is None or device.disabled_by is not dr.DeviceEntryDisabler.USER:
                continue
            disabled.add(league.league_id)
            self._matchup_finished.pop(league.league_id, None)
            self._matchup_finishing.pop(league.league_id, None)
            if (draft := self._drafts.get(league.league_id)) is not None:
                self._last_picked.pop(draft.draft_id, None)
                self._last_pick_no.pop(draft.draft_id, None)
                self._last_on_the_clock.pop(draft.draft_id, None)
        self.disabled_leagues = frozenset(disabled)

    async def _async_try_league(
        self, league: SleeperLeague, state: SleeperSportState
    ) -> SleeperLeagueData | SleeperError:
        """Fetch the data of one league, or return why that failed."""
        try:
            return await self._async_fetch_league(league, state)
        except SleeperError as err:
            return err

    async def _async_fetch_league(
        self, league: SleeperLeague, state: SleeperSportState
    ) -> SleeperLeagueData:
        """Fetch the data of one league.

        The weeks of the regular season and the NFL playoffs both count from
        1, so a league only has matchups in the season type it is played in.
        """
        refreshed = league.league_id in self._details_due
        if refreshed:
            await self._async_refresh_league_details(league)
        rosters = await self.client.get_rosters(league.league_id)
        matchups: tuple[SleeperMatchup, ...] = ()
        if (
            league.status in LEAGUE_PLAYING_STATUSES
            and state.season_type in SCORING_SEASON_TYPES
            and state.season_type == league.season_type
        ):
            matchups = await self.client.get_matchups(league.league_id, state.week)
        draft, draft_picks, traded_picks = await self._async_fetch_draft(
            league, refreshed=refreshed
        )
        return SleeperLeagueData(
            league=league,
            rosters=rosters,
            users=self._league_users.get(league.league_id, ()),
            matchups=matchups,
            week=state.week,
            # An own roster comes before one the account only co-owns.
            my_roster=next(
                (
                    roster
                    for roster in sorted(
                        rosters, key=lambda roster: roster.owner_id != self.user_id
                    )
                    if roster.is_managed_by(self.user_id)
                ),
                None,
            ),
            player_lookup=self.players.get,
            draft=draft,
            draft_picks=draft_picks,
            traded_picks=traded_picks,
        )

    async def _async_add_projections(
        self,
        now: datetime,
        state: SleeperSportState,
        leagues: dict[str, SleeperLeagueData],
    ) -> dict[str, SleeperLeagueData]:
        """Attach the starters' projections and the week's games to the leagues.

        Both come from Sleeper's undocumented GraphQL API, which is not
        cached, so they are kept and only requested again when they can have
        changed; see ``_games_due`` and ``_projections_due``. One request
        covers the starters of the matchups that matter to the account in all
        leagues. When a request fails, the poll goes on with what is kept
        (nothing, if the week's games were never loaded) and that request is
        retried on the next one; the other one's answer is used.
        """
        starters = {
            player_id
            for data in leagues.values()
            for matchup in data.relevant_matchups
            for player_id in matchup.starters
            if player_id != EMPTY_SLOT_PLAYER_ID
        }
        if not starters:
            return leagues
        week = (state.season, state.season_type, state.week)
        if week != self._projections_week:
            self._projections_week = week
            self._projections = {}
            self._projections_requested = set()
            self._final_projections = set()
            self._projections_fetched = None
            self._games = None
            self._games_fetched = None
        cached = self._with_projections(leagues)
        refresh, full_refresh = self._projections_due(now, starters, cached)
        games_due = self._games_due(now, cached)
        projections, games = await asyncio.gather(
            _or_error(self._async_fetch_projections(state, refresh)),
            _or_error(self._async_fetch_games(state, due=games_due)),
        )
        error: SleeperError | None = None
        if isinstance(projections, SleeperError):
            error, projections = projections, None
        if isinstance(games, SleeperError):
            error, games = games, None
        if error is not None:
            if not self._projections_failed:
                _LOGGER.warning("Could not load the Sleeper projections: %s", error)
                self._projections_failed = True
        elif self._projections_failed:
            _LOGGER.info("Sleeper projections are available again")
            self._projections_failed = False
        if games is not None:
            self._games = games
            self._games_fetched = now
        if projections is not None:
            # A player missing from the answer has no projection (any more).
            for player_id in refresh:
                self._projections.pop(player_id, None)
            self._projections.update(projections)
            self._projections_requested |= refresh
            if full_refresh:
                self._projections_fetched = now
        result = self._with_projections(leagues)
        if projections is not None:
            # Sleeper keeps a projection as it is once the game has started.
            self._final_projections |= {
                player_id
                for data in result.values()
                for player_id in refresh
                if (game := data.starter_game(player_id)) is not None
                and game.status != GAME_STATUS_PRE_GAME
            }
        return result

    def _with_projections(
        self, leagues: dict[str, SleeperLeagueData]
    ) -> dict[str, SleeperLeagueData]:
        """Attach the kept projections and games to the leagues, once loaded."""
        if self._games is None:
            return leagues
        projections = MappingProxyType(dict(self._projections))
        games = MappingProxyType(
            {team: game for game in self._games for team in game.teams}
        )
        return {
            league_id: replace(data, projections=projections, games=games)
            for league_id, data in leagues.items()
        }

    def _games_due(self, now: datetime, leagues: dict[str, SleeperLeagueData]) -> bool:
        """Return whether the week's games have to be requested again.

        They are needed every poll while a game with a starter of the
        account's matchups is running, or past its kickoff and not marked as
        started yet. Otherwise only the kickoff times matter, which are known
        weeks ahead, so an hourly request follows schedule changes.
        """
        if (
            self._games_fetched is None
            or now - self._games_fetched >= GAMES_REFRESH_INTERVAL
        ):
            return True
        return any(
            game.status == GAME_STATUS_IN_GAME
            or (
                game.status == GAME_STATUS_PRE_GAME
                and game.start_time is not None
                and game.start_time <= now
            )
            for data in leagues.values()
            for game in data.matchup_games
        )

    def _projections_due(
        self,
        now: datetime,
        starters: set[str],
        leagues: dict[str, SleeperLeagueData],
    ) -> tuple[set[str], bool]:
        """Return the starters whose projections have to be requested again.

        A starter new to a line-up is requested right away. All starters
        whose game had not started at their last request are requested
        hourly (Sleeper updates projections about that often) and after a
        kickoff of one of the matchups' games, which picks up players ruled
        out shortly before. The flag tells whether it is such a full refresh.
        """
        fetched = self._projections_fetched
        full_refresh = (
            fetched is None
            or now - fetched >= PROJECTIONS_REFRESH_INTERVAL
            or any(
                game.start_time is not None and fetched < game.start_time <= now
                for data in leagues.values()
                for game in data.matchup_games
            )
        )
        if full_refresh:
            return starters - self._final_projections, True
        return starters - self._projections_requested, False

    async def _async_fetch_projections(
        self, state: SleeperSportState, player_ids: set[str]
    ) -> dict[str, SleeperProjection] | None:
        """Request the projections of some players, ``None`` if there are none."""
        if not player_ids:
            return None
        return await self.client.get_projections(
            state.season, state.season_type, state.week, sorted(player_ids)
        )

    async def _async_fetch_games(
        self, state: SleeperSportState, *, due: bool
    ) -> tuple[SleeperGame, ...] | None:
        """Request the week's games if they are due, ``None`` otherwise."""
        if not due:
            return None
        return await self.client.get_games(state.season, state.season_type, state.week)

    def _detect_points_changes(
        self, leagues: dict[str, SleeperLeagueData]
    ) -> dict[str, SleeperLeagueData]:
        """Compare starter points of the account's matchups with the last poll.

        Only the starters of both rosters in the account's own matchup are
        watched, and only changes of at least ``NOTABLE_POINTS_DELTA`` in one
        poll count, so the yardage trickle stays quiet and touchdowns, field
        goals and fumbles come through. Keys include the week, so a new week
        starts from scratch instead of reporting every player dropping to
        zero. The biggest change of a poll is remembered as the league's last
        big play until the next poll with changes. The points of a league that
        failed to load are kept for the comparison once it is back.
        """
        current = {
            key: points
            for key, points in self._last_player_points.items()
            if key[0] in self.league_failures
        }
        result: dict[str, SleeperLeagueData] = {}
        for league_id, data in leagues.items():
            changes: list[SleeperPointsChange] = []
            for matchup in (data.my_matchup, data.opponent_matchup):
                if matchup is None:
                    continue
                for player_id in matchup.starters:
                    if player_id == EMPTY_SLOT_PLAYER_ID:
                        continue
                    points = matchup.players_points.get(player_id, 0.0)
                    key = (league_id, data.week, matchup.roster_id, player_id)
                    current[key] = points
                    previous = self._last_player_points.get(key)
                    # Rounded, or float noise drops some changes of exactly 3.
                    if (
                        previous is None
                        or abs(round(points - previous, 2)) < NOTABLE_POINTS_DELTA
                    ):
                        continue
                    player = self.players.get(player_id)
                    changes.append(
                        SleeperPointsChange(
                            roster_id=matchup.roster_id,
                            player_id=player_id,
                            player=player,
                            picture=(
                                None
                                if player is None
                                else player.picture_url(self.sport)
                            ),
                            previous=previous,
                            points=points,
                            is_mine=matchup is data.my_matchup,
                            week=data.week,
                        )
                    )
            if changes:
                self._last_big_play[league_id] = max(
                    changes, key=lambda change: abs(change.delta)
                )
            result[league_id] = replace(
                data,
                points_changes=tuple(changes),
                last_big_play=self._last_big_play.get(league_id),
            )
        self._last_player_points = current
        return result

    @callback
    def _queue_scoring_events(self, data: SleeperLeagueData) -> None:
        """Queue one bus event per notable points change of a league.

        The league device's ID is included so the events show up on the
        device's activity feed; logbook.py renders them.
        """
        if not data.points_changes:
            return
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            league_device_identifier(self.user_id, data.league.league_id),
            config_entry_id=self.config_entry.entry_id,
        )
        matchup_id = data.my_matchup.matchup_id if data.my_matchup else None
        for change in data.points_changes:
            player = change.player
            self._queue_event(
                EVENT_PLAYER_SCORED,
                {
                    ATTR_DEVICE_ID: device.id if device else None,
                    "user_id": self.user_id,
                    "league_id": data.league.league_id,
                    "league": data.league.name,
                    "player_id": change.player_id,
                    "player": change.player_name,
                    "position": player.position if player else None,
                    "team": player.team if player else None,
                    "picture": change.picture,
                    "roster_id": change.roster_id,
                    "is_mine": change.is_mine,
                    "previous_points": change.previous,
                    "points": change.points,
                    "delta": change.delta,
                    "week": data.week,
                    "matchup_id": matchup_id,
                },
            )

    def _detect_finished_matchups(
        self, leagues: dict[str, SleeperLeagueData]
    ) -> set[str]:
        """Return the leagues whose matchup is over and has its final points.

        A league is returned once per week, and not for a matchup that was
        over already at the first poll that saw it, so a restart does not
        repeat the event. While the games are unknown, nothing changes: the
        event comes late rather than never.

        The matchup points come from a CDN that can answer with the ones of
        the poll before, the state of the games does not. The points of the poll that first
        sees the last game over can miss its last plays, so the matchup only
        counts as finished at the poll after that.
        """
        confirmed: set[str] = set()
        for league_id, data in leagues.items():
            finished, week = data.matchup_finished, data.week
            if finished is None or data.opponent_matchup is None:
                continue
            seen = self._matchup_finished.get(league_id)
            if seen == (week, True):
                continue
            if finished and seen == (week, False):
                if self._matchup_finishing.get(league_id) != week:
                    self._matchup_finishing[league_id] = week
                    continue
                confirmed.add(league_id)
            self._matchup_finishing.pop(league_id, None)
            self._matchup_finished[league_id] = (week, finished)
        return confirmed

    @callback
    def _queue_matchup_finished(self, data: SleeperLeagueData) -> None:
        """Queue the event for the end of the account's matchup."""
        mine, theirs = data.my_matchup, data.opponent_matchup
        if TYPE_CHECKING:
            assert mine is not None
            assert theirs is not None
        league_id = data.league.league_id
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            league_device_identifier(self.user_id, league_id),
            config_entry_id=self.config_entry.entry_id,
        )
        self._queue_event(
            EVENT_MATCHUP_FINISHED,
            {
                ATTR_DEVICE_ID: device.id if device else None,
                "user_id": self.user_id,
                "league_id": league_id,
                "league": data.league.name,
                "week": data.week,
                "matchup_id": mine.matchup_id,
                "result": data.matchup_result,
                "team": data.my_team_name,
                "points": mine.score,
                "opponent": data.opponent_name,
                "opponent_points": theirs.score,
            },
        )

    def _detect_new_picks(
        self, leagues: dict[str, SleeperLeagueData]
    ) -> dict[str, SleeperLeagueData]:
        """Single out the draft picks made since the last poll.

        The first poll that sees a draft only records where it stands, so a
        restart during a draft does not replay every pick made so far.
        """
        result: dict[str, SleeperLeagueData] = {}
        for league_id, data in leagues.items():
            if (draft := data.draft) is None:
                result[league_id] = data
                continue
            last = data.last_draft_pick
            highest = 0 if last is None else last.pick_no
            previous = self._last_pick_no.get(draft.draft_id)
            self._last_pick_no[draft.draft_id] = highest
            new_picks = (
                ()
                if previous is None
                else tuple(pick for pick in data.draft_picks if pick.pick_no > previous)
            )
            result[league_id] = replace(data, new_draft_picks=new_picks)
        return result

    @callback
    def _queue_draft_events(self, data: SleeperLeagueData) -> None:
        """Queue one event per new draft pick and one when the clock moves on.

        The on-the-clock event fires whenever another pick comes up, for
        every team, with ``is_mine`` telling whether it is the account's
        turn. The first poll that sees a draft fires nothing.
        """
        if (draft := data.draft) is None:
            return
        on_the_clock = data.on_the_clock
        current = None if on_the_clock is None else on_the_clock.pick_no
        previous = self._last_on_the_clock.get(draft.draft_id, current)
        first_sighting = draft.draft_id not in self._last_on_the_clock
        self._last_on_the_clock[draft.draft_id] = current
        if first_sighting or (not data.new_draft_picks and current == previous):
            return

        device = dr.async_get(self.hass).async_get_device_by_identifier(
            league_device_identifier(self.user_id, data.league.league_id),
            config_entry_id=self.config_entry.entry_id,
        )
        common = {
            ATTR_DEVICE_ID: device.id if device else None,
            "user_id": self.user_id,
            "league_id": data.league.league_id,
            "league": data.league.name,
            "draft_id": draft.draft_id,
        }
        for pick in data.new_draft_picks:
            user = data.user_for_roster_id(pick.roster_id)
            self._queue_event(
                EVENT_DRAFT_PICK,
                {
                    **common,
                    "pick_no": pick.pick_no,
                    "round": pick.round,
                    "pick_in_round": draft.pick_in_round(pick.pick_no),
                    "pick": f"{pick.round}.{draft.pick_in_round(pick.pick_no):02d}",
                    "roster_id": pick.roster_id,
                    "picked_by": None if user is None else user.name,
                    "picked_by_user_id": pick.picked_by,
                    "player_id": pick.player_id,
                    "player": pick.player.name,
                    "position": pick.player.position,
                    "team": pick.player.team,
                    "picture": pick.player.picture_url(self.sport),
                    "is_mine": data.pick_is_mine(pick),
                    "is_keeper": pick.is_keeper,
                },
            )
        if on_the_clock is None or current == previous:
            return
        deadline = data.pick_deadline
        self._queue_event(
            EVENT_DRAFT_ON_THE_CLOCK,
            {
                **common,
                "pick_no": on_the_clock.pick_no,
                "round": on_the_clock.round,
                "pick_in_round": on_the_clock.pick_in_round,
                "pick": on_the_clock.label,
                "roster_id": on_the_clock.roster_id,
                "team": on_the_clock.team_name,
                "picture": (
                    None if on_the_clock.user is None else on_the_clock.user.avatar_url
                ),
                "is_mine": on_the_clock.is_mine,
                "deadline": None if deadline is None else deadline.isoformat(),
                "picks_until_mine": data.picks_until_mine,
            },
        )

    def _update_interval_for(
        self,
        now: datetime,
        state: SleeperSportState,
        leagues: dict[str, SleeperLeagueData],
    ) -> None:
        """Pick the next update interval from the games and the observed activity.

        A running game with a starter of the account's matchups, on either
        side, or changing points in those matchups switch to the live
        interval; games without such starters and other teams' matchups do
        not count. The next kickoff of such a game pulls the poll forward.
        Otherwise a running draft polls at the draft interval, and a draft
        scheduled to start before the next poll pulls the poll forward too.
        Points are compared within a week, so the drop to zero when a new
        week starts is no activity. A league that failed to load, whose games
        are unknown, is retried at the live interval for a while.
        """
        points = {
            (league_id, data.week, matchup.roster_id): matchup.points
            for league_id, data in leagues.items()
            for matchup in (data.my_matchup, data.opponent_matchup)
            if matchup is not None
        }
        picked = {
            data.draft.draft_id: data.draft.last_picked
            for data in leagues.values()
            if data.draft is not None
        }
        changed = any(
            self._last_points[key] != value
            for key, value in points.items()
            if key in self._last_points
        ) or any(
            self._last_picked[key] != value
            for key, value in picked.items()
            if key in self._last_picked
        )
        self._last_points = points
        self._last_picked = picked
        if changed:
            self._last_activity = now

        interval: timedelta
        if (
            self._last_activity is not None
            and now - self._last_activity < LIVE_GRACE_PERIOD
        ):
            interval = LIVE_UPDATE_INTERVAL
        elif any(data.draft_in_progress for data in leagues.values()):
            interval = DRAFT_UPDATE_INTERVAL
        elif state.season_type in SCORING_SEASON_TYPES:
            interval = IDLE_SEASON_UPDATE_INTERVAL
        else:
            interval = IDLE_OFFSEASON_UPDATE_INTERVAL

        for data in leagues.values():
            draft = data.draft
            if (
                draft is None
                or draft.status != DRAFT_STATUS_PRE_DRAFT
                or draft.start_time is None
            ):
                continue
            until_start = draft.start_time - now
            if until_start > timedelta(0):
                interval = min(interval, max(until_start, LIVE_UPDATE_INTERVAL))
            elif -until_start < DRAFT_START_GRACE_PERIOD:
                interval = min(interval, DRAFT_UPDATE_INTERVAL)

        interval = self._interval_for_games(now, leagues, interval)
        if any(
            self._matchup_finishing.get(league_id) == data.week
            for league_id, data in leagues.items()
        ):
            # One more poll for the final points.
            interval = LIVE_UPDATE_INTERVAL
        if any(
            now - failure.since < LIVE_GRACE_PERIOD
            for failure in self.league_failures.values()
        ):
            interval = LIVE_UPDATE_INTERVAL

        if interval != self.update_interval:
            _LOGGER.debug("Switching update interval to %s", interval)
            self.update_interval = interval

    @staticmethod
    def _interval_for_games(
        now: datetime, leagues: dict[str, SleeperLeagueData], interval: timedelta
    ) -> timedelta:
        """Shorten the interval for the games of the account's matchups.

        Only games in which a starter of either side plays count. A running
        one switches to the live interval, and the next kickoff pulls the
        poll forward. A game past its kickoff that Sleeper still shows as not
        started keeps the live interval for a while.
        """
        games = {
            game.game_id: game
            for data in leagues.values()
            for game in data.matchup_games
        }
        for game in games.values():
            if game.status == GAME_STATUS_IN_GAME:
                return LIVE_UPDATE_INTERVAL
            if game.status != GAME_STATUS_PRE_GAME or game.start_time is None:
                continue
            until_kickoff = game.start_time - now
            if until_kickoff > timedelta(0):
                interval = min(interval, max(until_kickoff, LIVE_UPDATE_INTERVAL))
            elif -until_kickoff < KICKOFF_GRACE_PERIOD:
                return LIVE_UPDATE_INTERVAL
        return interval
