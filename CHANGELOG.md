# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.8.0] - 2027-01-01

### Added

- Playoff leagues, the leagues Sleeper runs during the NFL playoffs, are added like all
  others, both **Playoff Points** and **Playoff Chopped**.
- Chopped leagues have the sensors **Chop status** (`alive`, `chopped` or `champion`),
  **Lead over the chop** and **Projected lead over the chop**. The lead is how many points
  your team is ahead of the one it has to beat to stay in; below zero it would be chopped.

### Changed

- **Rank** in a chopped league puts the teams that are out last, in the order they were
  chopped. Before, a team that was out could be ahead of one still in.
- While a game with a starter of any team still in is running, a chopped league is updated
  every 60 seconds.

### Removed

- Chopped leagues no longer have the sensors about an opponent (Record, Points against,
  Opponent, Opponent points, Opponent projected points and Win probability). They never had
  a useful value there and are removed with the update.

### Fixed

- Placeholder games in the schedule of the NFL playoffs could hide the real game of a team.

## [0.7.3] - 2027-01-01

### Changed

- Disabling a league's device now stops following the league: its data is not requested any
  more and its triggers and events don't fire. Before, this only removed the entities.

## [0.7.2] - 2027-01-01

### Added

- Diagnostics can be downloaded when the setup failed; they contain the reason. They also
  list leagues that could not be loaded.

### Changed

- A running draft in which nobody has picked for half an hour is checked every 6 instead of
  5 minutes. Because of Sleeper's cache this finds out about a pick sooner.

### Fixed

- A league that cannot be loaded no longer makes the whole account unavailable or its setup
  fail. Only that league's entities are unavailable until it is back.
- Missing values in Sleeper's answers, such as a team without a record, no longer make the
  account unavailable.
- Triggers and events fire after the entities are updated. Before, an automation found the
  previous values in them.
- The player list download (over 10 MB) is not started again with every retry of a failed
  setup, and an empty answer no longer removes all player names for a day.
- The last pick of a finished draft could be missing until a restart.
- **League status** is `unknown` instead of outdated when Sleeper reports a status the
  integration does not know.

## [0.7.1] - 2026-12-31

### Fixed

