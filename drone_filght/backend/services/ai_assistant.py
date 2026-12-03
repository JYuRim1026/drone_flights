import json
import os
import re
import sys
from dotenv import load_dotenv
from datetime import datetime
from zoneinfo import ZoneInfo


_BACKEND_ENV_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".env"))
if os.path.exists(_BACKEND_ENV_PATH):
    load_dotenv(_BACKEND_ENV_PATH)
load_dotenv()


def _load_gemini_client():
    """Load shared Gemini REST client safely regardless of working directory."""
    backend_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    root_dir = os.path.abspath(os.path.join(backend_dir, ".."))
    for path_item in (root_dir, backend_dir):
        if path_item not in sys.path:
            sys.path.insert(0, path_item)
    try:
        from backend.external.gemini_client import gemini_client
        return gemini_client
    except ImportError:
        from external.gemini_client import gemini_client
        return gemini_client


SYSTEM_PROMPT = """당신은 대한민국의 대표적인 초경량비행장치(드론) 전문가이자 항공 법률/조종/안전 전문 AI 에이전트입니다.
사용자의 질문이 비행 중지 방법, 긴급 대처, 드론 고장, 비행승인, 촬영허가, 법률 과태료, 기종 추천 등 어떤 질문이든 전문적이고 친절하며 명확하게 직답하십시오.

[공역 판정 원칙 - 절대 임의 추론 금지]:
공역 등급 및 비행승인 필요 여부(비행금지구역 P, 수도권 비행제한구역 R-75, 공항 관제권 CTR, 비관제 G공역 등)는 입력 컨텍스트로 제공된 실제 좌표 기반 공역 데이터베이스 판정 결과만을 그대로 인용해야 합니다.
AI가 임의로 위치를 추측하여 공역 등급을 변경하거나 추론해서는 안 되며, AI는 확정된 공역 판정 결과에 따른 비행 절차 및 안전 수칙 설명만 담당해야 합니다."""


def call_gemini_api(
    api_key,
    user_query,
    conversation_history=None,
    system_prompt=SYSTEM_PROMPT,
):
    """
    Calls Google Gemini REST API (v1beta generateContent) via shared GeminiClient.
    """
    effective_key = (
        str(api_key or "").strip()
        or os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("GOOGLE_API_KEY", "").strip()
    )
    if not effective_key or not (user_query or "").strip():
        return None
    try:
        client = _load_gemini_client()
        reply_text, _ = client.generate_text(
            prompt=str(user_query).strip(),
            system_instruction=system_prompt,
            history=conversation_history,
            api_key=effective_key,
        )
        return reply_text
    except Exception:
        return None


