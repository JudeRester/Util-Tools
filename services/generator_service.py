"""
데이터 생성(Data Generator) 서비스 모듈
사용자가 직접 로직을 수정/추가할 수 있는 동적 생성기 시스템 지원
"""
import random
import json
from core import rpc

DEFAULT_GENERATORS = [
    {
        "id": "1",
        "name": "사업자등록번호",
        "icon": "🏢",
        "category": "금융/세무",
        "description": "국세청 체크섬 알고리즘 검증을 통과하는 유효한 사업자등록번호 생성",
        "variables": [],
        "code": """// 국세청 유효 사업자등록번호 생성 (1개 반환)
const weights = [1, 3, 7, 1, 3, 7, 1, 3, 5];
const digits = [Math.floor(Math.random() * 9) + 1];
for (let i = 0; i < 8; i++) digits.push(Math.floor(Math.random() * 10));

let chkSum = 0;
for (let i = 0; i < 8; i++) chkSum += weights[i] * digits[i];
const p9 = weights[8] * digits[8];
chkSum += Math.floor(p9 / 10) + (p9 % 10);
digits.push((10 - (chkSum % 10)) % 10);

const raw = digits.join('');
return `${raw.slice(0,3)}-${raw.slice(3,5)}-${raw.slice(5)}`;"""
    },
    {
        "id": "2",
        "name": "UUID v4 고유 식별자",
        "icon": "🆔",
        "category": "식별자",
        "description": "RFC 4122 표준 범용 고유 식별자(UUID v4) 생성",
        "variables": [],
        "code": """// UUID v4 생성
if (crypto && crypto.randomUUID) {
    return crypto.randomUUID();
}
return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function(c) {
    const r = Math.random() * 16 | 0, v = c == 'x' ? r : (r & 0x3 | 0x8);
    return v.toString(16);
});"""
    },
    {
        "id": "3",
        "name": "강력한 무작위 비밀번호",
        "icon": "🔑",
        "category": "보안/인증",
        "description": "영문 대소문자, 숫자, 특수문자가 모두 포함된 보안 비밀번호",
        "variables": [
            {
                "id": "var_pwd_len",
                "name": "length",
                "label": "비밀번호 길이",
                "type": "number",
                "defaultValue": 16,
                "description": "생성할 비밀번호 자리수 (최소 4자리)"
            },
            {
                "id": "var_pwd_syms",
                "name": "includeSymbols",
                "label": "특수문자 포함",
                "type": "select",
                "defaultValue": "true",
                "options": "true:포함 (!@#$...), false:미포함 (영문+숫자)",
                "description": "특수기호 사용 여부"
            }
        ],
        "code": """// 강력한 비밀번호 생성 (파라미터 지원: params.length, params.includeSymbols)
const len = (typeof params !== 'undefined' && params && params.length) ? Math.max(4, parseInt(params.length, 10)) : 16;
const useSyms = (typeof params !== 'undefined' && params && params.includeSymbols !== undefined) ? (String(params.includeSymbols) === 'true') : true;

const upper = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const lower = "abcdefghijklmnopqrstuvwxyz";
const nums = "0123456789";
const syms = "!@#$%^&*()_+-=[]{}|";
const all = upper + lower + nums + (useSyms ? syms : "");

let pwd = [
    upper[Math.floor(Math.random() * upper.length)],
    lower[Math.floor(Math.random() * lower.length)],
    nums[Math.floor(Math.random() * nums.length)]
];
if (useSyms) {
    pwd.push(syms[Math.floor(Math.random() * syms.length)]);
}

for (let i = pwd.length; i < len; i++) {
    pwd.push(all[Math.floor(Math.random() * all.length)]);
}
return pwd.sort(() => Math.random() - 0.5).join('');"""
    },
    {
        "id": "4",
        "name": "가상 한국인 더미 정보",
        "icon": "👤",
        "category": "더미 데이터",
        "description": "테스트용 가상 한국인 이름과 010 가상 휴대폰 번호 세트",
        "variables": [],
        "code": """// 가상 한국인 이름 + 가상 휴대폰 번호 생성
const lastNames = ["김", "이", "박", "최", "정", "강", "조", "윤", "장", "임", "한", "오", "서", "신", "권", "황", "안", "송", "류", "홍"];
const firstNames = ["민준", "서준", "도윤", "예준", "시우", "하준", "서연", "서윤", "지우", "서현", "하은", "민서", "지유", "윤서", "채원", "지원", "준혁", "도현", "태민", "수빈"];

const name = lastNames[Math.floor(Math.random() * lastNames.length)] + firstNames[Math.floor(Math.random() * firstNames.length)];
const mid = String(Math.floor(Math.random() * 9000) + 1000);
const last = String(Math.floor(Math.random() * 9000) + 1000);
const phone = `010-${mid}-${last}`;

return `${name} (${phone})`;"""
    },
    {
        "id": "5",
        "name": "UNIX 타임스탬프 & ISO 일시",
        "icon": "⏰",
        "category": "일시/변환",
        "description": "현재 시각 기준 밀리초/초 단위 Epoch 타임스탬프 및 ISO 8601 문자열",
        "variables": [],
        "code": """// 현재 시간 타임스탬프 및 ISO 문자열
const now = new Date();
return `Timestamp (ms): ${now.getTime()}\nTimestamp (s):  ${Math.floor(now.getTime() / 1000)}\nISO 8601:       ${now.toISOString()}\nLocal (KST):     ${now.toLocaleString()}`;"""
    },
    {
        "id": "6",
        "name": "무작위 32자 HEX 토큰",
        "icon": "🎲",
        "category": "보안/인증",
        "description": "API 키 및 세션 테스트용 16진수(HEX) 무작위 시크릿 토큰",
        "variables": [
            {
                "id": "var_hex_bytes",
                "name": "bytes",
                "label": "바이트 수",
                "type": "number",
                "defaultValue": 16,
                "description": "생성할 바이트 크기 (16바이트 = 32자 HEX)"
            }
        ],
        "code": """// 무작위 HEX 토큰 생성 (파라미터 지원: params.bytes)
const numBytes = (typeof params !== 'undefined' && params && params.bytes) ? Math.max(1, parseInt(params.bytes, 10)) : 16;
const bytes = new Uint8Array(numBytes);
if (window.crypto && crypto.getRandomValues) {
    crypto.getRandomValues(bytes);
} else {
    for (let i = 0; i < numBytes; i++) bytes[i] = Math.floor(Math.random() * 256);
}
return Array.from(bytes).map(b => b.toString(16).padStart(2, '0')).join('');"""
    }
]


