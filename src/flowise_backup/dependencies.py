"""Heuristic dependency map between flows and other backed-up resources."""
from __future__ import annotations

import json
import re

from .client import UUID_RE
from .resources import ROUTES
from .serialization import graph

VAR_RE = re.compile(r'\$vars\.([\w-]+)|\{\{\s*\$vars\.([\w-]+)\s*\}\}')


def dependency_map(collections):
    lookup = {r['id'].lower(): (category, r.get('name') or '') for category, rows in collections.items() for r in rows}
    variables = {r.get('name'): r['id'] for r in collections.get('variables', []) if r.get('name')}
    result = []
    for category, rows in collections.items():
        if not ROUTES[category][1]:
            continue
        for row in rows:
            data = graph(row)
            text = json.dumps(data, ensure_ascii=False)
            ids = {x.lower() for x in UUID_RE.findall(text)} - {row['id'].lower()}
            # UUIDs may also identify nodes, credentials or unrelated objects.
            refs = [{'id': x, 'category': lookup[x][0], 'name': lookup[x][1]} for x in sorted(ids & lookup.keys())]
            names = sorted({a or b for a, b in VAR_RE.findall(text)})
            result.append({'flowId': row['id'], 'knownUuidReferences': refs,
                           'unclassifiedUuids': sorted(ids - lookup.keys()),
                           'variableReferences': [{'name': n, 'id': variables.get(n)} for n in names]})
    return {'method': 'heuristic UUID and $vars.name matching in flowData; not exhaustive', 'flows': result}
