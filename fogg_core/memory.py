# --------------------------------------------------------- 3-tier memory --

_MEMORY_STATE_TAG_RE = None
_MEMORY_VALID_STATUSES = ("in_progress", "waiting_user", "paused", "done")


def memory_working_path():
    return os.path.join(STATE_DIR, "working_tasks.json")


def memory_db_path():
    return os.path.join(STATE_DIR, "memory.db")


def memory_enabled(cfg=None):
    if cfg is None:
        return True
    return _cfg_enabled(cfg, "memory", True)


def memory_settings(cfg=None):
    m = cfg.get("memory", {}) if isinstance(cfg, dict) else {}
    if not isinstance(m, dict):
        m = {}

    def _int(key, default, lo, hi):
        try:
            v = int(m.get(key, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    def _float(key, default, lo, hi):
        try:
            v = float(m.get(key, default))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    return {
        "enabled": bool(m.get("enabled", True)),
        "working_slots": _int("working_slots", 3, 1, 10),
        "working_ttl_s": _float("working_ttl_s", 2700.0, 0.0, 86400.0),
        "session_max_turns": _int("session_max_turns", 8, 0, 100),
        "max_learned_rules": _int("max_learned_rules", 25, 1, 200),
        "max_learned_chars": _int("max_learned_chars", 2000, 200, 20000),
        "archive_max_entries": _int("archive_max_entries", 500, 1, 10000),
        "archive_retention_days": _int("archive_retention_days", 90, 1, 3650),
    }


def _mem_clip(text, max_len):
    s = " ".join(str(text or "").split()).strip()
    if max_len <= 0 or len(s) <= max_len:
        return s
    return s[:max_len - 1].rstrip() + "…"


def _mem_dedupe_tail(items, *, limit, max_len):
    out = []
    seen = set()
    for raw in items or ():
        s = _mem_clip(raw, max_len)
        if not s:
            continue
        key = s.lower()
        if key in seen:
            out = [x for x in out if x.lower() != key]
        seen.add(key)
        out.append(s)
    return out[-limit:] if limit > 0 else out


def _mem_format_age(seconds):
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s ago"
    if s < 3600:
        return f"{s // 60}m ago"
    return f"{s // 3600}h ago"


def memory_extract_state_tag(text):
    """Strip an optional trailing/embedded <fogg-state>{...}</fogg-state> block.

    Returns (clean_text, state_dict_or_None). Never raises on malformed JSON.
    """
    import json
    import re
    raw = str(text or "")
    if "<fogg-state" not in raw.lower():
        return raw, None
    state = None

    def _consume(m):
        nonlocal state
        body = (m.group(1) or "").strip()
        if body:
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    state = parsed
            except ValueError:
                pass
        return ""

    cleaned = re.sub(r"<fogg-state\b[^>]*>(.*?)</fogg-state>", _consume, raw, flags=re.I | re.S)
    # Also strip any truncated unclosed trailing <fogg-state...> block.
    cleaned = re.sub(r"<fogg-state\b[^>]*>.*$", "", cleaned, flags=re.I | re.S)
    return cleaned.strip(), state


def _mem_sanitize_state_hint(raw):
    """Normalize a model-emitted <fogg-state> payload into safe bounded fields."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    st = str(raw.get("status") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if st in ("waiting", "waiting_confirmation", "needs_input", "ask", "question"):
        st = "waiting_user"
    elif st in ("complete", "completed", "finished"):
        st = "done"
    elif st in ("active", "running", "working", "ongoing"):
        st = "in_progress"
    if st in _MEMORY_VALID_STATUSES:
        out["status"] = st
    if raw.get("goal"):
        out["goal"] = _mem_clip(raw.get("goal"), 160)
    if raw.get("next_step") or raw.get("next"):
        out["next_step"] = _mem_clip(raw.get("next_step") or raw.get("next"), 180)
    findings = raw.get("findings")
    if isinstance(findings, str) and findings.strip():
        findings = [findings]
    if isinstance(findings, list):
        clean_f = _mem_dedupe_tail(findings, limit=6, max_len=140)
        if clean_f:
            out["findings"] = clean_f
    files = raw.get("files") or raw.get("files_touched")
    if isinstance(files, str) and files.strip():
        files = [files]
    if isinstance(files, list):
        clean_files = _mem_dedupe_tail(files, limit=8, max_len=140)
        if clean_files:
            out["files_touched"] = clean_files
    return out


def _mem_infer_files_from_tools(tools):
    """Best-effort file path extraction from tool progress strings."""
    import re
    found = []
    for item in tools or ():
        s = str(item or "")
        m = re.search(r"\b(?:Reading|Writing|Editing)\s+([^\s…]+)", s)
        if m:
            tok = m.group(1).strip(".,;:\"'()")
            if tok and tok.lower() != "file":
                found.append(tok)
    return found


def _mem_infer_status(answer, *, interrupted=False, timed_out=False, hit_max_steps=False,
                      error="", explicit_status=""):
    if explicit_status in _MEMORY_VALID_STATUSES:
        return explicit_status
    if interrupted or timed_out or hit_max_steps or error:
        return "paused"
    ans = str(answer or "").strip()
    if ans.endswith("?"):
        return "waiting_user"
    low = ans.lower()
    if any(p in low for p in ("want me to", "should i", "would you like me to", "go ahead?", "confirm")):
        return "waiting_user"
    return "in_progress"


# ------------------------------------------- Tier 3: SQLite FTS5 archive --

def _memory_db_sidecars(db_path):
    return (db_path, f"{db_path}-wal", f"{db_path}-shm", f"{db_path}-journal")


def _memory_ensure_private_dir(dir_path):
    import stat
    os.makedirs(dir_path, mode=0o700, exist_ok=True)
    try:
        st = os.lstat(dir_path)
    except OSError:
        return
    if stat.S_ISDIR(st.st_mode) and (st.st_mode & 0o777) != 0o700:
        os.chmod(dir_path, 0o700)


def _memory_chmod_private_file(file_path):
    import stat
    try:
        st = os.lstat(file_path)
    except OSError:
        return
    if stat.S_ISREG(st.st_mode) and (st.st_mode & 0o777) != 0o600:
        os.chmod(file_path, 0o600)


def _memory_tighten_db_files(db_path=None):
    p = db_path or memory_db_path()
    _memory_ensure_private_dir(os.path.dirname(os.path.abspath(p)))
    for fp in _memory_db_sidecars(p):
        _memory_chmod_private_file(fp)


def _memory_prepare_private_db(db_path=None):
    """Ensure archive dir is 0700 and DB + SQLite sidecars are 0600 (including on upgrade)."""
    p = db_path or memory_db_path()
    _memory_ensure_private_dir(os.path.dirname(os.path.abspath(p)))
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(p, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    for fp in _memory_db_sidecars(p)[1:]:
        _memory_chmod_private_file(fp)
    return p


def _memory_db_connect():
    import sqlite3
    db_path = _memory_prepare_private_db(memory_db_path())
    conn = sqlite3.connect(db_path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    conn.execute("PRAGMA synchronous=NORMAL")
    ver_row = conn.execute("PRAGMA user_version").fetchone()
    if (int(ver_row[0]) if ver_row else 0) < 1:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                kind TEXT NOT NULL DEFAULT 'task',
                task_id TEXT NOT NULL DEFAULT '',
                goal TEXT NOT NULL DEFAULT '',
                cwd TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                files TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT ''
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                goal, summary, files, tags,
                content='entries',
                content_rowid='id',
                tokenize='porter unicode61'
            );
            CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                INSERT INTO entries_fts(rowid, goal, summary, files, tags)
                VALUES (new.id, new.goal, new.summary, new.files, new.tags);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, goal, summary, files, tags)
                VALUES ('delete', old.id, old.goal, old.summary, old.files, old.tags);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, goal, summary, files, tags)
                VALUES ('delete', old.id, old.goal, old.summary, old.files, old.tags);
                INSERT INTO entries_fts(rowid, goal, summary, files, tags)
                VALUES (new.id, new.goal, new.summary, new.files, new.tags);
            END;
            PRAGMA user_version = 1;
            """
        )
    _memory_tighten_db_files(db_path)
    return conn


def _memory_archive_prune_conn(conn, cfg=None, now=None):
    ms = memory_settings(cfg)
    now_t = time.time() if now is None else float(now)
    cutoff = now_t - (ms["archive_retention_days"] * 86400.0)
    conn.execute("DELETE FROM entries WHERE created_at < ?", (cutoff,))
    max_entries = ms["archive_max_entries"]
    row = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()
    total = int(row["c"]) if row else 0
    if total > max_entries:
        excess = total - max_entries
        conn.execute(
            "DELETE FROM entries WHERE id IN (SELECT id FROM entries ORDER BY created_at ASC, id ASC LIMIT ?)",
            (excess,),
        )


def _mem_slot_summary_text(slot):
    parts = []
    st = str(slot.get("status") or "").strip()
    if st:
        parts.append(f"status={st}")
    findings = slot.get("findings") or []
    if findings:
        parts.append("findings: " + "; ".join(str(x) for x in findings[:6]))
    actions = slot.get("recent_actions") or []
    if actions:
        parts.append("actions: " + "; ".join(str(x) for x in actions[-4:]))
    nxt = str(slot.get("next_step") or "").strip()
    if nxt:
        parts.append("next: " + nxt)
    ans = str(slot.get("last_answer") or "").strip()
    if ans:
        parts.append("reply: " + ans)
    return _mem_clip(" | ".join(parts), 900)


def memory_archive_entry(cfg, *, kind="task", task_id="", goal="", cwd="", summary="",
                         files=None, tags="", created_at=None):
    """Insert a compact entry into the Tier 3 SQLite FTS5 archive and enforce caps."""
    if not memory_enabled(cfg):
        return False
    goal_s = _mem_clip(goal, 200)
    summary_s = _mem_clip(summary, 900)
    if not goal_s and not summary_s:
        return False
    files_s = ", ".join(_mem_dedupe_tail(files or [], limit=10, max_len=140))
    tags_s = _mem_clip(tags, 160)
    ts = time.time() if created_at is None else float(created_at)
    try:
        with locked("memory_db.lock"):
            conn = _memory_db_connect()
            try:
                conn.execute(
                    "INSERT INTO entries(created_at, kind, task_id, goal, cwd, summary, files, tags) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ts, str(kind or "task")[:32], str(task_id or "")[:32],
                     goal_s, _mem_clip(cwd, 200), summary_s, files_s, tags_s),
                )
                _memory_archive_prune_conn(conn, cfg, now=ts)
                conn.commit()
                _memory_tighten_db_files()
            finally:
                conn.close()
                _memory_tighten_db_files()
        return True
    except Exception:
        return False


