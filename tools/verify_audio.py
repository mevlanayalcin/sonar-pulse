#!/usr/bin/env python3
"""Independent check of the Sonar Pulse stems + beatmap (numpy + ffmpeg only).
usage: verify_audio.py <site_dir> [<old_audio_dir>]"""
import json, subprocess, sys
import numpy as np
SR = 22050
site = sys.argv[1]; old = sys.argv[2] if len(sys.argv) > 2 else None
STEMS = ['drums', 'bass', 'other', 'vocals']
ok = True
def check(name, cond, detail=''):
    global ok; ok = ok and bool(cond); print(('PASS' if cond else 'FAIL'), name, detail)
def probe(p):
    o = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries', 'stream=channels,sample_rate,bit_rate,duration', '-of', 'json', p], capture_output=True, text=True, check=True).stdout
    return json.loads(o)['streams'][0]
def decode(p, ch=1):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', p, '-f', 'f32le', '-ac', str(ch), '-ar', str(SR), '-'], check=True, capture_output=True).stdout
    return np.frombuffer(raw, dtype=np.float32).astype(np.float64)
BANDS = {'drums': (30, 11000), 'bass': (30, 1200), 'other': (120, 9000), 'vocals': (150, 8000)}
def onset_env(x, hop=64, n=512, band=(0, 1e9)):
    idx = np.arange(0, len(x) - n, hop)
    win = np.hanning(n)
    fq = np.fft.rfftfreq(n, 1 / SR); sel = (fq >= band[0]) & (fq <= band[1])
    env = np.empty(len(idx)); prev = None
    for s in range(0, len(idx), 8192):
        fr = np.abs(np.fft.rfft(np.stack([x[i:i + n] for i in idx[s:s + 8192]]) * win, axis=1))[:, sel]
        lm = np.log1p(100 * fr)
        ref = np.vstack([prev if prev is not None else lm[:1], lm[:-1]])
        env[s:s + len(lm)] = np.maximum(lm - ref, 0).sum(axis=1); prev = lm[-1:]
    return env, hop / SR, n / 2 / SR
def tempo(env, dt):
    e = env - env.mean()
    f = np.fft.rfft(e, 2 * len(e)); ac = np.fft.irfft(f * np.conj(f))[:len(e)]
    best = None; sc = {}
    for bpm in np.arange(100, 160.01, 0.1):
        # sum autocorrelation at 1..8 beat lags (linear interpolation)
        s = 0
        for k in range(1, 9):
            lag = k * 60 / bpm / dt; i = int(lag); fr = lag - i
            s += ac[i] * (1 - fr) + ac[i + 1] * fr
        sc[round(bpm, 1)] = s
        if best is None or s > best[1]: best = (round(bpm, 1), s)
    return best[0], sc
