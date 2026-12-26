"""Random edits to the octets of a message, and packets that carry them."""

import struct
from random import Random


def damaged(whole: bytes, random: Random, start: int = 8) -> bytes:
    """One to three edits from `start` on. Behind the header the length field is made to fit."""
    data = bytearray(whole)
    for _ in range(random.randint(1, 3)):
        at = random.randint(start, len(data))
        match random.randrange(3):
            case 0:
                data[at : at + 1] = random.randbytes(1)
            case 1:
                data[at:at] = random.randbytes(random.randint(1, 4))
            case 2:
                del data[at : at + random.randint(1, 80)]
    if start >= 8:
        data[4:6] = len(data).to_bytes(2)
    return bytes(data)


def write_pcap(path, packets):
    """Raw IPv4 packets with a TCP header each. A packet is (source port, sequence, payload)."""
    file = bytearray(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 101))
    for port, sequence, payload in packets:
        tcp = struct.pack(">HHIIBBHHH", port, 61179, sequence, 0, 5 << 4, 0x18, 65535, 0, 0)
        length = 20 + len(tcp) + len(payload)
        hosts = bytes([10, 0, 0, 1, 10, 0, 0, 2])
        ip = struct.pack(">BBHHHBBH8s", 0x45, 0, length, 0, 0, 64, 6, 0, hosts)
        file += struct.pack("<IIII", 0, 0, length, length) + ip + tcp + payload
    path.write_bytes(file)
