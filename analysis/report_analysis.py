"""Reproduce every number reported in the coursework report.

Usage (from the project root):
    python analysis/report_analysis.py          # the 13 sessions analysed in the report
    python analysis/report_analysis.py --all    # every session currently in data/

Needs: pandas, numpy (see requirements_plot.txt). Writes analysis/out/summary.txt and
analysis/out/episodes.csv. Only the recorded CSVs in data/ are read; nothing is simulated.
"""
import glob, os, sys, dataclasses
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(ROOT, 'data'); OUT = os.path.join(ROOT, 'analysis', 'out'); os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, ROOT)
from ventilation_logic import VentilationMonitor, Rules

C_BG = 420.0  # assumed background CO2 for the decay model (ppm)
log = []
def say(*a):
    s = ' '.join(str(x) for x in a); print(s); log.append(s)

def load(sid):
    f = f'{D}/co2_{sid}.csv'; df = pd.read_csv(f)
    if 'timestamp' not in df.columns:  # early 4-column logs without header
        df = pd.read_csv(f, header=None, names=['timestamp', 'elapsed_s', 'co2_ppm', 'temperature_c', 'humidity_pct'])
    df['t'] = pd.to_datetime(df['timestamp'], utc=True, format='ISO8601'); return df
def events(sid):
    f = f'{D}/window_events_{sid}.csv'
    if not os.path.exists(f): return None
    e = pd.read_csv(f); e['t'] = pd.to_datetime(e['timestamp'], utc=True, format='ISO8601'); return e
def AH(T, RH):  # absolute humidity, g/m3 (Magnus)
    return 6.112 * np.exp(17.67 * T / (T + 243.5)) * RH * 2.1674 / (273.15 + T)

# Sessions analysed in the report (3 Nov - 4 Dec 2026). Sessions recorded later are
# excluded by default so that the reported numbers stay reproducible.
REPORT_SESSIONS = [
    '20261103_204742_421196', '20261104_120510_585201', '20261105_135150_168565',
    '20261105_190428_185087', '20261108_121424_641193', '20261108_204742_589461',
    '20261203_154825_658992', '20261203_200243_260337', '20261203_214240_747337',
    '20261203_230813_644975', '20261203_235751_116537', '20261204_153052_329523',
    '20261204_171510_989720',
]
ALL_SESSIONS = sorted(os.path.basename(f)[4:-4] for f in glob.glob(f'{D}/co2_*.csv'))
if '--all' in sys.argv:
    SESS = ALL_SESSIONS
else:
    missing = [s for s in REPORT_SESSIONS if s not in ALL_SESSIONS]
    if missing:
        sys.exit(f'Missing session files in data/: {missing}')
    SESS = REPORT_SESSIONS
FIELD = [s for s in SESS if events(s) is not None]

# ---- 1. dataset inventory
n = h = 0
for s in SESS:
    d = load(s); n += len(d); h += (d.t.iloc[-1] - d.t.iloc[0]).total_seconds() / 3600
say(f'Sessions {len(SESS)}, samples {n}, hours {h:.2f}; contact-equipped sessions {len(FIELD)}')
bt = load('20261204_171510_989720'); dt = bt.t.diff().dt.total_seconds()
say(f'Bluetooth session: {len(bt)} samples, {(bt.t.iloc[-1]-bt.t.iloc[0]).total_seconds()/3600:.2f} h, '
    f'interval median {dt.median():.3f} s, p95 {dt.quantile(.95):.3f} s, max {dt.max():.2f} s')

# ---- 2. noise and estimator standard errors
res = pd.concat([(lambda d: (d.co2_ppm - d.co2_ppm.rolling(13, center=True).mean()).dropna())(load(s).drop_duplicates()) for s in SESS])
sig = 1.4826 * np.median(np.abs(res - res.median()))
x = np.arange(60) * 5 / 60; sxx = ((x - x.mean()) ** 2).sum()
say(f'Noise sigma (robust) {sig:.2f} ppm; SE 60 s mean {sig/np.sqrt(12):.2f} ppm; SE 5-min slope {sig/np.sqrt(sxx):.3f} ppm/min')

# ---- 3. pilot (5 Nov), times from the hand-written log
def pilot(sid, open_s):
    d = load(sid).drop_duplicates(); t0 = pd.Timestamp(open_s, tz='UTC')
    d['m'] = np.floor((d.t - t0).dt.total_seconds() / 60).astype(int)
    b = d.groupby('m').co2_ppm.mean()
    sl = lambda a, z: np.polyfit(b.loc[a:z-1].index, b.loc[a:z-1].values, 1)[0]
    return b, sl(-10, 0), sl(0, 10), sl(10, 20), b.loc[-1] - b.loc[19]
P = [('Door 14:45', '20261105_135150_168565', '2026-11-05 14:45'), ('Door 15:50', '20261105_135150_168565', '2026-11-05 15:50'),
     ('Window 20:00', '20261105_190428_185087', '2026-11-05 20:00'), ('Window 21:25', '20261105_190428_185087', '2026-11-05 21:25')]
for nme, s, o in P:
    _, a, c, e_, f = pilot(s, o); say(f'Pilot {nme}: {a:+.1f} {c:+.1f} {e_:+.1f} ppm/min; fall {f:.0f} ppm')