def memory_archive_slot(cfg, slot):
    """Archive a Tier 1 working slot into Tier 3 cold recall."""
    if not isinstance(slot, dict):
        return False
    goal = str(slot.get("goal") or "").strip()
    summary = _mem_slot_summary_text(slot)
    if not goal and not summary:
        return False
    tags = " ".join(filter(None, (slot.get("provider"), slot.get("status"))))
    return memory_archive_entry(
        cfg,
        kind="task",
        task_id=str(slot.get("id") or ""),
        goal=goal,
        cwd=str(slot.get("cwd") or ""),
        summary=summary,
        files=slot.get("files_touched") or [],
        tags=tags,
        created_at=float(slot.get("updated_at") or time.time()),
    )


def _mem_fts_tokens(query):
    import re
    toks = re.findall(r"[A-Za-z0-9_./-]{2,}", str(query or ""))
    out = []
    seen = set()
    for t in toks:
        clean = t.strip(".-/")
        if len(clean) < 2:
            continue
        low = clean.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(clean)
        if len(out) >= 10:
            break
    return out


def memory_search(cfg, query, limit=5):
    """Pull-only BM25 search across Tier 3 SQLite FTS5 archive. Returns list of dicts."""
    q = str(query or "").strip()
    limit = max(1, min(20, int(limit or 5)))
    if not os.path.exists(memory_db_path()):
        return []
    tokens = _mem_fts_tokens(q)
    try:
        conn = _memory_db_connect()
        try:
            rows = []
            if tokens:
                and_expr = " AND ".join(f'"{t.replace(chr(34), "")}"' for t in tokens)
                rows = conn.execute(
                    "SELECT e.id, e.created_at, e.kind, e.task_id, e.goal, e.cwd, e.summary, e.files, e.tags, "
                    "bm25(entries_fts) AS rank "
                    "FROM entries_fts JOIN entries e ON e.id = entries_fts.rowid "
                    "WHERE entries_fts MATCH ? ORDER BY rank ASC, e.created_at DESC LIMIT ?",
                    (and_expr, limit),
                ).fetchall()
                if not rows and len(tokens) > 1:
                    or_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in tokens)
                    rows = conn.execute(
                        "SELECT e.id, e.created_at, e.kind, e.task_id, e.goal, e.cwd, e.summary, e.files, e.tags, "
                        "bm25(entries_fts) AS rank "
                        "FROM entries_fts JOIN entries e ON e.id = entries_fts.rowid "
                        "WHERE entries_fts MATCH ? ORDER BY rank ASC, e.created_at DESC LIMIT ?",
                        (or_expr, limit),
                    ).fetchall()
            if not rows and not q:
                rows = conn.execute(
                    "SELECT id, created_at, kind, task_id, goal, cwd, summary, files, tags, 0.0 AS rank "
                    "FROM entries ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                ts = float(r["created_at"] or 0)
                out.append({
                    "id": int(r["id"]),
                    "task_id": str(r["task_id"] or ""),
                    "kind": str(r["kind"] or "task"),
                    "goal": str(r["goal"] or ""),
                    "cwd": str(r["cwd"] or ""),
                    "summary": str(r["summary"] or ""),
                    "files": str(r["files"] or ""),
                    "tags": str(r["tags"] or ""),
                    "created_at": ts,
                    "time_str": time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "",
                })
            return out
        finally:
            conn.close()
            _memory_tighten_db_files()
    except Exception:
        return []


def memory_archive_count():
    if not os.path.exists(memory_db_path()):
        return 0
    try:
        conn = _memory_db_connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()
            return int(row["c"]) if row else 0
        finally:
            conn.close()
            _memory_tighten_db_files()
    except Exception:
        return 0


def memory_clear_archive():
    """Remove all entries from Tier 3 memory.db. Returns count removed."""
    if not os.path.exists(memory_db_path()):
        return 0
    try:
        with locked("memory_db.lock"):
            conn = _memory_db_connect()
            try:
                row = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()
                cnt = int(row["c"]) if row else 0
                conn.execute("DELETE FROM entries")
                conn.commit()
                _memory_tighten_db_files()
                return cnt
            finally:
                conn.close()
                _memory_tighten_db_files()
    except Exception:
        return 0


# --------------------------------------- Tier 1: Active Working State --

def _memory_load_raw_readonly():
    """Read working_tasks.json strictly read-only (no lock, no chmod, no writes)."""
    wpath = memory_working_path()
    if not os.path.exists(wpath):
        return {"slots": [], "last_slot_id": "", "focused_slot_id": ""}
    data = _read_json(wpath, default={})
    if not isinstance(data, dict):
        return {"slots": [], "last_slot_id": "", "focused_slot_id": ""}
    slots = data.get("slots")
    if not isinstance(slots, list):
        slots = []
    clean = [s for s in slots if isinstance(s, dict) and str(s.get("id") or "").strip()]
    last_id = str(data.get("last_slot_id") or "")
    focused_id = str(data.get("focused_slot_id") or last_id)
    return {"slots": clean, "last_slot_id": last_id, "focused_slot_id": focused_id}


def _memory_load_raw():
    wpath = memory_working_path()
    if os.path.lexists(wpath):
        try:
            _memory_ensure_private_dir(os.path.dirname(os.path.abspath(wpath)))
            _memory_chmod_private_file(wpath)
        except OSError:
            pass
    return _memory_load_raw_readonly()


def _memory_save_raw(data):
    wpath = memory_working_path()
    _memory_ensure_private_dir(os.path.dirname(os.path.abspath(wpath)))
    _write_json_atomic(wpath, data, mode=0o600, indent=2)


def memory_set_focused_slot(slot_id=""):
    """Pin an active Tier 1 working slot as the default continuation target."""
    sid = str(slot_id or "").strip()
    if not sid:
        return False
    with locked("memory.lock"):
        data = _memory_load_raw()
        valid = {str(s.get("id") or "") for s in data.get("slots") or []}
        if sid not in valid:
            return False
        if data.get("focused_slot_id") != sid:
            data["focused_slot_id"] = sid
            _memory_save_raw(data)
    return True


def memory_focused_slot_id():
    with locked("memory.lock"):
        data = _memory_load_raw()
        fid = str(data.get("focused_slot_id") or data.get("last_slot_id") or "")
        valid = {str(s.get("id") or "") for s in data.get("slots") or []}
        return fid if fid in valid else ""


def _memory_running_task_ids():
    try:
        fn = globals().get("tasks_list")
        if callable(fn):
            return {str(t.get("id") or "") for t in fn() if isinstance(t, dict) and t.get("id")}
    except Exception:
        pass
    return set()


def _memory_filter_active_slots(cfg, raw_slots, *, now=None, running_ids=None):
    """Partition working slots into (kept_newest_first, archived_list) in-memory without disk I/O."""
    ms = memory_settings(cfg)
    now_t = time.time() if now is None else float(now)
    ttl = ms["working_ttl_s"]
    max_slots = ms["working_slots"]
    run_ids = _memory_running_task_ids() if running_ids is None else running_ids

    kept = []
    archived = []
    for s in raw_slots or ():
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or "")
        st = str(s.get("status") or "in_progress")
        try:
            upd = float(s.get("updated_at") or 0)
        except (TypeError, ValueError):
            upd = 0.0
        expired = ttl > 0 and upd > 0 and (now_t - upd) > ttl and sid not in run_ids
        if st == "done" or expired:
            archived.append(s)
        else:
            kept.append(s)

    if len(kept) > max_slots:
        kept.sort(key=lambda x: float(x.get("updated_at") or 0))
        while len(kept) > max_slots:
            idx = next((i for i, x in enumerate(kept) if str(x.get("id") or "") not in run_ids), 0)
            archived.append(kept.pop(idx))

    kept.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    return kept, archived


