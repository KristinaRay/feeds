"""One record of execution errors and fallback use for the API, metrics and traces."""

from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, TypeVar

import httpx

from app.observability import metrics
from app.observability.langfuse import set_observation_status, span

T = TypeVar("T")


@dataclass(frozen=True)
class StepOutcome:
    name: str
    errors: tuple[str, ...] = ()
    fallbacks: tuple[str, ...] = ()


@dataclass
class ReviewStatus:
    steps: list[StepOutcome] = field(default_factory=list)

    @property
    def degraded_sources(self) -> list[str]:
        return list(dict.fromkeys(source for step in self.steps for source in step.fallbacks))

    @property
    def thrown_steps(self) -> list[str]:
        return [step.name for step in self.steps if step.errors]

    def record(self, observation: Any, step: StepOutcome) -> None:
        self.steps.append(step)
        for source in step.fallbacks:
            metrics.FALLBACKS.labels(source=source).inc()
        set_observation_status(
            observation,
            execution="error" if step.errors else "ok",
            degradation="fallback" if step.fallbacks else "live",
            message=",".join(step.errors) or None,
        )

    async def model_step(
        self,
        trace: Any,
        name: str,
        call: Awaitable[T | None],
        *,
        allow_empty: bool = False,
        **fields: Any,
    ) -> T | None:
        with span(trace, name, as_type="chain", **fields) as observation:
            try:
                value = await call
            except (
                RuntimeError,
                httpx.HTTPError,
                LookupError,
                ValueError,
                TypeError,
                TimeoutError,
            ):
                self.record(observation, StepOutcome(name, ("nebius",), ("nebius",)))
                return None
            # Ambiguous classification is a valid empty result; empty generations aren't.
            if not allow_empty and (not value or (isinstance(value, str) and not value.strip())):
                self.record(observation, StepOutcome(name, fallbacks=("nebius",)))
                return None
            self.record(observation, StepOutcome(name))
            return value
