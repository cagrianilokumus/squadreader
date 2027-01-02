# sqreader for Windows: installation

sqreader records Squad matches as replays and player statistics by **reading**
the memory of a running Squad dedicated server on the same machine. It never
writes to the game, injects nothing, hooks nothing and sends the server no
commands. See `TECHNICAL-SUMMARY.md` for exactly what it does.

This package is self-contained: it brings its own Python and every library.
Nothing is installed system-wide. There are two ways to run it:

- **from your own process manager / hosting panel** as one long-running
  process. No installer, no scheduled task, nothing outside this folder. See
  [Running from a hosting panel](#running-from-a-hosting-panel);
- **with `install.ps1`**, which registers one scheduled task (below).

## Running from a hosting panel

The whole reader is one command, run with **this folder as the working
directory**:

```
python\python.exe -m sqreader.cli supervise --log-file logs\sqreader.log --stop-file state\sqreader.stop --cpu-limit 50 --retention-dir recordings -- serve --host 127.0.0.1 --port 8081 --hz 2 --recordings-dir recordings --stats-db stats\player_stats.db --icons-dir icons --sqmaps-dir sqmaps --frontend-dir frontend\dist
```

That serves the replay viewer to this machine only. To make it reachable from
the internet instead, replace `--host 127.0.0.1 --port 8081` with the
server's address and a free port, and add `--no-deep-health`:

```
... -- serve --host <server IP> --port <port> --no-deep-health --hz 2 ...
```

Before the first start, put a `sqreader.config.json` in this folder with the
game port of the server to read (its `Port=` argument):

```json
{ "squad_port": 11271, "server_id": "bluefang" }
```

Publishing finished matches to squadreader.com is off until it is switched
on. To switch it on without running a command on the machine:

1. add two keys to `sqreader.config.json`:

   ```json
   { "squad_port": 11271, "server_id": "bluefang",
     "central_url": "https://squadreader.com", "push_enabled": true }
   ```

   `central_url` is required: unlike the Linux binary, this package does not
   carry the address in itself. Without it the enrolment fails with
   `no central URL`;
2. put the enrolment token from the squadreader.com setup page in
   `state\enroll-token.txt`;
3. create an empty `state\sqreader.restart` (or restart the process).

The log then shows `[enroll] enrolling from enroll-token.txt`,
`enrolled as agent_id=…` and `central push -> https://squadreader.com`, and the
token file is gone. The credentials are kept in `.env.agent` in this folder,
which the reader takes away from the groups every local user is in (Users,
Authenticated Users, Everyone); accounts the folder names on their own keep
the access they had.

To enrol again (a new token, or every push failing with `HTTP 401`), first
rename `.env.agent` aside, then repeat steps 2 and 3: while `.env.agent`
exists, a token file is ignored and renamed `enroll-token.txt.ignored`.

What the panel needs to know:

| | |
|---|---|
| Account | the process must run as the **same Windows account as `SquadGameServer.exe`**: it reads that process's memory, read-only. Nothing needs special rights; if the account holds `SeDebugPrivilege` the reader removes it from its own token at startup (the log says so) |
| Folder access | read the game's `SquadGame\Saved\Logs\SquadGame.log`; write this folder (`recordings\`, `stats\`, `logs\`, `state\`) |
| Lifetime | runs until stopped. It waits on its own while the game server is down or restarting, and restarts its reader child after a crash, so the panel need not restart it (doing so is harmless) |
| Stopping | Ctrl+C / Ctrl+Break to the process, or creating `state\sqreader.stop`, stops it cleanly (the current recording is closed). That normally takes 1 to 3 seconds and at most about a minute; a force-kill timeout of **120 s** leaves a wide margin. A hard kill also ends everything it started, but leaves that recording unclosed |
| Scheduling | none needed: old recordings are cleaned up by a thread of this process, 5 minutes after start and then every 24 hours (older than 90 days, beyond 50 GB in total, or when the disk drops under 20 GB free; the newest 3 are always kept). Tune with `--retention-max-age-days`, `--retention-max-total-gb`, `--retention-min-free-gb`, `--retention-every-hours` |
| Resources | below-normal priority; `--cpu-limit 50` caps it at 50% of one core |
| Output | every line goes to stdout, for the panel's console view, and with `--log-file` also to `logs\sqreader.log` (rotated at 20 MB, 5 kept) |
| Network | listens on `--host`:`--port` (127.0.0.1:8081 above: this machine only). To make the replay viewer reachable from outside, use the server's address and a free port, and add `--no-deep-health`: `/health/deep` shows the game's process ID and memory addresses and is meant for this machine only. No outbound connection unless it is enrolled with squadreader.com; `TECHNICAL-SUMMARY.md` says what is sent then |

To check that it can read the game, run once from the same folder, as the
same account, while the server is up:

```
python\python.exe -m sqreader.cli diagnose --deep
```

The `install.ps1` / `sqreaderctl.ps1` / `uninstall.ps1` scripts are not used
in this mode. The control files in `state\` (see below) work the same.

## Requirements

- Windows Server 2016 or later (x64), or Windows 10/11
- The Squad server to be read is **running** on this machine, and you know its
  game port (its `Port=` argument, e.g. `Port=11271`)
- An elevated PowerShell (Run as administrator), for registering the tasks
- About 150 MB for the package, plus the recordings budget (default cap 50 GB)

## Install

1. Unzip the package to a folder of its own, ideally without spaces, e.g.
   `C:\sqreader\<server-name>\`. That folder **is** the installation: logs,
   recordings and the config live in it. Keep it outside the game server's own
   folder, which the game's account can usually rename and replace.
2. Open **PowerShell as administrator** in that folder.
3. Run, with the game port of the server to read:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1 -SquadPort 11271 -ServerId bluefang
   ```

The installer stops at the first problem, and registers nothing until its
checks pass. It:

1. runs the bundled Python's `version` and `selftest`;
2. writes `sqreader.config.json` with the game port (this is what makes it
   read *this* server and no other one on a shared machine);
3. finds the Windows account the Squad server runs as. The reader runs as the
   **same account**: Windows lets an account read its own processes' memory,
   so no administrator rights are needed;
4. lets that account write `recordings\`, `stats\`, `logs\`, `state\`, the
   config and its enrolment file. The rest of the folder (the scripts, the
   Python and the app, which you run as administrator) becomes read-only for
   every account but Administrators and SYSTEM;
5. runs `diagnose --deep` **as that account** and saves the result to
   `diagnose-install.txt`. This proves the reader can see the game before
   anything is registered;
6. registers the scheduled task `sqreader-<ServerId>`: starts at boot,
   below-normal priority, CPU capped at 50% of one core, restarts on its own
   after a game-server restart or crash. Once a day it also deletes old
   recordings (older than 90 days, or beyond 50 GB in total, or when the disk
   drops under 20 GB free; the newest 3 are always kept);
7. starts the reader and prints its first log lines.

Expected end of the output:

```
[sqreader] diagnose: all checks passed (saved to diagnose-install.txt)
[sqreader] registered task sqreader-bluefang (runs at boot as <account>, Limited)
[sqreader] retention runs inside the reader: daily, older than 90 days, ...
[sqreader] started; waiting for it to attach to the game (up to 2 minutes)
    ... serving on http://127.0.0.1:8081 ...
[sqreader] running. Viewer on this machine: http://127.0.0.1:8081/
```

### Options

| Option | Default | Meaning |
|---|---|---|
| `-SquadPort` | (required) | game port of the Squad server to read |
| `-ServerId` | `squad` | name of this instance; task names use it |
| `-User` | the game's account | account to run the reader as, if it cannot be detected |
| `-UserPassword` | none | only if the account may not run "whether logged on or not" without a stored password |
| `-HttpPort` | `8081` | local port of the viewer, on 127.0.0.1 only |
| `-CpuLimit` | `50` | CPU cap, in percent of ONE core |
| `-RetentionMaxAgeDays` / `-RetentionMaxTotalGB` / `-RetentionMinFreeGB` | `90` / `50` / `20` | recording clean-up policy |
| `-EnrollToken` | none | register with squadreader.com; does **not** publish anything yet |
| `-Push` | off | publish finished matches to squadreader.com (also: `"push_enabled": true` in `sqreader.config.json`, read at the reader's next restart) |
| `-SkipCheck` | off | do not run the diagnose step (not recommended) |

## Check it

```powershell
powershell -ExecutionPolicy Bypass -File .\sqreaderctl.ps1 status
```

shows the task state, the recordings and the last log lines. The full log is
`logs\sqreader.log` (timestamped UTC, rotated at 20 MB, 5 kept).

## One request after installing

During a **full match** (60+ players), please run once:

```powershell
powershell -ExecutionPolicy Bypass -File .\sqreaderctl.ps1 doctor
```

and send us `doctor-latest.txt` (or leave it in the folder; we can collect it
over FTP). It checks the parts of the game's memory that only exist while
players are on the server. On an empty server some of its checks fail by
design.

## Day to day

| Command (`.\sqreaderctl.ps1 <command>`) | |
|---|---|
| `status` | task state, recordings, last log lines |
| `stop` | stops cleanly: the current recording is closed first (a few seconds) |
| `start` / `restart` | |
| `diagnose` | re-runs the install check as the reader's account, saves `diagnose-latest.txt` |
| `doctor` | the full-match check above, saves `doctor-latest.txt` |
| `logs` | last 40 log lines |

Ending the task in Task Scheduler also works; it is just not clean (the match
in progress is kept, but its recording is not closed). Everything the reader
started ends with it.

## Control files (for the server owner, e.g. over FTP)

Three files in `state\` act as switches, so the owner can manage the reader
without anyone running a command on the machine:

| Put this file in `state\` | Effect |
|---|---|
| `enroll-token.txt` (containing the token) | the reader enrols with squadreader.com at its next start, then deletes the file (`.failed` if it did not work) |
| `sqreader.restart` | the reader restarts cleanly within seconds (to pick up a config change or an enrolment) |
| `sqreader.stop` | the reader stops cleanly and the task ends (start it again with `sqreaderctl.ps1 start`) |

After `install.ps1`, `.env.agent` is an empty file until the machine is enrolled.
To enrol again with a new token, empty it first (the reader's account may write
it, but not create it).

## Update

1. `.\sqreaderctl.ps1 stop`
2. as administrator, delete the `python\` and `app\` folders
3. unzip the new package over this folder (config, recordings, stats and logs
   are kept)
4. run `install.ps1` again with the same options

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1          # keeps recordings/stats/logs
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1 -Purge   # deletes them too
```

then delete the folder.

## If the install check fails

The installer prints the full report; it is also in `diagnose-install.txt`.

| The report says | What to do |
|---|---|
| `our game server: no SquadGameServer running with -Port=...` | the server is down, or `-SquadPort` is not its `Port=` |
| `open the game: PermissionError` | the reader cannot read the game as that account; the installer already retries elevated. Pass `-User` with the account that runs `SquadGameServer.exe` |
| `game runs as: ... the reader runs as ...` | the two accounts differ; pass `-User` |
| `127.0.0.1:8081 is already in use` | pick another port with `-HttpPort` |
| anything else | send us `diagnose-install.txt` and `logs\sqreader.log` |

If security software blocks one process from reading another's memory, an
exclusion for this folder's `python\python.exe` is what is needed.
