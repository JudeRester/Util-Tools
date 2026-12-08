# 🦊 Redmine 연동 시스템 및 일감/위키 관리 아키텍처 (Redmine Integration Architecture)

Util-Tools는 로컬 환경에서 사내 또는 외부 Redmine 서버와 연동하여 **내 일감(Issues) 실시간 모니터링**, **프로젝트 위키(Wiki) 뷰어 및 에디터**, **일감 속성 인라인 변경**, **주요 관심 프로젝트(⭐ 즐겨찾기) 우선순위 필터링**을 제공하는 생산성 통합 모듈을 탑재하고 있습니다.

---

## 1. 🏛️ 시스템 아키텍처 및 데이터 흐름

```mermaid
flowchart TD
    subgraph RedmineServer ["1. 사내 / 외부 Redmine 서버 (REST API)"]
        RS["Redmine REST API Endpoint\n(/issues.json, /projects.json, /wiki/*.json)"]
    end

    subgraph BackendEngine ["2. Python 백엔드 서비스 레이어 (services/redmine_service.py)"]
        Sync["백그라운드 동기화 엔진\n(sync_redmine_issues, fetch_redmine_projects)"]
        Cache[("중앙 SQLite 캐시 (data/app.db)\nredmine_issues, redmine_projects, redmine_wikis")]
        Tray["시스템 트레이 알림 엔진 (core/tray.py)\n신규/수정 일감 실시간 풍선 알림"]
        API["@eel.expose API 인터페이스\n(get_redmine_issues, toggle_redmine_project_favorite 등)"]
    end

    subgraph FrontendUI ["3. 프론트엔드 UI 대시보드 (web/js/redmine.js)"]
        Issues["일감(Issues) 대시보드\n• ⭐ 주요 프로젝트 전용 필터\n• 4대 상태 통계 칩 & 실시간 검색\n• 인라인 별표(⭐) 토글"]
        QuickAction["실시간 빠른 속성 변경바\n(상태, 진척도 %, 담당자 인라인 수정)"]
        Journals["댓글 / 진행 히스토리 타임라인 & 코멘트 등록"]
        Wiki["프로젝트 위키 뷰어 & 실시간 마크다운/텍스타일 에디터"]
    end

    RS <-->|HTTPS REST API / API Key| Sync
    Sync -->|오프라인 영구 보관| Cache
    Sync -->|변경 감지 시| Tray
    Cache <--> API
    API <--> Issues
    API <--> QuickAction
    API <--> Journals
    API <--> Wiki
```

---

## 2. 🌟 핵심 기능 및 기술적 특징

### 2-1. ⭐ 주요 관심 프로젝트 (즐겨찾기) 우선순위 필터링
- **문제점 해결**: 여러 프로젝트가 존재하는 환경에서 주로 담당하는 1~5개 프로젝트를 매번 검색하거나 목록에서 찾는 번거로움을 해결했습니다.
- **`<optgroup>` 최상단 고정**: 일감 필터, 위키 프로젝트, 새 일감 등록 모달 드롭다운 최상단에 `⭐ 주요 관심 프로젝트` 그룹이 우선 노출됩니다.
- **`[⭐ 주요 프로젝트만]` 필터**: 등록된 관심 프로젝트의 일감만 필터링하여 즉시 조회 및 통계 계산.
- **인라인 별표 토글**: 일감 카드 및 상세 뷰어에서 별표(`⭐`/`☆`)를 클릭하면 모달을 열지 않고도 즉시 주요 프로젝트로 등록/해제.

### 2-2. ⚡ 로컬 오프라인 캐싱 & 델타 동기화
- 네트워크 지연을 줄이고 UI 응답성을 유지하기 위해 모든 일감, 위키, 프로젝트 메타데이터를 SQLite DB(`redmine_*`)에 캐싱합니다.
- 백그라운드 주기적 동기화(1~60분)를 통해 서버의 변경 사항을 자동으로 감지하여 동기화합니다.

### 2-3. 🔔 백그라운드 트레이 알림 시스템
- 백그라운드 폴링 중 내게 새롭게 할당된 일감이나 상태가 변경된 일감이 감지되면 Windows 시스템 트레이를 통해 알림을 띄웁니다.

