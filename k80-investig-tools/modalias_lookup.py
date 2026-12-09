#!/usr/bin/env python3
"""Look up which kernel module an alias would load, from a module tree's alias databases.

Usage: modalias_lookup.py MODULE_DIR < TABFILE
  MODULE_DIR: e.g. /lib/modules/6.8.0-40-generic (contains modules.alias, modules.builtin,
              modules.builtin.alias.bin)
  TABFILE:   lines of "LABEL<TAB>ALIAS" on stdin (e.g. PCI/USB modalias values).
Prints: LABEL, match kind (module/builtin), module name, matching alias. Read-only.
"""
import fnmatch
import struct
import sys


def star_match(alias, pat):
    """Linear-time wildcard match for patterns using only '*' (how kmod matches aliases).

    Avoids fnmatch, whose regex translation backtracks catastrophically on the
    11-wildcard USB alias patterns used by thousands of modules.
    """
    if any(c in pat for c in '?[]'):
        return fnmatch.fnmatchcase(alias, pat)
    p = a = 0
    star, mark = -1, 0
    la, lp = len(alias), len(pat)
    while a < la:
        if p < lp and pat[p] == alias[a]:
            p += 1
            a += 1
        elif p < lp and pat[p] == '*':
            star, mark = p, a
            p += 1
        elif star >= 0:
            p, mark, a = star + 1, mark + 1, mark + 1
        else:
            return False
    while p < lp and pat[p] == '*':
        p += 1
    return p == lp


def read_text_aliases(path):
    out = []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 3 and parts[0] == 'alias':
                    out.append((parts[1], parts[2]))
    except OSError:
        pass
    return out


def read_builtin_aliases(path):
    """modules.builtin.alias.bin: uint32 count, then (uint32 len, alias[len incl NUL], name[NUL])."""
    out = []
    try:
        with open(path, 'rb') as f:
            data = f.read()
        count = struct.unpack_from('<I', data, 0)[0]
        off = 4
        for _ in range(count):
            (ln,) = struct.unpack_from('<I', data, off)
            off += 4
            alias = data[off:off + ln].split(b'\0', 1)[0].decode('utf-8', 'replace')
            off += ln
            end = data.index(b'\0', off)
            name = data[off:end].decode('utf-8', 'replace')
            off = end + 1
            out.append((alias, name))
    except (OSError, struct.error, ValueError):
        pass
    return out


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    d = sys.argv[1]
    text = read_text_aliases(d + '/modules.alias')
    builtin = read_builtin_aliases(d + '/modules.builtin.alias.bin')
    print('%-22s %-9s %-26s %s' % ('LABEL', 'KIND', 'MODULE', 'MATCHED_ALIAS'))
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        label, _, alias = raw.partition('\t')
        hits = [(a, m) for (a, m) in text if star_match(alias, a)]
        if hits:
            for a, m in hits[:1]:
                print('%-22s %-9s %-26s %s' % (label, 'module', m, a))
            continue
        bhits = [(a, m) for (a, m) in builtin if star_match(alias, a)]
        if bhits:
            for a, m in bhits[:1]:
                print('%-22s %-9s %-26s %s' % (label, 'builtin', m, a))
            continue
        print('%-22s %-9s %-26s %s' % (label, 'NONE', '-', alias))


main()
