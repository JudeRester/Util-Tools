/**
 * module_loader.js - 기능 모듈 프론트엔드 로더 (AppModules)
 *
 * 백엔드의 get_modules() 가 돌려주는 매니페스트 상태를 기준으로 다음을 수행한다.
 *  1. 탭 네비게이션(주 탭 버튼, 업무/뷰어 드롭다운)을 생성한다. 비활성 모듈은 표시하지 않는다.
 *  2. 패널 조각(frontend.panel)이 있는 모듈은 처음 열 때 HTML 조각과 스크립트를 불러온다 (지연 로드).
 *     패널 조각이 없는 모듈(index.html 에 정적 패널이 있는 기존 방식)은 그대로 둔다.
 *  3. 지연 로드되는 스크립트가 document.addEventListener('DOMContentLoaded', ...) 로 등록한 초기화 코드를
 *     스크립트 로드 직후에 실행한다. (이미 DOM 이 준비된 뒤에는 브라우저가 이 리스너를 호출하지 않는다.)
 *  4. 백엔드 푸시 이벤트(frontend.events)를 코어에서 먼저 수신한다. 모듈이 아직 로드되지 않았다면
 *     이벤트를 버퍼링하고 모듈을 불러온 뒤 핸들러가 등록되면 순서대로 재생한다.
 *
 * 주의: 이 파일은 Eel 의 정적 스캔(JS 소스에서 expose 호출 패턴을 찾는다)을 피하려고
 * 전달 함수를 대괄호 표기(eel['expose'])로만 참조한다. 모듈 스크립트의 expose 호출은 그대로 스캔된다.
 */
