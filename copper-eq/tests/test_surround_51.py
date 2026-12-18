"""5.1 surround: the channel model, the six-channel chain, devices and UI."""

from __future__ import annotations

import dataclasses
import math
import time
import wave

import numpy as np
import pytest

from copper_eq.audio.meter import channel_levels
from copper_eq.audio.test_tone import TestToneGenerator as PinkNoiseTone
from copper_eq.dsp import biquad, filter_chain
from copper_eq.dsp.biquad import highpass, lowpass
from copper_eq.dsp.devices import (
    SinkInfo,
    parse_card_profiles,
    parse_pw_dump,
    pick_stereo_profile,
    pick_surround_profile,
    profile_command,
)
from copper_eq.model import (
    SURROUND_CHANNELS,
    BassManagementConfig,
    ChannelLayout,
    ChannelParams,
    EQState,
    FilterType,
    UpmixMode,
    feet_to_ms,
    metres_to_ms,
    ms_to_feet,
    ms_to_metres,
)
from copper_eq.presets import FACTORY_PRESETS, PresetManager, factory_preset
from copper_eq.settings import Settings, load_settings
from copper_eq.ui.main_window import MainWindow
from tests.fakes import FakeController


def _surround_state(**kwargs) -> EQState:
    state = EQState(channel_layout=ChannelLayout.SURROUND, **kwargs)
    return state


# --------------------------------------------------------------------------- #
# Channel layout model
# --------------------------------------------------------------------------- #
def test_canonical_order_and_layout_resolution() -> None:
    assert SURROUND_CHANNELS == ("FL", "FR", "FC", "LFE", "RL", "RR")
    stereo = EQState()
    assert stereo.channel_count() == 2
    assert stereo.graph_channels() == ("linked",)
    assert ChannelLayout.parse("5.1") is ChannelLayout.SURROUND
    assert ChannelLayout.parse("auto") is ChannelLayout.AUTO
    assert ChannelLayout.parse("nonsense") is ChannelLayout.STEREO

    auto = EQState(channel_layout=ChannelLayout.AUTO)
    assert auto.resolved_layout(2) is ChannelLayout.STEREO
    assert auto.resolved_layout(6) is ChannelLayout.SURROUND
    assert auto.resolved_layout(None) is ChannelLayout.STEREO


def test_band_target_groups_and_single_channels() -> None:
    state = _surround_state()
    band = state.add_band(freq=250.0, gain=3.0, target="CENTER")
    assert band is not None
    assert state.band_channels(band) == ("FC",)
    assert state.band_applies_to(band, "FC")
    assert not state.band_applies_to(band, "FL")

    fronts = state.add_band(freq=1000.0, target="fronts")
    assert fronts is not None and state.band_channels(fronts) == ("FL", "FR")
    surrounds = state.add_band(freq=4000.0, target="surround")
    assert surrounds is not None and state.band_channels(surrounds) == ("RL", "RR")
    everything = state.add_band(freq=60.0)
    assert everything is not None and state.band_channels(everything) == SURROUND_CHANNELS
    sub = state.add_band(freq=45.0, target="sub")
    assert sub is not None and state.band_channels(sub) == ("LFE",)

    # An unknown target falls back to every channel instead of failing.
    assert state.add_band(target="nonsense") is not None
    assert state.bands[-1].target == "ALL"


def test_per_channel_params_clamp_and_distance_helpers() -> None:
    params = ChannelParams(trim_db=40.0, delay_ms=99.0)
    assert params.trim_db == pytest.approx(12.0)
    assert params.delay_ms == pytest.approx(30.0)

    assert ms_to_metres(10.0) == pytest.approx(3.43)
    assert metres_to_ms(3.43) == pytest.approx(10.0)
    assert ms_to_feet(10.0) == pytest.approx(11.2536, rel=1e-3)
    assert feet_to_ms(11.2536) == pytest.approx(10.0, rel=1e-3)

    params.set_delay_distance(3.43, "m")
    assert params.delay_ms == pytest.approx(10.0)
    params.set_delay_distance(11.2536, "ft")
    assert params.delay_distance("ft") == pytest.approx(11.2536, rel=1e-3)