bm = json.load(open(f'{site}/beatmap.json'))
notes = bm['notes']
print('beatmap', {k: v for k, v in bm.items() if k not in ('notes', 'energy15Hz')})
check('bpm label 126', bm['bpm'] == 126)
check('energy15Hz removed', 'energy15Hz' not in bm and all('energy15Hz' not in n for n in notes))
T16 = 60 / 126 / 4
k = (np.array([n['t'] for n in notes]) - bm['offset']) / T16
check('every note on the 126 BPM sixteenth grid', np.max(np.abs(k - np.round(k))) * T16 < 0.0002, f'max off-grid {1000 * np.max(np.abs(k - np.round(k))) * T16:.3f} ms over {len(notes)} notes')
t = np.array([n['t'] for n in notes])
q = np.abs(t / 0.25 - np.round(t / 0.25)) * 0.25
check('no 0.25 s (120 BPM) quantisation', np.sum(q < 0.0005) < 0.03 * len(notes), f'{int(np.sum(q < 0.0005))} of {len(notes)} notes on a 0.25 s multiple (chance level ~{len(notes) * 0.001 / 0.25 * 1:.0f})')
pcm_new = 0; pcm_old = 0; lasts = []
for li, s in enumerate(STEMS):
    p = probe(f'{site}/audio/{s}.mp3')
    x = decode(f'{site}/audio/{s}.mp3')
    dur = float(p['duration'])
    pcm_new += dur * 48000 * int(p['channels']) * 4
    check(f'{s}: mono 96k', int(p['channels']) == 1 and abs(int(p['bit_rate']) - 96000) < 2000, f"ch={p['channels']} br={p['bit_rate']} dur={dur:.2f}s")
    check(f'{s}: beatmap duration matches stem', abs(bm['duration'] - dur) < 0.1, f"{bm['duration']} vs {dur:.3f}")
    # trailing silence: last moment above -60 dBFS
    a = np.abs(x); last = np.nonzero(a > 1e-3)[0][-1] / SR
    lasts.append(last); print(f'     {s}: last audible sample (-60 dBFS) at {last:.2f}s, file ends {dur:.2f}s')
    env, dt, lat = onset_env(x, n=1024 if s == 'bass' else 512, band=BANDS[s])
    bpm, sc = tempo(env, dt)
    if s in ('drums', 'bass'):
        check(f'{s}: tempo', abs(bpm - 126.0) <= 0.2, f'autocorrelation peak {bpm} BPM; score(120)/score(126) = {sc[120.0] / sc[126.0]:.3f}')
    # note -> nearest onset peak in this stem; control = the same notes moved half a sixteenth off the grid
    w = int(0.4 / dt); pad = np.pad(env, (w, w), mode='edge')
    med = np.array([np.median(pad[i:i + 2 * w + 1]) for i in range(0, len(env), 16)]).repeat(16)[:len(env)]
    thr = 1.6 * med + 0.25 * env.std()
    nms = int(0.05 / dt)
    cand = np.nonzero(env > thr)[0]
    pk = np.array([i for i in cand if env[i] == env[max(0, i - nms):i + nms + 1].max()])
    pt = pk * dt + lat
    lt = np.array([n['t'] for n in notes if n['lane'] == li])
    def nearest(tt):
        j = np.clip(np.searchsorted(pt, tt), 1, len(pt) - 1)
        return np.where(np.abs(pt[j] - tt) < np.abs(pt[j - 1] - tt), pt[j] - tt, pt[j - 1] - tt)
    d = nearest(lt); within = np.abs(d) <= 0.03; w45 = np.mean(np.abs(d) <= 0.045)
    ctrl = np.mean(np.abs(nearest(lt + T16 / 2)) <= 0.03)
    print(f'     {s}: {len(lt)} notes; within 30 ms of a detected onset {100 * within.mean():.1f}%, within 45 ms {100 * w45:.1f}% (control, same notes shifted half a 16th: {100 * ctrl:.1f}%); median offset {1000 * np.median(d[within]):+.1f} ms, mean |offset| {1000 * np.mean(np.abs(d[within])):.1f} ms')
    need = 0.97 if s == 'drums' else 0.85          # percussive transients are sharp; bass/synth/vocal attacks are softer
    check(f'{s}: notes sit on real onsets', within.mean() >= need and w45 >= 0.90 and within.mean() > ctrl + 0.5)
    # drift across the song: slope of offset vs time
    if within.sum() > 30:
        sl = np.polyfit(lt[within], d[within], 1)[0]
        check(f'{s}: no drift', abs(sl * dur) < 0.012, f'{1000 * sl * dur:+.1f} ms end-to-end (a 120-vs-126 grid would drift ~{1000 * (0.5 - 60 / 126):.0f} ms per beat)')
    if old:
        po = probe(f'{old}/{s}.mp3'); pcm_old += float(po['duration']) * 48000 * int(po['channels']) * 4
        y = decode(f'{old}/{s}.mp3', 2).reshape(-1, 2).mean(axis=1)      # true (L+R)/2 downmix of the old stereo stem
        n = min(len(x), len(y)); seg = slice(SR * 20, SR * 60)
        a_, b_ = x[seg], y[seg]
        f = np.fft.rfft(a_, 2 * len(a_)) * np.conj(np.fft.rfft(b_, 2 * len(a_))); cc = np.fft.irfft(f)
        lag = int(np.argmax(cc)); lag = lag - len(cc) if lag > len(cc) // 2 else lag
        r = np.corrcoef(a_, b_)[0, 1]
        rms_n = np.sqrt(np.mean(x[:n] ** 2)); rms_o = np.sqrt(np.mean(y[:n] ** 2))
        tail_old = y[len(x):]
        check(f'{s}: same audio as the original, sample-aligned', abs(lag) <= 2 and r > 0.97, f'lag {lag} samples @22.05k ({1000 * lag / SR:.2f} ms), corr {r:.4f}, level {20 * np.log10(rms_n / rms_o):+.2f} dB vs old; removed tail {len(tail_old) / SR:.2f}s peaks at {20 * np.log10(max(np.abs(tail_old).max(), 1e-9)):.1f} dBFS')
check('trailing silence trimmed (mix ends within 1 s of the file end)', dur - max(lasts) < 1.0, f'mix audible until {max(lasts):.2f}s of {dur:.2f}s')
if old:
    check('decoded PCM at 48 kHz drops by >= 50%', pcm_new <= 0.5 * pcm_old, f'{pcm_old / 1e6:.0f} MB -> {pcm_new / 1e6:.0f} MB ({100 * (1 - pcm_new / pcm_old):.1f}% less)')
print('\nSONAR AUDIO/BEATMAP:', 'ALL PASS' if ok else 'FAILURES'); sys.exit(0 if ok else 1)
