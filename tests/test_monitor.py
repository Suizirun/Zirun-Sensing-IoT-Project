import math
import unittest

from fastapi.testclient import TestClient

from collect_co2_window import load_replay, parse_line
from server import MonitorService, create_app
from ventilation_logic import VentilationMonitor


def sample(elapsed, co2=1100, window=0):
    return dict(elapsed_s=elapsed, co2_ppm=co2, temperature_c=22,
                humidity_pct=50, window_open=window)


class LogicTests(unittest.TestCase):
    def test_sustained_high_and_one_alert(self):
        m = VentilationMonitor()
        results = [m.update(t, 1100, 0) for t in range(0, 301, 5)]
        alerts = [i * 5 for i, d in enumerate(results) if d.alert]
        self.assertEqual(alerts, [180])
        self.assertEqual(results[-1].state, "OPEN_WINDOW")

    def test_no_alert_for_short_high(self):
        m = VentilationMonitor()
        for t in range(0, 300, 5):
            d = m.update(t, 1100 if t < 90 else 700, 0)
            self.assertFalse(d.alert)

    def test_open_baseline_and_recovery(self):
        m = VentilationMonitor()
        for t in range(0, 185, 5):
            m.update(t, 1100, 0)
        m.set_window(1, 185, True)
        self.assertAlmostEqual(m.open_baseline, 1100)
        alerts = []
        for t in range(185, 800, 5):
            d = m.update(t, 700, 1)
            if d.alert:
                alerts.append(d.state)
        self.assertEqual(alerts, ["TARGET_REACHED"])
        self.assertAlmostEqual(d.drop_since_open_ppm, 400)
        m.set_window(0, 800, True)
        self.assertEqual(m.update(800, 700, 0).state, "MONITORING")

    def test_no_false_baseline_on_initial_open(self):
        m = VentilationMonitor()
        for t in range(0, 700, 5):
            d = m.update(t, 1100, 1)
        self.assertIsNone(d.drop_since_open_ppm)
        self.assertNotEqual(d.state, "CHECK_VENTILATION")

    def test_stale_resets_confirmation(self):
        m = VentilationMonitor()
        for t in range(0, 180, 5):
            m.update(t, 1100, 0)
        self.assertEqual(m.check_stale(195).state, "DATA_STALE")
        self.assertIsNone(m.check_stale(196))
        self.assertEqual(m.update(200, 1100, 0).state, "WARMUP")

    def test_no_improvement_and_declining_slope(self):
        m = VentilationMonitor()
        for t in range(0, 125, 5):
            m.update(t, 1100, 0)
        m.set_window(1, 125, True)
        for t in range(125, 731, 5):
            d = m.update(t, 1100, 1)
        self.assertEqual(d.state, "CHECK_VENTILATION")
        m = VentilationMonitor()
        for t in range(0, 301, 5):
            d = m.update(t, 1200 - t / 3, 0)
        self.assertAlmostEqual(d.slope_5min_ppm_min, -20)


class IntegrationTests(unittest.TestCase):
    def test_parser(self):
        self.assertEqual(parse_line("#WINDOW,10.5,1")[1]["window_open"], 1)
        for line in ["1,nan,22,50,0", "1,800,22,50,2", "x,y", "#WINDOW,inf,0"]:
            with self.assertRaises(ValueError):
                parse_line(line)

    def test_service_events_dedup_reset_api(self):
        service = MonitorService()
        stamp = "2026-11-08T12:00:00+00:00"
        for t in range(0, 185, 5):
            service.ingest("sample", sample(t), stamp, t)
        n = service.sample_count
        service.ingest("sample", sample(180), stamp, 181)
        self.assertEqual(service.sample_count, n)
        service.ingest("window", dict(elapsed_s=183, window_open=1, actual_event=True), stamp, 183)
        self.assertEqual(service.snapshot()["decision"]["state"], "WINDOW_CHANGED")
        self.assertEqual(service.monitor.open_baseline, 1100)
        service.ingest("boot", {}, stamp, 184)
        self.assertIsNone(service.monitor.window)
        # TestClient without context intentionally avoids opening a physical port.
        client = TestClient(create_app(service))
        self.assertEqual(client.get("/api/status").status_code, 200)
        self.assertEqual(client.get("/api/history?minutes=0").status_code, 422)
        self.assertEqual(client.get("/api/files/secrets").status_code, 404)
        self.assertEqual(client.get("/").status_code, 200)

    def test_bundled_csv_replay_in_recorded_time(self):
        service = MonitorService(replay="examples/co2_demo.csv")
        packets = load_replay("examples/co2_demo.csv")
        origin = packets[0][0]
        for t, _, kind, payload, stamp in packets:
            service.ingest(kind, payload, stamp, t - origin)
        self.assertGreater(service.sample_count, 4000)
        self.assertTrue(any(e["event"].startswith("sample_inferred_") for e in service.event_log))
        self.assertTrue(any(a["state"] == "OPEN_WINDOW" for a in service.alerts))
        self.assertTrue(any(a["state"] == "TARGET_REACHED" for a in service.alerts))


if __name__ == "__main__":
    unittest.main()
