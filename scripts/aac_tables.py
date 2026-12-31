"""Offline generator: `python scripts/aac_tables.py <directory> > candidate.rs`.

See docs/AAC-TABLES.md for pinned data sources and attribution. Only numerical
array literals are read; no third-party code needs to be compiled or executed.
"""
import hashlib
from itertools import accumulate
from pathlib import Path
import re
import sys


def pinned(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f'{path} is not the pinned libxaac table')
    return raw.decode('utf-8')


def books(raw):
    def numbers(label):
        section = raw.split('/*huff_' + label + '*/', 1)[1].split('/*', 1)[0]
        return [int(v, 16) for v in re.findall(r'0x[0-9a-fA-F]+', section)]

    for i, count in enumerate([121, 81, 81, 81, 81, 81, 81, 64, 64, 169, 169, 289]):
        suffix = str(i) if i else 'scf'
        codes = numbers('ctab' + suffix)
        if 1 <= i <= 10:
            odd = (i-1) // 2 * 2 + 1
            packed = numbers(f'ltab{odd}_{odd+1}')
            lens = [(v >> (8 if i % 2 else 0)) & 255 for v in packed]
        else:
            lens = numbers('ltab' + suffix)
        if len(lens) != count or len(codes) != count:
            raise ValueError(f'unexpected symbol count for book {i}')
        if any(not 1 <= n <= 19 or v >= 1 << n for n, v in zip(lens, codes)):
            raise ValueError(f'bad codeword length for book {i}')
        yield list(zip(lens, codes))


def trie(edges, words):
    """Store each two-child branch as two consecutive signed integers."""
    root = len(edges)
    edges.extend([None, None])
    for symbol, (length, value) in enumerate(words):
        node = root
        for shift in range(length-1, -1, -1):
            edge = node + ((value >> shift) & 1)
            if shift == 0:
                if edges[edge] is not None:
                    raise ValueError('duplicate word or prefix')
                edges[edge] = -symbol-1
            else:
                if edges[edge] is None:
                    edges[edge] = len(edges)
                    edges.extend([None, None])
                node = edges[edge]
                if node < 0:
                    raise ValueError('word extends an existing leaf')
    if None in edges or len(edges) >= 32768:
        raise ValueError('incomplete or oversized trie')
    return root


def boundaries(raw, rate, width):
    marker = rf'ixheaacd_sfb_{rate}_{width}\[(\d+)\]\s*=\s*\{{([^{{}}]+)\}}'
    found = re.search(marker, raw)
    values = [int(x) for x in re.findall(r'-?\d+', found[2])]
    if len(values) != int(found[1]) or values.pop() != -1 or sum(values) != width:
        raise ValueError(f'bad scalefactor bands {rate} {width}')
    if any(n <= 0 or n % 4 for n in values):
        raise ValueError('invalid band size')
    return list(accumulate(values, initial=0))


def output(name, ty, data):
    print(f'static {name}: [{ty}; {len(data)}] = [')
    for i in range(0, len(data), 16):
        print('    ' + ', '.join(map(str, data[i:i+16])) + ',')
    print('];')


def generate(folder):
    enc = pinned(folder/'ixheaace_rom.c', '2263c22c19d4170268172bf3e619ec4d9c9376503cd96a0de285ffb3873bbd8b')
    dec = pinned(folder/'ixheaacd_aac_rom.c', 'db5a3e1dc91cf7f837637c6af91e3a8f1f756638b6b1a1716d59929767ee87cf')
    edges = []
    roots = [trie(edges, words) for words in books(enc)]
    print('''// AAC-LC numerical tables adapted from libxaac by scripts/aac_tables.py.
// Copyright (C) 2018, 2023 The Android Open Source Project. Apache-2.0.
// Originally developed and contributed by Ittiam Systems Pvt. Ltd, Bangalore.
// Modified: rebuilt as prefix tries and cumulative bands. See docs/AAC-TABLES.md.
use crate::bits::Bits;

// Book zero returns scale-factor indices (bias 60), others return the
// spectral tuple's lexicographic index. Sign and escape bits follow the word.
pub fn symbol(bits: &mut Bits<'_>, book: usize) -> Option<usize> {
    if book >= ROOT.len() { return None; }
    let mut node = ROOT[book];
    for _ in 0..19 {
        let edge = EDGE[node + bits.bit()? as usize];
        if edge < 0 { return Some((-1 - edge) as usize); }
        node = edge as usize;
    }
    None
}

// Band edges for 1024-sample LC frames or each of eight 128-sample windows.
pub fn swb(rate: usize, short: bool) -> Option<&'static [usize]> {''')
    groups = [(96000, 96), (88200, 96), (64000, 64), (48000, 48), (44100, 48),
              (32000, 32), (24000, 24), (22050, 24), (16000, 16), (12000, 16),
              (11025, 16), (8000, 8), (7350, 8)]
    arrays = {}
    for group in dict.fromkeys(group for _, group in groups):
        short = {64: 96, 32: 48}.get(group, group)
        for key, width in [(short, 128), (group, 1024)]:
            arrays[f'B{key}_{width}'] = boundaries(dec, key, width)
        condition = ' || '.join(f'rate == {rate}' for rate, value in groups if value == group)
        print(f'    if {condition} {{')
        print(f'        if short {{ return Some(&B{short}_128[..]); }}')
        print(f'        return Some(&B{group}_1024[..]);')
        print('    }')
    print('    None\n}\n')
    for name, data in arrays.items():
        output(name, 'usize', data)
    output('ROOT', 'usize', roots)
    output('EDGE', 'i16', edges)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', newline='\n')
    generate(Path(sys.argv[1]))
