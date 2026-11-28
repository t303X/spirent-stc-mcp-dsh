"""Rate search strategies: RFC 2544 bisection, step-down and single point."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

SEARCH_KINDS = ("binary", "step_down", "none")


class SearchDone(RuntimeError):
    """Raised when a search is driven past its stop condition."""


@dataclass
class Trial:
    """One rate trial and its pass/fail outcome."""

    rate: float
    passed: bool
    loss_pct: float = 0.0
    note: str = ""


class SearchStrategy(Protocol):
    """Minimal interface shared by every search algorithm."""

    @property
    def done(self) -> bool: ...

    @property
    def best_rate(self) -> float | None: ...

    @property
    def trials(self) -> tuple[Trial, ...]: ...

    def propose(self) -> float: ...

    def record(self, trial: Trial) -> None: ...


@dataclass
class BisectionSearch:
    """RFC 2544 §26.1 style binary search for the zero-loss rate.

    Try ``high``, then ``low`` if the high endpoint fails. Bisect between
    verified endpoints up to the trial budget or the requested resolution.
    """

    low: float
    high: float
    tolerance_pct: float
    max_rounds: int
    min_span: float = 0.0
    _trials: list[Trial] = field(default_factory=list, init=False)
    _pass_rate: float | None = field(default=None, init=False)
    _fail_rate: float | None = field(default=None, init=False)
    _pending: float | None = field(default=None, init=False)

    @property
    def trials(self) -> tuple[Trial, ...]:
        return tuple(self._trials)

    @property
    def best_rate(self) -> float | None:
        return self._pass_rate

    @property
    def done(self) -> bool:
        if self._pending is not None or not self._trials:
            return False
        if self._pass_rate is not None and self._fail_rate is None:
            return True
        if self._fail_rate == self.low:
            return True
        if len(self._trials) >= self.max_rounds:
            return True
        if self._pass_rate is not None and self._fail_rate is not None:
            span = self._fail_rate - self._pass_rate
            tolerance = max(self._pass_rate * self.tolerance_pct / 100.0,
                            self.min_span, 1e-9)
            return span <= tolerance
        return False

    def propose(self) -> float:
        if self.done:
            raise SearchDone("binary search already finished")
        if self._pending is not None:
            raise SearchDone("record the pending trial before proposing again")
        if not self._trials:
            rate = self.high
        elif self._pass_rate is None:
            rate = self.low
        else:
            rate = self._pass_rate + (self._fail_rate - self._pass_rate) / 2.0
        self._pending = rate
        return rate

    def record(self, trial: Trial) -> None:
        if self._pending is None:
            raise SearchDone("no pending proposal to record")
        self._pending = None
        self._trials.append(trial)
        if trial.passed:
            self._pass_rate = trial.rate
        else:
            self._fail_rate = trial.rate


@dataclass
class StepDownSearch:
    """Start at ``high`` and step down until a trial passes."""

    low: float
    high: float
    step_pct: float
    max_rounds: int
    _trials: list[Trial] = field(default_factory=list, init=False)
    _best: float | None = field(default=None, init=False)
    _pending: float | None = field(default=None, init=False)

    @property
    def trials(self) -> tuple[Trial, ...]:
        return tuple(self._trials)

    @property
    def best_rate(self) -> float | None:
        return self._best

    @property
    def _step(self) -> float:
        return max(self.high * self.step_pct / 100.0, 1e-9)

    @property
    def done(self) -> bool:
        if self._pending is not None or not self._trials:
            return False
        if self._best is not None:
            return True
        if len(self._trials) >= self.max_rounds:
            return True
        return self._next_rate(self._trials[-1].rate) is None

    def _next_rate(self, current: float) -> float | None:
        candidate = current - self._step
        return candidate if candidate >= self.low else None

    def propose(self) -> float:
        if self.done:
            raise SearchDone("step-down search already finished")
        if self._pending is not None:
            raise SearchDone("record the pending trial before proposing again")
        if not self._trials:
            rate = self.high
        else:
            candidate = self._next_rate(self._trials[-1].rate)
            if candidate is None:
                raise SearchDone("no rate left above the lower bound")
            rate = candidate
        self._pending = rate
        return rate

    def record(self, trial: Trial) -> None:
        if self._pending is None:
            raise SearchDone("no pending proposal to record")
        self._pending = None
        self._trials.append(trial)
        if trial.passed:
            self._best = trial.rate


@dataclass
class SingleTrialSearch:
    """Measure one operating point (RFC 2889 forwarding rate style)."""

    rate: float
    _trials: list[Trial] = field(default_factory=list, init=False)
    _pending: bool = field(default=False, init=False)

    @property
    def trials(self) -> tuple[Trial, ...]:
        return tuple(self._trials)

    @property
    def best_rate(self) -> float | None:
        if self._trials and self._trials[-1].passed:
            return self._trials[-1].rate
        return None

    @property
    def done(self) -> bool:
        return bool(self._trials) and not self._pending

    def propose(self) -> float:
        if self.done:
            raise SearchDone("single trial already finished")
        if self._pending:
            raise SearchDone("record the pending trial before proposing again")
        self._pending = True
        return self.rate

    def record(self, trial: Trial) -> None:
        if not self._pending:
            raise SearchDone("no pending proposal to record")
        self._pending = False
        self._trials.append(trial)


def make_search(
    kind: str,
    *,
    low: float,
    high: float,
    tolerance_pct: float,
    max_rounds: int,
    step_pct: float = 10.0,
    min_span: float = 0.0,
) -> SearchStrategy:
    """Build the search strategy named by a method card."""
    if kind == "binary":
        return BisectionSearch(low=low, high=high,
                               tolerance_pct=tolerance_pct, max_rounds=max_rounds,
                               min_span=min_span)
    if kind == "step_down":
        return StepDownSearch(low=low, high=high,
                              step_pct=step_pct, max_rounds=max_rounds)
    if kind == "none":
        return SingleTrialSearch(rate=high)
    raise ValueError(f"unknown search kind: {kind!r} (expected one of {list(SEARCH_KINDS)})")
