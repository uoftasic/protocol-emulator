# SPDX-License-Identifier: Apache-2.0
"""firmware/common/pem_net.c against frames made and checked here. No simulator: python test_net.py libpem.so"""

import ctypes
import random
import struct
import sys

lib = ctypes.CDLL(sys.argv[1])
lib.pem_net_reply.restype = ctypes.c_size_t
MAC, IP = bytes.fromhex("0250454d0001"), bytes([169, 254, 77, 2])
PEER_MAC, PEER_IP = bytes.fromhex("0a1b2c3d4e5f"), bytes([169, 254, 23, 141])
HOST = MAC + IP
rng = random.Random(1)


def reply(frame):
    buf = (ctypes.c_uint8 * 1519)(*frame.ljust(60, b"\0"))
    n = lib.pem_net_reply(HOST, buf, ctypes.c_size_t(max(len(frame), 60)))
    return bytes(buf[:n])


def checksum(data):
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f">{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def ipv4(src, dst, proto, body, flags=0x4000):
    head = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(body), rng.randrange(65536), flags, 64, proto, 0, src, dst)
    return head[:10] + struct.pack(">H", checksum(head)) + head[12:] + body


def udp(src, dst, sport, dport, data):
    head = struct.pack(">HHHH", sport, dport, 8 + len(data), 0)
    total = checksum(src + dst + struct.pack(">BBH", 0, 17, 8 + len(data)) + head + data) or 0xFFFF
    return head[:6] + struct.pack(">H", total) + data


def icmp(kind, rest):
    return struct.pack(">BBH", kind, 0, checksum(bytes([kind, 0, 0, 0]) + rest)) + rest


def frame(dst, packet, kind=0x0800):
    return dst + PEER_MAC + struct.pack(">H", kind) + packet


arp = struct.pack(">HHBBH", 1, 0x0800, 6, 4, 1) + PEER_MAC + PEER_IP + bytes(6)
want = PEER_MAC + MAC + bytes.fromhex("0806") + struct.pack(">HHBBH", 1, 0x0800, 6, 4, 2) + MAC + IP + PEER_MAC + PEER_IP
assert reply(frame(b"\xff" * 6, arp + IP, 0x0806)) == want, "ARP"
assert reply(frame(b"\xff" * 6, arp + PEER_IP, 0x0806)) == b"", "ARP for another host"

for size in (*range(0, 40), 1472, *(rng.randrange(1473) for _ in range(3000))):
    rest = rng.randbytes(4 + size)
    got = reply(frame(MAC, ipv4(PEER_IP, IP, 1, icmp(8, rest))))
    packet = got[14:]
    assert got[:14] == PEER_MAC + MAC + b"\x08\x00" and packet[12:20] == IP + PEER_IP, "ping: addresses"
    assert checksum(packet[:20]) == 0 and checksum(packet[20:]) == 0, "ping: checksum"
    assert packet[20:22] == b"\0\0" and packet[24:] == rest, "ping: content"

    data = rng.randbytes(size)
    got = reply(frame(MAC, ipv4(PEER_IP, IP, 17, udp(PEER_IP, IP, 50000, 7, data))))
    packet = got[14:]
    assert got[:14] == PEER_MAC + MAC + b"\x08\x00" and packet[12:20] == IP + PEER_IP, "UDP: addresses"
    assert checksum(packet[:20]) == 0 and packet[20:] == udp(IP, PEER_IP, 7, 50000, data), "UDP"

ping = ipv4(PEER_IP, IP, 1, icmp(8, bytes(20)))
for name, silent in {
    "another MAC": frame(b"\xff" * 6, ping),
    "another IP": frame(MAC, ipv4(PEER_IP, PEER_IP, 1, icmp(8, bytes(20)))),
    "fragment": frame(MAC, ipv4(PEER_IP, IP, 1, icmp(8, bytes(20)), 0x2000)),
    "ping reply": frame(MAC, ipv4(PEER_IP, IP, 1, icmp(0, bytes(20)))),
    "another port": frame(MAC, ipv4(PEER_IP, IP, 17, udp(PEER_IP, IP, 50000, 9, b"x"))),
    "echo to echo": frame(MAC, ipv4(PEER_IP, IP, 17, udp(PEER_IP, IP, 7, 7, b"x"))),
    "TCP": frame(MAC, ipv4(PEER_IP, IP, 6, bytes(20))),
    "length field too long": frame(MAC, ping[:2] + b"\x05\xdc" + ping[4:]),
    "length field too short": frame(MAC, ping[:2] + b"\0\x15" + ping[4:]),
    "IPv6": frame(MAC, bytes(60), 0x86DD),
}.items():
    assert reply(silent) == b"", f"answered: {name}"
print("NET ARP, ping and UDP echo answers are right, everything else is ignored")