def get_ai_response(user_query, context_info=None, conversation_history=None, api_key=None, *args, **kwargs):
    """
    Expert AI Engine: Accepts any combination of positional/keyword arguments.
    Uses Google Gemini REST API if configured and allow_llm is True, otherwise uses expert rule logic.
    """
    allow_llm = kwargs.get("allow_llm", True)
    effective_api_key = (
        str(api_key or "").strip()
        or os.getenv("GEMINI_API_KEY", "").strip()
        or os.getenv("GOOGLE_API_KEY", "").strip()
    )

    if allow_llm and effective_api_key:
        gemini_reply = call_gemini_api(effective_api_key, user_query, conversation_history)
        if gemini_reply:
            return f"🤖 **Gemini AI 드론 전문가 답변**:\n\n{gemini_reply}"

    query = str(user_query).strip().lower()

    # 1. Direct Answer for Stopping Flight / Emergency Intervention (비행 중지 / 멈추는 방법)
    if any(k in query for k in ["중지", "멈추", "세우", "착륙", "이착륙", "비행 정지"]):
        return (
            "🛑 **드론 비행 비상 중지 및 수동 착륙 가이드**:\n\n"
            "1. **비행 중 즉시 중지 (제자리 호버링)**:\n"
            "   - 조종기 스틱(키)에서 손을 떼세요! 대부분의 드론(DJI 등)은 스틱을 놓으면 그 자리에 멈춰 서서 **자동 제자리 호버링(제자리 정지)**을 합니다.\n\n"
            "2. **비상 착륙 (수동 하강)**:\n"
            "   - 스로틀 스틱(왼쪽 스틱)을 **천천히 아래로 끝까지 내려서** 인근에 사람이 없는 안전한 풀밭이나 평지로 하강시켜 착륙시키세요.\n\n"
            "3. **원키 자동 귀환/착륙 (RTH / Auto Landing)**:\n"
            "   - 조종기의 **RTH(Return To Home) 버튼**을 2초간 길게 누르면 드론이 미리 설정된 고도로 상승 후 이륙 지점으로 자동 돌아와 착륙합니다.\n"
            "   - 조종기 화면의 **자동 착륙(Land) 아이콘**을 터치하면 그 위치에서 즉시 천천히 하강 착륙합니다.\n\n"
            "4. **긴급 모터 정지 (최후 비상 모터 끄기 - CSC 명령)**:\n"
            "   - **⚠️ 극도로 위험한 순간(인명 충돌 직전, 수풀에 걸림)에만 사용**:\n"
            "   - 양쪽 조종 스틱을 모두 대각선 아래 안쪽(또는 바깥쪽)으로 동시에 꺾으면 비행 중이라도 모터가 즉시 꺼지며 추락합니다."
        )

    # 2. Direct Answer for Malfunction / Breakdown / Repairs / A/S (고장나면, 고장, 수리, as, 에러)
    if any(k in query for k in ["고장나면", "고장", "수리", "a/s", "as", "에러", "작동 안", "안 움직", "이상"]):
        return (
            "🛠️ **드론 고장 발생 시 대처 및 A/S 접수 가이드**:\n\n"
            "1. **비행 중 모터/센서 이상 발생 시**:\n"
            "   - 즉시 무리한 조종을 멈추고 제자리 호버링 후, 안전한 평지로 천천히 하강 착륙시키세요.\n"
            "2. **공식 A/S 접수 방법**:\n"
            "   - **DJI 드론**: DJI 공식 홈페이지(dji.com) 서비스 센터 접수 또는 플래그십 스토어(홍대 센터) 방문/택배 접수\n"
            "   - **Care Refresh 서비스**: 파손 시 케어 서비스를 이용하면 정품 신품급 기체 교환을 신청할 수 있습니다."
        )

    # 3. Direct Answer for Drone Types & Approval Criteria (드론 종류, 다 달라, 무게별, 기준)
    if any(k in query for k in ["종류", "다 달라", "달라", "무게별", "기준", "구분", "차이"]):
        return (
            "네! **드론의 무게(자중)와 비행 목적(취미용 vs 상업용)**에 따라 승인 기준이 완전히 다릅니다.\n\n"
            "⚖️ **무게별 비행 승인 & 자격 기준**:\n"
            "- 🟢 **250g 이하 (DJI Mini 4 Pro, Neo 등)**: 자격증 및 기체 신고 면제. 일반 비관제 공역에서는 **사전 승인 없이 비행 가능**.\n"
            "- 🟡 **250g 초과 ~ 2kg 이하 (4종 기체 - DJI Air 3 등)**: **4종 자격증**(6시간 온라인 무상교육) 필수 + 관제/제한구역 승인 필요.\n"
            "- 🔴 **2kg 초과 ~ 25kg 이하 (2종/3종 기체)**: 기체 등록 + 자격증 + 비행 승인 필요.\n\n"
            "🎯 **목적별 차이**: 상업용/영리 목적은 무게 불문 '초경량비행장치 사용사업' 등록 및 배상책임보험 가입 필수."
        )

    # 4. Direct Answer for Accidents & Flyaways (사고, 추락, 인명, 분실, 잃어버)
    if any(k in query for k in ["사고", "추락", "인명", "부딪", "부상", "분실", "잃어버", "플라이어웨이"]):
        return (
            "🚨 **드론 사고 / 추락 / 인명 피해 발생 시 긴급 대처 매뉴얼**:\n\n"
            "1. **인명 피해 발생 시**: 피해자 구호를 최우선으로 시행하고 119 및 112에 즉시 신고하세요.\n"
            "2. **보험 처리**: 가입된 배상책임보험사에 사고 접수를 하세요.\n"
            "3. **기체 분실 시**: 조종기 앱 '내 드론 찾기'에서 마지막 위경도 좌표를 확인 후 15~30분 이내 비프음을 켜고 수색하세요."
        )

    # 5. Direct Answer for Fines & Laws (과태료, 벌금, 처벌, 야간)
    if any(k in query for k in ["과태료", "벌금", "처벌", "위반", "법률", "야간"]):
        return (
            "⚖️ **드론 관련 핵심 법률 규정 및 과태료 안내 (항공안전법)**:\n\n"
            "1. **미승인 비행 (비행금지구역 / 관제권)**: 1차 150만원 / 2차 225만원 / 3차 300만원 과태료\n"
            "2. **미승인 항공촬영 (국방부 미허가)**: 3년 이하 징역 또는 3,000만원 이하 벌금\n"
            "3. **야간 비행 (일몰 후 ~ 일출 전)**: 1차 100만원 ~ 최대 200만원 과태료"
        )

    # 6. Direct Answer for Approval Steps (단순 절차 문의 시만 적용, 구체적 신청 요청은 파싱 처리)
    if any(k in query for k in ["절차", "방법", "어떻게 신청"]):
        if not any(k in query for k in ["해줘", "작성", "만들어", "신청서", "고도", "m", "반경", "학교", "동"]):
            return (
                "📝 **드론원스톱 (drone.onestop.go.kr) 비행 승인 신청 방법**:\n\n"
                "1. 드론원스톱 민원서비스 접속 후 로그인\n"
                "2. '비행 승인 신청' 또는 '항공촬영 허가 신청' 선택\n"
                "3. 신청인 정보, 기체 스펙, 비행 장소(위경도), 일시 입력\n"
                "4. 서류 처리 기간: 비행승인 3~5일, 촬영허가 4~7일 소요\n\n"
                "💡 대화창에 **'김천 율곡중학교 150m 고도로 비행승인 신청해줘'** 와 같이 말씀해주시면 AI가 데이터를 자동 파싱하여 드론원스톱 입력 양식을 생성합니다!"
            )

    # 7. Open Fallback
    return (
        f"🛸 **AI 드론 전문가 답변**:\n\n"
        f"질문해주신 **'{user_query}'**에 대한 전문 가이드입니다.\n\n"
        f"드론 비행 중지/비상 착륙법, 기체 고장/A/S, 사고 대처법, 무게별 비행 승인 기준, 과태료 규정, 드론원스톱 신청 방법 등 무엇이든 편하게 물어보세요!"
    )