def _memory_prune_data_locked(cfg, data, *, now=None):
    """Archive and evict done/expired/overflow Tier 1 slots. Returns (changed, archived_list)."""
    kept, archived = _memory_filter_active_slots(cfg, data.get("slots") or [], now=now)
    changed = bool(archived)
    last_id = str(data.get("last_slot_id") or "")
    valid_ids = {str(x.get("id") or "") for x in kept}
    if last_id not in valid_ids:
        last_id = str(kept[0].get("id") or "") if kept else ""
        if last_id != str(data.get("last_slot_id") or ""):
            changed = True

    data["slots"] = kept
    data["last_slot_id"] = last_id
    focused_id = str(data.get("focused_slot_id") or "")
    if focused_id not in valid_ids:
        focused_id = last_id
        if focused_id != str(data.get("focused_slot_id") or ""):
            changed = True
    data["focused_slot_id"] = focused_id
    return changed, archived


def memory_working_slots(cfg=None, *, prune=True):
    """Return active Tier 1 working slots (newest first), pruning expired entries."""
    if not memory_enabled(cfg):
        return []
    archived = []
    with locked("memory.lock"):
        data = _memory_load_raw()
        if prune:
            changed, archived = _memory_prune_data_locked(cfg, data)
            if changed:
                _memory_save_raw(data)
        slots = [dict(s) for s in data.get("slots") or []]
    for s in archived:
        memory_archive_slot(cfg, s)
    return slots


