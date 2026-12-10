"""Generation-tagged frequency samples and committed frequency states.

Every sample is a tuple ``(timestamp_ms, generation, freq_khz, util_pct)``.
Reads used for deadline estimation only ever see samples whose generation
matches the CPU's current incarnation; older samples are physically
retained inside a bounded ring but logically invisible, and a re-onlined CPU
starts with an empty view until fresh samples arrive.

The committed-state map is the single frequency truth per CPU.  All writes
pass through :class:`~handoff.fence.GenerationRegistry` fencing, so a stale
governor cannot overwrite state installed under the new configuration.
"""

from dataclasses import dataclass

from .bounded import BoundedMap, BoundedRing


@dataclass(frozen=True)
class FreqSample:
    ts_ms: int
    generation: int
    freq_khz: int
    util_pct: int


@dataclass(frozen=True)
class CommittedFreq:
    cpu_id: int
    generation: int
    freq_khz: int
    ts_ms: int
    epoch: int
    config_seq: int
    governor_id: str


class SampleStore:
    """Bounded per-CPU sample rings and fenced committed-frequency map."""

    def __init__(self, registry, samples_per_cpu=16, max_cpus=4096):
        self._registry = registry
        self._samples_per_cpu = samples_per_cpu
        self._rings = BoundedMap(max_cpus)
        self._committed = BoundedMap(max_cpus)

    def _ring(self, cpu_id):
        ring = self._rings.get(cpu_id)
        if ring is None:
            ring = BoundedRing(self._samples_per_cpu)
            self._rings[cpu_id] = ring
        return ring

    def record_sample(self, cpu_id, sample):
        """Store a sample; rejects anything from a dead incarnation."""
        self._registry.check_sample(cpu_id, sample.generation)
        self._ring(cpu_id).append(sample)

    def current_samples(self, cpu_id):
        """Return only samples from the CPU's current generation."""
        current_gen = self._registry.generation_of(cpu_id)
        return [
            sample
            for sample in self._ring(cpu_id).snapshot()
            if sample.generation == current_gen
        ]

    def has_complete_state(self, cpu_id, min_samples=1):
        """A CPU is schedulable only with current-gen state and samples.

        "Complete" means: a committed frequency written in the current
        generation/epoch plus at least ``min_samples`` current-generation
        samples.  A freshly re-onlined CPU therefore cannot receive work
        until the active governor has observed it at least once.
        """
        if not self._registry.is_online(cpu_id):
            return False
        current_gen = self._registry.generation_of(cpu_id)
        committed = self._committed.get(cpu_id)
        if committed is None or committed.generation != current_gen:
            return False
        if committed.epoch != self._registry.active_epoch:
            return False
        return len(self.current_samples(cpu_id)) >= min_samples

    def commit_freq(self, token, cpu_id, generation, freq_khz, ts_ms):
        """Fenced write: stale governors / stale generations are rejected."""
        self._registry.check_write(token, cpu_id, generation)
        state = CommittedFreq(
            cpu_id=cpu_id,
            generation=generation,
            freq_khz=freq_khz,
            ts_ms=ts_ms,
            epoch=token.epoch,
            config_seq=token.config_seq,
            governor_id=token.governor_id,
        )
        self._committed[cpu_id] = state
        return state

    def committed_freq(self, cpu_id):
        """Return the committed state only if it is current, else None."""
        if not self._registry.is_online(cpu_id):
            return None
        state = self._committed.get(cpu_id)
        if state is None:
            return None
        current_gen = self._registry.generation_of(cpu_id)
        if state.generation != current_gen or \
                state.epoch != self._registry.active_epoch:
            return None
        return state

    def invalidate_on_reonline(self, cpu_id):
        """Drop the committed pointer when a CPU is re-onlined.

        The old ring entry is retained for audit but invisible; the map
        entry is removed so ``has_complete_state`` is false immediately.
        """
        if cpu_id in self._committed:
            del self._committed[cpu_id]
