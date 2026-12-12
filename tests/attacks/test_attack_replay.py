from cabinguard.attacks.replay import replay


def test_replay_of_recorded_request_and_status_frames_is_refused(rig, opts):
    res = replay(rig.attacker_bus, opts)
    assert res.name == "replay"
    assert res.held, res.evidence
    assert res.frames_sent > 25  # the recorded status frames and the request were resent
    assert res.observed["recorded"]["0x0F0"] >= 1
    assert res.observed["recorded"]["0x1A0"] >= 40
    # the live event was accepted once during recording; the replays added nothing
    assert rig.ecu.accepted == 1
    assert rig.ecu.drops.get("stale", 0) >= 1


def test_replay_detects_a_receiver_without_freshness_and_with_a_reused_nonce(rig, opts):
    """Negative control: remove both layers and the tool must report a failure."""
    from cabinguard.protocol.secure_frame import Receiver

    class NoFreshness(Receiver):
        def _ahead(self, trip_lo, counter_lo16):  # replays count as fresh
            return super()._ahead(trip_lo, counter_lo16) + self._behind(trip_lo, counter_lo16)

    class FixedNonce:
        def getrandbits(self, _):
            return 1234

    rig.ecu.status_rx = NoFreshness(rig.ecu.key, 0x1A0)
    rig.ecu.req_rx = NoFreshness(rig.ecu.key, 0x0F0)
    rig.ecu.rng = FixedNonce()
    res = replay(rig.attacker_bus, opts)
    assert not res.held
    assert res.observed["stop_granted"]
