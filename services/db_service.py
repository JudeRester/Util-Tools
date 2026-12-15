"""
중앙 SQLite 데이터베이스 관리자 및 커넥션 풀 매니저
- 데이터베이스 파일: data/app.db
- WAL 모드 및 고성능/충돌방지 PRAGMA 설정
- emails, notes, diagrams, quick_launch, shortcuts, generators 테이블 및 인덱스 관리
- 기존 JSON 파일들로부터 최초 1회 자동 마이그레이션 지원
"""
import os
import json
import sqlite3
import re
import time
import datetime
import threading
from core.paths import APP_DIR, BUNDLE_DIR, DATA_DIR, DB_PATH, TEMPLATES_DIR

# 각 모듈별 JSON 파일 경로 (마이그레이션 및 폴백용: *.example.json은 번들의 templates 폴더에서 참조)
EMAILS_JSON_PATH = os.path.join(APP_DIR, "emails.json")
EMAILS_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "emails.example.json")

NOTES_JSON_PATH = os.path.join(APP_DIR, "notes.json")
NOTES_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "notes.example.json")

DIAGRAMS_JSON_PATH = os.path.join(APP_DIR, "diagrams.json")
DIAGRAMS_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "diagrams.example.json")

QUICK_LAUNCH_JSON_PATH = os.path.join(APP_DIR, "quick_launch.json")
QUICK_LAUNCH_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "quick_launch.example.json")

SHORTCUTS_JSON_PATH = os.path.join(APP_DIR, "shortcuts.json")
SHORTCUTS_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "shortcuts.example.json")

GENERATORS_JSON_PATH = os.path.join(APP_DIR, "generators.json")
GENERATORS_EXAMPLE_PATH = os.path.join(TEMPLATES_DIR, "generators.example.json")

_init_lock = threading.Lock()
_is_initialized = False


def _ensure_data_dir():
    """data 폴더가 없으면 자동 생성"""
    if not os.path.exists(DATA_DIR):
        os.makedirs(DATA_DIR, exist_ok=True)


def clean_subject(subject):
    """이메일 제목에서 회신/전달/상태 접두사를 제거하고 정규화된 스레드 제목 반환"""
    if not subject:
        return "(제목 없음)"
    
    s = str(subject).strip()
    prefix_pattern = re.compile(
        r'^(?:'
        r'(?:re|fwd?|fw|답장|전달)(?:\[\d+\]|\(\d+\))?\s*[:：\-]\s*'
        r'|\[(?:re|fwd?|fw|회수|공유|답장|전달|참고|재전달)\]\s*'
        r'|\((?:re|fwd?|fw|회수|공유|답장|전달|참고|재전달|remind|추가설명)\)\s*'
        r'|(?:회수|공유|답장|전달|재전달)\s*[:：\-]\s*'
        r')+',
        re.IGNORECASE
    )
    
    prev = None
    while prev != s:
        prev = s
        s = prefix_pattern.sub('', s).strip()
        
    s = re.sub(r'\s+', ' ', s).strip()
    return s if s else "(제목 없음)"


