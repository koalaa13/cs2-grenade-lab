# Server setup: CS2 test server on the gaming PC, controlled from the Mac

```
Mac                                              Gaming PC (Windows)
──────────────────────                           ─────────────────────────────────────────
tools/server_check.py ── Tailscale ──TCP 27015──▶ CS2 dedicated server: RCON (console commands)
                                   ──TCP 8080───▶   └─ Metamod → CounterStrikeSharp → GrenadeLab plugin (HTTP API)
plugin/deploy.sh ─────── Tailscale ──SSH 22─────▶ copies plugin DLL, cfg, start script
                                                  CS2 game client ──localhost:27015──▶ join to watch/practice
```

- **RCON** is built into CS2: it sends console commands and needs no plugin. It's used for the first connection test and as a fallback when the plugin is broken.
- **The GrenadeLab HTTP API** is the real interface: JSON in, JSON out. Later it gets `/throw`, `/result/{id}`, etc.
- The server is a **separate install** from your CS2 game (via SteamCMD). Mods go only into the server,
  **never into the game client's folder**.

Paths used below: SteamCMD in `D:\steamcmd`, server in `D:\cs2-server`. Any path works; pass
`-ServerDir` to the server scripts and change `server/slots.json` if you change it.

---

## Part A: gaming PC (one time)

### A1. Prerequisites

1. **Visual C++ Redistributable (x64)**: CounterStrikeSharp doesn't load without it.
   https://aka.ms/vs/17/release/vc_redist.x64.exe
2. **Tailscale**: install from https://tailscale.com/download, log in, and note the machine name
   (e.g. `gaming-pc`; you can rename it in the Tailscale admin panel).