### 2-4. 💬 진행 히스토리(Journals) 및 인라인 코멘트 등록
- 일감의 상태 변경 이력, 담당자 변경, 필드 수정 내역을 타임라인 칩으로 시각화.
- 모달을 통해 진행 코멘트(Notes)를 등록하면 서버에 전송됨과 동시에 로컬 캐시가 즉시 갱신됩니다.

### 2-5. 📝 프로젝트 위키(Wiki) 실시간 뷰어 & 에디터
- 프로젝트별 위키 목차를 사이드바 트리로 렌더링.
- Textile 및 Markdown 서식을 자동으로 변환하여 다크 테마로 렌더링.
- 위키 내용을 애플리케이션 내에서 즉시 수정하고 서버로 직접 저장할 수 있는 통합 에디터 제공.

### 2-6. 🎯 유형(Tracker)별 사용 가능한 상태(Status) 동적 필터링
- **유형별 상태 매핑 자동 구성**: 일감 캐시 DB와 트래커 기본 설정으로부터 `유형 ↔ 사용 가능 상태` 매핑(`tracker_status_map`)을 자동 산출.
- **메인 필터 바 연동**: 상단 유형 필터(`redmine-tracker-filter`) 선택 시, 상태 필터(`redmine-status-filter`) 옵션이 해당 유형에서 실제로 사용 가능한 상태 목록으로 실시간 재구성(선택된 상태 유효성 검증 및 리셋 지원).
- **상세 뷰어 빠른 속성 바 연동**: 일감 상세 뷰어의 상태 셀렉트박스(`quick-issue-status-select`)도 해당 일감의 유형에 맞는 상태만 제공하며, 유형 변경 시 상태 목록이 즉시 동기화.

---

## 3. 🛠️ 백엔드 서비스 API 명세 (`services/redmine_service.py`)

모든 함수는 `@eel.expose`로 데스크톱 프론트엔드와 비동기 바인딩됩니다:

