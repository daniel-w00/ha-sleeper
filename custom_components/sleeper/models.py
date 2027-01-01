"""Data the entities of the Sleeper integration consume.

The coordinator fills these classes with the API models; everything derived
from them is computed here, without I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
import math
from typing import TYPE_CHECKING

from .api import (
    DRAFT_STATUS_DRAFTING,
    DRAFT_STATUS_PAUSED,
    DRAFT_TYPE_AUCTION,
    GAME_STATUS_COMPLETE,
    GAME_STATUS_IN_GAME,
    SleeperDraft,
    SleeperDraftPick,
    SleeperGame,
    SleeperLeague,
    SleeperLeagueUser,
    SleeperMatchup,
    SleeperPlayer,
    SleeperProjection,
    SleeperRoster,
    SleeperSportState,
    SleeperTradedPick,
    SleeperUser,
)
from .const import (
    CHOP_STATUS_ALIVE,
    CHOP_STATUS_CHAMPION,
    CHOP_STATUS_CHOPPED,
    EMPTY_SLOT_PLAYER_ID,
    LEAGUE_PLAYING_STATUSES,
    LEAGUE_STATUS_COMPLETE,
    MATCHUP_MARGIN_STDDEV,
    PLAYER_STATUS_INACTIVE,
    PLAYOFF_CHOP_SURVIVORS,
    STARTER_OUT_INJURY_STATUSES,
    STARTER_STATUS_BYE,
)

# Draft statuses in which picks are being made (or waiting to be made).
DRAFT_ACTIVE_STATUSES = frozenset({DRAFT_STATUS_DRAFTING, DRAFT_STATUS_PAUSED})

type PlayerLookup = Callable[[str], SleeperPlayer | None]


def _no_player(player_id: str) -> SleeperPlayer | None:
    """Player lookup used when no player list is available."""
    return None


@dataclass(frozen=True, slots=True)
class SleeperPointsChange:
    """A starter's fantasy points changed notably between two polls."""

    roster_id: int
    player_id: str
    player: SleeperPlayer | None
    picture: str | None
    previous: float
    points: float
    is_mine: bool
    week: int

    @property
    def delta(self) -> float:
        """Return the change in points."""
        return round(self.points - self.previous, 2)

    @property
    def player_name(self) -> str:
        """Return the player's name, or the ID if the player is unknown."""
        return self.player.name if self.player is not None else self.player_id


@dataclass(frozen=True, slots=True)
class SleeperStarter:
    """A starting slot of the account's roster.

    ``on_bye`` tells that the player's team has no game in a week that still
    has games to play.
    """

    slot: str
    player_id: str
    player: SleeperPlayer | None
    on_bye: bool = False

    @property
    def name(self) -> str | None:
        """Return the player's name, the ID if unknown, or ``None`` when empty."""
        if self.is_empty:
            return None
        if self.player is not None:
            return self.player.name
        return self.player_id

    @property
    def is_empty(self) -> bool:
        """Return whether the slot has no player."""
        return self.player_id == EMPTY_SLOT_PLAYER_ID

    @property
    def status(self) -> str | None:
        """Return the reason the starter is not expected to play, if any."""
        if self.is_empty:
            return "Empty"
        if self.player is None:
            return None
        if self.player.injury_status in STARTER_OUT_INJURY_STATUSES:
            return self.player.injury_status
        if self.player.status == PLAYER_STATUS_INACTIVE:
            return self.player.status
        if self.on_bye:
            return STARTER_STATUS_BYE
        return None


@dataclass(frozen=True, slots=True)
class SleeperOutlook:
    """Where one side of a matchup is heading, from its starters' projections.

    ``remaining`` is the projected points still to come: each starter's
    projection times the share of their game that is left. ``projection``
    is the line-up's pre-game projection, all games included.
    """

    points: float
    remaining: float
    projection: float
    yet_to_play: int
    playing: int

    @property
    def projected(self) -> float:
        """Return the points the side is projected to end the week with."""
        return round(self.points + self.remaining, 2)


