import os
import random

import pytest
from boards_cable import Cable

from cabinguard.boards.link import (
    MAX_PACKET,
    Board,
    Decoder,
    Fault,
    Info,
    Msg,
    PortError,
    Refused,
    SerialPort,
    ecu_key_check,
    encode,
    sensor_key_check,
)


def packets_of_every_size():
    rng = random.Random(3)
    for size in range(1, MAX_PACKET + 1):
        yield bytes(size)
        yield bytes(rng.randrange(1, 256) for _ in range(size))
        yield bytes(rng.choice((0, 0, 7)) for _ in range(size))
        yield rng.randbytes(size)


def test_every_packet_survives_the_wire_and_carries_no_zero_inside():
    decoder = Decoder()
    for packet in packets_of_every_size():
        wire = encode(packet)
        assert wire[0] == 0 and wire[-1] == 0 and 0 not in wire[1:-1]
        assert len(wire) <= len(packet) + 6
        assert decoder.feed(wire) == [packet]
    assert decoder.dropped == 0


def test_known_encoding_matches_the_firmware():
    # HELLO: type 0x01, CRC-16/CCITT-FALSE of 01 is F1D1. Checked against sal_link.c.
    assert encode(bytes([Msg.HELLO])) == bytes.fromhex("00 04 01 f1 d1 00")
    assert encode(b"\x05\x00\x00") == bytes.fromhex("00 02 05 01 03 27 6c 00")


@pytest.mark.parametrize("packet", [b"", bytes(MAX_PACKET + 1)])
def test_empty_and_oversized_packets_are_refused(packet):
    with pytest.raises(ValueError):
        encode(packet)


def test_packets_arrive_whole_however_the_bytes_are_split():
    packets = [b"\x81" + bytes(range(14)), b"\x85\x00\x00\x00\x00", b"\x01"]
    wire = b"".join(encode(p) for p in packets)
    decoder = Decoder()
    got = []
    for i in range(len(wire)):
        got += decoder.feed(wire[i:i + 1])
    assert got == packets


def test_garbage_is_dropped_and_the_next_packet_still_arrives():
    decoder = Decoder()
    good = b"\x84" + bytes(22)
    wire = encode(good)
    assert decoder.feed(b"ets Jun  8 2016 00:22:57\r\nrst:0x1 (POWERON_RESET)\r\n" + wire) == [good]
    assert decoder.dropped == 1
    assert decoder.feed(wire[:5] + wire[6:] + wire) == [good]  # one byte lost in the first
    flipped = bytearray(wire)
    flipped[4] ^= 0x10
    assert decoder.feed(bytes(flipped) + wire) == [good]
    # A packet that lost its closing zero is still closed by the next one's opening zero.
    assert decoder.feed(wire[:-1] + wire) == [good, good]
    assert decoder.feed(wire[1:-1] + wire[1:]) == []  # both zeros lost: the two are one, dropped
    assert decoder.dropped == 4


def test_a_run_without_end_is_bounded_and_dropped():
    decoder = Decoder()
    for _ in range(100):
        assert decoder.feed(b"\x55" * 10_000) == []
    assert len(decoder._buf) <= MAX_PACKET + 4
    assert decoder.dropped == 0  # still inside the run
    good = b"\x01"
    assert decoder.feed(encode(good)) == [good]  # the packet's opening zero ends the run
    assert decoder.dropped == 1


def test_random_bytes_never_raise_and_rarely_pass():
    rng = random.Random(5)
    decoder = Decoder()
    passed = sum(len(decoder.feed(rng.randbytes(4096))) for _ in range(200))
    assert passed < 20  # a 16-bit CRC: about one random frame in 65 000


def test_info_is_parsed_and_validated():
    body = bytes([1, 1, 0b011]) + b"\xaa\xbb\xcc" + bytes([0, 7, 0, 3, 0, 4, 0, 3])
    info = Info.parse(body)
    assert (info.board, info.provisioned, info.running, info.boot_held) == (
        Board.ECU, True, True, False)
    assert (info.key_check, info.ack_trip, info.status_trip, info.request_trip) == (
        b"\xaa\xbb\xcc", 7, 3, 4)
    assert (info.fault, info.refused) == (Fault.NONE, Refused.OLD_TRIP)
    for bad in (body[:-1], body + b"\x00", b"\x02" + body[1:], body[:1] + b"\x09" + body[2:],
                body[:2] + b"\x08" + body[3:], body[:12] + b"\x09" + body[13:],
                body[:13] + b"\x63"):
        with pytest.raises(ValueError):
            Info.parse(bad)


def test_key_check_values_differ_by_key_and_reveal_three_bytes():
    a, b = bytes(range(16)), bytes(range(1, 17))
    assert len(ecu_key_check(a)) == 3 and ecu_key_check(a) != ecu_key_check(b)
    assert len(sensor_key_check(a * 2)) == 3 and sensor_key_check(a * 2) != sensor_key_check(b * 2)
    # The values sal_cmac / sal_hmac_sha256 give for the label "salus-kcv".
    assert ecu_key_check(bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")).hex() == "17dc61"
    assert sensor_key_check(bytes(range(32))).hex() == "12e87f"


def test_port_carries_packets_both_ways_without_waiting():
    cable = Cable()
    port = cable.open()
    assert port.read() == b""  # nothing there: returns at once
    assert port.send(b"\x01")
    assert cable.packets() == [b"\x01"]
    cable.send(b"\x85\x01\x19\x01\x00")
    cable.settle()
    assert Decoder().feed(port.read()) == [b"\x85\x01\x19\x01\x00"]
    port.close()
    assert port.closed
    with pytest.raises(PortError):
        port.read()
    cable.close()


def test_port_does_not_echo_or_translate_bytes():
    cable = Cable()
    port = cable.open()
    cable.write(b"\r\n\x03\x11\x13\x7f\xff")
    cable.settle()
    assert port.read() == b"\r\n\x03\x11\x13\x7f\xff"
    assert cable.read() == b""  # nothing came back
    cable.close()


def test_a_port_that_takes_nothing_does_not_block_or_grow():
    cable = Cable()
    port = cable.open()
    results = [port.send(b"\x04" + bytes(100)) for _ in range(2000)]  # nobody reads the far end
    assert results[0] and not results[-1]
    assert port.tx_dropped == results.count(False) > 0
    assert len(port._backlog) <= 4096
    cable.close()


def test_unplugging_raises_a_port_error_once_and_closes():
    cable = Cable()
    port = cable.open()
    cable.unplug()
    with pytest.raises(PortError):
        for _ in range(10):
            port.read()
            port.send(b"\x01")
    assert port.closed


def test_only_a_serial_device_is_opened(tmp_path):
    plain = tmp_path / "not-a-port"
    plain.write_bytes(b"")
    with pytest.raises(PortError, match="not a serial port"):
        SerialPort.open(str(plain))
    with pytest.raises(PortError, match="cannot open"):
        SerialPort.open(str(tmp_path / "missing"))
    assert plain.read_bytes() == b""


def test_a_port_is_opened_for_one_process_only():
    cable = Cable()
    port = cable.open()
    with pytest.raises(PortError):
        cable.open()  # a second bridge on the same board would split the byte stream
    port.close()
    cable.open().close()
    os.close(cable.far)
