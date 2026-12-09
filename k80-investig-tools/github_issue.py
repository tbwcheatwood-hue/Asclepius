#!/usr/bin/env python3
"""Print a GitHub issue/pull request, or a list of comments, from JSON read on stdin.

Usage: curl .../issues/13          | github_issue.py [MAX_CHARS]
       curl .../issues/13/comments | github_issue.py [MAX_CHARS]
"""
import sys

MAX = int(sys.argv[1]) if len(sys.argv) > 1 else 1500

try:
    import json
except ImportError:  # pragma: no cover
    sys.exit('json module unavailable')

data = json.loads(sys.stdin.read())


def show(item):
    user = (item.get('user') or {}).get('login', '?')
    date = (item.get('created_at') or '')[:10]
    title = item.get('title')
    state = item.get('state')
    print('--- %s | %s | %s%s' % (
        date, user, ('[%s] ' % state) if state else '',
        ('%s' % title) if title else '(comment)'))
    body = (item.get('body') or '').strip()
    if len(body) > MAX:
        body = body[:MAX] + '\n[...truncated %d chars...]' % (len(body) - MAX)
    print(body.replace('\r', ''))
    print()


if isinstance(data, list):
    for c in data:
        show(c)
elif isinstance(data, dict) and 'message' in data and 'number' not in data:
    print('API result:', data.get('message'))
else:
    show(data)
