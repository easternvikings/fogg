// Keep this filename versioned (background-2.js). Chromium caches service
// workers for --load-extension extensions, so bumping the filename forces
// Chromium to pick up updated code.

const HOST_NAME = 'com.fogg.media_bridge';
const STORAGE_KEY = 'foggDuckedTabIds';
const KEEPALIVE_ALARM = 'fogg-bridge-keepalive';

let port = null;
let reconnectTimer = null;
let reconnectDelayMs = 1500;

function isScriptableUrl(url) {
  if (!url || typeof url !== 'string') return false;
  return /^(https?|file):\/\//i.test(url);
}

function sendReply(msg) {
  if (!port) return;
  try {
    port.postMessage(msg);
  } catch (_) {
    // Disconnected while replying; onDisconnect will reconnect.
  }
}

async function loadDuckedTabIds() {
  try {
    const data = await chrome.storage.session.get(STORAGE_KEY);
    const list = data && Array.isArray(data[STORAGE_KEY]) ? data[STORAGE_KEY] : [];
    return list.filter((id) => typeof id === 'number');
  } catch (_) {
    return [];
  }
}

async function saveDuckedTabIds(ids) {
  try {
    const clean = Array.from(new Set(ids.filter((id) => typeof id === 'number')));
    if (clean.length === 0) {
      await chrome.storage.session.remove(STORAGE_KEY);
    } else {
      await chrome.storage.session.set({ [STORAGE_KEY]: clean });
    }
  } catch (_) {
    // Ignore session storage errors on shutdown.
  }
}

