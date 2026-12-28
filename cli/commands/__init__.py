"""Command registry for PLAN.md scope 17.

Every module exposes NAME, HELP, DESCRIPTION, add_arguments(parser) and
run(args, ctx) -> exit code (0 when it returns None).
"""

from __future__ import annotations

from . import (baseline, benchmark, check, diff, drift, explain, export, generate, init, migrate, plan, pull,
               push, status, studio, verify)

COMMAND_MODULES = [init, generate, plan, migrate, status, check, pull, push, diff, drift, baseline, verify, export,
                   explain, benchmark, studio]
COMMAND_ORDER = [module.NAME for module in COMMAND_MODULES]
BY_NAME = {module.NAME: module for module in COMMAND_MODULES}

__all__ = ["COMMAND_MODULES", "COMMAND_ORDER", "BY_NAME"]
