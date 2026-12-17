/**
 * eel_bridge.js - webview2 모드에서 `/eel.js` 로 서빙되는 Eel 호환 브리지 (core/http_server.py 가 앞에 `window.__UT_RPC_NAMES = [...]` 를 붙인다)
 *
 * 프런트엔드는 Eel 의 호출 형태를 그대로 쓴다.
 *   eel.<fn>(...args)()          → pywebview.api.<fn>(...args)   (Promise 반환, 콜백 형태도 지원)
 *   eel.expose(handler, 'name')  → Python 의 rpc.emit('name', ...) 를 받는 핸들러 등록
 *   eel._exposed_functions       → 핸들러 테이블. module_loader.js 의 installEarlyEventBuffer() 가 이 객체를 Proxy 로 바꿔
 *                                  아직 등록되지 않은 이름의 푸시를 버퍼링한다. 이 파일은 Eel 처럼 `name in table` 로 확인한 뒤
 *                                  table[name] 을 매번 읽어 호출하므로 Proxy 와 그대로 맞물린다.
 *
 * 스텁은 서버가 알려 준 이름(window.__UT_RPC_NAMES)으로 스크립트 로드 시점에 만든다. 그래서
 * `typeof eel.get_modules === 'function'` 같은 기능 검사가 pywebview 준비 전에도 Eel 과 같게 동작한다.
 * 호출은 pywebview.api 가 준비될 때까지 대기했다가 실행된다.
 *
 * Python → JS 는 core/rpc_webview.py 의 PushDispatcher 가 `window.__ut_dispatch([[name, args], ...])` 를 evaluate_js 한다.
 *
 * localStorage 이전: 서버가 window.__UT_LS_IMPORT({키: 값}) 를 앞에 붙였으면(Eel 모드 스냅샷, 아직 가져오지 않음)
 * 비어 있는 키만 채우고 이미 있는 값은 덮어쓰지 않는다. 그다음 mark_local_storage_imported 로 완료를 기록한다.
 */
(function () {
    'use strict';
    if (window.eel && window.eel.__isBridge) return;

    const RESERVED = new Set(['expose', '_exposed_functions', '__isBridge']);
    const rpcNames = Array.isArray(window.__UT_RPC_NAMES) ? window.__UT_RPC_NAMES : [];
    const eel = { __isBridge: true, _exposed_functions: {} };

    // ---- pywebview.api 준비 대기 -------------------------------------------------
    let apiReady = false;
    let resolveReady;
    const ready = new Promise(resolve => { resolveReady = resolve; });
    let pollTimer = null;

    function checkReady() {
        if (apiReady) return true;
        const api = window.pywebview && window.pywebview.api;
        if (!api) return false;
        const present = rpcNames.length
            ? rpcNames.some(name => typeof api[name] === 'function')
            : Object.keys(api).length > 0;
        if (!present) return false;
        apiReady = true;
        if (pollTimer !== null) { clearInterval(pollTimer); pollTimer = null; }
        resolveReady();
        return true;
    }

    window.addEventListener('pywebviewready', checkReady);
    if (!checkReady()) {
        // 이벤트가 이 스크립트보다 먼저 발생한 경우를 대비해 준비될 때까지 가볍게 확인한다.
        pollTimer = setInterval(checkReady, 25);
    }

    async function call(name, args) {
        await ready;
        const api = window.pywebview.api;
        const fn = api[name];
        if (typeof fn !== 'function') throw new Error('RPC 함수를 찾을 수 없습니다: ' + name);
        return await fn.apply(api, args);
    }

    // ---- JS → Python: eel.<fn>(...args)() ---------------------------------------
    rpcNames.forEach(name => {
        if (RESERVED.has(name)) {
            console.warn('eel_bridge: 예약된 이름이라 RPC 스텁을 만들지 않습니다:', name);
            return;
        }
        eel[name] = function () {
            const args = Array.prototype.slice.call(arguments);
            return function (callback) {
                const promise = call(name, args);
                if (typeof callback === 'function') promise.then(callback);
                return promise;
            };
        };
    });

    // ---- Python → JS: eel.expose ---------------------------------------------------
    eel.expose = function (f, name) {
        if (name === undefined) {
            name = f.toString();
            const start = 'function '.length;
            const end = name.indexOf('(');
            name = name.substring(start, end).trim();
        }
        eel._exposed_functions[name] = f;
    };

    window.__ut_dispatch = function (batch) {
        if (!Array.isArray(batch)) return;
        for (let i = 0; i < batch.length; i++) {
            const name = batch[i][0];
            const args = batch[i][1] || [];
            // module_loader.js 가 나중에 _exposed_functions 를 Proxy 로 교체하므로 매번 읽는다.
            const table = window.eel && window.eel._exposed_functions;
            try {
                if (table && name in table) {
                    const handler = table[name];
                    if (typeof handler === 'function') handler.apply(null, args);
                }
            } catch (err) {
                console.error('push 핸들러 오류 (' + name + '):', err);
            }
        }
    };

    // ---- localStorage 이전 (앱 스크립트보다 먼저 실행된다) ----------------------------------
    const lsImport = window.__UT_LS_IMPORT;
    if (lsImport && typeof lsImport === 'object') {
        let applied = 0, skipped = 0;
        Object.keys(lsImport).forEach(key => {
            try {
                if (window.localStorage.getItem(key) === null) {
                    window.localStorage.setItem(key, String(lsImport[key]));
                    applied++;
                } else {
                    skipped++;
                }
            } catch (err) {
                skipped++;
                console.warn('localStorage 이전 실패:', key, err);
            }
        });
        try { delete window.__UT_LS_IMPORT; } catch (e) { window.__UT_LS_IMPORT = undefined; }
        window.__UT_LS_IMPORT_RESULT = { applied, skipped };
        if (typeof eel.mark_local_storage_imported === 'function') {
            eel.mark_local_storage_imported(applied, skipped)().catch(err => console.warn('localStorage 이전 기록 실패:', err));
        }
    }

    window.eel = eel;
})();