(function () {
    'use strict';

    // 네비게이션 드롭다운 그룹 (셸 UI 정의. 모듈이 아니라 화면 구조다)
    const NAV_GROUPS = {
        workspace: {
            dropdownId: 'workspace-dropdown', buttonId: 'workspace-tab-btn', iconId: 'workspace-tab-icon',
            labelId: 'workspace-tab-label', menuId: 'workspace-dropdown-menu', toggleFn: 'toggleWorkspaceDropdown',
            title: '업무 & 협업', defaultIcon: '💼', defaultLabel: '업무 & 협업'
        },
        viewer: {
            dropdownId: 'viewer-diagram-dropdown', buttonId: 'viewer-diagram-tab-btn', iconId: 'viewer-diagram-icon',
            labelId: 'viewer-diagram-label', menuId: 'viewer-diagram-menu', toggleFn: 'toggleViewerDiagramDropdown',
            title: '파일 뷰어 & 다이어그램', defaultIcon: '📊', defaultLabel: '뷰어 / 다이어그램'
        }
    };
    const MAX_BUFFERED_EVENTS = 200;
    const MAX_EARLY_EVENT_NAMES = 100;

    const state = {
        available: false,
        modules: [],
        byId: {},
        byTab: {},
        loading: new Map(),      // moduleId -> Promise
        scripts: new Map(),      // src -> Promise
        scriptQueue: Promise.resolve(),
        lateListeners: null      // 현재 실행 중인 지연 스크립트가 등록한 DOMContentLoaded 리스너
    };

    function esc(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g, m => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        }[m]));
    }

    function escJs(value) {
        return String(value == null ? '' : value).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
    }

    // ------------------------------------------------------------------
    // 스크립트 로딩
    // ------------------------------------------------------------------
    const nativeDocAddEventListener = document.addEventListener.bind(document);
    document.addEventListener = function (type, listener, options) {
        if (type === 'DOMContentLoaded' && state.lateListeners && document.readyState !== 'loading') {
            state.lateListeners.push(listener);
            return;
        }
        return nativeDocAddEventListener(type, listener, options);
    };

    function runLateListeners(listeners) {
        listeners.forEach(listener => {
            try {
                const event = new Event('DOMContentLoaded');
                if (typeof listener === 'function') listener.call(document, event);
                else if (listener && typeof listener.handleEvent === 'function') listener.handleEvent(event);
            } catch (err) {
                console.error('지연 로드된 모듈의 초기화 중 오류:', err);
            }
        });
    }

    function loadScript(src) {
        if (state.scripts.has(src)) return state.scripts.get(src);
        // 한 번에 하나의 스크립트만 실행해야 lateListeners 가 어느 스크립트의 것인지 구분된다.
        const promise = state.scriptQueue.then(() => new Promise((resolve, reject) => {
            const late = [];
            const el = document.createElement('script');
            el.src = src;
            el.async = false;
            el.onload = () => {
                state.lateListeners = null;
                runLateListeners(late);
                resolve();
            };
            el.onerror = () => {
                state.lateListeners = null;
                state.scripts.delete(src);
                reject(new Error('스크립트를 불러오지 못했습니다: ' + src));
            };
            state.lateListeners = late;
            document.body.appendChild(el);
        }));
        state.scriptQueue = promise.catch(() => { });
        state.scripts.set(src, promise);
        promise.catch(() => state.scripts.delete(src));
        return promise;
    }

    async function fetchFragment(url) {
        const res = await fetch(url, { cache: 'no-cache' });
        if (!res.ok) throw new Error(`패널 조각을 불러오지 못했습니다 (${res.status}): ${url}`);
        return res.text();
    }

    function isLazy(mod) {
        return !!(mod && mod.frontend && typeof mod.frontend.panel === 'string' && mod.frontend.panel);
    }

    function isDynamic(mod) {
        const f = mod && mod.frontend;
        return !!(f && ((typeof f.panel === 'string' && f.panel) || (typeof f.modals === 'string' && f.modals)));
    }

    async function mountPanel(mod) {
        if (!isLazy(mod)) return;
        const tab = mod.frontend.tab;
        if (tab && document.getElementById('tab-' + tab)) return;
        const html = await fetchFragment(mod.frontend.panel);
        const area = document.querySelector('.tab-content-area');
        if (!area) throw new Error('.tab-content-area 를 찾을 수 없습니다');
        area.insertAdjacentHTML('beforeend', html);
    }

    async function mountModals(mod) {
        const url = mod.frontend.modals;
        if (typeof url !== 'string' || !url) return;
        const root = document.getElementById('module-modals');
        if (!root) throw new Error('#module-modals 루트를 찾을 수 없습니다');
        root.insertAdjacentHTML('beforeend', await fetchFragment(url));
    }

    // 매니페스트의 스크립트는 js/ 아래의 파일 이름이다. 절대 경로/URL(blob:, http(s):, /)은 그대로 사용한다.
    function scriptUrl(name) {
        return /^(blob:|https?:|\/)/.test(name) ? name : 'js/' + name;
    }

    function ensureLoaded(moduleId) {
        const mod = state.byId[moduleId];
        if (!mod) return Promise.reject(new Error('알 수 없는 모듈: ' + moduleId));
        if (state.loading.has(moduleId)) return state.loading.get(moduleId);
        const promise = (async () => {
            if (!isDynamic(mod)) return;  // 정적 패널/스크립트를 쓰는 모듈은 이미 로드되어 있다
            await mountPanel(mod);
            await mountModals(mod);
            for (const name of (mod.frontend.scripts || [])) {
                await loadScript(scriptUrl(name));
            }
        })();
        state.loading.set(moduleId, promise);
        promise.catch(() => state.loading.delete(moduleId));  // 실패하면 다음 시도에서 다시 불러온다
        return promise;
    }

    // ------------------------------------------------------------------
    // 푸시 이벤트: 모듈 로드 전에 도착해도 놓치지 않는다
    // ------------------------------------------------------------------
    const events = new Map();  // eventName -> { moduleId, handler, buffer }
    const earlyCalls = new Map();  // 핸들러도 관리 대상 등록도 없는 이름으로 먼저 도착한 호출
    let originalExpose = null;

    function bufferEarlyCall(name, args) {
        let list = earlyCalls.get(name);
        if (!list) {
            if (earlyCalls.size >= MAX_EARLY_EVENT_NAMES) return;
            list = [];
            earlyCalls.set(name, list);
        }
        list.push(args);
        if (list.length > MAX_BUFFERED_EVENTS) list.shift();
    }

    /**
     * eel.js 는 `이름 in eel._exposed_functions` 가 거짓이면 호출을 응답 없이 버린다. 트레이에 상주하는 동안 쌓인 푸시는
     * 창이 처음 연결될 때 바로 재전송되는데, 모듈 목록을 받기 전에 도착하면 유실된다.
     * 핸들러가 아직 없는 이름의 호출을 버퍼에 쌓아 두었다가 핸들러가 등록되면 재생한다.
     */
    function installEarlyEventBuffer() {
        const eel = window.eel;
        if (!eel || !eel._exposed_functions || eel.__earlyBufferInstalled) return;
        const raw = eel._exposed_functions;
        eel._exposedFunctionsRaw = raw;
        eel._exposed_functions = new Proxy(raw, {
            has: (target, name) => typeof name === 'string',
            get: (target, name) => {
                if (name in target) return target[name];
                if (typeof name !== 'string') return undefined;
                return function () { bufferEarlyCall(name, Array.prototype.slice.call(arguments)); };
            }
        });
        eel.__earlyBufferInstalled = true;
    }

    function hasNativeHandler(name) {
        const raw = window.eel && (window.eel._exposedFunctionsRaw || window.eel._exposed_functions);
        return !!(raw && Object.prototype.hasOwnProperty.call(raw, name));
    }

    function replayEarlyCalls(name, handler) {
        const list = earlyCalls.get(name);
        if (!list) return;
        earlyCalls.delete(name);
        list.forEach(args => {
            try {
                handler.apply(null, args);
            } catch (err) {
                console.error(`이벤트 핸들러 오류 (${name}):`, err);
            }
        });
    }

    function flushEvent(name) {
        const entry = events.get(name);
        if (!entry || !entry.handler) return;
        entry.buffer.splice(0).forEach(args => {
            try {
                entry.handler.apply(null, args);
            } catch (err) {
                console.error(`이벤트 핸들러 오류 (${name}):`, err);
            }
        });
    }

    function installExposePatch() {
        if (!window.eel || originalExpose) return;
        installEarlyEventBuffer();
        originalExpose = window.eel['expose'];
        window.eel['expose'] = function (fn, name) {
            const exposedName = name === undefined ? (fn && fn.name) : name;
            const entry = events.get(exposedName);
            const result = originalExpose.call(window.eel, fn, name);
            if (entry) {
                entry.handler = fn;
                flushEvent(exposedName);
            } else {
                replayEarlyCalls(exposedName, fn);
            }
            return result;
        };
    }

    function registerManagedEvents(modules) {
        if (!window.eel || !originalExpose) return;
        modules.forEach(mod => {
            ((mod.frontend && mod.frontend.events) || []).forEach(name => {
                if (hasNativeHandler(name) || events.has(name)) return;  // 정적 스크립트가 이미 등록했으면 코어가 가로채지 않는다
                const entry = { moduleId: mod.id, handler: null, buffer: [] };
                events.set(name, entry);
                const early = earlyCalls.get(name);
                if (early && early.length) {
                    earlyCalls.delete(name);
                    entry.buffer.push(...early);
                    ensureLoaded(mod.id).catch(err => console.error(`이벤트 수신 모듈 로드 실패 (${name}):`, err));
                }
                originalExpose.call(window.eel, function () {
                    const args = Array.prototype.slice.call(arguments);
                    if (entry.handler) return entry.handler.apply(null, args);
                    entry.buffer.push(args);
                    if (entry.buffer.length > MAX_BUFFERED_EVENTS) entry.buffer.shift();
                    ensureLoaded(entry.moduleId).catch(err => console.error(`이벤트 수신 모듈 로드 실패 (${name}):`, err));
                }, name);
            });
        });
    }

    // ------------------------------------------------------------------
    // 네비게이션 생성
    // ------------------------------------------------------------------
    function tabModules() {
        return state.modules.filter(m => m.enabled && m.frontend && m.frontend.tab);
    }

    function renderMainButton(mod) {
        const nav = mod.frontend.nav || {};
        const title = nav.tooltip ? ` title="${esc(nav.tooltip)}"` : '';
        return `<button class="tab-btn" data-tab="${esc(mod.frontend.tab)}"${title}>` +
            `<span class="tab-icon">${esc(mod.icon)}</span> <span class="tab-label">${esc(nav.label || mod.label)}</span></button>`;
    }

    function renderDropdownItem(mod) {
        const nav = mod.frontend.nav || {};
        const itemTitle = nav.title || mod.label;
        return `<button type="button" class="tab-dropdown-item" data-tab="${esc(mod.frontend.tab)}" ` +
            `onclick="selectDropdownTab('${escJs(mod.frontend.tab)}', '${escJs(mod.icon)}', '${escJs(itemTitle)}', event)">` +
            `<span class="item-icon">${esc(mod.icon)}</span>` +
            `<div class="item-text"><span class="item-title">${esc(itemTitle)}</span>` +
            `<span class="item-desc">${esc(nav.desc || '')}</span></div></button>`;
    }

    function renderHeaderButton(mod) {
        const hb = (mod.frontend.nav || {}).header_button;
        return `<button class="header-ai-btn" onclick="${esc(hb.onclick)}" title="${esc(hb.tooltip || '')}">` +
            `<span class="tab-icon">${esc(hb.icon)}</span> <span class="tab-label">${esc(hb.label)}</span></button>`;
    }

    function renderDropdownGroup(group, items) {
        const g = NAV_GROUPS[group];
        return `<div class="tab-dropdown-group" id="${g.dropdownId}">` +
            `<button type="button" class="tab-btn tab-dropdown-trigger" id="${g.buttonId}" onclick="${g.toggleFn}(event)" title="${esc(g.title)}">` +
            `<span class="tab-icon" id="${g.iconId}">${g.defaultIcon}</span>` +
            `<span class="tab-label" id="${g.labelId}">${esc(g.defaultLabel)}</span>` +
            `<span class="tab-dropdown-arrow">▾</span></button>` +
            `<div class="tab-dropdown-menu" id="${g.menuId}">${items.map(renderDropdownItem).join('')}</div></div>`;
    }

    function renderNav() {
        const wrapper = document.getElementById('tab-btn-wrapper');
        if (!wrapper) return;
        const anchor = wrapper.querySelector('.nav-system-power-group');
        const tabs = tabModules();
        let html = tabs.filter(m => m.group === 'main').map(renderMainButton).join('');
        ['workspace', 'viewer'].forEach(group => {
            const items = tabs.filter(m => m.group === group);
            if (items.length) html += renderDropdownGroup(group, items);
        });
        state.modules
            .filter(m => m.enabled && m.frontend && m.frontend.nav && m.frontend.nav.header_button)
            .forEach(m => { html += renderHeaderButton(m); });
        const holder = document.createElement('div');
        holder.innerHTML = html;
        while (holder.firstChild) {
            if (anchor) wrapper.insertBefore(holder.firstChild, anchor);
            else wrapper.appendChild(holder.firstChild);
        }
    }

    function removeDisabledStaticPanes() {
        state.modules.forEach(mod => {
            const tab = mod.frontend && mod.frontend.tab;
            if (tab && !mod.enabled) {
                const pane = document.getElementById('tab-' + tab);
                if (pane) pane.remove();
            }
        });
    }

    // ------------------------------------------------------------------
    // 공개 API
    // ------------------------------------------------------------------
    async function init() {
        installExposePatch();
        let res = null;
        try {
            res = await window.eel.get_modules()();
        } catch (err) {
            console.error('모듈 목록을 불러오지 못했습니다:', err);
        }
        if (!res || res.status !== 'success') {
            console.error('모듈 목록 응답 오류:', res && res.message);
            return false;
        }
        state.modules = res.data || [];
        state.byId = {};
        state.byTab = {};
        state.modules.forEach(mod => {
            state.byId[mod.id] = mod;
            if (mod.frontend && mod.frontend.tab) state.byTab[mod.frontend.tab] = mod;
        });
        state.available = true;
        renderNav();
        removeDisabledStaticPanes();
        registerManagedEvents(state.modules.filter(m => m.enabled));
        await Promise.all(state.modules
            .filter(m => m.enabled && m.frontend && m.frontend.eager)
            .map(m => ensureLoaded(m.id).catch(err => console.error(`모듈 '${m.id}' 로드 실패:`, err))));
        return true;
    }

    function tabInfo(tab) {
        const mod = state.byTab[tab];
        if (!mod) return null;
        const nav = (mod.frontend && mod.frontend.nav) || {};
        return {
            id: mod.id, group: mod.group, icon: mod.icon,
            label: nav.trigger_label || nav.title || nav.label || mod.label,
            enabled: !!mod.enabled, lazy: isLazy(mod)
        };
    }

    function isTabEnabled(tab) {
        if (!state.available) return true;  // 목록을 받지 못했다면 기존 동작을 유지한다
        const mod = state.byTab[tab];
        return !!(mod && mod.enabled);
    }

    function firstEnabledTab() {
        const tabs = tabModules();
        return tabs.length ? tabs[0].frontend.tab : null;
    }

    // eel.js 는 이 스크립트보다 먼저 로드된다. 모듈 목록을 받기 전에 도착하는 푸시도 놓치지 않도록 즉시 설치한다.
    installExposePatch();

    window.AppModules = {
        init, tabInfo, isTabEnabled, firstEnabledTab, ensureLoaded, loadScript, renderNav,
        modules: () => state.modules.slice(),
        groups: NAV_GROUPS,
        // 테스트/진단용
        _state: state,
        _events: events,
        _registerManagedEvents: registerManagedEvents,
        _earlyCalls: earlyCalls,
        _setModules: (list) => {
            state.modules = list;
            state.byId = {};
            state.byTab = {};
            list.forEach(mod => {
                state.byId[mod.id] = mod;
                if (mod.frontend && mod.frontend.tab) state.byTab[mod.frontend.tab] = mod;
            });
            state.available = true;
        }
    };
})();
