#!/usr/bin/env python3
"""
MZ3 30 DIS Firmware Patcher: Runtime Toggleable Actual Speed Display
- Base firmware: MZ3_30_original.bin (RAW 95PROVC1, v2.37.8412)
- Default state: OFF (stock 25 km/h display cap)
- Control register: Ninebot DIS register 0xFE (RAM 0x20016454, auto-persisted in NVData slot 4)
  * 0x5A01 (LE bytes: 01 5A) -> Unlock actual speed display (takes effect immediately)
  * Any other value (e.g. 0x0000 / 0x5A00 / 0xFFFF) -> Stock 25 km/h display cap
- BLE protocol (standard Ninebot DIS board 0x01):
  * Read  reg 0xFE: cmd=0x01, index=0xFE, data=[0x02]       -> reply 2 bytes LE
  * Write reg 0xFE: cmd=0x02, index=0xFE, data=[0x01, 0x5A] -> unlock ON (auto NV save)
  * Write reg 0xFE: cmd=0x02, index=0xFE, data=[0x00, 0x5A] -> unlock OFF (auto NV save)
"""

import hashlib
import struct
import zlib
from pathlib import Path

DEFAULT_KEY = bytes([
    0xFE, 0x80, 0x1C, 0xB2,
    0xD1, 0xEF, 0x41, 0xA6,
    0xA4, 0x17, 0x31, 0xF5,
    0xA0, 0x68, 0x24, 0xF0,
])
DELTA = 0x9E3779B9
ROUNDS = 32
MASK32 = 0xFFFFFFFF

FLASH_BASE = 0x00010400
HDR_SIZE = 0x400
REG_INDEX = 0xFE
REG_RAM_ADDR = 0x20016258 + (REG_INDEX * 2)  # 0x20016454
REG_BANK_OFFSET = REG_INDEX * 2              # 0x01FC
UNLOCK_MAGIC = 0x5A01

# Verified MZ3_30_original.bin addresses
VA_TABLE_ENTRY_FE = 0x0695F4 + REG_INDEX * 8  # 0x069DE4
VA_PERM_BYTE_FE = 0x06A224 + (REG_INDEX >> 2) # 0x06A263
VA_SPEED_SITE1 = 0x03737A                     # movw r3, #0x620b
VA_SPEED_SITE2 = 0x0373EC                     # it ge; movge r4, r7
VA_SPEED_SITE3 = 0x037436                     # it ge; movge r4, r7

EXPECTED_ORIG_SHA256 = "05ce8df3d7e987291254e627da1e5dcac31f27fdbb03bb125ce5d23c099cd1ac"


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


def encode_bl(src_va: int, dst_va: int) -> bytes:
    offset = dst_va - (src_va + 4)
    assert -(1 << 24) <= offset < (1 << 24) and (offset & 1) == 0
    if offset < 0:
        offset += 1 << 25
    S = (offset >> 24) & 1
    I1 = (offset >> 23) & 1
    I2 = (offset >> 22) & 1
    imm10 = (offset >> 12) & 0x3FF
    imm11 = (offset >> 1) & 0x7FF
    J1 = (~I1 ^ S) & 1
    J2 = (~I2 ^ S) & 1
    hw1 = 0xF000 | (S << 10) | imm10
    hw2 = 0xD000 | (J1 << 13) | (J2 << 11) | imm11
    return struct.pack("<HH", hw1, hw2)


def encode_movw(rd: int, imm16: int) -> bytes:
    imm4 = (imm16 >> 12) & 0xF
    i_bit = (imm16 >> 11) & 1
    imm3 = (imm16 >> 8) & 0x7
    imm8 = imm16 & 0xFF
    hw1 = 0xF240 | (i_bit << 10) | imm4
    hw2 = (imm3 << 12) | (rd << 8) | imm8
    return struct.pack("<HH", hw1, hw2)


