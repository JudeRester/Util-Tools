/**
 * widget_modules.js - 퀵 위젯의 탭을 모듈 매니페스트(widget_tab)에 맞춘다.
 *
 * 비활성 모듈의 위젯 탭 버튼과 패널을 제거한다. 활성 탭이 제거되면 남은 첫 탭을 연다.
 * 남은 탭이 없으면 탭 바를 숨긴다. widget.js 가 초기화된 뒤에 실행한다.
 */
(function () {
    'use strict';

    async function applyWidgetModules() {
        if (!window.eel || typeof window.eel.get_modules !== 'function') return;
        let res = null;
        try {
            res = await window.eel.get_modules()();
        } catch (err) {
            console.error('위젯: 모듈 목록을 불러오지 못했습니다:', err);
            return;
        }
        if (!res || res.status !== 'success') return;

        const enabledTabs = new Set(res.data.filter(m => m.enabled && m.widget_tab).map(m => m.widget_tab));
        const knownTabs = new Set(res.data.filter(m => m.widget_tab).map(m => m.widget_tab));

        document.querySelectorAll('.wtab-btn').forEach(btn => {
            const tab = btn.getAttribute('data-tab');
            if (knownTabs.has(tab) && !enabledTabs.has(tab)) {
                btn.remove();
                const pane = document.getElementById('wtab-' + tab);
                if (pane) pane.remove();
            }
        });

        const remaining = Array.from(document.querySelectorAll('.wtab-btn'));
        const nav = document.querySelector('.widget-tabs');
        if (!remaining.length) {
            if (nav) nav.style.display = 'none';
            return;
        }
        if (!remaining.some(btn => btn.classList.contains('active'))) {
            remaining[0].click();
        }
    }

    window.WidgetModules = { apply: applyWidgetModules };
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', applyWidgetModules);
    } else {
        applyWidgetModules();
    }
})();
