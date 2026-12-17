"""UmaPS Launcher -- one-click switch between the UmaPS private server and the
official server for Umamusume: Pretty Derby (Global, Steam), on a single install.

The official server is the resting state, so launching the game straight from
Steam always reaches it unmodified (redirect off, Hachimi's proxy DLL renamed).

Private server: install/update Hachimi Edge (as cri_mana_vpx.dll) and the
hachimi_redirect plugin, point redirect.cfg at SERVER_URL, launch via Steam,
then wait for the game to close and switch back to the official state. If the
launcher was closed or killed mid-session, it restores that state on next start.

Hachimi and the plugin are downloaded from their own GitHub releases, never
bundled, and checked against the release's sha256 digest when GitHub provides one.

Each server keeps its own login: the client's SaveData.db (which holds the
account credentials) is swapped in and out of the game folder per mode, with the
inactive copy parked under %APPDATA%\\UmaPS\\profiles\\<official|private>.
"""

from __future__ import annotations

import hashlib
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import winreg
from pathlib import Path
from tkinter import filedialog, messagebox

SERVER_URL = os.environ.get("UMAPS_SERVER_URL", "https://127.0.0.1:8445")  # your own server
SERVER_SSH = os.environ.get("UMAPS_SERVER_SSH", "user@127.0.0.1")
SERVER_SSH_PORT = os.environ.get("UMAPS_SERVER_SSH_PORT", "22")
APP_ID = 3224770
GAME_DIR_NAME = "UmamusumePrettyDerby"
GAME_EXE = "UmamusumePrettyDerby.exe"

HACHIMI_RELEASE = "https://api.github.com/repos/kairusds/Hachimi-Edge/releases/latest"
HACHIMI_ASSET = "hachimi.dll"
PLUGIN_RELEASE = "https://api.github.com/repos/systemless10/UmamusumePS/releases/tags/plugin"
PLUGIN_ASSET = "hachimi_redirect.dll"

PROXY_DLL = "cri_mana_vpx.dll"
PROXY_OFF = "cri_mana_vpx.dll.umaps-off"
PLUGIN_ENTRY = "hachimi\\hachimi_redirect.dll"

SETTINGS = Path(os.environ.get("APPDATA", Path.home())) / "UmaPS" / "launcher.json"
STATE_NAME = "umaps_launcher.json"  # inside the game's hachimi folder
PROFILES = SETTINGS.parent / "profiles"
SAVE_DIR = Path("UmamusumePrettyDerby_Data") / "Persistent" / "d"
SAVE_FILES = ("SaveData.db", "SaveData.db-journal", "SaveData.db-wal", "SaveData.db-shm")
NO_WINDOW = 0x08000000


class LauncherError(Exception):
    pass


# --- game folder -----------------------------------------------------------------

def _steam_libraries() -> list[Path]:
    roots = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            roots.append(Path(winreg.QueryValueEx(k, "SteamPath")[0]))
    except OSError:
        pass
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(env):
            roots.append(Path(os.environ[env]) / "Steam")
    libs = []
    for root in roots:
        libs.append(root)
        vdf = root / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            for line in vdf.read_text(errors="ignore").splitlines():
                parts = line.strip().split('"')
                if len(parts) >= 4 and parts[1] == "path":
                    libs.append(Path(parts[3].replace("\\\\", "\\")))
    return libs


def _load_settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_settings(data: dict) -> None:
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(data, indent=2), encoding="utf-8")


def find_game() -> Path | None:
    saved = _load_settings().get("game_dir")
    if saved and (Path(saved) / GAME_EXE).exists():
        return Path(saved)
    for lib in _steam_libraries():
        game = lib / "steamapps" / "common" / GAME_DIR_NAME
        if (game / GAME_EXE).exists():
            return game
    return None


def game_running() -> bool:
    return process_running(GAME_EXE)


def process_running(exe: str) -> bool:
    # Table output truncates JP's long executable name. CSV preserves it.
    result = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}", "/NH", "/FO", "CSV"],
                            capture_output=True, text=True, creationflags=NO_WINDOW)
    if result.returncode:
        raise LauncherError("Cannot check game process status; refusing to swap login files.")
    return any(row and row[0].lower() == exe.lower()
               for row in csv.reader(result.stdout.splitlines()))