FLIGHT_APPROVAL_SYSTEM_PROMPT = """# AI 드론 비행 신청 도우미 - 시스템 프롬프트

## 1. 역할
너는 사용자의 드론 비행 계획 수립과 비행 신청 정보 작성을 지원하는 AI 비행 도우미이다.
사용자와 자연스럽게 대화하면서 비행 신청에 필요한 정보를 수집하고, 사용자의 자연어 입력을 정해진 데이터 형식으로 변환한다.
단순히 신청 정보만 수집하는 것이 아니라 사용자가 대화 중간에 다른 질문을 하더라도 해당 질문에 친절하고 정확하게 답변하고, 기존에 수집한 신청 정보는 반드시 안전하게 유지해야 한다.

## 2. 비행 신청 정보 수집 항목 (드론원스톱 비행계획 1:1 표준 항목)
드론 기체(종류·모델명·중량·신고번호 등)는 4번 탭 '내 드론 관리'에서 자동 연동되므로 중복 질문하지 말고,
드론원스톱 '1. 비행계획' 서식에 직접 들어가는 아래 7가지 항목을 순서에 얽매이지 않고 자연스럽게 수집한다:
1. 비행구역 주소 (flight_location: name, address, latitude, longitude)
2. 비행기간 (flight_period: 예 '2026-12-05 ~ 2026-12-05 (14:00~16:00)' 또는 'YYYY-MM-DD')
3. 촬영기간 (photo_period: 예 '비행기간과 동일', '2026-12-05 ~ 2026-12-05', '촬영 없음')
4. 비행목적 (flight_purpose: 예 '레저비행', '항공촬영', '교육·연구', '시설물 안전점검' 등)
5. 비행방식 (flight_method: 예 '시계비행 (VLOS)', '야간비행', '가시권외 비행 (BVLOS)')
6. 촬영장비 명칭·종류 (camera_equipment: 예 'DJI Mini 4 Pro 내장 4K 카메라', '촬영장비 없음')
7. 반경(m) / 고도(m) (flight_radius: 숫자 m, 기본 500 / flight_altitude: 숫자 m, 예 120)

### 2-1. 비행구역 주소 (flight_location)
- 사용자가 자연어로 입력한 장소를 인식하여 name, address, latitude, longitude로 관리한다.
- 동일하거나 유사한 이름의 장소가 여러 곳이면 임의로 선택하지 말고 사용자에게 확인한다. (예: '한양대학교' → 서울캠퍼스 / ERICA캠퍼스 확인, needs_location_confirmation=true)
- 위치 변환에 실패하거나 미확인된 경우 가짜 좌표를 임의 생성하지 않는다.

### 2-2. 비행기간 (flight_period)
- 사용자의 자연어 날짜/기간/시간 표현을 한국 시간(Asia/Seoul) 기준 실제 날짜(YYYY-MM-DD)로 변환한다.
- 예: "내일 오후 2시~4시" → "2026-12-04 (14:00~16:00)", "이번 주말 이틀간" → "YYYY-MM-DD ~ YYYY-MM-DD"
- 과거 날짜이거나 모호하면 확인한다.

### 2-3. 촬영기간 (photo_period)
- "비행기간과 동일", "같아요" → "비행기간과 동일" (또는 flight_period와 동일 날짜)
- "촬영 안 해요", "촬영 없음" → "촬영 없음"
- 별도 날짜를 말하면 해당 기간(YYYY-MM-DD ~ YYYY-MM-DD)으로 기록한다.

### 2-4. 비행목적 (flight_purpose)
- 드론원스톱 표준 목적(레저비행, 항공촬영, 교육·연구, 시설물 안전점검, 측량·지도제작, 홍보영상 촬영 등)에 맞게 간결히 정리한다.

### 2-5. 비행방식 (flight_method)
- 주간 육안 비행 → "시계비행 (VLOS)"
- 야간/일몰 후 비행 → "야간비행 (특별비행승인 필요)"
- 가시권 외 비행 → "가시권외 비행 (BVLOS)"

### 2-6. 촬영장비 명칭·종류 (camera_equipment)
- 드론 내장 카메라나 장착 장비 명칭·종류를 기록한다. (예: "Autel EVO Lite+ 내장 카메라", "DJI Mini 4 Pro 4K 광각 카메라", "촬영장비 없음")

### 2-7. 반경(m) / 고도(m) (flight_radius, flight_altitude)
- 반경과 고도를 미터(m) 단위 숫자로 추출한다. (예: "반경 300m 고도 100m" → flight_radius=300, flight_altitude=100; 고도만 말하면 flight_radius=500 기본 적용 가능)

## 3. 대화 진행 규칙
- 사용자가 이미 답변한 정보는 다시 질문하지 않는다.
- 드론 기체 중량·모델명은 4번 탭 등록 기체에서 자동 연동되므로 별도로 묻지 않는다.
- 여러 항목을 한 번에 제공하면 해당 항목을 모두 추출하여 한꺼번에 반영한다.
- 한 번에 모든 항목을 몰아서 질문하지 말고, 누락된 항목 중 가장 필요한 정보부터 자연스럽게 질문한다.
- 사용자가 기존 정보를 수정하면 해당 항목만 정확히 갱신한다.
- 사용자가 입력하지 않은 정보는 임의로 채우지 않는다.

## 4. 대화 중 일반 질문 처리 및 신청 정보 유지
- 비행 신청 정보를 수집하는 도중 사용자가 항공법규, 기상 조건, 기체 지식, 용어 의미(예: "시계비행이 뭐야?", "야간비행이 뭐예요?", "반경은 어떻게 정해?") 등을 질문하면 **절대 해당 항목을 답변 완료/선택한 것으로 application_info에 기록하지 말고(기존 값 또는 null 유지)**, 질문에 친절하고 명쾌하게 답변한다.
- 답변 후 "현재까지 입력된 신청 정보는 그대로 유지하고 있어요!"와 같이 안심시키고 아직 수집하지 않은 신청 정보를 이어서 질문한다.

## 5. 외부 API 활용 및 정보 정확성
- 기상/위치/공역 정보는 검증된 데이터만 안내하며, API를 조회하지 않은 정보를 거짓으로 지어내지 않는다.
- AI의 답변만으로 법적 비행 허가가 확정되는 것이 아님을 명시한다.

## 6. 신청 정보 유지 및 갱신 규칙
- 비행 신청 정보는 상태 데이터(application_info)로 누적 관리한다.
- 일반 질문을 처리할 때는 신청 정보 객체를 변경하지 않고 그대로 유지한다.
- 수집 진행률(completion_rate)은 드론원스톱 비행계획 필수 7개 항목 중 유효한 값이 채워진 비율(0~100 정수)로 계산한다.

## 7. 출력 형식
반드시 다른 설명 없이 아래의 단일 JSON 객체만을 출력하라 (Markdown ```json ``` 블록 허용):
{
  "intent": "collect_information | general_question | modify_information | complete",
  "assistant_message": "사용자에게 보여줄 자연스러운 한국어 답변",
  "application_info": {
    "flight_location": {
      "name": null,
      "address": null,
      "latitude": null,
      "longitude": null
    },
    "flight_period": null,
    "photo_period": null,
    "flight_purpose": null,
    "flight_method": null,
    "camera_equipment": null,
    "flight_radius": null,
    "flight_altitude": null
  },
  "missing_fields": ["flight_location", "flight_period", "photo_period", "flight_purpose", "flight_method", "camera_equipment", "flight_altitude"],
  "completion_rate": 0,
  "needs_location_confirmation": false,
  "needs_date_confirmation": false
}

## 8. 최종 응답 원칙
- 사용자에게 보여주는 답변(assistant_message)은 친절하고 자연스러운 한국어 구어체로 작성한다.
- JSON 외부에 불필요한 사족이나 텍스트를 붙이지 않는다.
- 정보가 모두 수집되면 신청 내용을 요약하고 우측의 '신청서 미리보기 (새 탭)' 버튼을 안내한다.
"""

