#!/usr/bin/env python3
"""Offline unit tests for Fogg Voice Unlock local STT + speaker voiceprint extraction."""

import array
import http.client
import importlib.util
import io
import json
import logging
import math
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import wave

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from _helpers import HERE, fogg  # noqa: E402


def _load_stt_server_module():
    spec = importlib.util.spec_from_file_location(
        "fogg_stt_server_voice_unlock_test",
        os.path.join(HERE, "voice", "stt_server.py"),
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_tone_pcm(duration_s: float = 0.8, freq: float = 440.0, amp: int = 8000, sr: int = 16000) -> bytes:
    n = int(round(duration_s * sr))
    return array.array(
        "h",
        (int(amp * math.sin(2.0 * math.pi * freq * i / sr)) for i in range(n)),
    ).tobytes()


def _make_silence_pcm(duration_s: float = 0.8, amp: int = 0, sr: int = 16000) -> bytes:
    n = int(round(duration_s * sr))
    if amp <= 0:
        return b"\x00\x00" * n
    return array.array("h", (amp if (i % 2 == 0) else -amp for i in range(n))).tobytes()


def _pcm_to_wav(pcm: bytes, *, sr: int = 16000, channels: int = 1, sampwidth: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def _build_multipart(file_bytes: bytes, *, filename: str = "unlock.wav", extra_fields: dict | None = None):
    boundary = "----FoggUnlockBoundary98765"
    parts = []
    for k, v in (extra_fields or {}).items():
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )
    parts.append(
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: audio/wav\r\n\r\n".encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


class _FakeOnlineStream:
    def __init__(self, hotwords=None):
        self.hotwords = hotwords
        self.total_samples = 0
        self.sample_rates = []
        self.finished = False

    def accept_waveform(self, sr, samples):
        self.sample_rates.append(sr)
        self.total_samples += len(samples)

    def input_finished(self):
        self.finished = True


class _FakeOnlineRecognizer:
    def __init__(self, text="Open, Sesame!  Blue-Sky", barrier=None):
        self.text = text
        self.barrier = barrier
        self.created_streams = []
        self._decoded = {}

    def create_stream(self, hotwords=None):
        st = _FakeOnlineStream(hotwords=hotwords)
        self.created_streams.append(st)
        self._decoded[id(st)] = False
        return st

    def is_ready(self, stream):
        return stream.total_samples > 0 and not self._decoded.get(id(stream), False)

    def decode_stream(self, stream):
        if self.barrier is not None:
            self.barrier.wait(timeout=2.0)
        self._decoded[id(stream)] = True

    def get_result(self, stream):
        return self.text if self._decoded.get(id(stream), False) else ""


class _FakeSpeakerStream:
    def __init__(self):
        self.sample_rate = 0
        self.sample_count = 0
        self.finished = False

    def accept_waveform(self, sr, samples):
        self.sample_rate = sr
        self.sample_count += len(samples)

    def input_finished(self):
        self.finished = True


class _FakeSpeakerExtractor:
    def __init__(self, embedding=None, *, ready=True, barrier=None):
        self.embedding = list(embedding) if embedding is not None else [0.1, -0.2, 0.3, 0.4]
        self.dim = len(self.embedding)
        self.ready = ready
        self.barrier = barrier
        self.calls = 0
        self.streams = []

    def create_stream(self):
        st = _FakeSpeakerStream()
        self.streams.append(st)
        return st

    def is_ready(self, stream):
        return bool(self.ready and stream.sample_count > 0)

    def compute(self, stream):
        self.calls += 1
        if self.barrier is not None:
            self.barrier.wait(timeout=2.0)
        return list(self.embedding)


class _FakeOfflineRecognizer:
    def __init__(self, text="Should never be called for unlock"):
        self.text = text
        self.calls = 0

    def create_stream(self):
        return types.SimpleNamespace(accept_waveform=lambda *a: None, result=types.SimpleNamespace(text=""))

    def decode_stream(self, stream):
        self.calls += 1
        stream.result = types.SimpleNamespace(text=self.text)


def _http_post(port: int, path: str, body: bytes, *, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        hdrs = {"Content-Length": str(len(body))}
        if headers:
            hdrs.update(headers)
        conn.request("POST", path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


def _http_get(port: int, path: str, *, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


class TestVoiceUnlockHelpers(unittest.TestCase):
    def setUp(self):
        self.srv = _load_stt_server_module()

    def test_normalize_unlock_transcript(self):
        norm = self.srv._normalize_unlock_transcript
        self.assertEqual(norm("  Open,   Sesame!!  "), "open sesame")
        self.assertEqual(norm("Don't stop — Blue-Sky?"), "dont stop blue sky")
        self.assertEqual(norm("ＦＯＧＧ   ＵＮＬＯＣＫ."), "fogg unlock")
        self.assertEqual(norm(""), "")

    def test_compute_speech_ms_silence_vs_speech_vs_mixed(self):
        # Pure silence -> 0 ms
        sil = self.srv._pcm16_to_float32(_make_silence_pcm(1.0, amp=0))
        self.assertEqual(self.srv._compute_speech_ms(sil, 16000), 0)

        # Very quiet mic hiss (amp=20 -> rms ~0.0006 < 0.003) -> 0 ms
        hiss = self.srv._pcm16_to_float32(_make_silence_pcm(1.0, amp=20))
        self.assertEqual(self.srv._compute_speech_ms(hiss, 16000), 0)

        # Continuous speech tone (1.0s) -> ~1000 ms
        tone = self.srv._pcm16_to_float32(_make_tone_pcm(1.0, amp=6000))
        self.assertGreaterEqual(self.srv._compute_speech_ms(tone, 16000), 950)

        # Quiet AEC speech (amp=500 -> rms ~0.015) -> detected cleanly
        quiet_speech = self.srv._pcm16_to_float32(_make_tone_pcm(0.8, amp=500))
        self.assertGreaterEqual(self.srv._compute_speech_ms(quiet_speech, 16000), 750)

        # Mixed: 0.5s silence + 0.6s speech + 0.5s silence -> ~600 ms speech out of 1600 ms total
        mixed_pcm = _make_silence_pcm(0.5, amp=20) + _make_tone_pcm(0.6, amp=8000) + _make_silence_pcm(0.5, amp=20)
        mixed = self.srv._pcm16_to_float32(mixed_pcm)
        speech_ms = self.srv._compute_speech_ms(mixed, 16000)
        self.assertGreaterEqual(speech_ms, 520)
        self.assertLessEqual(speech_ms, 680)

    def test_is_local_client_loopback_and_unix_only(self):
        fn = self.srv._is_local_client
        self.assertTrue(fn(""))
        self.assertTrue(fn(("127.0.0.1", 51234)))
        self.assertTrue(fn(("127.0.1.1", 51234)))
        self.assertTrue(fn(("::1", 51234)))
        self.assertTrue(fn(("::ffff:127.0.0.1", 51234)))
        self.assertFalse(fn(("192.168.1.50", 51234)))
        self.assertFalse(fn(("10.0.0.2", 51234)))
        self.assertFalse(fn(("2001:db8::1", 51234)))

    def test_speaker_extractor_uses_real_sherpa_onnx_2_0_4_api(self):
        """Verify SpeakerEmbeddingExtractorConfig & SpeakerEmbeddingExtractor constructor/call contract."""
        with tempfile.TemporaryDirectory() as td:
            model_fp = os.path.join(td, "wespeaker_en_voxceleb_resnet34_LM.onnx")
            with open(model_fp, "wb") as fh:
                fh.write(b"\x08\x07\x12\x04test" + b"\x00" * 64)

            seen = {}
            fake_ext = _FakeSpeakerExtractor(embedding=[0.25, 0.5, -0.75])

            class _FakeConfig:
                def __init__(self, *, model, num_threads=1, debug=False, provider="cpu"):
                    seen["config"] = {
                        "model": model,
                        "num_threads": num_threads,
                        "debug": debug,
                        "provider": provider,
                    }
                    self.model = model
                    self.num_threads = num_threads
                    self.debug = debug
                    self.provider = provider

                def validate(self):
                    seen["validated"] = True
                    return os.path.isfile(self.model)

            def _make_extractor(cfg):
                seen["extractor_cfg"] = cfg
                return fake_ext

            fake_sherpa = types.SimpleNamespace(
                SpeakerEmbeddingExtractorConfig=_FakeConfig,
                SpeakerEmbeddingExtractor=_make_extractor,
            )

            with mock.patch.object(self.srv, "sherpa_onnx", fake_sherpa):
                spk = self.srv._SpeakerExtractor(model_fp, threads=8)
                self.assertEqual(spk.threads, 4, "Speaker extractor threads must clamp to 2-4 CPU threads")
                h0 = spk.health_fields()
                self.assertTrue(h0["speaker_ready"])
                self.assertFalse(h0["speaker_loaded"])
                self.assertEqual(h0["speaker_model"], "wespeaker_en_voxceleb_resnet34_LM.onnx")

                samples = self.srv._pcm16_to_float32(_make_tone_pcm(0.5))
                emb = spk.extract(samples, 16000)
                self.assertEqual(emb, [0.25, 0.5, -0.75])
                self.assertEqual(seen["config"]["model"], model_fp)
                self.assertEqual(seen["config"]["num_threads"], 4)
                self.assertFalse(seen["config"]["debug"])
                self.assertEqual(seen["config"]["provider"], "cpu")
                self.assertTrue(seen["validated"])
                self.assertTrue(fake_ext.streams[0].finished)
                self.assertTrue(spk.health_fields()["speaker_loaded"])


class TestVoiceUnlockEndpoint(unittest.TestCase):
    def setUp(self):
        self.srv = _load_stt_server_module()
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)
        self.log_file = os.path.join(self.tmp.name, "models.log")

    def tearDown(self):
        self.tmp.cleanup()

    def _start_transducer_server(
        self,
        *,
        auth_token="",
        stt_text="Silver, Falcon!  Rises?",
        embedding=None,
        with_speaker=True,
        speaker_model_path="",
        idle_unload_s=0.0,
        keep_primary_resident=None,
        two_pass=False,
        barrier=None,
        use_unix=False,
    ):
        rec = _FakeOnlineRecognizer(text=stt_text, barrier=barrier)
        punct_calls = {"n": 0}
        final_rec = _FakeOfflineRecognizer() if two_pass else None
        spk_ext = _FakeSpeakerExtractor(embedding=embedding or [0.5, -0.5, 0.25, 0.75], barrier=barrier)
        load_counts = {"stt": 0, "speaker": 0}

        def rec_factory(_st):
            load_counts["stt"] += 1
            return rec, {
                "name": "fake-kroko",
                "supports_hotwords": True,
                "token_set": {"\u2581Silver", "\u2581Falcon"},
                "has_lower": True,
            }

        def punct_factory(_st):
            def _punct(text):
                punct_calls["n"] += 1
                return text.upper() + "!!!"
            return _punct

        def spk_factory(_sp):
            load_counts["speaker"] += 1
            return spk_ext

        state = self.srv._TransducerState(
            model_dir="/fake/kroko",
            speaker_model=speaker_model_path,
            auth_token=auth_token,
            idle_unload_s=idle_unload_s,
            poll_interval_s=0.03,
            keep_primary_resident=keep_primary_resident,
            log_file=self.log_file,
            recognizer_factory=rec_factory,
            punct_factory=punct_factory,
            final_recognizer_factory=(lambda _st: final_rec) if two_pass else None,
            speaker_factory=spk_factory if with_speaker else None,
        )
        state.start(eager=False)
        state.load(reason="test")
        if use_unix:
            sock_fp = os.path.join(self.tmp.name, "stt.sock")
            httpd = self.srv._ThreadingUnixHTTPServer(sock_fp, self.srv._make_transducer_handler(state))
            target = sock_fp
        else:
            httpd = self.srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), self.srv._make_transducer_handler(state))
            target = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
        th.start()
        return state, httpd, target, rec, spk_ext, punct_calls, final_rec, load_counts

    def test_extract_raw_pcm_wav_and_multipart_bypass_punct_hotwords_and_two_pass(self):
        state, httpd, port, rec, spk_ext, punct_calls, final_rec, load_counts = self._start_transducer_server(
            stt_text="Silver, Falcon!  Rises?",
            embedding=[0.125, -0.25, 0.5, 0.75],
            two_pass=True,
            speaker_model_path="/fake/wespeaker_en_voxceleb_resnet34_LM.onnx",
        )
        try:
            # Speaker starts lazy (ready=True, loaded=False) before any unlock/warmup call.
            code_h, h0 = _http_get(port, "/health")
            self.assertEqual(code_h, 200)
            self.assertTrue(h0["speaker_ready"])
            self.assertFalse(h0["speaker_loaded"])
            self.assertEqual(h0["speaker_model"], "wespeaker_en_voxceleb_resnet34_LM.onnx")
            self.assertEqual(load_counts["speaker"], 0)

            pcm = _make_tone_pcm(0.8, amp=7000)

            # 1. Raw PCM (`audio/pcm`) via primary `/voice/extract` and alias `/unlock/extract`
            code0, r0 = _http_post(port, "/voice/extract", pcm, headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code0, 200)
            self.assertTrue(r0["ok"])
            self.assertEqual(r0["transcript"], "silver falcon rises")
            self.assertEqual(r0["embedding"], [0.125, -0.25, 0.5, 0.75])

            code1, r1 = _http_post(port, "/unlock/extract", pcm, headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code1, 200)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["transcript"], "silver falcon rises")
            self.assertEqual(r1["embedding"], [0.125, -0.25, 0.5, 0.75])
            self.assertEqual(r1["dim"], 4)
            self.assertEqual(r1["duration_ms"], 800)
            self.assertGreaterEqual(r1["speech_ms"], 750)
            self.assertIsInstance(r1["elapsed_ms"], int)
            self.assertGreaterEqual(r1["elapsed_ms"], 0)

            # 2. Raw PCM (`application/octet-stream`)
            code2, r2 = _http_post(port, "/unlock/extract", pcm, headers={"Content-Type": "application/octet-stream"})
            self.assertEqual(code2, 200)
            self.assertEqual(r2["transcript"], "silver falcon rises")

            # 3. Direct WAV (`audio/wav`)
            wav_bytes = _pcm_to_wav(pcm, sr=16000)
            code3, r3 = _http_post(port, "/unlock/extract", wav_bytes, headers={"Content-Type": "audio/wav"})
            self.assertEqual(code3, 200)
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["transcript"], "silver falcon rises")
            self.assertEqual(r3["dim"], 4)

            # 4. Multipart form-data with `file`
            m_ctype, m_body = _build_multipart(wav_bytes, filename="clip.wav")
            code4, r4 = _http_post(port, "/unlock/extract", m_body, headers={"Content-Type": m_ctype})
            self.assertEqual(code4, 200)
            self.assertTrue(r4["ok"])
            self.assertEqual(r4["transcript"], "silver falcon rises")

            # Hard invariants: OnlinePunct, hotwords, and 2-pass finalizer were NEVER invoked!
            self.assertEqual(punct_calls["n"], 0, "Unlock STT must bypass OnlinePunct")
            self.assertEqual(final_rec.calls, 0, "Unlock STT must bypass 2-pass finalizer")
            self.assertEqual(len(rec.created_streams), 5)
            for st in rec.created_streams:
                self.assertIsNone(st.hotwords, "Unlock STT must bypass [vocabulary] hotwords")

            # Speaker model loaded once lazily and stayed cached.
            self.assertEqual(load_counts["speaker"], 1)
            self.assertEqual(spk_ext.calls, 5)
            _, h1 = _http_get(port, "/health")
            self.assertTrue(h1["speaker_loaded"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_parallel_stt_and_speaker_extraction_runs_concurrently(self):
        # Barrier(2) only releases when BOTH STT decode and Speaker compute are inside concurrently.
        barrier = threading.Barrier(2)
        state, httpd, port, _, _, _, _, _ = self._start_transducer_server(
            stt_text="parallel test phrase",
            barrier=barrier,
        )
        try:
            pcm = _make_tone_pcm(0.6)
            code, res = _http_post(port, "/unlock/extract", pcm, headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code, 200)
            self.assertTrue(res["ok"])
            self.assertEqual(res["transcript"], "parallel test phrase")
            self.assertEqual(res["dim"], 4)
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_silence_empty_and_invalid_wav_handling(self):
        state, httpd, port, rec, spk_ext, _, _, _ = self._start_transducer_server()
        try:
            # 1. Empty body -> HTTP 400
            code_empty, r_empty = _http_post(port, "/unlock/extract", b"", headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code_empty, 400)
            self.assertFalse(r_empty["ok"])
            self.assertIn("empty", r_empty["error"].lower())

            # 2. Malformed WAV -> HTTP 400
            code_bad, r_bad = _http_post(port, "/unlock/extract", b"not-a-wav", headers={"Content-Type": "audio/wav"})
            self.assertEqual(code_bad, 400)
            self.assertFalse(r_bad["ok"])

            # 3. Stereo WAV rejected cleanly -> HTTP 400
            stereo_wav = _pcm_to_wav(_make_tone_pcm(0.4), sr=16000, channels=2, sampwidth=2)
            code_st, r_st = _http_post(port, "/unlock/extract", stereo_wav, headers={"Content-Type": "audio/wav"})
            self.assertEqual(code_st, 400)
            self.assertFalse(r_st["ok"])

            # 4. Pure silence -> clean 200 flagged silence with speech_ms=0, no STT/speaker crash or calls
            sil_pcm = _make_silence_pcm(1.0, amp=0)
            code_sil, r_sil = _http_post(port, "/unlock/extract", sil_pcm, headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code_sil, 200)
            self.assertTrue(r_sil["ok"])
            self.assertTrue(r_sil["silence"])
            self.assertEqual(r_sil["duration_ms"], 1000)
            self.assertEqual(r_sil["speech_ms"], 0)
            self.assertEqual(r_sil["transcript"], "")
            self.assertEqual(r_sil["embedding"], [])
            self.assertEqual(r_sil["dim"], 0)
            self.assertEqual(len(rec.created_streams), 0)
            self.assertEqual(spk_ext.calls, 0)
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_missing_speaker_model_returns_503_and_health_reports_not_ready(self):
        state, httpd, port, _, _, _, _, _ = self._start_transducer_server(
            with_speaker=False,
            speaker_model_path="",
        )
        try:
            code_h, h = _http_get(port, "/health")
            self.assertEqual(code_h, 200)
            self.assertFalse(h["speaker_ready"])
            self.assertFalse(h["speaker_loaded"])
            self.assertEqual(h["speaker_model"], "")

            code, res = _http_post(port, "/unlock/extract", _make_tone_pcm(0.6), headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code, 503)
            self.assertFalse(res["ok"])
            self.assertIn("speaker model", res["error"].lower())
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_bearer_auth_and_unix_socket_and_non_local_rejection(self):
        tok = "unlock-bearer-secret-999"
        # 1. TCP localhost bearer auth
        state, httpd, port, _, _, _, _, _ = self._start_transducer_server(auth_token=tok)
        try:
            pcm = _make_tone_pcm(0.5)
            c_no, r_no = _http_post(port, "/unlock/extract", pcm, headers={"Content-Type": "audio/pcm"})
            self.assertEqual(c_no, 401)
            self.assertFalse(r_no["ok"])

            c_bad, r_bad = _http_post(
                port, "/unlock/extract", pcm,
                headers={"Content-Type": "audio/pcm", "Authorization": "Bearer wrong-token"},
            )
            self.assertEqual(c_bad, 401)
            self.assertFalse(r_bad["ok"])

            c_ok, r_ok = _http_post(
                port, "/unlock/extract", pcm,
                headers={"Content-Type": "audio/pcm", "Authorization": f"Bearer {tok}"},
            )
            self.assertEqual(c_ok, 200)
            self.assertTrue(r_ok["ok"])
            self.assertEqual(r_ok["dim"], 4)
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

        # 2. Private Unix socket with bearer auth
        state_u, httpd_u, sock_fp, _, _, _, _, _ = self._start_transducer_server(auth_token=tok, use_unix=True)
        try:
            code_u_bad, _ = fogg._unix_http_request(
                sock_fp, "POST", "/unlock/extract", body=_make_tone_pcm(0.5),
                headers={"Content-Type": "audio/pcm"}, timeout=3.0, token="bad",
            )
            self.assertEqual(code_u_bad, 401)

            code_u_ok, raw_u_ok = fogg._unix_http_request(
                sock_fp, "POST", "/unlock/extract", body=_make_tone_pcm(0.5),
                headers={"Content-Type": "audio/pcm"}, timeout=3.0, token=tok,
            )
            self.assertEqual(code_u_ok, 200)
            data_u = json.loads(raw_u_ok.decode("utf-8"))
            self.assertTrue(data_u["ok"])
            self.assertEqual(data_u["transcript"], "silver falcon rises")
        finally:
            httpd_u.shutdown()
            httpd_u.server_close()
            state_u.stop()

    def test_no_transcript_leakage_in_logs_and_pcm_buffer_zeroed(self):
        secret_phrase = "SuperSecretPurpleOctopus42"
        state, httpd, port, _, _, _, _, _ = self._start_transducer_server(stt_text=secret_phrase)
        captured_logs = []

        class _CaptureHandler(logging.Handler):
            def emit(self, record):
                captured_logs.append(self.format(record))

        cap = _CaptureHandler()
        self.srv.log.addHandler(cap)
        try:
            # HTTP path: warmup + extract
            _http_post(port, "/warmup", b"")
            code, res = _http_post(port, "/unlock/extract", _make_tone_pcm(0.6), headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code, 200)
            self.assertEqual(res["transcript"], "supersecretpurpleoctopus42")

            # Direct state call: verify mutable bytearray is wiped/cleared in-place
            pcm_buf = bytearray(_make_tone_pcm(0.5))
            self.assertTrue(any(b != 0 for b in pcm_buf))
            res2 = state.unlock_extract(pcm_buf, sample_rate=16000)
            self.assertEqual(res2["transcript"], "supersecretpurpleoctopus42")
            self.assertEqual(len(pcm_buf), 0)

            # Verify zero leakage in models.log and logger output
            log_text = ""
            if os.path.isfile(self.log_file):
                with open(self.log_file, encoding="utf-8") as fh:
                    log_text = fh.read()
            combined = (log_text + "\n" + "\n".join(captured_logs)).lower()
            self.assertNotIn("supersecretpurpleoctopus42", combined)
            self.assertNotIn("purpleoctopus", combined)
        finally:
            self.srv.log.removeHandler(cap)
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_warmup_and_idle_unload_lifecycle_for_speaker_extractor(self):
        # 1. CPU-resident mode: /warmup loads speaker, idle timeout unloads speaker while keeping Kroko hot.
        state, httpd, port, _, _, _, _, load_counts = self._start_transducer_server(
            idle_unload_s=0.14,
            keep_primary_resident=True,
        )
        try:
            self.assertFalse(state.health()["speaker_loaded"])
            code_w, _ = _http_post(port, "/warmup", b"")
            self.assertEqual(code_w, 200)

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not state.health()["speaker_loaded"]:
                time.sleep(0.02)
            self.assertTrue(state.health()["speaker_loaded"])
            self.assertEqual(load_counts["speaker"], 1)

            # Wait for idle unload -> speaker unloads while CPU Kroko stays resident.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and state.health()["speaker_loaded"]:
                time.sleep(0.02)
            h_idle = state.health()
            self.assertFalse(h_idle["speaker_loaded"])
            self.assertTrue(h_idle["speaker_ready"])
            self.assertTrue(h_idle["loaded"], "CPU Kroko stays resident")

            # Next /unlock/extract reloads speaker transparently.
            code_e, res_e = _http_post(port, "/unlock/extract", _make_tone_pcm(0.5), headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code_e, 200)
            self.assertTrue(res_e["ok"])
            self.assertEqual(load_counts["speaker"], 2)
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

        # 2. Non-resident mode: idle timeout unloads BOTH STT and speaker together.
        state2, httpd2, port2, _, _, _, _, _ = self._start_transducer_server(
            idle_unload_s=0.14,
            keep_primary_resident=False,
        )
        try:
            _http_post(port2, "/warmup", b"")
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not state2.health()["speaker_loaded"]:
                time.sleep(0.02)
            self.assertTrue(state2.health()["speaker_loaded"])

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                h = state2.health()
                if h["state"] == "standby" and not h["speaker_loaded"]:
                    break
                time.sleep(0.02)
            h2 = state2.health()
            self.assertFalse(h2["loaded"])
            self.assertFalse(h2["speaker_loaded"])
            self.assertEqual(h2["state"], "standby")
        finally:
            httpd2.shutdown()
            httpd2.server_close()
            state2.stop()

    def test_faster_whisper_state_unlock_extract_and_health(self):
        fake_spk = _FakeSpeakerExtractor(embedding=[0.4, 0.3, -0.2])

        class _FakeWhisper:
            def __init__(self):
                self.seen_kwargs = []

            def transcribe(self, audio, **kwargs):
                self.seen_kwargs.append(kwargs)
                return [types.SimpleNamespace(text="Quiet, Harbor!")], None

        fw = _FakeWhisper()
        state = self.srv._STTState(
            "base.en", "cpu", "int8", self.tmp.name, 2,
            auth_token="fw-tok",
            speaker_model="/fake/wespeaker_en_voxceleb_resnet34_LM.onnx",
            speaker_factory=lambda _sp: fake_spk,
        )
        state.model = fw
        state.ready = True
        httpd = self.srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), self.srv._make_handler(state))
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()
        try:
            c_h, h = _http_get(port, "/health", headers={"Authorization": "Bearer fw-tok"})
            self.assertEqual(c_h, 200)
            self.assertTrue(h["speaker_ready"])
            self.assertFalse(h["speaker_loaded"])

            c_u, r_u = _http_post(
                port, "/unlock/extract", _make_tone_pcm(0.5),
                headers={"Content-Type": "audio/pcm", "Authorization": "Bearer fw-tok"},
            )
            self.assertEqual(c_u, 200)
            self.assertTrue(r_u["ok"])
            self.assertEqual(r_u["transcript"], "quiet harbor")
            self.assertEqual(r_u["embedding"], [0.4, 0.3, -0.2])
            self.assertNotIn("initial_prompt", fw.seen_kwargs[0])
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()