// Executed inside the page MAIN world so YouTube's #movie_player API and
// HTML5 media player sliders smoothly ramp down and update visibly.
function duckInPage(levelPct, fadeMs) {
  const level = Math.max(5, Math.min(99, Math.round(Number(levelPct) || 25)));
  const fade = Math.max(0, Math.min(2000, Math.round(Number(fadeMs) || 0)));
  const store = (window.__foggDuck = window.__foggDuck || {
    yt: new Map(),
    html5: new Map(),
    anims: new Map(),
  });
  if (!(store.anims instanceof Map)) store.anims = new Map();

  function cancelAnim(target) {
    const prev = store.anims.get(target);
    if (prev) {
      if (prev.timer) clearInterval(prev.timer);
      store.anims.delete(target);
    }
  }

  function startRamp(target, fromVal, toVal, durationMs, setter, getter, isInt, rec) {
    cancelAnim(target);
    if (durationMs < 30 || Math.abs(toVal - fromVal) < (isInt ? 1 : 0.005)) {
      setter(toVal);
      if (rec) rec.expectedVol = toVal;
      return;
    }
    const startTs = performance.now();
    const stepMs = 20;
    let lastWritten = fromVal;
    const token = { timer: null };
    store.anims.set(target, token);
    token.timer = setInterval(() => {
      if (store.anims.get(target) !== token) {
        clearInterval(token.timer);
        return;
      }
      // Abort ramp if the user manually dragged the slider away from our ramp.
      try {
        const cur = getter();
        const tol = isInt ? 4 : 0.04;
        if (Number.isFinite(cur) && Math.abs(cur - lastWritten) > tol) {
          clearInterval(token.timer);
          store.anims.delete(target);
          if (rec) rec.ramping = false;
          return;
        }
      } catch (_) {}
      const elapsed = performance.now() - startTs;
      const t = Math.min(1, elapsed / durationMs);
      // Smooth ease-out cubic perceptual curve.
      const eased = 1 - Math.pow(1 - t, 3);
      let nextVal = fromVal + (toVal - fromVal) * eased;
      nextVal = isInt ? Math.round(nextVal) : Math.max(0, Math.min(1, Math.round(nextVal * 1000) / 1000));
      try {
        setter(nextVal);
        lastWritten = nextVal;
        if (rec) rec.expectedVol = nextVal;
      } catch (_) {
        clearInterval(token.timer);
        store.anims.delete(target);
        if (rec) rec.ramping = false;
        return;
      }
      if (t >= 1) {
        clearInterval(token.timer);
        store.anims.delete(target);
        if (rec) {
          rec.expectedVol = toVal;
          rec.duckedVol = toVal;
          rec.ramping = false;
        }
      }
    }, stepMs);
    if (rec) {
      rec.ramping = true;
      rec.expectedVol = fromVal;
    }
  }

  const handledVideos = new Set();
  const items = [];
  let alreadyCount = 0;

  // 1. YouTube & YouTube Music players (#movie_player, #shorts-player, .html5-video-player).
  const ytCandidates = new Set();
  for (const id of ['movie_player', 'shorts-player']) {
    const el = document.getElementById(id);
    if (el) ytCandidates.add(el);
  }
  try {
    for (const el of document.querySelectorAll('.html5-video-player')) {
      ytCandidates.add(el);
    }
  } catch (_) {}

  for (const player of ytCandidates) {
    if (typeof player.getVolume !== 'function' || typeof player.setVolume !== 'function') {
      continue;
    }
    const innerVideos = Array.from(player.querySelectorAll('video'));
    const videoPlaying = innerVideos.some((v) => !v.paused && !v.ended);
    let ytState = -1;
    try {
      if (typeof player.getPlayerState === 'function') ytState = Number(player.getPlayerState());
    } catch (_) {}
    const isPlaying = videoPlaying || ytState === 1 || ytState === 3;
    let isMuted = false;
    try {
      if (typeof player.isMuted === 'function') isMuted = Boolean(player.isMuted());
    } catch (_) {}
    if (!isPlaying || isMuted) continue;

    for (const v of innerVideos) handledVideos.add(v);

    if (store.yt.has(player)) {
      alreadyCount += 1;
      continue;
    }

    // Cancel any ongoing restore ramp and recover original volume if interrupted mid-restore.
    let origVol = 0;
    const prevAnim = store.anims.get(player);
    if (prevAnim && Number.isFinite(prevAnim.restoreTarget)) {
      origVol = Math.round(prevAnim.restoreTarget);
    }
    cancelAnim(player);

    let curVol = 0;
    try {
      curVol = Math.round(Number(player.getVolume()));
    } catch (_) {
      continue;
    }
    if (!origVol || origVol <= 0) origVol = curVol;
    if (!Number.isFinite(origVol) || origVol <= 0) continue;

    const targetVol = Math.max(1, Math.round((origVol * level) / 100));
    if (targetVol >= origVol) continue;

    const rec = {
      origVol,
      duckedVol: targetVol,
      expectedVol: targetVol,
      origMuted: false,
      ramping: false,
    };

    try {
      if (fade >= 30) {
        startRamp(
          player,
          curVol,
          targetVol,
          fade,
          (v) => player.setVolume(v),
          () => Math.round(Number(player.getVolume())),
          true,
          rec
        );
      } else {
        player.setVolume(targetVol);
        try {
          const rb = Math.round(Number(player.getVolume()));
          if (Number.isFinite(rb)) {
            rec.duckedVol = rb;
            rec.expectedVol = rb;
          }
        } catch (_) {}
      }
    } catch (_) {
      continue;
    }

    // Gently wake YouTube's own controls when visible so the slider move is visible.
    if (document.visibilityState === 'visible') {
      try {
        if (typeof player.wakeUpControls === 'function') {
          player.wakeUpControls();
        }
      } catch (_) {}
    }

    store.yt.set(player, rec);
    items.push({ kind: 'youtube', orig: origVol, ducked: rec.duckedVol });
  }

  // 2. Generic HTML5 <video> and <audio> elements (including open shadow roots).
  const mediaEls = [];
  const seenRoots = new Set();
  function collectMedia(root, depth) {
    if (!root || seenRoots.has(root) || depth > 4) return;
    seenRoots.add(root);
    try {
      for (const m of root.querySelectorAll('video, audio')) {
        mediaEls.push(m);
      }
      for (const el of root.querySelectorAll('*')) {
        if (el.shadowRoot) collectMedia(el.shadowRoot, depth + 1);
      }
    } catch (_) {}
  }
  collectMedia(document, 0);

  for (const el of mediaEls) {
    if (handledVideos.has(el)) continue;
    if (el.paused || el.ended || el.muted || !(el.volume > 0)) continue;

    if (store.html5.has(el)) {
      alreadyCount += 1;
      continue;
    }

    let origVol = 0;
    const prevAnim = store.anims.get(el);
    if (prevAnim && Number.isFinite(prevAnim.restoreTarget)) {
      origVol = Number(prevAnim.restoreTarget);
    }
    cancelAnim(el);

    const curVol = Number(el.volume);
    if (!origVol || origVol <= 0) origVol = curVol;
    if (!Number.isFinite(origVol) || origVol <= 0) continue;

    const targetVol = Math.max(0.01, Math.round(origVol * level) / 100);
    if (targetVol >= origVol - 0.005) continue;

    const rec = {
      origVol,
      duckedVol: targetVol,
      expectedVol: targetVol,
      origMuted: false,
      ramping: false,
    };

    try {
      if (fade >= 30) {
        startRamp(
          el,
          curVol,
          targetVol,
          fade,
          (v) => { el.volume = v; },
          () => Number(el.volume),
          false,
          rec
        );
      } else {
        el.volume = targetVol;
        const actualDucked = Number.isFinite(el.volume) ? Number(el.volume) : targetVol;
        rec.duckedVol = actualDucked;
        rec.expectedVol = actualDucked;
      }
    } catch (_) {
      continue;
    }

    store.html5.set(el, rec);
    items.push({
      kind: 'html5',
      orig: Math.round(origVol * 100),
      ducked: Math.round(rec.duckedVol * 100),
    });
  }

  return { count: items.length + alreadyCount, newly_ducked: items.length, items };
}