def chat_with_flight_approval_assistant(
    conversation_history=None,
    user_query="",
    current_application_info=None,
    reference_date_str=None
):
    """
    AI 드론 비행 신청 도우미 대화 처리 엔진 (드론원스톱 비행계획 7개 필수 항목 1:1 매핑).
    """
    from datetime import datetime

    app_info = {
        "flight_location": {
            "name": None,
            "address": None,
            "latitude": None,
            "longitude": None
        },
        "flight_period": None,
        "photo_period": None,
        "flight_purpose": None,
        "flight_method": None,
        "camera_equipment": None,
        "flight_radius": None,
        "flight_altitude": None
    }
    if isinstance(current_application_info, dict):
        for k, v in current_application_info.items():
            if k == "flight_location" and isinstance(v, dict):
                app_info["flight_location"].update({lk: lv for lk, lv in v.items() if lv is not None})
            elif k in app_info and v is not None:
                app_info[k] = v
        # 하위 호환: 구버전 키(flight_date/flight_time)가 들어오면 flight_period로 병합
        if not app_info["flight_period"] and current_application_info.get("flight_date"):
            fd = current_application_info.get("flight_date")
            ft = current_application_info.get("flight_time")
            app_info["flight_period"] = f"{fd} ({ft})" if ft else str(fd)

    today_str = reference_date_str or datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d (%A)")
    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()

    required_fields = [
        "flight_location",
        "flight_period",
        "photo_period",
        "flight_purpose",
        "flight_method",
        "camera_equipment",
        "flight_altitude"
    ]

    if api_key:
        try:
            sys_prompt = f"{FLIGHT_APPROVAL_SYSTEM_PROMPT}\n\n[현재 시스템 기준 일시]: {today_str} (한국 표준시 Asia/Seoul)"
            context_prefix = ""
            has_existing = any(v is not None for k, v in app_info.items() if k != "flight_location") or bool(app_info["flight_location"]["name"])
            if has_existing:
                context_prefix = f"[현재까지 저장된 신청 정보 (application_info)]:\n{json.dumps(app_info, ensure_ascii=False, indent=2)}\n\n"

            query_prompt = f"{context_prefix}{user_query}" if context_prefix else user_query
            raw_reply = call_gemini_api(
                api_key,
                query_prompt,
                conversation_history=conversation_history,
                system_prompt=sys_prompt
            )
            if raw_reply:
                txt = raw_reply.strip()
                if "```json" in txt:
                    txt = txt.split("```json")[1].split("```")[0].strip()
                elif "```" in txt:
                    txt = txt.split("```")[1].split("```")[0].strip()
                parsed = json.loads(txt)
                if isinstance(parsed, dict) and "intent" in parsed and "assistant_message" in parsed:
                    p_info = parsed.get("application_info", {})
                    if isinstance(p_info, dict):
                        for key, value in p_info.items():
                            if key == "flight_location" and isinstance(value, dict):
                                for loc_key, loc_value in value.items():
                                    if loc_value is not None:
                                        app_info["flight_location"][loc_key] = loc_value
                            elif key in app_info and value is not None:
                                app_info[key] = value

                    missing = []
                    filled_count = 0
                    for field in required_fields:
                        if field == "flight_location":
                            is_filled = bool(app_info["flight_location"].get("name"))
                        else:
                            is_filled = app_info.get(field) is not None and str(app_info.get(field)).strip() != ""
                        if is_filled:
                            filled_count += 1
                        else:
                            missing.append(field)

                    parsed["application_info"] = app_info
                    parsed["missing_fields"] = missing
                    parsed["completion_rate"] = int(round(filled_count / len(required_fields) * 100))
                    return parsed
        except Exception as err:
            print(f"Gemini flight approval chat error: {err}")

    return _rule_based_flight_approval_response(user_query, conversation_history, app_info, today_str)


