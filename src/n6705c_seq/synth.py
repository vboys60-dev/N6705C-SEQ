"""Compile List segments into shared constant-dwell waveforms."""

from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import asdict, dataclass

from n6705c.core.arb import ArbSpec, ConstantDwellArb
from n6705c.core.arb.models import (
    CDWELL_DWELL_GRANULARITY,
    CDWELL_DWELL_MAX,
    CDWELL_DWELL_MIN,
    CDWELL_MAX_POINTS,
)
from n6705c.core.function import ChannelFunction

from . import listplan
from .listplan import FIELDS, TIMES, ChannelList, ListPlan, Segment

WARN_PTS_PER_PERIOD = 20
BLOCK_PTS_PER_PERIOD = 10
WARN_PTS_PER_EDGE = 10
DISCONTINUITY_V = 1e-3


@dataclass
class SegmentInfo:
    """Requested and quantized segment timing."""

    points: int
    requested: float
    actual: float


@dataclass
class Compiled:
    """Shared timing, per-channel samples, and diagnostics."""

    dwell: float
    n_points: int
    levels: dict[int, list[float]]
    delay_points: dict[int, int]
    pad_points: dict[int, int]
    segments: dict[int, list[SegmentInfo]]
    warnings: list[str]
    errors: list[str]


def base_duration(seg: Segment) -> float:
    """Return the duration of one segment repetition."""
    if seg.shape in ("sine", "triangle"):
        return 1 / seg.params["frequency"]
    return sum(seg.params[key] for key in FIELDS[seg.shape] if key in TIMES and key != "tau")


def value(seg: Segment, u: float) -> float:
    """Evaluate an ideal segment at local time u."""
    p = seg.params
    if seg.shape in ("sine", "triangle"):
        s = math.sin(2 * math.pi * p["frequency"] * u + p["phase"] * math.pi / 180)
        return p["offset"] + p["amplitude"] * (s if seg.shape == "sine" else 2 / math.pi * math.asin(s))
    if seg.shape == "trapezoid":
        lo, hi = p["offset"], p["offset"] + p["amplitude"]

        def level(frac):
            raw = lo + p["amplitude"] * min(max(frac, 0.0), 1.0)
            return min(max(raw, min(lo, hi)), max(lo, hi))

        if p["start_time"] > 0 and u <= p["start_time"]:
            return lo
        u -= p["start_time"]
        if p["up_time"] > 0 and u <= p["up_time"]:
            return level(u / p["up_time"])
        u -= p["up_time"]
        if p["high_time"] > 0 and u <= p["high_time"]:
            return hi
        u -= p["high_time"]
        if p["down_time"] > 0 and u <= p["down_time"]:
            return level(1.0 - u / p["down_time"])
        if p["down_time"] > 0 or p["end_time"] > 0:
            return lo
        return hi if p["up_time"] > 0 or p["high_time"] > 0 else lo
    if seg.shape == "step" and p["end_time"] == 0 and u >= p["delay"]:
        return p["end"]
    if u <= p["delay"]:
        return p["start"]
    u -= p["delay"]
    if seg.shape == "step":
        return p["end"]
    if seg.shape == "ramp":
        if p["ramp_time"] > 0 and u <= p["ramp_time"]:
            return p["start"] + (p["end"] - p["start"]) * u / p["ramp_time"]
        return p["end"]
    if seg.shape == "staircase":
        if p["stair_time"] > 0 and u <= p["stair_time"]:
            x = math.ceil(u / p["stair_time"] * p["n_steps"]) / p["n_steps"]
            return p["start"] + (p["end"] - p["start"]) * x
        return p["end"]
    if seg.shape == "exponential":
        return p["end"] + (p["start"] - p["end"]) * math.exp(-min(u, p["exp_time"]) / p["tau"])
    raise ValueError("shape must be a valid waveform")


