#!/usr/bin/env python3
"""Extract the embedded core dump from an apport .crash file for offline inspection.

Usage: apport_core.py CRASH_FILE OUTPUT_CORE_FILE
Read-only with respect to the crash file; writes only OUTPUT_CORE_FILE.

Apport stores the dump as a field shaped like:

    CoreDump: base64
     <gzip-compressed core, base64, in lines of arbitrary length>
     ...

The first line is only the "base64" marker; each continuation line starts with one
space. So: drop the marker, strip one leading space per line, join, decode, gunzip.
"""
import base64
import gzip
import sys


def main():
    if len(sys.argv) != 3:
        sys.exit('usage: apport_core.py CRASH_FILE OUTPUT_CORE_FILE')
    src, dst = sys.argv[1], sys.argv[2]
    chunks = []
    with open(src, 'rb') as f:
        collecting = False
        for raw in f:
            if raw.startswith(b'CoreDump: '):
                first = raw[len(b'CoreDump: '):].strip()
                if first != b'base64':
                    sys.exit('unexpected CoreDump encoding marker: %r' % first)
                collecting = True
            elif collecting and raw[:1] == b' ':
                # Every line is an independent base64 unit (own padding), so decode
                # it on its own and concatenate the decoded bytes.
                line = raw[1:].strip()
                if line:
                    chunks.append(base64.b64decode(line))
            elif collecting:
                break          # blank line or next field ends the block
    if not chunks:
        sys.exit('no CoreDump field in %s' % src)
    core = gzip.decompress(b''.join(chunks))
    with open(dst, 'wb') as out:
        out.write(core)
    print('wrote %d bytes to %s' % (len(core), dst))


main()
