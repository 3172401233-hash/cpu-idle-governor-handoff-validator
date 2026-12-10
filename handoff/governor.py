"""Governor actors: active replica, standby replica and stale writers.

A governor never owns frequency truth.  On every tick it:

1. asks the :class:`~handoff.fence.GenerationRegistry` for a token matching
    its cached configuration (stale config -> ``StaleWriteError``),
2. reads/utilizes current-generation samples only,
3. computes an OPP and calls the fenced ``commit_freq`` path.

Consequently an old governor left running after an idle-governor hot-update
keeps ticking harmlessly: every one of its writes is rejected with an
auditable :class:`GovernorRejection`, and no frequency state changes.
"""

from dataclasses import dataclass

from .bounded import BoundedList
from .fence import StaleGenerationError, StaleWriteError, CpuOfflineError
from .model import next_opp_for_util
from .sample_store import FreqSample


@dataclass(frozen=True)
class GovernorRejection:
    ts_ms: int
    governor_id: str
    cpu_id: int
    kind: str
    detail: str


class Governor:
    """One governor replica bound to one cached configuration sequence."""

    def __init__(self, governor_id, config, store, registry, cpus,
                 max_rejections=4096, counters=None):
        self.governor_id = governor_id
        self.config = config
        self._store = store
        self._registry = registry
        self._cpus = cpus
        self.alive = True
        self.rejections = BoundedList(max_rejections)
        self.commits = BoundedList(max_rejections)
        self._counters = counters

    def cache_config(self, config):
        self.config = config

    def _utilization_pct(self, cpu_id, generation):
        samples = [
            sample
            for sample in self._store.current_samples(cpu_id)
            if sample.generation == generation
        ]
        if not samples:
            return 0
        return sum(sample.util_pct for sample in samples) // len(samples)

    def tick(self, ts_ms, util_by_cpu):
        """One sampling/committing round across the online CPUs."""
        if not self.alive:
            return
        for cpu_id in self._registry.online_cpus():
            cpu = self._cpus[cpu_id]
            generation = self._registry.generation_of(cpu_id)
            util_pct = int(util_by_cpu.get(cpu_id, 0))
            sample = FreqSample(
                ts_ms=ts_ms,
                generation=generation,
                freq_khz=self._current_freq(cpu_id),
                util_pct=util_pct,
            )
            try:
                self._store.record_sample(cpu_id, sample)
                token = self._registry.token_for(
                    self.governor_id, self.config.config_seq
                )
                committed = self._store.committed_freq(cpu_id)
                committed_khz = (
                    committed.freq_khz
                    if committed is not None
                    else cpu.opp_table[0].freq_khz
                )
                point = next_opp_for_util(
                    cpu, util_pct, self.config, committed_khz
                )
                state = self._store.commit_freq(
                    token, cpu_id, generation, point.freq_khz, ts_ms
                )
                self._append_trimmed(self.commits, state)
            except (StaleWriteError, StaleGenerationError,
                    CpuOfflineError) as exc:
                kind = type(exc).__name__
                if self._counters is not None:
                    if kind == "StaleWriteError":
                        self._counters["stale_write"] += 1
                    elif kind == "StaleGenerationError":
                        self._counters["stale_generation"] += 1
                self._record_rejection(ts_ms, cpu_id, kind, str(exc))

    def _current_freq(self, cpu_id):
        state = self._store.committed_freq(cpu_id)
        if state is None:
            return self._cpus[cpu_id].opp_table[0].freq_khz
        return state.freq_khz

    def _record_rejection(self, ts_ms, cpu_id, kind, detail):
        rejection = GovernorRejection(
            ts_ms=ts_ms,
            governor_id=self.governor_id,
            cpu_id=cpu_id,
            kind=kind,
            detail=detail,
        )
        self._append_trimmed(self.rejections, rejection)

    @staticmethod
    def _append_trimmed(container, item):
        try:
            container.append(item)
        except Exception:
            container.popleft()
            container.append(item)

    def crash(self):
        self.alive = False

    def recover(self, config):
        self.alive = True
        self.config = config
