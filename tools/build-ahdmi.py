"""Assemble the AHDMI No Audio deferral and print it as a manifest entry.

usage: python3 tools/build-ahdmi.py /path/to/stock/libelement-audio-ahdmi.so.1.0.0 [patched-output]

Needs clang and llvm-objcopy on PATH. The hook replaces the poll loop's `cmp r0, #0xff; mov r7, r0`
with a branch to a code cave at the end of the executable LOAD segment.
"""
from hashlib import sha256
from pathlib import Path
from struct import pack_into, unpack_from
import json
import subprocess
import sys
import tempfile

STOCK = '2d63b689f3b148b17d410a973239b71f73101874b84e8e5b83693ffcf46fd558'
HOOK, CAVE = 0x20ef2, 0x25dcc

# The poll loop keeps the last AudioMode per input at [r6, #0x20] (1 = PCM, 0x41 = No Audio, 0xff = read error).
# PCM -> No Audio is held back for up to six polls (cache markers 0x100..0x105, outside the ALSA range 0..65):
# a source switching from PCM to a bitstream reports No Audio for a few ms first, and the stock stop would close
# the decoder before the watcher can keep the bypass. Any other reading settles the cache back to PCM and goes
# through the stock comparison, so real formats and real loss still reach the stock handling.
ASM = '''
.syntax unified
.text
.thumb
.org 0x20ef2
    b.w defer
resume:
.org 0x20f76
next_item:
.org 0x25dcc
defer:
    ldr r1, [r6, #0x20]
    sub.w r2, r1, #0x100
    cmp r2, #6
    blo pending
    cmp r0, #0x41
    bne pass
    cmp r1, #1
    bne pass
    ldr r1, [r6, #4]
    cbnz r1, pass
    mov.w r1, #0x100
    str r1, [r6, #0x20]
    b.w next_item
pending:
    cmp r0, #0xff
    it eq
    moveq r0, #0x41
    cmp r0, #0x41
    bne settle
    cmp r2, #5
    beq settle
    adds r1, #1
    str r1, [r6, #0x20]
    b.w next_item
settle:
    movs r1, #1
    str r1, [r6, #0x20]
pass:
    cmp r0, #0xff
    mov r7, r0
    b.w resume
'''


def build(stock):
    firmware = bytearray(stock)
    assert sha256(firmware).hexdigest() == STOCK, 'not the 03.53.45 AHDMI library'
    assert firmware[HOOK:HOOK + 4] == bytes.fromhex('ff280746')
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'defer.s'
        src.write_text(ASM)
        subprocess.run(['clang', '-target', 'armv7-linux-gnueabihf', '-c', src, '-o', src.with_suffix('.o')], check=True)
        subprocess.run(['llvm-objcopy', '-O', 'binary', '--only-section=.text', src.with_suffix('.o'), src.with_suffix('.bin')],
                       check=True)
        code = src.with_suffix('.bin').read_bytes()
    phoff, = unpack_from('<I', firmware, 28)
    phsize, phnum = unpack_from('<HH', firmware, 42)
    headers = [(i, unpack_from('<8I', firmware, i)) for i in range(phoff, phoff + phsize * phnum, phsize)]
    [(rx, _)] = [(i, ps) for i, ps in headers if ps == (1, 0, 0, 0, CAVE, CAVE, 5, 0x10000)]
    assert len(code) < min(ps[1] for _, ps in headers if ps[0] == 1 and ps[1])
    assert not any(firmware[CAVE:len(code)])
    firmware[HOOK:HOOK + 4] = code[HOOK:HOOK + 4]
    firmware[CAVE:len(code)] = code[CAVE:]
    pack_into('<II', firmware, rx + 16, len(code), len(code))
    return bytes(firmware)


def hunks(old, new):
    out, i = [], 0
    while i < len(old):
        if old[i] == new[i]:
            i += 1
            continue
        j = i
        while j < len(old) and old[j:j + 4] != new[j:j + 4]:
            j += 1
        out.append([i, old[i:j].hex(), new[i:j].hex()])
        i = j
    return out


if __name__ == '__main__':
    stock = Path(sys.argv[1]).read_bytes()
    patched = build(stock)
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_bytes(patched)
    print(json.dumps({'path': '/usr/lib/element/libelement-audio-ahdmi.so.1.0.0', 'stock': STOCK,
                      'patched': sha256(patched).hexdigest(), 'hunks': hunks(stock, patched)}))
