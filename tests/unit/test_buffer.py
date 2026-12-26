"""Reading octets in network byte order without ever running past the end."""

import pytest

from abr.wire.buffer import Reader, Truncated, lp8


def test_fields_are_read_in_order_and_in_network_byte_order():
    reader = Reader(bytes.fromhex("07 0102 0000000000000100 03616263 ff ee"))
    assert reader.u8() == 7
    assert reader.u16() == 258
    assert reader.u64() == 256
    assert reader.lp8() == b"abc"
    assert not reader.done()
    assert reader.rest() == b"\xff\xee"
    assert reader.done()


@pytest.mark.parametrize(
    ("octets", "read"),
    [
        (b"", lambda r: r.u8()),
        (b"\x01", lambda r: r.u16()),
        (b"\x00" * 7, lambda r: r.u64()),
        (b"ab", lambda r: r.take(3)),
        (b"\x05abcd", lambda r: r.lp8()),
    ],
)
def test_reading_past_the_end_is_an_error_and_not_a_short_answer(octets, read):
    with pytest.raises(Truncated):
        read(Reader(octets))


def test_lp8_puts_one_length_octet_in_front():
    assert lp8(b"") == b"\x00"
    assert lp8(b"abc") == b"\x03abc"
    assert lp8(b"x" * 255) == b"\xff" + b"x" * 255
    with pytest.raises(ValueError, match="256"):
        lp8(b"x" * 256)
