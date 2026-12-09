#!/usr/bin/env python3
"""
MZ3 30 TFT v607 (v2.5.15) Firmware Patcher: On-Screen "彩蛋功能" Toggle
- Base firmware: MZ3_30_TFT_v607_stock.bin (MD5 e146b6c6096ed86ad1c2d69d6eef7f83,
  SHA-256 3b5a729d2f7977b278bd0588fa9f93934cd593255ccc00df68ff369f127c4034)
- Inserts setting menu item "彩蛋功能" (item_id=9) at position #3 (0-based index 2) on A7 LVGL UI
- Description text: "开启后可以解锁某些彩蛋功能"
- Syncs bidirectionally with DIS[0xFE] (0x5A01=ON / 0x5A00=OFF) via AP <-> DIS UART (0x91/0x93)
- Uses existing unused AP exchanged-data property hash 0x11223355 ("test1", idx 61)
- Relocates setting_items[] from 0x380efff0 (8-slot limit) to 0x3836cd80 (reserved before heap)
- Produces a safe 3-partition OTA package (nuttx_ap.bin + matched nuttx_a7.bin +
  nuttx_a7_psram_xip.bin, leaving nuttx_ota.bin Recovery untouched).
"""

import argparse
import hashlib
import io
import pathlib
import struct
import zipfile

# ---------- TEA (Ninebot blueEncrypt) ----------
DEFAULT_KEY = bytes([
    0xFE, 0x80, 0x1C, 0xB2,
    0xD1, 0xEF, 0x41, 0xA6,
    0xA4, 0x17, 0x31, 0xF5,
    0xA0, 0x68, 0x24, 0xF0,
])
DELTA = 0x9E3779B9
ROUNDS = 32
MASK32 = 0xFFFFFFFF

def tea_checksum(data: bytes) -> int:
    s = 0
    for off in range(0, len(data), 4):
        s = (s + struct.unpack_from("<I", data, off)[0]) & MASK32
    folded = ((s >> 16) & 0xFFFF) | ((s & 0xFFFF) << 16)
    return (~folded) & MASK32

def tea_update_key(key: list[int]) -> list[int]:
    out = []
    for idx in range(4):
        val = key[idx]
        upd = 0
        for b in range(4):
            src = (val >> (b * 8)) & 0xFF
            upd |= ((src + idx * 4 + b) & 0xFF) << (b * 8)
        out.append(upd)
    return out

def tea_decrypt(data: bytes) -> bytes:
    assert len(data) > 0 and len(data) % 8 == 0
    out = bytearray(len(data))
    key = list(struct.unpack("<4I", DEFAULT_KEY))
    prev0 = prev1 = processed = 0
    for off in range(0, len(data), 8):
        if processed == 1024:
            key = tea_update_key(key)
            processed = 0
        y, z = struct.unpack_from("<2I", data, off)
        oy, oz = y, z
        s = (DELTA * ROUNDS) & MASK32
        for _ in range(ROUNDS):
            z = (z - ((((y << 4) + key[2]) & MASK32) ^ ((y + s) & MASK32) ^ (((y >> 5) + key[3]) & MASK32))) & MASK32
            y = (y - ((((z << 4) + key[0]) & MASK32) ^ ((z + s) & MASK32) ^ (((z >> 5) + key[1]) & MASK32))) & MASK32
            s = (s - DELTA) & MASK32
        struct.pack_into("<2I", out, off, y ^ prev0, z ^ prev1)
        prev0, prev1 = oy, oz
        processed += 8
    expected = struct.unpack_from("<I", out, len(out) - 4)[0]
    actual = tea_checksum(bytes(out[:-4]))
    assert expected == actual, f"TEA checksum mismatch: {expected:#x} != {actual:#x}"
    return bytes(out[:-4])

def tea_encrypt(plain: bytes) -> bytes:
    aligned = (len(plain) + 3) & ~3
    if (aligned & 7) == 0:
        aligned += 4
    padded = bytearray(plain)
    padded.extend(b"\x00" * (aligned - len(plain)))
    chk = tea_checksum(bytes(padded))
    padded.extend(struct.pack("<I", chk))
    assert len(padded) % 8 == 0
    out = bytearray(len(padded))
    key = list(struct.unpack("<4I", DEFAULT_KEY))
    prev0 = prev1 = processed = 0
    for off in range(0, len(padded), 8):
        if processed == 1024:
            key = tea_update_key(key)
            processed = 0
        y = struct.unpack_from("<I", padded, off)[0] ^ prev0
        z = struct.unpack_from("<I", padded, off + 4)[0] ^ prev1
        s = 0
        for _ in range(ROUNDS):
            s = (s + DELTA) & MASK32
            y = (y + ((((z << 4) + key[0]) & MASK32) ^ ((z + s) & MASK32) ^ (((z >> 5) + key[1]) & MASK32))) & MASK32
            z = (z + ((((y << 4) + key[2]) & MASK32) ^ ((y + s) & MASK32) ^ (((y >> 5) + key[3]) & MASK32))) & MASK32
        struct.pack_into("<2I", out, off, y, z)
        prev0, prev1 = y, z
        processed += 8
    return bytes(out)

