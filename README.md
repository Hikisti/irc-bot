# irc-bot

A simple IRC bot (KukistiBot) with a handful of chat commands: weather, stock, crypto,
electricity price, local time, F1 schedule, driving distance, IMDb and beer lookups, `!bjorck`, and live Liiga (ice
hockey), NHL, and Superpesis (pesäpallo) score tracking. It also auto-fetches and posts page titles
for links shared in channel, and hands out a hockey penalty for a very long link.

## Setup

Requires Python 3.14 (the version CI and production run).

```bash
python3.14 -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install --require-hashes --only-binary=:all: -r requirements.txt
```

`requirements.txt` and `requirements-dev.txt` are locks made by pip-compile (pip-tools): every package,
dependencies included, at one version with its hashes, so pip installs exactly what CI tested. To change
a dependency, edit `requirements.in` or `requirements-dev.in` and run the `pip-compile` command in the
lock's header, for `requirements.txt` first. pip-tools itself is pinned in a third lock,
`requirements-tools.txt` (install it into its own venv with the same flags); CI checks with it that each
lock is what pip-compile writes from its `.in` file (`tools/lock_check.py`).

Create a `.env` file in the project root with your API keys:

```
WEATHER_API_KEY=your_weatherapi_com_key
TIME_API_KEY=your_ipgeolocation_io_key
ORS_API_KEY=your_openrouteservice_org_key
OMDB_API_KEY=your_omdbapi_com_key
UNTAPPD_CLIENT_ID=your_untappd_client_id
UNTAPPD_CLIENT_SECRET=your_untappd_client_secret
```

