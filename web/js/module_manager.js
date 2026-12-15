/**
 * 기능 관리: 모듈 켜기/끄기 UI.
 * 변경은 app_settings.json 의 modules 항목에 저장되며 앱을 다시 시작해야 적용된다.
 * 의존 관계 계산(연쇄 켜기/끄기)은 백엔드 core.modules.plan_overrides 가 수행한다.
 */
(function () {
    const GROUP_LABELS = {
        core: '핵심',
        main: '메인 탭',
        workspace: '작업 공간',
        viewer: '뷰어',
        extras: '부가 기능'
    };
    const GROUP_ORDER = ['core', 'main', 'workspace', 'viewer', 'extras'];

    const state = { modules: [], pending: null, busy: false };

    function byId(id) {
        return state.modules.find(m => m.id === id);
    }

    /** 현재 저장된 설정 기준으로 재시작 후 켜질 모듈 집합. */
    function desiredSet() {
        if (state.pending && Array.isArray(state.pending.enabled_after)) {
            return new Set(state.pending.enabled_after);
        }
        return new Set(state.modules.filter(m => m.enabled).map(m => m.id));
    }

    /** id 가 꺼질 때 함께 꺼지는 모듈(전이적 의존자). */
    function transitiveDependents(id, desired) {
        const out = new Set();
        const stack = [id];
        while (stack.length) {
            const cur = stack.pop();
            const mod = byId(cur);
            if (!mod) continue;
            (mod.dependents || []).forEach(d => {
                if (desired.has(d) && !out.has(d)) { out.add(d); stack.push(d); }
            });
        }
        return [...out];
    }

    function labelOf(id) {
        const m = byId(id);
        return m ? `${m.icon || ''} ${m.label}`.trim() : id;
    }

    function render() {
        const body = document.getElementById('module-manager-list');
        if (!body) return;
        const desired = desiredSet();
        const groups = {};
        state.modules.forEach(m => {
            const g = m.core ? 'core' : (GROUP_LABELS[m.group] ? m.group : 'extras');
            (groups[g] = groups[g] || []).push(m);
        });
        let html = '';
        GROUP_ORDER.forEach(g => {
            if (!groups[g]) return;
            html += `<div class="module-group"><div class="module-group-title">${escapeHtml(GROUP_LABELS[g])}</div>`;
            groups[g].forEach(m => {
                const on = desired.has(m.id);
                const changed = on !== !!m.enabled;
                const failed = m.state === 'failed';
                const deps = (m.depends || []).map(labelOf).join(', ');
                let badge = '';
                if (m.core) badge = '<span class="badge-info module-badge">필수</span>';
                else if (failed) badge = '<span class="badge-error module-badge">로드 실패</span>';
                else if (changed) badge = '<span class="badge-warning module-badge">재시작 필요</span>';
                html += `
                <div class="module-row" data-module-id="${escapeHtml(m.id)}" data-core="${m.core ? 1 : 0}" data-on="${on ? 1 : 0}" data-changed="${changed ? 1 : 0}">
                    <div class="module-row-icon">${escapeHtml(m.icon || '')}</div>
                    <div class="module-row-text">
                        <div class="module-row-name">${escapeHtml(m.label)} ${badge}</div>
                        <div class="module-row-desc">${escapeHtml(m.description || '')}</div>
                        ${deps ? `<div class="module-row-deps">필요: ${escapeHtml(deps)}</div>` : ''}
                        ${failed && m.reason ? `<div class="module-row-deps">${escapeHtml(m.reason)}</div>` : ''}
                    </div>
                    <label class="module-switch">
                        <input type="checkbox" class="module-toggle" ${on ? 'checked' : ''} ${m.core ? 'disabled' : ''}
                               onchange="toggleModuleFromManager('${escapeHtml(m.id)}', this)">
                        <span class="module-switch-slider"></span>
                    </label>
                </div>`;
            });
            html += '</div>';
        });
        body.innerHTML = html;

        const pending = state.pending && state.pending.required;
        const banner = document.getElementById('module-manager-banner');
        if (banner) {
            banner.style.display = pending ? '' : 'none';
            if (pending) {
                const en = (state.pending.will_enable || []).map(labelOf);
                const dis = (state.pending.will_disable || []).map(labelOf);
                const parts = [];
                if (en.length) parts.push(`켜짐: ${en.join(', ')}`);
                if (dis.length) parts.push(`꺼짐: ${dis.join(', ')}`);
                banner.textContent = `재시작하면 적용됩니다. ${parts.join(' / ')}`;
            }
        }
        const restartBtn = document.getElementById('module-manager-restart-btn');
        if (restartBtn) restartBtn.disabled = !pending;
    }

    async function load() {
        const res = await window.eel.get_modules()();
        if (!res || res.status !== 'success') {
            showToast('기능 관리', (res && res.message) || '모듈 목록을 불러오지 못했습니다.', '⚠️');
            return false;
        }
        state.modules = res.data || [];
        state.pending = res.pending_restart || null;
        render();
        return true;
    }

    window.openModuleManager = async function () {
        const modal = document.getElementById('module-manager-modal');
        if (!modal) return;
        modal.classList.add('active');
        await load();
    };

    window.closeModuleManager = function () {
        const modal = document.getElementById('module-manager-modal');
        if (modal) modal.classList.remove('active');
    };

    window.toggleModuleFromManager = async function (id, input) {
        if (state.busy) { input.checked = !input.checked; return; }
        const want = !!input.checked;
        const desired = desiredSet();
        const mod = byId(id);
        if (!mod || mod.core) { input.checked = !want; return; }

        const extra = want
            ? (mod.depends || []).filter(d => !desired.has(d))
            : transitiveDependents(id, desired);
        if (extra.length) {
            const names = extra.map(labelOf).join(', ');
            const message = want
                ? `'${mod.label}' 기능에는 다음 기능이 필요합니다. 함께 켭니다.\n\n${names}`
                : `다음 기능이 '${mod.label}' 기능을 사용합니다. 함께 끕니다.\n\n${names}`;
            const ok = await showAppConfirm(message, {
                title: want ? '필요한 기능 함께 켜기' : '의존 기능 함께 끄기',
                icon: '🧩',
                confirmText: '계속',
                cancelText: '취소'
            });
            if (!ok) { input.checked = !want; return; }
        }

        state.busy = true;
        try {
            const res = await window.eel.save_module_settings({ [id]: want })();
            if (!res || res.status !== 'success') {
                showToast('기능 관리', (res && res.message) || '설정을 저장하지 못했습니다.', '⚠️');
                input.checked = !want;
                return;
            }
            state.modules = res.data || state.modules;
            state.pending = res.pending_restart || null;
            render();
        } catch (e) {
            console.error('기능 설정 저장 실패:', e);
            input.checked = !want;
        } finally {
            state.busy = false;
        }
    };

    window.restartFromModuleManager = function () {
        closeModuleManager();
        return confirmRestartApp();
    };
})();