- Setup no longer fails when Sleeper returns a draft with an unassigned slot
  ([#4](https://github.com/daniel-w00/ha-sleeper/issues/4)).
- A draft that cannot be read no longer makes the whole account unavailable. Only that
  league's draft sensors are affected, and a warning is logged.
- The last picks of a finished draft are requested again if loading them failed.

## [0.7.0] - 2026-12-22

### Added

- Teams you co-own are recognised as yours. Before, all team entities were `unknown` for
  co-owners. The team name and picture are the main owner's.

### Changed

- The starters attribute of **Matchup points** is no longer stored in the history database;
  it changed with almost every poll during games.

### Fixed

- A points change of exactly 3, such as a field goal, was sometimes not reported.
- **Matchup finished** waits one more poll (about a minute), so that the final score
  includes the last plays.
- When only the projections fail to load, the state of the games is still updated, and the
  other way round.
- Traded draft picks of another season are ignored when working out whose pick it is.

## [0.6.1] - 2026-12-22

### Changed

- **Opponent** is `bye` instead of `unknown` in a week your team sits out.

### Fixed

- During the fantasy playoffs, the matchup entities were `unknown` and the triggers for
  your matchup did not fire, because the league status `post_season` was not known.
- **League status** shows the playoffs (`post_season`) instead of failing to update.

## [0.6.0] - 2026-11-15

### Added

- Leagues carry over into the next season: last season's league stays until it is renewed,
  and the renewed league keeps the device, the entities and their history. Before, the
  entities were unavailable or removed after the season and created anew for the renewed
  league.
- **Starters out** counts starters whose team has a bye this week, with the reason `Bye`.

### Changed

- An empty starting slot has no `player` in the attributes of **Starters out** and
  **Matchup points** instead of the placeholder `0`.
- When Sleeper briefly answers with no leagues, the leagues keep their data instead of
  turning unavailable for an hour.

### Fixed

- The last picks of a draft were missing until a restart, with no event for them, when the
  draft ended just before the hourly league refresh.
- When Sleeper's projections cannot be loaded for a moment, the projections, the win
  probability and the 60 second interval during games keep working with the last known
  values instead of turning `unknown`.
- The `week` attribute of **Last big play** stays the week of the play after a new week
  starts.
- Diagnostics no longer contain league or user IDs in the error of the last update.

## [0.5.0] - 2026-11-02

### Added

- **Matchup finished** trigger and `sleeper_matchup_finished` event: once a week, when the
  last game of your matchup is over, with the result (win, loss or tie) and the score. The
  activity feed shows it too.
- Diagnostics: **Download diagnostics** in the account's menu, without IDs and names.

### Changed

- Sensors a league gains later, like **Waiver budget remaining** after a switch to FAAB or
  the draft sensors of a new draft, are added without a restart. **Waiver budget remaining**
  turns `unknown` when a league switches away from FAAB.
- The player picture address only serves the players an entity currently shows.
- Team pictures that are not on Sleeper's image server are ignored.
- Deleting the last account also deletes the stored player list.

### Fixed

- An unreadable answer from Sleeper (an error page instead of data, or data of an
  unexpected shape) no longer makes every entity unavailable when only the projections or
  game clocks are affected, and no longer downloads the 10 MB player list on every update.
- **Matchup points**, **Opponent points**, the projections and the win probability use the
  commissioner's corrected score when there is one.
- **Win probability** no longer fails when only starters projected below zero are left to
  play.
- After Sleeper briefly answered with no leagues, their entities are no longer added a
  second time (with an error for each in the log).
- The start of a new week no longer switches to the 60 second interval for half an hour.
- Triggers ignore incomplete events fired by hand instead of failing.

## [0.4.0] - 2026-10-27

### Added

- **Projected points**, **Opponent projected points** and **Win probability** sensors for
  each league, calculated with your league's scoring settings.

### Changed

- Live scores now update right from kickoff instead of up to 15 minutes late.

## [0.3.0] - 2026-10-04

### Changed

- **Last big play** now holds the points of the play (with the unit `pts`) instead of the
  player's name, which moved to the `player` attribute. Each big play now shows up only
  once in the activity feed.
- All leagues are fetched in parallel, and the player list downloads in the background:
  the entities appear at once and get the player names as soon as the list has arrived.

### Fixed

- Player headshots are centred in the round entity pictures. Home Assistant now serves
  them cropped to a square from `/api/sleeper/player_picture/…`.
- Entities are no longer rewritten on every poll while a failed player list download
  waits for its retry.

## [0.2.0] - 2026-09-20

### Added

- Draft support for slow drafts: **Draft start**, **On the clock**, **My next pick** and
  **Last pick** sensors, the `sleeper_draft_pick` and `sleeper_draft_on_the_clock` events
  with logbook entries, and the **On the clock** and **Draft pick made** triggers.
- A **Player scored** trigger for the automation editor, with options for whose player and
  the minimum point change, and an optional device, entity, area or label target.
- **My Home Assistant** buttons in the README for the HACS download and the config flow,
  and a disclaimer stating that this is an unofficial integration with no connection to
  Sleeper.

### Removed

- The NFL week, season and season type sensors on the account device. They were sport-wide
  and duplicated for every account; the week is now an attribute of **Matchup points** and
  the season an attribute of **League status**. Their registry entries are deleted
  automatically on update.

## [0.1.0] - 2026-09-14

### Added

- Config flow by Sleeper username, with a connection test and one entry per account.
- Automatic discovery of the account's leagues, one device per league, and removal of last
  season's leagues on the season rollover.
- League entities: league status, team, record, rank, points for and against, matchup and
  opponent points, opponent, starters out, waiver position and waiver budget.
- Team and player pictures on the team, opponent and big-play sensors.
- Big plays: the `sleeper_player_scored` event with logbook entries and a **Last big play**
  sensor.
- A shared daily player store for names, positions and injury statuses.
- Adaptive polling between 60 seconds and 60 minutes, following live scores and drafts.
- Development environment (uv venv pinned to Home Assistant 2026.9.2), tests, and CI with
  hassfest and HACS validation.

[Unreleased]: https://github.com/daniel-w00/ha-sleeper/compare/v0.8.0...HEAD
[0.8.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.7.3...v0.8.0
[0.7.3]: https://github.com/daniel-w00/ha-sleeper/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/daniel-w00/ha-sleeper/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/daniel-w00/ha-sleeper/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/daniel-w00/ha-sleeper/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/daniel-w00/ha-sleeper/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/daniel-w00/ha-sleeper/releases/tag/v0.1.0
