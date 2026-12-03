# --------------------------------------------------------------- audio_ml --
#
# Client & setup manager for fogg's optional local CPU audio ML engine
# (`audio/engine.py` running in ~/.local/share/fogg/audio-venv):
#   - Silero VAD v5/v4 ONNX (32ms real-time speech-vs-music gating)
#   - openWakeWord 80ms streaming KWS + locally trained "fogg" classifier
#   - WeSpeaker ResNet34-LM ONNX target-speaker / voiceprint verification
#
# Everything degrades gracefully when the audio-venv or individual ONNX models
# are not installed yet so fogg stays zero-dependency on base Python.

AUDIO_VENV_DIR = os.path.expanduser("~/.local/share/fogg/audio-venv")
AUDIO_MODELS_ROOT = os.path.expanduser("~/.local/share/fogg/models")

AUDIO_ML_MODEL_URLS = {
    "silero_vad.onnx": "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx",
    "melspectrogram.onnx": "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/melspectrogram.onnx",
    "embedding_model.onnx": "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/embedding_model.onnx",
    "voxceleb_resnet34_LM.onnx": "https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx",
}


def audio_ml_python():
    """Return path to audio-venv python if installed, else ''."""
    py = os.path.join(AUDIO_VENV_DIR, "bin", "python")
    return py if os.path.isfile(py) and os.access(py, os.X_OK) else ""


def audio_ml_engine_script():
    return os.path.join(HERE, "audio", "engine.py")


def audio_ml_status(cfg=None):
    """Return installation/readiness flags for local Silero VAD, KWS, and voiceprint."""
    import glob
    py = audio_ml_python()
    models_dir = os.path.join(AUDIO_MODELS_ROOT, "audio")
    wake_dir = os.path.join(AUDIO_MODELS_ROOT, "wake")
    vp_path = os.path.join(AUDIO_MODELS_ROOT, "voiceprint.npz")
    kws_npz = os.path.join(wake_dir, "fogg_kws.npz")
    has_onnx_wake = bool(glob.glob(os.path.join(wake_dir, "*.onnx"))) if os.path.isdir(wake_dir) else False
    return {
        "venv": bool(py),
        "python": py,
        "engine_script": os.path.isfile(audio_ml_engine_script()),
        "silero_vad": os.path.isfile(os.path.join(models_dir, "silero_vad.onnx")),
        "kws_backbone": (
            os.path.isfile(os.path.join(models_dir, "melspectrogram.onnx"))
            and os.path.isfile(os.path.join(models_dir, "embedding_model.onnx"))
        ),
        "kws_model": os.path.isfile(kws_npz) or has_onnx_wake,
        "speaker_model": os.path.isfile(os.path.join(models_dir, "voxceleb_resnet34_LM.onnx")),
        "voiceprint_enrolled": os.path.isfile(vp_path),
        "voiceprint_path": vp_path,
    }


def _download_model_file(url, dst, timeout=90):
    import urllib.request
    if os.path.isfile(dst) and os.path.getsize(dst) > 1024:
        return dst
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = f"{dst}.tmp.{os.getpid()}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "fogg"})
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as out:
            while True:
                chunk = r.read(131072)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(tmp, dst)
        return dst
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        raise Problem(f"Failed downloading {os.path.basename(dst)}: {e}") from e


