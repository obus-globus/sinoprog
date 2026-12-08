"""Target power control. Programming entry needs a fresh power-up unless the chip's DISJTG option = JTAG."""
from __future__ import annotations

import time

from .wire import Backend


class Power:
    def off(self) -> None: ...
    def on(self) -> None: ...


class NoPower(Power):
    """Target stays powered (only works if DISJTG = JTAG mode)."""


class GpioPower(Power):
    def __init__(self, io: Backend):
        self.io = io

    def off(self):
        self.io.vdd(False)

    def on(self):
        self.io.vdd(True)


class CommandPower(Power):
    """Switch the target with arbitrary external commands: one to cut power, one to restore it.

    Keeps any specific instrument or lab supply out of the tool: whatever can be turned on and off from a
    shell line works (a bench supply's SCPI CLI, a smart-plug call, a USB relay, a current-measuring supply
    driven through its own daemon, ...). Commands run through the shell, so redirection like
    'echo on > /path/to/cmdfile' is fine. Each command must exit once the change is committed.
    """

    def __init__(self, on_cmd: str | None, off_cmd: str | None):
        if not on_cmd or not off_cmd:
            raise RuntimeError("command power needs both --power-on-cmd and --power-off-cmd")
        self.on_cmd, self.off_cmd = on_cmd, off_cmd

    def _run(self, cmd: str):
        import subprocess

        subprocess.run(cmd, shell=True, check=True)  # noqa: S602 (user-supplied, local tool)

    def off(self):
        self._run(self.off_cmd)

    def on(self):
        self._run(self.on_cmd)


class ManualPower(Power):
    """User switches power; the Pi watches a sense GPIO (VCC through ~10k) and returns as soon as it rises."""

    def __init__(self, io: Backend, timeout_s: float = 60.0):
        self.io, self.timeout = io, timeout_s

    def off(self):
        print("Remove target power ...")
        while self.io.vdd_sense():
            time.sleep(0.01)

    def on(self):
        print("Apply target power now")
        end = time.monotonic() + self.timeout
        while not self.io.vdd_sense():
            if time.monotonic() > end:
                raise TimeoutError("no VDD seen")
