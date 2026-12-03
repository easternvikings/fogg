#!/usr/bin/env python3
"""Local CPU audio ML engine for fogg (runs inside ~/.local/share/fogg/audio-venv).

Provides three lightweight ONNX-backed real-time audio modules using only
`onnxruntime` + `numpy` (no PyTorch dependency):
  1. Silero VAD v5/v4 ONNX: 32ms speech-vs-music probability gating.
  2. openWakeWord streaming KWS: 80ms Google Speech Embedding backbone +
     custom locally-trained "fogg" MLP classifier (or drop-in .onnx model).
  3. WeSpeaker ResNet34-LM ONNX: 256-dim speaker embedding verification for
     target-speaker / voiceprint filtering over background vocals & TV.
"""

from __future__ import annotations

import base64
import collections
import glob
import io
import json
import math
import os
import sys
import urllib.request
import wave

import numpy as np

try:
    import onnxruntime as ort
except ImportError:
    ort = None


RATE = 16000
DATA_DIR = os.path.expanduser(os.environ.get("FOGG_AUDIO_DATA_DIR") or "~/.local/share/fogg/models")
AUDIO_MODELS_DIR = os.path.join(DATA_DIR, "audio")
WAKE_MODELS_DIR = os.path.join(DATA_DIR, "wake")
VOICEPRINT_PATH = os.path.join(DATA_DIR, "voiceprint.npz")

SILERO_VAD_PATH = os.path.join(AUDIO_MODELS_DIR, "silero_vad.onnx")
MELSPEC_PATH = os.path.join(AUDIO_MODELS_DIR, "melspectrogram.onnx")
EMBEDDING_PATH = os.path.join(AUDIO_MODELS_DIR, "embedding_model.onnx")
SPEAKER_MODEL_PATH = os.path.join(AUDIO_MODELS_DIR, "voxceleb_resnet34_LM.onnx")
CUSTOM_KWS_PATH = os.path.join(WAKE_MODELS_DIR, "fogg_kws.npz")


def _ort_session(path: str):
    if ort is None or not os.path.isfile(path):
        return None
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])


def _pcm16_to_float(pcm: bytes) -> np.ndarray:
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32) / 32768.0


def _pcm16_to_int16(pcm: bytes) -> np.ndarray:
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return np.zeros(0, dtype=np.int16)
    return np.frombuffer(pcm[:usable], dtype=np.int16)


# ------------------------------------------------------------ 1. Silero VAD --


class SileroVAD:
    """Streaming Silero VAD (supports both v5 single-state and v4 h/c ONNX exports)."""

    def __init__(self, model_path: str = SILERO_VAD_PATH):
        self.sess = _ort_session(model_path)
        self.ready = self.sess is not None
        self._buf = np.zeros(0, dtype=np.float32)
        self._last_prob = 0.0
        self._v5 = True
        self._state = None
        self._h = None
        self._c = None
        self._context = np.zeros(64, dtype=np.float32)
        if self.sess is not None:
            names = {inp.name for inp in self.sess.get_inputs()}
            self._v5 = "state" in names
            self.reset()

    def reset(self):
        self._buf = np.zeros(0, dtype=np.float32)
        self._last_prob = 0.0
        self._context = np.zeros(64, dtype=np.float32)
        if self._v5:
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
        else:
            self._h = np.zeros((2, 1, 64), dtype=np.float32)
            self._c = np.zeros((2, 1, 64), dtype=np.float32)

    def feed(self, pcm: bytes) -> float | None:
        if not self.ready:
            return None
        samples = _pcm16_to_float(pcm)
        if samples.size == 0:
            return self._last_prob
        self._buf = np.concatenate((self._buf, samples))
        probs = []
        while self._buf.size >= 512:
            chunk = self._buf[:512]
            self._buf = self._buf[512:]
            if self._v5:
                x = np.concatenate((self._context, chunk))[None, :].astype(np.float32)
                self._context = chunk[-64:].copy()
                out, self._state = self.sess.run(
                    None,
                    {
                        "input": x,
                        "state": self._state,
                        "sr": np.array(RATE, dtype=np.int64),
                    },
                )
            else:
                out, self._h, self._c = self.sess.run(
                    None,
                    {
                        "input": chunk[None, :].astype(np.float32),
                        "sr": np.array(RATE, dtype=np.int64),
                        "h": self._h,
                        "c": self._c,
                    },
                )
            probs.append(float(np.asarray(out).reshape(-1)[0]))
        if probs:
            self._last_prob = max(probs)
        return self._last_prob


