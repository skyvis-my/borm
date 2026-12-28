"""What each diagnostic code means and how to clear it.

`gen.py explain` reads this table, so a user who hits an unfamiliar code has one place to ask what
it wanted. The exact message text lives at the call site; this file carries the *remedy*, which is
the part a message cannot always fit.

`tool/tests/test_codes.py` asserts this table and the codes actually raised agree in both
directions, so a new code cannot ship undocumented and a removed one cannot linger.
"""

from __future__ import annotations

# input loading
#
# Table, column and query names are never rejected for shape: the emitter sanitizes them into legal
# identifiers and `name_collision` reports the inputs that collapse onto one. A group name is the
# exception because it becomes a namespace segment verbatim.
LOADING: dict[str, str] = {
    "missing_file": "the named input file does not exist; paths resolve from the working directory",
    "unreadable_file": "the file exists but could not be read",
    "not_utf8": "inputs must be UTF-8 text",
    "bad_json": "the file is not valid JSON, or is JSON of a shape the input contract does not allow",
    "bad_input_list": "a tables or queries file is not a list of entry objects",
    "bad_config": "the --config file is not an object with a non-empty \"groups\" list",
    "bad_group_entry": "a config group is missing a string \"name\"",
    "bad_group_name": "a group name would not be a legal namespace segment, so it cannot become one",
    "duplicate_group": "two config entries name the same group, so they would fight over one manifest",
    "missing_group": "generate was called with neither --group nor --config",
    "missing_inputs": "the group named no --tables and no --queries, so it would generate nothing",
    "bad_table_entry": "a table entry is not an object with a name and a columns list",
    "missing_table_name": "a table entry has no \"name\"",
    "duplicate_table": "two tables in one group have the same name",
    "bad_column_list": "a table's \"columns\" is not a list",
    "missing_column_name": "a column entry has no \"name\"",
    "bad_column": "a column entry has a field of the wrong JSON type",
    "duplicate_column": "two columns of one table have the same name",
    "missing_type": "a column or parameter has no \"type\"",
    "bad_query_entry": "a query entry is not an object",
    "missing_query_name": "a query entry has no \"name\"",
    "duplicate_query": "two queries in one group have the same name",
    "missing_sql": "a query entry has no \"sql\"",
    "bad_declared_column": "a declared output column is neither an object nor a \"name:type\" string",
    "bad_param_list": "a query's \"params\" is not a list",
    "bad_param": "a parameter entry has the wrong shape",
    "missing_param_name": "a parameter entry has no \"name\"",
    "duplicate_param": "two parameters of one query have the same name",
    # compilation
    "unsupported_type": "the declared SQL type has no Blood representation; the build stops rather "
                        "than inventing one",
    "ignored_modifier": "a type modifier (such as a varchar length) is recorded but cannot change the "
                        "Blood type",
    "mapped_unknown_type": "an unknown type was mapped to text by --on-unknown text; prefer fixing the "
                           "type or adding it to sqltypes.TYPE_NAMES",
    "mixed_placeholder_style": "one query mixes $n and ? markers; both dialects are baked from one list",
    "zero_slot": "a marker numbered 0 exists; slots are 1-based in both dialects",
    "extra_placeholder": "the SQL has more markers than the query declares parameters for",
    "unused_parameter": "a declared parameter is never referenced by a marker",
    "unsupported_join": "the query uses a join form whose nullability the tool cannot derive "
                        "(FULL, NATURAL, or a join without a condition it can read)",
    "unresolved_table": "a FROM/JOIN reference names no declared table and is not a CTE or subquery "
                        "the tool can see",
    "anonymous_subquery": "a FROM subquery has no alias, so its columns cannot be qualified",
    "unknown_column": "a projected column is in no table in the query's FROM scope",
    "ambiguous_column": "an unqualified column exists in more than one table in scope",
    "unlabeled_projection": "a projected expression has no name the tool can use, so it needs an alias",
    "bad_alias": "a projection alias is not usable as a Blood identifier source",
    "bad_column_ref": "a qualified column reference is malformed",
    "star_without_table": "SELECT * cannot be expanded because the query has no resolvable FROM table",
    "unknown_table_alias": "a qualified column names an alias that is not in the FROM scope",
    "unresolved_projection": "a projection is an expression the tool cannot type without a database, "
                             "so its type must be declared",
    "no_select_list": "the statement has no SELECT list the tool can read",
    "extra_declared_column": "a declared output column matches nothing in the SELECT list",
    "projection_type_mismatch": "a declared output column type disagrees with the one derived from the "
                                "schema",
    "projection_nullability_mismatch": "a declared nullability disagrees with the one derived from the "
                                       "schema and its joins",
    "duplicate_projection_label": "two projections share a name, so the later field gets a numeric "
                                  "suffix; alias the SQL to fix it",
    # writing
    "name_collision": "two inputs would generate the same public Blood name",
    "foreign_output": "the output directory holds .blood files this generator never wrote",
    "unreadable_manifest": "the incremental manifest could not be parsed, so everything is rewritten",
    "output_drift": "--check found output that does not match its inputs; nothing was written",
    "write_failed": "rendering succeeded but the file could not be written",
    "unknown_output": "--print named a file this group does not render; the available names are listed",
}


def all_codes() -> dict[str, str]:
    return dict(LOADING)


def summary(code: str) -> str | None:
    return LOADING.get(code)
