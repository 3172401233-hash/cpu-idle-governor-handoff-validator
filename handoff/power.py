"""Rack-level power accounting with a hard, never-exceeded cap.

Power is the sum of:

* a fixed static/background draw (fans, memory, fabric ...),
* one OPP power value per online CPU, taken from its *committed* frequency.

Every proposed frequency change is evaluated against the cap *before* it is
installed; a change that would breach the rack budget is refused, so the
scheduler must find a lower OPP or leave the job queued.  Headroom is a
first-class, bounded value used both by the scheduler and the validator.
"""


class PowerCapExceeded(Exception):
    """Proposed frequency plan would exceed the rack power cap."""


class RackPowerModel:
    def __init__(self, cap_mw, static_mw, cpus, store):
        if static_mw > cap_mw:
            raise ValueError("static draw already exceeds the rack cap")
        self._cap_mw = cap_mw
        self._static_mw = static_mw
        self._cpus = cpus
        self._store = store

    @property
    def cap_mw(self):
        return self._cap_mw

    @property
    def static_mw(self):
        return self._static_mw

    def _power_at(self, cpu, freq_khz):
        chosen = cpu.opp_table[0]
        for point in cpu.opp_table:
            if point.freq_khz <= freq_khz:
                chosen = point
            else:
                break
        return chosen.power_mw

    def committed_power_mw(self, registry):
        """Current draw based on committed, fenced frequency state."""
        total = self._static_mw
        for cpu_id in registry.online_cpus():
            cpu = self._cpus[cpu_id]
            state = self._store.committed_freq(cpu_id)
            if state is None:
                total += cpu.min_power_point().power_mw
            else:
                total += self._power_at(cpu, state.freq_khz)
        return total

    def headroom_mw(self, registry):
        """Non-negative spare power under the current committed plan."""
        return self._cap_mw - self.committed_power_mw(registry)

    def check_plan(self, registry, overrides):
        """Validate a hypothetical mapping cpu_id -> freq_khz.

        Raises :class:`PowerCapExceeded` if the plan breaches the cap.
        Offline CPUs and CPUs absent from ``overrides`` keep their current
        committed draw (minimum OPP if no committed state exists yet).
        """
        total = self._static_mw
        for cpu_id in registry.online_cpus():
            cpu = self._cpus[cpu_id]
            if cpu_id in overrides:
                total += self._power_at(cpu, overrides[cpu_id])
                continue
            state = self._store.committed_freq(cpu_id)
            if state is None:
                total += cpu.min_power_point().power_mw
            else:
                total += self._power_at(cpu, state.freq_khz)
        if total > self._cap_mw:
            raise PowerCapExceeded(
                f"plan needs {total} mW, cap is {self._cap_mw} mW"
            )
        return total

    def feasible_points(self, cpu, registry, overrides):
        """OPP points for ``cpu`` that keep the whole rack within cap."""
        result = []
        for point in cpu.points_at_or_below(cpu.thermal_limit_khz):
            trial = dict(overrides)
            trial[cpu.cpu_id] = point.freq_khz
            try:
                self.check_plan(registry, trial)
            except PowerCapExceeded:
                break
            result.append(point)
        return result