def test_mute_solo_and_trim_feed_the_auto_preamp() -> None:
    state = _surround_state()
    state.channels["FC"].trim_db = 6.0
    assert state.trim_db_for("FC") == pytest.approx(6.0)
    assert state.max_channel_boost_db() == pytest.approx(6.0)
    assert state.auto_preamp() <= -6.0 + 1e-9

    state.channels["RL"].solo = True
    assert state.channel_audible("RL")
    assert not state.channel_audible("FL")
    state.channels["RL"].mute = True
    assert not state.channel_audible("RL")

    # 2.0 ignores the surround trim entirely.
    stereo = EQState()
    stereo.channels["FC"].trim_db = 6.0
    assert stereo.trim_db_for("FC") == 0.0
    assert stereo.max_channel_boost_db() == 0.0


def test_state_round_trip_keeps_surround_and_old_presets_still_load() -> None:
    state = _surround_state(upmix=UpmixMode.PROLOGIC)
    state.add_band(freq=250.0, gain=2.0, target="LFE")
    state.channels["RR"].invert_polarity = True
    state.channels["RR"].delay_ms = 7.5
    state.bass_management = BassManagementConfig(
        enabled=True, crossover_hz=100.0, lfe_gain_db=-3.0, lfe_hpf_hz=22.0
    )
    restored = EQState.from_dict(state.to_dict())
    assert restored.channel_layout is ChannelLayout.SURROUND
    assert restored.upmix is UpmixMode.PROLOGIC
    assert restored.bands[0].target == "LFE"
    assert restored.channels["RR"].invert_polarity is True
    assert restored.channels["RR"].delay_ms == pytest.approx(7.5)
    assert restored.bass_management.enabled is True
    assert restored.bass_management.crossover_hz == pytest.approx(100.0)
    assert restored.bass_management.lfe_hpf_hz == pytest.approx(22.0)
    assert restored.trim_db_for("LFE") == pytest.approx(-3.0)

    # A preset saved before 5.1 support has none of the new keys.
    old = {
        "name": "Old",
        "bands": [{"type": "peaking", "freq": 1000.0, "gain": 2.0, "q": 1.0}],
        "preamp": -2.0,
    }
    legacy = EQState.from_dict(old)
    assert legacy.channel_layout is ChannelLayout.STEREO
    assert legacy.channel_count() == 2
    assert legacy.bands[0].target == "ALL"
    assert legacy.channels["FL"].trim_db == 0.0


# --------------------------------------------------------------------------- #
# Six-channel filter chain
# --------------------------------------------------------------------------- #
def test_surround_config_is_a_six_channel_lfe_sink() -> None:
    state = _surround_state()
    text = filter_chain.render_conf(state)
    assert "audio.channels = 6" in text
    assert "audio.position = [ FL FR FC LFE RL RR ]" in text
    assert filter_chain.validate_conf_text(text) == []

    graph = filter_chain.build_graph(state)
    assert graph.channels == 6
    assert graph.inputs == [f"xin_{name}:In" for name in SURROUND_CHANNELS]
    assert graph.outputs == [f"out_{name}:Out" for name in SURROUND_CHANNELS]
    # One limiter per speaker keeps the true-peak ceiling on every channel.
    limiters = [node for node in graph.nodes if node.label == "clamp"]
    assert len(limiters) == 6

    # 2.0 output is untouched.
    stereo_text = filter_chain.render_conf(EQState())
    assert "audio.channels = 2" in stereo_text
    assert "audio.position = [ FL FR ]" in stereo_text