from services.db_service import get_db_connection


@rpc.expose
def get_generators():
    """등록된 생성기 목록 반환 (SQLite 중앙 DB 조회)"""
    try:
        conn = get_db_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, title, language, template, description, category, icon, variables_json, created_at
                FROM generators
                ORDER BY id ASC
            """)
            rows = cursor.fetchall()

            if not rows:
                records = []
                for gen in DEFAULT_GENERATORS:
                    vars_json = json.dumps(gen.get("variables", []), ensure_ascii=False)
                    records.append((
                        str(gen["id"]), gen.get("name", "생성기"), "javascript",
                        gen.get("code", ""), gen.get("description", ""),
                        gen.get("category", "기타"), gen.get("icon", "🔢"),
                        vars_json, ""
                    ))
                with conn:
                    conn.executemany("""
                        INSERT OR REPLACE INTO generators (
                            id, title, language, template, description, category, icon, variables_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, records)
                cursor.execute("""
                    SELECT id, title, language, template, description, category, icon, variables_json, created_at
                    FROM generators
                    ORDER BY id ASC
                """)
                rows = cursor.fetchall()

            data = []
            for r in rows:
                raw_vars = r["variables_json"] or "[]"
                try:
                    vars_list = json.loads(raw_vars) if isinstance(raw_vars, str) else raw_vars
                except Exception:
                    vars_list = []

                title = r["title"] or ""
                tmpl = r["template"] or ""
                desc = r["description"] or ""
                cat = r["category"] or ""
                icon = r["icon"] or "🔢"

                data.append({
                    "id": str(r["id"]),
                    "name": title,
                    "title": title,
                    "code": tmpl,
                    "template": tmpl,
                    "description": desc,
                    "desc": desc,
                    "category": cat,
                    "icon": icon,
                    "variables": vars_list,
                    "created_at": r["created_at"] or ""
                })
            return {"status": "success", "data": data}
        finally:
            conn.close()
    except Exception as e:
        return {"status": "error", "message": str(e), "data": DEFAULT_GENERATORS}


@rpc.expose
def save_generators(generators_list):
    """생성기 목록 저장 (SQLite 트랜잭션 동기화)"""
    if not isinstance(generators_list, list):
        return {"status": "error", "message": "유효하지 않은 생성기 목록입니다."}

    try:
        conn = get_db_connection()
        try:
            records = []
            active_ids = []
            for gen in generators_list:
                gid = str(gen.get("id") or "")
                if not gid:
                    continue
                active_ids.append(gid)
                title = gen.get("name") or gen.get("title", "") or ""
                template = gen.get("code") or gen.get("template", "") or ""
                description = gen.get("description") or gen.get("desc", "") or ""
                category = gen.get("category", "") or ""
                icon = gen.get("icon", "🔢") or "🔢"
                raw_vars = gen.get("variables") or gen.get("variables_json", [])
                vars_str = json.dumps(raw_vars, ensure_ascii=False) if isinstance(raw_vars, (list, dict)) else str(raw_vars)

                records.append((gid, title, "javascript", template, description, category, icon, vars_str, ""))

            with conn:
                if active_ids:
                    placeholders = ",".join("?" for _ in active_ids)
                    conn.execute(f"DELETE FROM generators WHERE id NOT IN ({placeholders})", active_ids)
                else:
                    conn.execute("DELETE FROM generators")

                if records:
                    conn.executemany("""
                        INSERT OR REPLACE INTO generators (
                            id, title, language, template, description, category, icon, variables_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, records)

            return {"status": "success", "message": "데이터 생성기 목록이 안전하게 저장되었습니다."}
        finally:
            conn.close()
    except Exception as e:
        return {"status": "error", "message": f"저장 실패: {str(e)}"}


@rpc.expose
def reset_default_generators():
    """기본 생성기 템플릿으로 복원"""
    default_copy = [g.copy() for g in DEFAULT_GENERATORS]
    res = save_generators(default_copy)
    return {
        "status": res["status"],
        "data": default_copy,
        "message": "기본 생성기 목록으로 복원되었습니다."
    }
