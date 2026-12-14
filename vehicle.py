"""Vehicle simulation, worker boundary, and time-based speed evidence."""
from bisect import bisect_right
from dataclasses import asdict, dataclass
import math
import queue
import threading
import time
from typing import Protocol


@dataclass(frozen=True)
class SpeedCriteria:
    max_age_s: float
    min_coverage: float
    min_steady_s: float
    tolerance_pct: float


# For offline demonstration only. Real limits require the approved vehicle profile.
DEMO_CRITERIA = SpeedCriteria(0.35, 0.95, 0.5, 15.0)


@dataclass(frozen=True)
class Feedback:
    speed_mps: float
    stationary: bool
    driver_control: bool


class VehicleBackend(Protocol):
    def read(self) -> Feedback: ...
    def apply_target(self, speed_mps: float) -> bool: ...
    def close(self) -> None: ...


class SimulatedVehicle:
    def __init__(self):
        self.target = None
        self.moving = False

    def read(self):
        return Feedback(self.target if self.moving else 0.0, not self.moving, True)

    def apply_target(self, speed_mps):
        if self.moving or not math.isfinite(speed_mps) or not 0.1 <= speed_mps <= 1.0:
            return False
        self.target = speed_mps
        return True

    def set_moving(self, moving):
        if moving and self.target is None:
            raise ValueError('Simulation needs an accepted target before moving')
        self.moving = moving

    def close(self):
        self.moving = False
        self.target = None


class VehicleWorker(threading.Thread):
    """Owns vehicle I/O. The consumer owns the journal, UI and run state."""

    def __init__(self, backend: VehicleBackend):
        super().__init__(daemon=True)
        self.backend = backend
        self.created_at = time.monotonic()
        self.events = queue.Queue(maxsize=256)
        self.commands = queue.Queue(maxsize=8)
        self.stop_requested = threading.Event()
        self.fault = None

    def emit(self, kind, **data):
        self.events.put_nowait(dict(kind=kind, at=time.monotonic(), **data))

    def request(self, command, value):
        if self.stop_requested.is_set() or self.fault or not self.is_alive():
            raise ValueError('Vehicle connection is unavailable')
        self.commands.put_nowait((command, value))

    def run(self):
        try:
            next_read = 0.0
            while not self.stop_requested.is_set():
                now = time.monotonic()
                if now >= next_read:
                    self.emit('feedback', **asdict(self.backend.read()))
                    next_read = now + 0.1
                try:
                    command, value = self.commands.get(timeout=max(0, next_read - time.monotonic()))
                except queue.Empty:
                    continue
                if self.stop_requested.is_set():
                    break
                if command == 'target':
                    feedback = self.backend.read()
                    accepted = feedback.stationary and feedback.driver_control and self.backend.apply_target(value)
                    self.emit('target_result', speed_mps=value, accepted=accepted)
                elif command == 'simulate_motion' and isinstance(self.backend, SimulatedVehicle):
                    self.backend.set_moving(value)
                    self.emit('feedback', **asdict(self.backend.read()))
        except queue.Full:
            self.fault = '车速队列积压'
        except Exception as exc:
            self.fault = str(exc)
        finally:
            try:
                self.backend.close()
            except Exception as exc:
                self.fault = self.fault or str(exc)


def speed_evidence(samples, target, duration, criteria):
    """Measure freshness coverage and the longest uninterrupted in-tolerance interval."""
    rows = sorted((s for s in samples if s['t'] <= duration), key=lambda s: s['t'])
    covered = weighted_speed = longest = streak = 0.0
    previous_end = None
    tolerance = target * criteria['tolerance_pct'] / 100
    for i, sample in enumerate(rows):
        start = max(0.0, sample['t'])
        next_time = rows[i + 1]['t'] if i + 1 < len(rows) else duration
        end = min(duration, next_time, sample['t'] + criteria['max_age_s'])
        if end <= start:
            continue
        span = end - start
        speed = sample['speed_mps']
        covered += span
        weighted_speed += speed * span
        if sample.get('driver_control', True) and abs(speed - target) <= tolerance + 1e-12:
            contiguous = previous_end is not None and math.isclose(previous_end, start, rel_tol=0, abs_tol=1e-12)
            streak = (streak if contiguous else 0.0) + span
            longest = max(longest, streak)
        else:
            streak = 0.0
        previous_end = end
    coverage = min(1.0, covered / duration) if duration > 0 else 0.0
    average = weighted_speed / covered if covered else None
    valid = (average is not None and coverage + 1e-12 >= criteria['min_coverage']
             and longest + 1e-12 >= criteria['min_steady_s']
             and abs(average - target) <= tolerance + 1e-12)
    return dict(vehicle_coverage=coverage, vehicle_mean_mps=average,
                vehicle_steady_s=longest, vehicle_speed_valid=valid)


def align_speed(readings, samples, max_age):
    """Attach the latest prior fresh speed without changing the original readings."""
    samples = sorted(samples, key=lambda sample: sample['t'])
    times = [sample['t'] for sample in samples]
    for row in readings:
        i = bisect_right(times, row['t']) - 1
        age = row['t'] - times[i] if i >= 0 else None
        if age is not None and age <= max_age + 1e-12:
            yield dict(row, vehicle_speed_mps=samples[i]['speed_mps'], vehicle_speed_age_s=age,
                       vehicle_speed_status='fresh')
        else:
            yield dict(row, vehicle_speed_mps=None, vehicle_speed_age_s=age,
                       vehicle_speed_status='stale' if i >= 0 else 'missing')