def test_stereo_preamp_gain_is_unchanged() -> None:
    """The 2.0 chain keeps writing the plain preamp gain, boost included."""
    state = EQState()
    state.preamp = 6.0
    state.auto_gain = False
    graph = filter_chain.build_graph(state)
    pre = graph.node("pre")
    assert pre is not None
    assert pre.control["Gain 1"] == pytest.approx(10.0 ** (6.0 / 20.0))
    assert graph.channels == 2
    assert graph.inputs == [] and graph.outputs == []

    live = {(node, control): value for node, control, value in filter_chain.live_parameters(state)}
    assert live[("pre", "Gain 1")] == pytest.approx(10.0 ** (6.0 / 20.0))


def test_band_targets_only_build_nodes_on_their_channels() -> None:
    state = _surround_state()
    centre = state.add_band(freq=2500.0, gain=3.0, q=1.1, target="CENTER")
    assert centre is not None
    graph = filter_chain.build_graph(state)
    roles = {role for (_band_id, role) in graph.band_nodes}
    assert roles == {"FC"}
    assert graph.band_nodes[(centre.id, "FC")]

    state = _surround_state()
    state.add_band(freq=1000.0, gain=2.0, target="FRONTS")
    graph = filter_chain.build_graph(state)
    assert {role for (_bid, role) in graph.band_nodes} == {"FL", "FR"}


def test_per_channel_trim_delay_polarity_and_mute_reach_the_graph() -> None:
    state = _surround_state()
    state.channels["FC"].trim_db = -6.0
    state.channels["RL"].delay_ms = 12.0
    state.channels["RR"].invert_polarity = True
    state.channels["LFE"].mute = True
    graph = filter_chain.build_graph(state)
    pre = {role: graph.node(f"pre_{role}") for role in SURROUND_CHANNELS}
    assert pre["FC"].control["Gain 1"] == pytest.approx(10.0 ** (-6.0 / 20.0))
    assert pre["LFE"].control["Gain 1"] == pytest.approx(0.0)
    assert graph.node("dly_RL").control[filter_chain.DELAY_CONTROL] == pytest.approx(0.012)
    assert graph.node("pol_RR").control == {"Gain 1": 0.0, "Gain 2": 1.0}
    assert graph.node("pol_FL").control == {"Gain 1": 1.0, "Gain 2": 0.0}

    live = {(node, control): value for node, control, value in filter_chain.live_parameters(state)}
    assert live[("pre_LFE", "Gain 1")] == pytest.approx(0.0)
    assert live[("dly_RL", filter_chain.DELAY_CONTROL)] == pytest.approx(0.012)
    assert ("pre_RR", "Gain 1") in live


def test_bass_management_splits_with_linkwitz_riley_24() -> None:
    state = _surround_state()
    state.bass_management = BassManagementConfig(
        enabled=True, crossover_hz=100.0, lfe_gain_db=-4.0, lfe_hpf_hz=25.0
    )
    graph = filter_chain.build_graph(state)
    names = {node.name for node in graph.nodes}
    for channel in ("FL", "FR", "FC", "RL", "RR"):
        assert {f"bmhp_{channel}_1", f"bmhp_{channel}_2"} <= names
        assert {f"bmlp_{channel}_1", f"bmlp_{channel}_2"} <= names
        for stage in (1, 2):
            node = graph.node(f"bmhp_{channel}_{stage}")
            assert node.label == "bq_highpass"
            assert node.control["Freq"] == pytest.approx(100.0)
            assert node.control["Q"] == pytest.approx(filter_chain.LR4_Q, rel=1e-6)
    mixer = graph.node("bm_sum")
    assert mixer is not None and mixer.control == {
        "Gain 1": pytest.approx(0.2),
        "Gain 2": pytest.approx(0.2),
        "Gain 3": pytest.approx(0.2),
        "Gain 4": pytest.approx(0.2),
        "Gain 5": pytest.approx(0.2),
    }
    assert ("bm_sum:Out", "bm_lfe:In 2") in graph.links
    assert ("xin_LFE:Out", "bm_lfe:In 1") in graph.links
    assert {"bmh_1", "bmh_2"} <= names
    assert filter_chain.validate_conf_text(filter_chain.render_conf(state)) == []

    # The LFE trim includes the bass-management gain.
    assert state.trim_db_for("LFE") == pytest.approx(-4.0)

    off = _surround_state()
    assert filter_chain.validate_conf_text(filter_chain.render_conf(off)) == []
    assert not any(node.name.startswith("bm") for node in filter_chain.build_graph(off).nodes)


