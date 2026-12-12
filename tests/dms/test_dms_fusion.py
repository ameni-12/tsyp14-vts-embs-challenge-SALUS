"""Fusion: the evidence store, Layer A (whether) and Layer B (why)."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cabinguard.dms.fusion import (
    FAMILY_WEIGHTS,
    MIN_QUALITY,
    STALE_S,
    TRIGGER_FAMILIES,
    EvidenceStore,
    fuse,
)
from cabinguard.protocol.ids import (
    FAMILY_THRESHOLD,
    LAYER_A_THRESHOLD,
    EventClass,
    Family,
)
from cabinguard.protocol.interfaces import Evidence, Hint

NOW = 100.0
C, M, V, R = Family.CARDIAC, Family.MOTION, Family.VEHICLE, Family.RESPONSIVENESS


def ev(family: Family, score: float, sqi: float = 1.0, hint: Hint = Hint.NONE, *,
       t: float = NOW, source: str | None = None) -> Evidence:
    return Evidence(family, source or family.name.lower(), t, score, sqi, hint)


def test_weights_are_equal_because_the_paper_gives_none():
    assert set(FAMILY_WEIGHTS) == set(Family)
    assert len(set(FAMILY_WEIGHTS.values())) == 1


def test_nothing_known_is_not_an_emergency():
    decision = fuse([], NOW)
    assert decision.score == 0.0
    assert not decision.triggered
    assert decision.healthy == frozenset()
    assert decision.event_class is EventClass.C0_NORMAL


def test_two_firing_families_trigger():
    decision = fuse([ev(C, 0.9), ev(M, 0.8)], NOW)
    assert decision.triggered
    assert decision.firing == {C, M}
    assert decision.score == pytest.approx(0.85)
    assert decision.confidence_pct == 85


def test_a_single_firing_family_does_not_trigger():
    decision = fuse([ev(C, 1.0)], NOW)
    assert decision.firing == {C}
    assert decision.score == 1.0
    assert not decision.triggered


def test_a_single_firing_family_among_calm_ones_does_not_trigger():
    assert not fuse([ev(C, 1.0), ev(M, 0.1), ev(V, 0.1)], NOW).triggered


def test_family_fires_exactly_at_its_threshold():
    assert fuse([ev(C, FAMILY_THRESHOLD), ev(M, FAMILY_THRESHOLD)], NOW).triggered
    below = fuse([ev(C, FAMILY_THRESHOLD - 0.01), ev(M, 0.9)], NOW)
    assert below.firing == {M}
    assert not below.triggered


def test_overall_score_must_reach_the_layer_a_threshold():
    below = fuse([ev(C, 0.6), ev(M, 0.6), ev(V, 0.0)], NOW)
    assert below.firing == {C, M}
    assert below.score == pytest.approx(0.4)
    assert not below.triggered
    at = fuse([ev(C, 0.75), ev(M, 0.6), ev(V, 0.0)], NOW)
    assert at.score == LAYER_A_THRESHOLD
    assert at.triggered


def test_sources_in_a_family_are_weighted_by_quality():
    decision = fuse([ev(C, 1.0, 0.5, source="ppg"), ev(C, 0.0, 1.0, source="ecg")], NOW)
    assert decision.families[C].score == pytest.approx(1 / 3)
    assert decision.families[C].quality == 1.0
    assert not decision.families[C].fired


def test_families_are_weighted_by_quality_in_the_overall_score():
    decision = fuse([ev(C, 1.0, 1.0), ev(M, 1.0, 0.5), ev(V, 0.0, 1.0)], NOW)
    assert decision.score == pytest.approx(1.5 / 2.5)


def test_low_quality_source_is_left_out_entirely():
    decision = fuse([ev(C, 1.0, MIN_QUALITY - 0.01), ev(M, 1.0), ev(V, 0.0)], NOW)
    assert C not in decision.healthy
    assert not decision.families[C].fired
    assert decision.families[C].quality == 0.0
    assert decision.score == pytest.approx(0.5)
    assert not decision.triggered


def test_quality_exactly_at_the_minimum_is_adequate():
    assert fuse([ev(C, 1.0, MIN_QUALITY), ev(M, 1.0)], NOW).triggered


def test_alarming_scores_with_no_signal_quality_are_never_an_emergency():
    decision = fuse([ev(f, 1.0, 0.0, Hint.PULSE_LOSS) for f in Family], NOW)
    assert decision.score == 0.0
    assert not decision.triggered
    assert decision.event_class is EventClass.C0_NORMAL


def test_evidence_counts_up_to_two_seconds_old():
    assert fuse([ev(C, 1.0, t=NOW - STALE_S), ev(M, 1.0)], NOW).triggered


def test_evidence_older_than_two_seconds_counts_as_quality_zero():
    decision = fuse([ev(C, 1.0, t=NOW - STALE_S - 0.01), ev(M, 1.0)], NOW)
    assert decision.families[C].quality == 0.0
    assert C not in decision.healthy
    assert not decision.triggered


def test_responsiveness_alone_never_triggers():
    decision = fuse([ev(R, 1.0, hint=Hint.NO_RESPONSE)], NOW)
    assert decision.firing == {R}
    assert not decision.triggered


def test_responsiveness_does_not_stand_in_for_a_second_sensor_family():
    assert R not in TRIGGER_FAMILIES
    decision = fuse([ev(R, 1.0, hint=Hint.NO_RESPONSE), ev(M, 1.0)], NOW)
    assert decision.firing == {R, M}
    assert not decision.triggered
    assert decision.healthy_count == 1


def test_responsiveness_adds_to_the_score_of_a_real_trigger():
    without = fuse([ev(C, 0.7), ev(M, 0.7)], NOW)
    with_no_response = fuse([ev(C, 0.7), ev(M, 0.7), ev(R, 1.0, hint=Hint.NO_RESPONSE)], NOW)
    assert with_no_response.triggered
    assert with_no_response.score > without.score


def test_healthy_count_covers_only_families_that_can_trigger():
    decision = fuse([ev(C, 0.0), ev(M, 0.0), ev(V, 0.0), ev(R, 0.0)], NOW)
    assert decision.healthy == set(Family)
    assert decision.healthy_count == 3


@pytest.mark.parametrize(("evidence", "expected"), [
    ([ev(C, 0.9, hint=Hint.PULSE_LOSS), ev(M, 0.8, hint=Hint.COLLAPSE)], EventClass.C1_CARDIAC),
    ([ev(M, 0.9, hint=Hint.RHYTHMIC_MOTION), ev(V, 0.8, hint=Hint.NO_DRIVER_INPUT)],
     EventClass.C2_SEIZURE),
    ([ev(C, 0.9, hint=Hint.PULSE_LOSS), ev(M, 0.9, hint=Hint.RHYTHMIC_MOTION)],
     EventClass.C3_UNCERTAIN),
    ([ev(M, 0.9, hint=Hint.COLLAPSE), ev(V, 0.8, hint=Hint.NO_DRIVER_INPUT)],
     EventClass.C3_UNCERTAIN),
    ([ev(C, 0.1, hint=Hint.PULSE_LOSS), ev(M, 0.1)], EventClass.C0_NORMAL),
])
def test_layer_b_maps_hints_to_a_class(evidence, expected):
    assert fuse(evidence, NOW).event_class is expected


def test_layer_b_ignores_hints_from_evidence_that_is_not_firing():
    evidence = [ev(C, 0.3, hint=Hint.PULSE_LOSS), ev(M, 0.9, hint=Hint.RHYTHMIC_MOTION),
                ev(V, 0.9, hint=Hint.NO_DRIVER_INPUT)]
    assert fuse(evidence, NOW).event_class is EventClass.C2_SEIZURE


def test_response_time_is_the_latest_fresh_response():
    evidence = [ev(R, 0.0, hint=Hint.RESPONDED, t=NOW - 1.0, source="phone-button"),
                ev(R, 0.0, hint=Hint.RESPONDED, t=NOW - 0.5, source="wheel-button")]
    assert fuse(evidence, NOW).response_t == NOW - 0.5


def test_stale_response_is_forgotten():
    assert fuse([ev(R, 0.0, hint=Hint.RESPONDED, t=NOW - 3.0)], NOW).response_t is None
    assert fuse([ev(C, 0.0)], NOW).response_t is None


def test_lost_sensor_names_the_source_that_went_quiet():
    decision = fuse([ev(M, 0.2, t=NOW - 5.0, source="webcam"), ev(C, 0.1), ev(V, 0.1)], NOW)
    assert decision.lost_sensor == "webcam"
    assert fuse([ev(C, 0.1), ev(M, 0.1), ev(V, 0.1)], NOW).lost_sensor is None


def test_lost_sensor_falls_back_to_the_family_name():
    assert fuse([ev(M, 0.1), ev(V, 0.1)], NOW).lost_sensor == "cardiac"


# --- the store -----------------------------------------------------------------------------

class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_store_keeps_the_latest_evidence_per_source():
    store = EvidenceStore(Clock())
    store.put(ev(C, 0.1, t=NOW - 1.0, source="ppg"))
    store.put(ev(C, 0.9, t=NOW, source="ppg"))
    store.put(ev(C, 0.5, t=NOW - 0.5, source="ppg"))  # arrives late: the newer reading stays
    store.put(ev(M, 0.2, source="webcam"))
    assert sorted(e.score for e in store.latest()) == [0.2, 0.9]


def test_store_separates_same_named_sources_of_different_families():
    store = EvidenceStore(Clock())
    store.put(ev(C, 0.9, source="phone"))
    store.put(ev(M, 0.8, source="phone"))
    assert store.decide().triggered


def test_store_ages_evidence_with_its_clock():
    clock = Clock()
    store = EvidenceStore(clock)
    store.put(ev(C, 0.9))
    store.put(ev(M, 0.9))
    assert store.decide().triggered
    clock.t = NOW + STALE_S + 0.01
    assert not store.decide().triggered
    assert store.decide().healthy == frozenset()


def test_store_clamps_a_timestamp_from_the_future():
    clock = Clock()
    store = EvidenceStore(clock)
    store.put(ev(C, 0.9, t=NOW + 3600.0))
    assert store.latest()[0].t == NOW
    clock.t = NOW + STALE_S + 0.01
    assert C not in store.decide().healthy


@pytest.mark.parametrize("bad_t", [math.nan, math.inf, -math.inf])
def test_store_rejects_a_non_finite_timestamp(bad_t):
    with pytest.raises(ValueError):
        EvidenceStore(Clock()).put(ev(C, 0.9, t=bad_t))


def test_store_rejects_what_is_not_evidence():
    with pytest.raises(TypeError):
        EvidenceStore(Clock()).put({"family": 0, "score": 1.0})


def test_store_bounds_the_number_of_sources():
    store = EvidenceStore(Clock(), max_sources=2)
    store.put(ev(C, 0.1, source="a"))
    store.put(ev(C, 0.1, source="b"))
    store.put(ev(C, 0.2, source="a"))
    with pytest.raises(ValueError):
        store.put(ev(C, 0.1, source="c"))


# --- properties ----------------------------------------------------------------------------

unit = st.floats(min_value=0.0, max_value=1.0, allow_nan=False)
hints = st.sampled_from(list(Hint))
any_age = st.floats(min_value=0.0, max_value=5.0)


@st.composite
def evidence_lists(draw, families, sqi=unit, age=any_age):
    items = []
    for i in range(draw(st.integers(min_value=0, max_value=8))):
        family = draw(st.sampled_from(families))
        items.append(Evidence(family, f"s{i}", NOW - draw(age), draw(unit), draw(sqi), draw(hints)))
    return items


@given(st.sampled_from(sorted(TRIGGER_FAMILIES)).flatmap(lambda f: evidence_lists([f, R])))
def test_one_sensor_family_can_never_trigger_whatever_it_reports(evidence):
    assert not fuse(evidence, NOW).triggered


@given(evidence_lists(list(Family), sqi=st.floats(min_value=0.0, max_value=MIN_QUALITY - 0.001)))
def test_low_quality_evidence_can_never_trigger(evidence):
    decision = fuse(evidence, NOW)
    assert not decision.triggered
    assert decision.score == 0.0


@given(evidence_lists(list(Family), age=st.floats(min_value=STALE_S + 0.001, max_value=60.0)))
def test_stale_evidence_can_never_trigger(evidence):
    assert not fuse(evidence, NOW).triggered


@given(evidence_lists(list(Family)))
def test_a_trigger_always_has_two_firing_sensor_families(evidence):
    decision = fuse(evidence, NOW)
    assert 0.0 <= decision.score <= 1.0
    if decision.triggered:
        assert len(decision.firing & TRIGGER_FAMILIES) >= 2
        assert decision.score >= LAYER_A_THRESHOLD
        assert decision.event_class is not EventClass.C0_NORMAL
    else:
        assert decision.event_class is EventClass.C0_NORMAL
