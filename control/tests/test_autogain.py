"""Auto gain against the simulator's gain and clipping model, in simulated time."""

import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "engine-sim"))

from airband_sim import model  # noqa: E402

from airband_control.autogain import (  # noqa: E402
    Guard,
    Point,
    Result,
    Sweep,
    SweepError,
    analyse,
)
from airband_control.config import AutoGain, default_config  # noqa: E402
from airband_control.generator import render_channels_json  # noqa: E402

GAINS = list(model.GAINS_DB)
# Slope 0.8 is where amplified front-end noise is four times the quantisation noise.
TRUE_KNEE = 10 * math.log10(4 * model.QUANT_POWER / model.FRONTEND_POWER)


def receiver(seed: int) -> model.Receiver:
    import json

    return model.Receiver.from_channel_list(
        json.loads(render_channels_json(default_config())), seed=seed
    )


def run_sweep(sim: model.Receiver, settings: AutoGain) -> Sweep:
    gains = [g for g in GAINS if settings.sweep_min_db <= g <= settings.sweep_max_db]
    sweep = Sweep(gains, 29.7, settings)
    sim.devices[0].gain_db = sweep.target
    ts = 0.0
    while sweep.result is None:
        ts += 0.5
        gain = sweep.feed(sim.step(ts, 0.5)[-1], 0)
        if gain is not None:
            sim.devices[0].gain_db = gain
    return sweep


def steps_apart(a: float, b: float) -> int:
    return abs(GAINS.index(a) - GAINS.index(b))


@pytest.mark.parametrize("seed", range(10))
def test_chooses_within_one_step_of_the_optimum(seed: int) -> None:
    result = run_sweep(receiver(seed), AutoGain()).result
    assert result and result.method == "fit"
    assert result.knee_db == pytest.approx(TRUE_KNEE, abs=1.5)
    # 25.4 dB is the highest step that keeps 3 dB of headroom in the model.
    assert steps_apart(result.chosen_db, 25.4) <= 1
    assert not result.limited


def analysed(peak_at_30: float, settings: AutoGain | None = None) -> Result:
    points = [Point(g, model.noise_floor_dbfs(g), min(0, peak_at_30 + g - 29.7), 0) for g in GAINS]
    return analyse(points, settings or AutoGain())


def test_weak_signals_leave_the_margin_above_the_knee() -> None:
    result = analysed(-12)
    assert result.chosen_db == result.candidate_db == 28.0


def test_strong_signals_are_reported_as_range_limited() -> None:
    result = analysed(8)
    assert result.limited and result.chosen_db < TRUE_KNEE
    assert "Dynamic-range limited" in result.summary


def test_poor_fit_falls_back_to_the_slope_rule() -> None:
    # A step in the middle of the curve, which no quantisation-plus-noise model matches.
    floor = [-40.0 if g < 20 else -34 + (g - 20) for g in GAINS]
    result = analyse([Point(g, f, -20, 0) for g, f in zip(GAINS, floor, strict=True)], AutoGain())
    assert result.method == "slope" and result.knee_db is not None


def test_flat_floor_has_no_knee() -> None:
    result = analyse([Point(g, -36, -20, 0) for g in GAINS], AutoGain())
    assert result.knee_db is None and result.chosen_db == GAINS[-1]


def test_sweep_fails_if_the_gain_is_never_applied() -> None:
    sweep = Sweep(GAINS, 29.7, AutoGain())
    sim = receiver(1)
    with pytest.raises(SweepError):
        for tick in range(30):
            sweep.feed(sim.step(tick, 1)[-1], 0)


def guard_run(
    guard: Guard,
    start: float,
    seconds: float,
    gain: float,
    peak: float,
    clip: float = 0,
    candidate: float = 28.0,
) -> list[tuple[float, float, str]]:
    changes, ts = [], start
    while ts < start + seconds:
        reading = {"tuner_gain_db": gain, "peak_dbfs": peak + 0.0, "clip_ratio": clip}
        step = guard.feed(reading, ts, candidate, GAINS, AutoGain())
        if step:
            changes.append((ts, *step))
            peak += step[0] - gain
            gain = step[0]
        ts += 0.5
    return changes


def test_guard_steps_down_on_overload_with_a_cooldown() -> None:
    changes = guard_run(Guard(), 0, 12, 40.2, 0.0, clip=0.01)
    assert [c[1] for c in changes] == [38.6, 37.2, 36.4]
    assert changes[0][0] <= AutoGain().clip_hold_s + 0.5  # quick to act
    assert changes[1][0] - changes[0][0] >= AutoGain().cooldown_s


def test_guard_ignores_a_brief_peak() -> None:
    guard = Guard()
    assert not guard_run(guard, 0, 0.5, 29.7, 0.0)
    assert not guard_run(guard, 0.5, 30, 29.7, -10)


def test_guard_recovers_one_step_at_a_time_up_to_the_candidate() -> None:
    changes = guard_run(Guard(), 0, 4000, 22.9, -15)
    assert [c[1] for c in changes] == [25.4, 28.0]
    assert changes[0][0] >= AutoGain().recover_s


def test_guard_does_not_climb_into_overload() -> None:
    assert not guard_run(Guard(), 0, 4000, 22.9, -4)


def test_a_reference_broadcast_decides_by_signal_to_noise() -> None:
    settings = AutoGain(reference_hz=118_375_000)
    rows = [(12.5, 4.0), (19.7, 9.0), (25.4, 12.6), (29.7, 13.0), (36.4, 13.1)]
    points = [Point(g, -40.0, -10.0, 0.0, snr) for g, snr in rows]
    result = analyse(points, settings)
    assert (result.method, result.chosen_db) == ("snr", 25.4)


def test_an_unheard_reference_falls_back_to_the_noise_floor() -> None:
    settings = AutoGain(reference_hz=118_375_000)
    points = [Point(g, -40.0 + g / 2, -10.0, 0.0, 0.5) for g in (19.7, 25.4, 29.7)]
    result = analyse(points, settings)
    assert result.method != "snr"
    assert "not heard" in result.summary
