#!/usr/bin/env python3
"""Packs places.json for download, and refuses to publish a list that looks broken."""
import gzip, hashlib, json, sys

data = open('out/places.json', 'rb').read()
j = json.loads(data)
count = len(j['p'])
e0 = sum(len(r) > 6 and bool(r[6]) for r in j['p'])
det = sum(len(r) > 7 for r in j['p'])
if len(data) > 19 * 1024 * 1024:   # the unit's updater refuses over 20 MB unpacked
    sys.exit('not publishing: places.json is %.1f MB' % (len(data) / 1048576))
if count < 50000 or e0 < 100 or j['date'] == 'unknown':
    sys.exit('not publishing: %d places, %d ethanol-free, map date %s' % (count, e0, j['date']))
with open('out/places.json.gz', 'wb') as f:
    f.write(gzip.compress(data, 9))
with open('out/meta.json', 'w') as f:
    json.dump({'v': 1, 'date': j['date'], 'built': j['built'], 'count': count, 'ethanol_free': e0,
               'details': det, 'sha256': hashlib.sha256(data).hexdigest()}, f)
print('ready: %d places, %d ethanol-free, %d with details, map date %s' % (count, e0, det, j['date']))
