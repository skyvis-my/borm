"""Bloodflow command line interface (PLAN.md scope 17).

Pure Python standard library. The CLI is an integrator: schema serialization
lives in `snapshots`, catalog reads in `introspect`, comparison in `diff` and
applied history in `migrate`. This package owns argument handling, project
configuration, migration directory bookkeeping, safety gates, human and JSON
output, local Studio and the offline verification harness.
"""

from __future__ import annotations

__version__ = "0.1.0"

CLI_NAME = "bloodflow"

__all__ = ["__version__", "CLI_NAME"]
