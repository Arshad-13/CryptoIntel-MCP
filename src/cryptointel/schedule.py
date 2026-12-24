"""Run `cryptointel check` every few minutes with the operating system's own scheduler, also while no AI app is open."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from .errors import InvalidInput

NAME = "CryptoIntelCheck"
LABEL = "io.github.arshad-13.cryptointel.check"


def _run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, errors="replace")


def is_temporary(prefix: str) -> bool:
    """uvx runs from uv's cache, which `uv cache clean` deletes. A scheduled job there would stop working one day."""
    parts = prefix.lower().replace("\\", "/").split("/")
    return any(p.startswith(("archive-v", "environments-v", "builds-v")) for p in parts)


def command() -> list[str]:
    python = Path(sys.executable)
    if sys.platform == "win32" and (quiet := python.with_name("pythonw.exe")).exists():
        python = quiet  # no console window every few minutes
    return [str(python), "-P", "-m", "cryptointel", "check"]


def windows_task(args: list[str], minutes: int) -> str:
    # Unlike the defaults: also on battery, and as soon as possible after a missed run
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Checks CryptoIntel alerts and paper stops. Remove with: cryptointel schedule --remove</Description></RegistrationInfo>
  <Triggers><TimeTrigger><Repetition><Interval>PT{minutes}M</Interval></Repetition><StartBoundary>2026-01-01T00:00:00</StartBoundary></TimeTrigger></Triggers>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <ExecutionTimeLimit>PT3M</ExecutionTimeLimit>
  </Settings>
  <Actions><Exec><Command>{escape(args[0])}</Command><Arguments>{escape(subprocess.list2cmdline(args[1:]))}</Arguments></Exec></Actions>
</Task>"""


def launchd_plist(args: list[str], minutes: int) -> bytes:
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": args, "StartInterval": minutes * 60, "RunAtLoad": True})


def systemd_units(args: list[str], minutes: int) -> tuple[str, str]:
    line = " ".join('"' + a.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"' for a in args)
    service = f"[Unit]\nDescription=CryptoIntel alert check\n\n[Service]\nType=oneshot\nTimeoutStartSec=180\nExecStart={line}\n"
    timer = (
        f"[Unit]\nDescription=CryptoIntel alert check\n\n[Timer]\nOnActiveSec=10\nOnUnitActiveSec={minutes}min\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return service, timer


def _paths() -> tuple[Path, Path, Path]:
    units = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
    return (
        Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist",
        units / "cryptointel-check.service",
        units / "cryptointel-check.timer",
    )


def install(minutes: int, folder: Path, name: str = NAME) -> None:
    if not 1 <= minutes <= 60:
        raise InvalidInput("Choose between 1 and 60 minutes.")
    if is_temporary(sys.prefix):
        raise InvalidInput(
            "This copy runs from uvx's temporary cache. Install it properly first, then try again:\n"
            "  uv tool install cryptointel\n  cryptointel schedule"
        )
    args = command()
    plist, service, timer = _paths()
    if sys.platform == "win32":
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / "task.xml"
        file.write_text(windows_task(args, minutes), encoding="utf-16")
        try:
            done = _run("schtasks", "/create", "/tn", name, "/xml", str(file), "/f")
        finally:
            file.unlink(missing_ok=True)
    elif sys.platform == "darwin":
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(launchd_plist(args, minutes))
        domain = f"gui/{os.getuid()}"
        _run("launchctl", "bootout", f"{domain}/{LABEL}")
        done = _run("launchctl", "bootstrap", domain, str(plist))
    else:
        service.parent.mkdir(parents=True, exist_ok=True)
        for path, text in zip((service, timer), systemd_units(args, minutes), strict=True):
            path.write_text(text)
        _run("systemctl", "--user", "daemon-reload")
        done = _run("systemctl", "--user", "enable", "--now", timer.name)
    if done.returncode:
        raise InvalidInput(f"The scheduler refused: {(done.stderr or done.stdout).strip()}")


def remove(name: str = NAME) -> bool:
    """Returns False if nothing was scheduled."""
    if not installed(name):
        return False
    plist, service, timer = _paths()
    if sys.platform == "win32":
        done = _run("schtasks", "/delete", "/tn", name, "/f")
        if done.returncode:
            raise InvalidInput(f"The scheduler refused: {(done.stderr or done.stdout).strip()}")
    elif sys.platform == "darwin":
        _run("launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}")
        plist.unlink()
    else:
        _run("systemctl", "--user", "disable", "--now", timer.name)
        service.unlink(missing_ok=True)
        timer.unlink()
    return True


def installed(name: str = NAME) -> bool:
    plist, _, timer = _paths()
    if sys.platform == "win32":
        return _run("schtasks", "/query", "/tn", name).returncode == 0
    return plist.exists() if sys.platform == "darwin" else timer.exists()