- `WEATHER_API_KEY` — from [weatherapi.com](https://www.weatherapi.com/), needed for `!weather`;
  if unset, `!weather` replies with an error but the rest of the bot still starts and works fine.
- `TIME_API_KEY` — from [ipgeolocation.io](https://ipgeolocation.io/), optional; only needed
  for `!time <city>` lookups (timezone abbreviation lookups like `!time cdt` work without it).
- `ORS_API_KEY` — from [openrouteservice.org](https://openrouteservice.org/dev/#/signup) (free,
  no credit card required as of writing), needed for `!distance`; if unset, `!distance` replies
  with an error but the rest of the bot still starts and works fine.
- `OMDB_API_KEY` — from [omdbapi.com](https://www.omdbapi.com/apikey.aspx) (free tier: 1,000
  requests/day, no credit card required), needed for `!imdb`; if unset, `!imdb` replies with an
  error but the rest of the bot still starts and works fine. OMDb's free tier is licensed
  CC BY-NC 4.0 (non-commercial use only).
- `UNTAPPD_CLIENT_ID` and `UNTAPPD_CLIENT_SECRET` — an Untappd API app's key, needed for `!beer`,
  `!brewery`, `!trending` and `!checkins`; if unset, they reply with an error but the rest of the bot still starts and works fine. The
  key is personal under Untappd's API terms: never share it.

None of these keys are required for the bot to start — each missing key only disables the one
command that needs it.

Stock, crypto, and electricity price commands use free public APIs and don't need a key.

## Running

The bot's modules use imports relative to `src/`, so run it from inside that directory:

```bash
cd src
python irc_bot.py            # joins the default production channels
python irc_bot.py --debug    # joins only #bottest123, for local testing
```

By default it connects to `irc.quakenet.org`. Server, port and nickname are set in
`src/irc_bot.py`; the channels it joins are in `channels.toml` (see [Channels](#channels)).

## Commands

| Command | Aliases | Args | Example |
|---|---|---|---|
| Weather | `!weather`, `!w` | city, or `city,country`; `set <city>` saves yours for a bare `!weather` in that channel, `unset` forgets it | `!weather austin`, `!w set tampere`, `!w` |
| Stock | `!stock` | ticker symbol | `!stock TSLA` |
| Crypto | `!crypto` | coin name | `!crypto bitcoin` |
| Electricity price | `!sähkö`, `!sahko` | none | `!sähkö` |
| Time | `!time` | city, or timezone abbreviation | `!time austin`, `!time cdt` |
| F1 schedule | `!f1` | none | `!f1` |
| Darts World Championship | `!darts` | none, `results`, or `next` | `!darts`, `!darts results` |
| Liiga live tracker | `!liiga` | `start`, `stop`, `next`, `next <team> [count]`, `now`, or `results` | `!liiga now` |
| Distance | `!distance` | `city1,city2` (or two single-word cities) | `!distance Kokkola,Vimpeli` |
| IMDb | `!imdb` | movie/show title, optionally with `series`/`movie` first and/or a year last; or an IMDb ID/link | `!imdb terminator 2`, `!imdb series flipper 1995` |
| Beer | `!beer` | beer name, best as brewery and beer | `!beer founders kbs` |
| Brewery | `!brewery` | brewery name | `!brewery sori brewing` |
| Trending beers | `!trending` | none | `!trending` |
| Untappd check-ins | `!checkins` | none, `add <untappd-name>`, or `remove` | `!checkins add olutmies` |
| NHL live tracker | `!nhl` | `start`, `stop`, `next`, `next <team> [count]`, `now`, or `results` | `!nhl now` |
| Superpesis live tracker | `!superpesis` | `start`, `stop`, or `next` | `!superpesis start` |
| Ykköspesis live tracker | `!ykkospesis` | `start`, `stop`, or `next` | `!ykkospesis start` |
| Björck | `!bjorck` | none | `!bjorck` |
| io-tech Christmas calendar | `!joulukalenteri`, `!luukku` | none | `!luukku` |
| Link penalty statistics | `!jäähyt`, `!jaahyt` | none, or a nick | `!jäähyt`, `!jäähyt matti` |
| Help | `!help` | none | `!help` |

`!help` lists the commands usable in the channel it's asked in, on one line (channel-restricted ones
like `!nhl` only show up in their own channel). Any command used without its required argument
replies with a `Usage:` line (most include an example), and the no-argument commands (`!f1`,
`!sähkö`, `!bjorck`) answer extra text with `Usage: !f1 (takes no arguments)` rather than staying
silent.

`!liiga start`/`!superpesis start`/`!ykkospesis start` all refuse to begin tracking more than 15
minutes before the earliest scheduled game/match that day, e.g. `Too early to track — Liiga play
starts at 17:00. You can run !liiga start again from 16:45 onward.` — avoids burning API calls and
poll cycles hours before anything's actually happening. They also recognize when today's slate
exists but every game/match on it is already finished (e.g. run late in the evening), replying with
a single `All of today's Liiga games have already finished.` instead of announcing "Tracking N
games" and then immediately "all finished, stopped" a moment later.

`!darts` reads the PDC's own feed of the current World Championship: today's results and the
matches still to play (times in Finnish time), the latest results, or the next match day. That feed
has no live scores: a match shows up as a result only once it is over, so a match being played is
listed as still to play. Its start times move during a session, so they are a guide.

`!liiga` and `!nhl` tracking also starts by itself: if nobody has started it in a channel that has
the tracker by the scheduled start of the day's first game, the bot starts it there, through the
same `start` and its guards, and the channel sees the usual "Tracking N games" line. It does so once
a day: not again after the tracker has ended, and not after someone has used `stop` that day. A
start that finds nothing to track says so in the bot's log only. After a restart during the games,
the tracker comes back on its own, except in a channel where someone used `stop` that day: the bot
keeps that across a restart.

For `!liiga start` and `!nhl start`, the "Tracking N games" reply also shows the current score of
any game already underway, e.g. `Tracking 3 NHL game(s) today: 00:00 CAR 0-1 FLA (final) | 02:00
TOR 1-1 MTL | 05:00 EDM-VAN` (`(final)` once it has ended, plain names for games not started yet).
Goals scored before a start are never announced - they're the baseline - so this is how a mid-game
start shows what already happened. `!liiga next`/`!nhl next` keep the plain list, and
`!superpesis`/`!ykkospesis` don't show scores yet (pesäpallo's per-jakso scoring needs its own
format, and its not-yet-started data shape hasn't been seen live).

`!liiga start` polls today's Finnish Liiga (ice hockey) games every 30s in the channel it was
started in, and announces goals and final scores as they happen. It stops automatically once
all of today's games have ended, or on `!liiga stop`. The feed has no marker for a postponed game (it
stays "not started" for good), so a game that has not started by its scheduled end counts as not
played, and the tracker also follows only one game day: it stops when the Helsinki date changes. `!liiga next` looks up the next upcoming
gameday (today if there's still something scheduled and not already finished, otherwise the next
date with games) and lists its matchups grouped by start time, e.g. `Next Liiga gameday
(tomorrow): 18:30 TPS-Jokerit, Pelicans-KooKoo`. A `FINAL:` line gets an `(OT)` or `(SO)` suffix
when the game was decided in overtime or a shootout, plus the attendance figure when the API
reports one, e.g. `FINAL: Sport 5-4 Jokerit (SO) | Yleisöä: 3532`. The feed's score on a shootout's winning shot is
the tie from before the shootout, so that line gives the result after the shot (`Ässät 2-3 HPK 00:00 SO`), like the
`FINAL:` line. Each goal is remembered by every
identity it has - its event id; its period, game time and scorer; and its scorer with the running score after it -
and announced once: the feed was seen to
leave a goal out of one poll and bring it back in the next, which a plain count of goals would have announced a
second time, to change a shootout goal's event id between two polls, which an event id alone would have
announced twice, and to list a goal again after a few minutes under a new event id and a game time 70 seconds
later (a goal missing from the feed, or a goal whose event id changed, is noted in the journal, not in
the channel). A goal that was announced and then stays out of the feed for eight polls in a row (about four
minutes; a flicker of a poll or two is shorter, and the feed has re-created a valid goal under a new id after
two and a half minutes) was taken away, and is retracted with a `NO GOAL:` line giving
the score as the feed now shows it, e.g. `NO GOAL: K-Espoo 0-2 HIFK 04:05 3rd | Jani Lajunen (K-Espoo) was
disallowed` (no reason is given: the Liiga feed has none). A goal that was already in the feed when tracking
started is never retracted, and one that returns after being retracted is announced again. The feed's goal list also holds entries that are not goals - a goal taken off by video review (no scorer) and a
missed penalty shot (tagged `RL0`, with its shooter as the scorer and the score unchanged) - and the tracker skips both;
a scored penalty shot (`RL`) is a goal. Uses the unofficial liiga.fi
JSON API, so no key is needed but the endpoint isn't guaranteed to stay stable.
**Channel-restricted:** works only in the channels [Channels](#channels) lists for it.

`!liiga next <team> [count]` lists that team's next games from the whole regular-season schedule (one request, kept
for five minutes): `Next JYP games: Thu 22.10. 18:30 JYP-HPK | Sat 24.10. 17:00 Ässät-JYP | ...`, home team first,
Helsinki time. The team is matched without case or diacritics and by any unique start or part of its name
(`karpat`, `kespoo`, `pel`); an ambiguous name answers `Which team? KalPa, Kärpät, KooKoo`, an unknown one lists
the teams. The count defaults to 3 and the maximum is 10 (a larger number is cut to 10 and the reply says so),
which is what fits one IRC line; fewer games left than asked shows what remains. Playoffs and the preseason are
not included, and a game that is on or was postponed is skipped. `!liiga next` alone works as before.

`!liiga now` and `!liiga results` work like `!nhl now` and `!nhl results` (below): one-shot looks that start no
tracking and work while a tracker is running. `!liiga now` is today's board: `Live:` games with score, period and
minutes played in it (`HIFK 2-1 Ilves 2nd 12'`; the feed's clock moves in coarse steps, so no seconds), `1st int.`
and `2nd int.` while the clock stands at a period's end, `3rd end` (or `OT end`) between the end of play and the
moment the feed calls the game ended, which can take several minutes, and `SO` during a shootout; then `Final:`
(with `(OT)`/`(SO)`, the same rule as the `FINAL:` line) and `Upcoming:` (Helsinki start times; a game still not
started after its scheduled end says `(not played)`). With no games today it points at the next gameday.
`!liiga results` lists the finished games of today, or else of the previous gameday (`Liiga results 13.11.: HPK
3-2 Jukurit, TPS 4-3 Jokerit`), with `(N game(s) still on: !liiga now)` when games are being played. Both read the
same games list the tracker polls (Helsinki dates, briefly cached), and since the feed sometimes answers with an
older copy of a game, a copy seen in the last minute that is further along is shown instead.

`!stock <ticker>` answers from Yahoo Finance with the company name, price, today's change (green or red),
volume and the 52-week range, e.g. `Apple Inc. (AAPL): 345.18 USD, today +4.04 (+1.18%). Volume 17.11M. 52W: 243.42 - 348.15.`
The change is Yahoo's own figure (for anything with a market session the same as the price against the previous
close); for a crypto pair, which trades round the clock, it is the rolling 24 hours and says `24h` instead of
`today` (`Bitcoin USD (BTC-USD): 77258.37 USD, 24h -2689.23 (-3.36%). Volume 58.328B.`). The price and the change
get more decimals as the price gets smaller (four under 1, six under a cent) and a currency pair always gets four (`!stock eurusd=x`: `1.1166 USD, today -0.0015`), and the volume a K, M or B suffix
by size. The range comes in the same response, so it costs no extra request, and is left out when Yahoo has no
usable low and high for the symbol. It works for stocks, ETFs, indexes and crypto pairs (`!stock btc-usd`).

`!crypto <coin>` takes a CoinGecko coin id (`bitcoin`, `shiba-inu`) and answers with the price in USD, the
24-hour change and volume, and the 52-week range, e.g. `Bitcoin USD: 61540.00 USD, today +954.45 (+1.55%).
Volume 37.52B. 52W: 58566.09 - 96898.76.` CoinGecko has no 52-week field, so the range is the lowest and highest
of a year of daily prices, from a second request: it can differ a little from a range of intraday highs and lows
(`!stock btc-usd`). That request has a 10-second budget, and when it fails or has no usable prices the range is
left out and the rest of the reply is unchanged. A coin from 1 USD up gets two decimals; a cheaper one gets enough
for four significant digits, and its change and range get the same (`Shiba-inu USD: 0.000003670 USD, today
+0.000000080 (+2.19%). Volume 0.05B. 52W: 0.000003581 - 0.000009250.`).

`!distance` looks up driving distance and drive time between two cities anywhere in the world,
via OpenRouteService. City names need a comma between them (`!distance New York, Los Angeles`)
unless both are a single word, in which case a space works too (`!distance Kokkola Vimpeli`) —
this avoids silently misreading a multi-word city name as the wrong split. The routing provider
sometimes stalls or answers 502, so a request that times out, loses its connection or gets a
502/503/504 is tried once more, within a 30-second budget for the whole lookup.
When the geocoder has two places with the same name in the same country and nothing but their area
tells them apart, the one that is its own municipality is used (the town of Vimpeli, not a village of
that name), and the reply names its area, e.g. `Vimpeli (Southern Ostrobothnia), Finland`; if that is
the wrong one, put the area in the query (`!distance Kokkola, Vimpeli Kainuu`).

`!imdb` looks up a movie or show by title via the OMDb API (a third-party service re-publishing
IMDb's data - IMDb's own official API is an enterprise-only AWS Data Exchange product, not viable
for a free personal bot) and replies with its year and type, IMDb rating, a short plot summary,
and its IMDb URL, e.g. `Terminator 2: Judgment Day (1991, movie) - IMDb: 8.6/10 - A cyborg from
the future... - https://www.imdb.com/title/tt0103064/`. A title OMDb has no rating for shows "no
rating in OMDb" instead of a score, the plot is left out when OMDb has none, and a record that is empty
apart from the title adds "OMDb has only a basic record for this title" (the gap is OMDb's, not IMDb's). A bare title returns OMDb's single best match (which tends to prefer
movies), so an ambiguous title can be narrowed down: a leading `series`/`tv`/`movie` picks the type
(`!imdb series flipper`), a trailing year picks the release or start year (`!imdb flipper 1995`),
and the two combine (`!imdb series flipper 1995`). To be exact, paste an IMDb ID or an imdb.com
link (`!imdb tt0111964`). If a year or type hint finds nothing, the whole text is retried as a
plain title, so titles like "Blade Runner 2049" still work. A title that is
not found adds up to three candidates from a search for the title without its extras (a type word, a
year before or after it, a sequel number after it), e.g. `!imdb sisu 2` (OMDb knows the sequel as "Sisu:
Road to Revenge") answers `Error: Movie not found! Did you mean: Sisu (2022), ...?`; it never picks one
for you, and an IMDb ID gets none. The one known miss: a title that itself
starts with `movie`/`series`/`tv` and whose remainder is also a title (e.g. "Movie 43") - use the
IMDb ID for those. Titles are matched against the name OMDb lists, which for some films is the English
one: the 1955 *Tuntematon sotilas* is found as `!imdb the unknown soldier 1955` (or by its ID,
`!imdb tt0048752`), not by its Finnish name, so a film that is "not found" under its local title may
only turn up under its English title or by its IMDb ID or link.

`!beer` searches Untappd for a beer and replies with the top hit's style, ABV, brewery, rating and
check-in count and its Untappd link, e.g. `Beer: KBS (Stout - Imperial / Double Coffee, 12%, Founders Brewing
Co.) - 4.37/5 from 382k check-ins - https://untappd.com/b/founders-brewing-co-kbs/9681 (via Untappd)`.
The search ranks by check-ins, so naming the brewery and the beer finds the right one. Data provided
by Untappd; the bot is not affiliated with it. A lookup takes two of the key's 100 calls an hour,
so a beer asked again within 10 minutes is answered from memory. The three commands share one budget
of 90 calls an hour, so no one can spend the key past its limit; when it is used up, or Untappd says
the key has no calls left, the reply says so and the bot makes no call for 10 minutes.

`!brewery` does the same for a brewery: its type, city and country, rating, check-in count and
Untappd link, e.g. `Brewery: Sori Brewing (Micro Brewery, Tallinn, Estonia) - 3.76/5 from 453k check-ins -
https://untappd.com/brewery/58973 (via Untappd)`. It also takes two calls and is kept for 10 minutes.

`!checkins` (channel-only) announces the channel's own Untappd check-ins as they are made, for the people
who sign up for it, e.g. `Check-in: matti (olutmies) - KBS (Stout - Imperial / Double, 12%, Founders Brewing
Co.) - rated 4.25/5 - https://untappd.com/user/olutmies/checkin/1234567890 (via Untappd)`. `!checkins add
<untappd-name>` replies with a one-time code to put in About You in that Untappd profile's settings; the
same command again within 30 minutes reads the profile, and if the code is there, the signup is stored (it
can come out of About You after that). So nobody can sign up someone else's profile, and a private profile can't be followed. The
signup is tied to the Untappd account, not only its name, so if the name ever passed to someone else, their
check-ins would not be posted.
`!checkins remove` takes the caller off, and `!checkins` alone lists who is followed. Nicks aren't owned on
IRC, so the bot's owner removes someone else's signup from a shell on the server instead:
`python3 src/checkins.py list` and `python3 src/checkins.py remove <channel> <nick>`. A channel taken out of
`!checkins` in `channels.toml` loses its signups at the next start, so adding it back later doesn't bring
anyone's announcements back without a new signup. Every 10 minutes the
bot reads each followed profile's newest check-ins, one call each and at most 5 people, from the same
budget as the lookups; a round is skipped when fewer than 30 calls would be left for them. A new signup,
or a restart, starts from the newest check-in, so nothing older is posted, and check-ins made while the
bot was down are not. The venue and the check-in comment are never posted. Only the signups are stored
(channel, nick, Untappd name and account id), in the bot's SQLite file; nothing else from Untappd is.

`!trending` lists the three beers with the most recent check-ins on Untappd, from both of its trending
lists (big breweries and craft) merged, each with its rating, its recent check-ins and its Untappd link,
e.g. `Trending: Guinness Draught (Guinness) 3.77/5, 1038 check-ins https://untappd.com/b/beer/4473, ...
(via Untappd)`. Untappd doesn't say over what period it counts the check-ins. The trending list carries
no rating, so it takes one call for the list and one per beer shown, and the line is kept for 10 minutes.
The ratings are left out when fewer than 30 of the hour's calls would be left for `!beer` and
`!brewery`, and from the first lookup that fails onwards. In all three Untappd replies the beer's or
brewery's name is in bold.

`!nhl start` polls today's NHL games every 30s in the channel it was started in (same lifecycle,
early-start guard, and already-finished guard as `!liiga start`), announcing goals and final scores
as they happen, e.g. `GOAL: Carolina Hurricanes 1-0 Florida Panthers 04:31 1st | Carolina
Hurricanes — Bradly Nadeau (assists: Mike Reilly)` and `FINAL: Carolina Hurricanes 3-2 Florida
Panthers (SO) | Yleisöä: 19250`. A goal scored in a special situation is tagged after the scorer -
`(PP)` power play, `(SH)` shorthanded, `(EN)` into an empty net, combined like `(SH/EN)` - and
shootout goals get none. The tag is decoded from the goal's on-ice situation code, so it costs no
extra request, and was checked against NHL's own labels on 250 real goals with no mismatches; a
team scoring with its own goalie pulled at even strength gets no tag, matching NHL, and penalty
shots aren't distinguishable in this feed. A shootout goal does not change the game score, so its line keeps the tied
score and gives the shootout tally instead of a clock, e.g. `GOAL: Columbus Blue Jackets 2-2 Pittsburgh Penguins SO 1-0 | ...`;
the `FINAL: ... 3-2 (SO)` then adds the winner's goal. An NHL game never ends level, so a level score at FINAL (the feed can lag a few seconds behind the state, and the score endpoint with it) is read from the plays instead - the overtime goal's score, or the shootout tally - and if they cannot decide it either the line waits up to six polls. The FINAL itself always waits for the second poll in which a game is final (about 30 s): the feed turns a game FINAL before it has entered the last second's goal (an empty-net goal once went missing from both the goal lines and the result), so the first final poll only announces goals and the next one reads the latest data. The attendance isn't in NHL's JSON API at all, so it's
read from NHL's HTML game-summary report with one extra request when a game ends, and simply left
off if that report isn't available yet or NHL changes the page. The report's figure often appears only
1.5-3 minutes after the final horn (about two games in three), so a missing figure is looked up again every
poll for fifteen minutes, and when the last game is over one `NHL results D.M.: DET 2-3 WPG (18347), ...` list
with every figure follows - but only if some figure arrived after its `FINAL:` line - before the "all
finished" message, which waits up to those fifteen minutes. Each goal is remembered by its team
and running score (with its event id as a second check), not by a count per team, because the feed
was seen listing one goal twice under different ids and dropping a goal for a poll and bringing it
back: neither is announced a second time, nor is a goal the feed re-lists under a new id with the same
scorer and period (a different scorer is a correction and is announced), and the next goal after a
disallowed one (same running score) still is. A different goal that shows up at the score of an announced one while the announced one is still in
the feed (listed under another score) is held for a poll, not announced at once: it is either the same goal listed
twice or a goal the feed inserted earlier, and one overtime goal once went out as three lines that way. A goal that was announced and then stays out of the feed for four polls in a row (about two
minutes; a feed flicker is shorter) is retracted with a `NO GOAL:` line giving the score as the remaining
goals show it, e.g. `NO GOAL: Pittsburgh Penguins 5-3 Montréal Canadiens 05:25 3rd | Egor Chinakhov (Pittsburgh
Penguins) was disallowed (offside challenge)` (clock and period right after the score, as in the
`GOAL:` line). The reason comes from the
stoppage the feed records near the goal: a coach's challenge (offside, goaltender interference, or just
"challenge"; the code can sit in either of the stoppage's two reason fields) or a video review (`... was disallowed (video review)`); the nearest one wins, and a challenge that
failed, which is followed by a bench penalty, is not taken as a reason. A challenge entry can reach the feed after
the goal has left it, so a goal with no such stoppage yet waits up to three more polls (about 90 s) for one, and is
then retracted with whatever the feed shows, without a reason if there is still none.
If a new goal takes the running score of a goal that has only just left the feed (seen when the feed corrects a wrong
first scorer: the first entry disappears and a new one appears seconds later), nothing is retracted: the new goal is
announced and the first line stays, since the goal was not disallowed. Goals that were already in the feed when
tracking started are never retracted. A feed with no plays at
all, or with no goals while two or more announced ones are missing at once, looks like a broken response
and is not counted as a miss. The scorer or assists
in a line can still be early guesses. `!nhl next` looks up the next
upcoming NHL gameday and lists its matchups grouped
by start time using team abbreviations (`CAR-FLA`), e.g. `Next NHL gameday (Wed 30/09): 00:00
CAR-FLA | 02:00 TOR-MTL`. Uses `api-web.nhle.com`, the NHL's own public web API (the same one that
powers the NHL's official site) - undocumented and unofficial, so it isn't guaranteed to stay
stable, same caveat as liiga.fi/pesistulokset.fi. Note the times shown are always Helsinki-local,
but the API's own notion of "today" is anchored to US Eastern time - most NHL games actually fall
into the small hours of the following Helsinki calendar day, which is why the gameday label above
is computed from the games' own Helsinki-converted times rather than the API's own (Eastern) date,
and can end up showing a date further out than "tomorrow" even for the very next NHL gameday.
Because Eastern midnight falls in the middle of the late games, a tracker keeps following the
schedule day it started on (not "today" at each poll) until those games finish, and `!nhl start`
run right after Eastern midnight also picks up a game still in progress from the previous day.
`!nhl now` and `!nhl results` are one-shot looks that don't start any tracking (and work while a
tracker is running). `!nhl now` is today's board: `Live:` games with score, period and time left
(`TOR 2-1 NYI 2nd 12:34 left`, `1st int.`, `OT`, `SO`; `1st end` for the moment a period's clock is at
00:00 and stopped, and `over` for the short state between the end of play and the final), then `Final:`
and `Upcoming:` (Helsinki start times; only games that have not started, or will not be played). A game in
a state the code has never seen is listed under `Live:` with that state in brackets, never as upcoming.
Empty groups are left out, and with no games at all it points at the next gameday.
`!nhl results` lists only the finished games of the latest slate that has any (`NHL results 1.10.: PHI
0-7 PIT, TOR 2-1 NYI (OT)`, dated as Helsinki sees it) and adds `(N game(s) still on: !nhl now)` when
games of that slate are still being played. Both read `api-web.nhle.com`'s `/score/{date}` (Eastern
dates, briefly cached) and split long output into several lines.