def test_linkwitz_riley_crossover_sums_flat() -> None:
    rate = 48_000
    freqs = np.geomspace(20.0, 20_000.0, 512)
    crossover = 80.0
    low = lowpass(crossover, filter_chain.LR4_Q, rate)
    high = highpass(crossover, filter_chain.LR4_Q, rate)
    low_response = low.complex_response(freqs, rate) ** 2
    high_response = high.complex_response(freqs, rate) ** 2
    total = np.abs(low_response + high_response)
    assert np.allclose(total, 1.0, atol=0.05)
    # A single 12 dB/oct section is not flat: two are needed for LR4.
    single = np.abs(
        highpass(crossover, 0.707, rate).complex_response(freqs, rate)
        + lowpass(crossover, 0.707, rate).complex_response(freqs, rate)
    )
    assert float(np.max(np.abs(single - 1.0))) > 0.1
    assert biquad.peaking(1000.0, 0.0, 1.0, rate).magnitude_db(1000.0, rate) == pytest.approx(0.0)


def test_upmix_properties_and_off_by_default() -> None:
    assert _surround_state().upmix_props() == {}
    assert EQState().upmix_props() == {}

    simple = _surround_state(upmix=UpmixMode.SIMPLE)
    props = simple.upmix_props()
    assert props["channelmix.upmix"] is True
    assert props["channelmix.upmix-method"] == "simple"
    text = filter_chain.render_conf(simple)
    for key in ("channelmix.upmix", "channelmix.lfe-cutoff", "channelmix.fc-cutoff"):
        assert key in text

    pro = _surround_state(upmix=UpmixMode.PROLOGIC)
    assert pro.upmix_props()["channelmix.upmix-method"] == "psd"


def test_live_updates_do_not_reload_but_layout_switches_do() -> None:
    first = _surround_state()
    first.add_band(freq=1000.0, gain=2.0)
    quiet = first.copy()
    quiet.bands[0].gain = -3.0
    quiet.channels["FL"].trim_db = -2.0
    quiet.channels["FL"].mute = True
    quiet.bypass = True
    quiet.bass_management.crossover_hz = 120.0
    assert filter_chain.needs_reload(first, quiet) is False

    switch = quiet.copy()
    switch.channel_layout = ChannelLayout.STEREO
    assert filter_chain.needs_reload(quiet, switch) is True

    bass = quiet.copy()
    bass.bass_management.enabled = True
    assert filter_chain.needs_reload(quiet, bass) is True

    targeted = quiet.copy()
    targeted.bands[0].target = "CENTER"
    assert filter_chain.needs_reload(quiet, targeted) is True

    upmix = quiet.copy()
    upmix.upmix = UpmixMode.SIMPLE
    assert filter_chain.needs_reload(quiet, upmix) is True


# --------------------------------------------------------------------------- #
# Devices and HDMI profiles
# --------------------------------------------------------------------------- #
def test_sink_channel_detection() -> None:
    sink = SinkInfo(
        id=1,
        name="alsa_output.hdmi",
        description="HDMI",
        priority=100,
        channels=6,
        channel_map=SURROUND_CHANNELS,
    )
    assert sink.is_surround is True
    assert sink.channel_count == 6
    plain = SinkInfo(id=2, name="usb", description="USB", priority=1, channels=2)
    assert plain.is_surround is False

    dump = [
        {
            "type": "PipeWire:Interface:Node",
            "id": 3,
            "info": {
                "props": {
                    "media.class": "Audio/Sink",
                    "node.name": "alsa_output.pci-0000_05_00.1.hdmi-stereo",
                    "audio.channels": "6",
                    "audio.position": ["FL", "FR", "FC", "LFE", "RL", "RR"],
                }
            },
        }
    ]
    parsed = parse_pw_dump(dump)
    assert len(parsed) == 1
    assert parsed[0].channel_count == 6
    assert parsed[0].is_surround is True
    assert tuple(parsed[0].channel_map) == SURROUND_CHANNELS


