#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Source of patches/pm51-msg-retry.json. Run in an unpacked work dir (PM=pm51_0x10080.bin).

PM51: a front-end message that the scaler has not been able to take is kept
and sent again on the next pass instead of being dropped (docs/firmware-map.md
section 58, half-width picture after a wake).

Stock path:
- The front-end sends its messages (command 0xF0, types 0-9) to the PM51;
  0x5ED5 stores the payload at XDATA 0x6309 + 4 x type and sets a flag
  (0x6332 bits 0-7 = types 0-7, 0x6331 bits 0-1 = types 8-9).
- The forwarder 0x506E (PM51 main loop 0x9668, every pass) hands types 6-9 to
  the scaler with 0x71C6: it waits while the scaler has not yet taken the
  previous message (0x1033F1 != 0) for at most 5000 ticks of 0x5E59 (0x4F2C),
  then returns r7 = 0 without writing; r7 = 1 when the message was written.
- The caller clears the type's flag whatever the result, so a message that
  meets a busy mailbox for the whole wait is lost. Type 8 is the routing
  report that pairs the two links of a 4K 144 Hz picture (section 58); if it
  is lost, path 0 stays unpaired and only the left half is shown.

Patch: the four send calls (type 6 0x5167, type 7 0x519F via 0x5257; type 8
0x51D8, type 9 0x5205 via 0x526B) go to a stub (bank-0 free space 0xA400;
pm51-hold-link uses 0xA200-0xA3C3):
- send as stock (a, dptr as returned are restored for the stock clear);
- written (r7 != 0), PM51 not awake (0x5E6A != 0) or already LIMIT retries
  for this type: retry counter = 0, return; the stock code clears the flag;
- else: counter += 1, return past the stock clear (the flag stays set, the
  payload stays at 0x6309 + 4 x type, the next forwarder pass sends it again;
  a newer message of the same type replaces the payload).
