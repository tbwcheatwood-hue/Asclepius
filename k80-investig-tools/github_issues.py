#!/usr/bin/env python3
"""List issues/pull requests of a GitHub repository from JSON read on stdin.

Usage: curl ... | github_issues.py [REGEX]
Prints number, kind, state, date, comment count and title; with REGEX only matching titles.
"""
import re
import sys

try:
    import json
except ImportError:  # pragma: no cover
    sys.exit('json module unavailable')

data = json.loads(sys.stdin.read())
if not isinstance(data, list):
    print('API result:', data.get('message'))
    sys.exit(0)

pattern = re.compile(sys.argv[1], re.I) if len(sys.argv) > 1 else None
print('total issues+PRs fetched:', len(data))
for item in data:
    kind = 'PR ' if 'pull_request' in item else 'ISS'
    line = '%s #%-3d [%s] %s c=%-3d %s' % (
        kind, item['number'], item['state'], item['created_at'][:10],
        item.get('comments', 0), item['title'][:120])
    if pattern is None or pattern.search(item['title']):
        print(line)
