"""Pin backends: the protocol layer only needs CLK out, DIO out/in, and optional VDD control/sense."""
from __future__ import annotations

import time


class Backend:
    """Interface. All levels are 0/1. DIO is either driven (dio_out) or released (dio_release)."""

    def clk(self, v: int) -> None: ...
    def dio(self, v: int) -> None: ...
    def dio_release(self) -> None: ...
    def dio_drive_low(self) -> None: ...
    def dio_read(self) -> int: ...
    def lines_hiz(self) -> None:
        """Release both lines (target unpowered: never drive them, or the chip gets back-powered)."""
    def lines_drive_low(self) -> None: ...
    def vdd(self, on: bool) -> None:
        raise RuntimeError("no VDD control pin configured")
    def vdd_sense(self) -> int:
        raise RuntimeError("no VDD sense pin configured")
    def close(self) -> None: ...


class TraceBackend(Backend):
    """Dry run: records wire events instead of touching hardware. dio_read returns `tdo` values from a queue."""

    def __init__(self, tdo: list[int] | None = None):
        self.events: list[str] = []
        self.tdo = list(tdo or [])

    def clk(self, v): self.events.append(f"C{v}")
    def dio(self, v): self.events.append(f"D{v}")
    def dio_release(self): self.events.append("Dz")
    def dio_drive_low(self): self.events.append("D0o")
    def dio_read(self):
        v = self.tdo.pop(0) if self.tdo else 0
        self.events.append(f"R{v}")
        return v
    def lines_hiz(self): self.events.append("HIZ")
    def lines_drive_low(self): self.events.append("LOW")
    def vdd(self, on): self.events.append(f"VDD{int(on)}")
    def vdd_sense(self): return 1


class GpiodBackend(Backend):
    """libgpiod v2 (python `gpiod` >= 2.0). Pins are BCM line offsets on `chip`."""

    def __init__(self, clk: int, dio: int, vdd: int | None = None, sense: int | None = None,
                 chip: str = "/dev/gpiochip0", vdd_active_low: bool = False):
        import gpiod
        from gpiod.line import Bias, Direction, Value

        self._g, self._Dir, self._Val, self._Bias = gpiod, Direction, Value, Bias
        self.pclk, self.pdio, self.pvdd, self.psense = clk, dio, vdd, sense
        self.vdd_active_low = vdd_active_low
        cfg = {
            clk: gpiod.LineSettings(direction=Direction.INPUT),
            dio: gpiod.LineSettings(direction=Direction.INPUT),
        }
        if vdd is not None:
            off = Value.ACTIVE if vdd_active_low else Value.INACTIVE
            cfg[vdd] = gpiod.LineSettings(direction=Direction.OUTPUT, output_value=off)
        if sense is not None:
            cfg[sense] = gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_DOWN)
        self.req = gpiod.request_lines(chip, consumer="sinoprog", config=cfg)
        self._dio_out = False

    def _v(self, v):
        return self._Val.ACTIVE if v else self._Val.INACTIVE

    def _set_dir(self, pin, out: bool, value=0):
        s = (self._g.LineSettings(direction=self._Dir.OUTPUT, output_value=self._v(value)) if out
             else self._g.LineSettings(direction=self._Dir.INPUT))
        self.req.reconfigure_lines({pin: s})

    def clk(self, v):
        self.req.set_value(self.pclk, self._v(v))

    def dio(self, v):
        if not self._dio_out:
            self._set_dir(self.pdio, True, v)
            self._dio_out = True
        else:
            self.req.set_value(self.pdio, self._v(v))

    def dio_release(self):
        self._set_dir(self.pdio, False)
        self._dio_out = False

    def dio_drive_low(self):
        self._set_dir(self.pdio, True, 0)
        self._dio_out = True

    def dio_read(self):
        return 1 if self.req.get_value(self.pdio) == self._Val.ACTIVE else 0

    def lines_hiz(self):
        self._set_dir(self.pclk, False)
        self._set_dir(self.pdio, False)
        self._dio_out = False

    def lines_drive_low(self):
        self._set_dir(self.pclk, True, 0)
        self._set_dir(self.pdio, True, 0)
        self._dio_out = True

    def vdd(self, on):
        if self.pvdd is None:
            raise RuntimeError("no VDD control pin configured")
        self.req.set_value(self.pvdd, self._v(on != self.vdd_active_low))

    def vdd_sense(self):
        if self.psense is None:
            raise RuntimeError("no VDD sense pin configured")
        return 1 if self.req.get_value(self.psense) == self._Val.ACTIVE else 0

    def close(self):
        try:
            self.lines_hiz()
        finally:
            self.req.release()


def sleep_us(us: float) -> None:
    """Busy-wait for short delays (time.sleep granularity is too coarse below ~100 us)."""
    if us >= 2000:
        time.sleep(us / 1e6)
        return
    end = time.perf_counter() + us / 1e6
    while time.perf_counter() < end:
        pass
