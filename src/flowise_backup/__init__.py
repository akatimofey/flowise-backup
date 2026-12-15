"""Flowise Backup: read-only Flowise workspace configuration backup for Windows."""

APP_NAME = 'Flowise Backup'
APP_SUBTITLE = 'Workspace Configuration Backup'
__version__ = '1.0.0-alpha.1'

# Backup format version written to manifest.json. It stays equal to the
# original flowise_workspace_backup.py engine so existing tooling that
# reads the manifest keeps working.
BACKUP_FORMAT_VERSION = '2.4'