Counters: XDATA 0x7F20-0x7F23 (types 6-9; pm51-hold-link uses 0x7F00-0x7F11,
XDATA RAM is 0x5000-0x7FFF). An uninitialised counter at or above LIMIT
gives one stock drop and is then 0.
Each try waits up to the stock time-out (5000 ticks), as stock does once per
message; with LIMIT = 3 a message is tried at most 4 times. Standby and wake
(0x5E6A != 0) keep the stock behaviour.
"""
import json, os, subprocess

d = open(os.environ.get('PM', 'pm51_0x10080.bin'), 'rb').read()
def cur(a, n): return d[a:a + n]

BASE = 0xA400
CNT = 0x7F20                              # + type - 6
LIMIT = 3
STATE = 0x5E6A                            # 0 = awake
F_5257, F_526B = 0x5257, 0x526B
# (type, call site, send helper, bytes of the stock clear after the call)
SITES = [(6, 0x5167, F_5257, 7), (7, 0x519F, F_5257, 7), (8, 0x51D8, F_526B, 3), (9, 0x5205, F_526B, 3)]
hi, lo = lambda a: (a >> 8) & 0xFF, lambda a: a & 0xFF

def stub(t, send, skip):
    c = CNT + t - 6
    n = 's%d_' % t
    return [
     n + 'e',
     bytes([0x12, hi(send), lo(send)]),              # lcall send            (r7 = 1 written, 0 time-out)
     bytes([0xC0, 0xE0, 0xC0, 0x82, 0xC0, 0x83]),    # push acc ; push dpl ; push dph
     bytes([0xEF, 0x70]), ('rel', n + 'clr'),         # mov a,r7 ; jnz clr    (written)
     bytes([0x90, hi(STATE), lo(STATE), 0xE0]),      # mov dptr,#0x5E6A ; movx a,@dptr
     bytes([0x70]), ('rel', n + 'clr'),               # jnz clr               (not awake: stock)
     bytes([0x90, hi(c), lo(c), 0xE0]),              # mov dptr,#cnt ; movx a,@dptr
     bytes([0xC3, 0x94, LIMIT, 0x50]), ('rel', n + 'clr'),  # clr c ; subb a,#LIMIT ; jnc clr  (limit reached)
     bytes([0xE0, 0x04, 0xF0]),                      # movx a,@dptr ; inc a ; movx @dptr,a
     bytes([0xD0, 0xE0, 0xD0, 0xE0, 0xD0, 0xE0]),    # pop acc x3            (saved a, dpl, dph not needed)
     bytes([0xD0, 0x83, 0xD0, 0x82]),                # pop dph ; pop dpl     (return address)
     bytes([0xA3] * skip),                           # inc dptr x skip       (past the stock clear)
     bytes([0xC0, 0x82, 0xC0, 0x83, 0x22]),          # push dpl ; push dph ; ret
     n + 'clr',
     bytes([0x90, hi(c), lo(c), 0xE4, 0xF0]),        # mov dptr,#cnt ; clr a ; movx @dptr,a
     bytes([0xD0, 0x83, 0xD0, 0x82, 0xD0, 0xE0]),    # pop dph ; pop dpl ; pop acc
     bytes([0x22]),                                  # ret                   (stock clear follows)
    ]

def assemble(prog, base):
    labels, a = {}, base
    for it in prog:
        if isinstance(it, str): labels[it] = a
        elif isinstance(it, tuple): a += 1
        else: a += len(it)
    out, a = bytearray(), base
    for it in prog:
        if isinstance(it, str): continue
        if isinstance(it, tuple):
            off = labels[it[1]] - (a + 1)
            assert -128 <= off <= 127, it
            out.append(off & 0xFF); a += 1
        else:
            out += it; a += len(it)
    return bytes(out), labels

prog = []
for t, site, send, skip in SITES:
    prog += stub(t, send, skip)
blob, L = assemble(prog, BASE)
assert BASE >= 0xA3C4 and cur(BASE, len(blob)) == b'\xff' * len(blob), cur(BASE, len(blob)).hex()

# stock code the patch relies on
assert cur(0x5160, 18).hex() == '2d63752e217d06125257906332e054bff090'      # type 6: send, clear bit 6
assert cur(0x519C, 13).hex() == '257d07125257906332e0547ff0'                # type 7: send, clear bit 7
assert cur(0x51D5, 9).hex() == '297d0812526b54fef0'                         # type 8: send, clear 0x6331 bit 0
assert cur(0x5202, 10).hex() == '2d7d0912526b54fdf022'                      # type 9: send, clear 0x6331 bit 1
assert cur(F_5257, 8).hex() == 'e4fb7ff01271c622'                           # r3 = 0, r7 = 0xF0, 0x71C6
assert cur(F_526B, 12).hex() == 'e4fb7ff01271c6906331e022'                  # ... then a = 0x6331, dptr = 0x6331
assert cur(0x71EF, 7).hex() == '7005f52faf2f22'                             # time-out: r7 = 0
assert cur(0x7264, 14).hex() == '755a017ff1124e8f1231a4af2f22'              # written: r7 = 0x2F (1)
assert cur(0x4F2C, 10).hex() == '905e597413f0a37488f0'                      # time-out 0x1388 ticks
assert cur(0x9668, 3).hex() == '12506e'                                     # forwarder in the main loop

def dis(code, base):
    return subprocess.run(['rasm2', '-a', '8051', '-o', hex(base), '-D', code.hex()],
                          capture_output=True, text=True).stdout.strip()
print(dis(blob, BASE))
print('labels', {k: hex(v) for k, v in L.items()})

edits = [{'addr': '0x%04X' % BASE, 'old': 'ff' * len(blob), 'new': blob.hex(),
          'asm': 'bank-0 free space 0xA400: s6/s7/s8/s9 (send; on a time-out while awake keep the message, up to %d retries)' % LIMIT}]
for t, site, send, skip in SITES:
    new = bytes([0x12, hi(L['s%d_e' % t]), lo(L['s%d_e' % t])])
    print('%04x  %s -> %s' % (site, cur(site, 3).hex(), new.hex()))
    edits.append({'addr': '0x%04X' % site, 'old': cur(site, 3).hex(), 'new': new.hex(),
                  'asm': 'forwarder type %d: lcall 0x%04X -> lcall s%d_e' % (t, send, t)})
patch = {
 'name': 'pm51-msg-retry',
 'summary': ('PM51: a front-end message (types 6-9, incl. the two-link routing report) that meets a busy scaler '
             'mailbox is kept and sent again (up to %d retries) instead of being dropped' % LIMIT),
 'status': 'untested (simulated)',
 'space': 'pm51',
 'edits': edits,
 'notes': ("Addresses are PM51 code addresses (bank 0, package offset 0x10080 + addr). Retry counters XDATA "
           "0x7F20-0x7F23. Only while the PM51 is awake (0x5E6A = 0); standby and wake as stock. "
           "Generated by tools/patches_src_pm51_msg_retry.py."),
}
out = os.environ.get('OUT', 'pm51-msg-retry.json')
json.dump(patch, open(out, 'w'), indent=2)
open(out, 'a').write('\n')
