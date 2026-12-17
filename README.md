# UmaPS

A working, feature rich private server implementation for the Global and JP version of Umamusume: Pretty Derby. 

> **Disclaimer**
>
> - This is an unofficial fan project for research and personal use. It has no connection to Cygames.
> - No proprietary assets are shipped in this project.
> - This project is freeware. If you paid for access to it, you have been scammed.
> - This software comes with **NO WARRANTY**. The developers are not responsible for any loss of data that results from using it.
> - It is recommended to use a alternative Steam account (that does not have a datalink to your real game data), when joining any instances of this server.

---

## Features

- **Wire protocol:** msgpack payloads with AES-CBC encryption, no modification to the game client is required to play.
- **Careers:** Career mode supporting all 4 current released scenarios in global, and all 14 scenarios released in JP.
- **Gacha:** A full reimplementation of the gacha system with relevant odds sourced from the game's `master.mdb`.
- **Race Mechanics:** A full 1:1 reimplementation of Global's racing mechanics tested against ~2500 races, (while this is a substantial amount, there may be some rare edge cases where races do diverge, feel free to report this as a issue). On JP, the racing mechanics are not exact due to missing logic. JP has the ability to run races with more then 18 umas (up to 255) as long as the option to support it is enabled in the plugin. In Global this seems to be broken at the moment.
- **Admin Pannel** a pannel for modifying user saves within the private server, and supports things like the creation of custom races which can be sent staight to your Practice Race menu, custom support cards, career modifiers, and more.
- **Account Management:** System for running multiple accounts, along with clubs, following, and state.
- **Custom Support Cards** Allows creation of custom support cards and usage of them throughout the game.
- **So much more:** There is a lot of miscellaneous things that I simply can't list because the list will be too long. Like Archive, Team Rank, Practice Matches, (Team races are not implemented), Ephitets, Shop logic, Concerts, Independent training (The real logic is not implemented, instead it yields a maxed out uma).

## Requirements

- Windows 10/11 or Linux/MacOS
- Python 3.11+
- Rust (the launcher offers to install it; it builds the race engine)
- The game installed through Steam, launched at least once so that
  `master.mdb` exists
- Hachimi Edge

## Setup
1. Download or clone this repository:
   ```powershell
   git clone https://github.com/Mcqueenkel/Uma-PS.git
   ```
2. Run the launcher for your version:
   | | Global | JP |
   |---|---|---|
   | **Windows** | right-click `start-global.ps1` → **Run with PowerShell** | right-click `start-jp.ps1` → **Run with PowerShell** |
   | **macOS / Linux** | `./start-global.sh` | `./start-jp.sh` |
   First run will take a while since it will setup everything: the Python environment, the race engine,
   and the race course data, which is extracted from your own game install.

   Useful options: `--no-admin` (no admin panel), `--game-dir DIR` (game not found automatically),
   `--mdb FILE` (use a specific `master.mdb`), `--help` (all options).
3. Leave this window open, when the server starts successfully a admin pannel will open in your browser.
4. Install the Hachimi plugin so the game can communicate with the server.

# Plugin install
1. Build the plugin on Windows with Rust (there is no prebuilt download in this repository):
   ```powershell
   cargo build --release --manifest-path plugin/hachimi_redirect/Cargo.toml
   ```
   The result is `plugin/hachimi_redirect/target/release/hachimi_redirect.dll`.
2. Make sure you have ran the game once with Hachimi installed.
3. Copy `hachimi_redirect.dll` into the game's `hachimi` folder.
4. Open `hachimi/config.json`, locate the "load libraries" field, and change it to include the plugin:
```json
   "load_libraries": [
      "hachimi\\hachimi_redirect.dll"
   ]
```
5. Start the game, press the right arrow key to open the Hachimi menu, and change the redirect server to:
   - Global: `https://127.0.0.1:8445`
   - JP: `https://127.0.0.1:8444`

# Switching back to real servers.
- Turn off the redirect in the Hachimi menu, (turn it back on to redirect back to the private server).

## Admin panel

The admin panel lets you edit your save from the browser. It runs at
<http://localhost:8189> for Global and <http://localhost:8190> for JP.

Umamusume: Pretty Derby and all related names, characters and data belong to
Cygames, Inc. This project is not affiliated with or endorsed by Cygames.

## Command line tools

Run these from the project folder, after the first start has set everything up. On macOS/Linux use
`server/.venv/bin/python` instead of `server/.venv/Scripts/python.exe`.