| 함수 시그니처 | 주요 파라미터 | 반환값 (`dict`) | 설명 |
| :--- | :--- | :--- | :--- |
| `get_redmine_config()` | 없음 | `{"status": "success", "config": {...}}` | 저장된 Redmine 연동 환경설정 반환 |
| `test_redmine_connection(server_url, api_key)` | `server_url` (str), `api_key` (str) | `{"status": "success", "user": {...}}` | Redmine 서버 연결 및 API 키 유효성 검증 (`/users/current.json`) |
| `save_redmine_config(server_url, api_key, auto_sync=True, sync_interval_min=5, sync_scope='all_open', sync_limit=300, sync_project_id=0)` | 연결 및 동기화 범위 파라미터 | `{"status": "success", ...}` | Redmine 서버 연결 설정 저장 및 동기화 범위 반영 |
| `fetch_redmine_metadata()` | 없음 | `{"status": "success", ...}` | 트래커, 상태, 우선순위 및 유형별 상태 매핑 서버 동기화 |
| `get_redmine_metadata()` | 없음 | `{"status": "success", ...}` | 캐시된 메타데이터 및 유형별 상태 매핑(`tracker_status_map`) 반환 |
| `get_redmine_tracker_status_map()` | 없음 | `{"status": "success", "tracker_status_map": {...}}` | 유형(Tracker)별 사용 가능한 상태 ID 매핑 사전 반환 |
| `fetch_redmine_projects()` | 없음 | `{"status": "success", "projects": [...]}` | 서버로부터 전체 프로젝트 목록 동기화 (페이지네이션, 즐겨찾기 유지) |
| `get_redmine_projects()` | 없음 | `{"status": "success", "projects": [...]}` | SQLite 캐시에서 `is_favorite DESC` 순으로 프로젝트 조회 |
| `toggle_redmine_project_favorite(project_id, is_favorite=None)` | `project_id` (int), `is_favorite` (bool \| None) | `{"status": "success", "is_favorite": 1/0}` | 특정 프로젝트의 주요 프로젝트(⭐) 상태 토글 |
| `set_redmine_favorite_projects(project_ids)` | `project_ids` (list of int) | `{"status": "success", ...}` | 주요 프로젝트 즐겨찾기 목록 일괄 저장 |
| `sync_redmine_issues(project_id=None, limit=None, scope=None)` | `project_id`, `limit`, `scope` | `{"status": "success", ...}` | 서버에서 일감 목록 페이지네이션 동기화 및 Bulk Upsert |
| `sync_redmine_all(force=False)` | `force` (bool) | `{"status": "success", ...}` | 프로젝트, 메타데이터, 일감 일괄 동기화 |
| `get_redmine_issues(filter_my=False, project_id=None, status_id=None, tracker_id=None, priority_id=None, search_query=None, assignee=None, due_today=False, fav_projects_only=False)` | 다중 필터 조건 | `{"status": "success", "issues": [...], "stats": {...}}` | SQLite 로컬 캐시 다중 필터 및 통계 조회 |
| `get_redmine_issue_detail(issue_id, refresh_from_server=True)` | `issue_id` (int), `refresh_from_server` (bool) | `{"status": "success", "issue": {...}}` | 일감 상세, 진행 히스토리(Journals) 및 첨부파일 조회 |
| `get_redmine_project_members(project_id)` | `project_id` (int) | `{"status": "success", "members": [...]}` | 프로젝트 멤버/그룹 목록 조회 |
| `update_redmine_issue(issue_id, status_id=None, done_ratio=None, notes=None, priority_id=None, assigned_to_id=None, tracker_id=None, due_date=None, start_date=None, estimated_hours=None, subject=None)` | `issue_id` (int) 및 갱신 필드/코멘트 | `{"status": "success", ...}` | 상태, 진척도, 담당자, 우선순위, 유형, 코멘트 등 실시간 갱신 (`PUT /issues/{id}.json`) |
| `create_redmine_issue(project_id, subject, description='', tracker_id=None, status_id=None, priority_id=None, assigned_to_id=None, due_date=None, done_ratio=0)` | 일감 생성 필드 | `{"status": "success", ...}` | 신규 일감 등록 (`POST /issues.json`) |
| `fetch_project_wikis(project_id_or_ident)` | `project_id_or_ident` (str) | `{"status": "success", "wikis": [...]}` | 프로젝트 위키 목차 서버 동기화 |
| `get_redmine_wikis(project_id_or_ident)` | `project_id_or_ident` (str) | `{"status": "success", "wikis": [...]}` | SQLite 캐시된 프로젝트 위키 목록 조회 |
| `get_redmine_wiki_detail(project_id_or_ident, title, refresh_from_server=True)` | `project_id_or_ident`, `title`, `refresh_from_server` | `{"status": "success", "wiki": {...}}` | 위키 페이지 본문 및 메타데이터 조회 |
| `save_redmine_wiki_page(project_id_or_ident, title, text, comments='')` | `project_id_or_ident`, `title`, `text`, `comments` | `{"status": "success", ...}` | 위키 페이지 수정 및 서버 저장 (`PUT /projects/{id}/wiki/{title}.json`) |
| `check_redmine_updates_for_notification(last_check_iso=None)` | `last_check_iso` (str \| None) | `{"status": "success", ...}` | 백그라운드 신규 할당·변경 일감 감지 (트레이 알림용) |

---

## 4. 🗄️ SQLite 데이터 모델 및 캐싱 구조

1. **`redmine_config`**: 사용자 API 키, 서버 주소, 백그라운드 동기화 주기 설정 (단일 프로필).
2. **`redmine_projects`**: 프로젝트 식별자, 이름 및 **`is_favorite` / `favorite_order`** 즐겨찾기 컬럼.
3. **`redmine_issues`**: 일감 번호, 트래커, 상태, 담당자, 진척도, 마감일, 내 일감 플래그(`is_my_issue`) 및 전체 JSON.
4. **`redmine_wikis`**: `{project_id}:{title}` 복합 키 기반 위키 문서 본문 및 버전 캐시.
5. **`redmine_meta`**: 상태(Statuses), 트래커(Trackers), 우선순위(Priorities) 메타데이터 캐시.

---

## 5. 💻 프론트엔드 상태 머신 (`web/js/redmine.js`)

`redmineState` 전역 객체로 일감과 위키의 라이프사이클을 단일 방향으로 통제합니다:
- `redmineState.filterFavoriteProjectsOnly`: 주요 프로젝트(⭐) 우선 필터 플래그.
- `onRedmineFilterChange()`: 250ms 디바운스를 적용하여 검색어 타이핑 시 불필요한 중복 쿼리를 방지하고 부드러운 렌더링 유지.
- `toggleProjectFavoriteInline(projectId, event)`: DOM 리렌더링 없이 현재 화면의 카드 및 상세 뷰어 별표를 즉각적으로 갱신.