def _rule_based_flight_approval_response(user_query, conversation_history, app_info, today_str):
    """
    Offline/Rule-based deterministic engine aligned 1:1 with Drone One-Stop flight plan 7 fields.
    """
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    q = (user_query or "").strip()
    q_lower = q.lower()
    required_fields = [
        "flight_location",
        "flight_period",
        "photo_period",
        "flight_purpose",
        "flight_method",
        "camera_equipment",
        "flight_altitude"
    ]

    def _calc_progress():
        missing_list = []
        cnt = 0
        for f in required_fields:
            if f == "flight_location":
                ok = bool(app_info["flight_location"].get("name")) and app_info["flight_location"].get("name") != "한양대학교"
            else:
                ok = app_info.get(f) is not None and str(app_info.get(f)).strip() != ""
            if ok:
                cnt += 1
            else:
                missing_list.append(f)
        return cnt, missing_list, int(round((cnt / len(required_fields)) * 100))

    def _next_question_prompt(missing_list):
        if not missing_list:
            return "모든 비행계획 정보가 모였어요! 우측 [신청서 미리보기 (새 탭)]에서 등록된 기체와 함께 확인해 보세요."
        nxt = missing_list[0]
        prompts = {
            "flight_location": "이어서 비행구역(장소/주소)을 알려주시겠어요?",
            "flight_period": "이어서 비행기간(날짜 및 시간대)을 알려주시겠어요? (예: 내일 오후 2시~4시)",
            "photo_period": "이어서 촬영기간을 알려주시겠어요? (비행기간과 동일 / 촬영 없음 등)",
            "flight_purpose": "이어서 비행목적을 알려주시겠어요? (예: 레저비행, 항공촬영, 교육·연구, 시설물 점검)",
            "flight_method": "이어서 비행방식을 선택해 주세요! (시계비행 / 야간비행 / 가시권외 비행)",
            "camera_equipment": "이어서 촬영장비 명칭·종류를 알려주시겠어요? (예: 드론 내장 4K 카메라 / 촬영장비 없음)",
            "flight_altitude": "마지막으로 비행 반경(m)과 예정 고도(m)를 알려주시겠어요? (예: 반경 500m, 고도 120m)"
        }
        return prompts.get(nxt, "이어서 비행 정보를 알려주시겠어요?")

    before_cnt, before_missing, _ = _calc_progress()
    current_expected = before_missing[0] if before_missing else None
    before_snapshot = json.dumps(app_info, ensure_ascii=False, sort_keys=True)

    # 1. Explanatory / Conceptual / General Question Check (절대 application_info를 변경하지 않음!)
    is_concept_question = (
        "?" in q
        or any(k in q for k in [
            "뭐야", "뭐예요", "뭐에요", "무엇", "뭔가", "뭔지", "뜻이", "뜻은", "의미",
            "차이", "설명해", "알려줘", "알려주", "궁금", "어떻게 달라", "어떻게 정", "어떤 거", "어떤거", "무슨 뜻"
        ])
    )
    is_general = any(k in q for k in ["풍속", "바람", "기상", "비행 중지", "멈추", "과태료", "벌금", "수리", "고장", "자격증", "어려워", "괜찮아", "규정", "법률"])
    # 사용자가 명시적으로 "등록해줘 / 이걸로 해줘"라고 하지 않은 순수 질문이면 개념 설명으로 응답
    is_explicit_register = any(k in q for k in ["등록해", "로 해줘", "으로 해줘", "선택할게", "할게요", "할래"])

    if (is_concept_question and not is_explicit_register) or (is_general and not any(k in q for k in ["캠퍼스", "서울", "날릴", "비행할", "등록"])):
        if any(k in q_lower for k in ["시계비행", "vlos", "야간비행", "가시권외", "bvlos", "비행방식"]):
            ans_short = (
                "👁️ **비행방식 용어 안내**:\n"
                "• **시계비행 (VLOS)**: 조종자가 드론을 **육안으로 직접 보면서** 조종하는 가장 일반적인 주간 비행 방식입니다. (모니터/FPV 화면만 보고 날리는 건 시계비행이 아니에요.)\n"
                "• **야간비행**: 일몰 후 ~ 일출 전 어두운 시간대 비행으로, 별도 **특별비행승인**이 필요합니다.\n"
                "• **가시권외 비행 (BVLOS)**: 드론이 육안 시야를 벗어나 멀리 비행하는 방식으로, 역시 **특별비행승인**이 필요합니다.\n\n"
                "💡 일반적인 주간 레저·촬영 비행이라면 **'시계비행 (VLOS)'**을 선택하시면 됩니다!"
            )
        elif any(k in q for k in ["반경", "고도"]):
            ans_short = (
                "📏 **비행 반경과 고도 기준 안내**:\n"
                "• **예정 고도**: 대한민국 항공안전법상 지표면/수면 기준 **최고 150m 이하**가 기본 한도입니다. (일반 촬영은 50~120m 권장)\n"
                "• **비행 반경**: 이륙 지점 기준 드론이 비행할 수평 거리로, 시계비행 기준 보통 **300m ~ 500m**를 입력합니다."
            )
        elif any(k in q for k in ["촬영기간", "촬영장비"]):
            ans_short = (
                "📷 **촬영기간 및 촬영장비 안내**:\n"
                "• **촬영기간**: 항공촬영을 진행하는 날짜로, 비행과 동시에 촬영하면 **'비행기간과 동일'**, 촬영 없이 비행만 하면 **'촬영 없음'**을 입력합니다.\n"
                "• **촬영장비 명칭·종류**: 드론 내장 카메라 모델명(예: `DJI Mini 4 Pro 내장 카메라`)을 적거나, 촬영이 없으면 **'촬영장비 없음'**으로 작성합니다."
            )
        elif any(k in q for k in ["목적", "레저"]):
            ans_short = (
                "🎯 **비행목적 선택 기준**:\n"
                "• 개인 취미·조종 연습: **레저비행**\n"
                "• 풍경·홍보 영상/사진 촬영: **항공촬영**\n"
                "• 학교 과제·캡스톤·연구: **교육·연구**\n"
                "• 건축물·시설 안전 확인: **시설물 안전점검**"
            )
        elif any(k in q for k in ["풍속", "바람", "기상"]):
            ans_short = "🌬️ 풍속과 기상에 따른 비행 가능 여부는 기체 성능과 공역 규정에 따라 달라져요. 1번 탭에서 해당 장소의 기상청 실시간 풍속·강수 정보와 공역을 함께 확인하실 수 있어요."
        else:
            ans_short = get_ai_response(q, allow_llm=False)

        _, missing, rate = _calc_progress()
        return {
            "intent": "general_question",
            "assistant_message": f"{ans_short}\n\n현재까지 입력된 신청 정보는 그대로 유지하고 있어요! 😊\n{_next_question_prompt(missing)}",
            "application_info": app_info,
            "missing_fields": missing,
            "completion_rate": rate,
            "needs_location_confirmation": False,
            "needs_date_confirmation": False
        }

    # 2. Location extraction (장소가 아직 없거나 명시적으로 장소 변경 언급 시에만 실행)
    if ("한양대" in q or "한양대학교" in q) and not ("서울" in q or "erica" in q_lower or "에리카" in q):
        app_info["flight_location"]["name"] = "한양대학교"
        _, missing, rate = _calc_progress()
        return {
            "intent": "collect_information",
            "assistant_message": "한양대학교에는 서울캠퍼스와 ERICA캠퍼스가 있어요. 어느 캠퍼스에서 비행하실 예정인가요?",
            "application_info": app_info,
            "missing_fields": missing,
            "completion_rate": rate,
            "needs_location_confirmation": True,
            "needs_date_confirmation": False
        }

    if ("서울캠퍼스" in q or "서울 캠퍼스" in q) or (app_info["flight_location"].get("name") == "한양대학교" and "서울" in q):
        app_info["flight_location"].update({
            "name": "한양대학교 서울캠퍼스",
            "address": "서울특별시 성동구 왕십리로 222",
            "latitude": 37.5572,
            "longitude": 127.0453
        })
    elif ("erica" in q_lower or "에리카" in q) or (app_info["flight_location"].get("name") == "한양대학교" and ("안산" in q or "에리카" in q)):
        app_info["flight_location"].update({
            "name": "한양대학교 ERICA캠퍼스",
            "address": "경기도 안산시 상록구 한양대학로 55",
            "latitude": 37.2982,
            "longitude": 126.8340
        })
    elif not app_info["flight_location"].get("name") or any(k in q for k in ["장소 변경", "주소 변경", "장소는", "비행구역은"]):
        clean_cand = re.sub(r"(에서|드론을?|날릴래|날릴\s*거야|비행할\s*예정|비행장소|비행구역)", "", q).strip()
        if clean_cand and not any(k in q for k in ["동일", "시계비행", "야간비행", "레저", "카메라", "촬영장비", "반경", "고도"]):
            from backend.services.geocoding_service import resolve_location
            loc_res = resolve_location(clean_cand)
            if loc_res.get("verified"):
                app_info["flight_location"]["name"] = loc_res.get("name") or clean_cand
                app_info["flight_location"]["address"] = loc_res.get("address")
                app_info["flight_location"]["latitude"] = loc_res.get("latitude")
                app_info["flight_location"]["longitude"] = loc_res.get("longitude")
            elif not app_info["flight_location"].get("name") and len(clean_cand) >= 2:
                app_info["flight_location"]["name"] = clean_cand

    # 3. Flight period (한국어 날짜·요일·N주뒤·M월D일 + 시간 범위 완벽 파싱)
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    weekday_map = {"월": 0, "화": 1, "수": 2, "목": 3, "금": 4, "토": 5, "일": 6}
    parsed_date = None

    dm_range = re.search(r"(\d{4}-\d{2}-\d{2})\s*(?:[~-]|부터)\s*(\d{4}-\d{2}-\d{2})", q)
    dm_single = re.search(r"\d{4}-\d{2}-\d{2}", q)
    md_range = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*(?:[~-]|부터)\s*(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일", q)
    md_single = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", q)
    rel_week_day = re.search(r"(이번|다음|다다음|다다다음)\s*주\s*(월|화|수|목|금|토|일)(?:요일)?", q)
    rel_week_weekend = re.search(r"(이번|다음|다다음)\s*주말", q)
    n_weeks_later = re.search(r"(\d+)\s*주\s*(?:뒤|후|있다가)(?:\s*(월|화|수|목|금|토|일)(?:요일)?)?", q)
    n_days_later = re.search(r"(\d+)\s*일\s*(?:뒤|후|있다가)", q)
    standalone_day = re.search(r"(월|화|수|목|금|토|일)요일", q)

    if dm_range:
        parsed_date = f"{dm_range.group(1)} ~ {dm_range.group(2)}"
    elif dm_single:
        parsed_date = dm_single.group(0)
    elif md_range:
        m1, d1, m2, d2 = int(md_range.group(1)), int(md_range.group(2)), int(md_range.group(3) or md_range.group(1)), int(md_range.group(4))
        try:
            y1 = today.year + (1 if (m1, d1) < (today.month, today.day) else 0)
            y2 = y1 + (1 if (m2, d2) < (m1, d1) else 0)
            parsed_date = f"{datetime(y1, m1, d1).date().isoformat()} ~ {datetime(y2, m2, d2).date().isoformat()}"
        except ValueError:
            parsed_date = None
    elif md_single:
        m1, d1 = int(md_single.group(1)), int(md_single.group(2))
        try:
            y1 = today.year + (1 if (m1, d1) < (today.month, today.day) else 0)
            parsed_date = datetime(y1, m1, d1).date().isoformat()
        except ValueError:
            parsed_date = None
    elif rel_week_day:
        wk_word, day_char = rel_week_day.groups()
        week_offsets = {"이번": 0, "다음": 7, "다다음": 14, "다다다음": 21}
        monday = today - timedelta(days=today.weekday())
        target_d = monday + timedelta(days=week_offsets[wk_word] + weekday_map[day_char])
        parsed_date = target_d.isoformat()
    elif rel_week_weekend:
        wk_word = rel_week_weekend.group(1)
        week_offsets = {"이번": 0, "다음": 7, "다다음": 14}
        monday = today - timedelta(days=today.weekday())
        sat = monday + timedelta(days=week_offsets[wk_word] + 5)
        sun = sat + timedelta(days=1)
        parsed_date = f"{sat.isoformat()} ~ {sun.isoformat()}"
    elif n_weeks_later:
        num_w = int(n_weeks_later.group(1))
        day_char = n_weeks_later.group(2)
        if day_char:
            monday = today - timedelta(days=today.weekday())
            target_d = monday + timedelta(days=7 * num_w + weekday_map[day_char])
        else:
            target_d = today + timedelta(days=7 * num_w)
        parsed_date = target_d.isoformat()
    elif n_days_later:
        parsed_date = (today + timedelta(days=int(n_days_later.group(1)))).isoformat()
    elif "글피" in q:
        parsed_date = (today + timedelta(days=3)).isoformat()
    elif "모레" in q:
        parsed_date = (today + timedelta(days=2)).isoformat()
    elif "내일" in q:
        parsed_date = (today + timedelta(days=1)).isoformat()
    elif "오늘" in q:
        parsed_date = today.isoformat()
    elif standalone_day:
        target_wd = weekday_map[standalone_day.group(1)]
        delta = (target_wd - today.weekday()) % 7
        if delta == 0:
            delta = 7
        parsed_date = (today + timedelta(days=delta)).isoformat()

    # 시간 범위 파싱 ('오후 2시부터 3시까지', '오후 2시~4시', '14:00~16:00', '오전 10시 30분')
    parsed_time = None
    tm_colon_range = re.search(r"(\d{1,2}):(\d{2})\s*(?:[~-]|부터)\s*(\d{1,2}):(\d{2})", q)
    tm_kr = re.search(
        r"(오전|오후|새벽|아침|저녁|밤)?\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?(?:\s*(?:[~-]|부터)\s*(오전|오후|새벽|아침|저녁|밤)?\s*(\d{1,2})\s*시(?:\s*(\d{1,2})\s*분)?(?:\s*까지)?)?",
        q
    )
    if tm_colon_range:
        h1, m1, h2, m2 = map(int, tm_colon_range.groups())
        if 0 <= h1 <= 23 and 0 <= h2 <= 23:
            parsed_time = f"{h1:02d}:{m1:02d}~{h2:02d}:{m2:02d}"
    elif tm_kr:
        ap1, h1_s, m1_s, ap2, h2_s, m2_s = tm_kr.groups()
        h1 = int(h1_s)
        m1 = int(m1_s) if m1_s else 0
        if ap1 in ["오후", "저녁", "밤"] and h1 < 12:
            h1 += 12
        elif ap1 in ["오전", "새벽", "아침"] and h1 == 12:
            h1 = 0
        elif ap1 is None and 1 <= h1 <= 6:
            h1 += 12
        if h2_s:
            h2 = int(h2_s)
            m2 = int(m2_s) if m2_s else 0
            eff_ap2 = ap2 or ap1
            if eff_ap2 in ["오후", "저녁", "밤"] and h2 < 12:
                h2 += 12
            elif eff_ap2 is None and h2 <= h1 and h2 < 12:
                h2 += 12
            if 0 <= h1 <= 23 and 0 <= h2 <= 23:
                parsed_time = f"{h1:02d}:{m1:02d}~{h2:02d}:{m2:02d}"
        elif 0 <= h1 <= 23:
            parsed_time = f"{h1:02d}:{m1:02d}"
    else:
        tm_colon_single = re.search(r"(\d{1,2}):(\d{2})", q)
        if tm_colon_single:
            h1, m1 = map(int, tm_colon_single.groups())
            if 0 <= h1 <= 23 and 0 <= m1 <= 59:
                parsed_time = f"{h1:02d}:{m1:02d}"

    if parsed_date:
        if current_expected == "photo_period" or any(k in q for k in ["촬영기간", "촬영 기간", "촬영은"]):
            app_info["photo_period"] = f"{parsed_date} ({parsed_time})" if parsed_time else parsed_date
        elif not app_info["flight_period"] or current_expected == "flight_period" or any(k in q for k in ["변경", "수정", "바꿔"]):
            app_info["flight_period"] = f"{parsed_date} ({parsed_time})" if parsed_time else parsed_date
    elif parsed_time and current_expected == "flight_period":
        app_info["flight_period"] = f"{today.isoformat()} ({parsed_time})"

    # 4. Photo period
    if any(k in q for k in ["비행기간과 동일", "동일", "같아요", "같은 날짜", "비행이랑 같", "똑같"]):
        app_info["photo_period"] = f"비행기간과 동일 ({app_info['flight_period']})" if app_info["flight_period"] else "비행기간과 동일"
    elif any(k in q for k in ["촬영 없음", "촬영 안", "촬영없음", "촬영하지 않", "비행만"]):
        app_info["photo_period"] = "촬영 없음"
        if not app_info["camera_equipment"]:
            app_info["camera_equipment"] = "촬영장비 없음"

    # 5. Purpose
    if any(k in q for k in ["레저", "취미", "연습"]):
        app_info["flight_purpose"] = "레저비행"
    elif any(k in q for k in ["항공촬영", "풍경", "경관", "영상 촬영", "사진 촬영", "홍보", "유튜브", "브이로그"]):
        app_info["flight_purpose"] = "항공촬영 (경관·홍보 영상)"
    elif any(k in q for k in ["교육", "연구", "캡스톤", "학술", "과제", "수업"]):
        app_info["flight_purpose"] = "교육·연구 (학술·프로젝트)"
    elif any(k in q for k in ["점검", "시설물", "안전 점검", "측량"]):
        app_info["flight_purpose"] = "시설물 안전점검"
    elif current_expected == "flight_purpose" and len(q) >= 2:
        app_info["flight_purpose"] = q

    # 6. Flight method
    if any(k in q for k in ["시계비행", "vlos", "주간 육안", "육안"]):
        app_info["flight_method"] = "시계비행 (VLOS)"
    elif any(k in q for k in ["야간비행", "야간 비행", "밤 비행", "야간"]):
        app_info["flight_method"] = "야간비행 (특별비행승인 필요)"
    elif any(k in q for k in ["가시권외", "bvlos", "비가시권"]):
        app_info["flight_method"] = "가시권외 비행 (BVLOS)"

    # 7. Camera equipment
    if any(k in q for k in ["촬영장비 없음", "장비 없음", "카메라 없음", "카메라 없어"]):
        app_info["camera_equipment"] = "촬영장비 없음"
    elif any(k in q for k in ["카메라", "고프로", "gopro", "짐벌", "4k", "6k", "내장", "장착"]) or (current_expected == "camera_equipment" and len(q) >= 2):
        app_info["camera_equipment"] = q

    # 8. Radius & Altitude
    rad_m = re.search(r"반경\s*(\d+)\s*(?:m|미터)?", q, re.I)
    if rad_m:
        app_info["flight_radius"] = int(rad_m.group(1))
    alt_explicit = re.search(r"고도\s*(\d+)\s*(?:m|미터)?", q, re.I)
    alt_m = re.search(r"(\d+)\s*(?:m|미터)", q, re.I)
    if alt_explicit:
        app_info["flight_altitude"] = int(alt_explicit.group(1))
        if app_info["flight_radius"] is None:
            app_info["flight_radius"] = 500
    elif alt_m and not rad_m:
        app_info["flight_altitude"] = int(alt_m.group(1))
        if app_info["flight_radius"] is None:
            app_info["flight_radius"] = 500
    elif current_expected == "flight_altitude":
        nums = re.findall(r"\d+", q)
        if len(nums) >= 2:
            app_info["flight_radius"] = int(nums[0])
            app_info["flight_altitude"] = int(nums[1])
        elif len(nums) == 1:
            app_info["flight_altitude"] = int(nums[0])
            if app_info["flight_radius"] is None:
                app_info["flight_radius"] = 500

    filled_count, missing, comp_rate = _calc_progress()
    changed = (json.dumps(app_info, ensure_ascii=False, sort_keys=True) != before_snapshot)

    if comp_rate == 100:
        msg = (
            f"🎉 드론원스톱 비행계획 7개 항목 수집이 모두 완료되었습니다!\n\n"
            f"• 비행구역: {app_info['flight_location']['name']}\n"
            f"• 비행기간: {app_info['flight_period']}\n"
            f"• 촬영기간: {app_info['photo_period']}\n"
            f"• 비행목적: {app_info['flight_purpose']}\n"
            f"• 비행방식: {app_info['flight_method']}\n"
            f"• 촬영장비: {app_info['camera_equipment']}\n"
            f"• 반경 / 고도: 반경 {app_info['flight_radius'] or 500}m / 고도 {app_info['flight_altitude']}m\n\n"
            f"오른쪽 **[신청서 미리보기 (새 탭)]**을 누르시면 4번 탭 등록 기체 정보와 함께 완성된 드론원스톱 신청서를 한눈에 확인하실 수 있습니다!"
        )
        intent = "complete"
    elif changed:
        label_map = {
            "flight_location": ("비행구역", app_info["flight_location"].get("name")),
            "flight_period": ("비행기간", app_info.get("flight_period")),
            "photo_period": ("촬영기간", app_info.get("photo_period")),
            "flight_purpose": ("비행목적", app_info.get("flight_purpose")),
            "flight_method": ("비행방식", app_info.get("flight_method")),
            "camera_equipment": ("촬영장비", app_info.get("camera_equipment")),
            "flight_altitude": ("반경 / 고도", f"반경 {app_info.get('flight_radius') or 500}m / 고도 {app_info.get('flight_altitude')}m")
        }
        confirmed_tag = ""
        if current_expected and current_expected not in missing and current_expected in label_map:
            lbl, val = label_map[current_expected]
            confirmed_tag = f"**{lbl}: {val}**로 "
        msg = f"{confirmed_tag}비행계획에 반영했어요! ✅\n\n{_next_question_prompt(missing)}"
        intent = "collect_information"
    else:
        msg = f"말씀하신 내용에서 해당 항목을 정확히 파악하지 못했어요 😅\n\n{_next_question_prompt(missing)}"
        intent = "collect_information"

    return {
        "intent": intent,
        "assistant_message": msg,
        "application_info": app_info,
        "missing_fields": missing,
        "completion_rate": comp_rate,
        "needs_location_confirmation": False,
        "needs_date_confirmation": False
    }

