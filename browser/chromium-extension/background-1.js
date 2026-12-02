// Keep this filename versioned (background-1.js). Chromium caches service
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
// HTML5 media player sliders update directly and visibly.
function duckInPage(levelPct) {
  const level = Math.max(5, Math.min(99, Math.round(Number(levelPct) || 25)));
  const store = (window.__foggDuck = window.__foggDuck || {
    yt: new Map(),
    html5: new Map(),
  });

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

    let origVol = 0;
    try {
      origVol = Math.round(Number(player.getVolume()));
    } catch (_) {
      continue;
    }
    if (!Number.isFinite(origVol) || origVol <= 0) continue;

    const targetVol = Math.max(1, Math.round((origVol * level) / 100));
    if (targetVol >= origVol) continue;

    try {
      player.setVolume(targetVol);
    } catch (_) {
      continue;
    }

    let actualDucked = targetVol;
    try {
      const rb = Math.round(Number(player.getVolume()));
      if (Number.isFinite(rb)) actualDucked = rb;
    } catch (_) {}

    // Gently wake YouTube's own controls when visible so the slider move is visible.
    if (document.visibilityState === 'visible') {
      try {
        if (typeof player.wakeUpControls === 'function') {
          player.wakeUpControls();
        }
      } catch (_) {}
    }

    store.yt.set(player, {
      origVol,
      duckedVol: actualDucked,
      origMuted: false,
    });
    items.push({ kind: 'youtube', orig: origVol, ducked: actualDucked });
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

    const origVol = Number(el.volume);
    if (!Number.isFinite(origVol) || origVol <= 0) continue;

    const targetVol = Math.max(0.01, Math.round(origVol * level) / 100);
    if (targetVol >= origVol - 0.005) continue;

    try {
      el.volume = targetVol;
    } catch (_) {
      continue;
    }

    const actualDucked = Number.isFinite(el.volume) ? Number(el.volume) : targetVol;
    store.html5.set(el, {
      origVol,
      duckedVol: actualDucked,
      origMuted: false,
    });
    items.push({
      kind: 'html5',
      orig: Math.round(origVol * 100),
      ducked: Math.round(actualDucked * 100),
    });
  }

  return { count: items.length + alreadyCount, newly_ducked: items.length, items };
}

// Executed inside the page MAIN world to restore ducked players while
// respecting any manual volume or mute changes the user made during ducking.
function restoreInPage() {
  const store = window.__foggDuck;
  if (!store) return { restored: 0, skipped_manual: 0, manual_levels: [] };

  let restored = 0;
  let skippedManual = 0;
  const manualLevels = [];

  if (store.yt instanceof Map) {
    for (const [player, rec] of Array.from(store.yt.entries())) {
      store.yt.delete(player);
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
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(2, Math.max(0, diff - 1));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - rec.duckedVol) > tol) {
        skippedManual += 1;
        if (!curMuted && curMuted === Boolean(rec.origMuted) && rec.origVol > 0 && curVol > 0 && curVol < rec.origVol * 0.98) {
          manualLevels.push(Math.max(5, Math.min(99, Math.round((curVol / rec.origVol) * 100))));
        }
        continue;
      }
      try {
        player.setVolume(rec.origVol);
        restored += 1;
      } catch (_) {}
    }
  }

  if (store.html5 instanceof Map) {
    for (const [el, rec] of Array.from(store.html5.entries())) {
      store.html5.delete(el);
      if (!el || !el.isConnected) continue;
      const curVol = Number(el.volume);
      const curMuted = Boolean(el.muted);
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(0.025, Math.max(0.005, diff * 0.4));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - rec.duckedVol) > tol) {
        skippedManual += 1;
        if (!curMuted && curMuted === Boolean(rec.origMuted) && rec.origVol > 0 && curVol > 0 && curVol < rec.origVol * 0.98) {
          manualLevels.push(Math.max(5, Math.min(99, Math.round((curVol / rec.origVol) * 100))));
        }
        continue;
      }
      try {
        el.volume = rec.origVol;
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
  const level = Math.max(5, Math.min(99, Math.round(Number(levelPct) || 25)));
  let updated = 0;

  if (store.yt instanceof Map) {
    for (const [player, rec] of Array.from(store.yt.entries())) {
      if (!player || !player.isConnected) continue;
      if (typeof player.getVolume !== 'function' || typeof player.setVolume !== 'function') continue;
      let curVol = rec.duckedVol;
      let curMuted = false;
      try {
        curVol = Math.round(Number(player.getVolume()));
        if (typeof player.isMuted === 'function') curMuted = Boolean(player.isMuted());
      } catch (_) {
        continue;
      }
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(2, Math.max(0, diff - 1));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - rec.duckedVol) > tol) continue;
      const targetVol = Math.max(1, Math.round((rec.origVol * level) / 100));
      try {
        player.setVolume(targetVol);
        const rb = Math.round(Number(player.getVolume()));
        rec.duckedVol = Number.isFinite(rb) ? rb : targetVol;
        updated += 1;
      } catch (_) {}
    }
  }

  if (store.html5 instanceof Map) {
    for (const [el, rec] of Array.from(store.html5.entries())) {
      if (!el || !el.isConnected) continue;
      const curVol = Number(el.volume);
      const curMuted = Boolean(el.muted);
      const diff = Math.abs(rec.origVol - rec.duckedVol);
      const tol = Math.min(0.025, Math.max(0.005, diff * 0.4));
      if (curMuted !== Boolean(rec.origMuted) || Math.abs(curVol - rec.duckedVol) > tol) continue;
      const targetVol = Math.max(0.01, Math.round(rec.origVol * level) / 100);
      try {
        el.volume = targetVol;
        rec.duckedVol = Number.isFinite(el.volume) ? Number(el.volume) : targetVol;
        updated += 1;
      } catch (_) {}
    }
  }

  return { updated };
}

async function handleDuck(msg) {
  const level = Math.max(5, Math.min(99, Math.round(Number(msg.level) || 25)));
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
          args: [level],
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
        version: '1.0',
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
