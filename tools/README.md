# TU Deck Grabber

Run these commands from the repository root in Bash or Zsh with Docker running.
The grabber talks to the game server directly. Battle commands play one fight
unless you select `brawl all`.

## Set up once

Build a Python image with the two dependencies inside Docker.

```sh
docker build -t tu-deck-grabber - <<'DOCKERFILE'
FROM python:3.12-slim
RUN pip install --no-cache-dir urllib3 certifi
ENTRYPOINT ["python", "/tools/tu-deck-grabber.py"]
DOCKERFILE
```

Copy the [sample configuration](.tu-deck-grabber.ini) outside the checkout.
Skip the copy if you already have a config.

```sh
cp -n tools/.tu-deck-grabber.ini ~/.tu-deck-grabber.ini
chmod 600 ~/.tu-deck-grabber.ini
```

Edit `~/.tu-deck-grabber.ini`. Set `default_login` in `[CORE]` to the name of
your account section, for example `my_first_account`. Fill in `user_id`,
`password`, `syncode`, `kong_id`, `kong_token` and `kong_name` using the form
values from your own game's `api.php?message=init` request in the browser's
Network panel. Keep the file private. Preserve form encoding, including
`%2B` for a literal plus sign.

## Run

Define this shortcut in your terminal from the repository root. The Docker
volume keeps the opponent database and command history across runs.

```sh
tu_grabber() {
  docker run --rm -it \
    -v "$PWD/tools:/tools:ro" \
    -v "$HOME/.tu-deck-grabber.ini:/config.ini:ro" \
    -v tu-grabber-state:/root \
    tu-deck-grabber -c /config.ini "$@"
}

tu_grabber --help
tu_grabber hunt
```

Run `tu_grabber` by itself for the interactive prompt. Type `help` for usage
or `exit` to quit. For a single command, use one of the examples below.

| Command | Action |
| --- | --- |
| `tu_grabber init` | Refresh account data and show status. |
| `tu_grabber status` | Show player resources, active event names and event energy. |
| `tu_grabber claim all` | Try to collect rewards from all four event types. |
| `tu_grabber claim brawl` | Collect Brawl rewards. |
| `tu_grabber claim war` | Collect Guild War rewards. |
| `tu_grabber claim raid` | Look up raid IDs and request each unclaimed raid reward. |
| `tu_grabber claim conquest` | Collect Conquest rewards. |
| `tu_grabber upgrade deck preview` | Estimate upgrades and remaining SP without spending anything. |
| `tu_grabber upgrade deck` | Spend available SP on eligible cards in the active attack deck. |
| `tu_grabber fuse deck preview` | List ready fusions in the active attack deck without changing anything. |
| `tu_grabber fuse deck` | Fuse eligible copies and put each result back into the active deck. |
| `tu_grabber hunt` | List arena opponents and their IDs. |
| `tu_grabber grab` | Show the opponent's deck from the last battle. |
| `tu_grabber arena` | Fight the first available arena opponent. |
| `tu_grabber arena refresh` | Spend **50 gold** once to refresh and list arena opponents without fighting. |
| `tu_grabber arena 12345` | Fight a specific opponent. Replace 12345 with an ID from `hunt`. |
| `tu_grabber brawl` | Play one Brawl fight. |
| `tu_grabber brawl rank` | Show your rank, points and up to three ranks on each side without spending energy. |
| `tu_grabber brawl all` | Play consecutive Brawl fights until the available energy runs out. |
| `tu_grabber war` | Attack the core (slot 1) in the current guild war. |
| `tu_grabber war 3` | Attack slot 3 instead. |
| `tu_grabber -u my_second_account grab` | Read the last battle for a different configured account. |

In the interactive prompt, `status` uses the latest data received in this
session. It runs `init` if the cache is empty, including on a standalone
`tu_grabber status` call. Use `init` to refresh after energy regenerates.
Status covers Brawl, Guild War, Conquest and Raid. Energy is shown as
current/maximum when available. `?` means the server omitted the balance.

You can also use `brawl claim`, `war claim`, `raid claim` or `conquest claim`.
`claim all` reports each event separately. An event may still be running or
its rewards may already have been collected. No claim starts a battle.

`arena refresh` never retries the purchase automatically. If it times out,
use `hunt` to see the current opponents for free and `init` to check your gold.

`brawl rank` marks your row with `>`. During a guild Brawl, it shows the
guild standings and your personal points separately. Only ranks returned
by the server are available.

`brawl all` checks event energy before each fight. It stops on an API error,
an uncertain outcome, or a balance that fails to decrease. It never buys
refills or waits for energy to recharge.

If a battle times out or the outcome is unclear, check `tu_grabber grab`
before starting another fight.

## Deck upgrades and fusion

Both commands require `cards_section_*.xml` and `fusion_recipes_cj2.xml` in
`data/`. Upgrades also use `levels.xml` for the SP cost of each level.
Add the following line to the Docker shortcut before the image name.

```sh
    -v "$PWD/data:/root/3pp/tyrant_optimize/data" \
```

### Upgrade cards

Run `tu_grabber upgrade deck preview` to see the plan. Then run
`tu_grabber upgrade deck` to **spend salvage points (SP)**. Each copy is
upgraded one level at a time in the order returned by the server. If the
next level costs too much, the command tries the next copy. It skips
commanders, dominions, base sets 1, 1000 and 2500, their derivatives and
cards of unknown origin. It never fuses cards or buys SP.

The command checks the remaining SP after every upgrade and stops on an
unconfirmed response. Completed upgrades remain in effect.

### Fuse cards

Run `tu_grabber fuse deck preview` first. Both commands read the current deck
and inventory from the server. The preview lists the ingredients and result
for each slot. Running `tu_grabber fuse deck` **consumes cards permanently**.

Only direct recipes using identical, ready copies are eligible. The command
skips ambiguous recipes, commanders, dominions, and base sets 1, 1000 and
2500 including their derivatives. It reserves copies required by other deck
slots and saved decks. It does not spend SP to level cards.

When a recipe needs the equipped copy, the command temporarily removes it,
then saves the result in that slot. If a request fails, check the deck and
inventory in game before retrying. Earlier fusions remain in effect.

## Card names

By default, cards appear as numeric IDs. For names, add
`-v "$PWD/data:/root/3pp/tyrant_optimize/data"` to the Docker options in
the shortcut. The grabber reads `cards_section_*.xml` there and writes
`.pck` caches alongside them.