def test_hdmi_profile_detection_and_pick() -> None:
    text = """
Card #7
        Name: alsa_card.pci-0000_05_00.1
        Profiles:
                output:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, sources: 0)
                output:hdmi-surround: Digital Surround 5.1 (HDMI) Output (sinks: 1, sources: 0)
                output:hdmi-surround-extra1: Digital Surround 5.1 (HDMI 2) Output (sinks: 1, sources: 0)
                off: Off (sinks: 0, sources: 0)
"""
    profiles = parse_card_profiles(text)
    assert "output:hdmi-surround" in profiles
    assert pick_surround_profile(profiles) == "output:hdmi-surround"
    assert pick_stereo_profile(profiles) == "output:hdmi-stereo"
    assert pick_surround_profile(["output:hdmi-stereo"]) is None
    assert pick_stereo_profile([]) is None
    assert profile_command("alsa_card.hdmi", "output:hdmi-surround") == [
        "pactl",
        "set-card-profile",
        "alsa_card.hdmi",
        "output:hdmi-surround",
    ]
    assert parse_card_profiles("") == []


def test_settings_store_the_layout_and_upmix() -> None:
    settings = Settings.from_dict({"layout": "5.1", "upmix": "prologic_like"})
    assert settings.layout == "5.1"
    assert settings.upmix == "prologic_like"
    assert Settings.from_dict(settings.to_dict()).layout == "5.1"
    assert Settings.from_dict({"layout": "quadraphonic"}).layout == "2.0"
    assert Settings.from_dict({}).layout == "2.0"


# --------------------------------------------------------------------------- #
# Six-channel metering
# --------------------------------------------------------------------------- #
def test_six_channel_meter_parsing_and_clip_latch() -> None:
    rate = 48_000
    frames = 2048
    t = np.arange(frames) / rate
    block = np.zeros((frames, 6), dtype=np.float32)
    block[:, 0] = 0.5 * np.sin(2 * np.pi * 440.0 * t)  # FL
    block[:, 2] = 0.05 * np.sin(2 * np.pi * 300.0 * t)  # FC
    block[:, 3] = 1.5 * np.sin(2 * np.pi * 40.0 * t)  # LFE, over full scale
    rms, peak, clip = channel_levels(block)
    assert set(rms) == set(SURROUND_CHANNELS)
    assert rms["FL"] == pytest.approx(-9.03, abs=0.2)
    assert peak["FL"] == pytest.approx(-6.02, abs=0.2)
    assert clip["LFE"] is True
    assert clip["FL"] is False
    assert rms["RR"] <= -96.0

    empty_rms, _empty_peak, empty_clip = channel_levels(np.zeros((0, 6), dtype=np.float32))
    assert empty_rms["FL"] <= -96.0 and empty_clip["FL"] is False


# --------------------------------------------------------------------------- #
# Pink-noise test tone
# --------------------------------------------------------------------------- #
class _FakeProcess:
    def __init__(self) -> None:
        self.terminated = False
        self.killed = False

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.killed = True


def test_test_tone_writes_a_six_channel_wav(tmp_path) -> None:
    generator = PinkNoiseTone(tmp_dir=tmp_path, seconds=0.25)
    path = generator.build_wav("LFE")
    with wave.open(str(path), "rb") as handle:
        assert handle.getnchannels() == 6
        assert handle.getframerate() == 48_000
        assert handle.getsampwidth() == 2
        frames = handle.getnframes()
        raw = np.frombuffer(handle.readframes(frames), dtype=np.int16)
    samples = raw.reshape(-1, 6).astype(np.float64) / 32768.0
    lfe = samples[:, 3]
    others = np.delete(samples, 3, axis=1)
    assert float(np.max(np.abs(lfe))) > 0.05
    assert float(np.max(np.abs(others))) == pytest.approx(0.0, abs=1e-6)
    spectrum = np.abs(np.fft.rfft(lfe * np.hanning(len(lfe))))
    freqs = np.fft.rfftfreq(len(lfe), 1.0 / 48_000)
    inside = spectrum[(freqs >= 30.0) & (freqs <= 100.0)].sum()
    total = spectrum.sum() or 1.0
    assert inside / total > 0.7

    with pytest.raises(ValueError):
        generator.build_wav("SUB2")


