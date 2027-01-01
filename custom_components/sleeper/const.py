"""Constants for the Sleeper integration."""

from datetime import timedelta
from typing import Final

DOMAIN: Final = "sleeper"

DEFAULT_SPORT: Final = "nfl"

# Polling. Sleeper's CDN caches the matchups for 60 seconds, so a faster
# interval would hardly return newer data. The coordinator
# switches to the live interval while a game with a starter of the account's
# matchups is running or matchup points are changing, and falls back to the
# idle intervals otherwise.
LIVE_UPDATE_INTERVAL: Final = timedelta(seconds=60)
IDLE_SEASON_UPDATE_INTERVAL: Final = timedelta(minutes=15)
IDLE_OFFSEASON_UPDATE_INTERVAL: Final = timedelta(hours=1)
# How long after the last observed points change the live interval is kept.
LIVE_GRACE_PERIOD: Final = timedelta(minutes=30)
# How long after its kickoff a game Sleeper still shows as not started keeps
# the live interval.
KICKOFF_GRACE_PERIOD: Final = timedelta(minutes=30)
# Projections and games come from Sleeper's GraphQL API, which is not cached.
# Projections of players yet to play are requested again this often (Sleeper
# updates them about hourly); the games while none of the matchups' games is
# running, to follow changes of the kickoff times.
PROJECTIONS_REFRESH_INTERVAL: Final = timedelta(hours=1)
GAMES_REFRESH_INTERVAL: Final = timedelta(hours=1)
# How often the league list, league members and the user profile are reloaded.
LEAGUE_REFRESH_INTERVAL: Final = timedelta(hours=1)
# While a draft is running and nobody has picked for LIVE_GRACE_PERIOD. The CDN
# hands out its copy of a draft for 5.5 minutes, the expired one included: a
# shorter interval only ever returns the draft as of the poll before.
DRAFT_UPDATE_INTERVAL: Final = timedelta(minutes=6)
# A scheduled draft is started by the commissioner, often a little late. For
# this long after the scheduled start the draft interval is used to notice it.
DRAFT_START_GRACE_PERIOD: Final = timedelta(hours=6)

# Season types in which matchups are played and scored.
SCORING_SEASON_TYPES: Final = frozenset({"regular", "post"})

# League statuses in which matchups are played: Sleeper moves a league from
# "in_season" to "post_season" when its playoffs start.
LEAGUE_PLAYING_STATUSES: Final = frozenset({"in_season", "post_season"})

LEAGUE_STATUS_COMPLETE: Final = "complete"

# Entity option lists; the enum sensors translate these states.
LEAGUE_STATUSES: Final = (
    "pre_draft",
    "drafting",
    "in_season",
    "post_season",
    LEAGUE_STATUS_COMPLETE,
)

# State of the opponent sensor in a week the account's team does not play.
OPPONENT_BYE: Final = "bye"

# States of the chop status sensor.
CHOP_STATUS_ALIVE: Final = "alive"
CHOP_STATUS_CHOPPED: Final = "chopped"
CHOP_STATUS_CHAMPION: Final = "champion"
CHOP_STATUSES: Final = (CHOP_STATUS_ALIVE, CHOP_STATUS_CHOPPED, CHOP_STATUS_CHAMPION)

# A chopped league loses one team a week. Chopped playoff leagues only have
# four rounds: by league size, how many teams are left after each of them.
# https://support.sleeper.com/en/articles/19072912-introduction-to-playoff-leagues
PLAYOFF_CHOP_SURVIVORS: Final = {
    5: (4, 3, 2, 1),
    6: (5, 4, 2, 1),
    7: (5, 4, 2, 1),
    8: (5, 4, 2, 1),
    9: (6, 4, 2, 1),
    10: (6, 4, 2, 1),
    11: (7, 4, 2, 1),
    12: (8, 4, 2, 1),
}

UNIT_POINTS: Final = "pts"

# Standard deviation, in points, of a matchup's final margin around its
# projected margin before any game has started. Backtested on a 12-team
# half-PPR league (2026 weeks 1-6, 36 matchups): 28.8. It shrinks with the
# square root of the share of projected points still to be played.
MATCHUP_MARGIN_STDDEV: Final = 29.0
UNIT_PICKS: Final = "picks"

# Player list: Sleeper asks for at most one download per day.
PLAYERS_MAX_AGE: Final = timedelta(hours=24)
# Wait this long before retrying a failed player list download.
PLAYERS_RETRY_INTERVAL: Final = timedelta(hours=1)

# Injury statuses (and the roster status) of players not expected to play.
STARTER_OUT_INJURY_STATUSES: Final = frozenset(
    {"Out", "Doubtful", "IR", "PUP", "Sus", "NA", "DNR"}
)
PLAYER_STATUS_INACTIVE: Final = "Inactive"
# Reason shown for a starter whose team does not play this week.
STARTER_STATUS_BYE: Final = "Bye"
# Sleeper fills empty starting slots with this placeholder ID.
EMPTY_SLOT_PLAYER_ID: Final = "0"

# Bus event fired when a starter in the account's matchup gains or loses at
# least NOTABLE_POINTS_DELTA points between two polls.
EVENT_PLAYER_SCORED: Final = "sleeper_player_scored"
NOTABLE_POINTS_DELTA: Final = 3.0
# Bus events fired for every new draft pick and whenever another team (or the
# account) comes on the clock.
EVENT_DRAFT_PICK: Final = "sleeper_draft_pick"
EVENT_DRAFT_ON_THE_CLOCK: Final = "sleeper_draft_on_the_clock"
# Bus event fired once a week when the last game of the account's matchup is
# over, with the result by the score at that time.
EVENT_MATCHUP_FINISHED: Final = "sleeper_matchup_finished"
MATCHUP_RESULTS: Final = ("win", "loss", "tie")