def memory_get_slot(cfg=None, slot_id=""):
    """Fetch one active Tier 1 slot by exact id or prefix, or None."""
    sid = str(slot_id or "").strip().lower()
    if not sid:
        return None
    for s in memory_working_slots(cfg):
        cur = str(s.get("id") or "").lower()
        if cur == sid or cur.startswith(sid):
            return s
    return None


def memory_select_slot(cfg=None, *, task="", heard="", explicit_slot="", new_session=False):
    """Select the active Tier 1 slot to continue, or None when starting fresh."""
    if not memory_enabled(cfg):
        return None
    if explicit_slot:
        return memory_get_slot(cfg, explicit_slot)
    if new_session:
        return None
    slots = memory_working_slots(cfg)
    if not slots:
        return None
    fid = memory_focused_slot_id()
    if fid:
        hit = next((s for s in slots if str(s.get("id") or "") == fid), None)
        if hit is not None:
            return hit
    # Fallback to the most recently updated active slot (slots are sorted newest-first).
    return slots[0]


def memory_update_slot(cfg, *, slot_id="", goal="", task="", status="", cwd="", provider="",
                       session_id="", session_turns=None, session_rolled=False,
                       t3_thread_id="", t3_link="",
                       files_touched=None, tools=None, findings=None, next_step="",
                       last_answer="", state_hint=None, interrupted=False, timed_out=False,
                       hit_max_steps=False, error=""):
    """Create or overwrite a Tier 1 working slot in place. Auto-archives if status == 'done'."""
    import uuid
    if not memory_enabled(cfg):
        return None
    now_t = time.time()
    hint = _mem_sanitize_state_hint(state_hint)
    archived = []
    result_slot = None

    with locked("memory.lock"):
        data = _memory_load_raw()
        _, pre_arch = _memory_prune_data_locked(cfg, data, now=now_t)
        archived.extend(pre_arch)

        sid = str(slot_id or "").strip()
        existing = None
        if sid:
            for s in data["slots"]:
                if str(s.get("id") or "") == sid:
                    existing = s
                    break
        if existing is None:
            sid = sid or uuid.uuid4().hex[:8]
            existing = {
                "id": sid,
                "goal": _mem_clip(hint.get("goal") or goal or task, 160),
                "status": "in_progress",
                "cwd": _mem_clip(cwd, 200),
                "provider": str(provider or ""),
                "session_id": "",
                "session_turns": 0,
                "session_updated_at": 0.0,
                "total_turns": 0,
                "files_touched": [],
                "recent_actions": [],
                "findings": [],
                "next_step": "",
                "last_answer": "",
                "created_at": now_t,
                "updated_at": now_t,
            }
            data["slots"].append(existing)
        else:
            if hint.get("goal"):
                existing["goal"] = hint["goal"]
            elif not existing.get("goal"):
                existing["goal"] = _mem_clip(goal or task, 160)

        if cwd:
            existing["cwd"] = _mem_clip(cwd, 200)
        if provider:
            existing["provider"] = str(provider)

        # Merge files & actions cleanly with strict ceilings.
        inferred_files = _mem_infer_files_from_tools(tools)
        merged_files = list(existing.get("files_touched") or [])
        merged_files.extend(files_touched or [])
        merged_files.extend(inferred_files)
        merged_files.extend(hint.get("files_touched") or [])
        existing["files_touched"] = _mem_dedupe_tail(merged_files, limit=8, max_len=140)

        merged_actions = list(existing.get("recent_actions") or [])
        merged_actions.extend(tools or [])
        existing["recent_actions"] = _mem_dedupe_tail(merged_actions, limit=6, max_len=120)

        merged_findings = list(existing.get("findings") or [])
        merged_findings.extend(findings or [])
        merged_findings.extend(hint.get("findings") or [])
        existing["findings"] = _mem_dedupe_tail(merged_findings, limit=6, max_len=140)

        clean_ans = _mem_clip(last_answer, 240)
        if clean_ans:
            existing["last_answer"] = clean_ans

        eff_status = _mem_infer_status(
            clean_ans,
            interrupted=interrupted,
            timed_out=timed_out,
            hit_max_steps=hit_max_steps,
            error=error,
            explicit_status=hint.get("status") or status,
        )
        existing["status"] = eff_status

        if hint.get("next_step"):
            existing["next_step"] = hint["next_step"]
        elif next_step:
            existing["next_step"] = _mem_clip(next_step, 180)
        elif hit_max_steps:
            existing["next_step"] = "Continue remaining steps from where the previous turn stopped"
        elif timed_out:
            existing["next_step"] = "Resume after timeout"
        elif interrupted:
            existing["next_step"] = "Resume interrupted task"
        elif eff_status == "waiting_user" and clean_ans:
            existing["next_step"] = _mem_clip(clean_ans, 180)
        elif eff_status == "done":
            existing["next_step"] = ""

        # Session tracking for Claude --resume & anti-clog rollover.
        if session_id:
            same_sid = (str(existing.get("session_id") or "") == str(session_id))
            existing["session_id"] = str(session_id)
            if session_turns is not None:
                existing["session_turns"] = max(1, int(session_turns))
            elif session_rolled or not same_sid:
                existing["session_turns"] = 1
            else:
                existing["session_turns"] = int(existing.get("session_turns") or 0) + 1
            existing["session_updated_at"] = now_t
        elif session_rolled:
            existing["session_id"] = ""
            existing["session_turns"] = 0
            existing["session_updated_at"] = 0.0

        # T3 Code thread tracking (kept separate from local Claude session_id).
        if t3_thread_id:
            existing["t3_thread_id"] = str(t3_thread_id)
            if t3_link:
                existing["t3_link"] = str(t3_link)
            existing["t3_updated_at"] = now_t

        existing["total_turns"] = int(existing.get("total_turns") or 0) + 1
        existing["updated_at"] = now_t
        data["last_slot_id"] = sid
        cur_focused = str(data.get("focused_slot_id") or "")
        if not cur_focused or cur_focused == sid or eff_status == "waiting_user" or existing["total_turns"] == 1:
            data["focused_slot_id"] = sid
        result_slot = dict(existing)

        _, post_arch = _memory_prune_data_locked(cfg, data, now=now_t)
        archived.extend(post_arch)
        _memory_save_raw(data)

    for s in archived:
        memory_archive_slot(cfg, s)
    return result_slot


