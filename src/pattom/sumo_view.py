"""L/M A film of the SUMO cases, one beside the other, from the same traffic and the same seed.

Vehicles standing (below ``waiting_kmh``) are orange, moving ones blue, so a queue can be seen at a glance. With one
case it is a picture of the model; with two it shows the existing plan against the plan the MCE selected.
``counters`` writes the number of standing vehicles on each side. They are simulated values, so they stay off until
the MCE has selected a plan (D1, D4): asking for them with one case is refused.

    python -m pattom.sumo_view runs/<slot>/<clip>/sumo_inputs.json out.mp4 --seed 1 --begin 270 --end 540 --waiting-kmh 3
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from bisect import bisect_right
from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageDraw, ImageFont

from pattom.sumo import sumo_tool

SURFACE, ROAD, LINE, INK, SOFT = (25, 25, 25), (62, 64, 68), (92, 95, 101), (239, 239, 239), (156, 156, 156)
MOVING, WAITING = (51, 140, 237), (241, 138, 89)
LAMP = {"G": (10, 172, 35), "y": (251, 179, 21), "r": (220, 60, 61)}
TITLES = {"existing": "Today's timing", "selected": "New timing"}


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeuib.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _shape(text: str) -> list[tuple[float, float]]:
    return [tuple(float(v) for v in p.split(",")[:2]) for p in text.split()]


class Panel:
    """One case: the road drawn once, then the lamps and vehicles of each moment."""

    def __init__(self, net: Path, size: tuple[int, int], metres: float):
        root = ET.parse(net).getroot()
        self.w, self.h = size
        self.k = min(self.w, self.h) / metres  # this many metres fit in the shorter side
        c = next(j for j in root.iter("junction") if j.get("id") == "C")
        self.cx, self.cy = float(c.get("x")), float(c.get("y"))
        self.lanes = {l.get("id"): (_shape(l.get("shape")), float(l.get("width") or 3.2))
                      for e in root.iter("edge") if not e.get("id").startswith(":") for l in e.iter("lane")}
        self.links: dict[str, list[int]] = {}
        for q in root.iter("connection"):
            if q.get("tl") == "C":
                self.links.setdefault(f"{q.get('from')}_{q.get('fromLane')}", []).append(int(q.get("linkIndex")))
        self.base = Image.new("RGB", size, SURFACE)
        d = ImageDraw.Draw(self.base)
        for pts, width in self.lanes.values():
            for a, b in zip(pts, pts[1:]):
                d.polygon(self._strip(a, b, width), fill=ROAD, outline=LINE)
        d.polygon([self.px(*p) for p in _shape(c.get("shape"))], fill=ROAD)

    def px(self, x: float, y: float) -> tuple[float, float]:
        return self.w / 2 + (x - self.cx) * self.k, self.h / 2 - (y - self.cy) * self.k

    def _strip(self, a, b, width):
        n = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        nx, ny = -(b[1] - a[1]) / n * width / 2, (b[0] - a[0]) / n * width / 2
        return [self.px(a[0] + nx, a[1] + ny), self.px(b[0] + nx, b[1] + ny),
                self.px(b[0] - nx, b[1] - ny), self.px(a[0] - nx, a[1] - ny)]

    def draw(self, state: str, vehicles: list[dict[str, Any]], sizes: dict[str, tuple[float, float]], waiting_kmh: float) -> tuple[Image.Image, int]:
        im = self.base.copy()
        d = ImageDraw.Draw(im)
        for lane, idx in self.links.items():
            pts, width = self.lanes[lane]
            (ax, ay), (bx, by) = pts[-2], pts[-1]
            n = math.hypot(bx - ax, by - ay) or 1.0
            nx, ny = -(by - ay) / n * width / 2, (bx - ax) / n * width / 2
            shown = {state[i].upper() if state[i] in "Gg" else state[i] for i in idx}
            d.line([self.px(bx + nx, by + ny), self.px(bx - nx, by - ny)], fill=LAMP["G" if "G" in shown else "y" if "y" in shown else "r"],
                   width=max(3, round(self.k * 0.8)))
        waiting = 0
        for v in vehicles:
            length, width = sizes[v["type"]]
            a = math.radians(v["angle"])  # SUMO: 0 is north, clockwise; x and y are the front of the vehicle
            still = v["speed"] * 3.6 < waiting_kmh
            waiting += still
            back = (v["x"] - math.sin(a) * length, v["y"] - math.cos(a) * length)
            d.polygon(self._strip(back, (v["x"], v["y"]), max(width, 2.2 / self.k)), fill=WAITING if still else MOVING, outline=ROAD)
        return im, waiting


def states(tls: Path) -> list[tuple[float, str]]:
    return [(float(p.get("duration")), p.get("state")) for p in ET.parse(tls).getroot().iter("phase")]


def _moments(fcd: Path) -> Iterator[tuple[float, list[dict[str, Any]]]]:
    for _, s in ET.iterparse(fcd):
        if s.tag == "timestep":
            yield float(s.get("time")), [{"type": v.get("type"), **{k: float(v.get(k)) for k in ("x", "y", "angle", "speed")}} for v in s.iter("vehicle")]
            s.clear()


def film(inputs_json: Path, out: Path, seed: int, begin: float, end: float, waiting_kmh: float, counters: bool = False,
         speed_up: float = 6.0, metres: float = 150.0, size: tuple[int, int] = (1920, 1080)) -> Path:
    base, info = Path(inputs_json).parent, json.loads(Path(inputs_json).read_text(encoding="utf-8"))
    cases = info["cases"]
    if counters and len(cases) < 2:
        raise ValueError("counters are simulated results; they are shown only when the MCE-selected plan is there to compare (D1, D4)")
    if not info["begin_s"] <= begin < end <= info["end_s"]:
        raise ValueError(f"begin and end must lie between {info['begin_s']:.0f} and {info['end_s']:.0f} s")
    sizes = {t.get("id"): (float(t.get("length")), float(t.get("width") or 1.8)) for t in ET.parse(base / "pattom.rou.xml").getroot().iter("vType")}
    w, h = size
    top, foot = round(h * 0.11), round(h * 0.075)
    pane = (w // len(cases) - (4 if len(cases) > 1 else 0), h - top - foot)
    fps, big, small = 24, _font(round(h * 0.045)), _font(round(h * 0.028))
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        runs = []
        for case, cfg in cases.items():
            fcd = Path(tmp) / f"{case}.fcd.xml"
            lamps = Path(tmp) / f"{case}.lamps.xml"
            extra = Path(tmp) / f"{case}.add.xml"
            extra.write_text(f'<additional><timedEvent type="SaveTLSStates" source="C" dest="{lamps.as_posix()}"/></additional>', encoding="utf-8")
            runs.append((case, fcd, lamps, subprocess.Popen(
                [sumo_tool("sumo"), "-c", str(base / cfg), "--seed", str(seed), "--end", str(end), "--fcd-output", str(fcd),
                 "--device.fcd.begin", str(begin), "--device.fcd.period", str(speed_up / fps), "--fcd-output.attributes", "x,y,angle,type,speed",
                 "--additional-files", f"{base / f'tls_{case}.add.xml'},{extra}", "--no-step-log", "true", "--no-warnings", "true"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)))
        for case, _, _, p in runs:
            err = p.communicate()[1]
            if p.returncode:
                raise RuntimeError(f"sumo failed for {case}: {err[-500:]}")
        panels = [Panel(base / "pattom.net.xml", pane, metres) for _ in cases]
        shown = [{float(s.get("time")): s.get("state") for s in ET.parse(l).getroot().iter("tlsState")} for _, _, l, _ in runs]
        times = [sorted(s) for s in shown]
        ff = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
                               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                              stdin=subprocess.PIPE)
        for moments in zip(*(_moments(f) for _, f, _, _ in runs)):
            frame = Image.new("RGB", size, SURFACE)
            d = ImageDraw.Draw(frame)
            for i, ((case, *_), panel, (t, vehicles)) in enumerate(zip(runs, panels, moments)):
                now = shown[i][times[i][max(0, bisect_right(times[i], t + 1e-6) - 1)]]
                im, waiting = panel.draw(now, vehicles, sizes, waiting_kmh)
                x = i * (pane[0] + 8)
                frame.paste(im, (x, top))
                d.text((x + 20, top / 2), TITLES.get(case, case), font=big, fill=INK, anchor="lm")
                if counters:
                    d.text((x + pane[0] - 20, top / 2), f"standing now: {waiting}", font=big, fill=INK, anchor="rm")
            y, x = h - foot / 2, 20
            for colour, text in ((MOVING, "moving"), (WAITING, f"standing (under {waiting_kmh:g} km/h)")):
                d.rectangle([x, y - 10, x + 20, y + 10], fill=colour)
                d.text((x + 28, y), text, font=small, fill=INK, anchor="lm")
                x += 28 + round(d.textlength(text, font=small)) + 30
            t = moments[0][0]
            d.text((w - 20, y), f"SUMO simulation, not footage   {int(t // 60):02d}:{int(t % 60):02d}   {speed_up:g}x speed", font=small, fill=SOFT, anchor="rm")
            ff.stdin.write(frame.tobytes())
        ff.stdin.close()
        if ff.wait():
            raise RuntimeError("ffmpeg could not write the film")
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="film of the SUMO cases side by side")
    p.add_argument("inputs", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--begin", type=float, required=True)
    p.add_argument("--end", type=float, required=True)
    p.add_argument("--waiting-kmh", type=float, required=True, help="the stopped speed in configs/definitions.yaml")
    p.add_argument("--counters", action="store_true")
    a = p.parse_args()
    print(film(a.inputs, a.out, a.seed, a.begin, a.end, a.waiting_kmh, a.counters))


if __name__ == "__main__":
    main()