def channel_duration(ch: ChannelList) -> float:
    """Return delay plus all expanded segment durations."""
    return ch.delay + sum(base_duration(seg) * seg.repeat for seg in ch.segments)


def _point_counts(ch: ChannelList, dwell: float) -> tuple[int, list[int]]:
    """Return delay points and unclamped segment points; each segment occupies at least one."""
    cum_ideal = ch.delay
    cum_pts = delay = round(ch.delay / dwell)
    counts = []
    for seg in ch.segments:
        cum_ideal += base_duration(seg) * seg.repeat
        counts.append(round(cum_ideal / dwell) - cum_pts)
        cum_pts += max(1, counts[-1])
    return delay, counts


def auto_dwell(plan: ListPlan) -> float:
    """Choose a near-smallest grid interval fitting the synthesized points."""
    live = [ch for ch in plan.channels if ch.enabled and ch.segments]
    period = max((channel_duration(ch) for ch in live), default=0.0)
    steps = math.ceil(max(CDWELL_DWELL_MIN, period / CDWELL_MAX_POINTS) / CDWELL_DWELL_GRANULARITY)
    top = math.floor(CDWELL_DWELL_MAX / CDWELL_DWELL_GRANULARITY)

    def fits(s: int) -> bool:
        for ch in live:
            delay, counts = _point_counts(ch, s * CDWELL_DWELL_GRANULARITY)
            if delay + sum(max(1, n) for n in counts) > CDWELL_MAX_POINTS:
                return False
        return True

    # More segments than points can never fit, so leave that to the point-budget error.
    if any(len(ch.segments) > CDWELL_MAX_POINTS for ch in live) or (steps <= top and fits(steps)):
        return steps * CDWELL_DWELL_GRANULARITY
    if not fits(top):  # unsolvable: return an out-of-range dwell for compile_plan to report
        return max(steps, top + 1) * CDWELL_DWELL_GRANULARITY
    # Point counts never increase with dwell. round() can fit top even when steps > top.
    low = min(steps, top)
    low += bisect_left(range(low, top), True, key=fits)
    return low * CDWELL_DWELL_GRANULARITY


def _check_segment(seg: Segment, dwell: float, where: str, c: Compiled) -> None:
    if seg.shape in ("sine", "triangle"):
        points = 1 / (seg.params["frequency"] * dwell)
        if points < BLOCK_PTS_PER_PERIOD:
            c.errors.append(f"{where}: {points:g} points per period, fewer than {BLOCK_PTS_PER_PERIOD}")
        elif points < WARN_PTS_PER_PERIOD:
            c.warnings.append(f"{where}: {points:g} points per period, fewer than {WARN_PTS_PER_PERIOD}")
    for key in ("ramp_time", "up_time", "down_time", "tau"):
        edge = seg.params.get(key, 0)
        if edge > 0 and edge / dwell < WARN_PTS_PER_EDGE:
            c.warnings.append(f"{where}: {key} has fewer than {WARN_PTS_PER_EDGE} points; edge may be too coarse")


def _validate(plan: ListPlan, c: Compiled) -> None:
    try:
        listplan.parse_plan(asdict(plan))
    except ValueError as exc:
        c.errors.append(str(exc))