def memory_sync_legacy_session(session_id, cwd="", turns=1, updated_at=None):
    """Keep the most recent active Tier 1 slot in sync when _harness_save_session is called directly."""
    if not session_id:
        return
    now_t = time.time() if updated_at is None else float(updated_at)
    with locked("memory.lock"):
        data = _memory_load_raw()
        slots = data.get("slots") or []
        if not slots:
            return
        slots.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
        top = slots[0]
        top["session_id"] = str(session_id)
        if cwd:
            top["cwd"] = _mem_clip(cwd, 200)
        top["session_turns"] = max(1, int(turns or 1))
        top["session_updated_at"] = now_t
        top["updated_at"] = now_t
        data["slots"] = slots
        data["last_slot_id"] = str(top.get("id") or "")
        _memory_save_raw(data)


def memory_clear_slot_session(slot_id=""):
    """Clear only the Claude session_id / T3 thread pointer on a slot (preserving working state)."""
    with locked("memory.lock"):
        data = _memory_load_raw()
        changed = False
        for s in data.get("slots") or []:
            if not slot_id or str(s.get("id") or "") == str(slot_id):
                if s.get("session_id") or s.get("t3_thread_id"):
                    s["session_id"] = ""
                    s["session_turns"] = 0
                    s["session_updated_at"] = 0.0
                    s["t3_thread_id"] = ""
                    s["t3_link"] = ""
                    s["t3_updated_at"] = 0.0
                    changed = True
        if changed:
            _memory_save_raw(data)


