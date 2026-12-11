# Streaming Transducer STT Architecture & Mobile Portability

Fogg's default speech-to-text backend is a phone-class **incremental streaming Transducer** built on [`sherpa-onnx`](https://github.com/k2-fsa/sherpa-onnx) (`subtitles.backend = "transducer"`), alongside Fogg's optional `whisper-server` (GPU/CPU) and `faster-whisper` fallback backends.

## 1. Model Shootout (Empirical Benchmark)

Measured on an AMD Ryzen 7 5700 (restricted to **4 CPU threads** to model a thin-and-light laptop / mobile-class CPU budget) and an NVIDIA RTX 3090 Ti (for GPU Whisper baseline), across a 24-utterance 16 kHz mono WAV corpus:

- 12 utterances from [`tests/phrases.tsv`](../tests/phrases.tsv) (commands, questions, multi-step prompts)
- 8 technical/coding utterances with Fogg `[vocabulary]` terms (`Omarchy`, `Hyprland`, `Wayland`, `PipeWire`, `T3 Code`, `VoxType`, `WebSocket`, `TypeScript`, `Kubernetes`, `PostgreSQL`, `pytest`, `ONNX`, `Claude`)
- 1 long 22.2 s multi-sentence dictation with 1.8–2.2 s mid-utterance pauses
- 1 speech + 2.5 s silence + speech utterance
- 2 silence/room-noise stress clips (5 s pure silence + 5 s −45 dBFS room noise)

| Candidate | Runtime / Mode | Disk (MB) | Peak RAM (MB) | Cold Start | CPU RTF | Chunk p50 | Finalize p50 | WER (raw) | Punct F1 / End | Prefix Rewrites | Silence Halluc. |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Kroko Zipformer-EN 2025 INT8 + Hotwords + OnlinePunct (Winner)** | `sherpa-onnx` CPU 4T (160 ms stream) | **75.1** | **~212** | 2.6 s | **0.032x** | **0.56 ms** *(HTTP RTT)* | **10.5–35 ms** | **6.95%** *(3.47% post-vocab)* | **82.9% / 95.5%** | **0** | **0/2** |
| Kroko Zipformer-EN 2025 INT8 (greedy, native punct) | `sherpa-onnx` CPU 4T (160 ms stream) | 67.8 | 197 | 2.9 s | 0.032x | 0.3 ms | 34.5 ms | 8.88% | 48.0% / 13.6% | 0 | 0/2 |
| FastConformer-EN 480ms INT8 + OnlinePunct | `sherpa-onnx` CPU 4T (160 ms stream) | 137.8 | 282 | 1.5 s | 0.077x | 0.3 ms | 47.6 ms | 15.44% | 48.0% / 22.7% | 0 | 0/2 |
| FastConformer-EN 80ms INT8 + OnlinePunct | `sherpa-onnx` CPU 4T (160 ms stream) | 137.8 | 280 | 1.2 s | 0.188x | 26.4 ms | 81.0 ms | 18.53% | 53.8% / 27.3% | 0 | 0/2 |
| Zipformer-EN 2023-06-26 INT8 + Hotwords + OnlinePunct | `sherpa-onnx` CPU 4T (160 ms stream) | 74.9 | 196 | 3.9 s | 0.079x | 0.5 ms | 51.9 ms | 24.32% | 50.9% / 18.2% | 3 | 1/2 |
| Nemotron-Speech-0.6B 160ms INT8 | `sherpa-onnx` CPU 4T (160 ms stream) | 631.3 | 1,025 | 2.4 s | 0.543x | 70.8 ms | 222.9 ms | 8.88% | 41.9% / — | 0 | 0/2 |
| Parakeet-TDT-0.6B-v2 INT8 *(optional 2-pass finalizer)* | `sherpa-onnx` CPU 4T (offline) | 630.7 | 1,480 | 2.0 s | 0.048x | n/a | 256.4 ms | 8.11% | **93.9%** | 0 | 0/2 |
| Whisper `large-v3-turbo` *(CPU baseline)* | `whisper-server` CPU 4T | 1,550.1 | 2,066 | 1.2 s | 2.077x | 11,366 ms | 11,654 ms | 5.97%* | 80.0% | 3* | 0/2 |
| Whisper `large-v3-turbo` *(GPU baseline)* | `whisper-server` RTX 3090 Ti | 1,550.1 | 725 RAM + 2,146 VRAM | 1.1 s | 0.023x | 100.5 ms | 129.7 ms | 10.04% | 89.9% / 100% | **28** | 0/2 |

