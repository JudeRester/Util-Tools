/*
 * telegram.js - 텔레그램 릴레이 모듈 프론트엔드
 *
 * 백엔드(services.telegram_service)의 RPC 를 호출해 봇 1:1 대화를 확인/전송한다.
 * 실시간 수신은 WebSocket 푸시(on_telegram_message/dialog_update/ws_state)를 우선 쓰고,
 * WS 가 끊겨 있는 동안 이 탭이 활성이면 15초 간격으로 /api/dialogs 폴링으로 대체한다.
 *
 * - alert/confirm/prompt 금지(모달/인라인 메시지 사용).
 * - 토큰은 입력 즉시 저장용으로만 쓰고 화면/콘솔에 남기지 않는다.
 */
(function () {
    'use strict';

    const POLL_MS = 15000;
    const DEFAULT_MAX_MEDIA = 50 * 1024 * 1024;   // v1 서버(max_media_bytes 없음)일 때 가정값
    const LOGIN = { PHONE: 'phone', CODE: 'code', PASSWORD: 'password' };

    const state = {
        inited: false,
        active: false,
        wsConnected: false,
        loginStep: LOGIN.PHONE,
        phone: '',
        dialogs: [],
        currentChatId: null,
        oldestId: null,
        pollTimer: null,
        maxMedia: DEFAULT_MAX_MEDIA,
        downloads: {},          // download_id -> { chat, msg }
        saved: {},              // "chat:msg" -> 저장 경로 (다시 그려도 "폴더 열기" 유지)
    };

    // ---- 유틸 --------------------------------------------------------------
    function $(id) { return document.getElementById(id); }

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
            { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
        ));
    }

    function rpcAvailable(name) {
        return !!(window.eel && typeof window.eel[name] === 'function');
    }

    async function rpc(name, ...args) {
        if (!rpcAvailable(name)) throw new Error('백엔드 함수를 찾을 수 없습니다: ' + name);
        return await window.eel[name](...args)();
    }

    function fmtTime(epochSec) {
        if (!epochSec && epochSec !== 0) return '';
        const d = new Date(epochSec * 1000);
        const pad = n => String(n).padStart(2, '0');
        const now = new Date();
        const sameDay = d.toDateString() === now.toDateString();
        return sameDay ? `${pad(d.getHours())}:${pad(d.getMinutes())}`
            : `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
    }

    function errText(res) {
        const msg = (res && res.message) ? res.message : '요청을 처리하지 못했습니다.';
        if (res && res.error === 'flood_wait' && res.retry_after != null) {
            return `${msg} (${res.retry_after}초 후 다시 시도)`;
        }
        return msg;
    }

    function setInline(el, text, kind) {
        if (!el) return;
        el.textContent = text || '';
        el.className = 'tg-inline-msg' + (kind ? ' ' + kind : '');
    }

    // ---- 뷰 전환 -----------------------------------------------------------
    function showView(name) {
        ['config', 'login', 'chat'].forEach(v => {
            const el = $('tg-view-' + v);
            if (el) el.classList.toggle('active', v === name);
        });
    }

    function setStatus(kind, text) {
        const dot = $('tg-status-dot');
        const txt = $('tg-status-text');
        if (dot) dot.className = 'tg-dot ' + (kind || '');
        if (txt) txt.textContent = text || '';
    }

    // ---- 상태 흐름 ---------------------------------------------------------
    async function refreshStatus() {
        let res;
        try {
            res = await rpc('telegram_status');
        } catch (e) {
            setStatus('off', '백엔드 연결 안 됨');
            showView('config');
            return;
        }
        if (!res || res.ok !== true) {
            // 릴레이 연결 실패/토큰 오류 등 → 설정으로 유도
            setStatus('off', errText(res));
            showView('config');
            return;
        }
        if (!res.logged_in) {
            setStatus('warn', '로그인 필요');
            resetLogin();
            showView('login');
            return;
        }
        const who = res.me && (res.me.username ? '@' + res.me.username : res.me.first_name) || '';
        if (Number.isInteger(res.max_media_bytes) && res.max_media_bytes > 0) state.maxMedia = res.max_media_bytes;
        setStatus(res.connected ? 'on' : 'warn', '로그인됨' + (who ? ' · ' + who : ''));
        if (!$('tg-view-chat').classList.contains('active')) showView('chat');
        await loadDialogs();
    }

    // ---- 설정 --------------------------------------------------------------
    async function loadConfigInputs() {
        try {
            const res = await rpc('telegram_get_config');
            if (res && res.ok && res.config) {
                $('tg-cfg-url').value = res.config.relay_url || '';
                $('tg-cfg-ws').value = res.config.ws_url || '';
                const st = $('tg-token-state');
                if (st) st.textContent = res.config.token_set ? '(저장됨)' : '(미설정)';
            }
        } catch (e) { /* 무시: 기본 placeholder 유지 */ }
    }

    window.tgOpenConfig = async function () {
        await loadConfigInputs();
        setInline($('tg-cfg-msg'), '', '');
        showView('config');
    };

    window.tgGoChat = function () { refreshStatus(); };

    window.tgSaveConfig = async function () {
        const url = $('tg-cfg-url').value.trim();
        const ws = $('tg-cfg-ws').value.trim();
        const tokenEl = $('tg-cfg-token');
        const token = tokenEl.value;   // 빈 문자열이면 변경 안 함(백엔드가 null 취급), 공백 입력은 그대로 전달
        try {
            const res = await rpc('telegram_save_config', url, ws, token === '' ? null : token);
            if (res && res.ok) {
                tokenEl.value = '';
                setInline($('tg-cfg-msg'), '설정을 저장했습니다.', 'ok');
                await loadConfigInputs();
                setTimeout(refreshStatus, 300);
            } else {
                setInline($('tg-cfg-msg'), errText(res), 'err');
            }
        } catch (e) {
            setInline($('tg-cfg-msg'), e.message || String(e), 'err');
        }
    };

    // ---- 로그인 ------------------------------------------------------------
    function resetLogin() {
        state.loginStep = LOGIN.PHONE;
        $('tg-login-step-phone').style.display = '';
        $('tg-login-step-code').style.display = 'none';
        $('tg-login-step-password').style.display = 'none';
        $('tg-login-btn').textContent = '코드 받기';
        setInline($('tg-login-msg'), '', '');
    }

    function setLoginStep(step) {
        state.loginStep = step;
        $('tg-login-step-code').style.display = (step === LOGIN.CODE || step === LOGIN.PASSWORD) ? '' : 'none';
        $('tg-login-step-password').style.display = (step === LOGIN.PASSWORD) ? '' : 'none';
        if (step === LOGIN.CODE) { $('tg-login-btn').textContent = '로그인'; $('tg-login-code').focus(); }
        if (step === LOGIN.PASSWORD) { $('tg-login-btn').textContent = '인증 완료'; $('tg-login-password').focus(); }
    }

    window.tgLoginAction = async function () {
        const btn = $('tg-login-btn');
        btn.disabled = true;
        try {
            if (state.loginStep === LOGIN.PHONE) {
                const phone = $('tg-login-phone').value.trim();
                if (!phone) { setInline($('tg-login-msg'), '전화번호를 입력해 주세요.', 'err'); return; }
                state.phone = phone;
                const res = await rpc('telegram_login_start', phone);
                if (res && res.ok) {
                    setInline($('tg-login-msg'), '인증 코드를 보냈습니다. 코드를 입력해 주세요.', 'ok');
                    setLoginStep(LOGIN.CODE);
                } else {
                    setInline($('tg-login-msg'), errText(res), 'err');
                }
            } else if (state.loginStep === LOGIN.CODE) {
                const code = $('tg-login-code').value.trim();
                if (!code) { setInline($('tg-login-msg'), '인증 코드를 입력해 주세요.', 'err'); return; }
                const res = await rpc('telegram_login_confirm', state.phone, code, null);
                if (res && res.ok && res.logged_in) {
                    setInline($('tg-login-msg'), '로그인되었습니다.', 'ok');
                    setTimeout(refreshStatus, 300);
                } else if (res && res.error === 'login_password_required') {
                    setInline($('tg-login-msg'), '2단계 인증 비밀번호를 입력해 주세요.', 'ok');
                    setLoginStep(LOGIN.PASSWORD);
                } else {
                    setInline($('tg-login-msg'), errText(res), 'err');
                }
            } else if (state.loginStep === LOGIN.PASSWORD) {
                const pw = $('tg-login-password').value;
                if (!pw) { setInline($('tg-login-msg'), '비밀번호를 입력해 주세요.', 'err'); return; }
                const res = await rpc('telegram_login_confirm', state.phone, null, pw);
                if (res && res.ok && res.logged_in) {
                    setInline($('tg-login-msg'), '로그인되었습니다.', 'ok');
                    setTimeout(refreshStatus, 300);
                } else {
                    setInline($('tg-login-msg'), errText(res), 'err');
                }
            }
        } catch (e) {
            setInline($('tg-login-msg'), e.message || String(e), 'err');
        } finally {
            btn.disabled = false;
        }
    };

    // ---- 로그아웃 모달 -----------------------------------------------------
    window.tgOpenLogoutModal = function () {
        const m = $('tg-logout-modal');
        if (m) { setInline($('tg-logout-msg'), '', ''); m.classList.add('show'); }
    };
    window.tgCloseLogoutModal = function () {
        const m = $('tg-logout-modal');
        if (m) m.classList.remove('show');
    };
    window.tgLogoutConfirm = async function () {
        try {
            const res = await rpc('telegram_logout');
            if (res && res.ok) {
                window.tgCloseLogoutModal();
                state.currentChatId = null;
                refreshStatus();
            } else {
                setInline($('tg-logout-msg'), errText(res), 'err');
            }
        } catch (e) {
            setInline($('tg-logout-msg'), e.message || String(e), 'err');
        }
    };

    // ---- 대화 목록 ---------------------------------------------------------
    async function loadDialogs() {
        let res;
        try {
            res = await rpc('telegram_dialogs');
        } catch (e) { return; }
        if (!res || res.ok !== true) {
            if (res && res.error === 'not_logged_in') { refreshStatus(); }
            return;
        }
        state.dialogs = res.dialogs || [];
        renderDialogs();
        updateTabBadge();
    }

    function renderDialogs() {
        const box = $('tg-dialogs');
        if (!box) return;
        if (!state.dialogs.length) {
            box.innerHTML = '<div class="tg-empty">봇과의 1:1 대화가 없습니다.</div>';
            return;
        }
        box.innerHTML = state.dialogs.map(d => {
            const title = esc(d.title || d.username || d.chat_id);
            const preview = d.last_message ? esc(d.last_message.text || '') : '';
            const badge = d.unread > 0 ? `<span class="tg-badge">${d.unread > 99 ? '99+' : d.unread}</span>` : '';
            const active = d.chat_id === state.currentChatId ? ' active' : '';
            return `<div class="tg-dialog${active}" data-chat="${esc(d.chat_id)}" onclick="tgOpenDialog('${esc(d.chat_id)}')">
                <div class="tg-dialog-top"><span class="tg-dialog-title">${title}</span>${badge}</div>
                <div class="tg-dialog-preview">${preview}</div>
            </div>`;
        }).join('');
    }

    function updateTabBadge() {
        const total = state.dialogs.reduce((n, d) => n + (d.unread || 0), 0);
        const btn = document.querySelector('.tab-dropdown-item[data-tab="telegram"] .item-title, .tab-btn[data-tab="telegram"] .tab-label');
        // 탭 배지는 드롭다운 항목 제목 옆에 숫자만 표시(알림 OFF, 소리/팝업 없음)
        if (!btn) return;
        const base = btn.getAttribute('data-base') || btn.textContent.replace(/\s*\(\d+\+?\)\s*$/, '');
        btn.setAttribute('data-base', base);
        btn.textContent = total > 0 ? `${base} (${total > 99 ? '99+' : total})` : base;
    }

    // ---- 메시지 ------------------------------------------------------------
    window.tgOpenDialog = async function (chatId) {
        state.currentChatId = chatId;
        state.oldestId = null;
        renderDialogs();
        const d = state.dialogs.find(x => x.chat_id === chatId);
        $('tg-conv-head').textContent = d ? (d.title || d.username || chatId) : chatId;
        $('tg-compose-input').disabled = false;
        $('tg-send-btn').disabled = false;
        $('tg-messages').innerHTML = '<div class="tg-empty">메시지를 불러오는 중…</div>';
        await loadHistory(chatId, false);
        $('tg-compose-input').focus();
    };

    async function loadHistory(chatId, prepend) {
        let res;
        try {
            res = await rpc('telegram_history', chatId, 30, prepend ? state.oldestId : null);
        } catch (e) { return; }
        if (!res || res.ok !== true) {
            if (!prepend) $('tg-messages').innerHTML = `<div class="tg-empty">${esc(errText(res))}</div>`;
            return;
        }
        const msgs = res.messages || [];
        if (msgs.length) state.oldestId = msgs[0].id;
        renderMessages(msgs, prepend);
    }

    // ---- 미디어 (contract v1.1) ----------------------------------------------
    const MEDIA_META = {
        photo: ['🖼️', '사진'], video: ['🎬', '동영상'], sticker: ['🏷️', '스티커'], voice: ['🎙️', '음성'],
        audio: ['🎵', '오디오'], document: ['📄', '문서'], location: ['📍', '위치'], contact: ['👤', '연락처'],
        other: ['📎', '미디어'],
    };

    function fmtSize(bytes) {
        if (!Number.isFinite(bytes) || bytes < 0) return '';
        if (bytes < 1024) return `${bytes} B`;
        if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
        return `${(bytes / 1048576).toFixed(1)} MB`;
    }

    function mediaKey(chat, msg) { return `${chat}:${msg}`; }

    function mediaCardHtml(chatId, m) {
        const media = m.media;
        const [icon, label] = MEDIA_META[media.type] || MEDIA_META.other;
        const name = media.file_name || label;
        const meta = [label !== name ? label : '', fmtSize(media.size)].filter(Boolean).join(' · ');
        const over = Number.isFinite(media.size) && media.size > state.maxMedia;
        let actions = '';
        if (media.downloadable && over) {
            actions = `<span class="tg-media-note">크기 한도(${Math.round(state.maxMedia / 1048576)} MB)를 넘어 받을 수 없습니다.</span>`;
        } else if (media.downloadable) {
            const saved = state.saved[mediaKey(chatId, m.id)];
            const btns = [];
            if (media.type === 'photo') btns.push('<button type="button" class="tg-media-preview-btn" onclick="tgMediaPreview(this)">미리보기</button>');
            btns.push('<button type="button" class="tg-media-save-btn" onclick="tgMediaSave(this)">저장</button>');
            if (saved) btns.push('<button type="button" class="tg-media-reveal-btn" onclick="tgMediaReveal(this)">폴더 열기</button>');
            actions = `<div class="tg-media-actions">${btns.join('')}</div>`;
        }
        return `<div class="tg-media" data-chat="${esc(chatId)}" data-msg="${esc(m.id)}" data-type="${esc(media.type)}"` +
            ` data-name="${esc(media.file_name || '')}" data-mime="${esc(media.mime || '')}">` +
            `<div class="tg-media-head"><span class="tg-media-icon">${icon}</span>` +
            `<div class="tg-media-info"><span class="tg-media-name" title="${esc(name)}">${esc(name)}</span>` +
            (meta ? `<span class="tg-media-meta">${esc(meta)}</span>` : '') + `</div></div>` +
            actions + `<div class="tg-media-status"></div><div class="tg-media-preview"></div></div>`;
    }

    function cardOf(el) { return el && el.closest ? el.closest('.tg-media') : null; }

    function findCard(chat, msg) {
        return document.querySelector(`#tg-messages .tg-media[data-chat="${CSS.escape(String(chat))}"][data-msg="${CSS.escape(String(msg))}"]`);
    }

    function setCardStatus(card, text, isErr) {
        const st = card && card.querySelector('.tg-media-status');
        if (!st) return;
        st.textContent = text || '';
        st.classList.toggle('err', !!isErr);
    }

    function suggestedName(card) {
        if (card.dataset.name) return card.dataset.name;
        const ext = { 'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif', 'image/webp': '.webp',
            'video/mp4': '.mp4', 'audio/ogg': '.ogg', 'audio/mpeg': '.mp3', 'application/pdf': '.pdf' }[card.dataset.mime] || '.bin';
        return `${card.dataset.type || 'media'}_${card.dataset.chat}_${card.dataset.msg}${ext}`;
    }

    window.tgMediaPreview = async function (btn) {
        const card = cardOf(btn);
        if (!card) return;
        btn.disabled = true;
        setCardStatus(card, '불러오는 중…');
        try {
            const res = await rpc('telegram_media_preview', card.dataset.chat, card.dataset.msg);
            if (res && res.ok && res.data_url) {
                const box = card.querySelector('.tg-media-preview');
                const img = document.createElement('img');
                img.alt = card.dataset.name || '사진';
                img.src = res.data_url;
                img.addEventListener('click', () => img.classList.toggle('expanded'));
                box.replaceChildren(img);
                setCardStatus(card, '');
                btn.remove();
                const msgs = $('tg-messages');
                if (msgs && msgs.lastElementChild && msgs.lastElementChild.contains(card)) msgs.scrollTop = msgs.scrollHeight;
            } else {
                setCardStatus(card, errText(res), true);
                btn.disabled = false;
            }
        } catch (e) {
            setCardStatus(card, e.message || String(e), true);
            btn.disabled = false;
        }
    };

    window.tgMediaSave = async function (btn) {
        const card = cardOf(btn);
        if (!card) return;
        btn.disabled = true;
        try {
            const res = await rpc('telegram_media_download', card.dataset.chat, card.dataset.msg, suggestedName(card));
            if (res && res.ok && res.status === 'started') {
                state.downloads[res.download_id] = { chat: card.dataset.chat, msg: card.dataset.msg };
                setCardStatus(card, '받는 중…');
                return;   // 완료 이벤트에서 버튼을 되살린다
            }
            if (!(res && res.ok && res.status === 'cancelled')) setCardStatus(card, errText(res), true);
        } catch (e) {
            setCardStatus(card, e.message || String(e), true);
        }
        btn.disabled = false;
    };

    window.tgMediaReveal = async function (btn) {
        const card = cardOf(btn);
        if (!card) return;
        const path = state.saved[mediaKey(card.dataset.chat, card.dataset.msg)];
        if (!path) return;
        try {
            const res = await rpc('telegram_reveal_file', path);
            if (!(res && res.ok)) setCardStatus(card, errText(res), true);
        } catch (e) {
            setCardStatus(card, e.message || String(e), true);
        }
    };

    function onMediaProgress(data) {
        const dl = data && state.downloads[data.download_id];
        if (!dl) return;
        const card = findCard(dl.chat, dl.msg);
        if (!card) return;
        const pct = data.total ? ` ${Math.floor((data.received / data.total) * 100)}%` : '';
        setCardStatus(card, `받는 중…${pct} (${fmtSize(data.received)}${data.total ? ' / ' + fmtSize(data.total) : ''})`);
    }

    function onMediaDone(data) {
        const dl = data && state.downloads[data.download_id];
        if (!dl) return;
        delete state.downloads[data.download_id];
        const card = findCard(dl.chat, dl.msg);
        if (data.ok) state.saved[mediaKey(dl.chat, dl.msg)] = data.path;
        if (!card) return;
        const save = card.querySelector('.tg-media-save-btn');
        if (save) save.disabled = false;
        if (data.ok) {
            setCardStatus(card, `저장했습니다: ${data.path}`);
            const actions = card.querySelector('.tg-media-actions');
            if (actions && !actions.querySelector('.tg-media-reveal-btn')) {
                actions.insertAdjacentHTML('beforeend', '<button type="button" class="tg-media-reveal-btn" onclick="tgMediaReveal(this)">폴더 열기</button>');
            }
        } else {
            setCardStatus(card, errText(data), true);
        }
    }

    function msgHtml(m, chatId) {
        const cls = m.out ? 'out' : 'in';
        const chat = chatId != null ? chatId : state.currentChatId;
        let buttons = '';
        if (Array.isArray(m.buttons) && m.buttons.length) {
            buttons = '<div class="tg-msg-buttons">' + m.buttons.flat().map(
                b => `<span class="tg-msg-btn">${esc(b.text || '')}</span>`
            ).join('') + '</div>';
        }
        // 미디어가 있으면 플레이스홀더 텍스트 대신 카드 + 캡션을 그린다
        const hasMedia = m.media && typeof m.media === 'object';
        const body = hasMedia ? mediaCardHtml(chat, m) + esc(m.media.caption || '') : esc(m.text || '');
        return `<div class="tg-msg ${cls}" data-id="${esc(m.id)}">${body}${buttons}` +
            `<span class="tg-msg-time">${fmtTime(m.date)}</span></div>`;
    }

    function renderMessages(msgs, prepend) {
        const box = $('tg-messages');
        if (!box) return;
        const html = msgs.map(m => msgHtml(m)).join('');
        if (prepend) {
            const prevH = box.scrollHeight;
            box.insertAdjacentHTML('afterbegin', html);
            box.scrollTop = box.scrollHeight - prevH;
        } else {
            const older = msgs.length >= 30
                ? `<div class="tg-load-more"><button class="btn btn-xs btn-secondary" onclick="tgLoadOlder()">이전 메시지</button></div>` : '';
            box.innerHTML = older + (html || '<div class="tg-empty">메시지가 없습니다.</div>');
            box.scrollTop = box.scrollHeight;
        }
    }

    window.tgLoadOlder = function () {
        if (state.currentChatId) loadHistory(state.currentChatId, true);
    };

    function appendMessage(m) {
        const box = $('tg-messages');
        if (!box) return;
        const empty = box.querySelector('.tg-empty');
        if (empty) empty.remove();
        const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
        box.insertAdjacentHTML('beforeend', msgHtml(m));
        if (atBottom) box.scrollTop = box.scrollHeight;
    }

    window.tgSendAction = async function () {
        const input = $('tg-compose-input');
        const text = input.value;
        if (!text.trim() || !state.currentChatId) return;
        input.disabled = true;
        $('tg-send-btn').disabled = true;
        try {
            const res = await rpc('telegram_send', state.currentChatId, text);
            if (res && res.ok && res.message) {
                appendMessage(res.message);
                input.value = '';
                input.style.height = '42px';
            } else {
                if (typeof showToast === 'function') showToast('전송 실패', errText(res), '⚠️');
            }
        } catch (e) {
            if (typeof showToast === 'function') showToast('전송 오류', e.message || String(e), '⚠️');
        } finally {
            input.disabled = false;
            $('tg-send-btn').disabled = false;
            input.focus();
        }
    };

    window.tgRefreshDialogs = function () { loadDialogs(); };

    // ---- WebSocket 푸시 수신 ------------------------------------------------
    function onWsState(data) {
        state.wsConnected = !!(data && data.connected);
        // WS 가 붙으면 폴링 중단, 끊기면 (활성 탭일 때) 폴링 시작
        if (state.wsConnected) stopPolling();
        else if (state.active) startPolling();
    }

    function onMessage(data) {
        if (!data) return;
        const dlg = state.dialogs.find(d => d.chat_id === data.chat_id);
        if (dlg) {
            dlg.unread = data.unread != null ? data.unread : (dlg.unread || 0) + 1;
            dlg.last_message = data.message || dlg.last_message;
        } else {
            // 새 봇 대화: 다음 목록 갱신에서 채워진다
            loadDialogs();
        }
        renderDialogs();
        updateTabBadge();
        if (data.chat_id === state.currentChatId && data.message) {
            appendMessage(data.message);
            if (dlg) dlg.unread = 0;   // 열려 있는 대화는 읽음 처리
        }
    }

    function onDialogUpdate(data) {
        if (!data) return;
        const dlg = state.dialogs.find(d => d.chat_id === data.chat_id);
        if (dlg) { dlg.unread = data.unread != null ? data.unread : dlg.unread; }
        renderDialogs();
        updateTabBadge();
    }

    // ---- 폴링(WS 끊김 대체) ------------------------------------------------
    function startPolling() {
        if (state.pollTimer) return;
        state.pollTimer = setInterval(() => {
            if (state.active && !state.wsConnected) loadDialogs();
        }, POLL_MS);
    }
    function stopPolling() {
        if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
    }

    // ---- 수명 주기 (app.js 가 호출) ----------------------------------------
    function bindOnce() {
        const input = $('tg-compose-input');
        if (input && !input._tgBound) {
            input._tgBound = true;
            input.addEventListener('keydown', ev => {
                if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); window.tgSendAction(); }
            });
            input.addEventListener('input', () => {
                input.style.height = '42px';
                input.style.height = Math.min(input.scrollHeight, 120) + 'px';
            });
        }
    }

    window.initTelegramTab = function () {
        state.inited = true;
        state.active = true;
        bindOnce();
        refreshStatus();
        if (!state.wsConnected) startPolling();
    };

    window.resumeTelegramTab = function () {
        state.active = true;
        refreshStatus();
        if (!state.wsConnected) startPolling();
    };

    window.teardownTelegramTab = function () {
        state.active = false;
        stopPolling();
    };

    // ---- 백엔드 푸시 핸들러 등록 (webview2/eel 공통) ------------------------
    if (window.eel && typeof window.eel.expose === 'function') {
        window.eel.expose(onMessage, 'on_telegram_message');
        window.eel.expose(onDialogUpdate, 'on_telegram_dialog_update');
        window.eel.expose(onWsState, 'on_telegram_ws_state');
        window.eel.expose(onMediaProgress, 'on_telegram_media_progress');
        window.eel.expose(onMediaDone, 'on_telegram_media_done');
    }
})();