// Executed inside the page MAIN world to restore ducked players smoothly while
// respecting any manual volume or mute changes the user made during ducking.
function restoreInPage(fadeMs) {
  const store = window.__foggDuck;
  if (!store) return { restored: 0, skipped_manual: 0, manual_levels: [] };
  if (!(store.anims instanceof Map)) store.anims = new Map();
  const fade = Math.max(0, Math.min(3000, Math.round(Number(fadeMs) || 0)));

  function cancelAnim(target) {
    const prev = store.anims.get(target);
    if (prev) {
      if (prev.timer) clearInterval(prev.timer);
      store.anims.delete(target);
    }
  }

  function startRestoreRamp(target, fromVal, toVal, durationMs, setter, getter, isInt) {
    cancelAnim(target);
    if (durationMs < 30 || Math.abs(toVal - fromVal) < (isInt ? 1 : 0.005)) {
      setter(toVal);
      return;
    }
    const startTs = performance.now();
    const stepMs = 25;
    let lastWritten = fromVal;
    const token = { timer: null, restoreTarget: toVal };
    store.anims.set(target, token);
    token.timer = setInterval(() => {
      if (store.anims.get(target) !== token) {
        clearInterval(token.timer);
        return;
      }
      try {
        const cur = getter();
        const tol = isInt ? 4 : 0.04;
        if (Number.isFinite(cur) && Math.abs(cur - lastWritten) > tol) {
          clearInterval(token.timer);
          store.anims.delete(target);
          return;
        }
      } catch (_) {}
      const elapsed = performance.now() - startTs;
      const t = Math.min(1, elapsed / durationMs);
      // Smooth ease-in-out sine curve for a gentle fade back up.
      const eased = 0.5 - 0.5 * Math.cos(Math.PI * t);
      let nextVal = fromVal + (toVal - fromVal) * eased;
      nextVal = isInt ? Math.round(nextVal) : Math.max(0, Math.min(1, Math.round(nextVal * 1000) / 1000));
      try {
        setter(nextVal);
        lastWritten = nextVal;
      } catch (_) {
        clearInterval(token.timer);
        store.anims.delete(target);
        return;
      }
      if (t >= 1) {
        clearInterval(token.timer);
        store.anims.delete(target);
      }
    }, stepMs);
  }

  let restored = 0;
  let skippedManual = 0;
  const manualLevels = [];

  if (store.yt instanceof Map) {
    for (const [player, rec] of Array.from(store.yt.entries())) {
      store.yt.delete(player);
      cancelAnim(player);
      if (!player || !player.isConnected) continue;
      if (typeof player.getVolume !== 'function' || typeof player.setVolume !== 'function') {
        continue;
      }
      let curVol = rec.duckedVol;
      let curMuted = false;
      try {
        curVol = Math.round(Number(player.getVolume()));
        if (typeof player.isMuted === 'function') curMuted = Boolean(player.isMuted());
      } catch (_) {
        continue;
      }
      const refVol = rec.ramping && Number.isFinite(rec.expectedVol) ? rec.expectedVol : rec.duckedVol;
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = rec.ramping ? Math.max(4, Math.round(diff * 0.25)) : Math.min(2, Math.max(0, diff - 1));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - refVol) > tol) {
        skippedManual += 1;
        if (!curMuted && curMuted === Boolean(rec.origMuted) && rec.origVol > 0 && curVol > 0 && curVol < rec.origVol * 0.98) {
          manualLevels.push(Math.max(5, Math.min(99, Math.round((curVol / rec.origVol) * 100))));
        }
        continue;
      }
      try {
        startRestoreRamp(
          player,
          curVol,
          rec.origVol,
          fade,
          (v) => player.setVolume(v),
          () => Math.round(Number(player.getVolume())),
          true
        );
        restored += 1;
      } catch (_) {}
    }
  }

  if (store.html5 instanceof Map) {
    for (const [el, rec] of Array.from(store.html5.entries())) {
      store.html5.delete(el);
      cancelAnim(el);
      if (!el || !el.isConnected) continue;
      const curVol = Number(el.volume);
      const curMuted = Boolean(el.muted);
      const refVol = rec.ramping && Number.isFinite(rec.expectedVol) ? rec.expectedVol : rec.duckedVol;
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = rec.ramping ? Math.max(0.04, diff * 0.25) : Math.min(0.025, Math.max(0.005, diff * 0.4));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - refVol) > tol) {
        skippedManual += 1;
        if (!curMuted && curMuted === Boolean(rec.origMuted) && rec.origVol > 0 && curVol > 0 && curVol < rec.origVol * 0.98) {
          manualLevels.push(Math.max(5, Math.min(99, Math.round((curVol / rec.origVol) * 100))));
        }
        continue;
      }
      try {
        startRestoreRamp(
          el,
          curVol,
          rec.origVol,
          fade,
          (v) => { el.volume = v; },
          () => Number(el.volume),
          false
        );
        restored += 1;
      } catch (_) {}
    }
  }

  return { restored, skipped_manual: skippedManual, manual_levels: manualLevels };
}

