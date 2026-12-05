#!/usr/bin/env python3
"""Interactive orb-guided voice walkthrough for Fogg.

Instead of opening a separate desktop window, the Fogg Spark orb rises on screen
and walks the user through push-to-talk, hands-free latch, plain dictation,
quick-mute, and voice customization using spoken prompts, live captions, and a
live Kokoro installation progress bar when TTS is installing in the background.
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
    LogTail,
    OrbTourGuide,
    WizardIPC,
    normalize_entry,
)

STEP_HOLD_MS = 120_000
KEEPALIVE_S = 75.0
IDLE_TIMEOUT_S = 300.0
POLL_S = 0.12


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
    if fogg_mod.read("followup") or fogg_mod.read("followup_handoff.json"):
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


class _OrbSpeaker:
    """Non-blocking tour speaker that yields instantly on user barge-in or Skip/End."""

    def __init__(self, fogg_mod) -> None:
        self.fogg = fogg_mod
        self._lock = threading.Lock()
        self._stream: Any = None
        self._thread: threading.Thread | None = None
        self._cancel = threading.Event()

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
    ) -> None:
        self.stop()
        self._cancel.clear()

        if _is_fogg_busy(self.fogg):
            return

        extra: dict[str, Any] = {"tour": tour_meta, "progress": progress}
        can_speak = speak and _voice_ready_fast(self.fogg, cfg) and self.fogg.voice_is_streaming(cfg)

        if not can_speak:
            state = "done" if final_done else "speaking"
            self.fogg.overlay(
                state,
                text=text,
                kind="answer",
                heard=header,
                style=self.fogg.style_of(cfg),
                hold=hold_ms,
                **extra,
            )
            return

        def _worker() -> None:
            vs = None
            try:
                vs = self.fogg.VoiceStream(
                    cfg,
                    heard=header,
                    hold_audio=False,
                    kind="tour",
                    extra_overlay=extra,
                    end_hold_ms=hold_ms,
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
                if final_done and not _is_fogg_busy(self.fogg):
                    self.fogg.overlay(
                        "done",
                        text=text,
                        kind="answer",
                        heard=header,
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
                        heard=header,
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

    guide = OrbTourGuide(
        talk_key=talk_key,
        dictate_key=dictate_key,
        model_ready=bool(prov),
        setup_needed=bool(snap.get("setup_needed")),
        setup_missing=list(snap.get("setup_missing") or []),
        voice_ready=_voice_ready_fast(fogg, cfg),
    )

    log_tail = LogTail(fogg.LOG, start_at_end=True)
    cmd_tail = ipc.command_tail(start_at_end=True)
    speaker = _OrbSpeaker(fogg)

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
    pending_present = False
    pending_speak = True
    pending_prefix = ""
    pending_not_before = 0.0
    pending_finish = False
    pending_finish_completed = True

    def _write_state() -> None:
        try:
            ipc.write_state(guide.state_snapshot())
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
        guide = OrbTourGuide(
            talk_key=talk_key,
            dictate_key=dictate_key,
            model_ready=bool(new_prov),
            setup_needed=False,
            setup_missing=[],
            voice_ready=_voice_ready_fast(fogg, cfg),
        )
        _write_state()
        return True

    def _current_progress() -> dict[str, Any]:
        return _format_voice_progress_payload(fogg.read_voice_install_progress())

    def _present_current(*, speak: bool = True, prefix: str = "") -> None:
        nonlocal cfg, last_shown_at, last_prog_payload, last_voice_enabled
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
            if prompt.startswith("Hi, I'm Fogg! "):
                prompt = prompt[len("Hi, I'm Fogg! "):]
            prompt = f"{prefix} {prompt}"
        speaker.show_or_speak(
            cfg,
            prompt,
            header=guide.current_header(),
            tour_meta=guide.current_tour_meta(),
            progress=prog,
            speak=speak,
            hold_ms=STEP_HOLD_MS,
            final_done=False,
        )
        last_shown_at = cur_t

    def _finish_tour(*, completed: bool, announce: bool = True) -> None:
        speaker.stop()
        try:
            fogg.mark_onboarding_completed({"mode": "orb_tour", "tutorial": guide.summary()})
        except Exception:
            pass
        if announce and not _is_fogg_busy(fogg):
            farewell = guide.farewell_text(completed=completed)
            hold = max(2400, fogg.reading_ms(cfg, farewell))
            speaker.show_or_speak(
                cfg,
                farewell,
                header="Fogg Ready",
                tour_meta={"active": False},
                progress={"visible": False},
                speak=True,
                hold_ms=hold,
                final_done=True,
            )
            # Let the farewell voice stream finish cleanly (or stop if user barges in).
            deadline = time.monotonic() + 10.0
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
            _present_current(speak=True)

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
                last_activity = now
                if cmd in ("close", "finish", "stop", "exit"):
                    _finish_tour(completed=guide.finished, announce=(item.get("source") != "cancel"))
                    return 0
                if cmd in ("skip", "next"):
                    has_more = guide.skip()
                    _write_state()
                    if not has_more:
                        _finish_tour(completed=True, announce=True)
                        return 0
                    pending_present = False
                    _present_current(speak=True)
                elif cmd in ("repeat", "open"):
                    _maybe_upgrade_from_setup_needed()
                    pending_present = False
                    _present_current(speak=True)
                elif cmd == "connect_model":
                    run_bg([FOGG_BIN, "settings", "--page", "model"])
                elif cmd in ("run_init", "fix", "install_key"):
                    _launch_init_terminal(FOGG_BIN)
                elif cmd == "recheck":
                    cfg = fogg.load_config()
                    upgraded = _maybe_upgrade_from_setup_needed()
                    _present_current(speak=upgraded)

            if guide.setup_needed and (now - last_setup_recheck) >= 1.5:
                last_setup_recheck = now
                if _maybe_upgrade_from_setup_needed():
                    pending_present = False
                    _present_current(speak=True)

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
                        pending_finish = True
                        pending_finish_completed = True
                        pending_not_before = now + 1.5
                    elif mres.get("advanced"):
                        pending_present = True
                        pending_speak = True
                        pending_prefix = ""
                        pending_not_before = now + 1.5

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
                res = guide.feed_turn(turn)
                _write_state()
                spoken_turn = bool(raw.get("spoken"))
                read_delay = 1.4 if spoken_turn else min(4.2, max(1.8, 1.2 + len(turn.answer or "") * 0.035))
                if res.get("finished"):
                    pending_finish = True
                    pending_finish_completed = True
                    pending_present = False
                    pending_not_before = now + read_delay
                elif res.get("advanced") or res.get("speak_prompt"):
                    pending_present = True
                    pending_speak = True
                    pending_prefix = ""
                    pending_not_before = now + read_delay
                else:
                    # User ran an unrelated command or tried something else: wait for their
                    # reply to finish, then quietly bring back the current step caption.
                    pending_present = True
                    pending_speak = False
                    pending_prefix = ""
                    pending_not_before = now + max(2.2, read_delay + 0.6)

            busy = _is_fogg_busy(fogg)
            if busy:
                last_activity = now
                if speaker.is_speaking():
                    speaker.stop()
                if pending_present or pending_finish:
                    pending_not_before = max(pending_not_before, now + 1.4)
                time.sleep(POLL_S)
                continue

            # 4. Poll live Kokoro background installation progress.
            if (now - last_prog_check) >= 0.40:
                last_prog_check = now
                vp = fogg.read_voice_install_progress()
                prog_payload = _format_voice_progress_payload(vp)
                installing_now = bool(prog_payload.get("visible"))
                if installing_now:
                    was_voice_installing = True
                    last_activity = now
                elif was_voice_installing:
                    was_voice_installing = False
                    if _voice_ready_fast(fogg, cfg):
                        if guide.enable_voice_tuning():
                            _write_state()
                        if not pending_present and not pending_finish and not speaker.is_speaking():
                            pending_present = True
                            pending_speak = True
                            pending_prefix = "My local voice is ready!"
                            pending_not_before = now + 0.3

                if prog_payload != last_prog_payload:
                    last_prog_payload = prog_payload
                    if not prog_payload.get("visible") or (not pending_present and not pending_finish):
                        fogg.overlay_send({"state": "progress", "progress": prog_payload})

            # 5. Deliver deferred step advance / farewell once Fogg is idle.
            if pending_finish and now >= pending_not_before:
                pending_finish = False
                _finish_tour(completed=pending_finish_completed, announce=True)
                return 0

            if pending_present and now >= pending_not_before:
                pending_present = False
                pref = pending_prefix
                spk = pending_speak
                pending_prefix = ""
                _present_current(speak=spk, prefix=pref)

            # 6. Keepalive so the orb does not hit stuckTimer while user reads/thinks,
            #    and auto-dismiss gently after extended idle.
            if (now - last_activity) >= max_idle_s:
                _finish_tour(completed=False, announce=False)
                return 0

            if not speaker.is_speaking() and (now - last_shown_at) >= KEEPALIVE_S:
                _present_current(speak=False)

            time.sleep(POLL_S)

        # Interrupted by signal: leave cleanly without hanging the orb.
        speaker.stop()
        if not _is_fogg_busy(fogg):
            fogg.overlay("tour", tour=False, progress={"visible": False})
        return 0
    finally:
        speaker.stop()
        ipc.clear_state()
        if prev_term is not None:
            signal.signal(signal.SIGTERM, prev_term)
        if prev_int is not None:
            signal.signal(signal.SIGINT, prev_int)


def main() -> int:
    return run_orb_tour()


if __name__ == "__main__":
    sys.exit(main())
