"""Hotplug generation registry and governor epoch fencing.

Two independent version axes are tracked:

* **Generation** per CPU: incremented on every offline->online transition.
  Frequency samples and committed frequency states are tagged with the
  generation they were produced in, so state from a previous incarnation is
  never accepted after re-hotplug.
* **Governor epoch / config sequence**, cluster-wide: a new configuration
  activation gets a strictly increasing epoch.  Writes carrying an older
  epoch (stale governor after handoff) are rejected before they touch any
  frequency state.

Every write therefore has to present a valid :class:`FenceToken`; the
registry is the single authority that decides whether the write belongs to
the current timeline.
"""

from dataclasses import dataclass

from .bounded import BoundedMap


class StaleWriteError(Exception):
    """A governor tried to commit state from a superseded configuration."""


class StaleGenerationError(Exception):
    """A sample/state referenced a previous hotplug incarnation of a CPU."""


class CpuOfflineError(Exception):
    """The target CPU is currently offline."""


@dataclass(frozen=True)
class FenceToken:
    """Capability presented by every governor state write."""

    governor_id: str
    epoch: int
    config_seq: int


@dataclass(frozen=True)
class CpuGeneration:
    cpu_id: int
    generation: int
    online: bool
    since_ms: int


class GenerationRegistry:
    """Authoritative registry of CPU incarnations and the active epoch."""

    def __init__(self, cpu_ids, start_ms=0, max_cpus=4096):
        self._generations = BoundedMap(max_cpus)
        self._active_epoch = 0
        self._active_config_seq = 0
        for cpu_id in cpu_ids:
            self._generations[cpu_id] = CpuGeneration(
                cpu_id=cpu_id,
                generation=1,
                online=True,
                since_ms=start_ms,
            )

    @property
    def active_epoch(self):
        return self._active_epoch

    @property
    def active_config_seq(self):
        return self._active_config_seq

    def generation_of(self, cpu_id):
        return self._generations[cpu_id].generation

    def is_online(self, cpu_id):
        return self._generations[cpu_id].online

    def online_cpus(self):
        return [
            cpu_id
            for cpu_id, gen in self._generations.items()
            if gen.online
        ]

    def offline_cpu(self, cpu_id, at_ms):
        """Offline a CPU: its incarnation is marked dead but retained."""
        current = self._generations[cpu_id]
        self._generations[cpu_id] = CpuGeneration(
            cpu_id=cpu_id,
            generation=current.generation,
            online=False,
            since_ms=at_ms,
        )

    def online_cpu(self, cpu_id, at_ms):
        """Re-online a CPU under a brand-new generation number."""
        current = self._generations[cpu_id]
        new_generation = current.generation + 1
        self._generations[cpu_id] = CpuGeneration(
            cpu_id=cpu_id,
            generation=new_generation,
            online=True,
            since_ms=at_ms,
        )
        return new_generation

    def activate_config(self, config_seq, at_ms):
        """Advance the active epoch; older tokens become invalid."""
        if config_seq <= self._active_config_seq:
            raise ValueError(
                f"config_seq {config_seq} is not newer than "
                f"active {self._active_config_seq}"
            )
        self._active_epoch += 1
        self._active_config_seq = config_seq
        return FenceToken(
            governor_id="active",
            epoch=self._active_epoch,
            config_seq=config_seq,
        )

    def token_for(self, governor_id, config_seq):
        """Mint a token; only the active config yields a current token."""
        if config_seq != self._active_config_seq:
            raise StaleWriteError(
                f"governor {governor_id} references config {config_seq}, "
                f"active is {self._active_config_seq}"
            )
        return FenceToken(
            governor_id=governor_id,
            epoch=self._active_epoch,
            config_seq=config_seq,
        )

    def check_write(self, token, cpu_id, generation):
        """Gate one state write. Raises on any timeline mismatch."""
        if token.epoch != self._active_epoch or \
                token.config_seq != self._active_config_seq:
            raise StaleWriteError(
                f"epoch {token.epoch}/{token.config_seq} is stale "
                f"(active {self._active_epoch}/{self._active_config_seq})"
            )
        current = self._generations[cpu_id]
        if not current.online:
            raise CpuOfflineError(f"cpu {cpu_id} is offline")
        if generation != current.generation:
            raise StaleGenerationError(
                f"cpu {cpu_id} gen {generation} != current {current.generation}"
            )

    def check_sample(self, cpu_id, generation):
        """Gate one sample read used by deadline estimation."""
        current = self._generations[cpu_id]
        if not current.online:
            raise CpuOfflineError(f"cpu {cpu_id} is offline")
        if generation != current.generation:
            raise StaleGenerationError(
                f"sample gen {generation} for cpu {cpu_id} != "
                f"current {current.generation}"
            )
