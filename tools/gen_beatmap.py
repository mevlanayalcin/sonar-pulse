#!/usr/bin/env python3
"""Regenerate SONAR PULSE beatmap.json straight from the four shipped audio stems.

  python3 gen_beatmap.py <audio_dir> <out_beatmap.json> [--report]

Pipeline (numpy only, ffmpeg for decoding):
  1. decode drums/bass/other/vocals.mp3 to mono float PCM
  2. log-magnitude spectral-flux onset detection per stem
  3. fit tempo + beat phase to the drum transients (expects 126.0 BPM)
  4. keep onsets that sit within SNAP_TOL of the 126 BPM sixteenth grid and
     store them ON that grid (no 120 BPM / 0.25 s quantisation anywhere)
  5. thin each lane to a playable density, cap chords at two lanes
"""
import json, subprocess, sys
import numpy as np

SR = 44100
BPM = 126.0
BEAT = 60.0 / BPM
T16 = BEAT / 4.0
SNAP_TOL = 0.034          # an onset further than this from the grid is not charted
STEMS = ['drums', 'bass', 'other', 'vocals']
# per stem: fft size, analysis band (Hz), peak threshold (x local median), min same-lane gap (sixteenths)
CFG = {
    'drums':  dict(n_fft=1024, band=(30, 12000), thr=1.9, gap=3),
    'bass':   dict(n_fft=2048, band=(30, 1200),  thr=1.6, gap=4),
    'other':  dict(n_fft=2048, band=(120, 9000), thr=1.3, gap=6),
    'vocals': dict(n_fft=2048, band=(150, 8000), thr=1.3, gap=8),
}
HOP = 256
FIRST_NOTE = 3.2          # give the player a breath after the countdown voice line
TAIL_GUARD = 1.2          # no notes inside the final fade


def decode(path):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', str(SR), '-'],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).astype(np.float64)