def audio_ml_setup(cfg=None, train_wake=True):
    """Create lightweight ~/.local/share/fogg/audio-venv (onnxruntime + numpy),
    download Silero VAD, openWakeWord backbone, and WeSpeaker ONNX models,
    and optionally train the local custom 'fogg' wake model."""
    import shutil
    import subprocess
    uv = shutil.which("uv")
    py = audio_ml_python()
    if not py:
        os.makedirs(os.path.dirname(AUDIO_VENV_DIR), exist_ok=True)
        if uv:
            r = subprocess.run([uv, "venv", "--python", "3.12", AUDIO_VENV_DIR],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise Problem(f"Could not create audio-venv: {(r.stderr or r.stdout).strip()}")
            py = audio_ml_python()
            r2 = subprocess.run([uv, "pip", "install", "--python", py, "onnxruntime", "numpy"],
                                capture_output=True, text=True, timeout=300)
            if r2.returncode != 0:
                raise Problem(f"Could not install onnxruntime/numpy: {(r2.stderr or r2.stdout).strip()}")
        else:
            r = subprocess.run([sys.executable, "-m", "venv", AUDIO_VENV_DIR],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise Problem(f"Could not create audio-venv: {(r.stderr or r.stdout).strip()}")
            py = audio_ml_python()
            r2 = subprocess.run([py, "-m", "pip", "install", "onnxruntime", "numpy"],
                                capture_output=True, text=True, timeout=300)
            if r2.returncode != 0:
                raise Problem(f"Could not install onnxruntime/numpy: {(r2.stderr or r2.stdout).strip()}")

    models_dir = os.path.join(AUDIO_MODELS_ROOT, "audio")
    for fname, url in AUDIO_ML_MODEL_URLS.items():
        _download_model_file(url, os.path.join(models_dir, fname))

    if train_wake and not audio_ml_status(cfg).get("kws_model"):
        try:
            audio_ml_train_wake(cfg)
        except Problem:
            pass
    return audio_ml_status(cfg)


def audio_ml_train_wake(cfg=None):
    """Train the local custom 'fogg' KWS classifier on openWakeWord embeddings via Kokoro TTS."""
    import json
    import subprocess
    py = audio_ml_python()
    if not py:
        raise Problem("Audio ML environment not installed yet. Run `fogg audio setup-ml` first.")
    vs = voice_settings(cfg) if isinstance(cfg, dict) else {"url": "http://127.0.0.1:8177/stream"}
    w_words = (cfg.get("wake", {}).get("words") if isinstance(cfg, dict) else None) or ["fogg"]
    tts_url = vs.get("url") or "http://127.0.0.1:8177/stream"
    r = subprocess.run(
        [py, audio_ml_engine_script(), "train-wake", tts_url, ",".join(w_words)],
        capture_output=True, text=True, timeout=180,
    )
    if r.returncode != 0:
        raise Problem(f"Wake model training failed: {(r.stderr or r.stdout).strip()}")
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as e:
        raise Problem(f"Unexpected trainer output: {r.stdout.strip()}") from e


def audio_ml_enroll_voiceprint(cfg=None, duration_s=5.0, wav_paths=None):
    """Record a short voice clip (or ingest provided WAVs) and enroll the user's voiceprint."""
    import json
    import subprocess
    import tempfile
    import wave
    py = audio_ml_python()
    if not py:
        raise Problem("Audio ML environment not installed yet. Run `fogg audio setup-ml` first.")
    tmp_files = []
    paths = list(wav_paths or ())
    try:
        if not paths:
            dev = best_mic_device(cfg)
            dur = max(2.0, min(15.0, float(duration_s)))
            n_bytes = int(RATE * 2 * dur)
            p = subprocess.Popen(
                ["parec", f"--device={dev}", f"--rate={RATE}", "--channels=1", "--format=s16le", "--raw"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            try:
                pcm = p.stdout.read(n_bytes)
            finally:
                p.terminate()
                try:
                    p.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    p.kill()
            if dev in (AEC_SOURCE, DENOISE_SOURCE):
                pcm = normalize_pcm(pcm)
            fd, tmp_wav = tempfile.mkstemp(prefix="fogg-enroll-", suffix=".wav")
            os.close(fd)
            with wave.open(tmp_wav, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(RATE)
                wf.writeframes(pcm)
            tmp_files.append(tmp_wav)
            paths.append(tmp_wav)
        r = subprocess.run(
            [py, audio_ml_engine_script(), "enroll", *paths],
            capture_output=True, text=True, timeout=60,
        )
        if r.returncode != 0:
            raise Problem(f"Voiceprint enrollment failed: {(r.stderr or r.stdout).strip()}")
        return json.loads(r.stdout.strip().splitlines()[-1])
    finally:
        for fp in tmp_files:
            try:
                os.unlink(fp)
            except OSError:
                pass


def audio_ml_clear_voiceprint():
    vp = os.path.join(AUDIO_MODELS_ROOT, "voiceprint.npz")
    if os.path.exists(vp):
        os.unlink(vp)
        return True
    return False


class AudioMLClient:
    """Persistent line-JSON client for `audio/engine.py serve` used inside `cmd_listen`.

    Safely becomes a no-op when audio-venv or models aren't installed so
    `fogg-listen` never fails or stalls.
    """

    def __init__(self, cfg=None):
        self.cfg = cfg or {}
        self.proc = None
        self.vad_ready = False
        self.kws_ready = False
        self.voiceprint_ready = False
        self._failed = False

    def start(self):
        import json
        import subprocess
        py = audio_ml_python()
        script = audio_ml_engine_script()
        if not py or not os.path.isfile(script):
            return False
        st = audio_ml_status(self.cfg)
        if not (st["silero_vad"] or st["kws_model"] or st["voiceprint_enrolled"]):
            return False
        try:
            self.proc = subprocess.Popen(
                [py, script, "serve"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, bufsize=1,
            )
            hello = self.proc.stdout.readline()
            if not hello:
                self.close()
                return False
            info = json.loads(hello)
            self.vad_ready = bool(info.get("vad"))
            self.kws_ready = bool(info.get("kws"))
            self.voiceprint_ready = bool(info.get("voiceprint"))
            return self.vad_ready or self.kws_ready or self.voiceprint_ready
        except Exception:
            self.close()
            return False

    def _call(self, payload):
        import json
        if self.proc is None or self._failed or self.proc.poll() is not None:
            return None
        try:
            self.proc.stdin.write(json.dumps(payload, separators=(",", ":")) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
            if not line:
                self._failed = True
                return None
            return json.loads(line)
        except Exception:
            self._failed = True
            return None

    def process_frame(self, pcm_bytes, want_vad=True, want_kws=True):
        """Feed one 30ms PCM frame; returns (vad_prob_or_None, kws_score_or_None)."""
        import base64
        if not (self.vad_ready and want_vad) and not (self.kws_ready and want_kws):
            return None, None
        resp = self._call({
            "op": "frame",
            "pcm": base64.b64encode(pcm_bytes).decode("ascii"),
            "vad": bool(want_vad and self.vad_ready),
            "kws": bool(want_kws and self.kws_ready),
        })
        if not isinstance(resp, dict):
            return None, None
        return resp.get("vad"), resp.get("kws")

    def reset(self):
        if self.proc is not None and not self._failed:
            self._call({"op": "reset"})

    def verify_speaker(self, pcm_bytes, threshold=0.42):
        """Verify utterance PCM against enrolled voiceprint. Returns {enrolled, score, match}."""
        import base64
        if not self.voiceprint_ready:
            return {"enrolled": False, "score": 1.0, "match": True}
        resp = self._call({
            "op": "verify",
            "pcm": base64.b64encode(pcm_bytes).decode("ascii"),
            "threshold": float(threshold),
        })
        if not isinstance(resp, dict):
            return {"enrolled": True, "score": None, "match": True}
        return resp

    def close(self):
        p, self.proc = self.proc, None
        self.vad_ready = self.kws_ready = self.voiceprint_ready = False
        if p is not None:
            try:
                if p.poll() is None and p.stdin:
                    p.stdin.write('{"op":"quit"}\n')
                    p.stdin.flush()
                    p.wait(timeout=0.5)
            except Exception:
                try:
                    p.terminate()
                except OSError:
                    pass