// Executed inside the page MAIN world to update already-ducked players when
// the user changes `audio.duck_level` live, without overwriting manual overrides.
function reduckInPage(levelPct) {
  const store = window.__foggDuck;
  if (!store) return { updated: 0 };
  if (!(store.anims instanceof Map)) store.anims = new Map();
  const level = Math.max(5, Math.min(99, Math.round(Number(levelPct) || 25)));
  let updated = 0;

  function cancelAnim(target) {
    const prev = store.anims.get(target);
    if (prev) {
      if (prev.timer) clearInterval(prev.timer);
      store.anims.delete(target);
    }
  }

  if (store.yt instanceof Map) {
    for (const [player, rec] of Array.from(store.yt.entries())) {
      if (!player || !player.isConnected) continue;
      if (typeof player.getVolume !== 'function' || typeof player.setVolume !== 'function') continue;
      cancelAnim(player);
      let curVol = rec.duckedVol;
      let curMuted = false;
      try {
        curVol = Math.round(Number(player.getVolume()));
        if (typeof player.isMuted === 'function') curMuted = Boolean(player.isMuted());
      } catch (_) {
        continue;
      }
      const refVol = rec.ramping && Number.isFinite(rec.expectedVol) ? rec.expectedVol : rec.duckedVol;
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(2, Math.max(0, diff - 1));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - refVol) > tol) continue;
      const targetVol = Math.max(1, Math.round((rec.origVol * level) / 100));
      try {
        player.setVolume(targetVol);
        const rb = Math.round(Number(player.getVolume()));
        rec.duckedVol = Number.isFinite(rb) ? rb : targetVol;
        rec.expectedVol = rec.duckedVol;
        rec.ramping = false;
        updated += 1;
      } catch (_) {}
    }
  }

  if (store.html5 instanceof Map) {
    for (const [el, rec] of Array.from(store.html5.entries())) {
      if (!el || !el.isConnected) continue;
      cancelAnim(el);
      const curVol = Number(el.volume);
      const curMuted = Boolean(el.muted);
      const refVol = rec.ramping && Number.isFinite(rec.expectedVol) ? rec.expectedVol : rec.duckedVol;
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(0.025, Math.max(0.005, diff * 0.4));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - refVol) > tol) continue;
      const targetVol = Math.max(0.01, Math.round(rec.origVol * level) / 100);
      try {
        el.volume = targetVol;
        rec.duckedVol = Number.isFinite(el.volume) ? Number(el.volume) : targetVol;
        rec.expectedVol = rec.duckedVol;
        rec.ramping = false;
        updated += 1;
      } catch (_) {}
    }
  }

  return { updated };
}

