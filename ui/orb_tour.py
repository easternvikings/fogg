#!/usr/bin/env python3
"""Interactive orb-guided voice walkthrough for Fogg.

Instead of opening a separate desktop window, the Fogg Spark orb rises on screen
and walks the user through push-to-talk, hands-free latch, plain dictation,
quick-mute, and voice customization using spoken prompts, live captions, and a
live Kokoro installation progress bar when TTS is installing in the background.

While Kokoro is still downloading the tour opens with a soundcheck instead: a
recorded opening line ("Prep your gear for a soundcheck."), a microphone test, and
a speaker test ("You are good.") on the orb's bubble to click and test, the arrow
moving from one to the other as each is confirmed to work.
"""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import sys
import threading
import time
from typing import Any

HERE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ui import FOGG_BIN, load_fogg, run_bg  # noqa: E402
from ui.onboarding import (  # noqa: E402
    _launch_init_terminal,
    detect_hyprland_dictate_key,
    detect_hyprland_talk_key,
)
from ui.onboarding_wizard import (  # noqa: E402
    SOUNDCHECK_LISTENING_PROMPT,
    SOUNDCHECK_PROMPT,
    SOUNDCHECK_SPEAKER_PROMPT,
    LogTail,
    OrbTourGuide,
    WizardIPC,
    normalize_entry,
)

STEP_HOLD_MS = 120_000
KEEPALIVE_S = 75.0
IDLE_TIMEOUT_S = 300.0
POLL_S = 0.12

# The soundcheck's spoken lines are recordings: the local voice is still downloading.
SOUNDCHECK_CLIP = os.path.join(HERE, "assets", "sounds", "soundcheck.wav")
SOUNDCHECK_SPEAKER_CLIP = os.path.join(HERE, "assets", "sounds", "soundcheck_speaker.wav")
MIC_TEST_S = 6.0            # how long a microphone test waits for a voice
MIC_LINGER_S = 0.6          # and how long it goes on listening once it has heard one
MIC_FRAME_BYTES = 640 * 2   # 40 ms of 16 kHz 16-bit mono
GEAR_SETTLE_S = 0.9         # both lit, before the tour moves on


