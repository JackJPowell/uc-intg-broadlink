"""Regression checks for the IR packets sent to Broadlink devices."""

import pytest

from ir_converter import convert_to_broadlink, nec_to_pulses, pronto_to_broadlink


def test_pronto_packet_encoding_and_padding():
    """Encode pulse ticks, little-endian length, terminator, and AES padding."""
    packet = pronto_to_broadlink("0000 006c 0001 0000 0010 0020")
    assert packet == bytes.fromhex("260002000d1b0d050000000000000000")
    assert convert_to_broadlink("0000 006c 0001 0000 0010 0020") == packet


def test_pronto_extended_pulse_encoding():
    """Long pulses use a zero marker and two big-endian timing bytes."""
    assert pronto_to_broadlink("0000 006c 0001 0000 0200 0010") == bytes.fromhex("260004000001b60d0d05000000000000")


def test_pronto_tolerates_counts_and_drops_unpaired_timing():
    """Preserve the converter's tolerant handling of captured Pronto codes."""
    expected = pronto_to_broadlink("0000 006c 0001 0000 0010 0020")
    assert pronto_to_broadlink("0000 006c 0000 001a 0010 0020 0030") == expected


@pytest.mark.parametrize("code", ["", "000", "0000 006c", "0100 006c 0001 0000 0010 0020"])
def test_pronto_rejects_invalid_input(code):
    with pytest.raises(ValueError):
        pronto_to_broadlink(code)


def test_nec_bit_order_and_repeat_frame():
    """Decode numeric fields and append the requested NEC repeat frame."""
    assert nec_to_pulses("3;0x1;2;1") == [
        8960,
        4480,
        560,
        560,
        560,
        1680,
        560,
        90640,
        8960,
        2240,
        560,
        96240,
    ]
    assert nec_to_pulses("3;0x1;2;0", lsb_first=True)[:6] == [8960, 4480, 560, 1680, 560, 560]


@pytest.mark.parametrize("code", ["3;0x1;two;0", "3;0x1;2;repeat", "4;0x1;2;0", "3;0x1;2"])
def test_nec_rejects_invalid_fields(code):
    with pytest.raises(ValueError, match="Invalid code string"):
        nec_to_pulses(code)
