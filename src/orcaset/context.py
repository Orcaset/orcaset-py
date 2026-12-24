# Copyright (c) 2026 Orcaset Inc.
# SPDX-License-Identifier: SSPL-1.0

from __future__ import annotations

import builtins
from collections import deque
from collections.abc import Callable, Generator, Hashable
from dataclasses import dataclass, field
from types import GeneratorType
from typing import Any, NoReturn, cast, overload

from orcaset.rule import _UNIT, Effect, Iterate, KeyedRule, KeyedVal, Rule, Val
from orcaset.series import Cons, Series

type RuleKey = tuple[int, Hashable]
type Target = KeyedRule[Any, Any] | Rule[Any]
type KeyedRuleRef[K: Hashable] = tuple[KeyedRule[K, Any], K]
"""A keyed rule paired with one of its keys, naming a single cell."""


_MISSING: Any = object()


class CycleError(RuntimeError):
    """Raised when a demand cycle is detected and no iterate policy was given."""

    def __init__(self, path: tuple[RuleKey, ...], *, names: dict[int, str] | None = None) -> None:
        self.path = path
        names = names or {}
        parts = " -> ".join(
            _format_cell(names.get(cell[0], str(cell[0])), cell[1]) for cell in path
        )
        super().__init__(f"Demand cycle: {parts}")


class ConvergenceError(RuntimeError):
    """Raised when a cyclic demand does not converge within ``max_iter``.

    ``values`` is the cut cell's seed followed by each computed iterate.
    ``residuals[i]`` is ``distance(values[i], values[i + 1])``. Inspect them
    to see oscillation, blow-up, or a slow crawl. ``seeded_residuals`` holds
    the last residual and tolerance for every seeded cell observed this
    iteration. ``unobserved`` names seeded cells that were not demanded.
    """

    def __init__(
        self,
        cell: RuleKey,
        *,
        iterations: int,
        residual: float,
        tol: float,
        values: tuple[Any, ...],
        residuals: tuple[float, ...],
        names: dict[int, str] | None = None,
        seeded_residuals: tuple[tuple[RuleKey, float, float], ...] = (),
        unobserved: tuple[RuleKey, ...] = (),
    ) -> None:
        self.cell = cell
        self.iterations = iterations
        self.residual = residual
        self.tol = tol
        self.values = values
        self.residuals = residuals
        self.seeded_residuals = seeded_residuals
        self.unobserved = unobserved
        names = names or {}
        label = _format_cell(names.get(cell[0], str(cell[0])), cell[1])
        history = _history_lines(values, residuals)
        if len(seeded_residuals) <= 1 and not unobserved:
            lines = [
                (
                    f"Failed to converge {label} after {iterations} iterations "
                    f"(distance={residual}, tol={tol})"
                ),
                *history,
            ]
        else:
            lines = [f"Failed to converge after {iterations} iterations"]
            for seeded_cell, seeded_residual, seeded_tol in seeded_residuals:
                seeded_label = _format_cell(
                    names.get(seeded_cell[0], str(seeded_cell[0])), seeded_cell[1]
                )
                met = "met" if seeded_residual < seeded_tol else "not met"
                lines.append(
                    f"  {seeded_label}: distance={seeded_residual}, tol={seeded_tol} ({met})"
                )
            for missing in unobserved:
                missing_label = _format_cell(names.get(missing[0], str(missing[0])), missing[1])
                lines.append(f"  {missing_label}: not observed this iteration")
            lines.append(f"  cut {label}:")
            lines.extend(history)
        super().__init__("\n".join(lines))


@dataclass(frozen=True, slots=True)
class DepNode:
    """A node in a demand dependency tree."""

    name: str
    key: Hashable
    value: Any
    deps: tuple[DepNode, ...] = ()

    def __str__(self) -> str:
        return self.format()

    def format(self, *, indent: str = "  ") -> str:
        """Render this node and its dependencies as an indented tree."""
        return "\n".join(self._lines(indent, 0))

    def _lines(self, indent: str, depth: int) -> list[str]:
        prefix = indent * depth
        lines = [f"{prefix}{_format_cell(self.name, self.key)} = {self.value!r}"]
        for dep in self.deps:
            lines.extend(dep._lines(indent, depth + 1))
        return lines


def _format_cell(name: str, key: Hashable) -> str:
    if key is _UNIT:
        return name
    return f"{name}@{key!r}"


_HISTORY_HEAD = 8
_HISTORY_TAIL = 12
_HISTORY_ALL = _HISTORY_HEAD + _HISTORY_TAIL