def memory_drop_slot(cfg=None, target="latest", *, archive=True):
    """Archive and remove one, matching, or all active Tier 1 working slots. Returns dropped slots."""
    q = str(target or "").strip().lower()
    want_all = q in ("all", "*", "everything")
    dropped = []
    with locked("memory.lock"):
        data = _memory_load_raw()
        slots = data.get("slots") or []
        if not slots:
            return []
        slots.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
        if want_all:
            dropped, kept = list(slots), []
        elif not q or q in ("latest", "current", "last", "this"):
            dropped, kept = [slots[0]], slots[1:]
        else:
            dropped, kept = [], []
            for s in slots:
                hay = " ".join(str(s.get(k) or "") for k in ("id", "goal", "next_step", "cwd")).lower()
                if str(s.get("id") or "").lower().startswith(q) or q in hay:
                    dropped.append(s)
                else:
                    kept.append(s)
        if dropped:
            data["slots"] = kept
            data["last_slot_id"] = str(kept[0].get("id") or "") if kept else ""
            _memory_save_raw(data)
    if archive:
        for s in dropped:
            memory_archive_slot(cfg, s)
    if dropped:
        # Also clear legacy harness_session.json if it matched a dropped slot or all dropped.
        try:
            clear_fn = globals().get("_harness_clear_session")
            load_fn = globals().get("_harness_load_session")
            if want_all and callable(clear_fn):
                clear_fn(sync_memory=False)
            elif callable(load_fn) and callable(clear_fn):
                leg = load_fn(cfg or {})
                dropped_sids = {str(s.get("session_id") or "") for s in dropped if s.get("session_id")}
                if leg.get("session_id") and leg["session_id"] in dropped_sids:
                    clear_fn(sync_memory=False)
        except Exception:
            pass
    return dropped


# ----------------------------------------- Prompt Context Renderers --

def memory_router_context(cfg=None):
    """Compact 1-line-per-slot working-task summary injected into the router prompt (<=450 chars).

    Strictly read-only during routing: filters expired/done slots in-memory without
    acquiring write locks, mutating working_tasks.json, or opening SQLite WAL/DDL.
    """
    if not memory_enabled(cfg):
        return ""
    raw_slots = _memory_load_raw_readonly().get("slots") or []
    if not raw_slots:
        return ""
    running_ids = _memory_running_task_ids()
    now_t = time.time()
    slots, _ = _memory_filter_active_slots(cfg, raw_slots, now=now_t, running_ids=running_ids)
    if not slots:
        return ""
    lines = []
    for s in slots[:3]:
        sid = str(s.get("id") or "")
        if sid in running_ids:
            continue
        age = _mem_format_age(now_t - float(s.get("updated_at") or now_t))
        st = str(s.get("status") or "in_progress")
        goal = _mem_clip(s.get("goal") or "task", 72)
        nxt = _mem_clip(s.get("next_step") or s.get("last_answer") or "", 64)
        tail = f" — next: {nxt}" if nxt else ""
        lines.append(f'- [{sid}] ({st}, {age}) "{goal}"{tail}')
    if not lines:
        return ""
    header = "Active tasks (continue via harness with new_session=no; pass new_session=yes only for an unrelated topic):\n"
    block = header + "\n".join(lines) + "\n"
    if len(block) > 480:
        block = block[:476].rstrip() + "…\n"
    return block