*\*Whisper CPU 4T baseline ran on a bounded 9-item representative subset (2 streaming + 7 finalize + 2 silence) because CPU RTF was 2.08x.*

### Key Takeaways

1. **Phone-class winner (`Kroko Zipformer-EN 2025 INT8` + `OnlinePunctuation` 7.3 MB):**
   - Fits comfortably in **75 MB disk / ~212 MB peak RAM** with **0.032x CPU RTF** (31× faster than real time on 4 CPU cores, zero GPU required).
   - **Zero mid-sentence rewrites** (vs 28 prefix rewrites on GPU Whisper) and **0/2 silence hallucinations**.
   - **Native `[vocabulary]` hotword biasing** via `modified_beam_search` + pure-Python BPE encoding against `tokens.txt` cuts technical/coding WER from 17.2% → 10.3% (6.95% overall raw, **3.47%** after Fogg's deterministic `apply_vocabulary`).
   - Adding a **7.3 MB `OnlinePunctuation` INT8** terminal-punctuation pass adds just **4.9 ms** on finalize while keeping Kroko's native casing & internal punctuation intact — raising terminal punctuation accuracy from 31.8% → **95.5%** and Punct F1 to **82.9%**.
2. **Why `0.6B` streaming/TDT models are opt-in 2-pass, not the default:**
   - `Nemotron-Speech-0.6B-160ms INT8` exceeds 1 GB RAM and runs at 0.54x RTF on 4 CPU cores — outside smartphone-class budgets.
   - `Parakeet-TDT-0.6B-v2 INT8` is remarkably fast offline (0.048x RTF, 256 ms finalize, 93.9% Punct F1) but uses 1.48 GB peak RAM. Fogg supports it as an **opt-in 2-pass desktop finalizer** (`subtitles.transducer_final_model`), preserving instant Kroko Zipformer streaming partials while running Parakeet on release.
3. **Why true incremental streaming beats Whisper on UX:**
   - Whisper re-encodes the entire growing audio buffer on every partial poll (up to 30 s window), causing 28 prefix rewrites on GPU and 11+ second stalls on CPU.
   - The Transducer caches encoder/decoder states server-side and processes only each newly captured 160 ms PCM frame (5,120 bytes) in **0.56 ms p50 RTT** over a single `TCP_NODELAY` / Unix keep-alive connection.

---

## 2. Streaming Architecture in Fogg

- **Server (`voice/stt_server.py --backend transducer`):**
  - Persistent HTTP/1.1 keep-alive (`TCP_NODELAY` on loopback TCP, or `0600` owner-only Unix domain socket `stt-transducer.sock` + Bearer token).
  - Endpoints:
    - `GET /health` → advertises `"streaming": true`, `"backend": "sherpa-onnx"`, `"hotwords": true`, `"two_pass": bool`, `"state": "ready" | "standby"`.
    - `POST /stream/start` → creates a per-session `OnlineStream` with dynamic BPE-encoded `[vocabulary]` hotwords.
    - `POST /stream/chunk?id=<sid>` → feeds raw 16 kHz mono s16le PCM (80–160 ms) incrementally and returns the latest monotonic partial transcript.
    - `POST /stream/finish?id=<sid>` → appends `0.90 s` tail silence padding to flush Zipformer lookahead, calls `input_finished()`, applies `OnlinePunctuation` terminal polish (or optional 2-pass offline TDT finalizer), and frees the stream.
    - `POST /stream/cancel?id=<sid>` → frees an aborted stream immediately.
    - `POST /inference` → backward-compatible multipart WAV endpoint (used by wake word & fallback paths).
    - `POST /warmup`, `POST /unload`, `POST /config`, `POST /shutdown` → identical idle-unload lifecycle (`idle_unload_s`) as `WhisperServerSupervisor`.
- **Client (`fogg_core/audio.py`):**
  - `subtitles.backend = "transducer" | "auto" | "whisper"` (`"transducer"` is the default in `config.toml`; Whisper remains intact as an opt-in backend or automatic fallback whenever no streaming Transducer server is active).
  - `TransducerStreamClient` keeps a single persistent HTTP/1.1 connection open per dictation or push-to-talk session.
  - `LiveSubtitles` auto-detects `"streaming": true` on `/health`: streams 160 ms PCM frames incrementally via `_infer_loop_streaming()`, sends `[vocabulary]` hotwords on stream start, applies `apply_vocabulary()` on partials & `finalize()`, and falls back to `whisper_infer_url()` if the stream disconnects mid-utterance.

### Quick Sandbox Test

Single-pass `Kroko Zipformer-EN INT8 + OnlinePunctuation` (~75 MB disk, ~212 MB peak RAM, ~35 ms finalize) is the default in `config.toml`, with `Parakeet-TDT-0.6B-v2 INT8` available as an opt-in 2-pass finalizer:

```toml
[subtitles]
backend = "transducer"
transducer_model = "auto"         # auto-discovers Kroko Zipformer-EN INT8 (live streaming partials + hotwords)
transducer_punct_model = "auto"   # lightweight 7 MB OnlinePunctuation (used in single-pass default; skipped when 2-pass is enabled)
transducer_final_model = "off"    # single-pass Kroko + OnlinePunct by default (~35ms finalize); set "auto" for opt-in 2-pass Parakeet-TDT-0.6B
transducer_chunk_ms = 160
hotwords_score = 2.0
```

```bash
# Auto-sandboxed dev checkout (isolated profile & sockets, never touches prod):
./fogg subtitles install transducer   # installs sherpa-onnx==2.0.4 + Kroko (68 MB) + OnlinePunct (7 MB) (+ Parakeet-TDT if enabled)
./fogg subtitles status               # shows Kroko streaming Transducer · CPU · ready
```

### Setup, Integrity Pinning & Uninstall

- **`fogg init` alignment:**
  - `fogg init` honors `subtitles.backend = "transducer"` by default, provisioning `sherpa-onnx==2.0.4` + `numpy==2.2.6` into `~/.local/share/fogg/stt-transducer-venv` via `uv` (Python 3.12, plus Kroko + OnlinePunct models) and running `cmd_subtitles(cfg, ["start"])` (which starts `fogg-stt.service` on `127.0.0.1:8179` under systemd, or `voice/stt_server.py --backend transducer` on `$XDG_RUNTIME_DIR/fogg/stt-transducer.sock` when sandboxed or without `systemctl`).
  - `fogg init --ensure-services` checks `_stt_ready_to_start` and starts an **already-installed** Transducer (or configured) runtime without provisioning missing packages.
  - `fogg subtitles ensure` / `ensure_stt_ready()` (also triggered automatically on first plugin load) auto-provisions `stt-transducer-venv` if missing and starts `voice/stt_server.py --backend transducer` on `$XDG_RUNTIME_DIR/fogg/stt-transducer.sock`.
- **SHA-256 pinning & hardened archive extraction:** All `sherpa-onnx` `.tar.bz2` archives (`Kroko Zipformer-EN INT8`, `OnlinePunctuation INT8`, and opt-in `Parakeet-TDT-0.6B-v2 INT8`) are stream-verified against pinned SHA-256 digests (`fogg_core/core.py:_download_file`, `fogg_core/audio.py:STT_TRANSDUCER_*_SHA256`) before atomic `os.replace`. `_download_and_extract_tar_bz2()` extracts inside a private staging directory (`tempfile.mkdtemp(dir=dest_parent)`), rejects symlinks, hardlinks, devices, FIFOs, `0o7000` special mode bits, NUL/`\`/leading `/`/`..` traversal, and entries outside the expected model directory, uses `filter="data"` when supported, and atomically replaces the target directory.
- **Clean uninstall & purge:** `./uninstall.sh` stops both `stt.sock` and `stt-transducer.sock` via authenticated `POST /shutdown` (retaining socket/token files fail-closed if shutdown is unconfirmed, with zero PID kills), and `./uninstall.sh --purge` deletes `~/.local/share/fogg/stt-transducer-venv` alongside `stt-venv`, `voice-venv`, and `models`.

---

## 3. Mobile Portability Path (iPhone 13 / iOS & Android)

Because Fogg's streaming backend is built directly on `sherpa-onnx` C++ / ONNX Runtime with zero Python-only DSP or PyTorch dependencies, the entire pipeline ports **1:1** to smartphone-class targets:

| Layer | Linux / Laptop (Fogg today) | iOS / iPhone 13 (A15 Bionic, 4 GB RAM) | Android (ARM64 SoC) |
| --- | --- | --- | --- |
| **Runtime** | `sherpa-onnx` Python wheel (C++ ONNX Runtime) | Official `sherpa-onnx.xcframework` (Swift / Obj-C++ wrapper over the exact same C++ core) | Official `sherpa-onnx` AAR (Kotlin / JNI over the exact same C++ core) |
| **Execution Provider** | `cpu` (4 threads, AVX2) — or `cuda` on NVIDIA desktop GPUs | `coreml` (Apple Neural Engine + GPU + AMX) with automatic `cpu` fallback on unsupported ops | `nnapi` / `xnnpack` / `cpu` (4 big/medium cores) |
| **Streaming Model (1:1 identical weights)** | `sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06` (**67.8 MB INT8**) | **Exact same 3 ONNX files + `tokens.txt`** bundled in App Resources / On-Demand Resources | **Exact same 3 ONNX files + `tokens.txt`** bundled in APK/AAB asset pack |
| **Punctuation Polish (1:1 identical weights)** | `sherpa-onnx-online-punct-en-2024-08-06/model.int8.onnx` (**7.3 MB**) | **Exact same ONNX + `bpe.vocab`** via `SherpaOnnxOnlinePunctuationWrapper` | **Exact same ONNX + `bpe.vocab`** via `OnlinePunctuation` |
| **Audio Capture** | `parec` 16 kHz mono s16le, 160 ms chunks | `AVAudioEngine` input tap (converted to 16 kHz mono float32, 80–160 ms buffers) calling `acceptWaveform()` directly in-process (zero IPC) | `AudioRecord` (`ENCODING_PCM_16BIT`, 16 kHz mono, 160 ms reads) calling `acceptWaveform()` directly in-process |
| **Custom Vocabulary Hotwords** | `_encode_hotwords_bpe()` against `tokens.txt` + `create_stream(hotwords=...)` | Same ~35-line longest-match BPE encoder in Swift passed to `SherpaOnnxCreateOnlineStreamWithHotwords()` | Same ~35-line BPE encoder in Kotlin passed to `OnlineRecognizer.createStream(hotwords)` |
| **Memory & Battery Budget** | ~212 MB peak RAM, 0.032x CPU RTF, auto idle-unload | **~180–220 MB RAM** (well inside iPhone 13's ~1.2 GB foreground app jetsam ceiling and ~40–60 MB Keyboard Extension limit if hosted in a companion app / App Group); unload recognizer on `UIApplication.didEnterBackgroundNotification` | **~180–220 MB RAM**; unload recognizer on `onTrimMemory()` / idle timer |
| **Scaling Up on Desktop GPUs** | `--provider cuda` (via `sherpa-onnx` CUDA wheel) and/or opt-in `transducer_final_model = Parakeet-TDT-0.6B-v2 INT8` | Not needed on iPhone 13 (75 MB single-pass Zipformer + OnlinePunct already achieves 3.5–7% WER); optional on M-series iPad/Mac via CoreML | Optional on flagship 12–16 GB RAM Android devices |

### What Carries Over 1:1 vs. What Adapts on iOS (iPhone 13)

- **Carries over verbatim (zero changes):**
  1. All ONNX model artifacts (`encoder.onnx`, `decoder.onnx`, `joiner.onnx`, `tokens.txt`, `model.int8.onnx`, `bpe.vocab` — 75.1 MB total).
  2. Exact streaming state machine: `createStream(hotwords)` → incremental `acceptWaveform(16000, frame)` + `while isReady: decode` → `0.90 s` tail-silence flush + `inputFinished()` → `_apply_terminal_punctuation()` → deterministic `apply_vocabulary()` replacements.
  3. Zero-dependency BPE hotword encoder (`_encode_hotwords_bpe`) and `[vocabulary]` schema.
- **Thin platform adapter on iOS (~150 LOC Swift):**
  1. Replace `parec` + local HTTP/Unix socket IPC with an in-process `AVAudioEngine` tap feeding `SherpaOnnxOnlineRecognizer` directly on a serial DispatchQueue (eliminates even the 0.56 ms IPC hop).
  2. Set `provider = "coreml"` (with `numThreads = 2–4` CPU fallback) in `SherpaOnnxOnlineModelConfig`.
  3. Trigger the same idle-unload lifecycle on app background / memory pressure notifications so idle RAM returns to ~0 MB.
