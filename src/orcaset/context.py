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
    except Exception:  # noqa: BLE001 -- user-defined ``__eq__`` may raise anything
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
class _ComputeFrame:
    cell: RuleKey
    gen: Effect[Any]
    deps: dict[RuleKey, None]
    to_send: Any = None


@dataclass(slots=True)
class _VerifyFrame:
    cell: RuleKey
    verified_at: int
    deps: tuple[RuleKey, ...]
    index: int = 0
    scc: _SCC | None = None
    expanded_scc: bool = False
    iterate: Iterate[Any] | None = None


@dataclass(frozen=True, slots=True)
class _VerifyFloor:
    token: int
    work_index: int
    stack_floor: int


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
        self._verify_floors: list[_VerifyFloor] = []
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

    def _resolve[V](
        self,
        target: Target,
        key: Hashable,
        compute: Callable[[], Effect[V] | V],
    ) -> V:
        cell: RuleKey = (target._id, key)
        targets = self._targets
        targets[target._id] = target
        stack = self._stack
        on_stack = self._on_stack
        cells = self._cells
        overrides = self._overrides
        verifying = self._verifying
        verify_floors = self._verify_floors
        sccs = self._sccs
        pending_spec = self._pending_spec
        rev = self._revision

        if cell in on_stack:
            if verify_floors and stack.index(cell) < verify_floors[-1].stack_floor:
                raise _VerifyCycle(cell)
            self._raise_cycle(cell)
        if cell in verifying:
            raise _VerifyCycle(cell)

        entry = cells.get(cell)
        if entry is not None and entry.verified_at == rev:
            entry.last_used_rev = rev
            return cast(V, entry.value)

        initial_gen: Effect[Any] | None = None
        if entry is None:
            override = overrides.get(cell, _MISSING)
            if override is not _MISSING:
                return cast(V, self._commit(cell, override, ()))
            result = compute()
            if result.__class__ is not GeneratorType and not isinstance(result, Generator):
                return cast(V, self._commit(cell, result, ()))
            initial_gen = result

        stack_start = len(stack)
        work: list[_ComputeFrame | _VerifyFrame] = []
        token = id(work)

        def push_verify(
            vcell: RuleKey,
            ventry: _Cell,
            iterate: Iterate[Any] | None = None,
        ) -> None:
            scc = sccs.get(vcell)
            idx = len(work)
            work.append(
                _VerifyFrame(
                    cell=vcell,
                    verified_at=ventry.verified_at,
                    deps=ventry.deps,
                    scc=scc,
                    iterate=iterate,
                )
            )
            verify_floors.append(_VerifyFloor(token=token, work_index=idx, stack_floor=len(stack)))
            if scc is not None:
                for member in scc.members:
                    verifying[member] = (token, idx)
            else:
                verifying[vcell] = (token, idx)

        def pop_verify() -> _VerifyFrame:
            frame = work.pop()
            assert isinstance(frame, _VerifyFrame)
            verify_floors.pop()
            if frame.scc is not None:
                for member in frame.scc.members:
                    verifying.pop(member, None)
            else:
                verifying.pop(frame.cell, None)
            return frame

        def push_compute(ccell: RuleKey, gen: Effect[Any]) -> None:
            work.append(_ComputeFrame(cell=ccell, gen=gen, deps={}))
            stack.append(ccell)
            on_stack.add(ccell)

        def pop_compute_abort() -> None:
            frame = work.pop()
            assert isinstance(frame, _ComputeFrame)
            stack.pop()
            on_stack.discard(frame.cell)
            pending_spec.pop(frame.cell, None)
            frame.gen.close()

        def deliver(value: Any) -> None:
            if work and isinstance(work[-1], _ComputeFrame):
                work[-1].to_send = value

        def start_cell(scell: RuleKey, iterate: Iterate[Any] | None = None) -> None:
            cell_override = overrides.get(scell, _MISSING)
            if cell_override is not _MISSING:
                deliver(self._commit(scell, cell_override, ()))
                return
            started = _start(targets[scell[0]], scell[1])
            if started.__class__ is GeneratorType or isinstance(started, Generator):
                if iterate is not None:
                    pending_spec.setdefault(scell, iterate)
                push_compute(scell, started)
            else:
                deliver(self._commit(scell, started, ()))

        def unwind_to_verify(target_work_idx: int) -> None:
            while len(work) - 1 > target_work_idx:
                if isinstance(work[-1], _ComputeFrame):
                    pop_compute_abort()
                else:
                    self._evict_cell(pop_verify().cell)
            stale = pop_verify()
            self._evict_cell(stale.cell)
            start_cell(stale.cell, stale.iterate)

        def abort_work_for_verify_cycle() -> None:
            while work:
                if isinstance(work[-1], _ComputeFrame):
                    pop_compute_abort()
                else:
                    self._evict_cell(pop_verify().cell)

        def handle_on_stack_floor(on_stack_idx: int) -> bool:
            if not verify_floors or on_stack_idx >= verify_floors[-1].stack_floor:
                return False
            for fl in verify_floors:
                if fl.stack_floor > on_stack_idx:
                    if fl.token != token:
                        abort_work_for_verify_cycle()
                        raise _VerifyCycle(stack[on_stack_idx])
                    unwind_to_verify(fl.work_index)
                    return True
            return False

        def retry_unordered_scc() -> bool:
            # An expanded component checks its external deps as a flat union,
            # so one that failed may sit behind a guard that is now off.
            # Re-solving demands only what is still reachable. Start from the
            # outermost component so a real error is recomputed only once.
            for idx, frame in enumerate(work):
                if isinstance(frame, _VerifyFrame) and frame.expanded_scc:
                    unwind_to_verify(idx)
                    return True
            return False

        try:
            if initial_gen is not None:
                push_compute(cell, initial_gen)
            else:
                assert entry is not None
                push_verify(cell, entry)

            while work:
                try:
                    top = work[-1]
                    if isinstance(top, _ComputeFrame):
                        to_send = top.to_send
                        top.to_send = None
                        try:
                            demanded = top.gen.send(to_send)
                        except StopIteration as stop:
                            work.pop()
                            stack.pop()
                            on_stack.discard(top.cell)
                            deliver(self._commit(top.cell, stop.value, tuple(top.deps)))
                        else:
                            dep_target = demanded.target
                            dep_key = demanded.key
                            child: RuleKey = (dep_target._id, dep_key)
                            targets[dep_target._id] = dep_target
                            top.deps[child] = None

                            dep_entry = cells.get(child)
                            if dep_entry is not None and dep_entry.verified_at == rev:
                                dep_entry.last_used_rev = rev
                                top.to_send = dep_entry.value
                            elif child in on_stack:
                                idx = stack.index(child)
                                if not handle_on_stack_floor(idx):
                                    try:
                                        value = self._on_cycle(
                                            child, demanded.iterate, work, stack_start
                                        )
                                    except _VerifyCycle as exc:
                                        owner = verifying.get(exc.cell)
                                        if owner is not None and owner[0] == token:
                                            unwind_to_verify(owner[1])
                                        elif exc.cell in on_stack and handle_on_stack_floor(
                                            stack.index(exc.cell)
                                        ):
                                            pass
                                        else:
                                            abort_work_for_verify_cycle()
                                            raise
                                    else:
                                        deliver(value)
                            elif child in verifying:
                                owner = verifying[child]
                                if owner[0] == token:
                                    unwind_to_verify(owner[1])
                                else:
                                    abort_work_for_verify_cycle()
                                    raise _VerifyCycle(child)
                            elif dep_entry is not None:
                                push_verify(child, dep_entry, demanded.iterate)
                            else:
                                start_cell(child, demanded.iterate)
                    else:
                        if top.index == len(top.deps):
                            done_frame = pop_verify()
                            if done_frame.scc is not None:
                                done_frame.scc.verified_at = rev
                                for member in done_frame.scc.members:
                                    m_entry = cells[member]
                                    m_entry.verified_at = rev
                                    m_entry.last_used_rev = rev
                            else:
                                f_entry = cells[done_frame.cell]
                                f_entry.verified_at = rev
                                f_entry.last_used_rev = rev
                            deliver(cells[done_frame.cell].value)
                            continue

                        dep = top.deps[top.index]
                        if top.scc is not None and dep in top.scc.members:
                            if not top.expanded_scc:
                                checked = set(top.deps[: top.index])
                                extra = tuple(d for d in top.scc.external_deps if d not in checked)
                                top.deps = (*top.deps[: top.index], *extra)
                                top.expanded_scc = True
                            else:
                                top.index += 1
                            continue

                        if dep in on_stack:
                            handle_on_stack_floor(stack.index(dep))
                        elif dep in verifying:
                            owner = verifying[dep]
                            if owner[0] == token:
                                unwind_to_verify(owner[1])
                            else:
                                abort_work_for_verify_cycle()
                                raise _VerifyCycle(dep)
                        else:
                            dep_entry = cells.get(dep)
                            if dep_entry is None:
                                unwind_to_verify(len(work) - 1)
                            elif dep_entry.verified_at == rev:
                                dep_entry.last_used_rev = rev
                                if dep_entry.changed_at <= top.verified_at:
                                    top.index += 1
                                else:
                                    unwind_to_verify(len(work) - 1)
                            else:
                                push_verify(dep, dep_entry)
                except Exception:
                    if not retry_unordered_scc():
                        raise
        finally:
            while work:
                if isinstance(work[-1], _ComputeFrame):
                    pop_compute_abort()
                else:
                    pop_verify()

        return cast(V, cells[cell].value)

    def _on_cycle(
        self,
        child: RuleKey,
        iterate: Iterate[Any] | None,
        work: list[_ComputeFrame | _VerifyFrame],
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
        self._unwind(cycle_start, work)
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
        work: list[_ComputeFrame | _VerifyFrame],
    ) -> None:
        while len(self._stack) > cycle_start:
            frame = work.pop()
            assert isinstance(frame, _ComputeFrame)
            unwound = self._stack.pop()
            self._on_stack.discard(unwound)
            self._pending_spec.pop(unwound, None)
            frame.gen.close()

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
