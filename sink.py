#!/usr/bin/env python3
"""
sink.py -- v2, packet-capture based. Earlier UDP-delivery-based version
depended on routing/namespace internals specific to this free5GC deployment
that proved unreliable (packets confirmed leaving via upfgtp but never
arriving in a separate netns, even with rp_filter disabled and forwarding
enabled). Since packets reliably transit upfgtp -- confirmed repeatedly via
tcpdump -- this sniffs them directly there instead of requiring delivery to
succeed anywhere. Also arguably more representative: this is the exact
point where the UPF enforcer's tc/HTB shaping happens.

Requires root (raw socket). Run in the ROOT namespace, same as
smf_upf_enforcer.py -- no ip netns exec needed.

Usage:
  sudo python3 sink.py --iface upfgtp --port 6000
"""
import argparse
import csv
import os
import socket
import struct
import threading
import time
from collections import defaultdict

THROUGHPUT_CSV = "throughput_log.csv"
_csv_lock = threading.Lock()

lock = threading.Lock()
byte_counts = defaultdict(int)
pkt_counts = defaultdict(int)


def _log_throughput(ts, ip, port, mbps, pkts):
    is_new = not os.path.exists(THROUGHPUT_CSV)
    with _csv_lock, open(THROUGHPUT_CSV, "a", newline="") as f:
        w = csv.writer(f)
        if is_new:
            w.writerow(["timestamp", "source_ip", "source_port", "mbps", "pkts"])
        w.writerow([ts, ip, port, mbps, pkts])


def reporter(interval):
    while True:
        time.sleep(interval)
        ts = time.time()
        with lock:
            if not byte_counts:
                print("[sink] (no traffic in the last window)")
            for src, nbytes in sorted(byte_counts.items()):
                mbps = (nbytes * 8) / interval / 1_000_000
                print(f"[sink] {src[0]:>15}:{src[1]:<5}  {mbps:6.2f} Mbps  ({pkt_counts[src]} pkts)")
                _log_throughput(ts, src[0], src[1], mbps, pkt_counts[src])
            byte_counts.clear()
            pkt_counts.clear()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iface", default="upfgtp")
    parser.add_argument("--port", type=int, default=6000)
    parser.add_argument("--interval", type=float, default=2.0)
    args = parser.parse_args()

    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(3))
    sock.bind((args.iface, 0))
    print(f"[sink] sniffing UDP/{args.port} on {args.iface} (packet-capture mode, no delivery required)")

    threading.Thread(target=reporter, args=(args.interval,), daemon=True).start()

    while True:
        raw, _ = sock.recvfrom(65535)
        # upfgtp is "link-type RAW (Raw IP)" per tcpdump -- no Ethernet
        # header, the capture starts directly at the IP header.
        if len(raw) < 20:
            continue
        version_ihl = raw[0]
        if (version_ihl >> 4) != 4:
            continue
        ihl = (version_ihl & 0x0F) * 4
        if raw[9] != 17:  # not UDP
            continue
        src_ip = socket.inet_ntoa(raw[12:16])
        if len(raw) < ihl + 8:
            continue
        src_port, dst_port = struct.unpack("!HH", raw[ihl:ihl + 4])
        if dst_port != args.port:
            continue
        with lock:
            byte_counts[(src_ip, src_port)] += len(raw)
            pkt_counts[(src_ip, src_port)] += 1


if __name__ == "__main__":
    main()
