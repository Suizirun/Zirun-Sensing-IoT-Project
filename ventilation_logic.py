"""Pure analysis: no serial port, file, HTTP, or sound side effects.

All durations use a caller-supplied continuous clock (seconds). Live mode uses
time.monotonic(); replay uses recorded timestamp differences.
"""
from collections import deque
from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Rules:
    high_ppm: float = 1000
    target_ppm: float = 800
    high_hold_s: float = 120
    target_hold_s: float = 180
    mean_window_s: float = 60
    trend_window_s: float = 300
    stale_s: float = 20
    observe_s: float = 300
    evaluate_s: float = 600
    falling_slope: float = -2
    min_drop_ppm: float = 30
    alert_cooldown_s: float = 600


@dataclass
class Decision:
    state: str
    message: str
    mean_60s_ppm: float | None = None
    slope_5min_ppm_min: float | None = None
    window_open: int | None = None
    open_seconds: float | None = None
    drop_since_open_ppm: float | None = None
    alert: bool = False

    def to_dict(self):
        return asdict(self)


class VentilationMonitor:
    def __init__(self, rules=None):
        self.rules = rules or Rules()
        self.last_alert = {}
        self.reset()

    def reset(self):
        self.samples = deque()
        self.window = None
        self.opened_at = None
        self.open_baseline = None
        self.high_since = None
        self.low_since = None
        self.last_data = None
        self.last_state = None

    def mean(self):
        if not self.samples:
            return None
        cutoff = self.samples[-1][0] - self.rules.mean_window_s
        values = [c for t, c in self.samples if t >= cutoff]
        return sum(values) / len(values)

    def set_window(self, state, now, actual_event=False):
        if state not in (0, 1):
            raise ValueError("window state must be 0 or 1")
        if state == self.window:
            return
        fresh = self.last_data is not None and now - self.last_data < self.rules.stale_s
        enough = bool(self.samples) and self.samples[-1][0] - self.samples[0][0] >= 60
        baseline = self.mean() if fresh and enough else None
        self.window = state
        self.high_since = self.low_since = None
        self.opened_at = now if state else None
        # Initial OPEN is not a known opening action; never invent a baseline.
        self.open_baseline = baseline if state and actual_event else None

    def slope(self, now):
        cutoff = now - self.rules.trend_window_s
        if self.window == 1 and self.opened_at is not None:
            cutoff = max(cutoff, self.opened_at)
        points = [(t, c) for t, c in self.samples if t >= cutoff]
        if len(points) < 40 or points[-1][0] - points[0][0] < 290:
            return None
        x = [(t - points[0][0]) / 60 for t, _ in points]
        y = [c for _, c in points]
        xm, ym = sum(x) / len(x), sum(y) / len(y)
        denom = sum((a - xm) ** 2 for a in x)
        return sum((a - xm) * (b - ym) for a, b in zip(x, y)) / denom if denom else None

    def _decision(self, state, message, now, **fields):
        alert_states = {"OPEN_WINDOW", "TARGET_REACHED", "CHECK_VENTILATION", "DATA_STALE"}
        alert = (
            state in alert_states and state != self.last_state
            and now - self.last_alert.get(state, float("-inf")) >= self.rules.alert_cooldown_s
        )
        if alert:
            self.last_alert[state] = now
        self.last_state = state
        return Decision(state, message, alert=alert, **fields)

    def check_stale(self, now):
        if self.last_data is None or now - self.last_data < self.rules.stale_s:
            return None
        self.reset()
        return self._decision("DATA_STALE", "Data is unavailable. Recommendations are paused until fresh readings arrive and a new trend can be calculated.", now)

    def update(self, now, co2, window):
        # Also reset on gaps when replaying, even if no timer tick occurred.
        self.check_stale(now)
        if self.window != window:
            self.set_window(window, now, actual_event=self.window is not None)
        self.last_data = now
        self.samples.append((now, co2))
        while self.samples and self.samples[0][0] < now - 1200:
            self.samples.popleft()
        average, slope = self.mean(), self.slope(now)
        age = now - self.opened_at if self.opened_at is not None else None
        drop = self.open_baseline - average if self.open_baseline is not None else None
        fields = dict(mean_60s_ppm=average, slope_5min_ppm_min=slope,
                      window_open=self.window, open_seconds=age, drop_since_open_ppm=drop)

        def result(state, message):
            return self._decision(state, message, now, **fields)

        if now - self.samples[0][0] < 60:
            return result("WARMUP", "Collecting one minute of readings before checking the target.")
        if self.window == 0:
            self.low_since = None
            if average >= self.rules.high_ppm:
                if self.high_since is None:
                    self.high_since = now
                if now - self.high_since >= self.rules.high_hold_s:
                    return result("OPEN_WINDOW", "CO₂ is above the configured target. Open the window to ventilate.")
                return result("HIGH_PENDING", "CO₂ is elevated. Checking how long it stays high.")
            self.high_since = None
            return result("MONITORING", "The window is closed. Monitoring continues.")
        self.high_since = None
        if average <= self.rules.target_ppm:
            if self.low_since is None:
                self.low_since = now
        else:
            self.low_since = None
        if (self.low_since is not None and now - self.low_since >= self.rules.target_hold_s
                and age >= self.rules.observe_s):
            return result("TARGET_REACHED", "The CO₂ target has been reached. Consider closing the window and continue monitoring.")
        if age < self.rules.observe_s:
            return result("OBSERVING", "The window is open. Checking how CO₂ responds.")
        if slope is None:
            return result("VENTILATING", "Ventilation is underway. More readings are needed to establish a trend.")
        if slope <= self.rules.falling_slope:
            return result("IMPROVING", "CO₂ is falling while the window is open.")
        if (age >= self.rules.evaluate_s and average > self.rules.target_ppm
                and drop is not None and drop < self.rules.min_drop_ppm):
            return result("CHECK_VENTILATION", "CO₂ has shown little improvement since the window opened. Check ventilation.")
        return result("VENTILATING", "The window is open. Monitoring continues until the CO₂ target can be confirmed.")
