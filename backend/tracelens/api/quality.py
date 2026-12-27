"""Compare two releases of one Agent using current business and diagnostic evidence."""

from typing import Annotated

from pydantic import Field

from tracelens.contracts import Contract
from tracelens.trajectories.models import AgentVersion

Agent = Annotated[str, Field(pattern=r'^(all|unknown|[a-f0-9]{64})$')]
Source = Annotated[str, Field(min_length=1, max_length=120)]


class Report(Contract):
    source: Source = 'library'
    agent: Agent = 'all'
    trace_ids: list[Annotated[str, Field(min_length=1, max_length=100)]] = Field(default_factory=list, max_length=500)
    agent_version: AgentVersion | None = None
    baseline: AgentVersion | None = None


class Follow(Contract):
    agent: Agent
    signal: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=160)
    follow: bool


class Standard(Contract):
    agent: Agent
    standard: str = Field(max_length=2000)
    revision: int = Field(ge=0)


def register_quality(router, store, checked):
    @router.post('/quality/report')
    def report(body: Report):
        return checked(lambda: store.quality_report(**body.model_dump()))

    @router.get('/quality/standard')
    def read_standard(agent: Agent):
        return checked(lambda: store.quality_standard(agent))

    @router.put('/quality/standard')
    def standard(body: Standard):
        return checked(lambda: store.set_quality_standard(**body.model_dump()))

    @router.put('/quality/follow')
    def follow(body: Follow):
        return checked(lambda: store.follow_quality_signal(**body.model_dump()))
