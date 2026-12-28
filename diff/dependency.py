"""Foreign-key dependency ordering.

Creation has to run parents-first and drops have to run children-first, otherwise
PostgreSQL refuses the statement. Mutual dependencies (``a.b_id -> b.id`` and
``b.a_id -> a.id``, or a new table referencing itself through a nullable column)
cannot be satisfied by ordering alone, so the offending constraints are reported
as *deferred* and the caller emits them as ``ALTER TABLE ... ADD CONSTRAINT`` after
every table in the cycle exists.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from .schema import ForeignKey, Schema, Table


def _graph(schema: Schema) -> dict[str, set[str]]:
    """table -> names of other in-document tables it depends on."""
    known = {t.name.lower(): t.name for t in schema.tables}
    edges: dict[str, set[str]] = {name: set() for name in known.values()}
    for table in schema.tables:
        for fk in table.foreign_keys:
            target = known.get(fk.ref_table.lower())
            if target is not None and target.lower() != table.name.lower():
                edges[table.name].add(target)
    return edges


def order_creations(schema: Schema, create: Sequence[Table]) -> tuple[list[Table], list[tuple[Table, ForeignKey]]]:
    """Topologically order ``create``; return the ordering plus deferred constraints."""
    names = [t.name for t in create]
    by_name = {t.name: t for t in create}
    existing = {t.name.lower() for t in schema.tables if t.name not in by_name}
    original_index = {name: i for i, name in enumerate(names)}
    edges = _graph(schema)

    pending = {name: {dep for dep in edges[name] if dep in by_name} for name in names}
    deferred: list[tuple[Table, ForeignKey]] = []
    ordered: list[Table] = []
    done: set[str] = set()

    while len(done) < len(names):
        ready = sorted((n for n in names if n not in done and not pending[n]), key=lambda n: original_index[n])
        if not ready:
            # Cycle: create the first remaining table without the constraints that
            # point at its peers, then add them back once everyone exists.
            stuck = sorted((n for n in names if n not in done), key=lambda n: original_index[n])
            victim = stuck[0]
            for dep in sorted(pending[victim]):
                for fk in by_name[victim].foreign_keys:
                    if fk.ref_table.lower() == dep.lower():
                        deferred.append((by_name[victim], fk))
                        pending[victim].discard(dep)
                        break
            continue
        for name in ready:
            ordered.append(by_name[name])
            done.add(name)
            for other in names:
                if other not in done:
                    pending[other].discard(name)
    return ordered, deferred


def order_drops(schema: Schema, names: Iterable[str]) -> list[str]:
    """Children before parents, so PostgreSQL can drop the referencing tables first.

    A table that depends on another is dropped first, i.e. a post-order depth first
    walk over the dependency edges, reversed. Cycles are broken by the ``path`` guard.
    """
    targets = [n for n in names]
    lowered = {n.lower() for n in targets}
    edges = {k: v for k, v in _graph(schema).items() if k.lower() in lowered}
    sequence: list[str] = []
    seen: set[str] = set()

    def walk(name: str, path: frozenset[str]) -> None:
        if name.lower() in seen:
            return
        seen.add(name.lower())
        for dep in sorted(edges.get(name, ()), key=str.lower):
            if dep.lower() not in lowered or dep.lower() in path:
                continue
            walk(dep, path | {name.lower()})
        sequence.append(name)

    for name in targets:
        walk(name, frozenset())
    return list(reversed(sequence))


def find_cycles(schema: Schema) -> list[list[str]]:
    """Dependency loops, reported as sorted unique member lists."""
    edges = _graph(schema)
    cycles: list[list[str]] = []
    seen: set[frozenset[str]] = set()

    def walk(node: str, path: list[str], visited: set[str]) -> None:
        for dep in sorted(edges.get(node, ())):
            if dep in path:
                loop = frozenset(path[path.index(dep):] + [dep])
                if loop not in seen:
                    seen.add(loop)
                    cycles.append(sorted(loop))
                continue
            if dep in visited:
                continue
            visited.add(dep)
            walk(dep, path + [dep], visited)

    for start in sorted(edges):
        walk(start, [start], {start})
    return cycles