def test_test_tone_play_and_stop_are_non_blocking(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("copper_eq.audio.test_tone.shutil.which", lambda name: "/usr/bin/pw-cat")
    started: list[list[str]] = []
    processes: list[_FakeProcess] = []

    def starter(argv: list[str]) -> _FakeProcess:
        started.append(list(argv))
        process = _FakeProcess()
        processes.append(process)
        return process

    generator = PinkNoiseTone(starter=starter, tmp_dir=tmp_path, seconds=0.2)
    assert generator.play("FC") is True
    assert generator.active_channel == "FC"
    assert started and "--channels=6" in started[0]
    assert any(part.startswith("--target=copper_eq.sink") for part in started[0])
    assert generator.play("RL") is True
    assert processes[0].terminated is True
    assert generator.active_channel == "RL"
    generator.stop()
    assert generator.active_channel is None
    assert processes[-1].terminated is True
    assert generator.play("nope") is False


# --------------------------------------------------------------------------- #
# Factory presets
# --------------------------------------------------------------------------- #
SURROUND_PRESETS = (
    "5.1 Cinema (Reference)",
    "5.1 Dialogue Clarity",
    "5.1 Late Night (Sub Tamed)",
    "5.1 Action / LFE Punch",
    "5.1 Gaming (Spatial Cues)",
    "5.1 Multi-Ch Music (Warm)",
)


def test_five_one_factory_presets_exist_and_are_surround() -> None:
    names = [spec.name for spec in FACTORY_PRESETS]
    for name in SURROUND_PRESETS:
        assert name in names
        preset = factory_preset(name)
        assert preset is not None
        state = preset.state
        assert state.channel_layout is ChannelLayout.SURROUND
        assert state.surround_active()
        assert state.channel_count() == 6
        assert state.bands, name
        assert preset.category == "5.1 Home Theater"
        # Safe auto-preamp: the effective gain never goes above unity.
        assert state.effective_preamp() <= 1e-9
        assert state.effective_preamp() >= -24.0


def test_five_one_preset_targets_and_trims() -> None:
    dialogue = factory_preset("5.1 Dialogue Clarity")
    assert dialogue is not None
    targets = {band.target for band in dialogue.state.bands}
    assert "CENTER" in targets
    centre = [band for band in dialogue.state.bands if band.target == "CENTER"]
    assert any(
        band.type is FilterType.HIGH_PASS and band.freq == pytest.approx(90.0)
        for band in centre
    )
    peaks = [
        (band.freq, band.gain) for band in centre if band.type is FilterType.PEAKING
    ]
    assert (pytest.approx(2200.0), pytest.approx(3.0)) in peaks

    late = factory_preset("5.1 Late Night (Sub Tamed)")
    assert late is not None
    assert late.state.channels["LFE"].trim_db == pytest.approx(-6.0)

    music = factory_preset("5.1 Multi-Ch Music (Warm)")
    assert music is not None
    assert music.state.channels["RL"].trim_db == pytest.approx(-1.5)
    assert music.state.channels["RR"].trim_db == pytest.approx(-1.5)
    assert {band.target for band in music.state.bands} == {"ALL"}

    # Every preset survives a save/load cycle used by user presets.
    for name in SURROUND_PRESETS:
        preset = factory_preset(name)
        assert preset is not None
        again = EQState.from_dict(preset.state.to_dict())
        assert again.surround_active()
        assert [band.target for band in again.bands] == [
            band.target for band in preset.state.bands
        ]


def test_library_lists_the_new_category(paths) -> None:
    manager = PresetManager(paths.preset_dir)
    rows = manager.library(category="5.1 Home Theater")
    assert sorted(row.name for row in rows) == sorted(SURROUND_PRESETS)


# --------------------------------------------------------------------------- #
# GUI smoke tests (offscreen)
# --------------------------------------------------------------------------- #
@pytest.fixture
def window(qapp, paths):
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    win.resize(1200, 800)
    yield win, controller
    win._quitting = True
    win._shutdown()


def test_surround_panel_round_trips_the_state(qapp) -> None:
    from copper_eq.ui.surround_panel import SurroundPanel

    panel = SurroundPanel()
    state = _surround_state()
    state.channels["FC"].trim_db = -3.0
    state.channels["RL"].delay_ms = 12.0
    state.bass_management = BassManagementConfig(enabled=True, crossover_hz=100.0)
    panel.load_state(state)
    assert panel.delay_unit() == "ms"

    target = _surround_state()
    panel.apply_to_state(target)
    assert target.channels["FC"].trim_db == pytest.approx(-3.0)
    assert target.channels["RL"].delay_ms == pytest.approx(12.0)
    assert target.bass_management.enabled is True
    assert target.bass_management.crossover_hz == pytest.approx(100.0)

    panel.set_levels({"FL": -6.0, "FC": -12.0, "LFE": -3.0})
    panel.set_testing("FL")
    assert panel.testing() == "FL"
    panel.set_delay_unit("ft")
    # loading a 2.0 state must not raise and must hide the speaker controls
    panel.load_state(None)


def _surround_sink(name: str = "alsa_output.test") -> SinkInfo:
    return SinkInfo(
        id=7,
        name=name,
        description="HDMI AVR",
        priority=1000,
        is_hardware=True,
        channels=6,
        channel_map=SURROUND_CHANNELS,
    )


def test_main_window_switches_between_2_and_6_channels(window) -> None:
    win, controller = window
    controller._sinks = [_surround_sink()]
    assert win.state.channel_count() == 2
    assert win.surround_panel.isHidden() is True
    two = tuple(win.spectrum_panel.channel_mode())
    # the empty tuple means the classic two-bar L/R strip
    assert two == ()

    win._set_channel_layout("5.1")
    assert win.state.channel_layout is ChannelLayout.SURROUND
    assert win.state.surround_active()
    assert win.surround_panel.isHidden() is False
    assert tuple(win.spectrum_panel.channel_mode()) == SURROUND_CHANNELS
    assert win.device_bar.layout_label().startswith("5.1")
    assert win.status_payload()["layout"] in ("5.1", "2.0", "auto")
    assert "audio.channels = 6" in controller.conf
    assert "audio.position = [ FL FR FC LFE RL RR ]" in controller.conf

    win._set_channel_layout("2.0")
    assert win.state.channel_count() == 2
    assert win.surround_panel.isHidden() is True
    assert tuple(win.spectrum_panel.channel_mode()) == ()
    assert "audio.channels = 2" in controller.conf


def test_five_one_switch_warns_on_a_two_channel_output(window) -> None:
    win, _controller = window
    win._set_channel_layout("5.1")
    assert win.state.channel_layout is ChannelLayout.STEREO
    assert win._layout is ChannelLayout.STEREO
    assert "six-channel" in win._status
    assert "alsa_output.test" in win._status
    assert win.surround_panel.isHidden() is True
    # the refused switch leaves no trace in settings
    win._save_settings()
    assert load_settings(win.paths.settings_file).layout == "2.0"


def test_surround_layout_is_saved_and_survives_a_stereo_preset(qapp, paths) -> None:
    controller = FakeController(paths)
    controller._sinks = [_surround_sink()]
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    try:
        win._set_channel_layout("5.1")
        win._save_settings()
        assert load_settings(paths.settings_file).layout == "5.1"

        # A 2.0 preset must not take the chosen 5.1 chain away.
        win._load_preset("Flat", apply=False)
        assert win.state.surround_active()
        assert win._layout is ChannelLayout.SURROUND
    finally:
        win._quitting = True
        win._shutdown()


def test_saved_surround_layout_falls_back_once_on_a_stereo_output(qapp, paths) -> None:
    controller = FakeController(paths)
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test", layout="5.1"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    try:
        win._resolve_startup_target()
        assert win.state.channel_layout is ChannelLayout.STEREO
        assert "six-channel" in win._status
        win._save_settings()
        # the 5.1 choice is kept for the next start with a 6-channel output
        assert load_settings(paths.settings_file).layout == "5.1"
    finally:
        win._quitting = True
        win._shutdown()


def test_main_window_rejects_unknown_test_channel(window) -> None:
    win, controller = window
    controller._sinks = [_surround_sink()]
    win._set_channel_layout("5.1")
    reply = win.handle_command({"command": "test_channel", "value": "XX"})
    assert reply["ok"] is False
    reply = win.handle_command({"command": "test_channel", "value": "stop"})
    assert reply["ok"] is True
    reply = win.handle_command({"command": "layout", "value": "auto"})
    assert reply["ok"] is True
    assert win.state.channel_layout is ChannelLayout.AUTO


def test_auto_layout_follows_the_sink_channel_count(qapp, paths) -> None:
    controller = FakeController(paths)
    controller._sinks = [
        SinkInfo(
            id=7,
            name="alsa_output.test",
            description="HDMI AVR",
            priority=1000,
            is_hardware=True,
            channels=6,
            channel_map=SURROUND_CHANNELS,
        )
    ]
    win = MainWindow(
        paths=paths,
        settings=Settings(target_sink="alsa_output.test", layout="auto"),
        controller=controller,
        presets=PresetManager(paths.preset_dir),
        autostart=False,
        enable_metering=False,
    )
    try:
        win._follow_sink_layout()
        assert win.state.surround_active()
        assert win.state.channel_count() == 6

        controller._sinks = [
            SinkInfo(
                id=8,
                name="alsa_output.test",
                description="USB headphones",
                priority=10,
                is_hardware=True,
                channels=2,
            )
        ]
        win._follow_sink_layout()
        assert win.state.surround_active() is False
        assert win.state.channel_count() == 2
        assert win.surround_panel.isHidden() is True
    finally:
        win._quitting = True
        win._shutdown()


def test_six_bar_meter_strip_builds_without_errors(qapp) -> None:
    from copper_eq.ui.spectrum_panel import ChannelMeterStrip

    strip = ChannelMeterStrip()
    strip.set_channels(SURROUND_CHANNELS)
    strip.set_levels(
        {"FL": -6.0, "FR": -9.0, "FC": -12.0, "LFE": -3.0, "RL": -20.0, "RR": -30.0},
        {"FL": -3.0, "FR": -6.0, "FC": -9.0, "LFE": 0.0, "RL": -15.0, "RR": -25.0},
        {"FL": False, "FR": False, "FC": False, "LFE": True, "RL": False, "RR": False},
    )
    assert strip.channels() == list(SURROUND_CHANNELS)
    assert strip.clipped_channels() == ["LFE"]
    strip.reset_clip()
    assert strip.clipped_channels() == []


def test_spectrum_frame_carries_six_channel_fields() -> None:
    from copper_eq.audio.meter import SpectrumFrame

    names = {field.name for field in dataclasses.fields(SpectrumFrame)}
    assert {"channel_names", "channel_rms_db", "channel_peak_db", "channel_clipped", "lufs_multi_db"} <= names


def test_time_budget_helper_is_cheap() -> None:
    """Rendering a 5.1 config with 32 bands must stay fast enough for the UI."""
    state = _surround_state()
    for index in range(32):
        state.add_band(freq=40.0 * 1.4**index, gain=1.0, target="ALL")
    start = time.monotonic()
    text = filter_chain.render_conf(state)
    elapsed = time.monotonic() - start
    assert "audio.channels = 6" in text
    assert elapsed < 2.0
    assert math.isfinite(state.effective_preamp())