async function handleDuck(msg) {
  const level = Math.max(5, Math.min(99, Math.round(Number(msg.level) || 25)));
  const fadeMs = Math.max(0, Math.min(2000, Math.round(Number(msg.fade_ms || 0))));
  const tabs = await chrome.tabs.query({ audible: true });
  const scriptable = tabs.filter((t) => typeof t.id === 'number' && isScriptableUrl(t.url));

  const duckedTabs = [];
  let totalCount = 0;

  await Promise.allSettled(
    scriptable.map(async (tab) => {
      try {
        const frames = await chrome.scripting.executeScript({
          target: { tabId: tab.id, allFrames: true },
          world: 'MAIN',
          func: duckInPage,
          args: [level, fadeMs],
        });
        let tabCount = 0;
        const tabItems = [];
        for (const fr of frames || []) {
          const r = fr && fr.result;
          if (!r) continue;
          tabCount += Number(r.count || 0);
          if (Array.isArray(r.items)) tabItems.push(...r.items);
        }
        if (tabCount > 0) {
          totalCount += tabCount;
          duckedTabs.push({
            tabId: tab.id,
            title: tab.title || '',
            url: tab.url || '',
            count: tabCount,
            items: tabItems,
          });
        }
      } catch (_) {
        // Tab closed or restricted origin.
      }
    })
  );

  if (duckedTabs.length > 0) {
    const prev = await loadDuckedTabIds();
    await saveDuckedTabIds([...prev, ...duckedTabs.map((t) => t.tabId)]);
  }

  return {
    id: msg.id,
    ok: true,
    count: totalCount,
    ducked_tabs: duckedTabs,
  };
}