# ---------------------------------------------- 2. openWakeWord Streaming KWS --


class OpenWakeWordBackbone:
    """Streaming 80ms openWakeWord feature extractor (melspectrogram + Google speech embeddings)."""

    def __init__(self, melspec_path: str = MELSPEC_PATH, emb_path: str = EMBEDDING_PATH):
        self.mel_sess = _ort_session(melspec_path)
        self.emb_sess = _ort_session(emb_path)
        self.ready = (self.mel_sess is not None) and (self.emb_sess is not None)
        self.mel_in = self.mel_sess.get_inputs()[0].name if self.mel_sess else ""
        self.emb_in = self.emb_sess.get_inputs()[0].name if self.emb_sess else ""
        self.reset()

    def reset(self):
        self._pcm_buf = np.zeros(480, dtype=np.float32)
        self._mel_buf = collections.deque(maxlen=256)
        self._mel_since_emb = 0
        self._emb_buf = collections.deque(maxlen=16)

    def feed_pcm(self, pcm_f32_int16_scale: np.ndarray) -> list[np.ndarray]:
        """Feed int16-scale float32 audio ([-32768..32767]); returns any new (16, 96) windows."""
        if not self.ready or pcm_f32_int16_scale.size == 0:
            return []
        self._pcm_buf = np.concatenate((self._pcm_buf, pcm_f32_int16_scale.astype(np.float32)))
        windows = []
        # openWakeWord feeds 1280 new samples + 480 context samples (1760 total -> 8 mel frames).
        while self._pcm_buf.size >= 1760:
            chunk = self._pcm_buf[:1760]
            self._pcm_buf = self._pcm_buf[1280:]
            mel = self.mel_sess.run(None, {self.mel_in: chunk[None, :]})[0]
            mel = np.squeeze(mel)
            if mel.ndim == 1:
                mel = mel[None, :]
            # openWakeWord normalization transform
            mel = mel / 10.0 + 2.0
            for row in mel:
                self._mel_buf.append(row.astype(np.float32))
                self._mel_since_emb += 1
            while len(self._mel_buf) >= 76 and self._mel_since_emb >= 8:
                self._mel_since_emb -= 8
                win = np.stack(list(self._mel_buf)[-76:], axis=0)
                emb_in = win[None, :, :, None].astype(np.float32)
                emb = self.emb_sess.run(None, {self.emb_in: emb_in})[0]
                emb_vec = np.asarray(emb, dtype=np.float32).reshape(-1)
                self._emb_buf.append(emb_vec)
                if len(self._emb_buf) == 16:
                    windows.append(np.stack(list(self._emb_buf), axis=0))
        return windows

    def extract_windows_offline(self, pcm_int16: np.ndarray) -> list[np.ndarray]:
        """Extract all (16, 96) embedding windows from a complete 16kHz int16 clip."""
        self.reset()
        # 16 embedding frames need ~2.0s of context; pad short clips cleanly so
        # the wake utterance lands squarely inside the final embedding windows.
        lead_pad = np.zeros(int(RATE * 1.35), dtype=np.float32)
        tail_pad = np.zeros(int(RATE * 0.45), dtype=np.float32)
        arr = np.concatenate((lead_pad, pcm_int16.astype(np.float32), tail_pad))
        return self.feed_pcm(arr)


