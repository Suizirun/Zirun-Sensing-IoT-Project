"""Local API and one background collector. Run: py server.py --port COM5"""
import argparse
import copy
import csv
import math
import sys
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from collect_co2_window import run_replay, run_serial
from desktop_dashboard import DesktopDashboard
from ventilation_logic import Decision, VentilationMonitor

ROOT = Path(__file__).resolve().parent


class MonitorService:
    def __init__(self, port="COM5", replay=None, events=None, speed=60, http_port=8000):
        self.port, self.replay, self.events, self.speed = port, replay, events, speed
        self.mode = "replay" if replay else "live"
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.warning_thread = None
        self.desktop_dashboard = DesktopDashboard(f"http://127.0.0.1:{http_port}/")
        self.monitor = VentilationMonitor()
        self.status = "starting"
        self.error = None
        self.latest = None
        self.last_received_wall = None
        self.clock = 0
        self.decision = Decision("WAITING", "Waiting for the first valid reading.")
        self.history = deque(maxlen=18000)  # about 25 hours at a 5 s cadence
        self.event_log = deque(maxlen=1000)
        self.alerts = deque(maxlen=200)
        self.alert_id = 0
        self.segment = 0
        self.last_elapsed = None
        self.last_sample = None
        self.last_sample_time = None
        self.writers = {}
        self.files = {}
        self.sample_count = 0
        self.latest_message = ""
        self.session = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        folder = ROOT / "data"
        if self.replay:
            folder = folder / "replay"  # never mix replay with real experiments
        self.paths = {
            "measurements": folder / f"co2_{self.session}.csv",
            "events": folder / f"window_events_{self.session}.csv",
            "analysis": folder / f"analysis_{self.session}.csv",
        }

    def start(self):
        if self.thread is not None:
            raise RuntimeError("Collector already started")
        self.thread = threading.Thread(target=self._run, name="co2-collector", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    def _open_files(self):
        headers = {
            "measurements": ["timestamp", "elapsed_s", "co2_ppm", "temperature_c", "humidity_pct", "window_open"],
            "events": ["timestamp", "elapsed_s", "event", "window_open"],
            "analysis": ["timestamp", "elapsed_s", "mean_60s_ppm", "slope_5min_ppm_min", "state", "alert", "message"],
        }
        for name, path in self.paths.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            self.files[name] = path.open("x", newline="", encoding="utf-8")
            self.writers[name] = csv.writer(self.files[name])
            self._write(name, headers[name])

    def _write(self, name, row):
        if name in self.writers:
            self.writers[name].writerow(row)
            self.files[name].flush()

    def _run(self):
        try:
            self._open_files()
            if self.replay:
                run_replay(self.stop_event, self.ingest, self.replay, self.speed, self.events)
            else:
                run_serial(self.stop_event, self.ingest, self.port)
        except Exception as exc:
            with self.lock:
                self.status = "error"
                self.error = f"{type(exc).__name__}: {exc}"
                self.monitor.reset()
                self.decision = Decision("ERROR", "Data collection stopped. Check the terminal and device connection, then restart the server.")
            print(self.error, flush=True)
        finally:
            for file in self.files.values():
                file.close()

    def _event(self, stamp, elapsed, event, state=None):
        self.event_log.append(dict(timestamp=stamp, elapsed_s=elapsed,
                                   event=event, window_open=state))
        self._write("events", [stamp, elapsed, event, "" if state is None else state])

    def _record_decision(self, decision, stamp, elapsed=""):
        self.decision = decision
        self._write("analysis", [stamp, elapsed, decision.mean_60s_ppm,
                                  decision.slope_5min_ppm_min, decision.state,
                                  int(decision.alert), decision.message])
        if decision.alert:
            self.alert_id += 1
            self.alerts.append(dict(id=self.alert_id, timestamp=stamp,
                                    state=decision.state, message=decision.message))
            print(f"[Alert] {stamp} {decision.message}", flush=True)
            if decision.state == "OPEN_WINDOW" and self.mode == "live" and sys.platform == "win32":
                import winsound

                try:
                    winsound.PlaySound(
                        str(ROOT / "static" / "promise-616.wav"),
                        winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
                    )
                except RuntimeError as exc:
                    print(f"Could not play the open-window alert: {exc}", flush=True)
                if self.warning_thread is None or not self.warning_thread.is_alive():
                    self.warning_thread = threading.Thread(
                        target=self.desktop_dashboard.show,
                        name="co2-desktop-warning", daemon=True,
                    )
                    self.warning_thread.start()

    def _reset(self, stamp, event, elapsed=""):
        self.segment += 1
        self.monitor.reset()
        self.last_elapsed = self.last_sample = self.last_sample_time = None
        self._event(stamp, elapsed, event)
        self.decision = Decision("WARMUP", "The device started or its clock moved backwards. Collecting fresh readings.")

    def ingest(self, kind, payload, stamp, now):
        with self.lock:
            self.clock = now
            if kind == "connected":
                self.status = "running"
                return
            if kind == "finished":
                self.status = "replay_complete"
                return
            if kind == "log":
                self.latest_message = payload["message"]
                return
            if kind == "boot":
                self._reset(stamp, "boot")
                return
            # Check freshness before interpreting either events or samples.
            stale = self.monitor.check_stale(now)
            if stale:
                self.segment += 1
                self._event(stamp, "", "data_stale")
                self._record_decision(stale, stamp)
            if kind == "tick":
                return
            if kind == "window":
                state = payload["window_open"]
                changed = state != self.monitor.window
                self.monitor.set_window(state, now, payload["actual_event"])
                event = ("opened" if state else "closed") if payload["actual_event"] else "initial_state"
                self._event(stamp, payload["elapsed_s"], event, state)
                if changed and self.monitor.last_data is not None:
                    # Clear an obsolete close/open recommendation immediately.
                    self.decision = Decision("WINDOW_CHANGED", "Window status updated. Waiting for the next CO₂ reading.", window_open=state)
                return
            if kind != "sample":
                return
            signature = tuple(payload[k] for k in ("elapsed_s", "co2_ppm", "temperature_c", "humidity_pct", "window_open"))
            # Same device packet, not merely the same CO2 reading.
            if signature == self.last_sample and self.last_sample_time is not None and now - self.last_sample_time < 20:
                return
            elapsed, state = payload["elapsed_s"], payload["window_open"]
            if self.last_elapsed is not None and elapsed < self.last_elapsed:
                self._reset(stamp, "device_time_reset", elapsed)
            if self.monitor.window is None:
                self._event(stamp, elapsed, "first_sample_state", state)
            elif self.monitor.window != state:
                # A missed event: timing is known only to the sample interval.
                self._event(stamp, elapsed, "sample_inferred_opened" if state else "sample_inferred_closed", state)
            decision = self.monitor.update(now, payload["co2_ppm"], state)
            self.latest = dict(timestamp=stamp, **payload)
            self.last_received_wall = time.monotonic()
            self._write("measurements", [stamp, *signature])
            self._record_decision(decision, stamp, elapsed)
            self.history.append(dict(**self.latest, segment=self.segment))
            self.sample_count += 1
            self.last_elapsed, self.last_sample, self.last_sample_time = elapsed, signature, now

    def snapshot(self):
        with self.lock:
            age = None if self.last_received_wall is None else time.monotonic() - self.last_received_wall
            current = self.decision.to_dict()
            # Never report an old recommendation as current after lost telemetry.
            if self.mode == "live" and age is not None and age >= self.monitor.rules.stale_s:
                current = Decision("DATA_STALE", "Data is unavailable. Recommendations are paused and previous readings are shown for reference.").to_dict()
            if self.status == "error":
                current = Decision("ERROR", "Data collection stopped. Check the terminal for details and restart the server.").to_dict()
            known_window = self.monitor.window
            current["window_open"] = known_window
            if known_window == 1 and self.monitor.opened_at is not None:
                clock_now = time.monotonic() if self.mode == "live" else self.clock
                current["open_seconds"] = max(0, clock_now - self.monitor.opened_at)
            return copy.deepcopy(dict(
                mode=self.mode, status=self.status, error=self.error, session=self.session,
                desktop_warning=self.mode == "live" and sys.platform == "win32",
                source=str(self.replay) if self.replay else self.port,
                replay_speed=self.speed if self.replay else None,
                latest=self.latest, decision=current, received_age_s=age,
                fresh=self.status == "running" and age is not None and (self.mode == "replay" or age < self.monitor.rules.stale_s),
                sample_count=self.sample_count, alerts=list(self.alerts),
                events=list(self.event_log)[-50:], latest_message=self.latest_message,
                rules=asdict(self.monitor.rules), files={k: p.name for k, p in self.paths.items()},
                history_points=len(self.history)))

    def get_history(self, minutes=60):
        with self.lock:
            if not self.history:
                return {"points": [], "events": []}
            end = datetime.fromisoformat(self.history[-1]["timestamp"]).timestamp()
            cutoff = end - minutes * 60
            points = [p for p in self.history if datetime.fromisoformat(p["timestamp"]).timestamp() >= cutoff]
            events = [e for e in self.event_log if datetime.fromisoformat(e["timestamp"]).timestamp() >= cutoff]
            return copy.deepcopy(dict(points=points, events=events))


def create_app(service=None):
    service = service or MonitorService()

    @asynccontextmanager
    async def lifespan(app):
        service.start()
        yield
        service.stop()

    app = FastAPI(title="CO2 Local Monitor", version="1.0.0", lifespan=lifespan)
    app.state.monitor_service = service

    @app.middleware("http")
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/status")
    def status():
        return JSONResponse(service.snapshot())

    @app.get("/api/history")
    def history(minutes: int = Query(60, ge=5, le=1440)):
        return service.get_history(minutes)

    @app.get("/api/health")
    def health():
        state = service.snapshot()
        return {"api": "ok", "collector": state["status"], "fresh": state["fresh"]}

    @app.get("/api/files/{kind}")
    def download(kind: str):
        if kind not in service.paths or not service.paths[kind].exists():
            raise HTTPException(404, "Session file not found")
        path = service.paths[kind]
        return FileResponse(path, media_type="text/csv", filename=path.name)

    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(ROOT / "static" / "index.html")

    return app


def main():
    parser = argparse.ArgumentParser(description="CO2 monitor (USB or Bluetooth serial port) with local dashboard")
    parser.add_argument("--port", default="COM5", help="ESP32 serial port: USB or Bluetooth outgoing COM port")
    parser.add_argument("--http-port", type=int, default=8000)
    parser.add_argument("--replay", type=Path, help="CSV with window_open column")
    parser.add_argument("--events", type=Path, help="Optional matching window_events CSV")
    parser.add_argument("--speed", type=float, default=60, help="Replay speed, e.g. 60 = 1 hour/minute")
    args = parser.parse_args()
    if not math.isfinite(args.speed) or args.speed <= 0:
        parser.error("--speed must be positive and finite")
    if args.replay and not args.replay.is_file():
        parser.error("--replay file does not exist")
    if args.events and (not args.replay or not args.events.is_file()):
        parser.error("--events requires an existing file and --replay")
    if args.replay and args.events is None:
        candidate = args.replay.with_name(args.replay.name.replace("co2_", "window_events_", 1))
        if candidate.is_file():
            args.events = candidate
    service = MonitorService(args.port, args.replay, args.events, args.speed, http_port=args.http_port)
    print(f"Open http://127.0.0.1:{args.http_port}", flush=True)
    # No reload, no multiple workers: one physical port, one collector, one store.
    uvicorn.run(create_app(service), host="127.0.0.1", port=args.http_port,
                reload=False, workers=1, access_log=False)


if __name__ == "__main__":
    main()