# ---------- Minimal Thumb-2 Assembler ----------
def enc_bl(src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    assert -(1 << 24) <= off < (1 << 24) and (off & 1) == 0, f"BL out of range: {src:#x}->{dst:#x}"
    if off < 0: off += (1 << 25)
    S = (off >> 24) & 1
    I1 = (off >> 23) & 1
    I2 = (off >> 22) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    J1 = (~I1 ^ S) & 1
    J2 = (~I2 ^ S) & 1
    return struct.pack("<HH", 0xF000 | (S << 10) | imm10, 0xD000 | (J1 << 13) | (J2 << 11) | imm11)

def enc_b_w(src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    assert -(1 << 24) <= off < (1 << 24) and (off & 1) == 0, f"B.W out of range: {src:#x}->{dst:#x}"
    if off < 0: off += (1 << 25)
    S = (off >> 24) & 1
    I1 = (off >> 23) & 1
    I2 = (off >> 22) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    J1 = (~I1 ^ S) & 1
    J2 = (~I2 ^ S) & 1
    return struct.pack("<HH", 0xF000 | (S << 10) | imm10, 0x9000 | (J1 << 13) | (J2 << 11) | imm11)

COND = {"eq": 0, "ne": 1, "cs": 2, "hs": 2, "cc": 3, "lo": 3, "mi": 4, "pl": 5, "hi": 8, "ls": 9, "ge": 10, "lt": 11, "gt": 12, "le": 13}

def enc_bcc_w(cond: str, src: int, dst: int) -> bytes:
    # T3 encoding: ±1 MB range!
    off = dst - (src + 4)
    if -(1 << 20) <= off < (1 << 20) and (off & 1) == 0:
        if off < 0: off += (1 << 21)
        S = (off >> 20) & 1
        J2 = (off >> 19) & 1
        J1 = (off >> 18) & 1
        imm6 = (off >> 12) & 0x3F
        imm11 = (off >> 1) & 0x7FF
        c = COND[cond]
        return struct.pack("<HH", 0xF000 | (S << 10) | (c << 6) | imm6, 0x8000 | (J1 << 13) | (J2 << 11) | imm11)
    raise ValueError(f"B{cond}.W out of ±1MB range ({src:#x} -> {dst:#x}, diff={off:#x}); use inverted short branch + b.w!")

def enc_bcc_n(cond: str, src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    assert -256 <= off <= 254 and (off & 1) == 0
    return struct.pack("<H", 0xD000 | (COND[cond] << 8) | ((off >> 1) & 0xFF))

def enc_b_n(src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    assert -2048 <= off <= 2046 and (off & 1) == 0
    return struct.pack("<H", 0xE000 | ((off >> 1) & 0x7FF))

def enc_cbz(nz: bool, rn: int, src: int, dst: int) -> bytes:
    off = dst - (src + 4)
    assert 0 <= off <= 126 and (off & 1) == 0 and 0 <= rn <= 7
    i = (off >> 6) & 1
    imm5 = (off >> 1) & 0x1F
    return struct.pack("<H", (0xB900 if nz else 0xB100) | (i << 9) | (imm5 << 3) | rn)

def enc_ldr_lit_w(rt: int, src: int, lit_va: int) -> bytes:
    pc_aligned = (src + 4) & ~3
    diff = lit_va - pc_aligned
    U = 1 if diff >= 0 else 0
    imm12 = abs(diff)
    assert imm12 < 4096
    return struct.pack("<HH", 0xF85F | (U << 7), (rt << 12) | imm12)

def enc_movw(rd: int, imm16: int) -> bytes:
    imm4 = (imm16 >> 12) & 0xF
    i = (imm16 >> 11) & 1
    imm3 = (imm16 >> 8) & 7
    imm8 = imm16 & 0xFF
    return struct.pack("<HH", 0xF240 | (i << 10) | imm4, (imm3 << 12) | (rd << 8) | imm8)

def enc_push(regs: list[int], lr: bool = False) -> bytes:
    mask = 0
    for r in regs:
        assert 0 <= r <= 7
        mask |= (1 << r)
    return struct.pack("<H", 0xB400 | (0x100 if lr else 0) | mask)

def enc_pop(regs: list[int], pc: bool = False) -> bytes:
    mask = 0
    for r in regs:
        assert 0 <= r <= 7
        mask |= (1 << r)
    return struct.pack("<H", 0xBC00 | (0x100 if pc else 0) | mask)

def enc_movs(rd: int, imm8: int) -> bytes:
    return struct.pack("<H", 0x2000 | (rd << 8) | (imm8 & 0xFF))

def enc_cmp_imm(rn: int, imm8: int) -> bytes:
    return struct.pack("<H", 0x2800 | (rn << 8) | (imm8 & 0xFF))

def enc_cmp_reg(rn: int, rm: int) -> bytes:
    return struct.pack("<H", 0x4280 | (rm << 3) | rn)

def enc_mov_reg(rd: int, rm: int) -> bytes:
    return struct.pack("<H", 0x4600 | ((rd & 8) << 4) | (rm << 3) | (rd & 7))

def enc_adds_imm3(rd: int, rn: int, imm3: int) -> bytes:
    return struct.pack("<H", 0x1C00 | (imm3 << 6) | (rn << 3) | rd)

def enc_adds_imm8(rdn: int, imm8: int) -> bytes:
    return struct.pack("<H", 0x3000 | (rdn << 8) | imm8)

def enc_subs_imm8(rdn: int, imm8: int) -> bytes:
    return struct.pack("<H", 0x3800 | (rdn << 8) | imm8)

def enc_ldr_imm(rt: int, rn: int, imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 124
    return struct.pack("<H", 0x6800 | ((imm >> 2) << 6) | (rn << 3) | rt)

def enc_str_imm(rt: int, rn: int, imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 124
    return struct.pack("<H", 0x6000 | ((imm >> 2) << 6) | (rn << 3) | rt)

def enc_strb_imm(rt: int, rn: int, imm: int) -> bytes:
    assert 0 <= imm <= 31
    return struct.pack("<H", 0x7000 | (imm << 6) | (rn << 3) | rt)

def enc_strh_imm(rt: int, rn: int, imm: int) -> bytes:
    assert (imm & 1) == 0 and 0 <= imm <= 62
    return struct.pack("<H", 0x8000 | ((imm >> 1) << 6) | (rn << 3) | rt)

def enc_ldrh_imm(rt: int, rn: int, imm: int) -> bytes:
    assert (imm & 1) == 0 and 0 <= imm <= 62
    return struct.pack("<H", 0x8800 | ((imm >> 1) << 6) | (rn << 3) | rt)

def enc_str_sp(rt: int, imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 1020
    return struct.pack("<H", 0x9000 | (rt << 8) | (imm >> 2))

def enc_strd_imm(rt: int, rt2: int, rn: int, imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 1020
    return struct.pack("<HH", 0xE9C0 | rn, (rt << 12) | (rt2 << 8) | (imm >> 2))

def enc_sub_sp(imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 508
    return struct.pack("<H", 0xB080 | (imm >> 2))

def enc_add_sp(imm: int) -> bytes:
    assert (imm & 3) == 0 and 0 <= imm <= 508
    return struct.pack("<H", 0xB000 | (imm >> 2))

def enc_add_w_imm(rd: int, rn: int, imm8: int) -> bytes:
    return struct.pack("<HH", 0xF100 | rn, (rd << 8) | imm8)

def enc_mla(rd: int, rn: int, rm: int, ra: int) -> bytes:
    return struct.pack("<HH", 0xFB00 | rn, (ra << 12) | (rd << 8) | rm)

def enc_uxtb(rd: int, rm: int) -> bytes:
    if rd <= 7 and rm <= 7:
        return struct.pack("<H", 0xB2C0 | (rm << 3) | rd)
    return struct.pack("<HH", 0xFA5F, 0xF080 | (rd << 8) | rm)

def enc_blx(rm: int) -> bytes:
    return struct.pack("<H", 0x4780 | (rm << 3))

def enc_bx(rm: int) -> bytes:
    return struct.pack("<H", 0x4700 | (rm << 3))

def enc_orr_imm(rd: int, rn: int, imm8: int) -> bytes:
    return struct.pack("<HH", 0xF040 | rn, (rd << 8) | imm8)

def enc_it(firstcond: str, mask_str: str = "") -> bytes:
    c = COND[firstcond]
    c0 = c & 1
    bits = []
    for ch in mask_str:
        bits.append(c0 if ch == "t" else (c0 ^ 1))
    bits.append(1)
    while len(bits) < 4:
        bits.append(0)
    mask = (bits[0] << 3) | (bits[1] << 2) | (bits[2] << 1) | bits[3]
    return struct.pack("<H", 0xBF00 | (c << 4) | mask)

class Assembler:
    """Two-pass mini Thumb-2 assembler with literal pool and labels."""
    def __init__(self, base_va: int):
        self.base_va = base_va
        self.ops = []
        self.labels = {}
        self.lits = {}
        self.data_blobs = []

    def label(self, name: str):
        self.ops.append(("label", name))

    def raw(self, b: bytes):
        self.ops.append(("raw", b))

    def bl(self, target):
        self.ops.append(("bl", target))

    def b_w(self, target):
        self.ops.append(("b_w", target))

    def bcc_far(self, cond: str, target):
        # If target > ±1MB away (e.g. A7 tail cave 3.1MB from setting_list_view!), emit inverted short branch + b.w!
        self.ops.append(("bcc_far", cond, target))

    def bcc_n(self, cond: str, label_name: str):
        self.ops.append(("bcc_n", cond, label_name))

    def b_n(self, label_name: str):
        self.ops.append(("b_n", label_name))

    def cbz(self, nz: bool, rn: int, label_name: str):
        self.ops.append(("cbz", nz, rn, label_name))

    def ldr_u32(self, rt: int, val_or_label):
        self.ops.append(("ldr_u32", rt, val_or_label))

    def add_bytes(self, name: str, data: bytes):
        self.data_blobs.append((name, data))

    def _inv_cond(self, c: str) -> str:
        inv = {"eq": "ne", "ne": "eq", "ls": "hi", "hi": "ls", "hs": "lo", "lo": "hs"}
        return inv[c]

    def build(self) -> tuple[bytes, dict[str, int]]:
        # Pass 1: compute label addresses
        pc = self.base_va
        lit_keys = []
        for op in self.ops:
            k = op[0]
            if k == "label":
                self.labels[op[1]] = pc
            elif k == "raw":
                pc += len(op[1])
            elif k in ("bl", "b_w", "ldr_u32"):
                if k == "ldr_u32" and op[2] not in lit_keys:
                    lit_keys.append(op[2])
                pc += 4
            elif k == "bcc_far":
                pc += 6  # 2B inverted bcc_n + 4B b.w
            elif k in ("bcc_n", "b_n", "cbz"):
                pc += 2
        # Align to 4 for literal pool
        pad = (4 - (pc & 3)) & 3
        pc += pad
        lit_va = {}
        for lk in lit_keys:
            lit_va[lk] = pc
            pc += 4
        # Data blobs (4-byte aligned)
        for name, blob in self.data_blobs:
            self.labels[name] = pc
            pc += len(blob)
            p2 = (4 - (pc & 3)) & 3
            pc += p2

        # Pass 2: emit bytes
        out = bytearray()
        cur = self.base_va
        for op in self.ops:
            k = op[0]
            if k == "label":
                assert self.labels[op[1]] == cur
            elif k == "raw":
                out += op[1]
                cur += len(op[1])
            elif k == "bl":
                tgt = self.labels[op[1]] if isinstance(op[1], str) else op[1]
                out += enc_bl(cur, tgt)
                cur += 4
            elif k == "b_w":
                tgt = self.labels[op[1]] if isinstance(op[1], str) else op[1]
                out += enc_b_w(cur, tgt)
                cur += 4
            elif k == "bcc_far":
                cond, tgt = op[1], op[2]
                tgt_va = self.labels[tgt] if isinstance(tgt, str) else tgt
                out += enc_bcc_n(self._inv_cond(cond), cur, cur + 6)
                out += enc_b_w(cur + 2, tgt_va)
                cur += 6
            elif k == "bcc_n":
                out += enc_bcc_n(op[1], cur, self.labels[op[2]])
                cur += 2
            elif k == "b_n":
                out += enc_b_n(cur, self.labels[op[1]])
                cur += 2
            elif k == "cbz":
                out += enc_cbz(op[1], op[2], cur, self.labels[op[3]])
                cur += 2
            elif k == "ldr_u32":
                out += enc_ldr_lit_w(op[1], cur, lit_va[op[2]])
                cur += 4
        out += b"\x00" * pad
        cur += pad
        for lk in lit_keys:
            assert lit_va[lk] == cur
            val = self.labels[lk] if isinstance(lk, str) else lk
            out += struct.pack("<I", val)
            cur += 4
        for name, blob in self.data_blobs:
            assert self.labels[name] == cur
            out += blob
            cur += len(blob)
            p2 = (4 - (cur & 3)) & 3
            out += b"\x00" * p2
            cur += p2
        return bytes(out), dict(self.labels)


# ---------- Constants for MZ3 30 TFT v607 (v2.5.15) ----------
EXPECTED_TFT_MD5 = "e146b6c6096ed86ad1c2d69d6eef7f83"
EXPECTED_TFT_SHA256 = "3b5a729d2f7977b278bd0588fa9f93934cd593255ccc00df68ff369f127c4034"
EGG_PROP_HASH = 0x11223355  # unused uint32 slot [61] "test1" in AP exchanged-data table
EGG_ITEM_ID = 9
EGG_TITLE = "彩蛋功能".encode("utf-8") + b"\x00"
EGG_DESC = "开启后可以解锁某些彩蛋功能".encode("utf-8") + b"\x00"

A7_BASE = 0x34100000
A7_DELTA = 4
A7_CAVE_FILE_OFF = 0x440200
A7_CAVE_VA = A7_BASE + A7_CAVE_FILE_OFF - A7_DELTA  # 0x345401FC
A7_NEW_ITEMS_RAM = 0x3836CD80
A7_NEW_HEAP_START = 0x3836D000  # reserves 640B (22 slots * 28B) right before heap

AP_BASE = 0x0C0C0000
AP_CAVE_VA = 0x0C17E904  # dead sha3_224_test + sha3_256_test (684B, 0 BL callers)


def patch_a7(orig: bytes) -> tuple[bytes, bytes, dict[str, int]]:
    b = bytearray(orig)
    assert len(b) == 4460548 and b[:4] == b"\x00\x44\x10\x00"
    assert all(x == 0 for x in b[A7_CAVE_FILE_OFF : A7_CAVE_FILE_OFF + 1024]), "A7 cave not zero!"

    def va2off(va: int) -> int:
        return va - A7_BASE + A7_DELTA

    # 1. Reserve 640B static RAM before A7 heap (up_allocate_heap literal)
    assert struct.unpack_from("<I", b, va2off(0x341149F0))[0] == 0x3836CD80
    struct.pack_into("<I", b, va2off(0x341149F0), A7_NEW_HEAP_START)

    # 2. Relocate all 3 references to setting_items[] (0x380efff0 -> 0x3836cd80)
    for ref_va in (0x34228868, 0x34229A38, 0x34229D30):
        assert struct.unpack_from("<I", b, va2off(ref_va))[0] == 0x380EFFF0
        struct.pack_into("<I", b, va2off(ref_va), A7_NEW_ITEMS_RAM)

    # 3. Verify original hook sites
    assert bytes(b[va2off(0x3422987C) : va2off(0x3422987C) + 4]) == bytes.fromhex("6e4b2868")
    assert bytes(b[va2off(0x342299FA) : va2off(0x342299FA) + 4]) == bytes.fromhex("5ffa8cf3")
    assert bytes(b[va2off(0x34229C3C) : va2off(0x34229C3C) + 4]) == bytes.fromhex("082b43d8")
    assert bytes(b[va2off(0x34228CB0) : va2off(0x34228CB0) + 4]) == bytes.fromhex("062b89d1")

    # 4. Assemble A7 code cave
    asm = Assembler(A7_CAVE_VA)

    # 4a. clear_items (called via BL from 0x3422987c)
    asm.label("clear_items")
    asm.raw(enc_push([1, 2], lr=True))
    asm.ldr_u32(3, A7_NEW_ITEMS_RAM)
    asm.raw(enc_movs(1, 0))
    asm.raw(enc_movs(2, 128))             # 128 * 4 = 512 bytes
    asm.raw(enc_mov_reg(0, 3))
    asm.label("clear_loop")
    asm.raw(struct.pack("<HH", 0xF840, 0x1B04))  # str.w r1, [r0], #4
    asm.raw(enc_subs_imm8(2, 1))
    asm.bcc_n("ne", "clear_loop")
    asm.raw(enc_pop([1, 2], pc=False))
    asm.raw(enc_pop([], pc=False))        # wait: pop {r1, r2, lr} directly!
    # Rebuild clear_items cleanly without awkward double-pop:
    asm = Assembler(A7_CAVE_VA)
    asm.label("clear_items")
    asm.raw(enc_push([1, 2], lr=True))    # push {r1, r2, lr}
    asm.ldr_u32(3, A7_NEW_ITEMS_RAM)      # r3 = 0x3836cd80
    asm.raw(enc_movs(1, 0))
    asm.raw(enc_movs(2, 128))
    asm.raw(enc_mov_reg(0, 3))
    asm.label("clear_loop")
    asm.raw(struct.pack("<HH", 0xF840, 0x1B04))  # str r1, [r0], #4
    asm.raw(enc_subs_imm8(2, 1))
    asm.bcc_n("ne", "clear_loop")
    asm.raw(enc_ldr_imm(0, 5, 0))         # replaced: ldr r0, [r5]
    asm.raw(enc_pop([1, 2], pc=True))     # pop {r1, r2, pc} -> returns to 0x34229880!

    # 4b. append_egg (called via BL from 0x342299fa):
    #     Insert "彩蛋功能" (item_id=9) at 0-based index 2 (3rd item in settings menu)
    #     by shifting items[2..old_count-1] right by 1 slot.
    asm.label("append_egg")
    asm.raw(enc_push([0, 1, 2, 4, 5, 6, 7], lr=True))  # 32B (8-byte aligned)
    asm.raw(enc_uxtb(3, 12))              # r3 = uxtb(ip) = old_count
    asm.ldr_u32(4, A7_NEW_ITEMS_RAM)      # r4 = setting_items base
    asm.raw(enc_movs(5, 0x1C))            # r5 = stride (28 bytes)
    asm.raw(enc_movs(6, 2))               # r6 = target insert index (3rd item)
    asm.raw(enc_cmp_imm(3, 2))
    asm.bcc_n("hs", "shift_init")
    asm.raw(enc_mov_reg(6, 3))            # defensive clamp if old_count < 2
    asm.label("shift_init")
    asm.raw(enc_mov_reg(7, 3))            # r7 = i = old_count
    asm.label("shift_loop")
    asm.raw(enc_cmp_reg(7, 6))
    asm.bcc_n("ls", "write_egg")          # stop when i <= insert_idx
    asm.raw(struct.pack("<H", 0x1E78))    # subs r0, r7, #1
    asm.raw(enc_mla(1, 5, 0, 4))          # r1 = &items[i - 1]
    asm.raw(enc_mla(2, 5, 7, 4))          # r2 = &items[i]
    for off in (0, 4, 8, 12, 16, 20, 24):
        asm.raw(enc_ldr_imm(0, 1, off))
        asm.raw(enc_str_imm(0, 2, off))
    asm.raw(enc_subs_imm8(7, 1))
    asm.b_n("shift_loop")
    asm.label("write_egg")
    asm.raw(enc_mla(2, 5, 6, 4))          # r2 = &items[insert_idx]
    asm.ldr_u32(1, "str_egg_title")
    asm.raw(enc_ldr_imm(0, 1, 0))
    asm.raw(enc_str_imm(0, 2, 0))
    asm.raw(enc_ldr_imm(0, 1, 4))
    asm.raw(enc_str_imm(0, 2, 4))
    asm.raw(enc_ldr_imm(0, 1, 8))
    asm.raw(enc_str_imm(0, 2, 8))
    asm.raw(enc_movs(0, 0))
    asm.raw(enc_str_imm(0, 2, 12))        # explicit NUL padding
    asm.raw(enc_str_imm(0, 2, 16))
    asm.raw(enc_movs(0, 1))
    asm.raw(enc_strb_imm(0, 2, 0x14))     # enabled = 1
    asm.raw(enc_movs(0, EGG_ITEM_ID))
    asm.raw(enc_str_imm(0, 2, 0x18))      # item_id = 9
    asm.raw(enc_adds_imm8(3, 1))
    asm.raw(enc_uxtb(3, 3))               # r3 = new_count
    asm.raw(enc_pop([0, 1, 2, 4, 5, 6, 7], pc=True))  # return to 0x342299fe

    # 4c. egg_show_panel (reuses shared 0x380e0efc label & 0x380e0704 switch image)
    #     NOTE: In A7 UI assets, 0x380D6BDC = ON switch icon, 0x380D6BD8 = OFF switch icon!
    asm.label("egg_show_panel")
    asm.raw(enc_push([4, 5, 7], lr=True)) # 16 bytes -> 8-byte aligned
    asm.ldr_u32(3, 0x380FAAA4)
    asm.raw(enc_ldr_imm(3, 3, 0))
    asm.raw(enc_ldr_imm(3, 3, 4))         # skin_nb_get_exchanged_data
    asm.ldr_u32(0, EGG_PROP_HASH)
    asm.raw(enc_blx(3))
    asm.raw(enc_mov_reg(5, 0))            # r5 = state (1=ON, 0=OFF)
    asm.ldr_u32(4, 0x380E0EFC)            # shared description label ptr
    asm.raw(enc_ldr_imm(0, 4, 0))
    asm.ldr_u32(1, "str_egg_desc")
    asm.bl(0x341BBC5C)                    # lv_label_set_text
    asm.raw(enc_ldr_imm(0, 4, 0))
    asm.bl(0x341CE500)                    # showView
    asm.ldr_u32(4, 0x380E0704)            # shared toggle switch image ptr
    asm.cbz(False, 5, "egg_panel_off")
    asm.ldr_u32(3, 0x380D6BDC)            # ON image
    asm.b_n("egg_panel_img")
    asm.label("egg_panel_off")
    asm.ldr_u32(3, 0x380D6BD8)            # OFF image
    asm.label("egg_panel_img")
    asm.raw(enc_ldr_imm(0, 4, 0))
    asm.raw(enc_ldr_imm(1, 3, 0))
    asm.bl(0x341BFDC0)                    # lv_image_set_src
    asm.raw(enc_ldr_imm(0, 4, 0))
    asm.bl(0x341CE500)                    # showView
    asm.raw(enc_pop([4, 5, 7], pc=True))

    # 4d. show_list_dispatch (jumped via B.W from 0x34229c3c)
    asm.label("show_list_dispatch")
    asm.raw(enc_cmp_imm(3, 8))
    asm.bcc_far("ls", 0x34229C40)         # 0..8 -> original tbb [pc, r3]
    asm.raw(enc_cmp_imm(3, EGG_ITEM_ID))
    asm.bcc_far("ne", 0x34229CC8)         # >9 -> exit
    asm.bl("egg_show_panel")
    asm.b_w(0x34229C62)                   # hide auto_shutdown/link/devinfo/enery -> exit

    # 4e. scroll_key_dispatch (jumped via B.W from 0x34228cb0)
    #     Matches stock park/seat sensing key polarity: key 2 -> ON (1), key 1 -> OFF (0)
    asm.label("scroll_key_dispatch")
    asm.raw(enc_cmp_imm(3, 6))
    asm.bcc_far("eq", 0x34228CB4)         # item 6 -> original handler
    asm.raw(enc_cmp_imm(3, EGG_ITEM_ID))
    asm.bcc_far("ne", 0x34228BC8)         # others -> return
    asm.ldr_u32(5, 0x380FAAA4)
    asm.raw(enc_ldr_imm(3, 5, 0))
    asm.raw(enc_ldr_imm(3, 3, 4))         # skin_nb_get_exchanged_data
    asm.ldr_u32(0, EGG_PROP_HASH)
    asm.raw(enc_blx(3))
    asm.cbz(True, 0, "scroll_cur_on")
    asm.raw(enc_cmp_imm(4, 2))            # OFF + key 2 -> turn ON
    asm.bcc_far("ne", 0x34228BC8)
    asm.raw(enc_movs(1, 1))
    asm.b_n("scroll_do_set")
    asm.label("scroll_cur_on")
    asm.raw(enc_cmp_imm(4, 1))            # ON + key 1 -> turn OFF
    asm.bcc_far("ne", 0x34228BC8)
    asm.raw(enc_movs(1, 0))
    asm.label("scroll_do_set")
    asm.raw(enc_mov_reg(4, 1))            # save new value in r4
    asm.raw(enc_ldr_imm(3, 5, 0))
    asm.raw(enc_ldr_imm(3, 3, 0x18))      # skin_nb_set_exchanged_data
    asm.ldr_u32(0, EGG_PROP_HASH)
    asm.raw(enc_blx(3))
    # Immediately update switch icon on screen (0x380D6BDC=ON, 0x380D6BD8=OFF)
    asm.ldr_u32(5, 0x380E0704)
    asm.cbz(False, 4, "scroll_img_off")
    asm.ldr_u32(3, 0x380D6BDC)
    asm.b_n("scroll_upd_img")
    asm.label("scroll_img_off")
    asm.ldr_u32(3, 0x380D6BD8)
    asm.label("scroll_upd_img")
    asm.raw(enc_ldr_imm(0, 5, 0))
    asm.raw(enc_ldr_imm(1, 3, 0))
    asm.bl(0x341BFDC0)                    # lv_image_set_src
    asm.b_w(0x34228BC8)                   # return

    # Strings
    asm.add_bytes("str_egg_title", EGG_TITLE)
    asm.add_bytes("str_egg_desc", EGG_DESC)

    cave_bytes, labels = asm.build()
    assert len(cave_bytes) <= 3584, f"A7 cave too large: {len(cave_bytes)}"
    b[A7_CAVE_FILE_OFF : A7_CAVE_FILE_OFF + len(cave_bytes)] = cave_bytes

    # 5. Patch the 4 hook sites in A7
    b[va2off(0x3422987C) : va2off(0x3422987C) + 4] = enc_bl(0x3422987C, labels["clear_items"])
    b[va2off(0x342299FA) : va2off(0x342299FA) + 4] = enc_bl(0x342299FA, labels["append_egg"])
    b[va2off(0x34229C3C) : va2off(0x34229C3C) + 4] = enc_b_w(0x34229C3C, labels["show_list_dispatch"])
    b[va2off(0x34228CB0) : va2off(0x34228CB0) + 4] = enc_b_w(0x34228CB0, labels["scroll_key_dispatch"])

    return bytes(b), cave_bytes, labels


def patch_ap(orig: bytes) -> tuple[bytes, bytes, dict[str, int]]:
    b = bytearray(orig)
    assert len(b) == 2424700

    def va2off(va: int) -> int:
        return va - AP_BASE

    # 1. Verify original hook sites & dead test cave
    assert bytes(b[va2off(0x0C185D34) : va2off(0x0C185D34) + 4]) == bytes.fromhex("9c4231d0")
    assert bytes(b[va2off(0x0C18302E) : va2off(0x0C18302E) + 4]) == bytes.fromhex("9842c9d1")
    assert bytes(b[va2off(0x0C183336) : va2off(0x0C183336) + 4]) == bytes.fromhex("02f0a9fc")
    # Confirm unused property slot [61] "test1" hash 0x11223355 is at 0x2cdd0
    assert struct.unpack_from("<I", b, 0x2CDC0 + 0x10)[0] == EGG_PROP_HASH

    # 2. Assemble AP code cave inside dead sha3_224_test + sha3_256_test (0x0C17E904, 684B max)
    asm = Assembler(AP_CAVE_VA)

    # 2a. cb_check (jumped via B.W from 0x0c185d34 in on_data_changed)
    asm.label("cb_check")
    asm.raw(enc_cmp_reg(4, 3))
    asm.bcc_far("eq", 0x0C185D9C)         # original setting hashes -> enqueue
    asm.ldr_u32(3, EGG_PROP_HASH)
    asm.raw(enc_cmp_reg(4, 3))
    asm.bcc_far("eq", 0x0C185D9C)         # 0x11223355 -> enqueue to setting queue
    asm.b_w(0x0C185D38)                   # original return

    # 2b. setting_write (jumped via B.W from 0x0c18302e in nbbus_vcu_tft_setting_task)
    asm.label("setting_write")
    asm.raw(enc_cmp_reg(0, 3))            # original: cmp r0, 0x0e14211d
    asm.bcc_far("eq", 0x0C183032)         # original park_sensing
    asm.ldr_u32(3, EGG_PROP_HASH)
    asm.raw(enc_cmp_reg(0, 3))
    asm.bcc_far("ne", 0x0C182FC6)         # unknown hash -> next mq_receive
    asm.raw(enc_ldr_imm(1, 7, 0x14))      # r1 = desired value (0/1)
    asm.bl(0x0C185C8C)                    # set_exchanged_data_uint32(0x11223355, val)
    asm.raw(enc_ldr_imm(1, 7, 0x14))
    asm.raw(enc_movw(2, 0x5A00))
    asm.raw(enc_cmp_imm(1, 0))
    asm.raw(enc_it("ne", ""))
    asm.raw(enc_orr_imm(2, 2, 1))         # r2 = 0x5A01 if on else 0x5A00
    asm.raw(enc_strh_imm(2, 7, 8))        # scratch [r7, #8] = u16 value
    asm.raw(enc_add_w_imm(6, 7, 8))       # r6 = &[r7, #8]
    asm.raw(enc_movs(3, 0))               # wait_ack = 0
    asm.raw(enc_strd_imm(6, 3, 13, 4))    # [sp+4]=buf, [sp+8]=0
    asm.raw(enc_movs(3, 2))               # len = 2
    asm.raw(enc_str_sp(3, 0))             # [sp+0]=2
    asm.raw(enc_movs(2, 0x93))            # cmd = 0x93 (TFT->DIS write)
    asm.raw(enc_movs(3, 0xFE))            # reg = 0xFE
    asm.raw(enc_movs(1, 1))               # board = 0x01 (DIS)
    asm.raw(enc_mov_reg(0, 4))            # ctx = r4
    asm.bl(0x0C18F84C)                    # nbbus_tft_write
    asm.b_w(0x0C182FC6)                   # back to mq_receive

    # 2c. setting_read (called via BL from 0x0c183336 in nbbus_vcu_tft_setting_task)
    asm.label("setting_read")
    asm.raw(enc_push([6], lr=True))       # 8 bytes
    asm.raw(enc_sub_sp(8))                # 8 bytes -> 16B total (8-byte aligned)
    asm.bl(0x0C185C8C)                    # original set_exchanged_data_uint32(0x2a59b462, val)
    asm.raw(enc_adds_imm3(6, 7, 2))       # r6 = &[r7, #2] (dead after 0x0c183336)
    asm.raw(enc_movs(1, 1))               # board = 1, wait_ack = 1
    asm.raw(enc_strd_imm(6, 1, 13, 0))    # [sp+0]=&[r7,#2], [sp+4]=1
    asm.raw(enc_movs(2, 0x91))            # cmd = 0x91 (TFT->DIS read)
    asm.raw(enc_movs(3, 0xFE))            # reg = 0xFE
    asm.raw(enc_mov_reg(0, 4))            # ctx = r4
    asm.bl(0x0C18F9B4)                    # nbbus_tft_read_reg
    asm.cbz(True, 0, "read_done")         # non-zero = read error -> skip update
    asm.raw(enc_ldrh_imm(1, 7, 2))        # r1 = DIS[0xFE]
    asm.raw(enc_movw(2, 0x5A01))
    asm.raw(enc_cmp_reg(1, 2))
    asm.raw(enc_it("eq", "e"))
    asm.raw(enc_movs(1, 1))
    asm.raw(enc_movs(1, 0))
    asm.ldr_u32(0, EGG_PROP_HASH)
    asm.bl(0x0C185C8C)                    # set_exchanged_data_uint32(0x11223355, 0/1)
    asm.label("read_done")
    asm.raw(enc_add_sp(8))
    asm.raw(enc_pop([6], pc=True))        # return to 0x0c18333a

    cave_bytes, labels = asm.build()
    assert len(cave_bytes) <= 684, f"AP cave too large: {len(cave_bytes)}"
    b[va2off(AP_CAVE_VA) : va2off(AP_CAVE_VA) + len(cave_bytes)] = cave_bytes

    # 3. Patch the 3 hook sites in AP
    b[va2off(0x0C185D34) : va2off(0x0C185D34) + 4] = enc_b_w(0x0C185D34, labels["cb_check"])
    b[va2off(0x0C18302E) : va2off(0x0C18302E) + 4] = enc_b_w(0x0C18302E, labels["setting_write"])
    b[va2off(0x0C183336) : va2off(0x0C183336) + 4] = enc_bl(0x0C183336, labels["setting_read"])

    return bytes(b), cave_bytes, labels


def build_ota_package(d2x5_hdr: bytes, entries: list[tuple[str, bytes]]) -> tuple[bytes, bytes]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fname, data in entries:
            zf.writestr(fname, data)
            zf.writestr(f"{fname}.md5", hashlib.md5(data).digest())
    dec = d2x5_hdr + buf.getvalue()
    enc = tea_encrypt(dec)
    # Round-trip verify
    ver_dec = tea_decrypt(enc)
    assert ver_dec[:len(dec)] == dec
    with zipfile.ZipFile(io.BytesIO(ver_dec[128:]), "r") as zf:
        for fname, data in entries:
            got = zf.read(fname)
            got_md5 = zf.read(f"{fname}.md5")
            assert got == data and got_md5 == hashlib.md5(got).digest()
    return dec, enc


def main():
    parser = argparse.ArgumentParser(
        description="Patch MZ3 30 stock TFT v607 (v2.5.15) firmware to add the on-screen '彩蛋功能' toggle."
    )
    script_dir = pathlib.Path(__file__).resolve().parent
    parser.add_argument(
        "input",
        nargs="?",
        type=pathlib.Path,
        default=script_dir / "MZ3_30_TFT_v607_stock.bin",
        help="Path to stock MZ3 30 TFT v607 encrypted firmware (.bin)",
    )
    parser.add_argument(
        "output",
        nargs="?",
        type=pathlib.Path,
        default=script_dir / "MZ3_30_TFT_v607_egg.bin",
        help="Output path for patched 3-partition encrypted TFT firmware (.bin)",
    )
    parser.add_argument(
        "--full-output",
        type=pathlib.Path,
        default=None,
        help="Optional output path for full 4-partition encrypted TFT firmware (includes nuttx_ota.bin)",
    )
    args = parser.parse_args()

    orig_enc = args.input.read_bytes()
    orig_md5 = hashlib.md5(orig_enc).hexdigest()
    orig_sha = hashlib.sha256(orig_enc).hexdigest()
    assert orig_md5 == EXPECTED_TFT_MD5 and orig_sha == EXPECTED_TFT_SHA256, (
        f"Unexpected stock TFT firmware hash: MD5={orig_md5}, SHA256={orig_sha}"
    )
    orig_dec = tea_decrypt(orig_enc)
    d2x5_hdr = orig_dec[:128]
    assert d2x5_hdr[:4] == b"D2X5"

    with zipfile.ZipFile(io.BytesIO(orig_dec[128:]), "r") as zf:
        orig_ap = zf.read("nuttx_ap.bin")
        orig_a7_xip = zf.read("nuttx_a7_psram_xip.bin")
        orig_a7 = zf.read("nuttx_a7.bin")
        orig_ota = zf.read("nuttx_ota.bin")

    new_a7_xip, a7_cave, a7_labels = patch_a7(orig_a7_xip)
    new_ap, ap_cave, ap_labels = patch_ap(orig_ap)

    try:
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)
        print(f"=== A7 Cave ({len(a7_cave)}B @ 0x{A7_CAVE_VA:08x}) ===")
        for ins in md.disasm(a7_cave[:a7_labels["str_egg_title"] - A7_CAVE_VA], A7_CAVE_VA):
            if ins.address >= a7_labels["scroll_upd_img"] + 12:
                break
            print(f"  0x{ins.address:08x}: {ins.bytes.hex():10s} {ins.mnemonic:8s} {ins.op_str}")
        print(f"=== AP Cave ({len(ap_cave)}B @ 0x{AP_CAVE_VA:08x}) ===")
        for ins in md.disasm(ap_cave[:ap_labels["read_done"] - AP_CAVE_VA + 4], AP_CAVE_VA):
            print(f"  0x{ins.address:08x}: {ins.bytes.hex():10s} {ins.mnemonic:8s} {ins.op_str}")
    except ImportError:
        pass

    # Safe 3-partition package (AP + matched A7 + A7_XIP, leaves Recovery nuttx_ota.bin untouched)
    _, safe3_enc = build_ota_package(d2x5_hdr, [
        ("nuttx_ap.bin", new_ap),
        ("nuttx_a7.bin", orig_a7),
        ("nuttx_a7_psram_xip.bin", new_a7_xip),
    ])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(safe3_enc)
    print(f"Output (3-part): {args.output} ({len(safe3_enc):,} B)")
    print(f"  MD5   : {hashlib.md5(safe3_enc).hexdigest()}")
    print(f"  SHA256: {hashlib.sha256(safe3_enc).hexdigest()}")

    if args.full_output is not None:
        _, full_enc = build_ota_package(d2x5_hdr, [
            ("nuttx_ota.bin", orig_ota),
            ("nuttx_ap.bin", new_ap),
            ("nuttx_a7.bin", orig_a7),
            ("nuttx_a7_psram_xip.bin", new_a7_xip),
        ])
        args.full_output.parent.mkdir(parents=True, exist_ok=True)
        args.full_output.write_bytes(full_enc)
        print(f"Output (full 4-part): {args.full_output} ({len(full_enc):,} B)")
        print(f"  MD5   : {hashlib.md5(full_enc).hexdigest()}")
        print(f"  SHA256: {hashlib.sha256(full_enc).hexdigest()}")


if __name__ == "__main__":
    main()
