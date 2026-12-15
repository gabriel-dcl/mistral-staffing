"""Backward-compatible shortcut delegating to `evals.sync_datasets.export_to_xlsx()`."""

from evals.sync_datasets import export_to_xlsx

if __name__ == "__main__":
    export_to_xlsx()