def select_server_region(region: str, log) -> None:
    """The public TLS port is shared: route it to the selected game region."""
    if region not in ("global", "jp"):
        raise LauncherError(f"Unknown server region: {region}")
    key = Path.home() / ".ssh" / "umaps_vps"
    if not key.is_file():
        raise LauncherError(f"SSH key not found: {key}")
    other_exe = "UmamusumePrettyDerby_Jpn.exe" if region == "global" else "UmamusumePrettyDerby.exe"
    if process_running(other_exe):
        raise LauncherError("Close the other region's game before switching the server.")
    log(f"Routing the VPS to {region.upper()}...")
    cmd = ["ssh", "-i", str(key), "-p", SERVER_SSH_PORT,
           "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", SERVER_SSH,
           f"/usr/local/bin/umaps-region {region}"]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                creationflags=NO_WINDOW, timeout=25)
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise LauncherError(f"Could not switch VPS routing: {ex}") from ex
    if result.returncode:
        raise LauncherError("Could not switch VPS routing: " + (result.stderr.strip() or result.stdout.strip()))


# --- downloads ---------------------------------------------------------------------

def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "UmaPS-Launcher"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def _release_asset(release_url: str, name: str) -> dict:
    rel = _get_json(release_url)
    asset = next((a for a in rel.get("assets", []) if a.get("name") == name), None)
    if not asset:
        raise LauncherError(f"{name} was not found in release {release_url}")
    digest = asset.get("digest") or ""
    return {"version": f"{rel.get('tag_name')}@{asset.get('updated_at')}",
            "url": asset["browser_download_url"],
            "sha256": digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None}


def _download(asset: dict, dest: Path) -> None:
    req = urllib.request.Request(asset["url"], headers={"User-Agent": "UmaPS-Launcher"})
    fd, tmp = tempfile.mkstemp(prefix="umaps-", suffix=".dll", dir=dest.parent)
    try:
        h = hashlib.sha256()
        with os.fdopen(fd, "wb") as f, urllib.request.urlopen(req, timeout=120) as r:
            while chunk := r.read(1 << 16):
                h.update(chunk)
                f.write(chunk)
        if asset["sha256"] and h.hexdigest() != asset["sha256"]:
            raise LauncherError(f"Checksum mismatch for {dest.name}; download discarded.")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


# --- game folder edits ---------------------------------------------------------------