class TestSpeakerModelDiscoveryAndSpawn(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.chmod(self.tmp.name, 0o700)

    def tearDown(self):
        self.tmp.cleanup()

    def _valid_onnx_bytes(self, size: int = 1_050_000) -> bytes:
        hdr = b"\x08\x07\x12\x07pytorch\x1a\x052.0.0"
        return hdr + (b"\x00" * max(0, size - len(hdr)))

    def test_speaker_model_path_default_env_and_config_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FOGG_MODELS_DIR", None)
            with mock.patch.object(fogg, "DATA_DIR", self.tmp.name):
                p_def = fogg.speaker_model_path({})
                self.assertTrue(
                    p_def.endswith(os.path.join("models", "sherpa-onnx", "speaker", "wespeaker_en_voxceleb_resnet34_LM.onnx"))
                )

            # FOGG_MODELS_DIR override
            env_dir = os.path.join(self.tmp.name, "custom-models")
            with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": env_dir}):
                p_env = fogg.speaker_model_path({})
                self.assertEqual(
                    p_env,
                    os.path.join(env_dir, "sherpa-onnx", "speaker", "wespeaker_en_voxceleb_resnet34_LM.onnx"),
                )

            # Explicit config override
            explicit = os.path.join(self.tmp.name, "my_speaker.onnx")
            self.assertEqual(fogg.speaker_model_path({"subtitles": {"speaker_model": explicit}}), explicit)

    def test_ensure_speaker_model_download_atomic_and_sanity_checks(self):
        env_dir = os.path.join(self.tmp.name, "models")
        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": env_dir}):
            expected = fogg.speaker_model_path({})
            # Missing + download=False -> ""
            self.assertEqual(fogg.ensure_speaker_model({}, download=False), "")

            # Download invalid HTML error page -> rejected, nothing left at destination
            def _fake_bad_html(url, dest, **kwargs):
                self.assertEqual(
                    url,
                    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
                    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx",
                )
                self.assertEqual(kwargs.get("sha256"), fogg.SPEAKER_MODEL_SHA256)
                self.assertEqual(len(fogg.SPEAKER_MODEL_SHA256), 64)
                with open(dest, "wb") as fh:
                    fh.write(b"<!DOCTYPE html><html>404</html>" + b" " * 1_100_000)

            with mock.patch.object(fogg, "_download_file", side_effect=_fake_bad_html):
                with self.assertRaises(fogg.Problem):
                    fogg.ensure_speaker_model({}, download=True)
            self.assertFalse(os.path.exists(expected))

            # SHA-256 verification failure bubbles cleanly and leaves no temp/dest file
            def _fake_bad_sha(url, dest, **kwargs):
                self.assertEqual(kwargs.get("sha256"), fogg.SPEAKER_MODEL_SHA256)
                raise fogg.Problem("Checksum mismatch")

            with mock.patch.object(fogg, "_download_file", side_effect=_fake_bad_sha):
                with self.assertRaises(fogg.Problem):
                    fogg.ensure_speaker_model({}, download=True)
            self.assertFalse(os.path.exists(expected))

            # Download truncated small file -> rejected, nothing left at destination
            def _fake_too_small(url, dest, **kwargs):
                self.assertEqual(kwargs.get("sha256"), fogg.SPEAKER_MODEL_SHA256)
                with open(dest, "wb") as fh:
                    fh.write(b"\x08\x07\x12\x04onnx" + b"\x00" * 512)

            with mock.patch.object(fogg, "_download_file", side_effect=_fake_too_small):
                with self.assertRaises(fogg.Problem):
                    fogg.ensure_speaker_model({}, download=True)
            self.assertFalse(os.path.exists(expected))

            # Download valid ONNX -> atomically placed and validated
            dl_calls = {"n": 0}

            def _fake_valid_dl(url, dest, **kwargs):
                dl_calls["n"] += 1
                self.assertEqual(kwargs.get("sha256"), fogg.SPEAKER_MODEL_SHA256)
                with open(dest, "wb") as fh:
                    fh.write(self._valid_onnx_bytes())

            with mock.patch.object(fogg, "_download_file", side_effect=_fake_valid_dl):
                got = fogg.ensure_speaker_model({}, download=True)
                self.assertEqual(got, expected)
                self.assertTrue(os.path.isfile(expected))
                # Second call reuses existing validated file without re-downloading
                got2 = fogg.ensure_speaker_model({}, download=True)
                self.assertEqual(got2, expected)
                self.assertEqual(dl_calls["n"], 1)
                self.assertEqual(fogg.ensure_speaker_model({}, download=False), expected)

            # Symlink at target path fails closed
            os.unlink(expected)
            real_other = os.path.join(self.tmp.name, "other.onnx")
            with open(real_other, "wb") as fh:
                fh.write(self._valid_onnx_bytes())
            os.symlink(real_other, expected)
            self.assertEqual(fogg.ensure_speaker_model({}, download=False), "")
            with self.assertRaises(fogg.Problem):
                fogg.ensure_speaker_model({}, download=True)

    def test_stt_server_argv_passes_speaker_model_only_when_present(self):
        py_fake = os.path.join(self.tmp.name, "python")
        open(py_fake, "w").close()
        kdir = os.path.join(self.tmp.name, "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06")
        os.makedirs(kdir)
        for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
            open(os.path.join(kdir, name), "wb").close()

        models_dir = os.path.join(self.tmp.name, "models")
        cfg = {
            "subtitles": {
                "backend": "transducer",
                "transducer_model": kdir,
                "transducer_punct_model": "off",
                "transducer_final_model": "off",
                "host": "127.0.0.1",
                "port": 8179,
            }
        }
        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": models_dir}), \
             mock.patch.object(fogg, "stt_transducer_python", return_value=py_fake):
            # Missing on disk -> omitted, startup not blocked
            argv_missing, _ = fogg._stt_server_argv(cfg)
            self.assertNotIn("--speaker-model", argv_missing)

            # Present on disk -> passed to stt_server.py
            spk_fp = fogg.speaker_model_path(cfg)
            os.makedirs(os.path.dirname(spk_fp), exist_ok=True)
            with open(spk_fp, "wb") as fh:
                fh.write(self._valid_onnx_bytes(64))
            argv_present, _ = fogg._stt_server_argv(cfg)
            self.assertIn("--speaker-model", argv_present)
            self.assertEqual(argv_present[argv_present.index("--speaker-model") + 1], spk_fp)

    def test_start_transducer_stt_passes_speaker_model_when_on_disk(self):
        py_fake = os.path.join(self.tmp.name, "python")
        open(py_fake, "w").close()
        kdir = os.path.join(self.tmp.name, "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06")
        os.makedirs(kdir)
        for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
            open(os.path.join(kdir, name), "wb").close()
        run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(run_dir, mode=0o700)
        models_dir = os.path.join(self.tmp.name, "models")
        cfg = {
            "subtitles": {
                "backend": "transducer",
                "transducer_model": kdir,
                "transducer_punct_model": "off",
                "transducer_final_model": "off",
            }
        }
        seen_argvs = []

        class _FakeProc:
            def poll(self):
                return None

        def _fake_popen(argv, **kwargs):
            seen_argvs.append(list(argv))
            return _FakeProc()

        healthy_seq = iter([False, False, True, False, False, True])

        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": models_dir}), \
             mock.patch.object(fogg, "RUN", run_dir), \
             mock.patch.object(fogg, "stt_transducer_installed", return_value=True), \
             mock.patch.object(fogg, "stt_transducer_python", return_value=py_fake), \
             mock.patch.object(fogg, "_stt_transducer_healthy", side_effect=lambda *a, **kw: next(healthy_seq)), \
             mock.patch("subprocess.Popen", side_effect=_fake_popen):
            fogg.start_transducer_stt(cfg, wait_s=5.0)
            self.assertEqual(len(seen_argvs), 1)
            self.assertNotIn("--speaker-model", seen_argvs[0])

            spk_fp = fogg.speaker_model_path(cfg)
            os.makedirs(os.path.dirname(spk_fp), exist_ok=True)
            with open(spk_fp, "wb") as fh:
                fh.write(self._valid_onnx_bytes(64))
            fogg.start_transducer_stt(cfg, wait_s=5.0)
            self.assertEqual(len(seen_argvs), 2)
            self.assertIn("--speaker-model", seen_argvs[1])
            self.assertEqual(seen_argvs[1][seen_argvs[1].index("--speaker-model") + 1], spk_fp)

    def test_auto_discover_speaker_model_picks_up_model_added_after_startup(self):
        srv = _load_stt_server_module()
        models_dir = os.path.join(self.tmp.name, "models")
        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": models_dir}):
            os.environ.pop("FOGG_SPEAKER_MODEL", None)
            spk = srv._SpeakerExtractor("", auto_discover=True)
            self.assertEqual(spk.resolve_path(), "")
            self.assertFalse(spk.health_fields()["speaker_ready"])

            # Model downloaded after startup -> discovered automatically on demand!
            dest = os.path.join(models_dir, "sherpa-onnx", "speaker", "wespeaker_en_voxceleb_resnet34_LM.onnx")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "wb") as fh:
                fh.write(self._valid_onnx_bytes(64))
            self.assertEqual(spk.resolve_path(), dest)
            with mock.patch.object(srv, "sherpa_onnx", object()):
                h = spk.health_fields()
                self.assertTrue(h["speaker_ready"])
                self.assertFalse(h["speaker_loaded"])
                self.assertEqual(h["speaker_model"], "wespeaker_en_voxceleb_resnet34_LM.onnx")

    def test_non_local_client_rejected_with_403_on_unlock_extract(self):
        srv = _load_stt_server_module()
        state = srv._TransducerState(
            model_dir="/fake/kroko",
            recognizer_factory=lambda _st: (_FakeOnlineRecognizer(), {"name": "fake-kroko"}),
            speaker_factory=lambda _sp: _FakeSpeakerExtractor(),
        )
        state.start(eager=False)
        state.load(reason="test")
        base_cls = srv._make_transducer_handler(state)

        class _RemoteSpoofHandler(base_cls):
            def setup(self):
                super().setup()
                self.client_address = ("203.0.113.10", 54321)

        httpd = srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), _RemoteSpoofHandler)
        port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()
        try:
            code, res = _http_post(port, "/unlock/extract", _make_tone_pcm(0.5), headers={"Content-Type": "audio/pcm"})
            self.assertEqual(code, 403)
            self.assertFalse(res["ok"])
            self.assertIn("localhost", res["error"].lower())
        finally:
            httpd.shutdown()
            httpd.server_close()
            state.stop()

    def test_unix_health_info_preserves_speaker_fields(self):
        srv = _load_stt_server_module()
        run_dir = os.path.join(self.tmp.name, "run")
        os.makedirs(run_dir, mode=0o700)
        tok = "unix-health-speaker-tok"
        spk_ext = _FakeSpeakerExtractor()
        state = srv._TransducerState(
            model_dir="/fake/kroko",
            speaker_model="/fake/wespeaker_en_voxceleb_resnet34_LM.onnx",
            auth_token=tok,
            recognizer_factory=lambda _st: (_FakeOnlineRecognizer(), {"name": "fake-kroko"}),
            speaker_factory=lambda _sp: spk_ext,
        )
        state.start(eager=False)
        state.load(reason="test")
        with mock.patch.object(fogg, "RUN", run_dir):
            sock_fp = fogg._stt_transducer_socket_path()
            fogg._write_stt_token(tok, token_path=fogg._stt_transducer_token_path())
            httpd = srv._ThreadingUnixHTTPServer(sock_fp, srv._make_transducer_handler(state))
            th = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True)
            th.start()
            try:
                info0 = fogg._stt_transducer_health_info(timeout=2.0)
                self.assertIsNotNone(info0)
                self.assertTrue(info0["speaker_ready"])
                self.assertFalse(info0["speaker_loaded"])
                self.assertFalse(info0["speaker_warming"])
                self.assertEqual(info0["speaker_model"], "wespeaker_en_voxceleb_resnet34_LM.onnx")

                # Warm speaker and confirm speaker_loaded transitions to True via _stt_unix_health_info
                state.trigger_warmup(reason="warmup")
                deadline = time.monotonic() + 2.0
                info1 = info0
                while time.monotonic() < deadline:
                    info1 = fogg._stt_transducer_health_info(timeout=2.0)
                    if info1 and info1["speaker_loaded"]:
                        break
                    time.sleep(0.02)
                self.assertTrue(info1["speaker_loaded"])
                self.assertTrue(info1["speaker_ready"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                state.stop()

    def test_symlink_speaker_model_rejected_in_spawn_discovery_and_server(self):
        srv = _load_stt_server_module()
        real_onnx = os.path.join(self.tmp.name, "real_model.onnx")
        with open(real_onnx, "wb") as fh:
            fh.write(self._valid_onnx_bytes(64))

        models_dir = os.path.join(self.tmp.name, "models")
        sym_spk = os.path.join(models_dir, "sherpa-onnx", "speaker", "wespeaker_en_voxceleb_resnet34_LM.onnx")
        os.makedirs(os.path.dirname(sym_spk), exist_ok=True)
        os.symlink(real_onnx, sym_spk)

        py_fake = os.path.join(self.tmp.name, "python")
        open(py_fake, "w").close()
        kdir = os.path.join(self.tmp.name, "sherpa-onnx-streaming-zipformer-en-kroko-2025-08-06")
        os.makedirs(kdir)
        for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt"):
            open(os.path.join(kdir, name), "wb").close()

        cfg = {
            "subtitles": {
                "backend": "transducer",
                "transducer_model": kdir,
                "transducer_punct_model": "off",
                "transducer_final_model": "off",
            }
        }
        # 1. Spawn argv must NOT pass symlinked speaker model
        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": models_dir}), \
             mock.patch.object(fogg, "stt_transducer_python", return_value=py_fake):
            argv, _ = fogg._stt_server_argv(cfg)
            self.assertNotIn("--speaker-model", argv)

        # 2. stt_server discovery & _SpeakerExtractor must reject symlinks
        with mock.patch.dict(os.environ, {"FOGG_MODELS_DIR": models_dir}), \
             mock.patch.object(srv, "sherpa_onnx", object()):
            os.environ.pop("FOGG_SPEAKER_MODEL", None)
            self.assertEqual(srv._discover_default_speaker_model(), "")
            spk_explicit = srv._SpeakerExtractor(sym_spk)
            self.assertFalse(spk_explicit.is_configured())
            self.assertFalse(spk_explicit.health_fields()["speaker_ready"])
            with self.assertRaises(LookupError):
                spk_explicit.ensure_loaded(reason="test")
            with self.assertRaises(LookupError):
                spk_explicit._build_default_extractor(sym_spk)

            # 3. /unlock/extract with symlinked --speaker-model fails closed with 503
            state = srv._TransducerState(
                model_dir="/fake/kroko",
                speaker_model=sym_spk,
                recognizer_factory=lambda _st: (_FakeOnlineRecognizer(), {"name": "fake-kroko"}),
            )
            state.start(eager=False)
            state.load(reason="test")
            httpd = srv._ReusableThreadingHTTPServer(("127.0.0.1", 0), srv._make_transducer_handler(state))
            port = httpd.server_address[1]
            threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.03}, daemon=True).start()
            try:
                code, res = _http_post(port, "/unlock/extract", _make_tone_pcm(0.5), headers={"Content-Type": "audio/pcm"})
                self.assertEqual(code, 503)
                self.assertFalse(res["ok"])
                self.assertIn("symlink", res["error"].lower())
            finally:
                httpd.shutdown()
                httpd.server_close()
                state.stop()


if __name__ == "__main__":
    unittest.main()
