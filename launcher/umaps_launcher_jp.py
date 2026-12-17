"""JP Steam companion to the Global UmaPS launcher.

Keeps JP and Global credentials separate. Hachimi Edge remains installed for
JP translation even when the redirect is disabled for the official server.
"""

import atexit
import os
import subprocess
import shutil
import sys
import time
import urllib.request
from pathlib import Path

import umaps_launcher as launcher


launcher.APP_ID = 3564400
launcher.GAME_DIR_NAME = "UmamusumePrettyDerby_Jpn"
launcher.GAME_EXE = "UmamusumePrettyDerby_Jpn.exe"
launcher.SERVER_URL = "https://127.0.0.1:8444"
launcher.SAVE_DIR = Path("UmamusumePrettyDerby_Jpn_Data") / "Persistent" / "d"
launcher.SETTINGS = Path(os.environ.get("APPDATA", Path.home())) / "UmaPS" / "launcher-jp.json"
launcher.PROFILES = launcher.SETTINGS.parent / "profiles-jp"

_tunnel: subprocess.Popen | None = None
_keep_tunnel = False


def _arm_answers() -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:8090/arm?tail20=&udid=&tail50=",
                                    timeout=3) as resp:
            return resp.status == 200 and len(resp.read().strip()) == 64
    except (OSError, ValueError):
        return False


def _tunnel_keeper(log) -> None:
    """ssh exits for good when the connection drops (Wi-Fi blip, sleep), and
    the game then fails every request with 'Communication error'. Reopen it
    for as long as the launcher wants a tunnel."""
    import threading

    def run():
        while _keep_tunnel:
            time.sleep(5)
            if not _keep_tunnel:
                return
            if _tunnel is not None and _tunnel.poll() is None:
                continue
            if _arm_answers():
                continue  # another tunnel (e.g. opened by hand) is serving
            try:
                log("JP tunnel dropped -- reconnecting...")
                _open_tunnel()
                log("JP tunnel reconnected. Press Retry in the game.")
            except Exception:
                pass  # try again on the next round

    threading.Thread(target=run, daemon=True).start()


def stop_tunnel() -> None:
    global _tunnel, _keep_tunnel
    _keep_tunnel = False
    if _tunnel is None:
        return
    try:
        if _tunnel.poll() is None:
            _tunnel.terminate()
            try:
                _tunnel.wait(timeout=3)
            except subprocess.TimeoutExpired:
                _tunnel.kill()
    finally:
        _tunnel = None


atexit.register(stop_tunnel)


def start_tunnel(log) -> None:
    """JP's X25519 seal needs the API *and* HTTP arming channel on 8090."""
    global _keep_tunnel
    if not (_tunnel is not None and _tunnel.poll() is None):
        log("Opening secure JP game and key channels...")
        if not _arm_answers():  # a tunnel left open earlier is reused as is
            _open_tunnel()
    if not _keep_tunnel:
        _keep_tunnel = True
        _tunnel_keeper(log)


def _open_tunnel() -> None:
    global _tunnel
    key = Path.home() / ".ssh" / "umaps_vps"
    if not key.is_file():
        raise launcher.LauncherError(f"SSH key not found: {key}")
    cmd = ["ssh", "-N", "-T", "-i", str(key), "-p", launcher.SERVER_SSH_PORT,
           "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
           "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15",
           "-o", "ServerAliveCountMax=4",
           "-L", "127.0.0.1:8444:127.0.0.1:8444",
           "-L", "127.0.0.1:8090:127.0.0.1:8090", launcher.SERVER_SSH]
    try:
        _tunnel = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                   creationflags=launcher.NO_WINDOW)
        for _ in range(15):
            if _tunnel.poll() is not None:
                detail = _tunnel.stderr.read().decode(errors="replace").strip()
                raise launcher.LauncherError(f"JP SSH tunnel could not start: {detail}")
            try:
                with urllib.request.urlopen("http://127.0.0.1:8090/arm?tail20=&udid=&tail50=",
                                            timeout=3) as resp:
                    if resp.status == 200 and len(resp.read().strip()) == 64:
                        return
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        raise launcher.LauncherError("JP SSH tunnel opened, but the key channel did not answer.")
    except Exception:
        # Only this attempt's ssh: the keeper must stay on to try again.
        if _tunnel is not None and _tunnel.poll() is None:
            _tunnel.kill()
        _tunnel = None
        raise


def setup_private(game: Path, log) -> None:
    hachimi = game / "hachimi"
    if not (game / launcher.PROXY_DLL).is_file() or not (hachimi / "config.json").is_file():
        raise launcher.LauncherError("Install Hachimi Edge for JP (Steam) first.")
    start_tunnel(log)
    try:
        launcher.switch_profile(game, "private", log)
        state = launcher._read_state(hachimi)
        # Ship the remote-server arming-timeout fix beside this launcher.
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent / "dist"
        remote_plugin = base / "hachimi_redirect_jp.dll"
        if remote_plugin.is_file():
            shutil.copy2(remote_plugin, hachimi / launcher.PLUGIN_ASSET)
            state["plugin"] = "local-jp-remote-timeout-10s"
        else:
            launcher._ensure_component(log, state, "plugin", launcher.PLUGIN_RELEASE,
                                       launcher.PLUGIN_ASSET, hachimi / launcher.PLUGIN_ASSET)
        launcher._patch_config(hachimi)
        launcher._write_redirect(hachimi, enabled=True)
        launcher._write_state(hachimi, state)
    except Exception:
        stop_tunnel()
        raise


def setup_official(game: Path, log) -> None:
    try:
        launcher.switch_profile(game, "official", log)
        hachimi = game / "hachimi"
        if (hachimi / "redirect.cfg").exists():
            launcher._write_redirect(hachimi, enabled=False)
        log("JP official server selected; Hachimi translation stays installed.")
    finally:
        stop_tunnel()


launcher.setup_private = setup_private
launcher.setup_official = setup_official


class JpApp(launcher.App):
    def __init__(self, root):
        super().__init__(root)
        root.title("UmaPS Launcher — JP (Steam)")

    def start_watch(self, already_running: bool = False):
        if already_running:
            try:
                start_tunnel(self.log)
            except Exception as ex:
                self._error(f"Could not reconnect JP tunnel: {ex}")
                return
        super().start_watch(already_running)


launcher.App = JpApp


def start_mt_server() -> None:
    """Start the local story translator (umaps_mt_server.py) for Hachimi's
    auto translator, unless one is already listening. It runs detached so it
    keeps serving after the launcher window closes."""
    import socket
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex(("127.0.0.1", 14366)) == 0:
            return
    script = Path(__file__).with_name("umaps_mt_server.py")
    if getattr(sys, "frozen", False) or not script.is_file():
        return
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.is_file() else Path(sys.executable)
    subprocess.Popen([str(exe), str(script)], cwd=str(script.parent),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True,
                     creationflags=0x00000008 | 0x08000000)  # DETACHED | NO_WINDOW


def main() -> None:
    try:
        start_mt_server()
    except Exception:
        pass
    # The JP game was used on the official server before this launcher existed.
    # Its current SaveData.db must never be mistaken for a private login just
    # because redirect.cfg was prepared ahead of the next game restart.
    if not launcher.SETTINGS.exists():
        launcher._save_settings({"active_profile": "official"})
    launcher.main()


if __name__ == "__main__":
    main()