@dataclass(frozen=True, slots=True)
class SleeperUpcomingPick:
    """A draft pick that has not been made yet, and the team that owns it."""

    pick_no: int
    round: int
    pick_in_round: int
    roster_id: int | None
    user: SleeperLeagueUser | None
    is_mine: bool

    @property
    def label(self) -> str:
        """Return the pick in Sleeper's ``round.pick`` notation, e.g. ``2.06``."""
        return f"{self.round}.{self.pick_in_round:02d}"

    @property
    def team_name(self) -> str | None:
        """Return the name of the team that owns the pick, if known."""
        return None if self.user is None else self.user.name


@dataclass(frozen=True, slots=True)
class SleeperLeagueData:
    """Everything the entities of one league consume.

    All derived values are computed from the API models here so the entities
    stay trivial. ``my_roster`` is the roster the account owns or co-owns,
    ``None`` if there is none (it left, or is a commissioner without a team).
    """

    league: SleeperLeague
    rosters: tuple[SleeperRoster, ...]
    users: tuple[SleeperLeagueUser, ...]
    matchups: tuple[SleeperMatchup, ...]
    week: int
    my_roster: SleeperRoster | None
    player_lookup: PlayerLookup = _no_player
    # Notable changes since the last poll, and the biggest one seen so far.
    points_changes: tuple[SleeperPointsChange, ...] = ()
    last_big_play: SleeperPointsChange | None = None
    # The league's draft; ``None`` if the league has none. Picks are only
    # loaded once the draft has started, and the new ones since the last
    # poll are singled out for the events.
    draft: SleeperDraft | None = None
    draft_picks: tuple[SleeperDraftPick, ...] = ()
    traded_picks: tuple[SleeperTradedPick, ...] = ()
    new_draft_picks: tuple[SleeperDraftPick, ...] = ()
    # Projections of the starters in the account's matchup and the week's
    # games by team; ``None`` when they could not be loaded.
    projections: Mapping[str, SleeperProjection] | None = None
    games: Mapping[str, SleeperGame] | None = None

    def _starters(self, player_ids: tuple[str, ...]) -> tuple[SleeperStarter, ...]:
        """Resolve a list of starter IDs to slots and players."""
        slots = self.league.roster_positions
        players = [self.player_lookup(player_id) for player_id in player_ids]
        return tuple(
            SleeperStarter(
                slot=slots[index] if index < len(slots) else "?",
                player_id=player_id,
                player=player,
                on_bye=self._on_bye(player),
            )
            for index, (player_id, player) in enumerate(
                zip(player_ids, players, strict=True)
            )
        )

    def _on_bye(self, player: SleeperPlayer | None) -> bool:
        """Return whether a player's team has no game this week.

        Unknown, and so ``False``, without the week's games or the player's
        team. Once every game of the week is over, the line-up on the roster
        is next week's, whose games are not loaded yet; nobody counts as on
        a bye then.
        """
        if self.games is None or player is None or player.team is None:
            return False
        if all(game.status == GAME_STATUS_COMPLETE for game in self.games.values()):
            return False
        return player.team not in self.games

    @property
    def my_starters(self) -> tuple[SleeperStarter, ...]:
        """Return the account's current line-up as set on the roster.

        A chopped team has no line-up; Sleeper leaves it with empty slots.
        Sleeper lets you edit the line-up for the next week while the current
        week is still being played, so this can differ from
        ``matchup_starters``.
        """
        if self.my_roster is None or self.my_roster.eliminated is not None:
            return ()
        return self._starters(self.my_roster.starters)

    @property
    def matchup_starters(self) -> tuple[SleeperStarter, ...]:
        """Return the line-up locked in for the current week's matchup."""
        if self.my_matchup is None:
            return ()
        return self._starters(self.my_matchup.starters)

    @property
    def starters_out(self) -> tuple[SleeperStarter, ...]:
        """Return starters not expected to play: out, on a bye, or missing."""
        return tuple(
            starter for starter in self.my_starters if starter.status is not None
        )

    def user_for_roster(self, roster: SleeperRoster) -> SleeperLeagueUser | None:
        """Return the league member owning a roster, if any."""
        if roster.owner_id is None:
            return None
        return next(
            (user for user in self.users if user.user_id == roster.owner_id), None
        )

    def user_for_roster_id(self, roster_id: int | None) -> SleeperLeagueUser | None:
        """Return the league member owning the roster with an ID, if any."""
        roster = next(
            (roster for roster in self.rosters if roster.roster_id == roster_id), None
        )
        return None if roster is None else self.user_for_roster(roster)

    # Draft

    @property
    def draft_in_progress(self) -> bool:
        """Return whether the draft has started and is not finished."""
        return self.draft is not None and self.draft.status in DRAFT_ACTIVE_STATUSES

    @property
    def last_draft_pick(self) -> SleeperDraftPick | None:
        """Return the most recent pick of the draft, if any was made."""
        return max(self.draft_picks, key=lambda pick: pick.pick_no, default=None)

    @property
    def pictured_players(self) -> frozenset[str]:
        """Return the players whose pictures the league's entities show."""
        change, pick = self.last_big_play, self.last_draft_pick
        return frozenset(
            player_id
            for player_id in (
                None if change is None else change.player_id,
                None if pick is None else pick.player_id,
            )
            if player_id is not None
        )

    @property
    def next_pick_no(self) -> int | None:
        """Return the number of the pick that is up now.

        ``None`` before the draft, once it is finished, and in auction drafts,
        which have no pick order.
        """
        if (draft := self.draft) is None or not self.draft_in_progress:
            return None
        if draft.type == DRAFT_TYPE_AUCTION:
            return None
        last = self.last_draft_pick
        pick_no = 1 if last is None else last.pick_no + 1
        return pick_no if pick_no <= draft.total_picks else None

    def pick_owner(self, pick_no: int) -> int | None:
        """Return the roster that owns a pick, taking trades into account.

        The slot's roster comes from the draft's slot map, or from the draft
        order and the rosters' owners when Sleeper omits the map.
        """
        if (draft := self.draft) is None or (slot := draft.slot_of(pick_no)) is None:
            return None
        roster_id = draft.slot_to_roster_id.get(slot)
        if roster_id is None:
            user_id = next(
                (
                    user
                    for user, user_slot in draft.draft_order.items()
                    if user_slot == slot
                ),
                None,
            )
            roster_id = next(
                (
                    roster.roster_id
                    for roster in self.rosters
                    if user_id is not None and roster.owner_id == user_id
                ),
                None,
            )
        if roster_id is None:
            return None
        round_no = draft.round_of(pick_no)
        return next(
            (
                trade.owner_id
                for trade in self.traded_picks
                if trade.season == draft.season
                and trade.round == round_no
                and trade.roster_id == roster_id
            ),
            roster_id,
        )

    def _upcoming_pick(self, pick_no: int) -> SleeperUpcomingPick:
        """Describe a pick that is still to be made."""
        if TYPE_CHECKING:
            assert self.draft is not None
        roster_id = self.pick_owner(pick_no)
        return SleeperUpcomingPick(
            pick_no=pick_no,
            round=self.draft.round_of(pick_no),
            pick_in_round=self.draft.pick_in_round(pick_no),
            roster_id=roster_id,
            user=self.user_for_roster_id(roster_id),
            is_mine=self.my_roster is not None
            and roster_id == self.my_roster.roster_id,
        )

    @property
    def on_the_clock(self) -> SleeperUpcomingPick | None:
        """Return the pick that is up now and the team that has to make it."""
        if (pick_no := self.next_pick_no) is None:
            return None
        return self._upcoming_pick(pick_no)

    @property
    def my_next_pick(self) -> SleeperUpcomingPick | None:
        """Return the account's next pick, ``None`` if it has none left."""
        if (pick_no := self.next_pick_no) is None or self.my_roster is None:
            return None
        if TYPE_CHECKING:
            assert self.draft is not None
        return next(
            (
                self._upcoming_pick(candidate)
                for candidate in range(pick_no, self.draft.total_picks + 1)
                if self.pick_owner(candidate) == self.my_roster.roster_id
            ),
            None,
        )

    @property
    def picks_until_mine(self) -> int | None:
        """Return how many picks are made before the account's next one."""
        if (mine := self.my_next_pick) is None or (
            pick_no := self.next_pick_no
        ) is None:
            return None
        return mine.pick_no - pick_no

    @property
    def pick_deadline(self) -> datetime | None:
        """Return when the current pick's timer runs out.

        Unknown while the draft is paused (by the commissioner or the
        overnight autopause), without a pick timer, and before the first
        pick of a draft without a start time.
        """
        if (draft := self.draft) is None or self.next_pick_no is None:
            return None
        if draft.status != DRAFT_STATUS_DRAFTING or draft.is_autopaused:
            return None
        if not draft.pick_timer:
            return None
        since = draft.last_picked or draft.start_time
        return None if since is None else since + draft.pick_timer

    def pick_is_mine(self, pick: SleeperDraftPick) -> bool:
        """Return whether the account's team made a pick."""
        if self.my_roster is None:
            return False
        if pick.roster_id is not None:
            return pick.roster_id == self.my_roster.roster_id
        return pick.picked_by is not None and self.my_roster.is_managed_by(
            pick.picked_by
        )

    @property
    def standings(self) -> tuple[SleeperRoster, ...]:
        """Return the rosters ordered by Sleeper's standings tiebreak.

        Win percentage (a tie counts half a win) first, then points for. In a
        chopped league the teams that are out come last, the first one that
        was chopped at the very end.
        """
        return tuple(
            sorted(
                self.rosters,
                key=lambda roster: (
                    -math.inf if roster.eliminated is None else -roster.eliminated,
                    -(roster.wins + roster.ties / 2),
                    -roster.points_for,
                ),
            )
        )

    @property
    def rank(self) -> int | None:
        """Return the account's position in the standings, starting at 1."""
        if self.my_roster is None:
            return None
        return self.standings.index(self.my_roster) + 1

    @property
    def my_matchup(self) -> SleeperMatchup | None:
        """Return the account's matchup of the week, ``None`` on a bye.

        Without opponents a ``matchup_id`` has no meaning, so it does not
        have to be set. A chopped team has no matchup any more.
        """
        if self.my_roster is None:
            return None
        head_to_head = self.league.is_head_to_head
        return next(
            (
                matchup
                for matchup in (self.matchups if head_to_head else self.field_matchups)
                if matchup.roster_id == self.my_roster.roster_id
                and not (head_to_head and matchup.matchup_id is None)
            ),
            None,
        )

    @property
    def on_bye(self) -> bool:
        """Return whether the account's team sits out a week others play.

        Before the matchups of a week are set nobody has one; that is no bye.
        """
        return (
            self.league.is_head_to_head
            and self.my_roster is not None
            and self.my_matchup is None
            and any(
                matchup.roster_id == self.my_roster.roster_id
                for matchup in self.matchups
            )
            and any(matchup.matchup_id is not None for matchup in self.matchups)
        )

    @property
    def opponent_matchup(self) -> SleeperMatchup | None:
        """Return the other side of the account's matchup."""
        if (mine := self.my_matchup) is None or not self.league.is_head_to_head:
            return None
        return next(
            (
                matchup
                for matchup in self.matchups
                if matchup.matchup_id == mine.matchup_id
                and matchup.roster_id != mine.roster_id
            ),
            None,
        )

    @property
    def field_matchups(self) -> tuple[SleeperMatchup, ...]:
        """Return the scores of all teams that play this week.

        A team chopped this week still counts for the week. The ones chopped
        before stay in Sleeper's list with 0 points and are left out.
        """
        out = {
            roster.roster_id
            for roster in self.rosters
            if roster.eliminated is not None and roster.eliminated < self.week
        }
        return tuple(
            matchup for matchup in self.matchups if matchup.roster_id not in out
        )

    @property
    def relevant_matchups(self) -> tuple[SleeperMatchup, ...]:
        """Return the matchups that decide how the account's week goes.

        These are both sides of its matchup, in a chopped league all teams
        that are still in, and in a playoff league that only adds up points
        its own team. Nothing matters without an own matchup.
        """
        if (mine := self.my_matchup) is None:
            return ()
        if self.league.is_chopped:
            return self.field_matchups
        if (opponent := self.opponent_matchup) is None:
            return (mine,)
        return (mine, opponent)

    # Chopped leagues

    @property
    def teams_left(self) -> int:
        """Return how many teams have not been chopped."""
        return sum(roster.eliminated is None for roster in self.rosters)

    @property
    def chop_status(self) -> str | None:
        """Return whether the account's team is still in, out, or has won.

        Unknown before the league is played and outside of chopped leagues.
        """
        if (
            not self.league.is_chopped
            or self.my_roster is None
            or self.league.status
            not in LEAGUE_PLAYING_STATUSES | {LEAGUE_STATUS_COMPLETE}
        ):
            return None
        if self.my_roster.eliminated is not None:
            return CHOP_STATUS_CHOPPED
        if self.teams_left == 1 and len(self.rosters) > 1:
            return CHOP_STATUS_CHAMPION
        return CHOP_STATUS_ALIVE

    @property
    def teams_to_chop(self) -> int | None:
        """Return how many teams are chopped at the end of this week.

        Unknown before the week's matchups are loaded and in playoff leagues
        of a size Sleeper has not published the numbers for.
        """
        if not self.league.is_chopped or not (field := self.field_matchups):
            return None
        if not self.league.is_playoff_league:
            return 1
        survivors = PLAYOFF_CHOP_SURVIVORS.get(self.league.num_teams, ())
        if not 1 <= self.week <= len(survivors):
            return None
        return max(len(field) - survivors[self.week - 1], 0)

    def _chop_margin(
        self, score_fn: Callable[[SleeperMatchup], float | None]
    ) -> float | None:
        """Return the account's lead over the team it has to beat to stay in.

        With one team to chop that is the lowest of the others, with two the
        second lowest, and so on. Below zero the account's team is chopped.
        """
        if (mine := self.my_matchup) is None or not (chops := self.teams_to_chop):
            return None
        my_score = score_fn(mine)
        others = [
            score_fn(matchup)
            for matchup in self.field_matchups
            if matchup.roster_id != mine.roster_id
        ]
        known = sorted(score for score in others if score is not None)
        if my_score is None or len(known) < len(others) or len(known) < chops:
            return None
        return round(my_score - known[chops - 1], 2)

    @property
    def chop_margin(self) -> float | None:
        """Return the account's lead over the chop by the live points."""
        return self._chop_margin(lambda matchup: matchup.score)

    @property
    def projected_chop_margin(self) -> float | None:
        """Return the account's lead over the chop by the projected points."""
        return self._chop_margin(
            lambda matchup: (
                None
                if (outlook := self._outlook(matchup)) is None
                else outlook.projected
            )
        )

    def starter_game(self, player_id: str) -> SleeperGame | None:
        """Return the game a starter plays in this week, if any.

        The team comes from the projection, or from the player list for
        players without one; a team without a game this week is on a bye.
        """
        if self.games is None:
            return None
        projection = (
            None if self.projections is None else self.projections.get(player_id)
        )
        player = self.player_lookup(player_id)
        team = projection.team if projection else player.team if player else None
        return self.games.get(team) if team else None

    @property
    def matchup_games(self) -> tuple[SleeperGame, ...]:
        """Return the games that starters of the relevant matchups play in."""
        games = {
            game.game_id: game
            for matchup in self.relevant_matchups
            for player_id in matchup.starters
            if player_id != EMPTY_SLOT_PLAYER_ID
            and (game := self.starter_game(player_id)) is not None
        }
        return tuple(games[game_id] for game_id in sorted(games))

    @property
    def matchup_finished(self) -> bool | None:
        """Return whether every game of the account's matchup is over.

        Unknown without a matchup, without the week's games, and when no
        starter of either side has a game this week.
        """
        if self.my_matchup is None or self.games is None:
            return None
        if not (games := self.matchup_games):
            return None
        return all(game.status == GAME_STATUS_COMPLETE for game in games)

    @property
    def matchup_result(self) -> str | None:
        """Return "win", "loss" or "tie" by the current score of the matchup."""
        if (mine := self.my_matchup) is None or (
            theirs := self.opponent_matchup
        ) is None:
            return None
        if mine.score == theirs.score:
            return "tie"
        return "win" if mine.score > theirs.score else "loss"

    def _outlook(self, matchup: SleeperMatchup | None) -> SleeperOutlook | None:
        """Project where one side of the account's matchup ends the week.

        A projected player whose game is missing from the schedule counts as
        not started. Until its games are over, a week Sleeper has no
        projections for at all is unknown instead of projected at 0 points.
        """
        if matchup is None or self.projections is None or self.games is None:
            return None
        if not self.projections and any(
            game.status != GAME_STATUS_COMPLETE for game in self.games.values()
        ):
            return None
        remaining = projection_total = 0.0
        yet_to_play = playing = 0
        for player_id in matchup.starters:
            if player_id == EMPTY_SLOT_PLAYER_ID:
                continue
            projection = self.projections.get(player_id)
            game = self.starter_game(player_id)
            if game is None and projection is None:
                continue
            share = 1.0 if game is None else game.remaining
            if game is not None and game.status == GAME_STATUS_IN_GAME:
                playing += 1
            elif share == 1.0:
                yet_to_play += 1
            if projection is not None:
                points = self.league.fantasy_points(projection.stats)
                projection_total += points
                remaining += points * share
        return SleeperOutlook(
            points=matchup.score,
            remaining=round(remaining, 2),
            projection=round(projection_total, 2),
            yet_to_play=yet_to_play,
            playing=playing,
        )

    @property
    def my_outlook(self) -> SleeperOutlook | None:
        """Return the projection of the account's side of the matchup."""
        return self._outlook(self.my_matchup)

    @property
    def opponent_outlook(self) -> SleeperOutlook | None:
        """Return the projection of the opponent's side of the matchup."""
        return self._outlook(self.opponent_matchup)

    @property
    def win_probability(self) -> float | None:
        """Return the account's chance to win its matchup, in percent.

        The final margin is taken as normally distributed around the
        projected margin. Its spread shrinks with the square root of the
        share of both line-ups' projected points still to come, so the
        chance settles at 0 or 100 % (50 % for a tie) once all games are
        over.
        """
        if (mine := self.my_outlook) is None or (
            theirs := self.opponent_outlook
        ) is None:
            return None
        margin = mine.projected - theirs.projected
        projection = mine.projection + theirs.projection
        # Starters projected below zero (a defense, say) can make this
        # negative when nobody else is left to play.
        to_come = max(mine.remaining + theirs.remaining, 0.0)
        spread = (
            MATCHUP_MARGIN_STDDEV * math.sqrt(to_come / projection)
            if projection > 0
            else 0.0
        )
        if spread == 0:
            return 50.0 if margin == 0 else 100.0 if margin > 0 else 0.0
        return round(50 * (1 + math.erf(margin / (spread * math.sqrt(2)))), 1)

    @property
    def opponent_roster(self) -> SleeperRoster | None:
        """Return the roster the account plays against this week."""
        if (opponent := self.opponent_matchup) is None:
            return None
        return next(
            (
                roster
                for roster in self.rosters
                if roster.roster_id == opponent.roster_id
            ),
            None,
        )

    @property
    def my_user(self) -> SleeperLeagueUser | None:
        """Return the league member entry of the account's roster."""
        if self.my_roster is None:
            return None
        return self.user_for_roster(self.my_roster)

    @property
    def my_team_name(self) -> str | None:
        """Return the account's team name, ``None`` without a roster."""
        if (user := self.my_user) is None:
            return None
        return user.name

    @property
    def opponent_user(self) -> SleeperLeagueUser | None:
        """Return the league member the account plays against this week."""
        if (roster := self.opponent_roster) is None:
            return None
        return self.user_for_roster(roster)

    @property
    def opponent_name(self) -> str | None:
        """Return the opponent's team name, ``None`` for an unowned roster."""
        if (user := self.opponent_user) is None:
            return None
        return user.name


@dataclass(frozen=True, slots=True)
class SleeperData:
    """All data the entities of one config entry consume."""

    user: SleeperUser
    state: SleeperSportState
    leagues: dict[str, SleeperLeagueData] = field(default_factory=dict)