def spectral_flux(x, n_fft, band):
    win = np.hanning(n_fft)
    pad = np.concatenate([np.zeros(n_fft // 2), x, np.zeros(n_fft)])
    n = 1 + (len(pad) - n_fft) // HOP
    idx = np.arange(n_fft)[None, :] + HOP * np.arange(n)[:, None]
    flux = np.zeros(n)
    freqs = np.fft.rfftfreq(n_fft, 1 / SR)
    sel = (freqs >= band[0]) & (freqs <= band[1])
    prev = None
    for s in range(0, n, 4096):                       # chunked to keep memory flat
        mag = np.abs(np.fft.rfft(pad[idx[s:s + 4096]] * win, axis=1))[:, sel]
        lm = np.log1p(200.0 * mag)
        ref = np.vstack([prev if prev is not None else lm[:1], lm[:-1]])
        flux[s:s + len(lm)] = np.maximum(lm - ref, 0).sum(axis=1)
        prev = lm[-1:]
    times = np.arange(n) * HOP / SR                   # frame i is centred on sample i*HOP
    return flux / sel.sum(), times


def pick_peaks(flux, times, thr):
    n = len(flux)
    w_med = int(0.45 * SR / HOP)
    # local median via a strided window (edge padded)
    padded = np.pad(flux, (w_med, w_med), mode='edge')
    med = np.empty(n)
    step = 8
    for i in range(0, n, step):
        med[i:i + step] = np.median(padded[i:i + 2 * w_med + 1])
    glob = np.median(flux[flux > 0]) if np.any(flux > 0) else 0
    level = thr * med + 0.6 * glob
    w = 5                                             # +-29 ms local maximum
    peaks = []
    for i in range(w, n - w):
        v = flux[i]
        if v > level[i] and v == flux[i - w:i + w + 1].max():
            # parabolic interpolation for sub-frame timing
            a, b, c = flux[i - 1], v, flux[i + 1]
            den = a - 2 * b + c
            off = 0.5 * (a - c) / den if den != 0 else 0.0
            peaks.append((times[i] + off * HOP / SR, v / max(level[i], 1e-9)))
    return np.array(peaks) if peaks else np.zeros((0, 2))


def attack_time(x, t, lo=0.045, hi=0.03):
    """Time-domain attack: where the rectified envelope first crosses 35% of the rise."""
    a, b = int((t - lo) * SR), int((t + hi) * SR)
    if a < 0 or b >= len(x):
        return t
    seg = np.abs(x[a:b])
    k = int(0.0015 * SR)
    env = np.maximum.reduceat(seg, np.arange(0, len(seg), k))
    pre = np.median(env[:max(2, int(0.012 * SR / k))])
    pk = env.max()
    if pk <= pre * 1.5:
        return t
    cross = np.argmax(env >= pre + 0.35 * (pk - pre))
    return (a + cross * k) / SR


def fit_tempo(ts, ws):
    """Scan BPM near 126 and return (bpm, phase16, resultant length)."""
    best = (0, 0, -1)
    for bpm in np.arange(124.0, 128.0005, 0.002):
        t16 = 15.0 / bpm
        z = np.sum(ws * np.exp(2j * np.pi * ts / t16)) / ws.sum()
        if abs(z) > best[2]:
            best = (bpm, (np.angle(z) / (2 * np.pi) * t16) % t16, abs(z))
    return best


def main():
    audio_dir, out_path = sys.argv[1], sys.argv[2]
    report = '--report' in sys.argv
    pcm = {s: decode(f'{audio_dir}/{s}.mp3') for s in STEMS}
    duration = round(min(len(v) for v in pcm.values()) / SR, 2)

    onsets = {}
    for s in STEMS:
        c = CFG[s]
        flux, times = spectral_flux(pcm[s], c['n_fft'], c['band'])
        onsets[s] = pick_peaks(flux, times, c['thr'])

    # --- tempo + phase from drum attacks -------------------------------------------------
    d = onsets['drums']
    strong = d[d[:, 1] >= np.quantile(d[:, 1], 0.5)]
    att = np.array([attack_time(pcm['drums'], t) for t in strong[:, 0]])
    flux_bias = float(np.median(strong[:, 0] - att))          # flux-peak lag behind the true attack
    bpm_fit, _, r_fit = fit_tempo(att, strong[:, 1])
    z = np.sum(strong[:, 1] * np.exp(2j * np.pi * att / T16)) / strong[:, 1].sum()
    phase16 = (np.angle(z) / (2 * np.pi) * T16) % T16
    r126 = abs(z)
    # which sixteenth of the beat carries the kick?
    k_all = np.round((att - phase16) / T16).astype(int)
    energy = [strong[(k_all % 4) == j, 1].sum() for j in range(4)]
    beat_phase = (phase16 + int(np.argmax(energy)) * T16) % BEAT
    # drift check: residual vs time slope => tempo error
    res = att - (phase16 + k_all * T16)
    slope = np.polyfit(att, res, 1)[0]

    # --- snap to the 126 BPM sixteenth grid ----------------------------------------------
    notes, stats = [], {}
    for lane, s in enumerate(STEMS):
        c = CFG[s]
        o = onsets[s]
        t = o[:, 0] - flux_bias
        k = np.round((t - beat_phase) / T16).astype(int)
        dev = t - (beat_phase + k * T16)
        ref = np.median(o[:, 1])
        cand = {}
        for ki, di, st in zip(k, dev, o[:, 1]):
            tg = beat_phase + ki * T16
            if abs(di) > SNAP_TOL or tg < FIRST_NOTE or tg > duration - TAIL_GUARD:
                continue
            p = st / ref
            if ki not in cand or p > cand[ki][0]:
                cand[ki] = (p, di)
        # greedy strongest-first thinning with a same-lane minimum gap
        chosen = {}
        for ki, (p, di) in sorted(cand.items(), key=lambda kv: -kv[1][0]):
            if all(abs(ki - kj) >= c['gap'] for kj in chosen):
                chosen[ki] = (p, di)
        stats[s] = dict(raw=len(o), on_grid=len(cand), kept=len(chosen),
                        dev_ms=[round(1000 * float(np.mean([abs(v[1]) for v in chosen.values()])), 1),
                                round(1000 * float(np.max([abs(v[1]) for v in chosen.values()])), 1)])
        med = float(np.median([v[0] for v in chosen.values()]))
        for ki, (p, di) in chosen.items():
            notes.append(dict(k=int(ki), lane=lane, stem=s, p=float(p / med)))

    # --- cap chords at two lanes (keep the two strongest) --------------------------------
    by_k = {}
    for n in notes:
        by_k.setdefault(n['k'], []).append(n)
    final = []
    for ki, grp in by_k.items():
        grp.sort(key=lambda n: -n['p'])
        final.extend(grp[:2])
    final.sort(key=lambda n: (n['k'], n['lane']))
    out_notes = [dict(t=round(beat_phase + n['k'] * T16, 4), lane=n['lane'], stem=n['stem'],
                      power=round(float(np.clip(0.25 + n['p'], 0.5, 2.0)), 2)) for n in final]

    beatmap = dict(title='NULL ISLAND', bpm=126, key='F minor', duration=duration,
                   offset=round(float(beat_phase), 4), grid='16th', totalNotes=len(out_notes), notes=out_notes)
    with open(out_path, 'w') as f:
        json.dump(beatmap, f, separators=(',', ':'))
    if report:
        print(f'duration {duration}s  flux bias {1000 * flux_bias:.1f} ms')
        print(f'tempo fit {bpm_fit:.3f} BPM (resultant {r_fit:.3f}); at 126.000 resultant {r126:.3f}; drift {1000 * slope * duration:.1f} ms over the song')
        print(f'beat phase {beat_phase:.4f}s  sixteenth phase {phase16:.4f}s  kick energy by 16th {np.round(energy, 1).tolist()}')
        for s in STEMS:
            print(f'  {s:7s} {stats[s]}')
        print('notes', len(out_notes), 'per lane', [sum(1 for n in out_notes if n['lane'] == l) for l in range(4)])


if __name__ == '__main__':
    main()
