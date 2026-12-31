"""Offline generation: python scripts/cabac_tables.py build/bins-dev > candidate.rs

Read only the three pinned numeric arrays. See docs/CABAC.md for attribution.
"""
import hashlib
from pathlib import Path
import re
import sys


def source(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f'Unexpected contents of {path}')
    return data.decode('utf-8')


def numbers(raw, name, count):
    part = raw.split(name, 1)[1].split('=', 1)[1].split('};', 1)[0]
    part = re.sub(r'//[^\n]*|/\*.*?\*/', '', part, flags=re.S)
    part = part.replace('CTX_NA', '0')
    if re.search(r'[^0-9{},\s-]', part):
        raise ValueError(f'Unexpected syntax in {name}')
    data = list(map(int, re.findall(r'-?\d+', part)))
    if len(data) != count:
        raise ValueError(f'Unexpected size of {name}: {len(data)}')
    return data


def emit(name, data, ty):
    print(f'pub static {name}: [{ty}; {len(data)}] = [')
    for i in range(0, len(data), 16):
        print('    ' + ', '.join(map(str, data[i:i+16])) + ',')
    print('];')


def generate(folder):
    original = source(folder/'common_tables.cpp', '2cf0a5fc3fce813413566af2ced506eb91a1e0c3f625abc9ca9bf70e0ffef958')
    mn = numbers(original, 'g_kiCabacGlobalContextIdx', 460*4*2)
    lps = numbers(original, 'g_kuiCabacRangeLps', 64*4)
    trans = numbers(original, 'g_kuiStateTransTable', 64*2)
    init = []
    for bank in range(4):
        for ctx in range(460):
            at = ctx*8+bank*2
            m, n = mn[at:at+2]
            if not (-128 <= m < 128 and -128 <= n < 128):
                raise ValueError('bad CABAC initializer')
            init.append((m+128)*256 + n+128)
    trans = [trans[i ^ 1] for i in range(len(trans))]
    print('''// Numeric tables from Cisco OpenH264, Copyright (c) 2013 Cisco Systems.
// All rights reserved. BSD-2-Clause; full notice in docs/CABAC.md.
// Reordered and packed by scripts/cabac_tables.py, not decoder source.
// INIT: I then inter idc 0..2; (m+128)<<8 | (n+128) for each context.''')
    emit('INIT', init, 'u16')
    emit('LPS', lps, 'u8')
    emit('TRANSITION', trans, 'u8')


if __name__ == '__main__':
    generate(Path(sys.argv[1]))