def _open_connection():
    """
    고성능 & 충돌 방지 설정이 적용된 SQLite 데이터베이스 커넥션 반환
    - PRAGMA journal_mode=WAL (동시 읽기/쓰기 지원)
    - PRAGMA synchronous=NORMAL (디스크 I/O 최적화 및 크래시 안전)
    - PRAGMA busy_timeout=5000 (동시성 락 대기 5초)
    - PRAGMA foreign_keys=ON (외래 키 제약 조건 활성화)
    """
    _ensure_data_dir()
    conn = sqlite3.connect(DB_PATH, timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def get_db_connection():
    """
    초기화가 보장된 SQLite 커넥션 반환.
    init_db() 는 멱등이며, 아직 실행되지 않았다면 첫 사용 시점에 실행한다.
    서비스 모듈 임포트만으로는 DB 를 만들거나 변경하지 않는다. main.py 가 init() 을 명시적으로 호출하지만
    그 호출 순서에 의존하지 않도록 첫 사용 시에도 초기화를 보장한다.
    """
    if not _is_initialized:
        init_db()
    return _open_connection()


def _safe_log(msg):
    try:
        print(msg, flush=True)
    except Exception:
        try:
            safe_msg = msg.encode('ascii', errors='replace').decode('ascii')
            print(safe_msg, flush=True)
        except Exception:
            pass


def _migrate_emails_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM emails")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(EMAILS_JSON_PATH):
        json_path = EMAILS_JSON_PATH
    elif os.path.exists(EMAILS_EXAMPLE_PATH):
        json_path = EMAILS_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 emails 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            emails_data = json.load(f)

        if not isinstance(emails_data, list) or len(emails_data) == 0:
            return

        records = []
        for em in emails_data:
            em_id = em.get("id", "")
            if not em_id:
                continue
            subject = em.get("subject", "(제목 없음)") or "(제목 없음)"
            clean_sub = em.get("clean_subject") or clean_subject(subject)
            thread_key = em.get("thread_key") or clean_sub.lower()
            from_addr = em.get("from") or em.get("from_addr", "") or ""
            to_addr = em.get("to") or em.get("to_addr", "") or ""
            date_str = em.get("date") or em.get("date_str", "") or ""
            category = em.get("category") or "기타"
            snippet = em.get("snippet", "") or ""
            body_text = em.get("body_text", "") or ""
            body_html = em.get("body_html", "") or ""
            
            raw_att = em.get("attachments")
            if raw_att is None:
                raw_att = em.get("attachments_json", "[]")
            if isinstance(raw_att, (list, dict)):
                attachments_json = json.dumps(raw_att, ensure_ascii=False)
            else:
                attachments_json = str(raw_att) if raw_att else "[]"

            message_id = em.get("message_id", "") or ""
            in_reply_to = em.get("in_reply_to", "") or ""
            references_header = em.get("references") or em.get("references_header", "") or ""
            file_path = em.get("file_path", "") or ""
            created_at = em.get("created_at", "") or ""

            records.append((
                em_id, subject, clean_sub, thread_key,
                from_addr, to_addr, date_str, category,
                snippet, body_text, body_html, attachments_json,
                message_id, in_reply_to, references_header,
                file_path, created_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO emails (
                    id, subject, clean_subject, thread_key,
                    from_addr, to_addr, date_str, category,
                    snippet, body_text, body_html, attachments_json,
                    message_id, in_reply_to, references_header,
                    file_path, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 이메일이 data/app.db로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 이메일 마이그레이션 실패: {e}")


def _migrate_notes_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM notes")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(NOTES_JSON_PATH):
        json_path = NOTES_JSON_PATH
    elif os.path.exists(NOTES_EXAMPLE_PATH):
        json_path = NOTES_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 notes 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            notes_data = json.load(f)

        if not isinstance(notes_data, list) or len(notes_data) == 0:
            return

        records = []
        for idx, item in enumerate(notes_data):
            note_id = str(item.get("id") or f"note_{int(time.time() * 1000)}_{idx}")
            title = item.get("title", "") or ""
            content = item.get("content", "") or ""
            category = item.get("category", "") or ""
            color = item.get("color", "") or ""
            is_pinned = 1 if item.get("is_pinned") else 0
            updated_at = item.get("updated_at") or item.get("updatedAt") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            created_at = item.get("created_at") or item.get("createdAt") or updated_at

            records.append((
                note_id, title, content, category, color, is_pinned, created_at, updated_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO notes (
                    id, title, content, category, color, is_pinned, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 메모가 data/app.db(notes)로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 메모 마이그레이션 실패: {e}")


def _seed_default_note_categories_if_needed(conn):
    """기본 카테고리(전체 메모, 스크래치패드, 업무, 개인) 시딩"""
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM note_categories")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    defaults = [
        ("all", "전체 메모", "📌", 0, 1),
        ("scratch", "스크래치패드", "🧪", 1, 1),
        ("work", "업무", "💼", 2, 0),
        ("personal", "개인", "🏠", 3, 0),
    ]
    try:
        with conn:
            conn.executemany("""
                INSERT OR IGNORE INTO note_categories (id, name, icon, sort_order, is_system)
                VALUES (?, ?, ?, ?, ?)
            """, defaults)
        _safe_log("[SQLite Setup] 기본 메모 카테고리 4종(전체, 스크래치패드, 업무, 개인) 시딩 완료")
    except Exception as e:
        _safe_log(f"[SQLite Setup] 기본 메모 카테고리 시딩 실패: {e}")


def _migrate_diagrams_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM diagrams")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(DIAGRAMS_JSON_PATH):
        json_path = DIAGRAMS_JSON_PATH
    elif os.path.exists(DIAGRAMS_EXAMPLE_PATH):
        json_path = DIAGRAMS_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 diagrams 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            diagrams_data = json.load(f)

        if not isinstance(diagrams_data, list) or len(diagrams_data) == 0:
            return

        records = []
        for idx, item in enumerate(diagrams_data):
            diag_id = str(item.get("id") or f"diag_{int(time.time() * 1000)}_{idx}")
            title = item.get("title", "") or ""
            code = item.get("code", "") or ""
            category = item.get("category", "") or ""
            diag_type = item.get("type", "") or ""
            description = item.get("description", "") or ""
            updated_at = item.get("updated_at") or item.get("updatedAt") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            created_at = item.get("created_at") or item.get("createdAt") or updated_at

            records.append((
                diag_id, title, code, category, diag_type, description, created_at, updated_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO diagrams (
                    id, title, code, category, type, description, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 다이어그램이 data/app.db(diagrams)로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 다이어그램 마이그레이션 실패: {e}")


def _migrate_quick_launch_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM quick_launch")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(QUICK_LAUNCH_JSON_PATH):
        json_path = QUICK_LAUNCH_JSON_PATH
    elif os.path.exists(QUICK_LAUNCH_EXAMPLE_PATH):
        json_path = QUICK_LAUNCH_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 quick_launch 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            ql_data = json.load(f)

        if not isinstance(ql_data, list) or len(ql_data) == 0:
            return

        records = []
        for idx, item in enumerate(ql_data):
            ql_id = str(item.get("id") or f"ql_{int(time.time() * 1000)}_{idx}")
            title = item.get("name") or item.get("title", "") or ""
            path = item.get("command") or item.get("path", "") or ""
            icon = item.get("icon", "⚡") or "⚡"
            category = item.get("type") or item.get("category", "cmd") or "cmd"
            description = item.get("desc") or item.get("description", "") or ""
            order_index = int(item.get("order_index", idx))
            created_at = item.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            records.append((
                ql_id, title, path, icon, category, description, order_index, created_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO quick_launch (
                    id, title, path, icon, category, description, order_index, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 빠른 실행 항목이 data/app.db(quick_launch)로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 빠른 실행 마이그레이션 실패: {e}")


def _migrate_shortcuts_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM shortcuts")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(SHORTCUTS_JSON_PATH):
        json_path = SHORTCUTS_JSON_PATH
    elif os.path.exists(SHORTCUTS_EXAMPLE_PATH):
        json_path = SHORTCUTS_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 shortcuts 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            sc_data = json.load(f)

        if not isinstance(sc_data, list) or len(sc_data) == 0:
            return

        records = []
        for idx, item in enumerate(sc_data):
            sc_id = str(item.get("id") or f"sc_{int(time.time() * 1000)}_{idx}")
            title = item.get("name") or item.get("title", "") or ""
            key_combo = item.get("key_combo", "") or ""
            url_or_path = item.get("path") or item.get("url_or_path", "") or ""
            category = item.get("category", "folder") or "folder"
            description = item.get("description") or item.get("desc", "") or ""
            icon = item.get("icon", "📁") or "📁"
            created_at = item.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            records.append((
                sc_id, title, key_combo, url_or_path, category, description, icon, created_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO shortcuts (
                    id, title, key_combo, url_or_path, category, description, icon, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 바로가기가 data/app.db(shortcuts)로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 바로가기 마이그레이션 실패: {e}")


def _migrate_generators_from_json_if_needed(conn):
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM generators")
    count = cursor.fetchone()[0]
    if count > 0:
        return

    json_path = None
    if os.path.exists(GENERATORS_JSON_PATH):
        json_path = GENERATORS_JSON_PATH
    elif os.path.exists(GENERATORS_EXAMPLE_PATH):
        json_path = GENERATORS_EXAMPLE_PATH

    if not json_path:
        return

    _safe_log(f"[SQLite Migration] {os.path.basename(json_path)}에서 generators 테이블로 데이터 이전 중...")
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            gen_data = json.load(f)

        if not isinstance(gen_data, list) or len(gen_data) == 0:
            return

        records = []
        for idx, item in enumerate(gen_data):
            gen_id = str(item.get("id") or f"gen_{int(time.time() * 1000)}_{idx}")
            title = item.get("name") or item.get("title", "") or ""
            language = item.get("language", "javascript") or "javascript"
            template = item.get("code") or item.get("template", "") or ""
            description = item.get("description", "") or ""
            category = item.get("category", "") or ""
            icon = item.get("icon", "🔢") or "🔢"
            
            raw_vars = item.get("variables_json") or item.get("variables", "[]")
            if isinstance(raw_vars, (list, dict)):
                variables_json = json.dumps(raw_vars, ensure_ascii=False)
            else:
                variables_json = str(raw_vars) if raw_vars else "[]"
            created_at = item.get("created_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            records.append((
                gen_id, title, language, template, description, category, icon, variables_json, created_at
            ))

        with conn:
            conn.executemany("""
                INSERT OR REPLACE INTO generators (
                    id, title, language, template, description, category, icon, variables_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, records)

        _safe_log(f"[SQLite Migration] 총 {len(records):,}개의 데이터 생성기가 data/app.db(generators)로 성공적으로 마이그레이션되었습니다!")
    except Exception as e:
        _safe_log(f"[SQLite Migration] 데이터 생성기 마이그레이션 실패: {e}")


def init_db():
    """데이터베이스 테이블 생성, 인덱스 생성 및 전체 JSON 모듈 초기 데이터 마이그레이션 수행"""
    global _is_initialized
    if _is_initialized:
        return

    with _init_lock:
        if _is_initialized:
            return

        _ensure_data_dir()
        conn = _open_connection()
        try:
            with conn:
                # 1. emails 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS emails (
                        id TEXT PRIMARY KEY,
                        subject TEXT,
                        clean_subject TEXT,
                        thread_key TEXT,
                        from_addr TEXT,
                        to_addr TEXT,
                        date_str TEXT,
                        category TEXT DEFAULT '기타',
                        snippet TEXT,
                        body_text TEXT,
                        body_html TEXT,
                        attachments_json TEXT DEFAULT '[]',
                        message_id TEXT,
                        in_reply_to TEXT,
                        references_header TEXT,
                        file_path TEXT,
                        created_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_category ON emails(category);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_thread_key ON emails(thread_key);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_date ON emails(date_str);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_created_at ON emails(created_at);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_emails_sort ON emails(created_at DESC, date_str DESC);")

                # 2. notes 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS notes (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        content TEXT,
                        category TEXT DEFAULT '',
                        color TEXT DEFAULT '',
                        is_pinned INTEGER DEFAULT 0,
                        created_at TEXT,
                        updated_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_created_at ON notes(created_at);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_updated_at ON notes(updated_at);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_pinned ON notes(is_pinned);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_notes_sort ON notes(is_pinned DESC, updated_at DESC, created_at DESC);")

                # 3. diagrams 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS diagrams (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        code TEXT,
                        category TEXT,
                        type TEXT DEFAULT '',
                        description TEXT,
                        created_at TEXT,
                        updated_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_diagrams_category ON diagrams(category);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_diagrams_updated_at ON diagrams(updated_at);")

                # 4. quick_launch 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS quick_launch (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        path TEXT,
                        icon TEXT DEFAULT '⚡',
                        category TEXT DEFAULT 'cmd',
                        description TEXT DEFAULT '',
                        order_index INTEGER DEFAULT 0,
                        created_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_quick_launch_order ON quick_launch(order_index);")

                # 5. shortcuts 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS shortcuts (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        key_combo TEXT DEFAULT '',
                        url_or_path TEXT,
                        category TEXT DEFAULT 'folder',
                        description TEXT DEFAULT '',
                        icon TEXT DEFAULT '📁',
                        created_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_shortcuts_category ON shortcuts(category);")

                # 6. generators 테이블
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS generators (
                        id TEXT PRIMARY KEY,
                        title TEXT,
                        language TEXT DEFAULT 'javascript',
                        template TEXT,
                        description TEXT,
                        category TEXT,
                        icon TEXT DEFAULT '🔢',
                        variables_json TEXT DEFAULT '[]',
                        created_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_generators_category ON generators(category);")

                # 7. mock_templates 테이블 (커스텀 모의 데이터 양식)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS mock_templates (
                        id TEXT PRIMARY KEY,
                        title TEXT NOT NULL,
                        description TEXT DEFAULT '',
                        icon TEXT DEFAULT '📋',
                        schema_json TEXT NOT NULL,
                        created_at TEXT,
                        updated_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_mock_templates_updated ON mock_templates(updated_at);")

                # 8. ai_embeddings 테이블 (초경량 바이너리 벡터 DB 캐시)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS ai_embeddings (
                        key TEXT PRIMARY KEY,
                        hash TEXT NOT NULL,
                        vector BLOB NOT NULL,
                        updated_at TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_embeddings_hash ON ai_embeddings(hash);")

                # 9. redmine_config 테이블 (Redmine 연결 설정)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS redmine_config (
                        id TEXT PRIMARY KEY,
                        server_url TEXT,
                        api_key TEXT,
                        user_id INTEGER,
                        user_name TEXT,
                        user_login TEXT,
                        auto_sync INTEGER DEFAULT 1,
                        sync_interval_min INTEGER DEFAULT 5,
                        sync_scope TEXT DEFAULT 'all_open',
                        sync_limit INTEGER DEFAULT 300,
                        sync_project_id INTEGER DEFAULT 0,
                        updated_at TEXT
                    );
                """)
                # 기존 DB 테이블 컬럼 마이그레이션 방어 로직
                try:
                    conn.execute("ALTER TABLE redmine_config ADD COLUMN sync_scope TEXT DEFAULT 'all_open';")
                except Exception:
                    pass
                try:
                    conn.execute("ALTER TABLE redmine_config ADD COLUMN sync_limit INTEGER DEFAULT 300;")
                except Exception:
                    pass
                try:
                    conn.execute("ALTER TABLE redmine_config ADD COLUMN sync_project_id INTEGER DEFAULT 0;")
                except Exception:
                    pass

                # 10. redmine_issues 테이블 (일감 로컬 캐시)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS redmine_issues (
                        id INTEGER PRIMARY KEY,
                        project_id INTEGER,
                        project_name TEXT,
                        tracker_id INTEGER,
                        tracker_name TEXT,
                        status_id INTEGER,
                        status_name TEXT,
                        priority_id INTEGER,
                        priority_name TEXT,
                        author_id INTEGER,
                        author_name TEXT,
                        assigned_to_id INTEGER,
                        assigned_to_name TEXT,
                        subject TEXT,
                        description TEXT,
                        start_date TEXT,
                        due_date TEXT,
                        done_ratio INTEGER DEFAULT 0,
                        estimated_hours REAL,
                        updated_on TEXT,
                        created_on TEXT,
                        is_my_issue INTEGER DEFAULT 0,
                        raw_json TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_project ON redmine_issues(project_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_status ON redmine_issues(status_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_assigned ON redmine_issues(assigned_to_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_my ON redmine_issues(is_my_issue);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_due ON redmine_issues(due_date);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_updated ON redmine_issues(updated_on);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_issues_sort ON redmine_issues(updated_on DESC, id DESC);")

                # 11. redmine_wikis 테이블 (프로젝트 위키 문서 로컬 캐시)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS redmine_wikis (
                        id TEXT PRIMARY KEY,
                        project_id TEXT,
                        project_name TEXT,
                        title TEXT,
                        version INTEGER DEFAULT 1,
                        author_name TEXT,
                        comments TEXT,
                        text TEXT,
                        updated_on TEXT,
                        created_on TEXT,
                        raw_json TEXT
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_wikis_project ON redmine_wikis(project_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_wikis_title ON redmine_wikis(title);")

                # 12. redmine_projects 테이블 (프로젝트 목록 캐시 및 즐겨찾기/주요 프로젝트)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS redmine_projects (
                        id INTEGER PRIMARY KEY,
                        name TEXT,
                        identifier TEXT,
                        description TEXT,
                        status INTEGER DEFAULT 1,
                        is_favorite INTEGER DEFAULT 0,
                        favorite_order INTEGER DEFAULT 0
                    );
                """)

                try:
                    conn.execute("ALTER TABLE redmine_projects ADD COLUMN is_favorite INTEGER DEFAULT 0;")
                except Exception:
                    pass
                try:
                    conn.execute("ALTER TABLE redmine_projects ADD COLUMN favorite_order INTEGER DEFAULT 0;")
                except Exception:
                    pass

                try:
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_redmine_projects_fav ON redmine_projects(is_favorite, favorite_order);")
                except Exception:
                    pass

                # 13. redmine_meta 테이블 (상태, 트래커, 우선순위 메타데이터 캐시)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS redmine_meta (
                        key TEXT PRIMARY KEY,
                        data_json TEXT,
                        updated_at TEXT
                    );
                """)

                # 14. audio_files 테이블 (오디오 원본 파일 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS audio_files (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        file_path TEXT NOT NULL UNIQUE,
                        filename TEXT NOT NULL,
                        file_size INTEGER NOT NULL,
                        duration_sec REAL DEFAULT 0.0,
                        created_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_audio_files_created ON audio_files(created_at DESC);")

                # 15. transcription_runs 테이블 (전사 및 화자 분리 실행 이력)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS transcription_runs (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        audio_id INTEGER NOT NULL,
                        model_name TEXT DEFAULT 'small',
                        language TEXT DEFAULT 'ko',
                        stt_device TEXT DEFAULT 'cuda',
                        enable_diarization INTEGER DEFAULT 0,
                        diarization_provider TEXT DEFAULT 'cpu',
                        num_speakers INTEGER DEFAULT 0,
                        cluster_threshold REAL DEFAULT 0.5,
                        status TEXT DEFAULT 'PENDING',
                        progress REAL DEFAULT 0.0,
                        current_phase TEXT DEFAULT 'PENDING',
                        rtf REAL DEFAULT 0.0,
                        eta_sec REAL DEFAULT 0.0,
                        segments_json TEXT DEFAULT '[]',
                        speaker_names_json TEXT DEFAULT '{}',
                        error_message TEXT DEFAULT '',
                        created_at TEXT DEFAULT (datetime('now', 'localtime')),
                        updated_at TEXT DEFAULT (datetime('now', 'localtime')),
                        FOREIGN KEY(audio_id) REFERENCES audio_files(id) ON DELETE CASCADE
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_audio ON transcription_runs(audio_id);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON transcription_runs(status);")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_updated ON transcription_runs(updated_at DESC);")

                # 16. ocr_history 테이블 (OCR 인식 이력 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS ocr_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        source_type TEXT NOT NULL,
                        filename TEXT DEFAULT '',
                        image_width INTEGER DEFAULT 0,
                        image_height INTEGER DEFAULT 0,
                        extracted_text TEXT NOT NULL,
                        blocks_json TEXT DEFAULT '[]',
                        thumbnail_path TEXT DEFAULT '',
                        latency_ms REAL DEFAULT 0.0,
                        created_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_ocr_history_created ON ocr_history(created_at DESC);")

                # 17. calendar_reminders 테이블 (캘린더 개별 일정 알림 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS calendar_reminders (
                        event_uid TEXT PRIMARY KEY,
                        calendar_name TEXT DEFAULT '',
                        title TEXT NOT NULL,
                        start_datetime TEXT NOT NULL,
                        reminder_minutes INTEGER DEFAULT 10,
                        is_enabled INTEGER DEFAULT 1,
                        is_notified INTEGER DEFAULT 0,
                        created_at TEXT DEFAULT (datetime('now', 'localtime')),
                        updated_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_calendar_reminders_active ON calendar_reminders(is_enabled, is_notified, start_datetime);")

                # 18. note_categories 테이블 (빠른 메모 상위 보관함/카테고리 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS note_categories (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        icon TEXT DEFAULT '📁',
                        sort_order INTEGER DEFAULT 0,
                        is_system INTEGER DEFAULT 0,
                        created_at TEXT DEFAULT (datetime('now', 'localtime')),
                        updated_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_note_categories_order ON note_categories(sort_order ASC);")

                # 19. qr_history 테이블 (QR 코드 스캔 및 생성 이력 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS qr_history (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        action_type TEXT NOT NULL,
                        content TEXT NOT NULL,
                        title TEXT DEFAULT '',
                        format_type TEXT DEFAULT 'text',
                        created_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_qr_history_created ON qr_history(created_at DESC);")

                # 20. calendar_events_cache 테이블 (캘린더 구독별 일정 스냅샷 로컬 캐시)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS calendar_events_cache (
                        calendar_id TEXT PRIMARY KEY,
                        calendar_name TEXT DEFAULT '',
                        calendar_url TEXT DEFAULT '',
                        events_json TEXT DEFAULT '[]',
                        updated_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)

                # 21. imap_accounts 테이블 (IMAP 계정 설정 및 동기화 상태 관리)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS imap_accounts (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        account_name TEXT NOT NULL,
                        host TEXT NOT NULL,
                        port INTEGER DEFAULT 993,
                        use_ssl INTEGER DEFAULT 1,
                        username TEXT NOT NULL,
                        password TEXT DEFAULT '',
                        auth_type TEXT DEFAULT 'password',
                        oauth_client_id TEXT DEFAULT '',
                        oauth_client_secret TEXT DEFAULT '',
                        oauth_refresh_token TEXT DEFAULT '',
                        oauth_access_token TEXT DEFAULT '',
                        oauth_token_expiry INTEGER DEFAULT 0,
                        folder TEXT DEFAULT 'INBOX',
                        poll_interval_minutes INTEGER DEFAULT 0,
                        last_sync_at TEXT,
                        created_at TEXT DEFAULT (datetime('now', 'localtime')),
                        updated_at TEXT DEFAULT (datetime('now', 'localtime'))
                    );
                """)
                existing_imap_cols = {
                    row["name"] for row in conn.execute("PRAGMA table_info(imap_accounts)").fetchall()
                }
                imap_migration_cols = [
                    ("auth_type", "TEXT DEFAULT 'password'"),
                    ("oauth_client_id", "TEXT DEFAULT ''"),
                    ("oauth_client_secret", "TEXT DEFAULT ''"),
                    ("oauth_refresh_token", "TEXT DEFAULT ''"),
                    ("oauth_access_token", "TEXT DEFAULT ''"),
                    ("oauth_token_expiry", "INTEGER DEFAULT 0"),
                    ("poll_interval_minutes", "INTEGER DEFAULT 0"),
                ]
                for col_name, col_def in imap_migration_cols:
                    if col_name not in existing_imap_cols:
                        try:
                            conn.execute(f"ALTER TABLE imap_accounts ADD COLUMN {col_name} {col_def};")
                        except Exception:
                            pass

                # 비정상 종료 등으로 진행 중 상태에 머물러 있는 오래된 작업 복구 (Stale Run Recovery)
                conn.execute("""
                    UPDATE transcription_runs
                    SET status = 'FAILED', current_phase = 'INTERRUPTED', error_message = '애플리케이션 비정상 종료로 중단됨', updated_at = datetime('now', 'localtime')
                    WHERE status IN ('PENDING', 'TRANSCRIBING', 'DIARIZING', 'ALIGNING');
                """)

            # 1회 자동 마이그레이션 및 기본 카테고리 시딩 실행
            _migrate_emails_from_json_if_needed(conn)
            _migrate_notes_from_json_if_needed(conn)
            _seed_default_note_categories_if_needed(conn)
            _migrate_diagrams_from_json_if_needed(conn)
            _migrate_quick_launch_from_json_if_needed(conn)
            _migrate_shortcuts_from_json_if_needed(conn)
            _migrate_generators_from_json_if_needed(conn)

            _is_initialized = True
        finally:
            conn.close()


def init():
    """서비스 수명 주기 훅 (멱등): DB 스키마 초기화와 1회성 마이그레이션.

    임포트 시점이 아니라 main.py 가 단일 인스턴스 검사를 통과한 뒤에 호출한다.
    """
    init_db()


def get_calendar_reminders(only_active=False):
    """캘린더 알림 목록 조회"""
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        if only_active:
            cur.execute("""
                SELECT event_uid, calendar_name, title, start_datetime, reminder_minutes, is_enabled, is_notified, created_at, updated_at
                FROM calendar_reminders 
                WHERE is_enabled = 1 AND is_notified = 0 
                ORDER BY start_datetime ASC
            """)
        else:
            cur.execute("""
                SELECT event_uid, calendar_name, title, start_datetime, reminder_minutes, is_enabled, is_notified, created_at, updated_at
                FROM calendar_reminders 
                ORDER BY start_datetime ASC
            """)
        rows = cur.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def set_calendar_reminder(event_uid, calendar_name, title, start_datetime, reminder_minutes=10, is_enabled=1):
    """캘린더 개별 일정 알림 설정/갱신 (UPSERT)"""
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("""
                INSERT INTO calendar_reminders (event_uid, calendar_name, title, start_datetime, reminder_minutes, is_enabled, is_notified, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, datetime('now', 'localtime'), datetime('now', 'localtime'))
                ON CONFLICT(event_uid) DO UPDATE SET
                    calendar_name = excluded.calendar_name,
                    title = excluded.title,
                    start_datetime = excluded.start_datetime,
                    reminder_minutes = excluded.reminder_minutes,
                    is_enabled = excluded.is_enabled,
                    is_notified = 0,
                    updated_at = datetime('now', 'localtime')
            """, (event_uid, calendar_name, title, start_datetime, reminder_minutes, 1 if is_enabled else 0))
        return True
    finally:
        conn.close()


def delete_calendar_reminder(event_uid):
    """캘린더 개별 일정 알림 삭제 (완전 제거)"""
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("DELETE FROM calendar_reminders WHERE event_uid = ?", (event_uid,))
        return True
    finally:
        conn.close()


def mark_calendar_reminder_notified(event_uid):
    """알림 발송 완료 처리 (중복 발송 방지)"""
    conn = get_db_connection()
    try:
        with conn:
            conn.execute("""
                UPDATE calendar_reminders 
                SET is_notified = 1, updated_at = datetime('now', 'localtime')
                WHERE event_uid = ?
            """, (event_uid,))
        return True
    finally:
        conn.close()


def save_calendar_cache(calendar_id, calendar_name, calendar_url, events_list):
    """캘린더 구독별 파싱된 일정 목록을 SQLite 캐시 테이블에 저장 (UPSERT)"""
    conn = get_db_connection()
    try:
        events_json = json.dumps(events_list or [], ensure_ascii=False)
        with conn:
            conn.execute("""
                INSERT INTO calendar_events_cache (calendar_id, calendar_name, calendar_url, events_json, updated_at)
                VALUES (?, ?, ?, ?, datetime('now', 'localtime'))
                ON CONFLICT(calendar_id) DO UPDATE SET
                    calendar_name = excluded.calendar_name,
                    calendar_url = excluded.calendar_url,
                    events_json = excluded.events_json,
                    updated_at = datetime('now', 'localtime')
            """, (str(calendar_id), calendar_name or "", calendar_url or "", events_json))
        return True
    finally:
        conn.close()


def get_calendar_cache(calendar_id=None):
    """저장된 캘린더 일정 로컬 캐시 조회 (단일 ID 또는 전체 맵 반환)"""
    conn = get_db_connection()
    try:
        cur = conn.cursor()
        if calendar_id is not None:
            cur.execute("""
                SELECT calendar_id, calendar_name, calendar_url, events_json, updated_at
                FROM calendar_events_cache
                WHERE calendar_id = ?
            """, (str(calendar_id),))
            row = cur.fetchone()
            if not row:
                return None
            try:
                events = json.loads(row["events_json"] or "[]")
            except Exception:
                events = []
            return {
                "calendar_id": row["calendar_id"],
                "calendar_name": row["calendar_name"],
                "calendar_url": row["calendar_url"],
                "events": events,
                "updated_at": row["updated_at"]
            }
        else:
            cur.execute("""
                SELECT calendar_id, calendar_name, calendar_url, events_json, updated_at
                FROM calendar_events_cache
            """)
            rows = cur.fetchall()
            result = {}
            for row in rows:
                try:
                    events = json.loads(row["events_json"] or "[]")
                except Exception:
                    events = []
                result[row["calendar_id"]] = {
                    "calendar_id": row["calendar_id"],
                    "calendar_name": row["calendar_name"],
                    "calendar_url": row["calendar_url"],
                    "events": events,
                    "updated_at": row["updated_at"]
                }
            return result
    finally:
        conn.close()


def prune_calendar_cache(valid_calendar_ids):
    """구독 해제된 캘린더의 오래된 캐시 레코드 정리"""
    conn = get_db_connection()
    try:
        valid_ids = [str(cid) for cid in (valid_calendar_ids or []) if cid is not None]
        with conn:
            if not valid_ids:
                conn.execute("DELETE FROM calendar_events_cache")
            else:
                placeholders = ",".join("?" for _ in valid_ids)
                conn.execute(f"DELETE FROM calendar_events_cache WHERE calendar_id NOT IN ({placeholders})", valid_ids)
        return True
    finally:
        conn.close()


