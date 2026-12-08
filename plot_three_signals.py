"""Post-session plots, not a serial reader. Existing plotting script may also be kept."""
import argparse
import csv
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, help="Measurement CSV; default newest live data")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    if args.csv:
        path = args.csv
    else:
        files = sorted((root / "data").glob("co2_*.csv"))
        if not files:
            raise SystemExit("No live CSV found. Use --csv for a replay CSV.")
        path = files[-1]
    df = pd.read_csv(path)
    if df.empty:
        raise SystemExit("CSV is empty")
    tz = ZoneInfo("Europe/London")
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="ISO8601").dt.tz_convert(tz)
    df = df.sort_values("timestamp").set_index("timestamp")
    event_path = path.with_name(path.name.replace("co2_", "window_events_", 1))
    changes = [(t, 1, int(row.window_open)) for t, row in df.iterrows()] if "window_open" in df else []
    actions = []
    if event_path.exists():
        with event_path.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                t = pd.Timestamp(row["timestamp"]).tz_convert(tz)
                if row["event"] in ("boot", "device_time_reset", "data_stale"):
                    changes.append((t, 0, None))
                elif row["window_open"] != "":
                    changes.append((t, 0, int(row["window_open"])))
                if row["event"] in ("opened", "closed"):
                    actions.append((t, row["event"]))
    intervals, opened = [], None
    for t, _, state in sorted(changes, key=lambda x: (x[0], x[1])):
        if state == 1 and opened is None:
            opened = t
        elif state != 1 and opened is not None:
            intervals.append((opened, t))
            opened = None
    if opened is not None:
        intervals.append((opened, df.index.max()))
    fig, axes = plt.subplots(3, 1, figsize=(13, 9), sharex=True)
    settings = [("co2_ppm", "CO2 (ppm)", "tab:orange"),
                ("temperature_c", "Temperature (°C)", "tab:red"),
                ("humidity_pct", "Relative humidity (%)", "tab:blue")]
    means = df[[s[0] for s in settings]].resample("1min").mean()
    # Do not bridge long gaps or elapsed time resets in a presentation curve.
    breaks = df.index.to_series().diff().dt.total_seconds().ge(20)
    if "elapsed_s" in df:
        breaks |= df.elapsed_s.diff().lt(0)
    groups = breaks.cumsum()
    for ax, (column, label, color) in zip(axes, settings):
        ax.plot(df.index, df[column], ".", color=color, alpha=0.3, markersize=2, label="Raw samples")
        for i, (_, group) in enumerate(df.groupby(groups)):
            mean = group[column].resample("1min").mean()
            ax.plot(mean.index, mean, color=color, linewidth=1.8,
                    label="1-minute mean" if i == 0 else None)
        for i, (a, b) in enumerate(intervals):
            ax.axvspan(a, b, color="mediumseagreen", alpha=0.18,
                       label="Window open" if i == 0 else None)
        for t, action in actions:
            ax.axvline(t, color="gray", linestyle="--", linewidth=0.7)
        ax.set_ylabel(label)
        ax.grid(alpha=0.2)
        ax.legend(loc="best", fontsize=8)
    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=tz))
    axes[-1].set_xlabel("Time (Europe/London)")
    fig.suptitle(path.name)
    fig.autofmt_xdate()
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    output = path.with_name(path.stem + "_three_signals.png")
    fig.savefig(output, dpi=180)
    print(output)
    plt.show()


if __name__ == "__main__":
    main()
