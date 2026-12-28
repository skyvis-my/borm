"""Argument parsing and dispatch for `bloodflow`.

Exit codes (stable, documented in cli/README.md):

    0   success
    1   generic error (bad input to a sibling, connection failure, IO problem)
    2   usage error (unknown command, invalid flags)
    3   invalid / failed verification (check, verify, benchmark regression gate)
    4   drift or pending work detected (drift, status --exit-code)
    5   confirmation required (destructive changes blocked)
    130 interrupted
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback

from . import CLI_NAME, __version__
from .commands import BY_NAME, COMMAND_MODULES, COMMAND_ORDER
from .context import Context
from .errors import EXIT_INTERRUPTED, EXIT_OK, EXIT_USAGE, CliError

EPILOG = """\
examples:
  bloodflow init --dialect sqlite --db-url dev.db
  bloodflow generate --name add_orders
  bloodflow migrate --db-url dev.db
  bloodflow status --json
  bloodflow studio --print
"""


def _global_options(parser, *, suppress_defaults: bool) -> None:
    """Add the shared flags to a parser.

    Subcommand copies suppress their defaults so a flag given before the command
    name survives the subparser pass instead of being reset to None/False.
    """
    unset = argparse.SUPPRESS if suppress_defaults else None
    off = argparse.SUPPRESS if suppress_defaults else False
    group = parser.add_argument_group("global options")
    group.add_argument("--config", dest="config", default=unset, metavar="PATH",
                       help="path to bloodflow.json (or a directory containing one)")
    group.add_argument("--json", dest="json_mode", action="store_true", default=off,
                       help="machine readable output")
    group.add_argument("-q", "--quiet", action="store_true", default=off, help="suppress progress and notes")
    group.add_argument("-v", "--verbose", action="store_true", default=off, help="verbose diagnostics on stderr")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bloodflow",
        description="Bloodflow: typed SQL and migrations tooling for Blood (PLAN.md scope 17).",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="%s-cli %s" % (CLI_NAME, __version__))
    _global_options(parser, suppress_defaults=False)
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    modules = {module.NAME: module for module in COMMAND_MODULES}
    for name in COMMAND_ORDER:
        module = modules[name]
        help_text = getattr(module, "HELP", "")
        sub = subparsers.add_parser(name, help=help_text, description=module.DESCRIPTION or help_text,
                                    formatter_class=argparse.RawDescriptionHelpFormatter)
        sub.set_defaults(command_name=name)
        _global_options(sub, suppress_defaults=True)
        module.add_arguments(sub)
    return parser


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    module = BY_NAME[args.command]
    context = Context(
        command=args.command,
        config_path=args.config,
        json_mode=args.json_mode,
        quiet=args.quiet,
        verbose=args.verbose,
    )
    try:
        result = module.run(args, context)
        return EXIT_OK if result is None else int(result)
    except CliError as exc:
        _report_error(context, exc)
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover - interactive
        context.stderr.write("interrupted\n")
        return EXIT_INTERRUPTED
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        if context.verbose:
            traceback.print_exc()
        _report_error(context, CliError("%s: %s" % (type(exc).__name__, exc),
                                         hint="Re-run with --verbose for the traceback."))
        return 1
    finally:
        context.close()


def _report_error(context: Context, exc: CliError) -> None:
    """One document on stdout (--json) or one error block on stderr, never both."""
    if context.json_mode:
        payload = {"ok": False, "command": context.command, "error": exc.message}
        payload.update({key: value for key, value in exc.data.items() if key not in payload})
        if exc.hint:
            payload["hint"] = exc.hint
        payload["exitCode"] = exc.exit_code
        context.stdout.write(json.dumps(payload, indent=2, sort_keys=False, default=str) + "\n")
        return
    context.stderr.write("error: %s\n" % exc.message)
    for line in exc.detail:
        context.stderr.write("  %s\n" % line)
    if exc.hint and not context.quiet:
        context.stderr.write("hint: %s\n" % exc.hint)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
