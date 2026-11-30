// ==UserScript==
// @name         YouTube Python Bilingual Subtitles
// @namespace    http://tampermonkey.net/
// @version      5.1
// @description  Low-CPU ZhuZhu style + hides subtitles during YouTube Ads (.ad-showing)
// @match        https://www.youtube.com/*
// @grant        GM_xmlhttpRequest
// @grant        unsafeWindow
// @connect      127.0.0.1
// @run-at       document-start
// ==/UserScript==
(function () {
    'use strict';
    const API_BASE = 'http://127.0.0.1:8765/subs';
    const PING_BASE = 'http://127.0.0.1:8765/ping';
    const win = typeof unsafeWindow !== 'undefined' ? unsafeWindow : window;
    let currentVid = null;
    let cues = [];
    let enabled = true;
    let pureChinese = localStorage.getItem('py_sub_pure_zh') !== '0';
    let ratioScale = parseFloat(localStorage.getItem('py_sub_ratio_scale') || '1.0');
    if (!Number.isFinite(ratioScale) || ratioScale < 0.5 || ratioScale > 3.0) ratioScale = 1.0;
    let lastCueIdx = -1;
    let lastShownZh = '';
    let boundVideo = null;
    let pollTimer = null;
    let resizeObs = null;
    const capturedSubs = {};
    const doneVids = {};
    const sendingVids = {};
    function isAdPlaying() {
        const player = document.getElementById('movie_player');
        return !!(player && (player.classList.contains('ad-showing') || player.classList.contains('ad-interrupting')));
    }
    function injectHideNativeCaptionsStyle() {
        if (document.getElementById('py-sub-hide-native-css')) return;
        const style = document.createElement('style');
        style.id = 'py-sub-hide-native-css';
        style.textContent = `.ytp-caption-window-container,#ytp-caption-window-container,.caption-window{opacity:0!important;pointer-events:none!important;}`;
        (document.head || document.documentElement).appendChild(style);
    }
    function applyFontStyle() {
        const player = document.getElementById('movie_player');
        const box = document.getElementById('py-bilingual-sub-box');
        const zhEl = document.getElementById('py-sub-zh');
        const enEl = document.getElementById('py-sub-en');
        if (!player || !box || !zhEl || !enEl) return;
        const h = player.clientHeight || 480;
        const zhPx = Math.max(16, Math.round(h * 0.072 * ratioScale));
        const d = Math.max(1, Math.round(zhPx * 0.04));
        box.style.bottom = `${Math.max(10, Math.round(h * 0.035))}px`;
        zhEl.style.fontSize = `${zhPx}px`;
        zhEl.style.textShadow = `0 0 ${d+1}px #000, ${d}px ${d}px 2px #000, -${d}px -${d}px 2px #000, ${d}px -${d}px 2px #000, -${d}px ${d}px 2px #000`;
        const enPx = Math.max(12, Math.round(zhPx * 0.62));
        enEl.style.fontSize = `${enPx}px`;
        enEl.style.display = pureChinese ? 'none' : 'block';
    }
    function getVideoId() {
        return location.pathname === '/watch' ? new URLSearchParams(location.search).get('v') : null;
    }
    function ensureOverlay() {
        injectHideNativeCaptionsStyle();
        const player = document.getElementById('movie_player');
        if (!player) return null;
        let box = document.getElementById('py-bilingual-sub-box');
        if (!box) {
            box = document.createElement('div');
            box.id = 'py-bilingual-sub-box';
            Object.assign(box.style, {
                position: 'absolute', bottom: '24px', left: '50%', transform: 'translateX(-50%)',
                zIndex: '60', pointerEvents: 'none', textAlign: 'center', width: '92%',
                padding: '0 8px', background: 'transparent', lineHeight: '1.28', display: 'none',
            });
            const zhEl = document.createElement('div');
            zhEl.id = 'py-sub-zh';
            Object.assign(zhEl.style, {
                fontFamily: '"Microsoft YaHei", "PingFang SC", "Hiragino Sans GB", sans-serif',
                fontWeight: '400', color: '#F2F2F2', letterSpacing: '0.04em', wordBreak: 'break-word',
            });
            const enEl = document.createElement('div');
            enEl.id = 'py-sub-en';
            Object.assign(enEl.style, {
                fontFamily: 'Arial, sans-serif', fontWeight: '400', color: '#FFE066',
                textShadow: '0 1px 3px #000', marginTop: '3px',
            });
            box.appendChild(zhEl); box.appendChild(enEl);
            player.appendChild(box);
            applyFontStyle();
            if (!resizeObs && typeof ResizeObserver !== 'undefined') {
                resizeObs = new ResizeObserver(() => applyFontStyle());
                resizeObs.observe(player);
            }
        }
        let bar = document.getElementById('py-sub-ctrl-bar');
        if (!bar) {
            bar = document.createElement('div');
            bar.id = 'py-sub-ctrl-bar';
            Object.assign(bar.style, {
                position: 'absolute', top: '14px', right: '14px', zIndex: '61',
                display: 'flex', gap: '4px', alignItems: 'center',
            });
            const mkBtn = (text) => {
                const b = document.createElement('button');
                b.textContent = text;
                Object.assign(b.style, {
                    padding: '4px 8px', fontSize: '12px', borderRadius: '5px',
                    border: '1px solid rgba(255,255,255,0.28)', background: 'rgba(0,0,0,0.6)',
                    color: '#fff', cursor: 'pointer',
                });
                return b;
            };
            const btn = mkBtn('Sub: Init');
            btn.id = 'py-sub-toggle-btn';
            btn.onclick = (e) => {
                e.stopPropagation();
                if (cues.length === 0) {
                    if (!isAdPlaying()) {
                        const ccBtn = document.querySelector('.ytp-subtitles-button');
                        if (ccBtn) ccBtn.click();
                    }
                    return;
                }
                enabled = !enabled;
                btn.textContent = enabled ? `Sub: ON (${cues.length})` : 'Sub: OFF';
                if (!enabled) box.style.display = 'none';
                lastCueIdx = -1;
                renderCueAtCurrentTime();
            };
            const btnMinus = mkBtn('A-');
            btnMinus.onclick = (e) => {
                e.stopPropagation();
                ratioScale = Math.max(0.5, +(ratioScale - 0.1).toFixed(2));
                localStorage.setItem('py_sub_ratio_scale', String(ratioScale));
                applyFontStyle();
            };
            const btnPlus = mkBtn('A+');
            btnPlus.onclick = (e) => {
                e.stopPropagation();
                ratioScale = Math.min(3.0, +(ratioScale + 0.1).toFixed(2));
                localStorage.setItem('py_sub_ratio_scale', String(ratioScale));
                applyFontStyle();
            };
            const btnLang = mkBtn(pureChinese ? 'CN' : 'CN+EN');
            btnLang.onclick = (e) => {
                e.stopPropagation();
                pureChinese = !pureChinese;
                localStorage.setItem('py_sub_pure_zh', pureChinese ? '1' : '0');
                btnLang.textContent = pureChinese ? 'CN' : 'CN+EN';
                applyFontStyle();
            };
            bar.appendChild(btn); bar.appendChild(btnMinus); bar.appendChild(btnPlus); bar.appendChild(btnLang);
            player.appendChild(bar);
        }
        return { box, btn: document.getElementById('py-sub-toggle-btn') };
    }
    function findCueIndex(ms) {
        let lo = 0, hi = cues.length - 1;
        while (lo <= hi) {
            const mid = (lo + hi) >> 1;
            if (ms < cues[mid].start_ms) hi = mid - 1;
            else if (ms > cues[mid].end_ms) lo = mid + 1;
            else return mid;
        }
        return -1;
    }
    function renderCueAtCurrentTime() {
        const box = document.getElementById('py-bilingual-sub-box');
        if (!box) return;
        if (!enabled || cues.length === 0 || isAdPlaying()) {
            if (box.style.display !== 'none') {
                box.style.display = 'none';
                lastCueIdx = -1;
                lastShownZh = '';
            }
            return;
        }
        const video = boundVideo || document.querySelector('video.html5-main-video');
        if (!video) return;
        const idx = findCueIndex(video.currentTime * 1000);
        if (idx === -1) {
            if (lastCueIdx !== -1) { box.style.display = 'none'; lastCueIdx = -1; lastShownZh = ''; }
            return;
        }
        const zh = cues[idx].zh || cues[idx].en || '';
        if (idx === lastCueIdx && zh === lastShownZh) return;
        lastCueIdx = idx;
        lastShownZh = zh;
        document.getElementById('py-sub-zh').textContent = zh;
        document.getElementById('py-sub-en').textContent = cues[idx].en || '';
        box.style.display = 'block';
    }
    function bindVideoEvents() {
        const video = document.querySelector('video.html5-main-video');
        if (!video || video === boundVideo) return;
        if (boundVideo) {
            boundVideo.removeEventListener('timeupdate', renderCueAtCurrentTime);
            boundVideo.removeEventListener('seeked', renderCueAtCurrentTime);
        }
        boundVideo = video;
        video.addEventListener('timeupdate', renderCueAtCurrentTime);
        video.addEventListener('seeked', renderCueAtCurrentTime);
    }
    function gmRequest(method, url, bodyObj) {
        return new Promise((resolve, reject) => {
            GM_xmlhttpRequest({
                method, url,
                headers: bodyObj ? { 'Content-Type': 'application/json' } : {},
                data: bodyObj ? JSON.stringify(bodyObj) : undefined,
                timeout: 180000,
                onload: (resp) => resolve(resp),
                onerror: (err) => reject(err),
                ontimeout: () => reject(new Error('timeout')),
            });
        });
    }
    function applyServerPayload(vid, data) {
        if (vid !== currentVid) return;
        cues = data.cues || [];
        const ui = ensureOverlay();
        if (data.status === 'done') {
            doneVids[vid] = true;
            if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
            if (ui) ui.btn.textContent = enabled ? `Sub: ON (${cues.length})` : 'Sub: OFF';
        } else {
            if (ui) ui.btn.textContent = enabled ? `Sub: ${data.done || 0}/${data.total || cues.length}` : 'Sub: OFF';
            startPollingProgress(vid);
        }
        bindVideoEvents();
        renderCueAtCurrentTime();
    }
    function startPollingProgress(vid) {
        if (pollTimer) return;
        pollTimer = setInterval(async () => {
            if (vid !== currentVid || doneVids[vid]) {
                clearInterval(pollTimer); pollTimer = null; return;
            }
            try {
                const resp = await gmRequest('GET', `${API_BASE}?v=${encodeURIComponent(vid)}&progress=1`);
                if (resp.status === 200) applyServerPayload(vid, JSON.parse(resp.responseText));
            } catch (e) {}
        }, 2000);
    }
    async function sendRawSubToPython(vid, rawSub) {
        if (!vid || !rawSub || doneVids[vid] || sendingVids[vid]) return;
        sendingVids[vid] = true;
        const ui = ensureOverlay();
        if (ui && vid === currentVid) ui.btn.textContent = 'Sub: Starting...';
        try {
            const video = document.querySelector('video.html5-main-video');
            const curMs = (video && !isAdPlaying()) ? Math.round(video.currentTime * 1000) : 0;
            const resp = await gmRequest('POST', API_BASE, { video_id: vid, raw_sub: rawSub, current_ms: curMs });
            if (vid !== currentVid) return;
            const data = JSON.parse(resp.responseText);
            if (resp.status !== 200 || data.error) {
                if (ui) ui.btn.textContent = 'Sub: Failed (F12)';
                return;
            }
            applyServerPayload(vid, data);
        } catch (err) {
            if (vid === currentVid && ui) ui.btn.textContent = 'Sub: Python Offline';
        } finally {
            sendingVids[vid] = false;
        }
    }
    function handleCapturedTimedtext(urlStr, text) {
        if (!urlStr || !text || text.trim().length < 20) return;
        if (!urlStr.includes('/api/timedtext') || urlStr.includes('tlang=')) return;
        if (isAdPlaying()) return;
        try {
            const u = new URL(urlStr, location.origin);
            const lang = (u.searchParams.get('lang') || '').toLowerCase();
            if (lang && !lang.startsWith('en')) return;
            const urlVid = u.searchParams.get('v');
            const pageVid = getVideoId();
            if (urlVid && pageVid && urlVid !== pageVid) return;
            const vid = urlVid || pageVid;
            if (!vid) return;
            capturedSubs[vid] = text;
            if (vid === currentVid && !doneVids[vid]) sendRawSubToPython(vid, text);
        } catch (e) {}
    }
    function extractXhrText(xhr) {
        const rt = xhr.responseType;
        if (rt === '' || rt === 'text') return xhr.responseText || '';
        if (rt === 'json' && xhr.response) return JSON.stringify(xhr.response);
        if (rt === 'arraybuffer' && xhr.response) return new TextDecoder('utf-8').decode(new Uint8Array(xhr.response));
        return '';
    }
    try {
        const origFetch = win.fetch;
        win.fetch = async function (input, init) {
            const url = typeof input === 'string' ? input : (input && input.url ? input.url : '');
            const resp = await origFetch.apply(this, arguments);
            if (url && url.includes('/api/timedtext') && !url.includes('tlang=')) {
                try { resp.clone().text().then(t => handleCapturedTimedtext(url, t)).catch(() => {}); } catch (e) {}
            }
            return resp;
        };
    } catch (e) {}
    try {
        const origOpen = win.XMLHttpRequest.prototype.open;
        win.XMLHttpRequest.prototype.open = function (method, url) {
            this._pySubUrl = typeof url === 'string' ? url : (url ? String(url) : '');
            return origOpen.apply(this, arguments);
        };
        const origSend = win.XMLHttpRequest.prototype.send;
        win.XMLHttpRequest.prototype.send = function () {
            if (this._pySubUrl && this._pySubUrl.includes('/api/timedtext') && !this._pySubUrl.includes('tlang=')) {
                this.addEventListener('load', function () {
                    try { handleCapturedTimedtext(this._pySubUrl, extractXhrText(this)); } catch (e) {}
                });
            }
            return origSend.apply(this, arguments);
        };
    } catch (e) {}
    function pickEnglishTrack(playerResp) {
        const tracks = playerResp?.captions?.playerCaptionsTracklistRenderer?.captionTracks;
        if (!Array.isArray(tracks) || tracks.length === 0) return null;
        const enTracks = tracks.filter(t => (t.languageCode || '').toLowerCase().startsWith('en'));
        return enTracks.length ? (enTracks.find(t => t.kind !== 'asr') || enTracks[0]) : null;
    }
    async function tryDirectTrackFetch(vid) {
        let track = null;
        for (let i = 0; i < 4; i++) {
            const mp = win.document.getElementById('movie_player');
            const pr1 = (mp && typeof mp.getPlayerResponse === 'function') ? mp.getPlayerResponse() : null;
            if (pr1 && pr1.videoDetails && pr1.videoDetails.videoId === vid) { track = pickEnglishTrack(pr1); if (track) break; }
            const pr2 = win.ytInitialPlayerResponse;
            if (pr2 && pr2.videoDetails && pr2.videoDetails.videoId === vid) { track = pickEnglishTrack(pr2); if (track) break; }
            await new Promise(r => setTimeout(r, 400));
        }
        if (!track || !track.baseUrl) return null;
        const u = new URL(track.baseUrl);
        u.searchParams.set('fmt', 'json3'); u.searchParams.delete('tlang');
        const resp = await fetch(u.toString(), { credentials: 'include' });
        if (!resp.ok) return null;
        const text = await resp.text();
        return (text && text.trim().length > 20) ? text : null;
    }
    async function loadSubtitlesForCurrentVideo(retryCount = 0) {
        const vid = getVideoId();
        if (!vid) return;
        if (!document.getElementById('movie_player')) {
            if (retryCount < 8) setTimeout(() => loadSubtitlesForCurrentVideo(retryCount + 1), 500);
            return;
        }
        if (vid === currentVid) return;
        currentVid = vid; cues = []; lastCueIdx = -1; lastShownZh = '';
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
        const ui = ensureOverlay();
        bindVideoEvents();
        if (ui) { ui.box.style.display = 'none'; ui.btn.textContent = 'Sub: Checking...'; }
        try {
            gmRequest('GET', `${PING_BASE}?v=${encodeURIComponent(vid)}`).catch(() => {});
            const cachedResp = await gmRequest('GET', `${API_BASE}?v=${encodeURIComponent(vid)}&cache_only=1`);
            if (vid !== currentVid) return;
            if (cachedResp.status === 200) {
                applyServerPayload(vid, JSON.parse(cachedResp.responseText));
                return;
            }
            if (capturedSubs[vid]) { await sendRawSubToPython(vid, capturedSubs[vid]); return; }
            const directRaw = await tryDirectTrackFetch(vid);
            if (vid !== currentVid || doneVids[vid]) return;
            if (directRaw) {
                await sendRawSubToPython(vid, directRaw);
            } else if (!isAdPlaying()) {
                const ccBtn = document.querySelector('.ytp-subtitles-button');
                if (ccBtn && ccBtn.getAttribute('aria-pressed') === 'false') {
                    ccBtn.click();
                    if (ui) ui.btn.textContent = 'Sub: Fetching CC...';
                } else if (ui) {
                    ui.btn.textContent = 'Sub: Turn ON CC';
                }
            }
        } catch (err) {
            if (vid === currentVid && ui) ui.btn.textContent = 'Sub: Python Offline';
        }
    }
    window.addEventListener('yt-navigate-finish', () => setTimeout(() => loadSubtitlesForCurrentVideo(0), 350));
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => setTimeout(() => loadSubtitlesForCurrentVideo(0), 600));
    } else {
        setTimeout(() => loadSubtitlesForCurrentVideo(0), 600);
    }
})();