def compile_plan(plan: ListPlan) -> Compiled:
    """Compile without raising; errors prevent execution."""
    c = Compiled(0.0, 0, {}, {}, {}, {}, [], [])
    try:
        _validate(plan, c)
        if c.errors:
            return c
        live = [ch for ch in plan.channels if ch.enabled and ch.segments]
        if not live:
            c.errors.append("no enabled channel with segments")
            return c
        for ch in live:
            for i, seg in enumerate(ch.segments, start=1):
                if base_duration(seg) == 0:
                    c.errors.append(f"CH{ch.channel} segment {i}: segment duration must be > 0")
        if c.errors:
            return c
        if plan.dwell is None:
            c.dwell = auto_dwell(plan)
        else:
            steps = round(plan.dwell / CDWELL_DWELL_GRANULARITY)
            if plan.dwell <= CDWELL_DWELL_MAX:  # never round a legal value past the maximum
                steps = min(steps, math.floor(CDWELL_DWELL_MAX / CDWELL_DWELL_GRANULARITY))
            c.dwell = steps * CDWELL_DWELL_GRANULARITY
        if not CDWELL_DWELL_MIN <= c.dwell <= CDWELL_DWELL_MAX:
            c.errors.append(f"dwell must be in {CDWELL_DWELL_MIN:g}..{CDWELL_DWELL_MAX:g} s")
            return c

        for ch in live:
            c.delay_points[ch.channel], counts = _point_counts(ch, c.dwell)
            cum_pts = c.delay_points[ch.channel]
            info = c.segments[ch.channel] = []
            for i, (seg, n) in enumerate(zip(ch.segments, counts), start=1):
                where = f"CH{ch.channel} segment {i}"
                want = base_duration(seg) * seg.repeat
                if n < 1:
                    n = 1
                    c.warnings.append(f"{where}: rounds to 0 points, kept 1 point")
                info.append(SegmentInfo(n, want, n * c.dwell))
                cum_pts += n
                _check_segment(seg, c.dwell, where, c)
                if i > 1:
                    previous = ch.segments[i - 2]
                    jump = abs(value(previous, base_duration(previous)) - value(seg, 0))
                    if jump > DISCONTINUITY_V:
                        c.warnings.append(f"{where}: seam jump {jump:g} V between segments")
                if seg.repeat > 1 and abs(value(seg, base_duration(seg)) - value(seg, 0)) > DISCONTINUITY_V:
                    c.warnings.append(f"{where}: repeat seam jump within segment exceeds {DISCONTINUITY_V:g} V")
            c.n_points = max(c.n_points, cum_pts)
        for ch in live:
            length = c.delay_points[ch.channel] + sum(s.points for s in c.segments[ch.channel])
            c.pad_points[ch.channel] = c.n_points - length
        if c.n_points > CDWELL_MAX_POINTS:
            c.errors.append(f"{c.n_points:,} points exceed {CDWELL_MAX_POINTS:,}; increase dwell")
            return c

        for ch in live:
            pts = [value(ch.segments[0], 0)] * c.delay_points[ch.channel]
            for seg, info in zip(ch.segments, c.segments[ch.channel]):
                T = base_duration(seg)
                for k in range(info.points):
                    if k == info.points - 1:
                        pts.append(value(seg, T))
                        continue
                    # Rounded-up tails hold the endpoint instead of starting another repeat.
                    tau = min((k + 1) * c.dwell, info.requested)
                    u = tau - T * (math.ceil(tau / T) - 1)
                    if tau == info.requested or min(abs(u), abs(T - u)) <= 2 * math.ulp(tau):
                        u = T
                    pts.append(value(seg, u))
            pts.extend([pts[-1]] * c.pad_points[ch.channel])
            c.levels[ch.channel] = pts
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError) as exc:
        c.errors.append(f"plan: cannot synthesize; check parameters ({exc})")
    return c


def to_functions(plan: ListPlan, c: Compiled) -> list[ChannelFunction]:
    """Convert an executable compilation into core functions."""
    if c.errors:
        raise ValueError("; ".join(c.errors))
    return [
        ChannelFunction(
            channel=ch.channel, voltage=value(ch.segments[0], 0),
            current=ch.current_limit or 0.0, output_on=True, arb_enabled=True, delay=0.0, sense=ch.sense,
            spec=ArbSpec(
                channel=ch.channel,
                waveform=ConstantDwellArb(levels=c.levels[ch.channel], dwell=c.dwell),
                count=plan.repeat, terminate_last=True,
            ),
        )
        for ch in plan.channels if ch.enabled and ch.segments
    ]