class StreamingKWS:
    """Evaluates (16, 96) openWakeWord embedding windows with custom NPZ MLP and/or .onnx models."""

    def __init__(self, backbone: OpenWakeWordBackbone, custom_path: str = CUSTOM_KWS_PATH,
                 wake_dir: str = WAKE_MODELS_DIR):
        self.backbone = backbone
        self.mlp = None
        self.onnx_models = []
        self._last_score = 0.0
        self._smooth = collections.deque(maxlen=2)
        self.load_models(custom_path, wake_dir)

    def load_models(self, custom_path: str = CUSTOM_KWS_PATH, wake_dir: str = WAKE_MODELS_DIR):
        self.mlp = None
        self.onnx_models = []
        if os.path.isfile(custom_path):
            try:
                data = np.load(custom_path)
                self.mlp = {
                    "mean": data["mean"].astype(np.float32),
                    "std": data["std"].astype(np.float32),
                    "w1": data["w1"].astype(np.float32),
                    "b1": data["b1"].astype(np.float32),
                    "w2": data["w2"].astype(np.float32),
                    "b2": data["b2"].astype(np.float32),
                }
            except Exception:
                self.mlp = None
        if os.path.isdir(wake_dir):
            for fp in sorted(glob.glob(os.path.join(wake_dir, "*.onnx"))):
                sess = _ort_session(fp)
                if sess is not None:
                    self.onnx_models.append((os.path.basename(fp), sess, sess.get_inputs()[0].name))
        self.ready = self.backbone.ready and (self.mlp is not None or bool(self.onnx_models))

    def reset(self):
        self.backbone.reset()
        self._last_score = 0.0
        self._smooth.clear()

    def _score_window(self, win: np.ndarray) -> float:
        best = 0.0
        if self.mlp is not None:
            x = (win.reshape(-1) - self.mlp["mean"]) / self.mlp["std"]
            h = np.maximum(0.0, x @ self.mlp["w1"] + self.mlp["b1"])
            logit = float((h @ self.mlp["w2"] + self.mlp["b2"]).reshape(-1)[0])
            logit = max(-20.0, min(20.0, logit))
            best = max(best, 1.0 / (1.0 + math.exp(-logit)))
        for _name, sess, in_name in self.onnx_models:
            try:
                out = sess.run(None, {in_name: win[None, :, :].astype(np.float32)})[0]
                best = max(best, float(np.asarray(out).reshape(-1)[0]))
            except Exception:
                continue
        return best

    def feed(self, pcm: bytes) -> float | None:
        if not self.ready:
            return None
        arr = _pcm16_to_int16(pcm).astype(np.float32)
        if arr.size == 0:
            return self._last_score
        windows = self.backbone.feed_pcm(arr)
        if not windows:
            return self._last_score
        peak = 0.0
        for w in windows:
            sc = self._score_window(w)
            self._smooth.append(sc)
            peak = max(peak, sc)
        self._last_score = peak
        return self._last_score


# ----------------------------------------- 3. WeSpeaker Voiceprint Verifier --