def build_code_cave(cave_va: int) -> tuple[bytes, int]:
    """
    Layout (52 bytes = 0x34 bytes, 4-byte aligned):
      cave_site1 @ +0x00:
        +0x00: ldr   r3, [pc, #0x2c]      ; [cave_va + 0x30] = 0x20016454
        +0x02: ldrh  r3, [r3]             ; r3 = reg[0xFE]
        +0x04: movw  r4, #0x5a01          ; UNLOCK_MAGIC (r4 is dead here)
        +0x08: cmp   r3, r4
        +0x0A: beq   +0x12                ; if unlocked -> return 0x7FFFFFFF
        +0x0C: movw  r3, #0x620b          ; stock cap threshold 25099 (25.099 km/h)
        +0x10: bx    lr
        +0x12: mvn.w r3, #0x80000000      ; r3 = 0x7FFFFFFF (bypass <= 25099 check)
        +0x16: bx    lr
      cave_site2 @ +0x18:
        +0x18: it    ge                   ; preserve APSR from prior cmp r4, r7
        +0x1A: movge r4, r7               ; stock clamp: r4 = min(r4, r7)
        +0x1C: ldr   r3, [pc, #0x10]      ; [cave_va + 0x30] = 0x20016454
        +0x1E: ldrh  r3, [r3]             ; r3 = reg[0xFE]
        +0x20: movw  r0, #0x5a01          ; UNLOCK_MAGIC (r0 is dead at Site 2 & 3)
        +0x24: cmp   r3, r0
        +0x26: it    eq
        +0x28: moveq r4, r7               ; if unlocked -> force actual speed r4 = r7
        +0x2A: bx    lr
        +0x2C: nop; nop
        +0x30: .word 0x20016454
    """
    cave = bytearray()
    cave += bytes([0x0B, 0x4B])              # +0x00
    cave += bytes([0x1B, 0x88])              # +0x02
    cave += encode_movw(4, UNLOCK_MAGIC)     # +0x04
    cave += bytes([0xA3, 0x42])              # +0x08
    cave += bytes([0x02, 0xD0])              # +0x0A
    cave += encode_movw(3, 0x620B)           # +0x0C
    cave += bytes([0x70, 0x47])              # +0x10
    cave += bytes([0x6F, 0xF0, 0x00, 0x43])  # +0x12
    cave += bytes([0x70, 0x47])              # +0x16
    cave_site2_va = cave_va + len(cave)
    assert cave_site2_va == cave_va + 0x18
    cave += bytes([0xA8, 0xBF])              # +0x18
    cave += bytes([0x3C, 0x46])              # +0x1A
    cave += bytes([0x04, 0x4B])              # +0x1C
    cave += bytes([0x1B, 0x88])              # +0x1E
    cave += encode_movw(0, UNLOCK_MAGIC)     # +0x20
    cave += bytes([0x83, 0x42])              # +0x24
    cave += bytes([0x08, 0xBF])              # +0x26
    cave += bytes([0x3C, 0x46])              # +0x28
    cave += bytes([0x70, 0x47])              # +0x2A
    cave += bytes([0x00, 0xBF, 0x00, 0xBF])  # +0x2C
    cave += struct.pack("<I", REG_RAM_ADDR)  # +0x30
    assert len(cave) == 0x34
    return bytes(cave), cave_site2_va