def memory_harness_context(cfg=None, slot=None):
    """Compact Tier 1 working checkpoint injected into fresh/rolled-over harness prompts (<=1200 chars)."""
    if not memory_enabled(cfg) or not isinstance(slot, dict):
        return ""
    sid = str(slot.get("id") or "")
    goal = _mem_clip(slot.get("goal") or "", 160)
    if not goal and not slot.get("findings") and not slot.get("recent_actions"):
        return ""
    st = str(slot.get("status") or "in_progress")
    cwd = _mem_clip(slot.get("cwd") or "", 140)
    lines = [f"Active task working state [{sid}] (continuing prior work — do not redo completed steps):"]
    if goal:
        lines.append(f"Goal: {goal}")
    lines.append(f"Status: {st}" + (f" (cwd: {cwd})" if cwd else ""))
    files = slot.get("files_touched") or []
    if files:
        lines.append("Files touched: " + ", ".join(str(x) for x in files[-8:]))
    actions = slot.get("recent_actions") or []
    if actions:
        lines.append("Recent actions: " + "; ".join(str(x) for x in actions[-5:]))
    findings = slot.get("findings") or []
    if findings:
        lines.append("Findings:")
        for f in findings[-5:]:
            lines.append(f"- {f}")
    nxt = _mem_clip(slot.get("next_step") or "", 180)
    if nxt:
        lines.append(f"Next step: {nxt}")
    ans = _mem_clip(slot.get("last_answer") or "", 200)
    if ans and ans != nxt:
        lines.append(f"Last reply: {ans}")
    text = "\n".join(lines)
    if len(text) > 1200:
        text = text[:1196].rstrip() + "…"
    return text


# ----------------------------------------- Status, Voice Route & CLI --

def memory_status_snapshot(cfg=None):
    ms = memory_settings(cfg)
    slots = memory_working_slots(cfg)
    now_t = time.time()
    rules = learned_rules(cfg) if cfg is not None else []
    rules_chars = sum(len(r) for r in rules)
    return {
        "enabled": ms["enabled"],
        "working_slots_max": ms["working_slots"],
        "working_ttl_s": ms["working_ttl_s"],
        "session_max_turns": ms["session_max_turns"],
        "working_count": len(slots),
        "working": [
            {
                "id": s.get("id", ""),
                "goal": s.get("goal", ""),
                "status": s.get("status", ""),
                "cwd": s.get("cwd", ""),
                "provider": s.get("provider", ""),
                "session_turns": int(s.get("session_turns") or 0),
                "total_turns": int(s.get("total_turns") or 0),
                "has_session": bool(s.get("session_id")),
                "files_touched": s.get("files_touched") or [],
                "next_step": s.get("next_step", ""),
                "age_s": max(0, int(now_t - float(s.get("updated_at") or now_t))),
            }
            for s in slots
        ],
        "learned_count": len(rules),
        "learned_chars": rules_chars,
        "learned_max_rules": ms["max_learned_rules"],
        "learned_max_chars": ms["max_learned_chars"],
        "archive_count": memory_archive_count(),
        "archive_max_entries": ms["archive_max_entries"],
        "archive_retention_days": ms["archive_retention_days"],
    }