def _history_lines(values: tuple[Any, ...], residuals: tuple[float, ...]) -> list[str]:
    """Render seed + iterates; omit a middle span when the trace is long."""
    lines = [f"  0: {values[0]!r}"]
    for index, (value, residual) in enumerate(zip(values[1:], residuals, strict=True), start=1):
        lines.append(f"  {index}: {value!r}  distance={residual}")
    if len(lines) <= _HISTORY_ALL:
        return lines
    omitted = len(lines) - _HISTORY_HEAD - _HISTORY_TAIL
    return [
        *lines[:_HISTORY_HEAD],
        f"  ... ({omitted} iterates omitted) ...",
        *lines[-_HISTORY_TAIL:],
    ]


def _values_equal(old: Any, new: Any) -> bool:
    if old is new:
        return True
    if type(old) is not type(new):
        return False
    try:
        return bool(old == new)
    except TypeError, ValueError:
        return False


@dataclass(slots=True)
class _Cell:
    value: Any
    verified_at: int
    changed_at: int
    last_used_rev: int
    deps: tuple[RuleKey, ...] = ()


@dataclass(slots=True)
class _SCC:
    members: frozenset[RuleKey]
    external_deps: tuple[RuleKey, ...]
    verified_at: int


@dataclass(slots=True)
class _VerifyFrame:
    cell: RuleKey
    verified_at: int
    deps: tuple[RuleKey, ...]
    index: int = 0
    scc: _SCC | None = None
    expanded_scc: bool = False


class _VerifyCycle(Exception):
    def __init__(self, cell: RuleKey) -> None:
        super().__init__(cell)
        self.cell = cell


@dataclass(slots=True)
class _FixedPoint:
    cut: RuleKey
    specs: dict[RuleKey, Iterate[Any]]
    prev: dict[RuleKey, Any]
    iteration: int = 0
    written: list[RuleKey] = field(default_factory=list)
    guesses: list[Any] = field(default_factory=list)
    residuals: list[float] = field(default_factory=list)
    last_residuals: dict[RuleKey, float] = field(default_factory=dict)
    unobserved: tuple[RuleKey, ...] = ()