async function handleRestore(msg) {
  const fadeMs = Math.max(0, Math.min(3000, Math.round(Number(msg.fade_ms || 0))));
  const stored = await loadDuckedTabIds();
  const requested = Array.isArray(msg.tabs)
    ? msg.tabs.filter((id) => typeof id === 'number')
    : [];
  const tabIds = Array.from(new Set([...stored, ...requested]));

  let restored = 0;
  let skippedManual = 0;
  const manualLevels = [];

  await Promise.allSettled(
    tabIds.map(async (tabId) => {
      try {
        const frames = await chrome.scripting.executeScript({
          target: { tabId, allFrames: true },
          world: 'MAIN',
          func: restoreInPage,
          args: [fadeMs],
        });
        for (const fr of frames || []) {
          const r = fr && fr.result;
          if (!r) continue;
          restored += Number(r.restored || 0);
          skippedManual += Number(r.skipped_manual || 0);
          if (Array.isArray(r.manual_levels)) manualLevels.push(...r.manual_levels);
        }
      } catch (_) {
        // Tab was closed or navigated away.
      }
    })
  );

  await saveDuckedTabIds([]);
  return {
    id: msg.id,
    ok: true,
    restored,
    skipped_manual: skippedManual,
    manual_levels: manualLevels,
  };
}

async function handleReduck(msg) {
  const level = Math.max(5, Math.min(99, Math.round(Number(msg.level) || 25)));
  const stored = await loadDuckedTabIds();
  const requested = Array.isArray(msg.tabs)
    ? msg.tabs.filter((id) => typeof id === 'number')
    : [];
  const tabIds = Array.from(new Set([...stored, ...requested]));
  let updated = 0;

  await Promise.allSettled(
    tabIds.map(async (tabId) => {
      try {
        const frames = await chrome.scripting.executeScript({
          target: { tabId, allFrames: true },
          world: 'MAIN',
          func: reduckInPage,
          args: [level],
        });
        for (const fr of frames || []) {
          const r = fr && fr.result;
          if (r) updated += Number(r.updated || 0);
        }
      } catch (_) {
        // Tab closed or restricted origin.
      }
    })
  );

  return { id: msg.id, ok: true, updated };
}

async function handleHostMessage(msg) {
  if (!msg || typeof msg !== 'object') return;
  const cmd = String(msg.cmd || '');
  try {
    if (cmd === 'ping') {
      const audible = await chrome.tabs.query({ audible: true });
      sendReply({
        id: msg.id,
        ok: true,
        browser: 'chromium',
        version: '1.1',
        audible_tabs: audible.length,
      });
      return;
    }
    if (cmd === 'duck') {
      sendReply(await handleDuck(msg));
      return;
    }
    if (cmd === 'reduck') {
      sendReply(await handleReduck(msg));
      return;
    }
    if (cmd === 'restore') {
      sendReply(await handleRestore(msg));
      return;
    }
    sendReply({ id: msg.id, ok: false, error: `unknown cmd: ${cmd}` });
  } catch (err) {
    sendReply({ id: msg.id, ok: false, error: String(err && err.message ? err.message : err) });
  }
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  const delay = reconnectDelayMs;
  reconnectDelayMs = Math.min(30000, Math.round(reconnectDelayMs * 1.8));
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    ensureConnected();
  }, delay);
}

function ensureConnected() {
  if (port) return;
  try {
    const p = chrome.runtime.connectNative(HOST_NAME);
    port = p;
    reconnectDelayMs = 1500;
    p.onMessage.addListener((msg) => {
      void handleHostMessage(msg);
    });
    p.onDisconnect.addListener(() => {
      void chrome.runtime.lastError;
      if (port === p) port = null;
      scheduleReconnect();
    });
  } catch (_) {
    port = null;
    scheduleReconnect();
  }
}

chrome.runtime.onStartup.addListener(ensureConnected);
chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 1 });
  ensureConnected();
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm && alarm.name === KEEPALIVE_ALARM) ensureConnected();
});
chrome.tabs.onUpdated.addListener((_tabId, changeInfo) => {
  if (changeInfo && changeInfo.audible !== undefined) ensureConnected();
});

chrome.alarms.create(KEEPALIVE_ALARM, { periodInMinutes: 1 });
ensureConnected();
