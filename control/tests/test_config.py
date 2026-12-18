import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from airband_control.config import Channel, Config, Device, default_config, on_airband_grid
from airband_control.generator import (
    Secrets,
    mounts,
    render_engine_conf,
    render_icecast_xml,
    restart_key,
)
from airband_control.planner import centre_for, plan
from airband_control.store import KEEP_VERSIONS, Store

GOLDEN = Path(__file__).parent / "golden"
SECRETS = Secrets("source-secret", "admin-secret", "relay-secret")


def channel(mhz: float, label: str = "A", **kwargs: object) -> Channel:
    return Channel(freq_hz=round(mhz * 1e6), label=label, **kwargs)


def multichannel() -> Config:
    channels = [
        channel(119.7, "Tower", squelch_snr_db=6),
        channel(121.5, "Emergency", mute=True),
        channel(121.725, "Ground"),
    ]
    return Config(devices=[Device(serial="00000001", correction_ppm=52, channels=channels)])


def golden(name: str, text: str) -> None:
    path = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(text)
    assert text == path.read_text()


def test_multichannel_golden() -> None:
    golden("multichannel.conf", render_engine_conf(multichannel(), SECRETS))


def test_windows_golden() -> None:
    golden("windows.conf", render_engine_conf(default_config(), SECRETS))


def test_icecast_golden() -> None:
    golden("icecast.xml", render_icecast_xml(multichannel(), SECRETS))


def test_gain_snaps_to_tuner_step() -> None:
    assert Device(gain_db=30, channels=[channel(119.7)]).gain_db == 29.7


@pytest.mark.parametrize(
    "bad",
    [
        {"channels": [channel(119.7), channel(119.7)]},
        {"channels": []},
        {"channels": [channel(119.7)], "fft_size": 1000},
    ],
)
def test_invalid_devices_are_rejected(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Device(**bad)


@pytest.mark.parametrize("label", ['a"; x = "', "line\nbreak", "back\\slash"])
def test_labels_cannot_break_out_of_the_config(label: str) -> None:
    with pytest.raises(ValidationError):
        channel(119.7, label)


def test_raster() -> None:
    assert on_airband_grid(119_700_000)
    assert on_airband_grid(118_008_333)
    assert not on_airband_grid(119_701_000)


def test_centre_avoids_channels_and_keeps_them_in_the_window() -> None:
    freqs = [119_700_000, 120_700_000, 121_700_000]
    centre = centre_for(freqs, 2_560_000)
    assert centre is not None
    assert all(50_000 <= abs(f - centre) <= 1_152_000 for f in freqs)


def test_default_preset_needs_four_windows() -> None:
    chosen = plan(default_config().devices[0])
    assert [[f / 1e6 for f in w.freqs] for w in chosen.windows] == [
        [119.7, 121.5, 121.725],
        [123.1, 124.375],
        [125.825],
        [132.65],
    ]
    for window in chosen.windows:
        assert all(50_000 <= abs(f - window.centre_hz) <= 1_152_000 for f in window.freqs)


def test_one_window_needs_no_scanning() -> None:
    chosen = plan(multichannel().devices[0])
    assert len(chosen.windows) == 1 and not chosen.warnings


def test_continuous_broadcast_warns_only_when_scanning() -> None:
    wide = plan(Device(channels=[channel(118.375, "ATIS"), channel(132.65)]))
    assert any("continuous broadcast" in w for w in wide.warnings)


def test_mounts_do_not_depend_on_mute() -> None:
    assert [m.label for m in mounts(multichannel())] == [
        "Follow activity",
        "Tower",
        "Emergency",
        "Ground",
    ]


def test_only_cold_changes_restart_the_engine() -> None:
    before = restart_key(multichannel(), SECRETS)
    hot = multichannel()
    hot.devices[0].gain_db, hot.devices[0].correction_ppm = 40.2, -3
    hot.devices[0].channels[0].mute = True
    hot.devices[0].channels[0].squelch_snr_db = 12
    hot.devices[0].channels[0].bandwidth = "narrow"
    assert restart_key(hot, SECRETS) == before
    assert "bandwidth = 6000;" in render_engine_conf(hot, SECRETS)
    cold = multichannel()
    cold.devices[0].channels[0].label = "Twr"
    assert restart_key(cold, SECRETS) != before


def test_store_history_and_rollback(tmp_path: Path) -> None:
    store = Store(tmp_path / "data", tmp_path / "run")
    first = store.load()
    changed = first.model_copy(deep=True)
    changed.devices[0].gain_db = 40.2
    store.save(changed)
    assert store.load().devices[0].gain_db == 40.2
    assert store.version(store.history()[0]).devices[0].gain_db == first.devices[0].gain_db
    store.save(changed)  # nothing new, so no version
    assert len(store.history()) == 1
    for i in range(KEEP_VERSIONS + 5):
        changed.devices[0].correction_ppm = i
        store.save(changed)
    assert len(store.history()) == KEEP_VERSIONS


def test_secrets_are_random_and_private(tmp_path: Path) -> None:
    a = Store(tmp_path / "a", tmp_path / "ra").secrets()
    b = Store(tmp_path / "b", tmp_path / "rb").secrets()
    assert a.source_password != b.source_password
    assert (tmp_path / "a" / "secrets.json").stat().st_mode & 0o777 == 0o600


def test_version_1_moves_only_untouched_timings_to_the_new_defaults() -> None:
    old = default_config().model_dump()
    old["version"] = 1
    device = old["devices"][0]
    device["window_dwell_s"] = 2.0
    device["auto"].update(settle_s=3, measure_s=20, clip_hold_s=3, cooldown_s=10, recover_s=1200)
    upgraded = Config.model_validate(old)
    auto = upgraded.devices[0].auto
    assert upgraded.version == 2
    assert (auto.settle_s, auto.measure_s, auto.clip_hold_s, auto.cooldown_s) == (2, 8, 1, 5)
    assert auto.recover_s == 1200  # chosen by hand, so kept
    assert upgraded.devices[0].window_dwell_s == 1.0
    assert old["version"] == 1 and old["devices"][0]["auto"]["settle_s"] == 3  # input untouched
