/**
 * 메인 애플리케이션 진입점 및 탭 네비게이션 제어 모듈
 */

// ==========================================
// 1. 공통 유틸리티 함수
// ==========================================
function escapeHtml(str) {
    if (!str) return '';
    return String(str).replace(/[&<>"']/g, m => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[m]));
}

function escapeHtmlAttr(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/"/g, '&quot;');
}

// 로컬 HTTP 라우트(POST/DELETE)용 세션 토큰. 프로세스마다 달라서 한 번 받아 캐시한다 (core/http_security.py).
let _httpSessionToken = '';
async function getHttpSessionToken() {
    if (_httpSessionToken) return _httpSessionToken;
    if (window.eel && typeof eel.get_session_token === 'function') {
        _httpSessionToken = await eel.get_session_token()();
    }
    return _httpSessionToken;
}

// Eel 모드 → webview2 이전용 localStorage 내보내기 (core/storage_migration.py).
// webview2 모드(브리지)에서는 하지 않는다. 내용이 바뀌었을 때만 보낸다.
const LOCAL_STORAGE_EXPORT_INTERVAL_MS = 30000;
let _lastLocalStorageExport = null;
function snapshotLocalStorage() {
    const items = {};
    for (let i = 0; i < window.localStorage.length; i++) {
        const key = window.localStorage.key(i);
        if (key !== null) items[key] = window.localStorage.getItem(key);
    }
    return items;
}
async function exportLocalStorageForMigration() {
    if (!window.eel || window.eel.__isBridge || typeof eel.export_local_storage !== 'function') return null;
    try {
        const items = snapshotLocalStorage();
        const serialized = JSON.stringify(items);
        if (serialized === _lastLocalStorageExport) return null;
        const res = await eel.export_local_storage(items, location.origin)();
        if (res && res.status === 'success') _lastLocalStorageExport = serialized;
        return res;
    } catch (err) {
        console.warn('localStorage 내보내기 실패:', err);
        return null;
    }
}
function startLocalStorageExport() {
    if (!window.eel || window.eel.__isBridge) return;
    setTimeout(exportLocalStorageForMigration, 3000);
    setInterval(exportLocalStorageForMigration, LOCAL_STORAGE_EXPORT_INTERVAL_MS);
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') exportLocalStorageForMigration();
    });
    window.addEventListener('pagehide', () => { exportLocalStorageForMigration(); });
}
document.addEventListener('DOMContentLoaded', startLocalStorageExport);