class Context:
    def __init__(self, *, tol: float = 1e-9, max_iter: int = 1000) -> None:
        self._tol = tol
        self._max_iter = max_iter
        self._revision: int = 1
        self._cells: dict[RuleKey, _Cell] = {}
        self._overrides: dict[RuleKey, Any] = {}
        self._sccs: dict[RuleKey, _SCC] = {}
        self._targets: dict[int, Target] = {}
        self._verifying: dict[RuleKey, tuple[int, int]] = {}
        self._verify_floors: list[int] = []
        self._old_entries: dict[RuleKey, _Cell] = {}
        self._stack: list[RuleKey] = []
        self._on_stack: set[RuleKey] = set()
        self._pending_spec: dict[RuleKey, Iterate[Any]] = {}
        self._fp: dict[RuleKey, _FixedPoint] = {}

    def get_at[K: Hashable, V](self, rule: KeyedRule[K, V], key: K) -> V:
        return self._resolve(rule, key, lambda: rule.compute(key))

    def get[V](self, rule: Rule[V]) -> V:
        return self._resolve(rule, _UNIT, lambda: rule.compute())

    def set[V](self, rule: Val[V], value: V) -> None:
        """Override a ``Val`` rule's value in this context."""
        if self._on_stack or self._verifying:
            raise RuntimeError("cannot mutate context while resolving")
        if not isinstance(rule, Val):
            raise TypeError(f"expected Val, got {type(rule).__name__}")
        cell: RuleKey = (rule._id, _UNIT)
        if cell in self._overrides:
            current: Any = self._overrides[cell]
        elif cell in self._cells:
            current = self._cells[cell].value
        else:
            current = rule.value
        self._apply_override(rule, cell, current, value)

    def set_at[K: Hashable, V](self, rule: KeyedVal[K, V], key: K, value: V) -> None:
        """Override a ``KeyedVal`` rule's value at ``key`` in this context."""
        if self._on_stack or self._verifying:
            raise RuntimeError("cannot mutate context while resolving")
        if not isinstance(rule, KeyedVal):
            raise TypeError(f"expected KeyedVal, got {type(rule).__name__}")
        cell: RuleKey = (rule._id, key)
        if cell in self._overrides:
            current: Any = self._overrides[cell]
        elif cell in self._cells:
            current = self._cells[cell].value
        else:
            current = rule.values.get(key, _MISSING)
        self._apply_override(rule, cell, current, value)

    def _apply_override(self, rule: Target, cell: RuleKey, current: Any, value: Any) -> None:
        self._overrides[cell] = value
        self._targets[rule._id] = rule
        if current is not _MISSING and _values_equal(current, value):
            return
        self._revision += 1
        self._old_entries.clear()
        rev = self._revision
        self._cells[cell] = _Cell(value=value, verified_at=rev, changed_at=rev, last_used_rev=rev)

    def sweep(self, *, keep_revisions: int = 1) -> int:
        """Evict cached cells unused for at least ``keep_revisions`` revisions.

        Overridden input cells are never evicted. Passing ``keep_revisions=0``
        evicts every non-overridden cell. Returns the number of evicted cells.
        """
        if self._on_stack or self._verifying:
            raise RuntimeError("cannot sweep context while resolving")
        if keep_revisions < 0:
            raise ValueError(f"keep_revisions must be non-negative, got {keep_revisions}")
        overrides = self._overrides
        cells = self._cells
        sccs = self._sccs
        cutoff = self._revision - keep_revisions
        to_evict: set[RuleKey] = set()
        for key, entry in cells.items():
            if key in overrides:
                continue
            if keep_revisions == 0 or entry.last_used_rev <= cutoff:
                to_evict.add(key)
        for key in list(to_evict):
            scc = sccs.get(key)
            if scc is not None:
                to_evict.update(scc.members)
        evicted = 0
        for key in to_evict:
            if cells.pop(key, None) is not None:
                evicted += 1
            sccs.pop(key, None)
        self._old_entries.clear()
        live_ids = {key[0] for key in cells}
        live_ids.update(key[0] for key in overrides)
        for rule_id in list(self._targets):
            if rule_id not in live_ids:
                del self._targets[rule_id]
        return evicted

    @overload
    def dependencies[V](self, rule: Rule[V], *, structural: bool = False) -> DepNode: ...

    @overload
    def dependencies[K: Hashable, V](
        self,
        rule: KeyedRule[K, V],
        key: K,
        *,
        structural: bool = False,
    ) -> DepNode: ...

    def dependencies(
        self,
        rule: Rule[Any] | KeyedRule[Any, Any],
        key: Hashable = _MISSING,
        *,
        structural: bool = False,
    ) -> DepNode:
        """Resolve a rule, then return its dependency tree.

        A keyed rule is passed with its key. An unkeyed rule is passed alone.
        Internal chain traversal rules are folded by default. Pass
        ``structural=True`` for the full scheduler-level tree.
        """
        if isinstance(rule, KeyedRule):
            if key is _MISSING:
                raise TypeError("keyed rule requires a key")
            self.get_at(rule, key)
            return self._dep_node((rule.id, key), seen=set(), structural=structural)
        if key is not _MISSING:
            raise TypeError("unkeyed rule does not take a key")
        self.get(rule)
        return self._dep_node((rule.id, _UNIT), seen=set(), structural=structural)

    def depends_on[SK: Hashable, TK: Hashable](
        self,
        source: Rule[Any] | KeyedRuleRef[SK],
        target: Rule[Any] | KeyedRuleRef[TK],
    ) -> bool:
        """Whether ``source`` depends on ``target``.

        ``source`` is resolved first so the demand graph is complete. A cell
        depends on itself only through a demand cycle. A ``(series, key)``
        target names the series' value at ``key`` however it was realized:
        the query cell, or the stored cell when ``key`` is one of the series'
        own keys and the chain was unfolded that far.
        """
        start = self._materialize(source)
        return self._search(start, self._goals(target)) is not None

    def path_to[SK: Hashable, TK: Hashable](
        self,
        source: Rule[Any] | KeyedRuleRef[SK],
        target: Rule[Any] | KeyedRuleRef[TK],
        *,
        structural: bool = False,
    ) -> tuple[DepNode, ...] | None:
        """Shortest demand path from ``source`` to ``target``, or ``None``.

        Nodes run from ``source`` to ``target``.
        Ties are broken by rule name, key, and id. Structural rules are
        dropped from the interior by default. Pass ``structural=True`` to keep
        them. The final node is reported at the address ``target`` names,
        even when the walk arrives at a series' stored cell.
        """
        start = self._materialize(source)
        path = self._search(start, self._goals(target))
        if path is None:
            return None
        nodes = [self._path_node(path[0])]
        for cell in path[1:-1]:
            if structural or not self._targets[cell[0]].structural:
                nodes.append(self._path_node(cell))
        nodes.append(self._goal_node(path[-1], target))
        return tuple(nodes)

    def _evict_cell(self, cell: RuleKey) -> None:
        scc = self._sccs.get(cell)
        if scc is not None:
            for member in scc.members:
                old = self._cells.pop(member, None)
                if old is not None:
                    self._old_entries.setdefault(member, old)
                self._sccs.pop(member, None)
        else:
            old = self._cells.pop(cell, None)
            if old is not None:
                self._old_entries.setdefault(cell, old)

    def _verify_cell(self, root: RuleKey) -> bool:
        cells = self._cells
        root_entry = cells.get(root)
        if root_entry is None:
            return False
        rev = self._revision
        if root_entry.verified_at == rev:
            root_entry.last_used_rev = rev
            return True

        v_stack: list[_VerifyFrame] = []
        token = id(v_stack)
        verifying = self._verifying
        sccs = self._sccs
        on_stack = self._on_stack

        def push_frame(cell: RuleKey, entry: _Cell) -> None:
            scc = sccs.get(cell)
            idx = len(v_stack)
            frame = _VerifyFrame(
                cell=cell,
                verified_at=entry.verified_at,
                deps=entry.deps,
                scc=scc,
            )
            v_stack.append(frame)
            if scc is not None:
                for member in scc.members:
                    verifying[member] = (token, idx)
            else:
                verifying[cell] = (token, idx)

        def pop_frame() -> _VerifyFrame:
            frame = v_stack.pop()
            if frame.scc is not None:
                for member in frame.scc.members:
                    verifying.pop(member, None)
            else:
                verifying.pop(frame.cell, None)
            return frame

        push_frame(root, root_entry)
        self._verify_floors.append(len(self._stack))
        try:
            while v_stack:
                frame = v_stack[-1]
                if frame.index == len(frame.deps):
                    pop_frame()
                    if frame.scc is not None:
                        frame.scc.verified_at = rev
                        for member in frame.scc.members:
                            m_entry = cells[member]
                            m_entry.verified_at = rev
                            m_entry.last_used_rev = rev
                    else:
                        f_entry = cells[frame.cell]
                        f_entry.verified_at = rev
                        f_entry.last_used_rev = rev
                    continue

                dep = frame.deps[frame.index]
                if frame.scc is not None and dep in frame.scc.members:
                    if not frame.expanded_scc:
                        checked = set(frame.deps[: frame.index])
                        extra = tuple(d for d in frame.scc.external_deps if d not in checked)
                        frame.deps = (*frame.deps[: frame.index], *extra)
                        frame.expanded_scc = True
                    else:
                        frame.index += 1
                    continue

                if dep in on_stack:
                    pass
                elif dep in verifying:
                    owner = verifying[dep]
                    if owner[0] != token:
                        while v_stack:
                            self._evict_cell(pop_frame().cell)
                        raise _VerifyCycle(dep)
                    target_idx = owner[1]
                    while len(v_stack) - 1 > target_idx:
                        self._evict_cell(pop_frame().cell)
                else:
                    dep_entry = cells.get(dep)
                    if dep_entry is None:
                        pass
                    elif dep_entry.verified_at == rev:
                        dep_entry.last_used_rev = rev
                        if dep_entry.changed_at <= frame.verified_at:
                            frame.index += 1
                            continue
                    else:
                        push_frame(dep, dep_entry)
                        continue

                recompute_frame = pop_frame()
                self._evict_cell(recompute_frame.cell)
                if not v_stack:
                    return False

                while True:
                    try:
                        self._eval_cell(recompute_frame.cell)
                        break
                    except _VerifyCycle as exc:
                        owner = verifying.get(exc.cell)
                        if owner is None or owner[0] != token:
                            while v_stack:
                                self._evict_cell(pop_frame().cell)
                            raise
                        target_idx = owner[1]
                        while len(v_stack) - 1 > target_idx:
                            self._evict_cell(pop_frame().cell)
                        recompute_frame = pop_frame()
                        self._evict_cell(recompute_frame.cell)
                        if not v_stack:
                            return False
        finally:
            self._verify_floors.pop()
            while v_stack:
                pop_frame()

        return True

    def _resolve[V](
        self,
        target: Target,
        key: Hashable,
        compute: Callable[[], Effect[V] | V],
    ) -> V:
        cell: RuleKey = (target._id, key)
        targets = self._targets
        targets[target._id] = target
        on_stack = self._on_stack
        cells = self._cells
        overrides = self._overrides
        verifying = self._verifying
        verify_floors = self._verify_floors
        rev = self._revision

        if cell in on_stack:
            if verify_floors and self._stack.index(cell) < verify_floors[-1]:
                raise _VerifyCycle(cell)
            self._raise_cycle(cell)
        if cell in verifying:
            raise _VerifyCycle(cell)

        entry = cells.get(cell)
        if entry is not None:
            if entry.verified_at == rev:
                entry.last_used_rev = rev
                return cast(V, entry.value)
            if self._verify_cell(cell):
                return cast(V, cells[cell].value)

        override = overrides.get(cell, _MISSING)
        if override is not _MISSING:
            return cast(V, self._commit(cell, override, ()))

        result = compute()
        if result.__class__ is not GeneratorType and not isinstance(result, Generator):
            return cast(V, self._commit(cell, result, ()))

        # Suspending scheduler: each frame is a paused ``compute`` generator.
        # Yielded ``Demand``s either resolve from cache immediately or push a
        # new frame; finished frames send their return value back into the
        # frame that demanded them. Acyclic ``compute`` bodies run exactly
        # once per cell. On a cycle, any executed ``Iterate`` spec in the
        # component can cut it; the scheduler iterates until every seeded
        # cell observed this iteration is within its tolerance.
        stack = self._stack
        pending_spec = self._pending_spec
        stack_start = len(stack)

        frames: list[Effect[Any]] = [result]
        frame_deps: list[dict[RuleKey, None]] = [{}]
        stack.append(cell)
        on_stack.add(cell)
        deps = frame_deps[-1]
        send = result.send
        to_send: Any = None
        try:
            while True:
                try:
                    demanded = send(to_send)
                except StopIteration as stop:
                    finished = stack.pop()
                    on_stack.discard(finished)
                    frames.pop()
                    finished_deps = tuple(frame_deps.pop())
                    to_send = self._commit(finished, stop.value, finished_deps)
                    if not frames:
                        break
                    send = frames[-1].send
                    deps = frame_deps[-1]
                else:
                    dep_target = demanded.target
                    dep_key = demanded.key
                    # ``_UNIT`` is private, so only an unkeyed ``Rule`` is demanded with it.
                    child: RuleKey = (
                        dep_target._cell  # type: ignore[missing-attribute]
                        if dep_key is _UNIT
                        else (dep_target._id, dep_key)
                    )
                    targets[dep_target._id] = dep_target
                    deps[child] = None

                    dep_entry = cells.get(child)
                    if dep_entry is not None and dep_entry.verified_at == rev:
                        dep_entry.last_used_rev = rev
                        to_send = dep_entry.value
                    elif child in on_stack:
                        if verify_floors and stack.index(child) < verify_floors[-1]:
                            raise _VerifyCycle(child)
                        to_send = self._on_cycle(
                            child, demanded.iterate, frames, frame_deps, stack_start
                        )
                        if not frames:
                            break
                        send = frames[-1].send
                        deps = frame_deps[-1]
                    elif child in verifying:
                        raise _VerifyCycle(child)
                    else:
                        verified = False
                        if dep_entry is not None:
                            try:
                                verified = self._verify_cell(child)
                            except _VerifyCycle as exc:
                                if exc.cell in on_stack and stack.index(exc.cell) >= stack_start:
                                    self._evict_cell(child)
                                    verified = False
                                else:
                                    raise
                        if verified:
                            to_send = cells[child].value
                        else:
                            child_override = overrides.get(child, _MISSING)
                            if child_override is not _MISSING:
                                to_send = self._commit(child, child_override, ())
                            else:
                                if demanded.iterate is not None:
                                    pending_spec.setdefault(child, demanded.iterate)
                                started = _start(dep_target, dep_key)
                                if started.__class__ is GeneratorType or isinstance(
                                    started, Generator
                                ):
                                    stack.append(child)
                                    on_stack.add(child)
                                    frames.append(started)
                                    frame_deps.append({})
                                    send = started.send
                                    deps = frame_deps[-1]
                                    to_send = None
                                else:
                                    # A plain value needs no frame: memoize it directly.
                                    to_send = self._commit(child, started, ())
        finally:
            for frame in reversed(frames):
                frame.close()
            for stale in stack[stack_start:]:
                on_stack.discard(stale)
                pending_spec.pop(stale, None)
            del stack[stack_start:]

        return cast(V, cells[cell].value)

    def _on_cycle(
        self,
        child: RuleKey,
        iterate: Iterate[Any] | None,
        frames: list[Effect[Any]],
        frame_deps: list[dict[RuleKey, None]],
        stack_start: int,
    ) -> Any:
        cycle_start = self._stack.index(child)
        cycle = list(self._stack[cycle_start:])
        specs = self._cycle_specs(cycle, child, iterate)
        fp = self._fp.get(child)
        if fp is not None:
            # Already iterating this cut: inject the current guess even if
            # this back-edge has no spec (pending_spec is popped on commit).
            return self._inject(fp, specs)
        if not specs:
            self._raise_cycle(child)
        if cycle_start < stack_start:
            self._raise_cycle(child)
        self._unwind(cycle_start, frames, frame_deps)
        cut = child if child in specs else next(cell for cell in reversed(cycle) if cell in specs)
        return self._iterate_scc(child, cut, specs)

    def _cycle_specs(
        self,
        cycle: list[RuleKey],
        back_edge_target: RuleKey,
        back_edge_iterate: Iterate[Any] | None,
    ) -> dict[RuleKey, Iterate[Any]]:
        specs: dict[RuleKey, Iterate[Any]] = {}
        for cell in cycle:
            pending = self._pending_spec.get(cell)
            if pending is not None:
                specs[cell] = pending
        if back_edge_iterate is not None:
            specs[back_edge_target] = back_edge_iterate
        return specs

    def _unwind(
        self,
        cycle_start: int,
        frames: list[Effect[Any]],
        frame_deps: list[dict[RuleKey, None]],
    ) -> None:
        while len(self._stack) > cycle_start:
            frames.pop().close()
            frame_deps.pop()
            unwound = self._stack.pop()
            self._on_stack.discard(unwound)
            self._pending_spec.pop(unwound, None)

    def _inject(self, fp: _FixedPoint, specs: dict[RuleKey, Iterate[Any]]) -> Any:
        for cell, spec in specs.items():
            if cell not in fp.specs:
                fp.specs[cell] = spec
                fp.prev[cell] = spec.seed
        return fp.prev[fp.cut]

    def _iterate_scc(
        self,
        entry: RuleKey,
        cut: RuleKey,
        specs: dict[RuleKey, Iterate[Any]],
    ) -> Any:
        # One iterate driver for every cycle. When the cut is the entry, the
        # guess is injected on the back-edge (_inject) because caching the cut
        # would make eval(cut) return the guess without running the formula.
        # When the cut is a descendant, the guess is cached so the rest of the
        # component is a DAG, then the cut is recomputed.
        fp = _FixedPoint(
            cut=cut,
            specs=dict(specs),
            prev={cell: spec.seed for cell, spec in specs.items()},
            guesses=[specs[cut].seed],
        )
        rev = self._revision
        self._fp[cut] = fp
        done = False
        frozen: list[RuleKey] = []
        try:
            while True:
                if entry == cut:
                    self._invalidate(fp)
                    new_cut = self._eval_cell(cut)
                else:
                    self._cells[cut] = _Cell(
                        value=fp.prev[cut],
                        verified_at=rev,
                        changed_at=rev,
                        last_used_rev=rev,
                    )
                    self._invalidate(fp, keep=cut)
                    self._eval_cell(entry)
                    self._cells.pop(cut, None)
                    self._sccs.pop(cut, None)
                    new_cut = self._eval_cell(cut)
                new_vals = self._seeded_values(fp, new_cut)
                if self._record_iterate(fp, new_vals):
                    self._fp.pop(cut, None)
                    if not self._fp:
                        self._apply_early_cutoff(cut)
                    self._freeze(fp, frozen)
                    result = self._eval_cell(entry)
                    done = True
                    return result
                if fp.iteration >= self._max_iters(fp, new_vals):
                    raise self._convergence_error(fp)
        finally:
            self._fp.pop(cut, None)
            if not done:
                self._invalidate(fp)
                self._cells.pop(cut, None)
                self._sccs.pop(cut, None)
                for key in frozen:
                    self._cells.pop(key, None)
                    self._sccs.pop(key, None)

    def _apply_early_cutoff(self, cell: RuleKey) -> None:
        old = self._old_entries.pop(cell, None)
        if old is not None:
            entry = self._cells.get(cell)
            if entry is not None and _values_equal(old.value, entry.value):
                entry.changed_at = old.changed_at

    def _seeded_values(self, fp: _FixedPoint, cut_value: Any) -> dict[RuleKey, Any]:
        values = {fp.cut: cut_value}
        rev = self._revision
        for cell in fp.specs:
            if cell == fp.cut:
                continue
            entry = self._cells.get(cell)
            if entry is not None and entry.verified_at == rev:
                values[cell] = entry.value
        return values

    def _record_iterate(self, fp: _FixedPoint, new_vals: dict[RuleKey, Any]) -> bool:
        fp.iteration += 1
        fp.guesses.append(new_vals[fp.cut])
        last: dict[RuleKey, float] = {}
        unobserved: list[RuleKey] = []
        converged = True
        for cell, spec in fp.specs.items():
            if cell not in new_vals:
                unobserved.append(cell)
                continue
            residual = spec.distance(fp.prev[cell], new_vals[cell])
            last[cell] = residual
            if cell == fp.cut:
                fp.residuals.append(residual)
            if residual >= self._spec_tol(spec):
                converged = False
        fp.last_residuals = last
        fp.unobserved = tuple(unobserved)
        if not converged:
            fp.prev = {**fp.prev, **new_vals}
        return converged

    def _freeze(self, fp: _FixedPoint, frozen: list[RuleKey]) -> None:
        to_recompute = list(dict.fromkeys(key for key in fp.written if key != fp.cut))
        fp.written.clear()
        frozen.extend(to_recompute)
        for key in to_recompute:
            self._cells.pop(key, None)
            self._sccs.pop(key, None)
            self._pending_spec.pop(key, None)
        for key in to_recompute:
            if key not in self._cells:
                self._eval_cell(key)
        if not self._fp:
            self._record_sccs(set(to_recompute) | {fp.cut}, fp.cut)

    def _record_sccs(self, touched: builtins.set[RuleKey], cut: RuleKey) -> None:
        cells = self._cells
        sccs = self._sccs
        nodes: set[RuleKey] = set()
        for key in touched:
            if key in cells:
                nodes.add(key)
                existing = sccs.get(key)
                if existing is not None:
                    for member in existing.members:
                        if member in cells:
                            nodes.add(member)

        index_by_node: dict[RuleKey, int] = {}
        lowlink: dict[RuleKey, int] = {}
        on_tstack: set[RuleKey] = set()
        t_stack: list[RuleKey] = []
        next_idx = 0
        components: list[list[RuleKey]] = []

        for start in nodes:
            if start in index_by_node:
                continue
            index_by_node[start] = lowlink[start] = next_idx
            next_idx += 1
            t_stack.append(start)
            on_tstack.add(start)
            call_stack: list[tuple[RuleKey, int]] = [(start, 0)]

            while call_stack:
                u, dep_i = call_stack[-1]
                u_deps = cells[u].deps
                if dep_i < len(u_deps):
                    call_stack[-1] = (u, dep_i + 1)
                    v = u_deps[dep_i]
                    if v not in nodes:
                        continue
                    if v not in index_by_node:
                        index_by_node[v] = lowlink[v] = next_idx
                        next_idx += 1
                        t_stack.append(v)
                        on_tstack.add(v)
                        call_stack.append((v, 0))
                    elif v in on_tstack:
                        lowlink[u] = min(lowlink[u], index_by_node[v])
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[u])
                    if lowlink[u] == index_by_node[u]:
                        comp: list[RuleKey] = []
                        while True:
                            w = t_stack.pop()
                            on_tstack.discard(w)
                            comp.append(w)
                            if w == u:
                                break
                        components.append(comp)

        rev = self._revision
        for comp in components:
            if len(comp) == 1 and comp[0] not in cells[comp[0]].deps:
                sccs.pop(comp[0], None)
                continue
            members = frozenset(comp)
            ext_seen: dict[RuleKey, None] = {}
            visited: set[RuleKey] = set()
            starts = [cut] if cut in members else []
            starts.extend(reversed(comp))
            for root_m in starts:
                if root_m in visited:
                    continue
                visited.add(root_m)
                dfs_stack: list[tuple[RuleKey, int]] = [(root_m, 0)]
                while dfs_stack:
                    cur, i = dfs_stack[-1]
                    cur_deps = cells[cur].deps
                    if i < len(cur_deps):
                        dfs_stack[-1] = (cur, i + 1)
                        d = cur_deps[i]
                        if d in members:
                            if d not in visited:
                                visited.add(d)
                                dfs_stack.append((d, 0))
                        else:
                            ext_seen[d] = None
                    else:
                        dfs_stack.pop()
            scc = _SCC(members=members, external_deps=tuple(ext_seen), verified_at=rev)
            for member in members:
                sccs[member] = scc

    def _eval_cell(self, cell: RuleKey) -> Any:
        entry = self._cells.get(cell)
        if entry is not None and entry.verified_at == self._revision:
            entry.last_used_rev = self._revision
            return entry.value
        target = self._targets[cell[0]]
        return self._resolve(target, cell[1], lambda: _start(target, cell[1]))

    def _commit(self, finished: RuleKey, value: Any, deps: tuple[RuleKey, ...]) -> Any:
        rev = self._revision
        changed_at = rev
        if not self._fp:
            old = self._old_entries.pop(finished, None)
            if old is not None and _values_equal(old.value, value):
                changed_at = old.changed_at
        self._cells[finished] = _Cell(
            value=value,
            verified_at=rev,
            changed_at=changed_at,
            last_used_rev=rev,
            deps=deps,
        )
        if self._pending_spec:
            self._pending_spec.pop(finished, None)
        if self._fp:
            self._note_written(finished)
        return value

    def _note_written(self, finished: RuleKey) -> None:
        for state in self._fp.values():
            state.written.append(finished)

    def _invalidate(self, fp: _FixedPoint, *, keep: RuleKey | None = None) -> None:
        kept: list[RuleKey] = []
        for key in fp.written:
            if key == keep:
                kept.append(key)
                continue
            self._cells.pop(key, None)
            self._sccs.pop(key, None)
            self._pending_spec.pop(key, None)
            if key != fp.cut:
                self._fp.pop(key, None)
        fp.written = kept

    def _spec_tol(self, spec: Iterate[Any]) -> float:
        return self._tol if spec.tol is None else spec.tol

    def _max_iters(self, fp: _FixedPoint, observed: dict[RuleKey, Any]) -> int:
        specs = [fp.specs[cell] for cell in observed if cell in fp.specs]
        if not specs:
            specs = [fp.specs[fp.cut]]
        return min(self._max_iter if spec.max_iter is None else spec.max_iter for spec in specs)

    def _convergence_error(self, fp: _FixedPoint) -> ConvergenceError:
        cut_spec = fp.specs[fp.cut]
        seeded = tuple(
            (cell, fp.last_residuals[cell], self._spec_tol(spec))
            for cell, spec in fp.specs.items()
            if cell in fp.last_residuals
        )
        return ConvergenceError(
            fp.cut,
            iterations=fp.iteration,
            residual=fp.residuals[-1],
            tol=self._spec_tol(cut_spec),
            values=tuple(fp.guesses),
            residuals=tuple(fp.residuals),
            names=self._target_names(),
            seeded_residuals=seeded,
            unobserved=fp.unobserved,
        )

    def _raise_cycle(self, cell: RuleKey) -> NoReturn:
        cycle_start = self._stack.index(cell)
        path = tuple(self._stack[cycle_start:])
        raise CycleError(path, names=self._target_names())

    def _materialize(self, ref: Rule[Any] | KeyedRuleRef[Any]) -> RuleKey:
        if isinstance(ref, tuple):
            rule, key = ref
            self.get_at(rule, key)
            return (rule.id, key)
        self.get(ref)
        return (ref.id, _UNIT)

    def _goals(self, ref: Rule[Any] | KeyedRuleRef[Any]) -> frozenset[RuleKey]:
        if not isinstance(ref, tuple):
            return frozenset({(ref.id, _UNIT)})
        rule, key = ref
        goals = {(rule.id, key)}
        stored = self._stored_cell(rule, key)
        if stored is not None:
            goals.add(stored)
        return frozenset(goals)

    def _stored_cell(self, rule: KeyedRule[Any, Any], key: Hashable) -> RuleKey | None:
        """The cached stored cell of ``rule`` at ``key``, if it is a series.

        Reads only the cache: a stored cell can be depended on only if the
        chain was already unfolded to it. Stops at the first key not before
        ``key`` so it never looks past what a computation forced.
        """
        if not isinstance(rule, Series):
            return None
        entry = self._cells.get((rule._cells.id, _UNIT))
        node = entry.value if entry is not None else None
        while isinstance(node, Cons):
            if node.key == key:
                return (node.value.id, _UNIT)
            try:
                before = node.key < key
            except TypeError:
                return None
            if not before:
                return None
            entry = self._cells.get((node.tail.id, _UNIT))
            node = entry.value if entry is not None else None
        return None

    def _search(self, start: RuleKey, goals: frozenset[RuleKey]) -> list[RuleKey] | None:
        """Breadth-first path of length >= 1 from ``start`` to any goal."""
        parents: dict[RuleKey, RuleKey] = {}
        seen = {start}
        queue = deque([start])
        while queue:
            cell = queue.popleft()
            for child in self._sorted_children(cell):
                if child in goals:
                    path = [child, cell]
                    while path[-1] != start:
                        path.append(parents[path[-1]])
                    path.reverse()
                    return path
                if child not in seen:
                    seen.add(child)
                    parents[child] = cell
                    queue.append(child)
        return None

    def _path_node(self, cell: RuleKey) -> DepNode:
        return DepNode(name=self._targets[cell[0]].name, key=cell[1], value=self._cells[cell].value)

    def _goal_node(self, cell: RuleKey, ref: Rule[Any] | KeyedRuleRef[Any]) -> DepNode:
        value = self._cells[cell].value
        if isinstance(ref, tuple):
            rule, key = ref
            return DepNode(name=rule.name, key=key, value=value)
        return DepNode(name=ref.name, key=_UNIT, value=value)

    def _sorted_children(self, cell: RuleKey) -> list[RuleKey]:
        entry = self._cells.get(cell)
        if entry is None:
            return []

        def sort_key(child: RuleKey) -> tuple[str, str, int]:
            return (self._targets[child[0]].name, repr(child[1]), child[0])

        return sorted(entry.deps, key=sort_key)

    def _dep_node(
        self,
        cell: RuleKey,
        *,
        seen: builtins.set[RuleKey],
        structural: bool,
    ) -> DepNode:
        target_id, key = cell
        name = self._targets[target_id].name
        value = self._cells[cell].value
        if cell in seen:
            return DepNode(name=name, key=key, value=value, deps=())

        seen = seen | {cell}
        children = self._sorted_children(cell)
        return DepNode(
            name=name,
            key=key,
            value=value,
            deps=tuple(
                node
                for child in children
                for node in self._dep_children(child, seen=seen, structural=structural)
            ),
        )

    def _dep_children(
        self,
        cell: RuleKey,
        *,
        seen: builtins.set[RuleKey],
        structural: bool,
    ) -> tuple[DepNode, ...]:
        target = self._targets[cell[0]]
        if structural or not target.structural:
            return (self._dep_node(cell, seen=seen, structural=structural),)
        if cell in seen:
            return ()
        seen = seen | {cell}
        children = self._sorted_children(cell)
        return tuple(
            node
            for child in children
            for node in self._dep_children(child, seen=seen, structural=structural)
        )

    def _target_names(self) -> dict[int, str]:
        return {k: v.name for k, v in self._targets.items()}


def _start(target: Target, key: Hashable) -> Effect[Any] | Any:
    if key is _UNIT:
        return target.compute()  # type: ignore[bad-argument-count]
    return target.compute(key)  # type: ignore[bad-argument-count]