def _format_voice_progress_payload(
    vp: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build the SparkOverlay `progress` payload from `read_voice_install_progress()`.

    Once Kokoro installation finishes (inactive, ready/error, or 100%), the progress
    bar disappears immediately instead of lingering under the onboarding prompt.
    """
    data = vp if isinstance(vp, dict) else {}
    stage = str(data.get("stage") or "").strip().lower()
    raw_pct = int(data.get("percent") or 0)
    if data.get("active") and stage not in ("ready", "error") and raw_pct < 100:
        pct = max(2, min(99, raw_pct or 2))
        stage_lbl = str(data.get("label") or "Installing local Kokoro voice…").strip()
        detail = str(data.get("detail") or "").strip()
        if stage_lbl.lower().startswith("installing local kokoro"):
            text = stage_lbl
        elif stage_lbl:
            text = f"Kokoro voice · {stage_lbl}"
        else:
            text = "Installing local Kokoro voice…"
        if detail and detail.lower() not in text.lower():
            text = f"{text.rstrip('…')} · {detail}"
        if len(text) > 72:
            text = text[:71].rstrip() + "…"
        return {
            "visible": True,
            "value": round(pct / 100.0, 3),
            "label": text,
            "done": False,
        }
    return {"visible": False}


def _detect_tour_keys(fogg_mod) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if hasattr(fogg_mod, "resolve_primary_keys"):
        info = fogg_mod.resolve_primary_keys()
        talk_parts = tuple(info.get("talk_parts") or ())
        dict_parts = tuple(info.get("dictate_parts") or ())
        if info.get("talk_bound") and info.get("dictate_bound") and talk_parts and dict_parts:
            return talk_parts, dict_parts
        talk = talk_parts if info.get("talk_bound") else (detect_hyprland_talk_key() or ("Right Alt",))
        dictate = dict_parts if info.get("dictate_bound") else (detect_hyprland_dictate_key() or ("Left Alt",))
        return talk or ("Right Alt",), dictate or ("Left Alt",)
    talk = detect_hyprland_talk_key() or ("Right Alt",)
    dictate = detect_hyprland_dictate_key() or ("Left Alt",)
    return talk, dictate


def _is_fogg_busy(fogg_mod) -> bool:
    if fogg_mod.read("recording") or fogg_mod.read("stage") or fogg_mod.read("awake"):
        return True
    if (
        fogg_mod.read("followup")
        or fogg_mod.read("followup_handoff.json")
        or fogg_mod.read("reply_listen")
        or fogg_mod.read("reply_handoff.json")
    ):
        return True
    if fogg_mod.speaking_now() and fogg_mod.speaking_kind() != "tour":
        return True
    if fogg_mod.voxtype_state() not in ("", "idle"):
        return True
    return False


def _voice_ready_fast(fogg_mod, cfg: dict[str, Any]) -> bool:
    if not fogg_mod.voice_enabled(cfg):
        return False
    vs = fogg_mod.voice_settings(cfg)
    if vs.get("url"):
        info = fogg_mod.voice_health(cfg, timeout=0.35)
        return bool(info and info.get("ready"))
    return bool(vs.get("command"))


def _soundcheck_wanted(fogg_mod, snap: dict[str, Any], voice_ready: bool) -> bool:
    """The tour opens with the soundcheck while the local voice is still being downloaded."""
    if voice_ready:
        return False
    if snap.get("voice_installing"):
        return True
    return bool(_format_voice_progress_payload(fogg_mod.read_voice_install_progress()).get("visible"))


class _VoiceGate:
    """Tells a voice from the room it is in: enough frames well over the room's own level,
    which is learned as it goes (quick to fall to a quiet frame, slow to rise)."""

    def __init__(self, min_bar: float, need: int = 6) -> None:
        self.min_bar = float(min_bar)
        self.need = int(need)
        self.floor: float | None = None
        self.hits = 0

    def feed(self, level: float) -> bool:
        """Take one frame's level; true once a voice has been heard."""
        if self.floor is None:
            self.floor = level
        else:
            self.floor += (level - self.floor) * (0.25 if level < self.floor else 0.02)
        if level > max(self.floor * 3.0, self.min_bar):
            self.hits += 1
        return self.hits >= self.need


class _MicCheck:
    """One microphone test: listens for a few seconds, the orb moving with the level,
    and ends "ok" soon after a voice is heard, or "fail" when none was."""

    def __init__(self, fogg_mod) -> None:
        self.fogg = fogg_mod
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._outcome = ""

    @property
    def running(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    def start(self, cfg: dict[str, Any]) -> None:
        self.stop()
        self._stop.clear()
        self._outcome = ""
        self._thread = threading.Thread(target=self._run, args=(cfg,), name="fogg-orb-tour-mic", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)

    def take_outcome(self) -> str:
        """"ok" | "fail" | "stopped" for the test that last ended, once."""
        out, self._outcome = self._outcome, ""
        return out

    def _run(self, cfg: dict[str, Any]) -> None:
        import select
        import subprocess
        fogg = self.fogg
        outcome, proc, spark = "fail", None, None
        try:
            dev = fogg.best_mic_device(cfg)
            # The echo-cancelled source is far quieter than a bare microphone.
            gate = _VoiceGate(0.0006 if dev == fogg.AEC_SOURCE else 0.002)
            proc = subprocess.Popen(
                ["parec", f"--device={dev}", f"--rate={fogg.RATE}", "--channels=1", "--format=s16le",
                 "--raw", "--latency-msec=20", "--process-time-msec=20", "--client-name=fogg-soundcheck"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0,
            )
            spark = fogg.Spark()
            fd = proc.stdout.fileno()
            buf, last, heard_at = bytearray(), 0, 0.0
            deadline = time.monotonic() + MIC_TEST_S
            while not self._stop.is_set():
                now = time.monotonic()
                if now >= deadline or (heard_at and now - heard_at >= MIC_LINGER_S):
                    break
                # A microphone that gives nothing at all must not hold the test open.
                if not select.select([fd], [], [], 0.1)[0]:
                    continue
                data = os.read(fd, 4096)
                if not data:
                    break
                buf.extend(data)
                while len(buf) >= MIC_FRAME_BYTES:
                    frame = bytes(buf[:MIC_FRAME_BYTES])
                    del buf[:MIC_FRAME_BYTES]
                    plain, sharp, last = fogg.frame_levels(frame, last)
                    spark.send({"state": "level", "rms": round(plain, 5)})
                    if gate.feed(sharp) and not heard_at:
                        heard_at = time.monotonic()
            if self._stop.is_set():
                outcome = "stopped"
            elif heard_at:
                outcome = "ok"
        except (OSError, ValueError):
            outcome = "fail"
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if proc.stdout is not None:
                    proc.stdout.close()
            if spark is not None:
                spark.close()
            self._outcome = outcome


class _OrbSpeaker:
    """Non-blocking tour speaker that yields instantly on user barge-in or Skip/End."""

    def __init__(self, fogg_mod) -> None:
        self.fogg = fogg_mod
        self._lock = threading.Lock()
        self._stream: Any = None
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()
        self._clip_outcome = ""

    def take_clip_outcome(self) -> str:
        """"played" | "stopped" | "failed" for the recording that last ended, once."""
        out, self._clip_outcome = self._clip_outcome, ""
        return out

    def play_clip(
        self,
        cfg: dict[str, Any],
        clip: str,
        text: str,
        *,
        tour_meta: dict[str, Any],
        progress: dict[str, Any],
        hold_ms: int = STEP_HOLD_MS,
    ) -> bool:
        """Play a recorded line, the orb moving with it and `text` lighting up as it is said.
        False when there is nothing to play or Fogg has the floor."""
        self.stop()
        self._cancel.clear()
        self._clip_outcome = ""
        if _is_fogg_busy(self.fogg) or not os.path.isfile(clip):
            return False
        extra: dict[str, Any] = {"tour": tour_meta, "progress": progress}

        def _worker() -> None:
            outcome = "failed"
            try:
                rc = self.fogg.speak_wav(
                    cfg, clip, text=text, kind="tour",
                    extra_overlay=extra, end_hold_ms=hold_ms, stop=self._cancel.is_set,
                )
                outcome = "played" if rc == 0 else "stopped"
            except Exception:
                if self._cancel.is_set():
                    outcome = "stopped"
                elif not _is_fogg_busy(self.fogg):
                    # Nothing to play it with: the line is still shown.
                    self.fogg.overlay(
                        "speaking",
                        text=text,
                        kind="answer",
                        style=self.fogg.style_of(cfg),
                        hold=hold_ms,
                        **extra,
                    )
            finally:
                self._clip_outcome = outcome

        t = threading.Thread(target=_worker, name="fogg-orb-tour-clip", daemon=True)
        self._thread = t
        t.start()
        return True

    def is_speaking(self) -> bool:
        t = self._thread
        return bool(t is not None and t.is_alive())

    def stop(self) -> None:
        self._cancel.set()
        with self._lock:
            stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=0.6)

    def show_or_speak(
        self,
        cfg: dict[str, Any],
        text: str,
        *,
        header: str,
        tour_meta: dict[str, Any],
        progress: dict[str, Any],
        speak: bool = True,
        hold_ms: int = STEP_HOLD_MS,
        final_done: bool = False,
    ) -> bool:
        self.stop()
        self._cancel.clear()

        if _is_fogg_busy(self.fogg):
            return False

        extra: dict[str, Any] = {"tour": tour_meta, "progress": progress}
        can_speak = speak and _voice_ready_fast(self.fogg, cfg) and self.fogg.voice_is_streaming(cfg)

        if not can_speak:
            state = "done" if final_done else "speaking"
            self.fogg.overlay(
                state,
                text=text,
                kind="answer",
                heard=header or None,
                style=self.fogg.style_of(cfg),
                hold=hold_ms,
                **extra,
            )
            return True

        def _worker() -> None:
            vs = None
            try:
                vs = self.fogg.VoiceStream(
                    cfg,
                    heard=header or None,
                    hold_audio=False,
                    kind="tour",
                    extra_overlay=extra,
                    end_hold_ms=1500 if final_done else hold_ms,
                )
                with self._lock:
                    self._stream = vs
                if self._cancel.is_set():
                    vs.abort()
                    return
                for part in (self.fogg.sentences_of(text) or [text]):
                    if self._cancel.is_set():
                        vs.abort()
                        return
                    vs.push(part, text)
                vs.finish(text)
                facts = vs.wait()
                if facts.get("barged_in") or self._cancel.is_set():
                    return
                if final_done and facts.get("voice_error") and not _is_fogg_busy(self.fogg):
                    self.fogg.overlay(
                        "done",
                        text=text,
                        kind="answer",
                        heard=header or None,
                        style=self.fogg.style_of(cfg),
                        hold=hold_ms,
                        tour=False,
                        progress={"visible": False},
                    )
            except Exception:
                if not self._cancel.is_set() and not _is_fogg_busy(self.fogg):
                    state = "done" if final_done else "speaking"
                    self.fogg.overlay(
                        state,
                        text=text,
                        kind="answer",
                        heard=header or None,
                        style=self.fogg.style_of(cfg),
                        hold=hold_ms,
                        **extra,
                    )
            finally:
                with self._lock:
                    if self._stream is vs:
                        self._stream = None

        t = threading.Thread(target=_worker, name="fogg-orb-tour-speak", daemon=True)
        self._thread = t
        t.start()
        return True


def run_orb_tour(fogg_mod=None, *, max_idle_s: float = IDLE_TIMEOUT_S) -> int:
    """Run the interactive orb-guided Fogg setup walkthrough."""
    fogg = fogg_mod or load_fogg()
    ipc = WizardIPC(fogg.RUN)
    if ipc.is_alive():
        st = ipc.read_state() or {}
        cmd = "repeat" if st.get("mode") == "orb_tour" else "open"
        ipc.append_command(cmd, "", source="cli")
        return 0

    if not fogg.overlay_send({"state": "ping"}) and not fogg.overlay_start():
        return 2

    cfg = fogg.load_config()
    snap = fogg.status_snapshot(cfg)
    prov, _ = fogg.detect_ready_provider(cfg)
    talk_key, dictate_key = _detect_tour_keys(fogg)

    voice_ready = _voice_ready_fast(fogg, cfg)
    guide = OrbTourGuide(
        talk_key=talk_key,
        dictate_key=dictate_key,
        model_ready=bool(prov),
        setup_needed=bool(snap.get("setup_needed")),
        setup_missing=list(snap.get("setup_missing") or []),
        voice_ready=voice_ready,
        soundcheck=_soundcheck_wanted(fogg, snap, voice_ready),
    )

    log_tail = LogTail(fogg.LOG, start_at_end=True)
    cmd_tail = ipc.command_tail(start_at_end=True)
    speaker = _OrbSpeaker(fogg)
    mic_check = _MicCheck(fogg)
    gear_test = ""  # the soundcheck test that is running: "mic" | "speaker" | ""

    stop_requested = False
    prev_term = prev_int = None
    if threading.current_thread() is threading.main_thread():
        def _on_sig(_signum, _frame):
            nonlocal stop_requested
            stop_requested = True

        prev_term = signal.signal(signal.SIGTERM, _on_sig)
        prev_int = signal.signal(signal.SIGINT, _on_sig)

    now = time.monotonic()
    last_activity = now
    last_heartbeat = 0.0
    last_cfg_check = now
    last_setup_recheck = now
    last_prog_check = 0.0
    last_shown_at = now
    last_followup_seen = 0.0
    last_voice_enabled = bool(fogg.voice_enabled(cfg))
    was_voice_installing = bool(snap.get("voice_installing"))
    last_prog_payload: dict[str, Any] = {"visible": False}

    # Deferred presentation state (waits cleanly for Fogg to finish answering the user).
    announced_step_key: tuple[str | None, bool, bool] | None = None
    pending_present = False
    pending_speak = True
    pending_prefix = ""
    pending_not_before = 0.0
    pending_busy_pad = 1.4
    pending_finish = False
    pending_finish_completed = True

    def _step_key() -> tuple[str | None, bool, bool]:
        return (guide.current_step_id, bool(guide.voice_tuned), bool(guide.mute_tested))

    def _schedule_present(
        *,
        speak: bool,
        delay: float,
        busy_pad: float = 1.4,
        prefix: str = "",
    ) -> None:
        nonlocal pending_present, pending_speak, pending_prefix, pending_not_before, pending_busy_pad
        keep_speak = (pending_present and pending_speak) or (announced_step_key != _step_key())
        keep_prefix = pending_prefix if (pending_present and pending_prefix and not prefix) else prefix
        pending_present = True
        pending_speak = bool(speak or keep_speak)
        pending_prefix = keep_prefix
        pending_not_before = time.monotonic() + delay
        pending_busy_pad = busy_pad

    def _schedule_finish(*, completed: bool, delay: float, busy_pad: float = 1.4) -> None:
        nonlocal pending_finish, pending_finish_completed, pending_present, pending_not_before, pending_busy_pad
        pending_finish = True
        pending_finish_completed = completed
        pending_present = False
        pending_not_before = time.monotonic() + delay
        pending_busy_pad = busy_pad

    def _write_state() -> None:
        try:
            ipc.write_state(guide.state_snapshot(voice_muted=not last_voice_enabled))
        except OSError:
            pass

    def _maybe_upgrade_from_setup_needed() -> bool:
        nonlocal cfg, guide, talk_key, dictate_key
        if not guide.setup_needed:
            return False
        try:
            cfg = fogg.load_config()
            new_snap = fogg.status_snapshot(cfg)
        except Exception:
            return False
        if new_snap.get("setup_needed"):
            return False
        new_prov, _ = fogg.detect_ready_provider(cfg)
        talk_key, dictate_key = _detect_tour_keys(fogg)
        new_voice_ready = _voice_ready_fast(fogg, cfg)
        guide = OrbTourGuide(
            talk_key=talk_key,
            dictate_key=dictate_key,
            model_ready=bool(new_prov),
            setup_needed=False,
            setup_missing=[],
            voice_ready=new_voice_ready,
            soundcheck=_soundcheck_wanted(fogg, new_snap, new_voice_ready),
        )
        _write_state()
        return True

    def _current_progress() -> dict[str, Any]:
        return _format_voice_progress_payload(fogg.read_voice_install_progress())

    def _present_current(*, speak: bool = True, prefix: str = "") -> bool:
        nonlocal cfg, last_shown_at, last_prog_payload, last_voice_enabled, announced_step_key
        cur_t = time.monotonic()
        try:
            cfg = fogg.load_config()
            last_voice_enabled = bool(fogg.voice_enabled(cfg))
        except Exception:
            pass
        prog = _current_progress()
        last_prog_payload = prog
        prompt = guide.current_prompt(voice_muted=not last_voice_enabled)
        if prefix:
            for greeting in ("Hi, I'm Fogg! ", "Hi, I'm Fogg. "):
                if prompt.startswith(greeting):
                    prompt = prompt[len(greeting):]
                    break
            prompt = f"{prefix} {prompt}"
        on_soundcheck = guide.current_step_id == "soundcheck"
        shown = False
        if on_soundcheck and speak and last_voice_enabled and prompt == SOUNDCHECK_PROMPT:
            shown = speaker.play_clip(
                cfg, SOUNDCHECK_CLIP, prompt, tour_meta=guide.current_tour_meta(), progress=prog,
            )
        if not shown:
            shown = speaker.show_or_speak(
                cfg,
                prompt,
                header="",
                tour_meta=guide.current_tour_meta(),
                progress=prog,
                speak=speak and not on_soundcheck,
                hold_ms=STEP_HOLD_MS,
                final_done=False,
            )
        if shown:
            last_shown_at = cur_t
            if speak:
                announced_step_key = _step_key()
        return shown

    def _end_gear_test(which: str, outcome: str) -> None:
        """Light the gear that passed, or say what to check; with both lit the tour moves on
        (or holds calmly on the completed soundcheck until a background Kokoro install finishes)."""
        nonlocal gear_test, last_shown_at, was_voice_installing
        gear_test = ""
        meta = guide.current_tour_meta()
        prog = _current_progress()
        voice_now_ready = _voice_ready_fast(fogg, cfg) if outcome == "ok" else False
        if voice_now_ready:
            was_voice_installing = False
            guide.enable_voice_tuning()
        wait_for_voice = bool(
            outcome == "ok"
            and not voice_now_ready
            and (was_voice_installing or prog.get("visible"))
        )
        if outcome in ("ok", "fail"):
            res = guide.set_gear(which, outcome, wait_for_voice=wait_for_voice)
        else:
            # Cut short (the talk key, a skip): as it was, unless a real turn has lit it since.
            res = guide.set_gear(which, "idle" if guide.gear.get(which) == "testing" else guide.gear[which])
        _write_state()
        if res.get("finished"):
            _schedule_finish(completed=True, delay=GEAR_SETTLE_S, busy_pad=0.4)
        elif res.get("advanced") or res.get("waiting_for_voice"):
            fogg.overlay(
                "speaking",
                text=SOUNDCHECK_SPEAKER_PROMPT if (which == "speaker" or res.get("waiting_for_voice")) else SOUNDCHECK_PROMPT,
                kind="answer",
                style=fogg.style_of(cfg),
                hold=STEP_HOLD_MS,
                tour={**meta, "soundcheck": guide.gear_meta()},
                progress=prog,
            )
            last_shown_at = time.monotonic()
            if res.get("advanced"):
                _schedule_present(speak=True, delay=GEAR_SETTLE_S, busy_pad=0.4)
        elif not _present_current(speak=False):
            _schedule_present(speak=False, delay=0.12, busy_pad=0.12)

    def _start_gear_test(which: str) -> None:
        """A click on the soundcheck's microphone or speaker: test that one."""
        nonlocal gear_test, pending_present, last_shown_at
        if gear_test or guide.current_step_id != "soundcheck" or guide.soundcheck_waiting or _is_fogg_busy(fogg):
            return
        speaker.stop()
        pending_present = False
        guide.set_gear(which, "testing")
        _write_state()
        meta, prog = guide.current_tour_meta(), _current_progress()
        if which == "mic":
            fogg.overlay(
                "listening",
                text=SOUNDCHECK_LISTENING_PROMPT,
                kind="answer",
                native_levels=True,
                style=fogg.style_of(cfg),
                hold=int((MIC_TEST_S + 5) * 1000),
                tour=meta,
                progress=prog,
            )
            mic_check.start(cfg)
        else:
            # Played to the end on an output that is neither muted nor at zero.
            vol, muted, _ = fogg._default_sink_state()
            audible = not muted and (vol is None or vol > 0.005)
            if not (audible and speaker.play_clip(cfg, SOUNDCHECK_SPEAKER_CLIP, SOUNDCHECK_SPEAKER_PROMPT, tour_meta=meta, progress=prog)):
                _end_gear_test(which, "fail")
                return
        gear_test = which
        last_shown_at = time.monotonic()

    def _cancel_gear_test() -> None:
        nonlocal gear_test
        if not gear_test:
            return
        mic_check.stop()
        mic_check.take_outcome()
        guide.set_gear(gear_test, "idle" if guide.gear.get(gear_test) == "testing" else guide.gear[gear_test])
        gear_test = ""

    def _finish_tour(*, completed: bool, announce: bool = True) -> None:
        speaker.stop()
        try:
            fogg.mark_onboarding_completed({"mode": "orb_tour", "tutorial": guide.summary()})
        except Exception:
            pass
        if announce and not _is_fogg_busy(fogg):
            farewell = guide.farewell_text(completed=completed)
            hold = fogg.reading_ms(cfg, farewell)
            speaker.show_or_speak(
                cfg,
                farewell,
                header="",
                tour_meta={"active": False},
                progress={"visible": False},
                speak=True,
                hold_ms=hold,
                final_done=True,
            )
            # Let the farewell voice stream finish cleanly (or stop if user barges in).
            deadline = time.monotonic() + min(20.0, max(12.0, hold / 1000.0 + 4.0))
            while speaker.is_speaking() and not stop_requested and time.monotonic() < deadline:
                if _is_fogg_busy(fogg):
                    speaker.stop()
                    break
                time.sleep(0.08)
        elif not _is_fogg_busy(fogg):
            fogg.overlay("idle", reason="cancel")

    try:
        _write_state()
        last_heartbeat = time.monotonic()

        # Brief wait if Fogg is somehow busy at launch time, then present Step 1.
        wait_until = time.monotonic() + 5.0
        while _is_fogg_busy(fogg) and not stop_requested and time.monotonic() < wait_until:
            time.sleep(POLL_S)
        if not stop_requested:
            if not _present_current(speak=True):
                _schedule_present(speak=True, delay=0.12, busy_pad=0.12)

        while not stop_requested:
            now = time.monotonic()

            if (now - last_heartbeat) >= 1.8:
                _write_state()
                last_heartbeat = now

            if os.path.exists(fogg.path("followup")):
                last_followup_seen = now

            # 1. Process explicit tour commands (from orb Skip/End pill, voice fast-path, or CLI).
            for item in cmd_tail.poll():
                cmd = str(item.get("command") or "").strip().lower()
                if not cmd:
                    continue
                src = str(item.get("source") or "").strip().lower()
                last_activity = now
                if cmd in ("test_mic", "test_speaker"):
                    _start_gear_test(cmd[len("test_"):])
                    continue
                _cancel_gear_test()
                if cmd in ("close", "finish", "stop", "exit"):
                    want_announce = src != "cancel"
                    if want_announce and _is_fogg_busy(fogg):
                        _schedule_finish(completed=guide.finished, delay=0.08, busy_pad=0.08)
                        continue
                    _finish_tour(completed=guide.finished, announce=want_announce)
                    return 0
                if cmd in ("skip", "next"):
                    has_more = guide.skip()
                    _write_state()
                    if not has_more:
                        if _is_fogg_busy(fogg):
                            _schedule_finish(completed=True, delay=0.08, busy_pad=0.08)
                            continue
                        _finish_tour(completed=True, announce=True)
                        return 0
                    pending_present = False
                    if not _present_current(speak=True):
                        _schedule_present(speak=True, delay=0.08, busy_pad=0.08)
                elif cmd in ("repeat", "open"):
                    _maybe_upgrade_from_setup_needed()
                    pending_present = False
                    if not _present_current(speak=True):
                        _schedule_present(speak=True, delay=0.08, busy_pad=0.08)
                elif cmd == "connect_model":
                    run_bg([FOGG_BIN, "settings", "--page", "model"])
                elif cmd in ("run_init", "fix", "install_key"):
                    _launch_init_terminal(FOGG_BIN)
                elif cmd == "recheck":
                    cfg = fogg.load_config()
                    upgraded = _maybe_upgrade_from_setup_needed()
                    pending_present = False
                    if not _present_current(speak=upgraded):
                        _schedule_present(speak=upgraded, delay=0.08, busy_pad=0.08)

            if guide.setup_needed and (now - last_setup_recheck) >= 1.5:
                last_setup_recheck = now
                if _maybe_upgrade_from_setup_needed():
                    pending_present = False
                    if not _present_current(speak=True):
                        _schedule_present(speak=True, delay=0.12, busy_pad=0.12)

            # 2. Observe live voice mute toggles (e.g. double-tap Right Alt).
            if (now - last_cfg_check) >= 0.25:
                last_cfg_check = now
                try:
                    cfg = fogg.load_config()
                    now_voice = bool(fogg.voice_enabled(cfg))
                except Exception:
                    now_voice = last_voice_enabled
                if now_voice != last_voice_enabled:
                    last_voice_enabled = now_voice
                    last_activity = now
                    mres = guide.feed_mute_toggle(not now_voice)
                    _write_state()
                    if mres.get("finished"):
                        _schedule_finish(completed=True, delay=1.5, busy_pad=1.4)
                    elif mres.get("advanced"):
                        _schedule_present(speak=True, delay=1.5, busy_pad=1.4)
                    elif mres.get("matched_current"):
                        _schedule_present(speak=False, delay=1.5, busy_pad=0.6)
                    elif now_voice and guide.current_step_id == "voice_tune":
                        _schedule_present(speak=True, delay=0.8, busy_pad=0.4)

            # 3. Observe real Fogg / dictation turns in log.jsonl.
            entries = log_tail.poll()
            for raw in entries:
                fu_recent = (now - last_followup_seen) <= 3.0
                turn = normalize_entry(raw, followup_seen_recently=fu_recent)
                if turn.ignored:
                    continue
                if "setup_wizard" in turn.routes:
                    continue
                last_activity = now
                sc_wait = False
                if guide.current_step_id == "soundcheck" and not guide.soundcheck_waiting:
                    if _voice_ready_fast(fogg, cfg):
                        was_voice_installing = False
                        guide.enable_voice_tuning()
                    else:
                        sc_wait = bool(was_voice_installing or _current_progress().get("visible"))
                res = guide.feed_turn(turn, wait_for_voice=sc_wait)
                _write_state()
                spoken_turn = bool(raw.get("spoken"))
                read_delay = 1.4 if spoken_turn else min(4.2, max(1.8, 1.2 + len(turn.answer or "") * 0.035))
                if res.get("finished"):
                    _schedule_finish(completed=True, delay=read_delay, busy_pad=1.4)
                elif res.get("advanced") or res.get("speak_prompt") or announced_step_key != _step_key():
                    _schedule_present(speak=True, delay=read_delay, busy_pad=1.4)
                else:
                    # User steered off-topic or asked a side question: give them breathing room
                    # to read/reply at their own pace, then quietly restore the current step caption.
                    _schedule_present(speak=False, delay=max(3.5, read_delay + 1.4), busy_pad=1.4)

            busy = _is_fogg_busy(fogg)
            if busy:
                last_activity = now
                if speaker.is_speaking():
                    speaker.stop()
                if mic_check.running:
                    mic_check.stop()
                if pending_present or pending_finish:
                    pending_not_before = max(pending_not_before, now + pending_busy_pad)
                time.sleep(POLL_S)
                continue

            # A soundcheck test that has ended lights its gear, or says what to check.
            if gear_test == "mic" and not mic_check.running:
                last_activity = now
                _end_gear_test("mic", mic_check.take_outcome())
            elif gear_test == "speaker" and not speaker.is_speaking():
                last_activity = now
                _end_gear_test("speaker", {"played": "ok", "failed": "fail"}.get(speaker.take_clip_outcome(), ""))

            # 4. Poll live Kokoro background installation progress.
            if (now - last_prog_check) >= 0.40:
                last_prog_check = now
                vp = fogg.read_voice_install_progress()
                prog_payload = _format_voice_progress_payload(vp)
                installing_now = bool(prog_payload.get("visible"))
                if installing_now:
                    was_voice_installing = True
                    last_activity = now
                elif was_voice_installing or guide.soundcheck_waiting:
                    was_voice_installing = False
                    voice_now_ready = _voice_ready_fast(fogg, cfg)
                    if voice_now_ready:
                        if guide.enable_voice_tuning():
                            _write_state()
                    if guide.soundcheck_waiting:
                        rel = guide.release_soundcheck()
                        _write_state()
                        if rel.get("finished"):
                            _schedule_finish(completed=True, delay=0.3, busy_pad=0.3)
                        elif rel.get("advanced"):
                            _schedule_present(speak=True, delay=0.3, busy_pad=0.3)
                    elif (
                        voice_now_ready
                        and not pending_present and not pending_finish and not speaker.is_speaking()
                        and guide.current_step_id != "soundcheck"
                    ):
                        _schedule_present(
                            speak=True,
                            delay=0.3,
                            busy_pad=0.3,
                            prefix="My local voice is ready!",
                        )

                if prog_payload != last_prog_payload:
                    last_prog_payload = prog_payload
                    if not prog_payload.get("visible") or (not pending_present and not pending_finish):
                        fogg.overlay_send({"state": "progress", "progress": prog_payload})

            # 5. Deliver deferred step advance / farewell once Fogg is idle.
            if pending_finish and now >= pending_not_before:
                pending_finish = False
                _finish_tour(completed=pending_finish_completed, announce=True)
                return 0

            if pending_present and now >= pending_not_before and not gear_test:
                pending_present = False
                pref = pending_prefix
                spk = pending_speak
                pad = pending_busy_pad
                pending_prefix = ""
                if not _present_current(speak=spk, prefix=pref):
                    _schedule_present(speak=spk, delay=0.12, busy_pad=pad, prefix=pref)

            # 6. Keepalive so the orb does not hit stuckTimer while user reads/thinks,
            #    and auto-dismiss gently after extended idle.
            if (now - last_activity) >= max_idle_s:
                _finish_tour(completed=False, announce=False)
                return 0

            if not gear_test and not speaker.is_speaking() and (now - last_shown_at) >= KEEPALIVE_S:
                _present_current(speak=False)

            time.sleep(POLL_S)

        # Interrupted by signal: leave cleanly without hanging the orb.
        speaker.stop()
        if not _is_fogg_busy(fogg):
            fogg.overlay("tour", tour=False, progress={"visible": False})
        return 0
    finally:
        speaker.stop()
        mic_check.stop()
        ipc.clear_state()
        if prev_term is not None:
            signal.signal(signal.SIGTERM, prev_term)
        if prev_int is not None:
            signal.signal(signal.SIGINT, prev_int)


def main() -> int:
    return run_orb_tour()


if __name__ == "__main__":
    sys.exit(main())