function escapeJsString(str) {
    if (!str) return '';
    return String(str).replace(/\\/g, '\\\\').replace(/'/g, "\\'");
}


// ==========================================
// 모달 Esc 닫기
// ==========================================
// 확인/입력 대화상자(#app-dialog-modal)는 자체 키 핸들러가 Esc 를 처리한다(처리하면 preventDefault 하고 .show 를 지운다).
// 진행 모달은 사용자가 닫을 수 없는 작업 표시이므로 제외한다.
const ESC_EXCLUDED_MODAL_IDS = new Set(['app-dialog-modal', 'eml-progress-modal']);

function getOpenModalOverlays() {
    return Array.from(document.querySelectorAll('.modal-overlay')).filter(el => {
        if (ESC_EXCLUDED_MODAL_IDS.has(el.id)) return false;
        const style = window.getComputedStyle(el);
        return style.display !== 'none' && style.visibility !== 'hidden';
    });
}

function closeTopmostModalOnEscape(e) {
    if (e && e.defaultPrevented) return false;
    const dialog = document.getElementById('app-dialog-modal');
    if (dialog && dialog.classList.contains('show')) return false;
    const progress = document.getElementById('eml-progress-modal');
    if (progress && window.getComputedStyle(progress).display !== 'none') return false;

    const open = getOpenModalOverlays();
    if (!open.length) return false;
    // z-index 가 가장 높은 것, 같으면 DOM 에서 나중에 오는 것이 최상단이다.
    let top = open[0];
    let topZ = parseInt(window.getComputedStyle(top).zIndex, 10) || 0;
    open.forEach(el => {
        const z = parseInt(window.getComputedStyle(el).zIndex, 10) || 0;
        if (z >= topZ) { top = el; topZ = z; }
    });
    const closeBtn = top.querySelector('.modal-close-btn') || top.querySelector('[data-modal-close]');
    if (!closeBtn) return false;
    if (e) e.preventDefault();
    closeBtn.click();
    return true;
}

// ==========================================
// 2. 반응형 모바일 햄버거 & 탭 드롭다운 제어
// ==========================================
function toggleMobileNav(e) {
    if (e) e.stopPropagation();
    const wrapper = document.getElementById('tab-btn-wrapper');
    const hamburgerBtn = document.getElementById('hamburger-menu-btn');
    if (!wrapper) return;

    const isOpen = wrapper.classList.toggle('open');
    if (hamburgerBtn) {
        hamburgerBtn.innerHTML = isOpen
            ? '<span class="hamburger-icon">✕</span> 닫기'
            : '<span class="hamburger-icon">☰</span> 메뉴';
    }
}

function closeMobileNav() {
    const wrapper = document.getElementById('tab-btn-wrapper');
    const hamburgerBtn = document.getElementById('hamburger-menu-btn');
    if (wrapper && wrapper.classList.contains('open')) {
        wrapper.classList.remove('open');
        if (hamburgerBtn) {
            hamburgerBtn.innerHTML = '<span class="hamburger-icon">☰</span> 메뉴';
        }
    }
}

function toggleViewerDiagramDropdown(e) {
    if (e) e.stopPropagation();
    closeWorkspaceDropdown();
    const dropdown = document.getElementById('viewer-diagram-dropdown');
    if (dropdown) {
        dropdown.classList.toggle('open');
    }
}

function closeViewerDiagramDropdown() {
    const dropdown = document.getElementById('viewer-diagram-dropdown');
    if (dropdown && dropdown.classList.contains('open')) {
        dropdown.classList.remove('open');
    }
}

function toggleWorkspaceDropdown(e) {
    if (e) e.stopPropagation();
    closeViewerDiagramDropdown();
    const dropdown = document.getElementById('workspace-dropdown');
    if (dropdown) {
        dropdown.classList.toggle('open');
    }
}

function closeWorkspaceDropdown() {
    const dropdown = document.getElementById('workspace-dropdown');
    if (dropdown && dropdown.classList.contains('open')) {
        dropdown.classList.remove('open');
    }
}

function selectDropdownTab(tabName, icon, label, e) {
    if (e) e.stopPropagation();
    closeViewerDiagramDropdown();
    closeWorkspaceDropdown();
    switchTab(tabName);
}


// ==========================================
// 3. 통합 앱 설정(app_settings.json) 및 탭 영속화
// ==========================================
let appSettings = {
    active_tab_id: 'system',
    console_height: 180,
    console_collapsed: false,
    calendar_month_width: null,
    notes_sidebar_width: null,
    js_editor_width: null
};

async function loadAppSettings() {
    try {
        if (window.eel && typeof eel.get_app_settings === 'function') {
            const res = await eel.get_app_settings()();
            if (res.status === 'success' && res.data) {
                appSettings = Object.assign({}, appSettings, res.data);
                // 로컬스토리지에도 동기화
                Object.keys(appSettings).forEach(k => {
                    if (appSettings[k] !== null && appSettings[k] !== undefined) {
                        localStorage.setItem(k, appSettings[k]);
                    }
                });
            }
        }
    } catch (e) {
        console.warn('앱 설정 로드 실패 (로컬스토리지 fallback 사용):', e);
    }
}

function saveAppSettingKey(key, value) {
    appSettings[key] = value;
    try {
        localStorage.setItem(key, value);
    } catch (e) {}

    // 백엔드 app_settings.json 파일에 비동기 영구 저장
    if (window.eel && typeof eel.save_app_settings === 'function') {
        eel.save_app_settings({ [key]: value })().catch(err => {
            console.warn(`설정 ${key} 저장 오류:`, err);
        });
    }
}

let currentActiveTab = null;
const initializedTabs = new Set();

function initTabOnDemand(tabName) {
    if (!tabName) return;

    if (initializedTabs.has(tabName)) {
        // 이미 로드된 탭으로 복귀 시 화면 재개(Resume)
        if (tabName === 'mermaid' && typeof resumeMermaidDiagram === 'function') {
            resumeMermaidDiagram();
        } else if (tabName === 'slicer' && typeof renderSlicerCanvas === 'function') {
            renderSlicerCanvas();
        } else if (tabName === 'ocr' && typeof resumeOcrStudio === 'function') {
            resumeOcrStudio();
        } else if (tabName === 'calendar' && typeof resumeCalendar === 'function') {
            resumeCalendar();
        } else if (tabName === 'emails' && typeof resumeEmailViewer === 'function') {
            resumeEmailViewer();
        } else if (tabName === 'telegram' && typeof resumeTelegramTab === 'function') {
            resumeTelegramTab();
        }
        return;
    }

    initializedTabs.add(tabName);

    switch (tabName) {
        case 'system':
            break;
        case 'launch':
        case 'files':
            if (typeof loadFolderShortcuts === 'function') loadFolderShortcuts();
            if (typeof loadQuickLaunchItems === 'function') loadQuickLaunchItems();
            break;
        case 'generator':
            if (typeof loadGenerators === 'function') loadGenerators();
            if (typeof initMockDataStudio === 'function') initMockDataStudio();
            break;
        case 'jsrunner':
            if (typeof initJsPlayground === 'function') initJsPlayground();
            break;
        case 'notes':
            if (typeof loadNotes === 'function') loadNotes();
            break;
        case 'calendar':
            if (typeof initCalendar === 'function') initCalendar();
            break;
        case 'mermaid':
            if (typeof initMermaidDiagram === 'function') initMermaidDiagram();
            break;
        case 'csv':
            if (typeof initCsvViewer === 'function') initCsvViewer();
            break;
        case 'markdown':
            if (typeof initMarkdownViewer === 'function') initMarkdownViewer();
            break;
        case 'emails':
            if (typeof initEmailViewer === 'function') initEmailViewer();
            break;
        case 'redmine':
            if (typeof initRedmineTab === 'function') initRedmineTab();
            break;
        case 'telegram':
            if (typeof initTelegramTab === 'function') initTelegramTab();
            break;
        case 'slicer':
            if (typeof initImageSlicer === 'function') initImageSlicer();
            break;
        case 'whisper':
            if (typeof initWhisperStudio === 'function') initWhisperStudio();
            break;
        case 'ocr':
            if (typeof initOcrStudio === 'function') initOcrStudio();
            break;
        case 'diff':
            if (typeof initDiffChecker === 'function') initDiffChecker();
            break;
        case 'qr':
            if (typeof initQrToolkit === 'function') initQrToolkit();
            break;
    }
}

function teardownTab(tabName) {
    if (!tabName) return;

    if (tabName === 'mermaid') {
        if (typeof teardownMermaidDiagram === 'function') {
            teardownMermaidDiagram();
        }
    } else if (tabName === 'emails') {
        if (typeof teardownEmailViewer === 'function') {
            teardownEmailViewer();
        }
    } else if (tabName === 'whisper') {
        if (typeof teardownWhisperStudio === 'function') {
            teardownWhisperStudio();
        }
    } else if (tabName === 'ocr') {
        if (typeof teardownOcrStudio === 'function') {
            teardownOcrStudio();
        }
    } else if (tabName === 'qr') {
        if (typeof stopQrCamera === 'function') {
            stopQrCamera();
        }
    } else if (tabName === 'telegram') {
        if (typeof teardownTelegramTab === 'function') {
            teardownTelegramTab();
        }
    }

    // V8 가비지 컬렉터 강제 호출 (Chrome --js-flags=--expose-gc 옵션 활성화 시 동작)
    if (typeof window.gc === 'function') {
        try {
            window.gc();
        } catch (e) {}
    }
}

function switchTab(targetTab) {
    if (!targetTab) return;
    if (targetTab === 'files') targetTab = 'launch';

    // 비활성화되었거나 매니페스트에 없는 모듈의 탭은 열지 않는다
    if (window.AppModules && !AppModules.isTabEnabled(targetTab)) {
        console.warn('사용할 수 없는 탭입니다:', targetTab);
        return;
    }

    // 이전 탭에서 벗어날 때 무거운 리소스 정리 및 GC 실행
    if (currentActiveTab && currentActiveTab !== targetTab) {
        teardownTab(currentActiveTab);
    }
    currentActiveTab = targetTab;

    const tabButtons = document.querySelectorAll('.tab-btn:not(.tab-dropdown-trigger)');
    const workspaceBtn = document.getElementById('workspace-tab-btn');
    const viewerBtn = document.getElementById('viewer-diagram-tab-btn');
    const dropdownItems = document.querySelectorAll('.tab-dropdown-item');
    const mobileActiveText = document.getElementById('mobile-active-tab-text');

    // 1) 버튼 활성화 상태 변경
    tabButtons.forEach(b => b.classList.remove('active'));
    dropdownItems.forEach(item => item.classList.remove('active'));

    let activeIcon = '';
    let activeLabel = '';

    const workspaceIconEl = document.getElementById('workspace-tab-icon');
    const workspaceLabelEl = document.getElementById('workspace-tab-label');
    const viewerIconEl = document.getElementById('viewer-diagram-icon');
    const viewerLabelEl = document.getElementById('viewer-diagram-label');

    // 탭이 속한 그룹과 표시 이름은 모듈 매니페스트(AppModules)에서 온다
    const tabMeta = window.AppModules ? AppModules.tabInfo(targetTab) : null;
    const tabGroup = tabMeta ? tabMeta.group : null;

    if (tabGroup === 'workspace') {
        if (workspaceBtn) workspaceBtn.classList.add('active');
        if (viewerBtn) viewerBtn.classList.remove('active');
        activeIcon = tabMeta.icon;
        activeLabel = tabMeta.label;
        if (workspaceIconEl) workspaceIconEl.textContent = activeIcon;
        if (workspaceLabelEl) workspaceLabelEl.textContent = activeLabel;

        const activeItem = document.querySelector(`#workspace-dropdown .tab-dropdown-item[data-tab="${targetTab}"]`);
        if (activeItem) activeItem.classList.add('active');

        // 뷰어 버튼 라벨 초기화
        if (viewerIconEl) viewerIconEl.textContent = '📊';
        if (viewerLabelEl) viewerLabelEl.textContent = '뷰어 / 다이어그램';
    } else if (tabGroup === 'viewer') {
        if (workspaceBtn) workspaceBtn.classList.remove('active');
        if (viewerBtn) viewerBtn.classList.add('active');
        activeIcon = tabMeta.icon;
        activeLabel = tabMeta.label;
        if (viewerIconEl) viewerIconEl.textContent = activeIcon;
        if (viewerLabelEl) viewerLabelEl.textContent = activeLabel;

        const activeItem = document.querySelector(`#viewer-diagram-dropdown .tab-dropdown-item[data-tab="${targetTab}"]`);
        if (activeItem) activeItem.classList.add('active');

        // 업무 버튼 라벨 초기화
        if (workspaceIconEl) workspaceIconEl.textContent = '💼';
        if (workspaceLabelEl) workspaceLabelEl.textContent = '업무 & 협업';
    } else {
        if (workspaceBtn) {
            workspaceBtn.classList.remove('active');
            if (workspaceIconEl) workspaceIconEl.textContent = '💼';
            if (workspaceLabelEl) workspaceLabelEl.textContent = '업무 & 협업';
        }
        if (viewerBtn) {
            viewerBtn.classList.remove('active');
            if (viewerIconEl) viewerIconEl.textContent = '📊';
            if (viewerLabelEl) viewerLabelEl.textContent = '뷰어 / 다이어그램';
        }
        const targetBtn = document.querySelector(`.tab-btn[data-tab="${targetTab}"]`);
        if (targetBtn) {
            targetBtn.classList.add('active');
            activeIcon = targetBtn.querySelector('.tab-icon')?.textContent || '';
            activeLabel = targetBtn.querySelector('.tab-label')?.textContent || targetBtn.textContent.trim();
        }
    }

    // 2) 좁은 화면용 활성 탭 인디케이터 텍스트 갱신
    if (mobileActiveText && activeLabel) {
        mobileActiveText.innerHTML = `<span class="tab-icon">${activeIcon}</span> <span class="active-tab-name">${escapeHtml(activeLabel)}</span>`;
    }

    // 3) 탭 콘텐츠 표시 전환, 4) 온디맨드 지연 로딩(해당 탭을 처음 열 때만 초기화), 7) 다이어그램 뷰포트 맞춤
    const activatePane = () => {
        if (currentActiveTab !== targetTab) return;  // 지연 로드 중 다른 탭으로 이동했다면 건너뛴다
        document.querySelectorAll('.tab-pane').forEach(pane => {
            pane.classList.remove('active');
            if (pane.id === `tab-${targetTab}`) {
                pane.classList.add('active');
            }
        });
        initTabOnDemand(targetTab);
        if (targetTab === 'mermaid' && typeof fitMermaidToViewport === 'function') {
            setTimeout(() => fitMermaidToViewport(), 50);
        }
    };

    if (tabMeta && tabMeta.lazy && !document.getElementById(`tab-${targetTab}`)) {
        // 패널과 스크립트를 처음 불러오는 모듈: 이전 패널은 즉시 숨기고 로드가 끝나면 표시한다
        document.querySelectorAll('.tab-pane').forEach(pane => pane.classList.remove('active'));
        AppModules.ensureLoaded(tabMeta.id).then(activatePane).catch(err => {
            console.error(`모듈 '${tabMeta.id}' 를 불러오지 못했습니다:`, err);
            if (typeof showToast === 'function') {
                showToast('탭을 불러오지 못했습니다', String(err && err.message ? err.message : err), '⚠️', 4000);
            }
        });
    } else {
        activatePane();
    }

    // 5) 백엔드 파일 및 로컬스토리지에 마지막 활성 탭 영구 저장
    saveAppSettingKey('active_tab_id', targetTab);

    // 6) 모바일 드롭다운 및 탭 드롭다운 메뉴 자동 닫기
    closeMobileNav();
    closeViewerDiagramDropdown();
}


// ==========================================
// 4. DOMContentLoaded 앱 초기화 (초경량 부팅)
// ==========================================
document.addEventListener('DOMContentLoaded', async () => {
    // 백엔드 app_settings.json 영구 설정 로드
    await loadAppSettings();

    // 기능 모듈 목록을 받아 탭 네비게이션을 생성한다 (탭 버튼 이벤트 바인딩보다 먼저 수행)
    if (window.AppModules) {
        try {
            await AppModules.init();
        } catch (e) {
            console.error('모듈 초기화 실패:', e);
        }
    }

    // 탭 버튼 클릭 이벤트 바인딩
    const tabButtons = document.querySelectorAll('.tab-btn');
    tabButtons.forEach(btn => {
        btn.addEventListener('click', () => {
            const targetTab = btn.getAttribute('data-tab');
            if (targetTab) {
                switchTab(targetTab);
            }
        });
    });

    // 드롭다운 및 햄버거 메뉴 바깥 영역 클릭 시 자동 닫기
    document.addEventListener('click', (e) => {
        const viewerDropdown = document.getElementById('viewer-diagram-dropdown');
        if (viewerDropdown && !viewerDropdown.contains(e.target)) {
            closeViewerDiagramDropdown();
        }
        const workspaceDropdown = document.getElementById('workspace-dropdown');
        if (workspaceDropdown && !workspaceDropdown.contains(e.target)) {
            closeWorkspaceDropdown();
        }
        const nav = document.getElementById('main-tab-nav');
        if (nav && !nav.contains(e.target)) {
            closeMobileNav();
        }
    });

    // 공통 콘솔 높이 조절기 초기화
    initConsoleResizer();

    // 윈도우 전역 드래그 앤 드롭 파일 탐색기 열기 방지 및 유실된 드롭 상태 전역 복구
    window.addEventListener('dragover', (e) => {
        e.preventDefault();
    }, false);

    window.addEventListener('dragleave', (e) => {
        // 브라우저 윈도우 창 외부로 포인터가 이탈했을 때 모든 드래그 오버 시각 효과 즉시 해제
        if (!e.relatedTarget || e.relatedTarget === document.documentElement) {
            document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
            if (typeof resetWhisperDragState === 'function') {
                resetWhisperDragState();
            }
        }
    }, false);

    window.addEventListener('drop', (e) => {
        e.preventDefault();
        // 드롭 완료 또는 드롭 유실 후 잔존 시각 상태 안전 복구
        setTimeout(() => {
            document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
            if (typeof resetWhisperDragState === 'function') {
                resetWhisperDragState();
            }
        }, 50);
    }, false);

    window.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
            if (typeof resetWhisperDragState === 'function') {
                resetWhisperDragState();
            }
            closeTopmostModalOnEscape(e);
        }
    });

    // 마지막으로 사용했던 탭 1개만 온디맨드 로드 (초기 램 500MB -> 40MB 대폭 감축)
    let savedTab = appSettings.active_tab_id || localStorage.getItem('active_tab_id') || 'system';
    if (savedTab === 'files') savedTab = 'launch';
    // 저장된 탭이 비활성화된 모듈이면 첫 번째 활성 탭으로 대체한다
    if (window.AppModules && !AppModules.isTabEnabled(savedTab)) {
        savedTab = AppModules.firstEnabledTab() || 'system';
    }
    switchTab(savedTab);
    window.__appReady = true;
});