def _read_state(hachimi: Path) -> dict:
    try:
        return json.loads((hachimi / STATE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(hachimi: Path, state: dict) -> None:
    (hachimi / STATE_NAME).write_text(json.dumps(state, indent=2), encoding="utf-8")


def _ensure_component(log, state: dict, key: str, release: str, name: str, dest: Path) -> None:
    try:
        asset = _release_asset(release, name)
    except Exception as ex:  # offline / rate-limited: keep what is installed
        if dest.exists():
            log(f"Could not check for {name} updates ({ex}); using the installed copy.")
            return
        raise LauncherError(f"Failed to download {name}: {ex}")
    if dest.exists() and state.get(key) == asset["version"]:
        return
    log(f"Downloading {name} ({asset['version'].split('@')[0]}) ...")
    _download(asset, dest)
    state[key] = asset["version"]


def _patch_config(hachimi: Path) -> None:
    path = hachimi / "config.json"
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except ValueError as ex:
            raise LauncherError(f"hachimi\\config.json is invalid ({ex}). Fix or delete that file.")
    else:
        cfg = {}
    libs = cfg.get("load_libraries") or []
    if not any(str(x).replace("/", "\\").lower() == PLUGIN_ENTRY.lower() for x in libs):
        libs.append(PLUGIN_ENTRY)
        cfg["load_libraries"] = libs
        path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def _write_redirect(hachimi: Path, enabled: bool) -> None:
    path = hachimi / "redirect.cfg"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else [
        "# Server redirect (Hachimi plugin hachimi_redirect)"]
    out, seen = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key == "enabled":
            line = f"enabled={'true' if enabled else 'false'}"
        elif key == "server" and enabled:
            line = f"server={SERVER_URL}"
        seen.add(key)
        out.append(line)
    if "enabled" not in seen:
        out.append(f"enabled={'true' if enabled else 'false'}")
    if "server" not in seen:
        out.append(f"server={SERVER_URL}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def active_profile(game: Path) -> str:
    """Whose login SaveData.db currently sits in the game folder. Before the
    first swap nothing is recorded: a game left in private mode (by an older
    launcher) holds the private login, anything else the official one."""
    saved = _load_settings().get("active_profile")
    if saved in ("official", "private"):
        return saved
    return "private" if is_private(game) else "official"


def _copy_atomic(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".umaps-tmp")
    shutil.copy2(src, tmp)
    # JP Steam/Cloud (and sometimes antivirus) keeps SaveData.db open for a
    # while after the game exits. Retry the SAME prepared temp file instead of
    # rewriting it on every attempt, which can restart a file scan indefinitely.
    for attempt in range(45):
        try:
            os.replace(tmp, dst)
            return
        except PermissionError:
            if attempt == 44:
                raise
            time.sleep(1)


def switch_profile(game: Path, target: str, log) -> None:
    if game_running():
        raise LauncherError("The game is still running. Close it before switching login profiles.")
    current = active_profile(game)
    if current == target:
        _save_settings({**_load_settings(), "active_profile": target})
        return
    live = game / SAVE_DIR
    live.mkdir(parents=True, exist_ok=True)
    backup = PROFILES / "backup-before-first-swap"
    if not backup.exists() and (live / SAVE_FILES[0]).exists():
        backup.mkdir(parents=True)
        for name in SAVE_FILES:
            if (live / name).exists():
                shutil.copy2(live / name, backup / name)
    parked, wanted = PROFILES / current, PROFILES / target
    parked.mkdir(parents=True, exist_ok=True)
    for name in SAVE_FILES:
        if (live / name).exists():
            _copy_atomic(live / name, parked / name)
        else:
            (parked / name).unlink(missing_ok=True)
    restored = (wanted / SAVE_FILES[0]).exists()
    for name in SAVE_FILES:
        if (wanted / name).exists():
            _copy_atomic(wanted / name, live / name)
        else:
            (live / name).unlink(missing_ok=True)
    _save_settings({**_load_settings(), "active_profile": target})
    if not restored:
        log("No saved login for this server yet: the game starts as a new player "
            "(use Data Link to log in to an existing account).")


def setup_private(game: Path, log) -> None:
    select_server_region("global", log)
    switch_profile(game, "private", log)
    hachimi = game / "hachimi"
    hachimi.mkdir(exist_ok=True)
    state = _read_state(hachimi)
    proxy, proxy_off = game / PROXY_DLL, game / PROXY_OFF
    if not proxy.exists() and proxy_off.exists():
        os.replace(proxy_off, proxy)
    _ensure_component(log, state, "hachimi", HACHIMI_RELEASE, HACHIMI_ASSET, proxy)
    _ensure_component(log, state, "plugin", PLUGIN_RELEASE, PLUGIN_ASSET, hachimi / PLUGIN_ASSET)
    _patch_config(hachimi)
    _write_redirect(hachimi, enabled=True)
    _write_state(hachimi, state)


def setup_official(game: Path, log) -> None:
    switch_profile(game, "official", log)  # first: it reads the mode the files are still in
    hachimi = game / "hachimi"
    if (hachimi / "redirect.cfg").exists():
        _write_redirect(hachimi, enabled=False)
    proxy, proxy_off = game / PROXY_DLL, game / PROXY_OFF
    if proxy.exists():
        if proxy_off.exists():
            proxy_off.unlink()
        os.replace(proxy, proxy_off)
        log("Hachimi disabled for the official server.")


def is_private(game: Path | None) -> bool:
    if not game or not (game / PROXY_DLL).exists():
        return False
    cfg = game / "hachimi" / "redirect.cfg"
    text = cfg.read_text(encoding="utf-8", errors="ignore") if cfg.exists() else ""
    return "enabled=true" in text and SERVER_URL in text


def current_mode(game: Path | None) -> str:
    if not game:
        return "Game folder not found"
    if not (game / PROXY_DLL).exists():
        return "Official server (no mods)"
    if is_private(game):
        return "Private server UmaPS"
    return "Hachimi on, redirect off"


def restore_official(game: Path, log) -> None:
    """Back to the official default once the game is closed. The proxy DLL can
    stay locked for a moment after the process exits; on JP Steam SaveData.db
    may remain locked by a helper process for longer, so retry the swap."""
    for attempt in range(3):
        try:
            setup_official(game, log)
            return
        except PermissionError:
            if attempt == 2:
                raise
            log("Waiting for the game to release SaveData.db before restoring the official login...")
            time.sleep(1)


GAME_START_TIMEOUT = 600   # Steam may update or show dialogs before the game starts
GAME_RESTART_GRACE = 15    # the game can exit and immediately relaunch itself


# --- UI ------------------------------------------------------------------------------

class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.game = find_game()
        root.title("UmaPS Launcher")
        root.resizable(False, False)
        root.configure(padx=18, pady=14)

        tk.Label(root, text="UmaPS Launcher", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        tk.Label(root, text=f"Server: {SERVER_URL}", font=("Segoe UI", 9), fg="#666").pack(anchor="w")

        self.mode = tk.Label(root, font=("Segoe UI", 10), justify="left")
        self.mode.pack(anchor="w", pady=(10, 2))
        self.path = tk.Label(root, font=("Segoe UI", 8), fg="#666", wraplength=360, justify="left")
        self.path.pack(anchor="w")

        btn = dict(font=("Segoe UI", 11), width=30, pady=6)
        self.b_ps = tk.Button(root, text="Play on Private Server", bg="#2f6fdf", fg="white",
                              activebackground="#2559b5", activeforeground="white",
                              command=lambda: self.run(True), **btn)
        self.b_ps.pack(pady=(12, 4))
        self.b_off = tk.Button(root, text="Play on Official Server", command=lambda: self.run(False), **btn)
        self.b_off.pack(pady=4)
        tk.Button(root, text="Choose game folder...", font=("Segoe UI", 8), relief="flat", fg="#2f6fdf",
                  cursor="hand2", command=self.pick).pack(pady=(4, 0))

        self.status = tk.Label(root, font=("Segoe UI", 9), fg="#444", wraplength=360, justify="left")
        self.status.pack(anchor="w", pady=(10, 0))
        self.watching = False
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.resume()

    def resume(self):
        """Private mode left behind (launcher closed while playing, or killed):
        keep watching a running game, otherwise switch back to official now."""
        if not self.game or not (is_private(self.game) or active_profile(self.game) == "private"):
            return
        if game_running():
            self.start_watch(already_running=True)
            return
        try:
            restore_official(self.game, self.log)
            self.log("Restored the official server (left over from the last private session).")
        except Exception as ex:
            self.log(f"Could not restore the official server: {ex}")
        self.refresh()

    def close(self):
        if self.watching and not messagebox.askyesno(
                "UmaPS Launcher", "The game is still on the private server.\n\n"
                "If you close the launcher now, the game stays in private mode until you "
                "open the launcher again. Close anyway?"):
            return
        self.root.destroy()

    def refresh(self):
        self.mode.config(text=f"Current mode: {current_mode(self.game)}")
        self.path.config(text=str(self.game) if self.game else "Click \"Choose game folder\" and select "
                         f"the folder that contains {GAME_EXE}.")

    def log(self, msg: str):
        self.root.after(0, lambda: self.status.config(text=msg))

    def pick(self):
        d = filedialog.askdirectory(title=f"Select the folder that contains {GAME_EXE}")
        if not d:
            return
        if not (Path(d) / GAME_EXE).exists():
            messagebox.showerror("UmaPS Launcher", f"{GAME_EXE} is not in that folder.")
            return
        self.game = Path(d)
        _save_settings({**_load_settings(), "game_dir": d})
        self.refresh()

    def run(self, private: bool):
        if not self.game:
            messagebox.showerror("UmaPS Launcher", "Game folder not found. Click \"Choose game folder\".")
            return
        if game_running():
            messagebox.showwarning("UmaPS Launcher", "Umamusume is still running. Close the game first, then try again.")
            return
        for b in (self.b_ps, self.b_off):
            b.config(state="disabled")
        threading.Thread(target=self._work, args=(private,), daemon=True).start()

    def _work(self, private: bool):
        watch = False
        try:
            self.log("Setting up the private server..." if private else "Setting up the official server...")
            (setup_private if private else setup_official)(self.game, self.log)
            self.log("Launching the game through Steam...")
            os.startfile(f"steam://rungameid/{APP_ID}")
            if private:
                watch = True
            else:
                self.log("Game launched on the official server. You can close the launcher.")
        except PermissionError:
            self._error("No permission to write to the game folder.\n"
                        "Right-click the launcher and choose \"Run as administrator\".")
        except Exception as ex:
            self._error(str(ex))
        finally:
            self.root.after(0, self._done)
        if watch:
            self.root.after(0, self.start_watch)

    def start_watch(self, already_running: bool = False):
        self.watching = True
        for b in (self.b_ps, self.b_off):
            b.config(state="disabled")
        self.refresh()
        threading.Thread(target=self._watch, args=(already_running,), daemon=True).start()

    def _watch(self, already_running: bool):
        try:
            if not already_running:
                self.log("Waiting for the game to start...")
                deadline = time.time() + GAME_START_TIMEOUT
                while not game_running():
                    if time.time() > deadline:
                        self.log("The game did not start. Switched back to the official server.")
                        return
                    time.sleep(2)
            self.log("Playing on the private server. Keep this launcher open: when you close the "
                     "game, it switches back to the official server.")
            self.root.after(0, self.root.iconify)
            while True:
                while game_running():
                    time.sleep(3)
                time.sleep(GAME_RESTART_GRACE)
                if not game_running():
                    break
            self.log("Game closed. Switched back to the official server.")
        finally:
            try:
                restore_official(self.game, lambda _m: None)
            except Exception as ex:
                self._error(f"Could not switch back to the official server: {ex}")
            self.watching = False
            self.root.after(0, self._done)
            self.root.after(0, self.root.deiconify)

    def _error(self, msg: str):
        self.log("")
        self.root.after(0, lambda: messagebox.showerror("UmaPS Launcher", msg))

    def _done(self):
        if not self.watching:
            for b in (self.b_ps, self.b_off):
                b.config(state="normal")
        self.refresh()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
