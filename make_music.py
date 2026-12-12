#!/usr/bin/env python3
"""Generate a royalty-free (self-synthesised) music bed: warm cafe / lofi.

No samples, no third-party audio: everything is synthesised here, so it is
safe to use commercially and needs no attribution.

Usage: python3 make_music.py out.wav [duration_seconds]
"""
import sys
import numpy as np

SR = 44100


def note(freq, dur, amp=1.0, kind="pluck", detune=0.0):
    n = int(dur * SR)
    t = np.arange(n) / SR
    f = freq * (1 + detune)
    if kind == "pad":
        env = np.minimum(1, t / 0.45) * np.minimum(1, (dur - t) / 0.9)
        env = np.clip(env, 0, 1) ** 1.4
        w = (np.sin(2 * np.pi * f * t) + 0.35 * np.sin(4 * np.pi * f * t + 0.4)
             + 0.16 * np.sin(6 * np.pi * f * t + 1.1) + 0.07 * np.sin(8 * np.pi * f * t))
    elif kind == "pluck":
        env = np.exp(-t * 4.2) * np.minimum(1, t / 0.004)
        w = (np.sin(2 * np.pi * f * t) + 0.30 * np.exp(-t * 9) * np.sin(4 * np.pi * f * t)
             + 0.12 * np.exp(-t * 14) * np.sin(6 * np.pi * f * t))
    elif kind == "bass":
        env = np.minimum(1, t / 0.02) * np.exp(-t * 1.1)
        w = np.sin(2 * np.pi * f * t) + 0.18 * np.sin(4 * np.pi * f * t)
    elif kind == "kick":
        env = np.exp(-t * 26)
        f2 = f * (1 + 1.6 * np.exp(-t * 30))
        w = np.sin(2 * np.pi * np.cumsum(f2) / SR)
    else:
        raise ValueError(kind)
    return (w * env * amp).astype(np.float32)


def place(buf, sig, at):
    i = int(at * SR)
    if i >= len(buf):
        return
    end = min(i + len(sig), len(buf))
    buf[i:end] += sig[: end - i]


def lowpass(x, cutoff):
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc = a * acc + (1 - a) * x[i]
        y[i] = acc
    return y


def reverb(x, mix=0.32):
    """Schroeder-ish reverb: parallel combs + series allpass."""
    out = np.zeros(len(x) + SR, dtype=np.float32)
    for d, g in ((0.0297, 0.79), (0.0371, 0.77), (0.0411, 0.75), (0.0437, 0.73)):
        n = int(d * SR)
        comb = np.zeros(len(x), dtype=np.float32)
        buf = np.zeros(n, dtype=np.float32)
        for i in range(len(x)):
            v = buf[i % n]
            comb[i] = v
            buf[i % n] = x[i] + v * g
        out[: len(x)] += comb / 4
    for d, g in ((0.005, 0.7), (0.0017, 0.7)):
        n = int(d * SR)
        ap = out.copy()
        for i in range(len(out)):
            v = out[i]
            w = out[i - n] if i >= n else 0.0
            ap[i] = -g * v + w + g * ap[i - n] if i >= n else -g * v + w
        out = ap
    return x * (1 - mix) + out[: len(x)] * mix


def make_music(out_path="/downloads/music.wav", dur=26.0):
    main(out_path, dur)


def main(out_path=None, dur=None):
    out_path = out_path or (sys.argv[1] if len(sys.argv) > 1 else "/downloads/music.wav")
    dur = float(dur if dur is not None else (sys.argv[2] if len(sys.argv) > 2 else 26.0))
    n = int(dur * SR)
    pad = np.zeros(n + SR, dtype=np.float32)
    bass = np.zeros(n + SR, dtype=np.float32)
    pluck = np.zeros(n + SR, dtype=np.float32)
    drums = np.zeros(n + SR, dtype=np.float32)

    bpm = 84.0
    beat = 60.0 / bpm
    bar = 4 * beat

    # Am7 - Fmaj7 - Cmaj7 - G6  (A minor, warm and calm)
    prog = [
        (220.00, [220.00, 261.63, 329.63, 392.00]),
        (174.61, [174.61, 220.00, 261.63, 329.63]),
        (130.81, [130.81, 164.81, 196.00, 246.94]),
        (196.00, [196.00, 246.94, 293.66, 329.63]),
    ]
    # A minor pentatonic for the melody
    mel = [440.00, 523.25, 587.33, 659.25, 783.99]

    t = 0.0
    b = 0
    while t < dur + 1.0:
        root, chord = prog[b % 4]
        for f in chord:
            place(pad, note(f, bar * 1.15, amp=0.085, kind="pad", detune=0.0015), t)
            place(pad, note(f, bar * 1.15, amp=0.085, kind="pad", detune=-0.0015), t)
        place(bass, note(root / 2, bar * 0.9, amp=0.20, kind="bass"), t)
        # sparse melody
        for k, (bt, idx) in enumerate([(0.0, 2), (1.5, 4), (2.5, 1)]):
            if (b + k) % 3 != 2:
                place(pluck, note(mel[idx % len(mel)], 1.4, amp=0.10, kind="pluck"),
                      t + bt * beat)
        # gentle percussion
        for bt in (0.0, 2.0):
            place(drums, note(58, 0.5, amp=0.16, kind="kick"), t + bt * beat)
        t += bar
        b += 1

    # soft shaker on 8ths
    rng = np.random.default_rng(3)
    for i in range(int((dur) / (beat / 2))):
        if i % 2 == 1:
            nz = rng.normal(0, 1, int(0.05 * SR)).astype(np.float32)
            nz = lowpass(nz, 6000) - lowpass(nz, 2500)
            env = np.exp(-np.arange(len(nz)) / (0.012 * SR))
            place(drums, (nz * env * 0.05).astype(np.float32), i * beat / 2)

    pad = reverb(pad, 0.42)
    pluck = reverb(pluck, 0.34)

    mix = pad[:n] + bass[:n] + pluck[:n] + drums[:n]
    mix = np.tanh(mix * 1.4) * 0.9

    # fades
    fi = int(0.8 * SR)
    fo = int(2.6 * SR)
    mix[:fi] *= np.linspace(0, 1, fi) ** 1.5
    mix[-fo:] *= np.linspace(1, 0, fo) ** 1.2

    peak = np.max(np.abs(mix)) or 1.0
    mix = mix / peak * 0.86
    stereo = np.stack([mix, np.roll(mix, 220) * 0.97], axis=1)

    import wave
    pcm = (np.clip(stereo, -1, 1) * 32767).astype("<i2")
    with wave.open(out_path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    print("wrote", out_path, round(len(mix) / SR, 2), "s")


if __name__ == "__main__":
    main()
