#!/usr/bin/env python3
# Usage: drop-verneed.py ELF LIBRARY
import struct
import sys

# Removes one library's entry from an x86-64 ELF's version needs and makes
# the symbols bound to it unversioned, so a system copy of that library
# built without symbol versions loads without the loader's warning.
VERNEED, VERSYM, DYNAMIC = 0x6FFFFFFE, 0x6FFFFFFF, 6
DT_VERNEEDNUM = 0x6FFFFFFF

path, lib = sys.argv[1], sys.argv[2].encode()
data = bytearray(open(path, "rb").read())
if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
    sys.exit(path + ": not a 64-bit little-endian ELF")
shoff = struct.unpack_from("<Q", data, 0x28)[0]
shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
secs = []
for i in range(shnum):
    at = shoff + i * shentsize
    f = struct.unpack_from("<IIQQQQIIQQ", data, at)
    secs.append({"type": f[1], "offset": f[4], "size": f[5], "link": f[6],
                 "info": f[7], "entsize": f[9], "at": at})
need = next((s for s in secs if s["type"] == VERNEED), None)
versym = next((s for s in secs if s["type"] == VERSYM), None)
dynamic = next((s for s in secs if s["type"] == DYNAMIC), None)
if not need or not versym or not dynamic:
    sys.exit(0)
strtab = secs[need["link"]]["offset"]


def name(off):
    end = data.index(b"\0", strtab + off)
    return bytes(data[strtab + off:end])


entries, at = [], need["offset"]
while True:
    version, cnt, file, aux, nxt = struct.unpack_from("<HHIII", data, at)
    entries.append({"at": at, "cnt": cnt, "file": file, "aux": aux,
                    "next": nxt, "version": version})
    if not nxt:
        break
    at += nxt
hit = [i for i, e in enumerate(entries) if name(e["file"]) == lib]
if not hit:
    sys.exit(0)
i = hit[0]
gone = entries[i]
indexes, at = set(), gone["at"] + gone["aux"]
for _ in range(gone["cnt"]):
    _hash, _flags, other, _name, nxt = struct.unpack_from("<IHHII", data, at)
    indexes.add(other)
    at += nxt
# Symbols that asked for those versions become plain global ones.
for at in range(versym["offset"], versym["offset"] + versym["size"], 2):
    value = struct.unpack_from("<H", data, at)[0]
    if value & 0x7FFF in indexes:
        struct.pack_into("<H", data, at, 1)
if i > 0:
    prev = entries[i - 1]
    nxt = gone["next"] and gone["at"] + gone["next"] - prev["at"]
    struct.pack_into("<I", data, prev["at"] + 12, nxt)
else:
    # The first entry: copy the second one's header into its place.
    if len(entries) < 2:
        sys.exit(path + ": the only version need cannot be removed")
    second = entries[1]
    aux = second["at"] + second["aux"] - gone["at"]
    nxt = second["next"] and second["at"] + second["next"] - gone["at"]
    struct.pack_into("<HHIII", data, gone["at"], second["version"],
                     second["cnt"], second["file"], aux, nxt)
struct.pack_into("<I", data, need["at"] + 44, need["info"] - 1)
for at in range(dynamic["offset"], dynamic["offset"] + dynamic["size"], 16):
    tag, value = struct.unpack_from("<qQ", data, at)
    if tag == DT_VERNEEDNUM:
        struct.pack_into("<Q", data, at + 8, value - 1)
open(path, "wb").write(data)