3. **OpenSSH Server** (for deploying from the Mac). In PowerShell **as Administrator**:
   ```powershell
   Add-WindowsCapability -Online -Name OpenSSH.Server~~~~0.0.1.0
   Start-Service sshd
   Set-Service -Name sshd -StartupType Automatic
   ```
   Your SSH user is your Windows username (`whoami` in PowerShell, the part after the `\`).
   With a Microsoft account, the SSH password is the Microsoft account password.
4. **Power**: Settings → System → Power → Sleep: *Never* while you work on the project.

### A2. SteamCMD + CS2 dedicated server

1. Download https://steamcdn-a.akamaihd.net/client/installer/steamcmd.zip and unpack to `D:\steamcmd`.
2. Download the server (~60 GB, takes a while):
   ```powershell
   D:\steamcmd\steamcmd.exe +force_install_dir D:\cs2-server +login anonymous +app_update 730 validate +quit
   ```
   Re-run the same command after every CS2 update (or start the server with `-Update`).

### A3. Metamod:Source

1. Download the latest **2.x dev build** for Windows from https://www.metamodsource.net/downloads.php
   (master branch; CounterStrikeSharp needs build 1467 or newer).
2. Unpack and copy its `addons` folder into `D:\cs2-server\game\csgo\`.
3. Edit `D:\cs2-server\game\csgo\gameinfo.gi`: directly below the line `Game_LowViolence csgo_lv`, add
   ```
   Game	csgo/addons/metamod
   ```
   CS2 updates overwrite this file. `start-server.ps1` re-adds the line automatically.

### A4. CounterStrikeSharp

1. From https://github.com/roflmuffin/CounterStrikeSharp/releases download the **`with-runtime` Windows** zip
   (the first install must be the `with-runtime` one: it bundles .NET).
2. Unpack and copy its `addons` folder into `D:\cs2-server\game\csgo\` (merge with Metamod's).

### A5. Firewall + URL reservation

PowerShell **as Administrator**. Only Tailscale (`100.64.0.0/10`) and the home network can reach these ports:
```powershell
New-NetFirewallRule -DisplayName "CS2 RCON (GrenadeLab)" -Direction Inbound -Protocol TCP -LocalPort 27015 -RemoteAddress 100.64.0.0/10,LocalSubnet -Action Allow
New-NetFirewallRule -DisplayName "GrenadeLab API" -Direction Inbound -Protocol TCP -LocalPort 8080 -RemoteAddress 100.64.0.0/10,LocalSubnet -Action Allow

# Lets the plugin listen on port 8080 without running the server as Administrator.
# WD = "Everyone" by its built-in code, so it works in every Windows language
# ("user=Everyone" fails with error 1332 on non-English Windows). Keep the single quotes.
netsh http add urlacl url=http://+:8080/ 'sddl=D:(A;;GX;;;WD)'
```
Never forward these ports on your router.

### A6. RCON password

Letters and digits only (other characters are reported to break it):
```powershell
setx CS2_RCON_PASSWORD "PickALongRandomPassword123"
```
Open a **new** terminal afterwards so the variable is visible.

### A7. Start script + config

Easiest: run the Mac deploy once (B6). It copies `start-server.ps1` to `D:\cs2-server\grenadelab\`, and
`grenadelab.cfg` + `gamemode_competitive_server.cfg` to `D:\cs2-server\game\csgo\cfg\`. Or copy them by hand
from this repo's `server/` folder.

`gamemode_competitive_server.cfg` matters: every map load runs the competitive mode config, which resets bots,
ammo and round rules. CS2 runs `gamemode_competitive_server.cfg` right after it, and ours re-applies `grenadelab.cfg`.

### A8. Start and check

```powershell
powershell -ExecutionPolicy Bypass -File D:\cs2-server\grenadelab\start-server.ps1
```
The server opens its own console window. In it, run:
- `meta list` → shows `CounterStrikeSharp`. If it says "Unknown command", Metamod isn't loaded (check A3).
- `css_plugins list` → shows `GrenadeLab` after the plugin is deployed (B6).

Join from the CS2 game on the same PC: open the console, `connect localhost:27015`.

---

## Part B: Mac

### B1. Tailscale

Install (App Store or `brew install --cask tailscale`), log in with the same account. Check:
```bash
tailscale ping gaming-pc
```

**SSH key (recommended).** A Windows PIN doesn't work for SSH, and a key avoids passwords entirely.
1. Send the Mac's public key to the PC (Taildrop puts it in the PC's Downloads folder):
   ```bash
   tailscale file cp ~/.ssh/id_ed25519.pub gaming-pc:
   ```
2. On the PC, PowerShell **as Administrator**. For an admin account the key goes into Windows' own SSH folder
   (stays on `C:`), which must be readable only by Administrators and SYSTEM. The `*S-1-5-...` IDs are those two
   groups, and they work in every Windows language (the names "Administrators"/"SYSTEM" fail on non-English Windows):
   ```powershell
   Get-Content "$env:USERPROFILE\Downloads\id_ed25519.pub" | Add-Content -Force "C:\ProgramData\ssh\administrators_authorized_keys"
   icacls.exe "C:\ProgramData\ssh\administrators_authorized_keys" /inheritance:r /grant "*S-1-5-32-544:F" /grant "*S-1-5-18:F"
   ```
3. `whoami` on the PC → the part after `\` is your SSH username. Test from the Mac:
   ```bash
   ssh <windows-user>@gaming-pc     # should log in without a password; exit to leave
   ```

### B2. Local settings: `.env`

The Mac tools read settings from a `.env` file in the repo root (git ignores it, keep it private):
```bash
GRENADELAB_HOST=gaming-pc
GRENADELAB_SSH=<windows-user>@gaming-pc
GRENADELAB_TOKEN=<random string, e.g. python3 -c 'import secrets; print(secrets.token_urlsafe(24))'>
CS2_RCON_PASSWORD=<the password you set in A6>
```
`chmod 600 .env` so only you can read it.

### B3. First test: RCON (no plugin needed)

```bash
uv run tools/server_check.py rcon status
```
If it prints the server info, the Mac → PC network path works.

### B4. .NET SDK (to build the plugin)

CounterStrikeSharp's API package targets **.NET 10**. Either install system-wide (asks for your Mac password):
```bash
brew install --cask dotnet-sdk
```
or per-user into `~/.dotnet`, no password needed (`deploy.sh` finds it there):
```bash
curl -sSL https://dot.net/v1/dotnet-install.sh | bash -s -- --channel 10.0 --install-dir ~/.dotnet
~/.dotnet/dotnet --list-sdks     # should show 10.x
```

### B5. Plugin config (token) on the PC

The plugin refuses to start without a token. Put the same token as in `.env` into
`D:\cs2-server\game\csgo\addons\counterstrikesharp\configs\plugins\GrenadeLab\GrenadeLab.json`:
```json
{
  "Port": 8080,
  "Token": "<same as GRENADELAB_TOKEN>",
  "ConfigVersion": 1
}
```

### B6. Deploy the GrenadeLab plugin

```bash
./plugin/deploy.sh
```
This builds the plugin and copies the DLL, both cfg files and `start-server.ps1` to the PC.
CounterStrikeSharp reloads the plugin by itself when the DLL changes. A **new** plugin is only picked up at server
start, so the first time (server already running) load it by hand:
```bash
uv run tools/server_check.py rcon css_plugins load GrenadeLab
uv run tools/server_check.py rcon css_plugins list      # [#1:LOADED]: "GrenadeLab"
```

### B7. Second test: the HTTP API

```bash
uv run tools/server_check.py status
# {"map": "de_mirage", "tick": 14278, "players": 0}
uv run tools/server_check.py exec "say GrenadeLab API online"
```

### B8. Start the server from the Mac (optional)

`server/register-server-task.ps1` registers a scheduled task that starts the server in your desktop session
(with its console window). Run it once on the PC, then from the Mac:
```bash
ssh <windows-user>@gaming-pc schtasks /run /tn GrenadeLabServer
```
The server console is copied to `D:\cs2-server\game\csgo\addons\metamod\console.log` (`-condebug`).

Done: the Mac talks to the server. The next step is adding `/throw` to the plugin.

---

## Part C: one server per git worktree

Several features are developed at once, each in its own git worktree with its own version of the plugin. They can't
share a server: a deploy replaces the plugin at once (CounterStrikeSharp reloads it), under whatever runs there,
maybe a long search. So every worktree gets a server of its own, and **each server is its own copy of the install**,
because CounterStrikeSharp loads whatever plugin is in its install's `plugins` folder.

| Server | Install | Game/RCON port | API port | Task | Used by |
|---|---|---|---|---|---|
| main | `D:\cs2-server` | 27015 | 8080 | GrenadeLabServer | branch main |
| slot1-3 | `D:\cs2-slots\slotN` | 27015+N | 8080+N | GrenadeLabServer-slotN | whichever branch claimed it |

The list is in `server/slots.json`. A copy takes ~70 GB of disk (no download: it's copied from the main install),
~1.1 GB of memory and ~0.6 of a CPU core while it runs.

**Which server a worktree uses** (`grenadelab/slots.py`): main always uses main. Another branch claims a free copy
the first time `./plugin/deploy.sh` runs there, and keeps it until the branch is deleted or released. Before that,
every tool refuses to talk to a server from that branch, so nothing runs on a server holding another branch's
plugin. The claims are in the main checkout's `data/slot-claims.json`. `GRENADELAB_SLOT=<name>` picks a server
explicitly.
```bash
uv run python -m grenadelab.slots                    # every server, who uses it, its CS2 build and plugin
uv run python -m grenadelab.slots release <branch>   # give a server back (a deleted branch's is free anyway)
```

**Runs stick to their server's build:** `/status` reports the CS2 build and the plugin (SHA-1 of the loaded DLL,
the same as `shasum` of `plugin/GrenadeLab/bin/Release/net10.0/GrenadeLab.dll`). A search saves both in its run
(`server.json`), checks them after every request, and stops if they change (a deploy, a CS2 update); `--resume`
refuses a server running others.

### C1. Create the copies (once; Administrator)

From the Mac (the SSH session of an admin account runs as Administrator):
```bash
uv run python -m grenadelab.slots setup --all       # or: setup slot1
```
It copies `server/make-slot.ps1` and `register-server-task.ps1` to `D:\cs2-server\grenadelab\` and runs
`make-slot.ps1` for each copy: robocopy of the main install (a few minutes each), the plugin config with the
copy's API port, the URL reservation and firewall rules for its ports, and its scheduled task. A new copy starts
with main's plugin and cfg files; its branch's first deploy replaces them. Start one:
```bash
ssh <windows-user>@gaming-pc schtasks /run /tn GrenadeLabServer-slot1
```

### C2. After a CS2 update

Every server must run the same CS2 build (`python -m grenadelab.slots` warns when they don't). Update the main
install (`start-server.ps1 -Update`), stop the copies, then `uv run python -m grenadelab.slots setup --all`: it
copies only what changed and keeps each copy's own plugin, plugin config, cfg files, start script and logs.

### C3. Other maps

A server can run any official map; a search loads its target's map itself (`changelevel`), and a run that loses its
server comes back on its map after the restart (the scheduled task always starts Mirage). What a map needs on the Mac
is made by `uv run python -m grenadelab.maps prepare <map>` (`docs/searching.md`, Maps). Its exports run on the PC
with MapDump and RadarDump in `D:\cs2-server\grenadelab\mapdump` and `radardump`, reading the main install's game
files; `uv run python -m grenadelab.maps tools` builds both for Windows and copies them there (once, and after they
change).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `branch X has no server of its own yet` | Run `./plugin/deploy.sh` in that worktree: it claims a free server and puts the branch's plugin on it (Part C). |
| `every server is taken` | `uv run python -m grenadelab.slots` shows who has which; `... slots release <branch>` frees one, or add a copy to `server/slots.json` and run `setup` for it. |
| A run stops with `server slotN now runs {...}, not {...}` | Its plugin was redeployed, CS2 updated or the server switched to another map during the run, so the rest wouldn't measure the same thing. Start a new run (or, for a map switch, resume it: it loads its map again). |
| `<map> has no park point in maps.json` | The map isn't prepared: `uv run python -m grenadelab.maps prepare <map>`. |
| `make-slot.ps1`: `robocopy failed` | A file in the main install was locked (by a running server?). Run it again; if it keeps failing, stop the main server for the copy. |
| `meta list` → Unknown command | Metamod not loaded: `addons` folder in the wrong place, or the `gameinfo.gi` line missing (a CS2 update removes it; the start script re-adds it). |
| CounterStrikeSharp fails after a CS2 update | Update Metamod + CounterStrikeSharp to the newest builds. Game updates often break them for a day or two. |
| `rcon` → connection refused / timeout | Server not started with `-usercon`, firewall rule missing (TCP, not UDP), wrong password. Test on the PC itself first: `--host 127.0.0.1`. |
| API → `cannot reach gaming-pc:8080` | Plugin not loaded (`css_plugins list`), firewall rule missing, or the URL reservation missing (the server log shows "Access denied" from HttpListener). |
| API → `HTTP 503` page from Squid / "Unable to determine IP address" | The request went through an HTTP proxy set on the Mac (e.g. a work proxy). `server_check.py` bypasses proxies; for curl use `--noproxy '*'`. |
| API → `HTTP 401` | `GRENADELAB_TOKEN` doesn't match `Token` in `GrenadeLab.json`. |
| Drawing and inspecting weapons play in slow motion for players on the server (fine on a local `map`) | CounterStrikeSharp 1.0.375 does it; use 1.0.376 or newer: unpack `counterstrikesharp-windows-<version>.zip` over `game\csgo` (it only ships example configs, so plugin configs survive) and build the plugin against the same `CounterStrikeSharp.API` version. |
| Server crashes (access violation) when the plugin spawns/teleports an entity | CounterStrikeSharp 1.0.375's `gamedata.json` has stale Windows offsets for CS2 1.41.8.2+ (issue #1442: `CBaseEntity_Teleport` 163 → 165). Merge the changed entries from master's `configs/addons/counterstrikesharp/gamedata/gamedata.json` into `addons\counterstrikesharp\gamedata\gamedata.json` (the original is kept as `gamedata.json.1.0.375-original`), or update CounterStrikeSharp once a release includes the fix. |
| Test settings missing after a map load (bots back, no infinite ammo) | `gamemode_competitive_server.cfg` missing from `game\csgo\cfg\`. Re-run the deploy, or run `exec grenadelab` over RCON. |
| RCON refused over Tailscale, works on the PC itself | The server bound TCP 27015 to one LAN address. `start-server.ps1` passes `+ip 0.0.0.0` to fix that. |
| API request hangs | The server isn't ticking: check `sv_hibernate_when_empty 0` is set (start script + `grenadelab.cfg`). |
| Game client can't join | Try `connect 127.0.0.1:27015`. If it complains about the insecure server, remove `-insecure` from `start-server.ps1`. |
| A PowerShell command over SSH prints Russian/garbled "not recognized" errors | Windows OpenSSH passes commands through `cmd.exe`, which eats `|` and quotes. Send the script on stdin: `ssh host powershell -NoProfile -Command - <<'EOF' ... EOF`. |
| `deploy.sh` fails on `ssh` | Check `ssh <user>@gaming-pc` works by hand; check OpenSSH Server is running (`Get-Service sshd`). |