| I want to... | Command |
|---|---|
| Edit an account (currency, cards, umas, mail) | `server/.venv/Scripts/python.exe admin.py --help` |
| Edit the career in progress (turn, goals, events) | `server/.venv/Scripts/python.exe career.py --help` |
| Simulate one race, or win rates over many | `server/.venv/Scripts/python.exe tools/race_sim.py --runs 500` |
| Simulate careers | `server/.venv/Scripts/python.exe tools/career_sim.py tools/career_gm_example.json` |
| Find the best Champions Meeting builds | see below |

Server settings are explained in [server/CONFIG_GUIDE.md](server/CONFIG_GUIDE.md) (Global) and
[server/CONFIG_GUIDE_JP.md](server/CONFIG_GUIDE_JP.md) (JP).

### Career simulator

Plays whole careers on the server's own career code, without the game open, and compares ways of training.
It supports URA (`"scenario": 1`, Global data) and Grand Masters (`"scenario": 5`, JP data, so set up the JP
server once first). Copy [tools/career_gm_example.json](tools/career_gm_example.json) and change the uma, deck
and parents:

```powershell
server/.venv/Scripts/python.exe tools/career_sim.py --find-card "kitasan"
server/.venv/Scripts/python.exe tools/career_sim.py my_career.json -n 200
server/.venv/Scripts/python.exe tools/career_sim.py my_career.json --sweep rest_at=20,30,40,50
server/.venv/Scripts/python.exe tools/career_sim.py my_career.json --trace
```

The first finds card ids, the second compares every training policy over 200 careers, the third tests one
setting, and the last prints one career turn by turn. The top of
[tools/career_sim.py](tools/career_sim.py) explains the file format and every option.

### Champions Meeting builder

Finds the best uma, running style, stat targets, skills, deck and team for a cup, using only what Global has.
It needs both the Global and JP data set up, and takes a few hours on 16 threads.

```powershell
$env:UMA_REGION = "global"; server/.venv/Scripts/python.exe tools/cm_race.py; $env:UMA_REGION = $null
server/.venv/Scripts/python.exe tools/cm_builder.py --out my_cup
server/.venv/Scripts/python.exe tools/cm_builder.py --out my_fronts --style front
```

- The first line prepares the race data, once per cup. The report is saved as `tools/out/my_cup/report.md`.
- If it is interrupted, run the same command again and it continues from its last finished step.
- `--style front` tunes only front runners (`front`, `pace`, `late` or `end`), and `--add ID` adds an outfit.
- `--scale 0.03` is a quick test run. Its results mean nothing.
- The cup is set by `PISCES` in [tools/cm_race.py](tools/cm_race.py), and the starting deck and parents by
  [tools/career_gm_deck7.json](tools/career_gm_deck7.json).
- Rivals are the strongest builds the simulator finds, not real players. Use it to compare builds, not to
  predict your win rate.

## Problems

| Problem | What to try |
|---|---|
| "Python 3.11 or newer is required" | Install Python and tick "Add python.exe to PATH" |
| The game or `master.mdb` isn't found | Start the game once, or pass `--game-dir` or `--mdb` |
| The game still connects to the real server | Check the plugin is in `load_libraries` and the redirect is on in the Hachimi menu |
| The Python environment is broken | Run the start script with `--reset-venv` |

## Where things are

| Folder | What it is |
|---|---|
| `server/app` | The server: game endpoints, careers and scenarios |
| `server/race_exact_rs` | Race engine (Rust) |
| `admin_panel` | Admin panel in the browser |
| `plugin/hachimi_redirect` | Plugin that points the game at this server |
| `launcher` | Optional desktop launcher for a server on another machine. Set `UMAPS_SERVER_URL`, `UMAPS_SERVER_SSH` and `UMAPS_SERVER_SSH_PORT` first |
| `tools` | Simulators and data tools |

Accounts, certificates, logs and the data extracted from your game stay on your machine, because
[.gitignore](.gitignore) keeps them out of the repository.

## Limitations
A lot of data used in the server are approximations, they should not be considered as fact. Some career mechanics and other game mechanics differ from how they are in the real server, while I do my best to get these as close as possible, ultimately a good chunk will remain different. Unless you have real concreate data that could fix something that is wrong, please do not report a difference from the real server as a issue. (This does not apply to real core mechanics bugs and softlocks, feel free to report those).

Most PvP modes and limited time events are not implemented (and probably won't ever be), please don't make a issue about that. Additonal features include independent careers, and procurement.

## Credits

Based on UmaPS by [systemless10](https://github.com/systemless10), with changes to careers, Grand Masters and the race
engine, plus the simulators in `tools`.

## License

This project is licenced under AGPL-3.0.

[GNU Affero General Public License v3.0](LICENSE).