# ---- 4. opening episodes: 10-min change, decay rate, humidity and temperature agreement
rows = []
for s in FIELD:
    d = load(s); d['ah'] = AH(d.temperature_c, d.humidity_pct); e = events(s)
    op = e[e.event == 'opened'].t.tolist(); cl = e[e.event == 'closed'].t.tolist()
    for o in op:
        c = ([c for c in cl if c > o] or [d.t.iloc[-1]])[0]
        if (c - o).total_seconds() < 600: continue
        pre = d[(d.t >= o - pd.Timedelta(seconds=60)) & (d.t < o)]
        post = d[(d.t >= o + pd.Timedelta(minutes=9)) & (d.t < o + pd.Timedelta(minutes=10))]
        fit = d[(d.t >= o + pd.Timedelta(minutes=2)) & (d.t <= min(c, o + pd.Timedelta(minutes=20)))]
        lam = {bg: -np.polyfit((fit.t - o).dt.total_seconds() / 3600, np.log(fit.co2_ppm - bg), 1)[0] for bg in (C_BG - 50, C_BG, C_BG + 50)}
        rows.append(dict(session=s, opened=o, minutes_open=(c - o).total_seconds() / 60,
                         d_co2=post.co2_ppm.mean() - pre.co2_ppm.mean(), d_ah=post.ah.mean() - pre.ah.mean(),
                         d_T=post.temperature_c.mean() - pre.temperature_c.mean(), lam=lam[C_BG], lam_lo=lam[C_BG - 50], lam_hi=lam[C_BG + 50]))
R = pd.DataFrame(rows); R.to_csv(f'{OUT}/episodes.csv', index=False)
say(f'Openings >=10 min: {len(R)}; CO2 fell in {(R.d_co2 < 0).sum()}; same sign CO2/AH in {(np.sign(R.d_co2) == np.sign(R.d_ah)).sum()}; '
    f'r(dCO2,dAH) {R.d_co2.corr(R.d_ah):.2f}; T fell >0.3 C in {(R.d_T < -0.3).sum()}')
say(f'lambda_eff median {R.lam.median():.2f} 1/h (IQR {R.lam.quantile(.25):.2f}-{R.lam.quantile(.75):.2f}); '
    f'bg +-50 ppm -> {R.lam_lo.median():.2f}-{R.lam_hi.median():.2f}')

# ---- 5. 5-min correlation of CO2 with T, RH, AH (start-up transient removed)
E = []
for s in SESS:
    d = load(s).drop_duplicates().set_index('t'); d['ah'] = AH(d.temperature_c, d.humidity_pct)
    d = d[d.index >= d.index[0] + pd.Timedelta(minutes=5)]
    E.append(d[['co2_ppm', 'temperature_c', 'humidity_pct', 'ah']].resample('5min').mean().dropna().diff().dropna())
E = pd.concat(E); cr = E.corr().loc['co2_ppm']
say(f'5-min diffs n={len(E)}: r(CO2,AH) {cr.ah:.2f}, r(CO2,RH) {cr.humidity_pct:.2f}, r(CO2,T) {cr.temperature_c:.2f}')

# ---- 6. behaviour statistics from the logged decisions
resp, tgt, hi_n, hi_open, slopes = [], [], 0, 0, []
for s in FIELD:
    a = pd.read_csv(f'{D}/analysis_{s}.csv'); a['t'] = pd.to_datetime(a.timestamp, utc=True, format='ISO8601'); al = a[a.alert == 1]
    op = events(s); op = op[op.event == 'opened'].t
    for _, r in al.iterrows():
        nx = op[op > r.t]; pv = op[op < r.t]
        if r.state == 'OPEN_WINDOW' and len(nx): resp.append((nx.iloc[0] - r.t).total_seconds())
        if r.state == 'TARGET_REACHED' and len(pv): tgt.append((r.t - pv.iloc[-1]).total_seconds() / 60)
    slopes.append(a[a.state.isin(['MONITORING', 'HIGH_PENDING', 'OPEN_WINDOW'])].slope_5min_ppm_min.dropna())
    d = load(s); hh = d[d.co2_ppm >= 1000]; hi_n += len(hh); hi_open += (hh.window_open == 1).sum()
resp = np.array(resp)
say(f'Prompt->opening: n={len(resp)}, median {np.median(resp):.0f} s, <=2 min {(resp<=120).sum()}, <=10 min {(resp<=600).sum()}')
say(f'Opening->target: n={len(tgt)}, median {np.median(tgt):.1f} min; closed-window trend median {pd.concat(slopes).median():.1f} ppm/min')
say(f'Readings >=1000 ppm with window open: {hi_open}/{hi_n} = {hi_open/hi_n:.0%}')

# ---- 7. emulation: replay the decision engine over the recorded sessions
def emulate(rules):
    cnt = {}
    for s in FIELD:
        d = load(s); m = VentilationMonitor(rules); t0 = d.t.iloc[0]
        for t, c, w in zip((d.t - t0).dt.total_seconds(), d.co2_ppm, d.window_open):
            r = m.update(t, float(c), int(w))
            if r.alert: cnt[r.state] = cnt.get(r.state, 0) + 1
    return cnt
base = Rules()
say('Emulation default', emulate(base))
say('Emulation no hysteresis (target=1000)', emulate(dataclasses.replace(base, target_ppm=1000)))
say('Emulation high_ppm=1200', emulate(dataclasses.replace(base, high_ppm=1200)))
say('Emulation high_hold_s=0', emulate(dataclasses.replace(base, high_hold_s=0)))

open(f'{OUT}/summary.txt', 'w', encoding='utf-8').write('\n'.join(log) + '\n')
print('Wrote', OUT)
