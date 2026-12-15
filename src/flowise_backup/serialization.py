"""Writing records to disk in the original backup directory layout."""
from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import BackupError
from .resources import VARIABLE_METADATA_FIELDS


def graph(record):
    """Return the parsed flowData of a flow record, requiring nodes/edges arrays."""
    value = record.get('flowData')
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        raise BackupError('Invalid flowData JSON') from None
    if not isinstance(value, dict) or not all(isinstance(value.get(k), list) for k in ('nodes', 'edges')):
        raise BackupError('flowData missing nodes/edges arrays')
    return value


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def file_name(row) -> str:
    name = re.sub(r'[^\w.-]+', '_', str(row.get('name') or 'record')).strip(' ._')[:60] or 'record'
    return f'{name}_{row["id"]}.json'


def variable_metadata(rows):
    """Keep only allow-listed variable fields; the value is never written."""
    return [{k: v for k, v in r.items() if k in VARIABLE_METADATA_FIELDS} for r in rows]


def export_collection(folder: Path, category: str, rows, kind) -> None:
    """Write all_records.json, records/ and (for flows) graphs/ for one category."""
    # Validate graphs and serializability before writing any files for this category.
    graphs = [graph(r) for r in rows] if kind else []
    try:
        json.dumps([rows, graphs], allow_nan=False)
    except ValueError:
        raise BackupError('Records contain values that cannot be saved as JSON') from None
    save_json(folder / category / 'all_records.json', rows)
    for i, row in enumerate(rows):
        name = file_name(row)
        save_json(folder / category / 'records' / name, row)
        if kind:
            save_json(folder / category / 'graphs' / name, graphs[i])