`!nhl next <team> [count]` is the same for a club (`!nhl next tor 5`, `leafs`, `toronto`, `habs`), from the club's
whole season: regular-season and playoff games still to come (preseason and postponed games are left out), as
`Next TOR games: Tue 20.10. 02:30 TOR-SJS | ...`. The clubs and their names come from the standings, so a new team
needs no change; `new york` and `ny` answer with both New York clubs.

**Channel-restricted:** works only in the channels [Channels](#channels) lists for it.

`!superpesis start` polls today's Miesten Superpesis (pesäpallo, men's top division) matches
every 30s and announces runs and final results as they happen, the same way `!liiga start` does
for hockey — stops automatically once all of today's matches have finished, or on
`!superpesis stop`. `!superpesis next` looks up the next upcoming matchday (today if there's
still something scheduled and not already finished, otherwise the next date with matches,
searched day by day up to 21 days ahead) and lists it the same way `!liiga next` does. **Channel-restricted:** works only in the channels [Channels](#channels) lists for it. Uses pesistulokset.fi's
unofficial JSON API. Each run announcement names the lyöjä (batter) and etenijä (scorer), in
that order matching pesistulokset.fi's own column order, when they're different people, plus the
jakso and vuoropari (batting turn, e.g. "3. lopettava") it happened in, e.g.
`RUN: Joensuun Maila — Joosua Rättö → Konsta Piironen | Joensuun Maila 3-2 Sotkamon Jymy (2.
jakso, 3. lopettava)`; period transitions (jakso 1/2, supervuoro, kotiutuslyöntikilpailu) get
their own `JAKSO:` announcement. The score shown in `RUN:`/`JAKSO:` lines is scoped to the
current jakso only (pesäpallo scores each period independently, not as a running match total).
`FINAL:` reports the whole match in the real pesäpallo convention — jaksovoitot (periods won) as
the headline, per-period run breakdown in parens, e.g. `FINAL: Joensuun Maila - Sotkamon Jymy
1 - 0 (4 - 2, 2 - 2)`. A match stops being touched entirely once it's finished, so a
provider-side correction to the event feed after the fact can't produce more messages for it.
Individual run announcements are best-effort (pesäpallo's scoring vocabulary — regular hits, wild
throws, home runs, tie-break rounds — wasn't necessarily fully catalogued, so an unseen pattern
could still be missed as a chat line, and the provider has been observed retracting and
reissuing a play mid-game with different details) — the running score in `RUN:`/`JAKSO:` lines
never shows more than the provider's own authoritative period total confirms, so a missed chat
line means that score temporarily trails by the same one run rather than ever overstating it.
`FINAL:` is always fully accurate regardless, since it's read straight from the API's own
authoritative live-result summary rather than computed locally.

`!ykkospesis` tracks Miesten Ykköspesis (pesäpallo's second division) exactly the same way —
same commands, same message formats, same channel restriction — since both share one
implementation (`src/pesis_command.py`'s `PesisCommand`, with `SuperpesisCommand`/
`YkkospesisCommand` as thin per-league subclasses); a fix to one fixes both. Both trackers can
run at once, including in the same channel, without interfering with each other.

`!joulukalenteri` (channel-only) shows today's door of io-tech's Christmas calendar
(https://www.io-tech.fi/joulukalenteri/): a new door and prize draw opens every day from 1 to 24 December,
and its draw is open for 24 hours. The opening time is read from the page's own `Luukku N aukeaa 2.12. klo 10`
line when it is for today's door and date, and is 10:00 Finnish time otherwise. Before the opening the
command says when today's door opens, and gives yesterday's door with its link, since that draw is open until
then; on other days it says there is none. The reply is the page's own text and its "Osallistu arvontaan"
link, e.g. `io-techin joulukalenteri, luukku 1: Samsung 27″ Odyssey OLED G6 G60SD QHD 360Hz Pelinäyttö |
Osallistu arvontaan (aikaa 24 h): https://gleam.io/...`. The bot also announces each new door by itself
in every channel that has the command, once the door is on the page and its opening time has come: where
it has op, only in the topic, and elsewhere only as that message, never both. It reads
the page every 15 minutes from 06:00 to 20:00, and every minute for two hours from the opening (the page
is edited by hand, so the door can go up late). Where the bot has op, it puts the door at the front of
the topic (`Luukku 1: <prize> <link> Video: <video link> | <the rest of the topic>`), replacing the previous day's door and
keeping the rest. If it gets op only later that day, it adds the door then, unless the topic has it already;
an edit that takes the door out afterwards is left alone (rejoining after a restart counts as getting op).

A restart posts nothing again: the bot keeps what it has posted that day (doors, videos, per channel) in
`src/.joulukalenteri_state.json`, which survives deploys and is ignored on any other day, and it waits for
each channel's join to finish before deciding anything there. Without that file (deleted, or unreadable), a
channel whose topic already starts with today's door is still not posted to again, video included.

Each door also gets a video on io-tech's YouTube channel (`io-tech joulukalenteri - LUUKKU N`), found in
the channel's public RSS feed. When it is out, the command and the door post end with
`| Video: https://youtu.be/...`; the command does the same for yesterday's door before the opening. A door
found on the page waits up to 15 minutes for its video, so the two go out in one topic change or one line
(the draw is open for 24 hours). If the video is still not out after that, the door goes out without it,
and the bot keeps reading the feed on the same schedule as the page, until 20:00. When the video comes, it
is added to the topic where the bot has op and the topic still starts with today's door, and is otherwise
posted by itself as `io-techin joulukalenteri, luukku N video: <link>`. A door still missing from the page 30 minutes after its opening does not hold up its video: the video is posted
first, saying the door is not on the page yet, and the door follows without it when it goes up; the
command's "not on the page yet" reply also gives the video. A door too long for the topic with its video
goes in without it. A feed that cannot be read just leaves the video out.

The bot also watches every message for `http(s)://` links and replies with the page title,
unless the domain is blacklisted (see `BLACKLISTED_DOMAINS` in `src/url_fetcher.py`). The fetch only goes
to public addresses: a link to the machine the bot runs on or to a private network (`localhost`, `10.x`,
`192.168.x`, link-local addresses, a name that resolves to one of those, or a redirect that ends at one)
is ignored without a reply, and a page is read for at most 10 seconds and 2 MB. Titles are fetched in the
background, so a slow page never holds up commands or the connection: at most three links per message are
looked up, a link that takes more than 20 seconds in all gets no reply, and while the bot is busy with
earlier links new ones may be skipped. Wikimedia sites get a
descriptive User-Agent (their robot policy asks for one); every other site gets a browser one.

A very long link draws a penalty, posted before its title: `<nick>: 2+2 Syy: vitun ruma URL` for a link of
250 characters or more, `<nick>: 5+20 Syy: vitun ruma URL` for 400 or more, or for a link so long that the
sender's client split it over two lines (the line ends in a link near the IRC line limit, and the same
nick's next message, within 5 seconds, starts with the rest of it). A message counts once, by its worst link.
After a penalty, the same nick gets no other in that channel for 10 minutes, except a more severe one (a 5+20
for the second half of a split link whose first half drew a 2+2), which starts the 10 minutes again. The
cooldown is not kept over a restart.

Each penalty posted is stored in a SQLite file next to the code (`src/.kukistibot.sqlite3`, gitignored, so a
deploy leaves it alone). `!jäähyt` gives the channel's top five by penalty minutes, all-time, counting a 2+2 as
4 minutes and a 5+20 as 25: `Jäähyt: matti 29 min (1×2+2, 1×5+20) | liisa 8 min (2×2+2)`. `!jäähyt <nick>`
gives one nick's, with the date of the latest. Nicks are counted regardless of case; a changed nick starts
from zero.

A link that someone else posted in the same channel within the last 24 hours gets a repost notice naming who
posted it first and how long ago: `Wanha! maija linkitti tämän 3 h sitten.` It doesn't count as a repost if
the same nick posts their own link again, or if the first post was less than 10 minutes ago. Two links count as
the same if they differ only in http/https, the case of the host, a `www.` or `m.` prefix, a trailing slash,
the `#` part, tracking parameters (`utm_*`, `fbclid`, `si` and the like) or the order of the other parameters;
`youtu.be/<id>`, `youtube.com/watch?v=<id>` and `youtube.com/shorts/<id>` are the same video. A message gets
at most one notice, and only its first three links are looked at, as for titles. A channel gets at most one
notice a minute (links posted meanwhile are still remembered), and a notice still waiting to be sent after a
minute is dropped, as a title is. The first post of each link
is kept in the same SQLite file for 24 hours and then deleted.

## Channels

The bot joins the channels below, and which commands work in each is set in `channels.toml` at the
repository root. Every channel gets the default set: every command in the [commands table](#commands)
except the live trackers, `!joulukalenteri` and `!checkins`, plus link titles, link penalties and repost notices. Those are channel-only: one works only in a
channel that adds it, and typing it elsewhere is silently ignored. `!help` lists what works in the
channel it is asked in.

| Channel | Added to the default set |
|---|---|
| `#smliiga` | `!liiga` |
| `#valioliiga` | none |
| `#nakkimuusi` | `!joulukalenteri`, `!checkins` |
| `#pesis.fi` | `!superpesis`, `!ykkospesis` |
| `#nhl.fi` | `!nhl` |

A channel can also remove commands from the default set, have its own set instead, or turn link
titles, link penalties or repost notices off (`channels.toml` shows how). No channel does now.

A mistake in `channels.toml` (an unknown command, a typo in a key) stops the bot at startup with a
message naming it; the tests load the file, so CI catches it before a deploy.

`tests/test_readme.py` checks this section and the commands table against the code, so a channel
or command change that leaves them behind fails the tests.

## Tests

```bash
pip install --require-hashes --only-binary=:all: -r requirements-dev.txt
pytest
```

All tests mock outgoing network calls, so no API keys are required to run the suite. A local `.env`
is deliberately ignored while the tests run (see `tests/conftest.py`), so the suite behaves the
same on a developer machine as in CI.

## Probing the live feeds

`tools/` holds small **read-only** scripts for watching the NHL and Liiga feeds while real games are
on: `goal_probe.py` (NHL goals: changes, disappearances, a goal listed twice, header vs plays),
`state_watch.py` (NHL game states, including the short `OVER` state) and `liiga_sampler.py` (the Liiga
feed going backwards, cache headers, when `ended` and the attendance appear). They are not part of the
bot and never talk to IRC; they exist so a tracker change can be compared with what the feed really did
on a live night. Run them from the repository root, for example

```bash
.venv/bin/python tools/goal_probe.py 2026-10-04 14      # NHL slate by US-Eastern date, run up to 14 h
```

Logs go to `tools/logs/` (git-ignored). See [tools/README.md](tools/README.md) for each script.

## Project structure

```
src/           - bot and command implementations
tests/         - pytest test suite (mirrors src/, one test file per module; test_tools.py covers tools/)
tools/         - read-only probes of the live NHL/Liiga feeds and journal tools (not part of the bot)
channels.toml  - the channels the bot joins and the commands that work in each
.github/       - CI/CD (test, then deploy) and the twice-daily feed contract check
```

## Deployment

`.github/workflows/ci-cd.yml` runs the test suite on every push and pull
request. A push to `main` (or a manual run from the Actions tab) also
deploys: it SSHes into the production server as a dedicated, unprivileged
deploy user, pulls the latest `main`, updates dependencies, and restarts
the bot's service — that user's `sudo` access is scoped to just restarting
and checking the one service, nothing more. Server-specific setup details
aren't kept in this repo.

A restart drops every channel and stops any running tracker, so a push that
changes only files the bot never runs (`README.md`, `CLAUDE.md`, `tests/`,
`tools/`, `.github/` and the lint and test settings) is pulled but does not
restart the bot. Anything else, a file the list does not know included,
restarts it, and so does a manual run or a bot that is not running.
`.github/needs-restart.sh` makes the decision and the deploy log says why.

A quiet connection is checked by the bot itself: a server only pings a connection that is idle both ways, and
a bot that keeps announcing goals is never pinged. After 180 s without hearing anything the bot sends its own
`PING`, which a live server answers at once. If nothing at all arrives for 600 s (not even that answer) the
connection is taken as dead: the bot journals `DISCONNECTED: nothing from the server for 600 s` and exits, and
the service manager (set to always restart) starts it again, which rejoins the channels. A restart drops any
running live tracker, so it is a last resort for a connection that went silent.