def memory_run(cfg, op="status", query="", target="", dry=False):
    """Voice route handler for inspecting, dropping, searching, or clearing Fogg task memory."""
    act = str(op or "status").strip().lower()
    if act in ("status", "list", "show", "what"):
        slots = memory_working_slots(cfg)
        if not slots:
            return _ans("No active task in memory.", memory_op="status", working_count=0)
        parts = []
        for s in slots[:3]:
            goal = _mem_clip(s.get("goal") or "task", 80)
            st = str(s.get("status") or "in_progress").replace("_", " ")
            nxt = _mem_clip(s.get("next_step") or "", 80)
            parts.append(f"{goal} ({st}{': ' + nxt if nxt else ''})")
        prefix = "Active task" if len(slots) == 1 else f"{len(slots)} active tasks"
        return _ans(f"{prefix}: {'; '.join(parts)}.", memory_op="status", working_count=len(slots))

    if act in ("drop", "forget", "reset"):
        tgt = str(target or query or "latest").strip() or "latest"
        if dry:
            return _ans(f"Would drop active task memory ({tgt}).", memory_op="drop")
        dropped = memory_drop_slot(cfg, tgt, archive=True)
        if not dropped:
            return _ans("No matching active task in memory.", memory_op="drop", dropped=0)
        if len(dropped) == 1:
            return _ans(f"Dropped task: {_mem_clip(dropped[0].get('goal') or dropped[0].get('id'), 70)}.",
                        memory_op="drop", dropped=1)
        return _ans(f"Dropped {len(dropped)} active tasks.", memory_op="drop", dropped=len(dropped))

    if act in ("search", "recall", "find"):
        q = str(query or target or "").strip()
        if not q:
            return _ans("What should I search past memory for?", memory_op="search", matches=0)
        hits = memory_search(cfg, q, limit=3)
        if not hits:
            return _ans(f"No past memory found for {q}.", memory_op="search", matches=0)
        top = hits[0]
        snippet = _mem_clip(top.get("summary") or top.get("goal"), 160)
        when = top.get("time_str") or "earlier"
        return _ans(f"From {when}: {top.get('goal')} — {snippet}", memory_op="search", matches=len(hits))

    if act == "clear":
        if dry:
            return _ans("Would clear active working task memory.", memory_op="clear")
        dropped = memory_drop_slot(cfg, "all", archive=False)
        return _ans(
            f"Cleared {len(dropped)} active task{'s' if len(dropped) != 1 else ''}." if dropped else "Active task memory is already empty.",
            memory_op="clear",
            dropped=len(dropped),
        )

    return _ans("Unsupported memory action.", memory_op=act)


def cmd_memory(cfg, argv):
    """fogg memory status [--json] | list | search [--limit N] QUERY... | drop [ID|all] | clear [--working|--archive|--all]"""
    import json
    what = argv[0].lower() if argv else "status"
    rest = argv[1:]

    if what in ("status", "list"):
        as_json = "--json" in rest
        snap = memory_status_snapshot(cfg)
        if as_json:
            print(json.dumps(snap, indent=2, ensure_ascii=False))
            return 0
        print(f"Memory: {'enabled' if snap['enabled'] else 'disabled'}")
        print(
            f"Active working tasks: {snap['working_count']}/{snap['working_slots_max']} "
            f"(TTL {int(snap['working_ttl_s'])}s, session rollover after {snap['session_max_turns']} turns)"
        )
        for s in snap["working"]:
            age = _mem_format_age(s["age_s"])
            sess = f", sess turns={s['session_turns']}" if s["has_session"] else ""
            print(f"  [{s['id']}] ({s['status']}, {age}{sess}) {s['goal']}")
            if s["files_touched"]:
                print(f"      files: {', '.join(s['files_touched'])}")
            if s["next_step"]:
                print(f"      next:  {s['next_step']}")
        print(
            f"Learned preferences: {snap['learned_count']}/{snap['learned_max_rules']} rules "
            f"({snap['learned_chars']}/{snap['learned_max_chars']} chars)"
        )
        print(
            f"Cold archive (FTS5): {snap['archive_count']}/{snap['archive_max_entries']} entries "
            f"(retention {snap['archive_retention_days']}d)"
        )
        return 0

    if what == "search":
        limit = 5
        as_json = False
        words = []
        i = 0
        while i < len(rest):
            a = rest[i]
            if a == "--json":
                as_json = True
            elif a in ("--limit", "-n") and i + 1 < len(rest):
                i += 1
                try:
                    limit = max(1, min(20, int(rest[i])))
                except ValueError:
                    limit = 5
            else:
                words.append(a)
            i += 1
        q = " ".join(words).strip()
        hits = memory_search(cfg, q, limit=limit)
        if as_json:
            print(json.dumps(hits, indent=2, ensure_ascii=False))
            return 0
        if not hits:
            print("No matching memory entries." if q else "Memory archive is empty.")
            return 0
        for h in hits:
            tid = f" [{h['task_id']}]" if h.get("task_id") else ""
            print(f"{h['time_str']}{tid} {h['goal']}")
            if h.get("files"):
                print(f"  files: {h['files']}")
            if h.get("summary"):
                print(f"  {h['summary']}")
        return 0

    if what == "drop":
        tgt = " ".join(rest).strip() or "latest"
        dropped = memory_drop_slot(cfg, tgt, archive=True)
        if not dropped:
            print("No matching active task slot to drop.")
            return 0
        for s in dropped:
            print(f"Dropped and archived [{s['id']}]: {s.get('goal') or '(untitled)'}")
        return 0

    if what == "clear":
        scope = "working"
        for a in rest:
            if a in ("--working", "working"):
                scope = "working"
            elif a in ("--archive", "archive"):
                scope = "archive"
            elif a in ("--all", "all"):
                scope = "all"
        w_cnt, a_cnt = 0, 0
        if scope in ("working", "all"):
            w_cnt = len(memory_drop_slot(cfg, "all", archive=False))
        if scope in ("archive", "all"):
            a_cnt = memory_clear_archive()
        print(f"Cleared memory ({scope}): working={w_cnt}, archive={a_cnt}.")
        return 0

    print(
        "Usage: fogg memory status [--json] | list | search [--limit N] QUERY... | drop [ID|all] | clear [--working|--archive|--all]",
        file=sys.stderr,
    )
    return 1