def patch_firmware(orig_path: Path, out_path: Path) -> None:
    orig_enc = orig_path.read_bytes()
    orig_sha = hashlib.sha256(orig_enc).hexdigest()
    assert orig_sha == EXPECTED_ORIG_SHA256, f"Unexpected input SHA-256: {orig_sha}"

    orig_dec = tea_decrypt(orig_enc)
    assert orig_dec[:12] == b"RAW 95PROVC1"
    orig_pay_size = struct.unpack_from("<I", orig_dec, 0x0C)[0]
    orig_crc = struct.unpack_from("<I", orig_dec, 0x10)[0]
    hdr_size = struct.unpack_from("<I", orig_dec, 0x18)[0]
    assert hdr_size == HDR_SIZE
    assert len(orig_dec) == HDR_SIZE + orig_pay_size

    hdr = bytearray(orig_dec[:HDR_SIZE])
    pay = bytearray(orig_dec[HDR_SIZE:])
    assert (zlib.crc32(pay) & MASK32) == orig_crc
    assert len(pay) % 4 == 0

    # Verify original bytes before patching
    assert struct.unpack_from("<II", pay, VA_TABLE_ENTRY_FE - FLASH_BASE) == (0, 0)
    assert pay[VA_PERM_BYTE_FE - FLASH_BASE] == 0x05
    assert bytes(pay[VA_SPEED_SITE1 - FLASH_BASE : VA_SPEED_SITE1 - FLASH_BASE + 4]) == bytes.fromhex("46f20b23")
    assert bytes(pay[VA_SPEED_SITE2 - FLASH_BASE : VA_SPEED_SITE2 - FLASH_BASE + 4]) == bytes.fromhex("a8bf3c46")
    assert bytes(pay[VA_SPEED_SITE3 - FLASH_BASE : VA_SPEED_SITE3 - FLASH_BASE + 4]) == bytes.fromhex("a8bf3c46")

    cave_va = FLASH_BASE + len(pay)
    cave_bytes, cave_site2_va = build_code_cave(cave_va)

    # 1. Enable reg 0xFE in channel mapping table & R/W permission table
    struct.pack_into("<II", pay, VA_TABLE_ENTRY_FE - FLASH_BASE, REG_BANK_OFFSET, 2)
    pay[VA_PERM_BYTE_FE - FLASH_BASE] = 0x15  # bits[5:4] 00 -> 01 (RW)

    # 2. Patch 3 speed-clamp sites to call code cave
    pay[VA_SPEED_SITE1 - FLASH_BASE : VA_SPEED_SITE1 - FLASH_BASE + 4] = encode_bl(VA_SPEED_SITE1, cave_va)
    pay[VA_SPEED_SITE2 - FLASH_BASE : VA_SPEED_SITE2 - FLASH_BASE + 4] = encode_bl(VA_SPEED_SITE2, cave_site2_va)
    pay[VA_SPEED_SITE3 - FLASH_BASE : VA_SPEED_SITE3 - FLASH_BASE + 4] = encode_bl(VA_SPEED_SITE3, cave_site2_va)

    # 3. Append code cave & update RAW header
    pay.extend(cave_bytes)
    new_pay_size = len(pay)
    new_crc = zlib.crc32(pay) & MASK32
    struct.pack_into("<I", hdr, 0x0C, new_pay_size)
    struct.pack_into("<I", hdr, 0x10, new_crc)

    patched_dec = bytes(hdr) + bytes(pay)
    patched_enc = tea_encrypt(patched_dec)

    # Round-trip verification
    verify_dec = tea_decrypt(patched_enc)
    assert verify_dec[:len(patched_dec)] == patched_dec
    verify_pay_size = struct.unpack_from("<I", verify_dec, 0x0C)[0]
    verify_crc = struct.unpack_from("<I", verify_dec, 0x10)[0]
    assert verify_pay_size == new_pay_size
    assert (zlib.crc32(verify_dec[HDR_SIZE : HDR_SIZE + verify_pay_size]) & MASK32) == verify_crc

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(patched_enc)

    print(f"Input : {orig_path} ({len(orig_enc)} bytes, SHA256={orig_sha})")
    print(f"Output: {out_path} ({len(patched_enc)} bytes, SHA256={hashlib.sha256(patched_enc).hexdigest()})")
    print(f"Payload: 0x{orig_pay_size:X} -> 0x{new_pay_size:X} (+{len(cave_bytes)} bytes), CRC32=0x{new_crc:08X}")
    print(f"Code cave VA: site1=0x{cave_va:06X}, site2=0x{cave_site2_va:06X}, reg 0xFE RAM=0x{REG_RAM_ADDR:08X}")

    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
        md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
        print("\nVerified Thumb-2 disassembly of cave:")
        for ins in md.disasm(cave_bytes[:0x2C], cave_va):
            print(f"  0x{ins.address:06X}: {ins.bytes.hex():<10} {ins.mnemonic:<8} {ins.op_str}")
        print(f"  0x{cave_va + 0x30:06X}: .word 0x{struct.unpack_from('<I', cave_bytes, 0x30)[0]:08X}")
    except ImportError:
        pass


if __name__ == "__main__":
    import argparse

    script_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(
        description="Patch MZ3 30 stock DIS v2.37.8412 firmware to add runtime toggleable speed display on DIS[0xFE]."
    )
    parser.add_argument(
        "input",
        nargs="?",
        type=Path,
        default=script_dir / "MZ3_30_original.bin",
        help="Path to stock MZ3 30 DIS firmware (MZ3_30_original.bin)",
    )
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=script_dir / "MZ3_30_speed_toggle.bin",
        help="Output path for patched toggleable DIS firmware",
    )
    args = parser.parse_args()
    patch_firmware(args.input, args.output)
