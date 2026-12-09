#!/usr/bin/env python3
"""Print selected fields from a Debian Packages[.xz] index for packages whose name matches a regex.

Read-only: takes the index path and a regex as arguments and prints to stdout.
"""
import lzma
import re
import sys

DEFAULT_FIELDS = ['Package', 'Source', 'Version', 'Depends', 'Pre-Depends',
                  'Filename', 'Size', 'SHA256']


def load(path):
    with open(path, 'rb') as f:
        data = f.read()
    if path.endswith('.xz'):
        data = lzma.decompress(data)
    text = data.decode('utf-8', 'replace')
    for para in re.split(r'\n\s*\n', text):
        if not para.strip():
            continue
        fields, key = {}, None
        for line in para.split('\n'):
            if line[:1].isspace() and key:
                fields[key] += '\n' + line
            elif ':' in line:
                key, _, val = line.partition(':')
                fields[key] = val.strip()
        yield fields


def main():
    if len(sys.argv) < 3:
        sys.exit('usage: pkgindex.py PACKAGES_FILE REGEX [FIELD,FIELD,...]')
    path, pat = sys.argv[1], sys.argv[2]
    want = sys.argv[3].split(',') if len(sys.argv) > 3 else DEFAULT_FIELDS
    rx = re.compile(pat)
    for f in load(path):
        if rx.fullmatch(f.get('Package', '')):
            for k in want:
                if k in f:
                    print(f'{k}: {f[k]}')
            print('---')


main()
