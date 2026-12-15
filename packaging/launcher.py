"""PyInstaller entry script for FlowiseBackup.exe."""
import sys

from flowise_backup.app import main

if __name__ == '__main__':
    sys.exit(main())