def _kaldi_fbank(samples_f32: np.ndarray, sr: int = RATE, num_mel_bins: int = 80) -> np.ndarray:
    """Pure-numpy Kaldi-compatible 80-bin log-mel filterbank for WeSpeaker ONNX models."""
    if samples_f32.size < 400:
        return np.zeros((0, num_mel_bins), dtype=np.float32)
    # Scale to 16-bit PCM range as Kaldi fbank expects, apply pre-emphasis.
    sig = samples_f32.astype(np.float32) * 32768.0
    sig = sig - np.mean(sig)
    frame_len = 400   # 25 ms
    frame_step = 160  # 10 ms
    n_fft = 512
    num_frames = 1 + (sig.size - frame_len) // frame_step
    if num_frames <= 0:
        return np.zeros((0, num_mel_bins), dtype=np.float32)

    idx = (
        np.tile(np.arange(0, frame_len), (num_frames, 1))
        + np.tile(np.arange(0, num_frames * frame_step, frame_step), (frame_len, 1)).T
    )
    frames = sig[idx]
    frames = frames - np.mean(frames, axis=1, keepdims=True)
    # Pre-emphasis per frame
    frames[:, 1:] = frames[:, 1:] - 0.97 * frames[:, :-1]
    frames[:, 0] *= 0.03
    # Povey window (Hamming^0.85 approximation / Hanning^0.85)
    window = np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(frame_len) / (frame_len - 1)), 0.85).astype(np.float32)
    frames *= window[None, :]
    spec = np.fft.rfft(frames, n=n_fft)
    power = (spec.real ** 2 + spec.imag ** 2).astype(np.float32)

    # Mel filterbank (20 Hz .. 7600 Hz)
    def hz_to_mel(hz):
        return 1127.0 * np.log(1.0 + hz / 700.0)

    def mel_to_hz(mel):
        return 700.0 * (np.exp(mel / 1127.0) - 1.0)

    low_mel = hz_to_mel(20.0)
    high_mel = hz_to_mel(min(7600.0, sr / 2.0))
    mel_pts = np.linspace(low_mel, high_mel, num_mel_bins + 2)
    hz_pts = mel_to_hz(mel_pts)
    bins = np.floor((n_fft + 1) * hz_pts / sr).astype(np.int32)

    fb = np.zeros((num_mel_bins, n_fft // 2 + 1), dtype=np.float32)
    for m in range(1, num_mel_bins + 1):
        f_left, f_center, f_right = bins[m - 1], bins[m], bins[m + 1]
        if f_center > f_left:
            for k in range(f_left, f_center):
                fb[m - 1, k] = (k - f_left) / float(f_center - f_left)
        if f_right > f_center:
            for k in range(f_center, f_right):
                fb[m - 1, k] = (f_right - k) / float(f_right - f_center)

    energies = np.maximum(power @ fb.T, 1e-10)
    feats = np.log(energies).astype(np.float32)
    # Cepstral mean normalization (WeSpeaker standard)
    feats -= np.mean(feats, axis=0, keepdims=True)
    return feats


class SpeakerVerifier:
    """WeSpeaker ResNet34-LM ONNX speaker embedding & voiceprint verification."""

    def __init__(self, model_path: str = SPEAKER_MODEL_PATH, vp_path: str = VOICEPRINT_PATH):
        self.sess = _ort_session(model_path)
        self.ready = self.sess is not None
        self.in_name = self.sess.get_inputs()[0].name if self.sess else ""
        self.vp_path = vp_path
        self.centroid = None
        self.samples = None
        self.reload_voiceprint()

    def reload_voiceprint(self):
        self.centroid = None
        self.samples = None
        if os.path.isfile(self.vp_path):
            try:
                data = np.load(self.vp_path)
                self.centroid = data["centroid"].astype(np.float32)
                self.samples = data["samples"].astype(np.float32) if "samples" in data else self.centroid[None, :]
            except Exception:
                self.centroid = None
                self.samples = None

    @property
    def enrolled(self) -> bool:
        return self.ready and self.centroid is not None

    def embed(self, pcm: bytes) -> np.ndarray | None:
        if not self.ready:
            return None
        samples = _pcm16_to_float(pcm)
        if samples.size < int(RATE * 0.35):
            return None
        feats = _kaldi_fbank(samples)
        if feats.shape[0] < 20:
            return None
        out = self.sess.run(None, {self.in_name: feats[None, :, :]})[0]
        vec = np.asarray(out, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if norm <= 1e-8:
            return None
        return vec / norm

    def enroll_pcm(self, pcm_clips: list[bytes]) -> dict:
        if not self.ready:
            raise RuntimeError(f"Speaker model not found at {SPEAKER_MODEL_PATH}")
        vecs = []
        for pcm in pcm_clips:
            v = self.embed(pcm)
            if v is not None:
                vecs.append(v)
        if not vecs:
            raise RuntimeError("No usable speech captured for voiceprint enrollment.")
        existing = list(self.samples) if self.samples is not None else []
        all_vecs = (existing + vecs)[-12:]
        mat = np.stack(all_vecs, axis=0).astype(np.float32)
        centroid = np.mean(mat, axis=0)
        centroid /= max(1e-8, float(np.linalg.norm(centroid)))
        os.makedirs(os.path.dirname(self.vp_path), exist_ok=True)
        np.savez(self.vp_path, centroid=centroid, samples=mat)
        self.centroid = centroid
        self.samples = mat
        return {"ok": True, "samples": int(mat.shape[0]), "path": self.vp_path}

    def verify(self, pcm: bytes, threshold: float = 0.42) -> dict:
        if not self.enrolled:
            return {"enrolled": False, "score": 1.0, "match": True}
        vec = self.embed(pcm)
        if vec is None:
            # Too short to judge speaker reliably -> don't falsely reject short replies like "yes".
            return {"enrolled": True, "score": None, "match": True}
        c_score = float(np.dot(vec, self.centroid))
        max_s = float(np.max(self.samples @ vec)) if self.samples is not None else c_score
        score = max(c_score, 0.5 * c_score + 0.5 * max_s)
        return {"enrolled": True, "score": round(score, 4), "match": bool(score >= threshold)}


# -------------------------------------------- 4. Local "fogg" KWS Trainer --


def _tts_pcm16(url: str, text: str, speaker: str, speed: float = 1.0, timeout: float = 15.0) -> np.ndarray | None:
    """Synthesize 16kHz mono int16 PCM from local Kokoro TTS server."""
    payload = json.dumps({
        "text": text,
        "speaker": speaker,
        "language": "English",
        "speed": speed,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except Exception:
        return None
    if not raw:
        return None
    # Kokoro /stream returns raw 24kHz s16le PCM (or WAV if RIFF header).
    sr_in = 24000
    if raw[:4] == b"RIFF":
        with wave.open(io.BytesIO(raw), "rb") as wf:
            sr_in = wf.getframerate()
            pcm_bytes = wf.readframes(wf.getnframes())
    else:
        pcm_bytes = raw
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable < 400:
        return None
    arr = np.frombuffer(pcm_bytes[:usable], dtype=np.int16).astype(np.float32)
    if sr_in != RATE:
        new_len = max(1, int(round(arr.size * RATE / float(sr_in))))
        x_old = np.linspace(0.0, 1.0, arr.size, endpoint=False)
        x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
        arr = np.interp(x_new, x_old, arr)
    return np.clip(arr, -32768, 32767).astype(np.int16)


def _synth_music_noise(length: int, rng: np.random.Generator) -> np.ndarray:
    """Generate varied synthetic music-like chords, percussion pulses, and colored noise."""
    t = np.arange(length, dtype=np.float32) / float(RATE)
    kind = int(rng.integers(0, 4))
    if kind == 0:
        # Chord progression + bass
        freqs = rng.choice([110.0, 130.8, 164.8, 196.0, 220.0, 261.6, 329.6, 392.0, 440.0, 523.3], size=4)
        sig = sum(rng.uniform(0.3, 1.0) * np.sin(2.0 * np.pi * f * t + rng.uniform(0, 6.28)) for f in freqs)
    elif kind == 1:
        # Percussive beat + white noise bursts
        sig = rng.normal(0.0, 0.3, size=length).astype(np.float32)
        beat_step = int(rng.integers(3200, 8000))
        for start in range(0, length, beat_step):
            decay = np.exp(-np.arange(min(1200, length - start)) / 240.0)
            sig[start:start + decay.size] += 2.2 * decay * np.sin(2.0 * np.pi * 80.0 * np.arange(decay.size) / RATE)
    elif kind == 2:
        # Pink-ish filtered noise
        white = rng.normal(0.0, 1.0, size=length).astype(np.float32)
        sig = np.convolve(white, np.ones(7, dtype=np.float32) / 7.0, mode="same")
    else:
        # Silence / faint hum
        sig = 0.08 * np.sin(2.0 * np.pi * 60.0 * t) + rng.normal(0.0, 0.05, size=length)
    peak = float(np.max(np.abs(sig))) or 1.0
    return (sig / peak * rng.uniform(1500.0, 12000.0)).astype(np.float32)


def _mix_with_music(speech_i16: np.ndarray, rng: np.random.Generator, snr_db: float) -> np.ndarray:
    s = speech_i16.astype(np.float32)
    n = _synth_music_noise(s.size, rng)
    s_rms = float(np.sqrt(np.mean(s ** 2))) + 1e-6
    n_rms = float(np.sqrt(np.mean(n ** 2))) + 1e-6
    target_n_rms = s_rms / (10.0 ** (snr_db / 20.0))
    mixed = s + n * (target_n_rms / n_rms)
    mixed *= rng.uniform(0.4, 1.15)
    return np.clip(mixed, -32768, 32767).astype(np.int16)


def train_custom_wake_model(tts_url: str = "http://127.0.0.1:8177/stream",
                            words: list[str] | None = None,
                            out_path: str = CUSTOM_KWS_PATH) -> dict:
    """Train a fast 2-layer MLP wake-word classifier on top of openWakeWord embeddings."""
    backbone = OpenWakeWordBackbone()
    if not backbone.ready:
        raise RuntimeError("openWakeWord backbone ONNX models are not installed.")

    rng = np.random.default_rng(42)
    primary = (words or ["fogg"])[0]
    pos_phrases = [
        f"{primary}.",
        f"Hey {primary}.",
        f"Okay {primary}.",
        f"{primary},",
        f"Hey {primary},",
    ]
    neg_phrases = [
        "frog.", "dog.", "log.", "foggy.", "for.", "off.", "from.", "folk.", "fox.", "thought.",
        "what time is it?", "play some music.", "turn up the volume.", "pause the song.",
        "good morning everyone.", "hello there.", "thank you very much.", "never mind.",
        "open the browser.", "how is the weather today?", "let us keep going.", "yeah sure.",
    ]
    speakers = ["af_heart", "af_bella", "af_sarah", "am_adam", "am_michael", "bf_emma", "bm_george"]

    pos_clips: list[np.ndarray] = []
    neg_clips: list[np.ndarray] = []

    # Include any user-recorded positive WAV samples if present.
    sample_dir = os.path.join(WAKE_MODELS_DIR, "samples")
    if os.path.isdir(sample_dir):
        for wav_fp in sorted(glob.glob(os.path.join(sample_dir, "*.wav"))):
            try:
                with wave.open(wav_fp, "rb") as wf:
                    raw = wf.readframes(wf.getnframes())
                arr = _pcm16_to_int16(raw)
                if arr.size >= int(RATE * 0.25):
                    pos_clips.append(arr)
            except Exception:
                continue

    # Synthesize diverse positive samples via local Kokoro TTS.
    for spk in speakers:
        for phrase in pos_phrases[:3]:
            for spd in (0.9, 1.1, 1.28):
                clip = _tts_pcm16(tts_url, phrase, spk, speed=spd)
                if clip is not None and clip.size >= int(RATE * 0.2):
                    pos_clips.append(clip)

    # Synthesize confusable + general negative phrases.
    for idx, phrase in enumerate(neg_phrases):
        spk = speakers[idx % len(speakers)]
        clip = _tts_pcm16(tts_url, phrase, spk, speed=float(rng.choice([0.95, 1.1, 1.25])))
        if clip is not None and clip.size >= int(RATE * 0.2):
            neg_clips.append(clip)

    if not pos_clips:
        raise RuntimeError(f"Could not synthesize positive wake samples from {tts_url}. Start `fogg voice start` first.")

    X_pos, X_neg = [], []
    for clip in pos_clips:
        # Clean + 2 music-mixed augmentations per positive clip so it detects over loud music.
        variants = [
            clip,
            _mix_with_music(clip, rng, snr_db=float(rng.uniform(4.0, 12.0))),
            _mix_with_music(clip, rng, snr_db=float(rng.uniform(12.0, 22.0))),
        ]
        for v in variants:
            wins = backbone.extract_windows_offline(v)
            if wins:
                # Peak windows around the middle/end of the wake utterance contain the full phrase.
                pick = wins[max(0, len(wins) // 2 - 1): min(len(wins), len(wins) // 2 + 2)]
                for w in pick:
                    X_pos.append(w.reshape(-1))

    for clip in neg_clips:
        for v in (clip, _mix_with_music(clip, rng, snr_db=float(rng.uniform(3.0, 15.0)))):
            for w in backbone.extract_windows_offline(v):
                X_neg.append(w.reshape(-1))

    # Pure music/noise negative windows
    for _ in range(45):
        noise_clip = np.clip(_synth_music_noise(int(RATE * 1.8), rng), -32768, 32767).astype(np.int16)
        for w in backbone.extract_windows_offline(noise_clip):
            X_neg.append(w.reshape(-1))

    if len(X_pos) < 10 or len(X_neg) < 20:
        raise RuntimeError("Insufficient training windows extracted for custom wake model.")

    Xp = np.stack(X_pos, axis=0).astype(np.float32)
    Xn = np.stack(X_neg, axis=0).astype(np.float32)
    X = np.concatenate((Xp, Xn), axis=0)
    y = np.concatenate((np.ones(Xp.shape[0], dtype=np.float32), np.zeros(Xn.shape[0], dtype=np.float32)))

    perm = rng.permutation(X.shape[0])
    X, y = X[perm], y[perm]
    mean = X.mean(axis=0).astype(np.float32)
    std = (X.std(axis=0) + 1e-5).astype(np.float32)
    Xn_all = (X - mean) / std

    split = max(1, int(X.shape[0] * 0.85))
    X_tr, y_tr = Xn_all[:split], y[:split]
    X_va, y_va = Xn_all[split:], y[split:]

    # Compact 2-layer MLP trained with Adam + class weighting (penalize false positives)
    d_in, d_hid = X_tr.shape[1], 64
    w1 = (rng.normal(0.0, math.sqrt(2.0 / d_in), size=(d_in, d_hid))).astype(np.float32)
    b1 = np.zeros(d_hid, dtype=np.float32)
    w2 = (rng.normal(0.0, math.sqrt(2.0 / d_hid), size=(d_hid, 1))).astype(np.float32)
    b2 = np.zeros(1, dtype=np.float32)

    params = [w1, b1, w2, b2]
    m_adam = [np.zeros_like(p) for p in params]
    v_adam = [np.zeros_like(p) for p in params]
    lr, l2, beta1, beta2, eps = 3e-3, 1.5e-3, 0.9, 0.999, 1e-8
    pos_weight = max(1.0, float((y_tr == 0).sum()) / max(1.0, float((y_tr == 1).sum())) * 0.7)

    batch_size = min(128, max(16, X_tr.shape[0] // 4))
    step = 0
    for _epoch in range(90):
        ep_perm = rng.permutation(X_tr.shape[0])
        for start in range(0, X_tr.shape[0], batch_size):
            idx = ep_perm[start:start + batch_size]
            xb, yb = X_tr[idx], y_tr[idx][:, None]
            z1 = xb @ w1 + b1
            h1 = np.maximum(0.0, z1)
            logits = np.clip(h1 @ w2 + b2, -20.0, 20.0)
            probs = 1.0 / (1.0 + np.exp(-logits))
            weights = np.where(yb > 0.5, pos_weight, 1.0).astype(np.float32)
            dlog = (probs - yb) * weights / float(xb.shape[0])
            gw2 = h1.T @ dlog + l2 * w2
            gb2 = dlog.sum(axis=0)
            dh1 = dlog @ w2.T
            dz1 = dh1 * (z1 > 0.0)
            gw1 = xb.T @ dz1 + l2 * w1
            gb1 = dz1.sum(axis=0)
            step += 1
            for pi, g in enumerate((gw1, gb1, gw2, gb2)):
                m_adam[pi] = beta1 * m_adam[pi] + (1.0 - beta1) * g
                v_adam[pi] = beta2 * v_adam[pi] + (1.0 - beta2) * (g * g)
                m_hat = m_adam[pi] / (1.0 - beta1 ** step)
                v_hat = v_adam[pi] / (1.0 - beta2 ** step)
                params[pi] -= lr * m_hat / (np.sqrt(v_hat) + eps)

    # Validation accuracy
    if X_va.shape[0] > 0:
        h_va = np.maximum(0.0, X_va @ w1 + b1)
        p_va = 1.0 / (1.0 + np.exp(-np.clip(h_va @ w2 + b2, -20.0, 20.0))).reshape(-1)
        acc = float(((p_va >= 0.5) == (y_va >= 0.5)).mean())
    else:
        acc = 1.0

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    np.savez(out_path, mean=mean, std=std, w1=w1, b1=b1, w2=w2, b2=b2, accuracy=np.array(acc, dtype=np.float32))
    return {
        "ok": True,
        "model_path": out_path,
        "positives": int(Xp.shape[0]),
        "negatives": int(Xn.shape[0]),
        "accuracy": round(acc, 4),
    }


# ------------------------------------------------------- 5. JSON Line Server --


def serve():
    vad = SileroVAD()
    backbone = OpenWakeWordBackbone()
    kws = StreamingKWS(backbone)
    spk = SpeakerVerifier()

    def reply(obj: dict):
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    reply({
        "ready": True,
        "vad": vad.ready,
        "kws": kws.ready,
        "voiceprint": spk.enrolled,
        "speaker_model": spk.ready,
    })

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            reply({"ok": False, "error": "invalid json"})
            continue
        op = req.get("op")
        if op == "frame":
            pcm = base64.b64decode(req.get("pcm", "")) if req.get("pcm") else b""
            v = vad.feed(pcm) if req.get("vad", True) else None
            k = kws.feed(pcm) if req.get("kws", True) else None
            reply({"vad": round(v, 4) if v is not None else None, "kws": round(k, 4) if k is not None else None})
        elif op == "reset":
            vad.reset()
            kws.reset()
            reply({"ok": True})
        elif op == "verify":
            pcm = base64.b64decode(req.get("pcm", "")) if req.get("pcm") else b""
            thr = float(req.get("threshold", 0.42))
            reply(spk.verify(pcm, threshold=thr))
        elif op == "reload":
            kws.load_models()
            spk.reload_voiceprint()
            reply({"ok": True, "vad": vad.ready, "kws": kws.ready, "voiceprint": spk.enrolled})
        elif op == "ping":
            reply({"ok": True, "vad": vad.ready, "kws": kws.ready, "voiceprint": spk.enrolled})
        elif op == "quit":
            reply({"ok": True})
            return
        else:
            reply({"ok": False, "error": f"unknown op: {op}"})


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "serve":
        serve()
        return 0
    if cmd == "status":
        print(json.dumps({
            "ort": ort is not None,
            "silero_vad": os.path.isfile(SILERO_VAD_PATH),
            "kws_backbone": os.path.isfile(MELSPEC_PATH) and os.path.isfile(EMBEDDING_PATH),
            "kws_model": os.path.isfile(CUSTOM_KWS_PATH) or bool(glob.glob(os.path.join(WAKE_MODELS_DIR, "*.onnx"))),
            "speaker_model": os.path.isfile(SPEAKER_MODEL_PATH),
            "voiceprint_enrolled": os.path.isfile(VOICEPRINT_PATH),
        }))
        return 0
    if cmd == "train-wake":
        tts_url = argv[1] if len(argv) > 1 else "http://127.0.0.1:8177/stream"
        words = [w.strip() for w in argv[2].split(",") if w.strip()] if len(argv) > 2 else ["fogg"]
        res = train_custom_wake_model(tts_url=tts_url, words=words)
        print(json.dumps(res))
        return 0
    if cmd == "enroll":
        wav_paths = argv[1:]
        clips = []
        for fp in wav_paths:
            with wave.open(fp, "rb") as wf:
                clips.append(wf.readframes(wf.getnframes()))
        spk = SpeakerVerifier()
        res = spk.enroll_pcm(clips)
        print(json.dumps(res))
        return 0
    if cmd == "verify":
        wav_path = argv[1]
        thr = float(argv[2]) if len(argv) > 2 else 0.42
        with wave.open(wav_path, "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
        spk = SpeakerVerifier()
        print(json.dumps(spk.verify(pcm, threshold=thr)))
        return 0
    print(f"Unknown command: {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
