import base64
import io
import json
import logging
import math
import re
from datetime import datetime, timezone
from typing import Dict, Any, Optional, Tuple, List, Union
from PIL import Image
import numpy as np
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

from backend.config import settings
from backend.models.models import User, ShootingAnalysis, ShootingProject, LocationAsset, UserPreferenceScore
from backend.schemas.schemas import (
    AIChatbotGroundTruthRequest,
    AIChatbotGroundTruthResponse,
    SceneImageAnalysisRequest,
    CompositionRecommendation,
    MobilePostProcessedUIResponse,
    AnalyzeResponse
)
from backend.external import external_manager
from backend.external.gemini_client import gemini_client

class AIService:
    """
    AI 서비스 연동 핵심 엔진 (5단계)
    - Part A: PC 웹 AI 챗봇 (결정론적 비행 안전 판단 Ground Truth 주입)
    - Part B: 모바일 촬영 장면 분석 (프레임 전처리 및 피사체/장면 특징 추출)
    - Part C: AI 촬영 구도 추천 (삼분할/대각선/패럴랙스 구도 및 검증된 신뢰도)
    - Part D: AI 결과 후처리 (JSON 검증, 조종 방향 필터링, DB 저장, 모바일 UI 변환)
    """

    # 조종 방향 안전 화이트리스트 (위험/급발진 조작 방지)
    ALLOWED_DIRECTIONS = [
        "오른쪽으로 이동",
        "왼쪽으로 이동",
        "고도 상승 (위쪽 ↑)",
        "카메라 하향 틸트 (아래쪽 ↓)",
        "카메라 상향 틸트 (위쪽 ↑)",
        "전진 슬로우 이동",
        "후진 리빌 이동",
        "시계방향 오빗 회전",
        "호버링 고정 (구도 일치 촬영)"
    ]

    @staticmethod
    def _safe_float(val: Any, default: Optional[float] = None) -> Optional[float]:
        """
        안전한 실수(float) 변환 유틸리티:
        - None, NaN, Infinity, TypeError, ValueError 발생 시 default 반환
        - default가 제공되지 않은 경우 None 반환
        """
        if val is None:
            return default
        try:
            f = float(val)
            if math.isnan(f) or math.isinf(f):
                return default
            return f
        except (ValueError, TypeError):
            return default

    # =========================================================================
    # Part A: PC 웹 AI 챗봇 (결정론적 안전 판단 기반)
    # =========================================================================
    @classmethod
    def extract_place_from_natural_language(cls, text: str) -> Optional[str]:
        """
        [요구사항 3] 자연어 입력 속에서 비행 희망 장소/시설명 엔티티를 정밀 추출.
        하드코딩된 지역 목록에 의존하지 않고 자연어 지명 수식어를 동적으로 분리합니다.
        예: '오창 호수공원에서 드론 날리고 싶어' -> '오창 호수공원'
            '강원도 춘천시 의암호 비행 가능해?' -> '강원도 춘천시 의암호'
            '제주도 서귀포시 천지연폭포' -> '제주도 서귀포시 천지연폭포'
        """
        if not text:
            return None
        import re
        clean = text.strip()
        # 1. '...에서', '...로', '...부근', '...근처' 패턴
        m = re.search(r'([가-힣0-9\s]+?)(?:에서|로|부근|근처|인근|앞에서|앞)(?:\s*(?:비행|드론|날리|촬영|가능|신청|가서|띄우))?', clean)
        if m:
            cand = m.group(1).strip()
            if cand and len(cand) >= 2 and not any(cand == sw for sw in ["여기", "거기", "어디", "지금", "오늘", "내일", "어제"]):
                return cand
        # 2. 질문형 어미 제거 후 남은 핵심 어절
        cleaned = re.sub(r'(드론\s*|비행\s*|날리\s*|촬영\s*)*(가능해\??|돼\??|되나\??|어때\??|할래|할게|하고\s*싶어|신청해줘|신청\s*어떻게).*$', '', clean).strip()
        if cleaned and len(cleaned) >= 2 and not any(cleaned == sw for sw in ["어디", "지금", "풍속", "바람", "날씨", "법률", "과태료"]):
            return cleaned
        return None

    @classmethod
    def chat_with_ground_truth(
        cls,
        req: AIChatbotGroundTruthRequest,
        db: Optional[Session] = None
    ) -> AIChatbotGroundTruthResponse:
        """
        1. 사용자 질문 수신 및 자연어 장소 엔티티 동적 해석
        2. VWorld/Nominatim/로컬백업DB를 통한 실제 좌표 및 공역·기상 데이터 조회
        3. [핵심] 실제 비행 가능 여부는 Gemini의 추론에 맡기지 않고 백엔드 안전 판단 로직에서 확정
        4. Gemini API에 질문과 확정된 Ground Truth 참고 데이터 전달
        5. AI 답변 생성 및 반환
        """
        user_query = req.prompt.strip()
        location = (req.location or "").strip()

        # 1. 자연어 질문 속에서 새로운 비행 장소를 언급했는지 동적 분석
        extracted_place = cls.extract_place_from_natural_language(user_query)
        if extracted_place:
            location = extracted_place
        elif not location:
            location = user_query

        # 2. 결정론적 비행 안전 종합 판정 로직 실행 (Ground Truth 확정)
        # LLM 추론에 맡기지 않고 국토부 공역 규제 + 기상청 풍속/강수 + 천문 일몰 데이터를 엄격히 평가
        safety_report = external_manager.get_one_stop_flight_safety_report(
            location=location,
            target_date=req.target_date,
            target_time=req.target_time
        )

        is_verified = safety_report["location_summary"].get("verified", False)
        gt_score = safety_report.get("overall_safety_score")
        is_safe = bool(gt_score is not None and gt_score >= 60)
        safety_status = safety_report["integrated_status"]
        violations = safety_report.get("risk_violations", [])
        recommendations = safety_report.get("action_recommendations", [])

        # 3. Gemini API 프롬프트 구성 (Ground Truth 주입)
        if not is_verified:
            ground_truth_context = (
                f"[시스템 비행 안전 판정 (Ground Truth - 절대 변경 불가)]\n"
                f"- 대상 장소: '{location}' (지도 검색 결과 없음, 좌표 미확인)\n"
                f"- 종합 판정: {safety_status}\n"
                f"- 안전 점수: 산정 불가 (null)\n"
                f"- 핵심 원칙: 좌표가 없는 미확인 장소는 임의로 공역이나 기상을 추론하여 안전하다고 답변해서는 절대 안 됨.\n"
                f"- 필수 안내: 사용자에게 정확한 도로명 주소나 주변 주요 랜드마크·공공시설 명칭을 다시 입력해 달라고 정중히 요청할 것."
            )
            llm_prompt = (
                f"사용자 질문: \"{user_query}\"\n\n"
                f"참고 데이터:\n{ground_truth_context}\n\n"
                f"[답변 지침]\n"
                f"1. 해당 장소('{location}')의 실제 좌표를 지도에서 확인하지 못했으므로 비행 안전을 판정할 수 없음을 명확히 안내하십시오.\n"
                f"2. 안전한 비행을 위해 구체적인 도로명 주소나 인근 랜드마크를 다시 알려달라고 친절하게 요청하십시오."
            )
        else:
            ground_truth_context = (
                f"[시스템 확정 비행 안전 판정 (Ground Truth - 절대 변경 불가)]\n"
                f"- 대상 장소: {safety_report['location_summary']['resolved_address']}\n"
                f"- 종합 판정: {safety_status} (안전 점수: {gt_score}점/100점)\n"
                f"- 공역 상태: {safety_report['airspace_summary']['zone_name']} "
                f"(승인 필수 여부: {'필수' if safety_report['airspace_summary']['approval_required'] else '면제'})\n"
                f"- 관할 기관: {safety_report['airspace_summary']['contact_agency']} ({safety_report['airspace_summary']['contact_phone']})\n"
                f"- 기상 상태: {safety_report['weather_summary']['condition']}, 기온 {safety_report['weather_summary']['temperature']}, "
                f"풍속 {safety_report['weather_summary']['wind']}, 강수 {safety_report['weather_summary']['rain']}\n"
                f"- 태양 천문: 일몰 {safety_report['astronomy_summary']['sunset']}, 이브닝 골든타임 {safety_report['astronomy_summary']['golden_hour_evening']}\n"
                f"- 주요 준수/위반 사항: {'; '.join(violations) if violations else '특이 위험 사항 없음'}\n"
                f"- 권고 조치: {'; '.join(recommendations)}"
            )

            llm_prompt = (
                f"사용자 질문: \"{user_query}\"\n\n"
                f"참고 데이터:\n{ground_truth_context}\n\n"
                f"[답변 지침]\n"
                f"1. 실제 비행 가능 여부는 반드시 위의 [시스템 확정 비행 안전 판정] 내용에 100% 근거하여 직답하십시오.\n"
                f"2. 승인 필요 여부, 관할 기관 연락처, 풍속/기상 조건, 일몰 후 야간비행 금지 사항을 명확하고 친절하게 설명하십시오.\n"
                f"3. 전문적이고 직관적인 드론 전문가 어조로 3~5문장으로 요약하여 답변하십시오."
            )

        # 4. Gemini API 호출 (외부 매니저 연동)
        ai_res = external_manager.ask_ai_assistant(
            user_prompt=llm_prompt,
            location_context=location
        )
        reply_text = ai_res.get("reply", "비행 안전 규정에 따라 사전 승인 절차를 확인하십시오.")

        return AIChatbotGroundTruthResponse(
            reply=reply_text,
            is_safe_to_fly=is_safe,
            safety_status=safety_status,
            ground_truth_score=gt_score,
            reasons=violations if violations else ["기상 및 공역 상태가 양호합니다."],
            ground_truth_context={
                "location": safety_report["location_summary"].get("resolved_address", location),
                "zone_name": safety_report["airspace_summary"]["zone_name"],
                "wind": safety_report["weather_summary"]["wind"],
                "sunset": safety_report["astronomy_summary"]["sunset"],
                "contact": safety_report["airspace_summary"]["contact_phone"]
            }
        )

    # =========================================================================
    # Part B: 모바일 촬영 장면 분석 (이미지 전처리 및 특징 추출)
    # =========================================================================
    @classmethod
    def preprocess_image(cls, image_base64: Optional[str]) -> Tuple[Optional[Image.Image], Dict[str, Any]]:
        """
        영상 프레임 추출 및 이미지 전처리:
        - Base64 디코딩
        - 크기 및 형식 표준화 (최대 720px 정규화)
        - 밝기(Luminance), 수평선 위치(Horizon Y), 중심 피사체 무게중심(Center of mass) 추출
        """
        if not image_base64:
            # 기본 프레임 물리 특성 생성 (테스트 및 모의 카메라용)
            return None, {
                "width": 720,
                "height": 720,
                "avg_brightness": 142.0,
                "horizon_y": 0.42,  # 상단에 약간 치우침
                "subject_x": 0.65,  # 우측에 약간 치우침
                "lighting_type": "골든아워 따뜻한 순광 (Golden Hour Daylight)"
            }

        try:
            # Remove data URI header if present
            if "," in image_base64:
                image_base64 = image_base64.split(",", 1)[1]

            image_data = base64.b64decode(image_base64)
            img = Image.open(io.BytesIO(image_data)).convert("RGB")

            # Max dimension 720px for high performance
            max_size = 720
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
            w, h = img.size

            # Numpy array feature analysis
            arr = np.array(img, dtype=np.float32)
            # Luminance: 0.299R + 0.587G + 0.114B
            gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
            avg_brightness = float(np.mean(gray))

            # Horizontal edge detection to estimate horizon
            row_grads = np.mean(np.abs(np.diff(gray, axis=0)), axis=1)
            horizon_idx = int(np.argmax(row_grads))
            horizon_y = round(horizon_idx / max(1, h), 2)

            # Center of mass of edges (subject center)
            col_grads = np.mean(np.abs(np.diff(gray, axis=1)), axis=0)
            subject_idx = int(np.argmax(col_grads))
            subject_x = round(subject_idx / max(1, w), 2)

            lighting = "주간 맑은 조도"
            if avg_brightness < 80:
                lighting = "일몰 후 저조도/야경"
            elif avg_brightness > 180:
                lighting = "고조도 직사광선/역광"
            elif 110 <= avg_brightness <= 160:
                lighting = "골든아워 온화한 색감"

            return img, {
                "width": w,
                "height": h,
                "avg_brightness": round(avg_brightness, 1),
                "horizon_y": horizon_y,
                "subject_x": subject_x,
                "lighting_type": lighting
            }
        except Exception:
            return None, {
                "width": 720,
                "height": 720,
                "avg_brightness": 135.0,
                "horizon_y": 0.45,
                "subject_x": 0.60,
                "lighting_type": "일반 주광 조도"
            }

    # =========================================================================
    # Part C: AI 촬영 구도 추천 (차별화 기능)
    # =========================================================================
    @classmethod
    def recommend_composition(
        cls,
        image_features: Dict[str, Any],
        scene_intent: str = "일몰 도시 풍경 시네마틱 촬영",
        current_pitch: float = -15.0
    ) -> CompositionRecommendation:
        """
        촬영 목적 및 피사체 위치에 따른 최적 구도와 조종 방향 추천:
        - 촬영 대상 식별 (건물, 수면/강변, 자연 풍경, 인물)
        - 수평·수직 및 대각선/삼분할 구도 추천
        - 추천 이유 생성
        - [엄격 준수] 임의 난수 배제, 기하학적 정렬 오차 기반 검증된 신뢰도 산출
        """
        horizon_y = image_features.get("horizon_y", 0.5)
        subject_x = image_features.get("subject_x", 0.5)
        lighting = image_features.get("lighting_type", "골든아워")

        # 1. 촬영 대상 분류 (Scene Intent 및 시각 특성 기반)
        if any(k in scene_intent for k in ["건물", "도시", "빌딩", "스카이라인", "아파트"]):
            subject = "건물"
            composition = "대각선 구도"
            direction = "오른쪽으로 이동"
            reason = "건물의 전면과 측면 입체감을 동시에 보여주며 원근감을 극대화하기 적합합니다."
        elif any(k in scene_intent for k in ["한강", "강변", "바다", "해변", "일몰", "노을", "수면"]):
            subject = "강변 및 일몰 수평선"
            composition = "삼분할 수평선 구도 (Rule of Thirds)"
            if horizon_y < 0.4:
                direction = "카메라 하향 틸트 (아래쪽 ↓)"
                reason = "수평선을 화면 하단 1/3 지점에 안정적으로 배치하여 붉은 노을 하늘을 넓게 담기 적합합니다."
            else:
                direction = "고도 상승 (위쪽 ↑)"
                reason = "고도를 높여 잔잔한 수면의 반사광과 도시 실루엣을 시원하게 조망하기 적합합니다."
        else:
            subject = "도심 자연 풍경"
            composition = "중앙 대칭 및 삼분할 밸런스 구도"
            direction = "오른쪽으로 이동"
            reason = "피사체의 좌우 여백 균형을 맞추고 시선이 자연스럽게 중앙으로 집중되도록 유도합니다."

        # 피사체 위치에 따른 미세 방향 보정
        if subject_x > 0.65:
            direction = "오른쪽으로 이동"
        elif subject_x < 0.35:
            direction = "왼쪽으로 이동"

        # 2. 검증된 신뢰도 점수 (Confidence) 계산
        # [원칙 준수]: 모델이 임의로 생성한 숫자가 아니라 삼분할 황금비(0.33, 0.66) 및
        # 중심 수평선(0.50)과의 기하학적 오차를 정량화한 검증 가능한 신뢰도
        golden_target_x = 0.33 if subject_x < 0.5 else 0.66
        error_x = abs(subject_x - golden_target_x)
        error_y = abs(horizon_y - 0.33)
        total_error = (error_x * 0.6) + (error_y * 0.4)
        
        # 0.70 ~ 0.96 사이의 검증된 정렬 일치도 산출
        verified_confidence = round(max(0.70, min(0.96, 1.0 - total_error)), 2)

        return CompositionRecommendation(
            subject=subject,
            composition=composition,
            direction=direction,
            reason=reason,
            confidence=verified_confidence,
            confidence_basis="geometric_rule_of_thirds_alignment"
        )

    # =========================================================================
    # Part D: AI 결과 후처리 및 모바일 UI 데이터 변환
    # =========================================================================
    @classmethod
    def post_process_ai_result(
        cls,
        rec: CompositionRecommendation,
        image_features: Dict[str, Any],
        project_id: int = 1,
        db: Optional[Session] = None
    ) -> MobilePostProcessedUIResponse:
        """
        AI 결과 후처리:
        1. JSON 형식 검증 및 누락 항목 확인
        2. 잘못된 조종 방향 필터링 (화이트리스트 대조)
        3. 결과 DB 저장 (shooting_analyses 테이블)
        4. 모바일 화면에서 사용 가능한 데이터 형식으로 변환 (camera.html 연동)
        """
        # 1. 조종 방향 필터링
        filtered_direction = rec.direction
        if not any(d in rec.direction for d in cls.ALLOWED_DIRECTIONS):
            filtered_direction = "호버링 고정 (구도 일치 촬영)"

        # 2. 모바일 UI 컨트롤 신호 매핑 (camera.html: 'up', 'down', 'left', 'right', 'none')
        mobile_dir = "none"
        offset_x = 0.0
        offset_y = 0.0
        frame_score = 90
        is_ready = True
        badge_color = "#059669" # 초록색
        ui_msg = f"구도 일치 완료! AI가 '{rec.composition}'에 맞춰 안정적으로 피사체를 추적 중입니다."

        if "오른쪽" in filtered_direction:
            mobile_dir = "right"
            offset_x = -0.6
            frame_score = 72
            is_ready = False
            badge_color = "#e9a34b"
            ui_msg = "피사체가 우측에 치우쳐 있습니다. 카메라를 오른쪽(→)으로 살짝 이동하세요."
        elif "왼쪽" in filtered_direction:
            mobile_dir = "left"
            offset_x = 0.6
            frame_score = 72
            is_ready = False
            badge_color = "#e9a34b"
            ui_msg = "피사체가 좌측에 치우쳐 있습니다. 카메라를 왼쪽(←)으로 이동하세요."
        elif "위쪽" in filtered_direction or "상승" in filtered_direction:
            mobile_dir = "up"
            offset_y = 0.5
            frame_score = 68
            is_ready = False
            badge_color = "#e9a34b"
            ui_msg = "고도를 살짝 높이거나 카메라를 위쪽(↑)으로 조정하세요."
        elif "아래쪽" in filtered_direction or "하향" in filtered_direction:
            mobile_dir = "down"
            offset_y = -0.4
            frame_score = 65
            is_ready = False
            badge_color = "#e9a34b"
            ui_msg = "카메라를 아래쪽(↓)으로 틸트하세요. 수평선 피사체가 상단에 치우쳐 있습니다."

        # 3. 데이터베이스 저장 (shooting_analyses - AI 최종 분석 결과 저장)
        saved_id = None
        if db:
            try:
                analysis_record = ShootingAnalysis(
                    project_id=project_id,
                    analysis_status="completed",
                    target_summary=rec.subject,
                    environment_summary=rec.reason,
                    recommended_composition=rec.composition,
                    target_coordinates={"offset_x": offset_x, "offset_y": offset_y, "guide_direction": mobile_dir},
                    composition_score=float(frame_score),
                    guide_message=f"[{rec.subject}] {rec.reason}",
                    representative_image_path=None
                )
                db.add(analysis_record)
                db.commit()
                db.refresh(analysis_record)
                saved_id = analysis_record.analysis_id
            except Exception:
                db.rollback()

        return MobilePostProcessedUIResponse(
            project_id=project_id,
            subject=rec.subject,
            composition=rec.composition,
            direction=filtered_direction,
            reason=rec.reason,
            confidence=rec.confidence,
            confidence_basis=rec.confidence_basis,
            mobile_guide_dir=mobile_dir,
            offset_x=offset_x,
            offset_y=offset_y,
            frame_score=frame_score,
            is_ready_to_record=is_ready,
            ui_message=ui_msg,
            badge_color=badge_color,
            saved_analysis_id=saved_id
        )

    # =========================================================================
    # Full Mobile Pipeline (B ➔ C ➔ D One-stop)
    # =========================================================================
    @classmethod
    def process_mobile_scene(
        cls,
        req: SceneImageAnalysisRequest,
        db: Optional[Session] = None
    ) -> MobilePostProcessedUIResponse:
        """
        모바일 촬영 종합 파이프라인 (B. 분석 ➔ C. 구도 추천 ➔ D. 후처리 & DB 저장)
        """
        # B. 영상 프레임 전처리 및 특징 추출
        _, features = cls.preprocess_image(req.image_base64)

        # C. AI 촬영 구도 추천
        rec = cls.recommend_composition(
            image_features=features,
            scene_intent=req.scene_intent or "일몰 도시 풍경 시네마틱 촬영",
            current_pitch=req.current_pitch or -15.0
        )

        # D. 결과 후처리, 필터링 및 모바일 UI 데이터 변환, DB 저장
        proj_id = req.project_id if req.project_id else 1
        ui_res = cls.post_process_ai_result(
            rec=rec,
            image_features=features,
            project_id=proj_id,
            db=db
        )
        return ui_res

    # =========================================================================
    # Part E: [Phase 4] 실시간 AI 촬영 장면 분석 및 구도 추천 종합 엔진
    # =========================================================================
    @classmethod
    def _extract_cv_scene_features(
        cls,
        image_base64: Optional[str]
    ) -> Tuple[Optional[Image.Image], Dict[str, Any]]:
        """
        컴퓨터 비전(PIL + NumPy) 기반 스마트폰 촬영 장면 특징 추출:
        - 밝기 및 조도 분류
        - 수평선 위치 및 기울기
        - 피사체 윤곽선 에너지 분석 및 바운딩 박스
        - 중심 위치 (cx, cy) 및 점유율(occupancy_ratio), 크기 판정(size_status)
        """
        if not image_base64:
            return None, {
                "width": 720,
                "height": 720,
                "avg_brightness": 138.0,
                "lighting_type": "골든아워 온화한 순광",
                "horizon_y": 0.45,
                "horizon_tilt": 0.0,
                "subject_center_x": 0.58,
                "subject_center_y": 0.48,
                "occupancy_ratio": 0.18,
                "size_status": "APPROPRIATE",
                "bounding_box": {"x_min": 0.42, "y_min": 0.32, "x_max": 0.74, "y_max": 0.64},
                "sky_ratio": 0.40
            }

        try:
            clean_b64 = image_base64
            if "," in clean_b64:
                clean_b64 = clean_b64.split(",", 1)[1]
            raw_bytes = base64.b64decode(clean_b64)
            img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
            img.thumbnail((720, 720), Image.Resampling.LANCZOS)
            w, h = img.size

            arr = np.array(img, dtype=np.float32)
            gray = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]

            avg_brightness = float(np.mean(gray))
            if avg_brightness < 80:
                lighting = "일몰 후 저조도"
            elif avg_brightness > 175:
                lighting = "고조도 직사광선/역광"
            elif 110 <= avg_brightness <= 165:
                lighting = "골든아워 온화한 순광"
            else:
                lighting = "주간 맑은 조도"

            # 수평 에지 그래디언트 분석 -> 수평선 위치
            row_diff = np.abs(np.diff(gray, axis=0))
            row_grads = np.mean(row_diff, axis=1)
            horizon_idx = int(np.argmax(row_grads))
            horizon_y = round(float(horizon_idx / max(1, h)), 2)

            # 수평선 좌우 기울기 추정
            mid_w = w // 2
            left_grads = np.mean(row_diff[:, :mid_w], axis=1)
            right_grads = np.mean(row_diff[:, mid_w:], axis=1)
            left_peak = int(np.argmax(left_grads))
            right_peak = int(np.argmax(right_grads))
            raw_tilt = math.degrees(math.atan2(right_peak - left_peak, max(1, mid_w)))
            horizon_tilt = round(float(np.clip(raw_tilt, -20.0, 20.0)), 1)

            # 세로/가로 에지 합산 -> 피사체 에너지 분포
            col_diff = np.abs(np.diff(gray, axis=1))
            energy = row_diff[:, :-1] + col_diff[:-1, :]

            # 주 피사체 중심 (에지 에너지 무게중심 기반)
            total_energy = float(np.sum(energy))
            if total_energy > 1e-4:
                eh, ew = energy.shape
                ys, xs = np.indices((eh, ew))
                mean_x = float(np.sum(xs * energy) / total_energy)
                mean_y = float(np.sum(ys * energy) / total_energy)
                subject_center_x = round(mean_x / max(1, ew - 1), 2)
                subject_center_y = round(mean_y / max(1, eh - 1), 2)
                var_x = float(np.sum(((xs - mean_x) ** 2) * energy) / total_energy)
                var_y = float(np.sum(((ys - mean_y) ** 2) * energy) / total_energy)
                std_x_norm = math.sqrt(max(0.0, var_x)) / max(1, ew)
                std_y_norm = math.sqrt(max(0.0, var_y)) / max(1, eh)
            else:
                subject_center_x = 0.50
                subject_center_y = 0.50
                std_x_norm = 0.28
                std_y_norm = 0.28

            # 에지가 화면 전체에 고르게 퍼진 경우(배경 질감, 노이즈 등) vs 국소 집중 영역 구분
            is_diffuse = (std_x_norm > 0.22 and std_y_norm > 0.22)

            if is_diffuse:
                # 에지가 산발적으로 분산되어 특정 피사체 경계를 단정할 수 없음 -> UNKNOWN 처리
                x_min = max(0.0, round(subject_center_x - 0.20, 2))
                x_max = min(1.0, round(subject_center_x + 0.20, 2))
                y_min = max(0.0, round(subject_center_y - 0.20, 2))
                y_max = min(1.0, round(subject_center_y + 0.20, 2))
                occupancy_ratio = 0.16
                size_status = "UNKNOWN"
            else:
                # 중심 집중 에지 클러스터 추정
                half_w = min(0.35, max(0.08, std_x_norm * 1.5))
                half_h = min(0.35, max(0.08, std_y_norm * 1.5))
                x_min = max(0.0, round(subject_center_x - half_w, 2))
                x_max = min(1.0, round(subject_center_x + half_w, 2))
                y_min = max(0.0, round(subject_center_y - half_h, 2))
                y_max = min(1.0, round(subject_center_y + half_h, 2))
                box_w = max(0.05, x_max - x_min)
                box_h = max(0.05, y_max - y_min)
                occupancy_ratio = round(float(box_w * box_h), 2)
                # CV 규칙 엔진은 의미 인식이 제한되므로 신뢰성 없는 TOO_LARGE 강제를 배제하고 UNKNOWN 또는 APPROPRIATE 처리
                size_status = "UNKNOWN" if occupancy_ratio > 0.35 else "APPROPRIATE"

            sky_ratio = round(float(horizon_y), 2)

            return img, {
                "width": w,
                "height": h,
                "avg_brightness": round(avg_brightness, 1),
                "lighting_type": lighting,
                "horizon_y": horizon_y,
                "horizon_tilt": horizon_tilt,
                "subject_center_x": subject_center_x,
                "subject_center_y": subject_center_y,
                "occupancy_ratio": occupancy_ratio,
                "size_status": size_status,
                "bounding_box": {"x_min": x_min, "y_min": y_min, "x_max": x_max, "y_max": y_max},
                "sky_ratio": sky_ratio
            }
        except Exception:
            return None, {
                "width": 720,
                "height": 720,
                "avg_brightness": 135.0,
                "lighting_type": "주간 맑은 조도",
                "horizon_y": 0.45,
                "horizon_tilt": 0.0,
                "subject_center_x": 0.55,
                "subject_center_y": 0.50,
                "occupancy_ratio": 0.16,
                "size_status": "UNKNOWN",
                "bounding_box": {"x_min": 0.40, "y_min": 0.35, "x_max": 0.70, "y_max": 0.65},
                "sky_ratio": 0.42
            }

    @staticmethod
    def calculate_gps_distance_and_bearing(
        lat1: float, lon1: float, lat2: float, lon2: float
    ) -> Tuple[float, float, str]:
        """
        [Phase 10] 두 GPS 좌표 간의 정밀 구면 Haversine 거리(m) 및 전방 방위각(Bearing, 0~360°), 8방위명 산출
        (순수 구면 삼각법 기하 수식 기반 계산, AI 환각 및 추측 원천 배제)
        """
        R = 6371000.0  # 지구 반지름 (미터)
        phi1 = math.radians(lat1)
        phi2 = math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)

        # Haversine 거리
        a = math.sin(delta_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
        c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
        distance = round(R * c, 2)

        # 전방 방위각 (Forward Azimuth / Bearing)
        y = math.sin(delta_lambda) * math.cos(phi2)
        x = math.cos(phi1) * math.sin(phi2) - (math.sin(phi1) * math.cos(phi2) * math.cos(delta_lambda))
        raw_bearing = math.degrees(math.atan2(y, x))
        bearing = round((raw_bearing + 360.0) % 360.0, 1)

        # 8방위 문자열
        cardinals = ["북", "북동", "동", "남동", "남", "남서", "서", "북서"]
        idx = int((bearing + 22.5) / 45.0) % 8
        cardinal = cardinals[idx]

        return distance, bearing, cardinal

    @classmethod
    def calculate_along_and_cross_track(
        cls,
        curr_lat: float,
        curr_lon: float,
        target_lat: float,
        target_lon: float,
        prev_lat: Optional[float] = None,
        prev_lon: Optional[float] = None
    ) -> Tuple[float, float, float]:
        """
        [Phase 10 & Phase 12 Step 3] 추천 경로 세그먼트 기준 정밀 거리/편차 산출:
        1) Haversine 직접 거리 (m): 현재 위치에서 목표 지점까지의 직선 구면 거리
        2) Along-track 잔여 거리 (m): 경로 진행축 상에서 목표 지점까지 남은 거리 (>0: 목표점 이전 정상 전진 중, <=0: 목표점 통과)
        3) Cross-track 횡편차 (m): 경로 세그먼트 선형 기준 좌우 직교 편차 (+: 경로 우측 편차, -: 경로 좌측 편차)
        """
        d_m, b_deg, _ = cls.calculate_gps_distance_and_bearing(curr_lat, curr_lon, target_lat, target_lon)

        # 기준 시작점이 없거나 시작점과 목표점이 동일한 경우 직선 거리 및 직진 상태 반환
        if prev_lat is None or prev_lon is None or (abs(prev_lat - target_lat) < 1e-7 and abs(prev_lon - target_lon) < 1e-7):
            return round(d_m, 2), round(d_m, 2), 0.0

        R = 6371000.0
        mid_lat = math.radians((prev_lat + target_lat) / 2.0)

        # 세그먼트 벡터 S (시작점 -> 목표점)
        s_x = math.radians(target_lon - prev_lon) * R * math.cos(mid_lat)
        s_y = math.radians(target_lat - prev_lat) * R
        seg_len = math.hypot(s_x, s_y)

        if seg_len < 0.1:
            return round(d_m, 2), round(d_m, 2), 0.0

        # 단위 진행축 벡터 u 및 단위 횡축 벡터 n (우측 90도 직교)
        u_x = s_x / seg_len
        u_y = s_y / seg_len
        n_x = u_y
        n_y = -u_x

        # 시작점 기준 현재 위치 벡터 P
        p_x = math.radians(curr_lon - prev_lon) * R * math.cos(mid_lat)
        p_y = math.radians(curr_lat - prev_lat) * R

        # 진행축 투영 거리 및 잔여 거리
        along_dist = p_x * u_x + p_y * u_y
        remaining_along = seg_len - along_dist

        # 횡편차 (우측: 양수, 좌측: 음수)
        cross_dist = p_x * n_x + p_y * n_y

        return round(d_m, 2), round(remaining_along, 2), round(cross_dist, 2)

    @classmethod
    def _check_gps_freshness(cls, current_timestamp: Any, max_age_seconds: float = 15.0) -> Tuple[bool, float]:
        """
        [Phase 10] 스마트폰 GPS 수신 시각의 유효성 및 경과 시간(초) 확인:
        - ISO 8601 문자열 및 Epoch 초/밀리초 완벽 지원
        - 15초 초과 노후 데이터 감지 시 이동 안내 안전 차단 (거리/방위각 Null 처리)
        - 반환: (is_fresh, age_seconds)
        """
        if not current_timestamp:
            return True, 0.0  # 타임스탬프 미제공 시 최신성 검사는 통과 (호환성 유지)
        now_utc = datetime.now(timezone.utc)
        ts_dt = None
        try:
            if isinstance(current_timestamp, (int, float)):
                val = float(current_timestamp)
                if val > 1e11:  # epoch ms
                    val /= 1000.0
                ts_dt = datetime.fromtimestamp(val, tz=timezone.utc)
            elif isinstance(current_timestamp, str):
                s = current_timestamp.strip()
                if s.replace(".", "", 1).isdigit():
                    val = float(s)
                    if val > 1e11:
                        val /= 1000.0
                    ts_dt = datetime.fromtimestamp(val, tz=timezone.utc)
                else:
                    if s.endswith("Z"):
                        s = s[:-1] + "+00:00"
                    parsed = datetime.fromisoformat(s)
                    if parsed.tzinfo is None:
                        ts_dt = parsed.replace(tzinfo=timezone.utc)
                    else:
                        ts_dt = parsed.astimezone(timezone.utc)
        except Exception:
            return False, 999.0

        if ts_dt is None:
            return True, 0.0

        age_sec = (now_utc - ts_dt).total_seconds()
        # 미래 시간 오차 허용 (최대 60초 앞서는 것은 단말 시계 오차 허용)
        if age_sec < -60.0:
            return False, abs(age_sec)
        is_fresh = (age_sec <= max_age_seconds)
        return is_fresh, max(0.0, age_sec)

    @classmethod
    def analyze_scene_and_recommend(
        cls,
        image_base64: Optional[str] = None,
        scene_intent: Optional[str] = None,
        purpose: str = "orbit",
        current_pitch: float = -15.0,
        current_roll: Optional[float] = None,
        current_heading: Optional[float] = None,
        current_lat: Optional[float] = None,
        current_lng: Optional[float] = None,
        current_accuracy: Optional[float] = None,
        current_timestamp: Optional[Union[str, float, int]] = None,
        consecutive_arrival_count: Optional[int] = 0,
        current_waypoint_seq: Optional[int] = None,
        project_id: int = 1,
        shooting_number: Optional[int] = 1,
        current_user: Optional[User] = None,
        user_id: Optional[int] = None,
        save_to_db: bool = True,
        fast_mode: bool = False,
        db: Optional[Session] = None,
        rec_waypoints: Optional[List[Dict[str, Any]]] = None
    ) -> AnalyzeResponse:
        """
        [Phase 10 & Phase A-6] AI 기반 실시간 촬영 방향 및 구도 추천 통합 엔진:
        1. 4가지 핵심 데이터 통합 (프로젝트 정보, 장소 자료, 경로 동선, 사용자 선호도)
        2. 사용자별 선호도(기법 및 구도) 조회 및 장면 적합성(Feasibility) 종합 평가
        3. 실시간 스마트폰 카메라 프레임 분석 (Gemini Vision 시도 -> 실패/부재 시 PIL/NumPy Fallback)
        4. 촬영 방향 안내(Shooting Guide) vs 보행 이동 안내(Walking Guide) 엄격 분리
        5. 분석 결과 DB 저장 및 개인화 추천 여부(is_personalized) 제공
        """
        # =====================================================================
        # Step 1. 4가지 핵심 데이터 결합 조회 (DB 연동)
        # =====================================================================
        # Phase A-6: 사용자 고유 식별 (User ID Isolation: current_user.id -> user_id -> project.user_id)
        effective_user_id = None
        if current_user and getattr(current_user, "id", None):
            effective_user_id = current_user.id
        elif user_id:
            effective_user_id = user_id

        project_data: Dict[str, Any] = {}
        location_asset_data: Dict[str, Any] = {"asset_count": 0, "summary": "사전 등록 자료 없음", "matched_poi_name": None}
        path_data: Dict[str, Any] = {"is_personalized": False, "variation_type": None, "common_version": None, "total_waypoints": 0}
        user_pref_data: Dict[str, Any] = {
            "user_id": effective_user_id,
            "top_technique": None,
            "top_score": 0.0,
            "top_composition": None,
            "top_composition_score": 0.0,
            "has_preference": False
        }
        rec_waypoints = list(rec_waypoints) if rec_waypoints else []

        if db and project_id:
            # ① 촬영 프로젝트 정보 (ShootingProject)
            proj = db.query(ShootingProject).filter(ShootingProject.id == project_id).first()
            if proj:
                if effective_user_id is None and proj.user_id:
                    effective_user_id = proj.user_id
                    user_pref_data["user_id"] = effective_user_id
                project_data = {
                    "id": proj.id,
                    "title": proj.title or proj.project_name or "촬영 프로젝트",
                    "place_name": proj.place_name or proj.shooting_location or "현장",
                    "shooting_purpose": proj.shooting_purpose or "자연·풍경 촬영",
                    "target_date": proj.target_date or "일정 미지정",
                    "target_time": proj.target_time or "주간",
                    "desired_techniques": proj.desired_techniques or [],
                    "scene_intent": scene_intent or proj.scene_intent or "자연 및 도심 시네마틱 촬영",
                    "recommended_mode": proj.recommended_mode,
                }
                if not scene_intent:
                    scene_intent = proj.scene_intent

            # ② 촬영 장소 자료 (LocationAsset - 모바일에서 사전 업로드한 현장 이미지/영상 분석 결과 우선 재활용)
            loc_assets = db.query(LocationAsset).filter(
                LocationAsset.project_id == project_id
            ).order_by(LocationAsset.asset_id.desc()).all()
            asset_rec_waypoints = []
            asset_rec_tech = None
            asset_prescan_comp = None
            asset_guided_steps = []
            asset_comp_options = []
            asset_place_archetype = None
            if loc_assets:
                matched_poi = None
                features_list = []
                for a in loc_assets:
                    feat = a.detected_features or {}
                    if isinstance(feat, dict):
                        t = feat.get("title") or feat.get("name") or a.asset_type
                        if not matched_poi and t:
                            matched_poi = t
                        features_list.append(f"{a.asset_type}({t})")
                        if not asset_rec_waypoints:
                            p_rec = feat.get("recommended_path")
                            if isinstance(p_rec, dict) and p_rec.get("waypoints"):
                                asset_rec_waypoints = p_rec.get("waypoints") or []
                                asset_rec_tech = p_rec.get("technique")
                        if not asset_prescan_comp:
                            pre_an = feat.get("pre_video_analysis")
                            if isinstance(pre_an, dict) and isinstance(pre_an.get("recommended_composition"), dict):
                                asset_prescan_comp = pre_an.get("recommended_composition")
                        if not asset_guided_steps:
                            steps_cand = feat.get("guided_motion_steps")
                            if not steps_cand and isinstance(feat.get("pre_video_analysis"), dict):
                                steps_cand = feat.get("pre_video_analysis").get("guided_motion_steps")
                            if isinstance(steps_cand, list) and len(steps_cand) >= 2:
                                asset_guided_steps = steps_cand
                        if not asset_comp_options:
                            opts_cand = feat.get("composition_options")
                            if not opts_cand and isinstance(feat.get("pre_video_analysis"), dict):
                                opts_cand = feat.get("pre_video_analysis").get("composition_options")
                            if isinstance(opts_cand, list) and len(opts_cand) >= 2:
                                asset_comp_options = opts_cand
                        if not asset_place_archetype:
                            arch_cand = feat.get("place_archetype")
                            if not arch_cand and isinstance(feat.get("pre_video_analysis"), dict):
                                arch_cand = feat.get("pre_video_analysis").get("place_archetype")
                            if arch_cand:
                                asset_place_archetype = arch_cand
                        if not asset_rec_tech:
                            t_rec = feat.get("technique_recommendation")
                            if isinstance(t_rec, dict) and t_rec.get("recommended_technique"):
                                asset_rec_tech = t_rec.get("recommended_technique")
                location_asset_data = {
                    "asset_count": len(loc_assets),
                    "summary": ", ".join(features_list[:3]),
                    "matched_poi_name": matched_poi,
                    "prescan_composition": asset_prescan_comp,
                    "prescan_technique": asset_rec_tech,
                    "guided_motion_steps": asset_guided_steps,
                    "composition_options": asset_comp_options,
                    "place_archetype": asset_place_archetype
                }

            # ③ 촬영 경로 데이터 (Phase 8 공통 & Phase 9 맞춤 통합 경로)
            if not rec_waypoints:
                try:
                    from backend.services.path_service import path_service
                    user_id_val = effective_user_id
                    path_rec = path_service.get_next_round_recommendation(db=db, project_id=project_id, user_id=user_id_val)
                    rec_waypoints = path_rec.get("recommended_waypoints") or []
                    if (not rec_waypoints or len(rec_waypoints) <= 1) and asset_rec_waypoints:
                        rec_waypoints = asset_rec_waypoints
                    path_data = {
                        "is_personalized": path_rec.get("is_personalized", False),
                        "variation_type": path_rec.get("personalized_variation_type"),
                        "common_version": path_rec.get("common_path_version"),
                        "total_waypoints": len(rec_waypoints),
                        "technique": asset_rec_tech or path_rec.get("technique"),
                        "source_info": path_rec.get("source_info"),
                        "has_valid_poi": bool(asset_rec_waypoints or (location_asset_data.get("matched_poi_name")))
                    }
                except Exception:
                    rec_waypoints = asset_rec_waypoints or []
            else:
                path_data = {
                    "is_personalized": False,
                    "variation_type": None,
                    "common_version": None,
                    "total_waypoints": len(rec_waypoints),
                    "technique": "FORWARD",
                    "source_info": "custom_injected_waypoints",
                    "has_valid_poi": bool(len(rec_waypoints) > 0)
                }

            # ④ 사용자 선호도 데이터 조회 (UserPreferenceScore: 기법 및 구도 분리 쿼리)
            if effective_user_id:
                try:
                    user_tech_prefs = db.query(UserPreferenceScore).filter(
                        UserPreferenceScore.user_id == effective_user_id,
                        UserPreferenceScore.category == "technique"
                    ).order_by(UserPreferenceScore.preference_score.desc()).all()

                    user_comp_prefs = db.query(UserPreferenceScore).filter(
                        UserPreferenceScore.user_id == effective_user_id,
                        UserPreferenceScore.category == "composition"
                    ).order_by(UserPreferenceScore.preference_score.desc()).all()

                    top_t = user_tech_prefs[0].preference_value if user_tech_prefs else None
                    top_t_score = float(user_tech_prefs[0].preference_score) if user_tech_prefs else 0.0
                    top_c = user_comp_prefs[0].preference_value if user_comp_prefs else None
                    top_c_score = float(user_comp_prefs[0].preference_score) if user_comp_prefs else 0.0

                    has_pref = bool(top_t is not None or top_c is not None)
                    user_pref_data = {
                        "user_id": effective_user_id,
                        "top_technique": top_t,
                        "top_score": top_t_score,
                        "top_composition": top_c,
                        "top_composition_score": top_c_score,
                        "has_preference": has_pref
                    }
                except Exception as ex:
                    logger.warning(f"[AI SCENE] User preference score query failed: {ex}")

        # =====================================================================
        # Step 2. 보행 이동 안내 및 촬영 기법/구도 개인화·장면 적합성 판정 (Phase A-6)
        # =====================================================================
        from backend.services.technique_service import technique_service

        # 1) 기본(Fallback) 장면 최적 기법 결정
        fallback_tech = technique_service.map_to_base_5(purpose or "FORWARD")
        if isinstance(path_data, dict) and path_data.get("technique"):
            fallback_tech = technique_service.map_to_base_5(str(path_data["technique"]))

        is_personalized = False
        personalized_reason = None
        fallback_reason = None

        # 2) 신규 사용자 (선호도 없음 / Cold Start) vs 선호도 보유 사용자 판정
        if not user_pref_data.get("has_preference"):
            # 선호도 데이터가 없는 신규 사용자는 기존 추천 방식을 그대로 사용 (Requirement 5)
            effective_base_tech = fallback_tech
            is_personalized = False
            personalized_reason = "신규 사용자 기준 기본 AI 추천 모드로 작동 중입니다."
        else:
            # 선호도 보유 사용자: 선호 기법과 현재 장면 적합성 종합 판정 (Requirement 3 & 4)
            pref_tech_raw = user_pref_data.get("top_technique")
            pref_comp_raw = user_pref_data.get("top_composition")
            candidate_tech = technique_service.map_to_base_5(str(pref_tech_raw)) if pref_tech_raw else fallback_tech

            # [장면 적합성 판정 규칙]
            # (A) ORBIT 적합성: 피사체 실측 GPS 또는 POI 등록 여부 확인
            is_orbit_cand = (candidate_tech == "ORBIT")
            has_poi_target = bool(
                (isinstance(path_data, dict) and path_data.get("has_valid_poi")) or 
                (location_asset_data.get("asset_count", 0) > 0 and location_asset_data.get("matched_poi_name"))
            )
            orbit_blocked = is_orbit_cand and not has_poi_target

            # (B) 장애물 위험성: 전방 고위험 장애물 시 사선 기법 제한
            is_high_obstacle = (location_asset_data.get("obstacle_level") == "HIGH")
            diagonal_blocked = (candidate_tech == "DIAGONAL_REVEAL") and is_high_obstacle

            if orbit_blocked:
                # 선호 기법(ORBIT)이 현재 장면에 적합하지 않음 -> 기존 AI 추천 결과 우선 (Requirement 4)
                effective_base_tech = fallback_tech
                is_personalized = False
                fallback_reason = f"선호 기법(ORBIT)은 피사체 실측 GPS 미등록으로 실행이 불가하여 장면 최적 기법({fallback_tech})을 우선 제공합니다."
            elif diagonal_blocked:
                effective_base_tech = fallback_tech
                is_personalized = False
                fallback_reason = f"선호 기법(DIAGONAL_REVEAL)은 전방 장애물 위험으로 인해 안전한 기법({fallback_tech})을 우선 제공합니다."
            else:
                # 선호 기법이 현재 장면에 적합함 -> 선호 기법 및 선호 구도 반영 (Requirement 2)
                effective_base_tech = candidate_tech
                is_personalized = True
                comp_txt = f" 및 구도({pref_comp_raw})" if pref_comp_raw else ""
                personalized_reason = f"사용자 맞춤 선호 기법({effective_base_tech}){comp_txt}가 현재 장면에 적합하여 반영되었습니다."

        if isinstance(path_data, dict):
            if path_data.get("is_stationary") is True:
                effective_base_tech = "PANORAMA"

        is_panorama = (effective_base_tech == "PANORAMA")

        # GPS 정확도 및 최신성 검증 (Phase 6 정확도 필터 기준 및 15초 제한)
        is_gps_accuracy_valid = True
        gps_accuracy_error = None
        if current_accuracy is not None and float(current_accuracy) > 20.0:
            is_gps_accuracy_valid = False
            gps_accuracy_error = f"⚠️ GPS 수신 정확도 저하 (오차 ±{int(current_accuracy)}m > 20m). 야외 트인 곳으로 이동해 주세요."

        is_gps_fresh = True
        gps_freshness_error = None
        if current_timestamp:
            is_fresh, age_sec = cls._check_gps_freshness(current_timestamp)
            if not is_fresh:
                is_gps_fresh = False
                gps_freshness_error = f"⚠️ GPS 위치 정보 지연 ({int(age_sec)}초 경과 > 15초). 실시간 GPS 신호 갱신 대기 중..."

        is_gps_usable = (is_gps_accuracy_valid and is_gps_fresh)

        # PANORAMA 전용 분기 (보행 웨이포인트 0개, 제자리 회전 안내만 제공)
        if is_panorama:
            has_heading_sensor = (current_heading is not None and float(current_heading) >= 0)
            if not has_heading_sensor:
                pano_msg = "방향 센서를 사용할 수 없습니다. 뷰파인더의 수평선을 확인하면서 천천히 회전해 주세요."
            else:
                pano_msg = "제자리 파노라마/360° 회전 촬영 모드입니다. 보행 이동 없이 제자리에서 천천히 회전하세요."

            walking_guide: Dict[str, Any] = {
                "target_waypoint_seq": 0,
                "total_waypoints": 0,
                "distance_m": 0.0,
                "along_track_m": 0.0,
                "cross_track_m": 0.0,
                "lateral_status": "ON_TRACK",
                "technique": "PANORAMA",
                "is_stationary": True,
                "bearing_deg": float(current_heading) if has_heading_sensor else None,
                "bearing_cardinal": None,
                "is_waypoint_reached": True,
                "is_near_waypoint": True,
                "consecutive_arrival_count": 2,
                "current_accuracy": current_accuracy,
                "is_gps_usable": is_gps_usable,
                "has_heading_sensor": has_heading_sensor,
                "walking_message": pano_msg,
                "safety_notice": "⚠️ [회전 안전 주의] 제자리 회전 시 발밑 지형과 주변 장애물을 육안으로 확인하세요.",
                "target_lat": None,
                "target_lng": None
            }
        else:
            # 현재 실측 GPS가 수신되었는데 경로가 비어있거나 기존 경로의 첫 웨이포인트가 현 위치에서 150m 이상 동떨어진 경우:
            # 현재 사용자 위치를 '첫 스타트 지점(WP 1)'으로 삼아 기법별 실시간 경로를 즉시 자동 생성
            if current_lat is not None and current_lng is not None and is_gps_accuracy_valid and is_gps_fresh:
                needs_live_anchor = (not rec_waypoints)
                if not needs_live_anchor and rec_waypoints:
                    first_wp = rec_waypoints[0]
                    if first_wp.get("lat") is not None and first_wp.get("lng") is not None:
                        d_to_first, _, _ = cls.calculate_gps_distance_and_bearing(
                            float(current_lat), float(current_lng),
                            float(first_wp["lat"]), float(first_wp["lng"])
                        )
                        if d_to_first > 150.0:
                            needs_live_anchor = True

                if needs_live_anchor:
                    try:
                        from backend.services.path_service import path_service
                        anchor_tech = effective_base_tech if effective_base_tech in ("FORWARD", "LATERAL", "DIAGONAL_REVEAL") else "FORWARD"
                        live_gen = path_service.generate_technique_path(
                            technique_id=anchor_tech,
                            start_lat=float(current_lat),
                            start_lon=float(current_lng),
                            heading_deg=float(current_heading if current_heading is not None else 0.0),
                            gps_accuracy=float(current_accuracy if current_accuracy is not None else 5.0)
                        )
                        if live_gen and live_gen.get("waypoints"):
                            rec_waypoints = live_gen["waypoints"]
                            if isinstance(path_data, dict):
                                path_data["total_waypoints"] = len(rec_waypoints)
                                path_data["source_info"] = "live_start_point_anchored"
                    except Exception as live_path_err:
                        logger.warning(f"[AI SCENE] Live start-point path generation warning: {live_path_err}")

            target_seq = current_waypoint_seq or 1
            target_wp = None
            prev_wp = None
            if rec_waypoints:
                matched = [w for w in rec_waypoints if w.get("seq") == target_seq]
                if matched:
                    target_wp = matched[0]
                else:
                    idx = min(max(0, target_seq - 1), len(rec_waypoints) - 1)
                    target_wp = rec_waypoints[idx]
                    target_seq = target_wp.get("seq", target_seq)

                # 직전 웨이포인트 추적 (진행축 편차 및 횡편차 분리 계산용)
                if target_seq > 1:
                    prev_matched = [w for w in rec_waypoints if w.get("seq") == (target_seq - 1)]
                    if prev_matched:
                        prev_wp = prev_matched[0]

            # 안전 고지 문구 설정 (DIAGONAL_REVEAL은 장애물 회피 미보장 명시)
            if effective_base_tech == "DIAGONAL_REVEAL":
                safety_notice = "⚠️ [보행 안전 주의] 본 경로는 사선 리빌 촬영 연출을 위한 이동 패턴이며, 장애물 회피나 안전 통과를 보장하지 않습니다. 반드시 육안으로 전방 및 주변 안전을 확인하세요."
            else:
                safety_notice = "⚠️ [보행 안전 주의] 이동 시 화면만 보지 마시고 전방 지형 및 주변 환경을 육안으로 확인하세요. (경로 안전성은 자동 검증되지 않음)"

            # ORBIT 피사체 GPS 누락 및 미확인 처리
            orbit_unexecutable = (effective_base_tech == "ORBIT" and (not rec_waypoints or (isinstance(path_data, dict) and path_data.get("is_executable") is False)))
            if not is_gps_accuracy_valid:
                default_walking_msg = gps_accuracy_error
            elif not is_gps_fresh:
                default_walking_msg = gps_freshness_error
            elif orbit_unexecutable:
                default_walking_msg = "피사체 실측 GPS 및 회전 공간이 미확인되어 ORBIT 보행 경로가 생성되지 않았습니다."
            else:
                default_walking_msg = "스마트폰 GPS 신호 수신 대기 중 (보행 동선 준비)"

            walking_guide: Dict[str, Any] = {
                "target_waypoint_seq": target_seq,
                "total_waypoints": len(rec_waypoints),
                "distance_m": None,
                "along_track_m": None,
                "cross_track_m": None,
                "lateral_status": "ON_TRACK",
                "technique": effective_base_tech,
                "is_stationary": False,
                "bearing_deg": None,
                "bearing_cardinal": None,
                "is_waypoint_reached": False,
                "is_near_waypoint": False,
                "consecutive_arrival_count": 0,
                "current_accuracy": current_accuracy,
                "is_gps_usable": is_gps_usable and not orbit_unexecutable,
                "walking_message": default_walking_msg,
                "safety_notice": safety_notice,
                "target_lat": target_wp.get("lat") if target_wp else None,
                "target_lng": target_wp.get("lng") if target_wp else None,
                "target_heading": target_wp.get("target_heading") if target_wp else (float(current_heading) if current_heading is not None else None),
                "waypoints": rec_waypoints
            }

            if current_lat is not None and current_lng is not None and target_wp and target_wp.get("lat") and target_wp.get("lng") and not orbit_unexecutable:
                if not is_gps_accuracy_valid:
                    # GPS 정확도가 20m를 초과하면 거리 및 방위각 계산 중단, 대기 메시지 출력 (오안내 방지)
                    walking_guide.update({
                        "walking_message": gps_accuracy_error,
                        "distance_m": None,
                        "along_track_m": None,
                        "cross_track_m": None,
                        "bearing_deg": None,
                        "bearing_cardinal": None,
                        "is_waypoint_reached": False,
                        "is_near_waypoint": False,
                        "consecutive_arrival_count": 0
                    })
                elif not is_gps_fresh:
                    # GPS 좌표가 15초 이상 지연된 경우 이동 안내 중단, 갱신 대기
                    walking_guide.update({
                        "walking_message": gps_freshness_error,
                        "distance_m": None,
                        "along_track_m": None,
                        "cross_track_m": None,
                        "bearing_deg": None,
                        "bearing_cardinal": None,
                        "is_waypoint_reached": False,
                        "is_near_waypoint": False,
                        "consecutive_arrival_count": 0
                    })
                else:
                    # GPS 정상: 진행축 편차(Along-track)와 횡편차(Cross-track) 독립 산출
                    prev_lat_val = float(prev_wp["lat"]) if (prev_wp and prev_wp.get("lat")) else None
                    prev_lon_val = float(prev_wp["lng"]) if (prev_wp and prev_wp.get("lng")) else None

                    d_m, along_rem_m, cross_m = cls.calculate_along_and_cross_track(
                        curr_lat=float(current_lat),
                        curr_lon=float(current_lng),
                        target_lat=float(target_wp["lat"]),
                        target_lon=float(target_wp["lng"]),
                        prev_lat=prev_lat_val,
                        prev_lon=prev_lon_val
                    )
                    _, b_deg, b_card = cls.calculate_gps_distance_and_bearing(
                        float(current_lat), float(current_lng),
                        float(target_wp["lat"]), float(target_wp["lng"])
                    )

                    # 횡편차 판정 (3.0m 데드밴드 적용하여 잦은 방향 흔들림 방지)
                    if cross_m > 3.0:
                        lateral_status = "DEVIATED_RIGHT"
                    elif cross_m < -3.0:
                        lateral_status = "DEVIATED_LEFT"
                    else:
                        lateral_status = "ON_TRACK"

                    # 1) 직접 구면 거리 도착 조건 (GPS 정확도 고려한 가변 반경: 3.0m ~ 5.0m)
                    eff_acc = float(current_accuracy) if (current_accuracy is not None and float(current_accuracy) > 0) else 5.0
                    arrival_radius = max(3.0, min(5.0, eff_acc * 0.7))
                    is_near = (d_m <= arrival_radius)

                    # 2) Along-track 진행축 통과 조건 (목표점을 선형상 통과하여 전진 중인지 검사)
                    # GPS 정확도에 따른 복도 폭과 최대 통과 인정 거리 상한선(Cap) 설정:
                    # - max_corridor_width: 도심 보행로 폭 및 15m 세그먼트 스케일을 고려하여 최대 6.0m로 캡핑
                    # - max_pass_dist: 다음 웨이포인트 진입 방지를 위해 세그먼트 절반 수준인 최대 8.0m로 캡핑
                    max_corridor_width = min(6.0, max(4.0, eff_acc * 0.5))
                    max_pass_dist = min(8.0, max(6.0, eff_acc * 0.8))

                    # GPS 정확도 신뢰도 기준: eff_acc > 15.0m인 경우 진행축 통과 판정 일시 보류
                    is_accuracy_reliable_for_along = (eff_acc <= 15.0)

                    is_along_candidate = bool(
                        prev_wp is not None and
                        along_rem_m is not None and
                        along_rem_m <= 0.0 and
                        abs(cross_m) <= max_corridor_width and
                        d_m <= max_pass_dist and
                        is_accuracy_reliable_for_along
                    )

                    # 연속 관측 판정: 구면 거리 도착(is_near) 또는 진행축 통과(is_along_candidate) 충족 시 카운트 증가
                    is_progress_condition_met = bool(is_near or is_along_candidate)
                    new_consecutive = (consecutive_arrival_count or 0) + 1 if is_progress_condition_met else 0

                    # 웨이포인트 도달 확정: 연속 2회 이상 관측 시에만 확정 (GPS 1회 Spike 오승계 원천 차단)
                    is_reached = bool(is_progress_condition_met and new_consecutive >= 2)

                    if is_reached:
                        w_msg = f"목표 {target_seq}번 지점 통과/도착 완료! 다음 지점으로 이동하거나 안정된 자세로 촬영하세요."
                    elif is_near or is_along_candidate:
                        if is_along_candidate:
                            w_msg = f"목표 {target_seq}번 지점 선형 통과 중... (통과 확인 관측 {new_consecutive}/2회)"
                        else:
                            w_msg = f"목표 {target_seq}번 지점 반경({d_m:.1f}m) 접근 중... (도착 확인 관측 {new_consecutive}/2회)"
                    elif eff_acc > 15.0 and prev_wp is not None and along_rem_m is not None and along_rem_m <= 0.0:
                        w_msg = f"GPS 오차 범위(±{eff_acc:.0f}m)로 인해 통과 판정이 일시 보류 중입니다. 목표 지점 근처에서 안정적으로 이동해 주세요."
                    elif lateral_status == "DEVIATED_RIGHT":
                        w_msg = f"경로 우측으로 약 {abs(cross_m):.1f}m 벗어났습니다. 좌측으로 이동하여 추천 경로로 복귀하세요."
                    elif lateral_status == "DEVIATED_LEFT":
                        w_msg = f"경로 좌측으로 약 {abs(cross_m):.1f}m 벗어났습니다. 우측으로 이동하여 추천 경로로 복귀하세요."
                    else:
                        # 정상 진행축 이동 중 (목표점 이전 위치는 정상 전진 상태이며 후진을 절대 안내하지 않음)
                        if effective_base_tech == "FORWARD":
                            w_msg = f"피사체를 바라보며 다음 {target_seq}번 지점을 향해 {b_card}({int(b_deg)}°) 방향으로 약 {d_m:.1f}m 천천히 전진 이동하세요."
                        elif effective_base_tech == "LATERAL":
                            w_msg = f"피사체를 화면에 유지하며 다음 {target_seq}번 지점을 향해 {b_card}({int(b_deg)}°) 방향으로 약 {d_m:.1f}m 측면 이동하세요."
                        elif effective_base_tech == "DIAGONAL_REVEAL":
                            w_msg = f"다음 {target_seq}번 지점을 향해 {b_card}({int(b_deg)}°) 방향으로 약 {d_m:.1f}m 대각선 사선 이동하세요. (전방 장애물 주의)"
                        elif effective_base_tech == "ORBIT":
                            w_msg = f"피사체를 중심에 두고 다음 {target_seq}번 선회 지점을 향해 {b_card}({int(b_deg)}°) 방향으로 약 {d_m:.1f}m 이동하세요."
                        else:
                            w_msg = f"다음 {target_seq}번 웨이포인트를 향해 {b_card}({int(b_deg)}°) 방향으로 약 {d_m:.1f}m 보행 이동하세요."

                    walking_guide.update({
                        "distance_m": d_m,
                        "along_track_m": along_rem_m,
                        "cross_track_m": cross_m,
                        "lateral_status": lateral_status,
                        "bearing_deg": b_deg,
                        "bearing_cardinal": b_card,
                        "is_near_waypoint": is_near,
                        "consecutive_arrival_count": new_consecutive,
                        "is_waypoint_reached": is_reached,
                        "walking_message": w_msg
                    })

        # =====================================================================
        # Step 3. 카메라 프레임 분석 (Gemini Vision 시도 -> CV Fallback)
        # =====================================================================
        source_label = "컴퓨터 비전 규칙 엔진 (PIL+NumPy 에지 분석, 의미 인식 제한)"
        gemini_parsed: Optional[Dict[str, Any]] = None
        is_semantic_recognized = False

        # Google Gemini Multimodal Vision API 시도 (fast_mode=True 실시간 추적 시 사전 분석+초고속 CV로 즉시 응답)
        if image_base64 and getattr(settings, "GEMINI_API_KEY", "") and not fast_mode:
            tech_str = ", ".join(project_data.get("desired_techniques", [])) if project_data.get("desired_techniques") else (user_pref_data.get("top_technique") or purpose)
            prompt = f"""
당신은 항공촬영 및 시네마토그래피 전문 AI 감독입니다.
현재 촬영 프로젝트 6대 분석 조건:
1. 촬영 장소: {project_data.get('place_name', '현장')}
2. 촬영 목적: {project_data.get('shooting_purpose', '자연·풍경 촬영')}
3. 촬영 예정일: {project_data.get('target_date', '일정 미지정')}
4. 촬영 시간대: {project_data.get('target_time', '주간')}
5. 선호 촬영 기법: {tech_str}
6. 기타 추가 연출 및 제약: {scene_intent or project_data.get('scene_intent') or '추가 연출 및 제약사항 없음'}
(프로젝트명: {project_data.get('title', '시네마틱 프로젝트')}, 사용자 최상위 선호 기법: '{user_pref_data.get('top_technique') or purpose}', 사용자 선호 구도: '{user_pref_data.get('top_composition') or '미지정'}')
- 사전 등록 장소 특징: {location_asset_data.get('summary', '특징 정보 없음')} (연계 피사체: {location_asset_data.get('matched_poi_name', '일반 피사체')})

[엄격한 프레임 내부 구도 제한 (In-Frame Grounding)]
- 반드시 현재 카메라 이미지 안에 실제로 보이는 피사체와 공간만을 기준으로 구도를 추천하십시오.
- 화면 밖의 보이지 않는 풍경·건물·고도 상승이나 과도한 이동을 지시하지 마십시오.
- target_x와 target_y는 반드시 현재 프레임의 안전 시야 내부인 -0.35 ~ +0.35 범위로만 지정하십시오.

스마트폰 후면 카메라에서 캡처된 이 장면을 정밀 분석하여 다음 JSON 스키마로만 엄격히 응답하십시오:
{{
  "subject": {{
    "type": "사람|건물|자연|차량|조형물|수면",
    "name": "화면 안에 실제 보이는 피사체 명칭",
    "center_x": 0.0~1.0 (가로 비율: 0=좌측, 0.5=중앙, 1=우측),
    "center_y": 0.0~1.0 (세로 비율: 0=상단, 0.5=중앙, 1=하단),
    "occupancy_ratio": 0.0~1.0,
    "size_status": "APPROPRIATE|TOO_LARGE|TOO_SMALL",
    "bounding_box": {{"x_min": 0.0, "y_min": 0.0, "x_max": 1.0, "y_max": 1.0}}
  }},
  "environment": {{
    "type": "도심 수변 공원|스카이라인|자연 산림|실내|도로|야외",
    "lighting": "골든아워 온화한 순광|주간 맑은 조도|일몰 후 저조도|고조도 역광",
    "sky_ratio": 0.0~1.0,
    "summary": "화면에 실제 보이는 배경 및 주변 환경 요약 (1~2문장)"
  }},
  "horizon": {{
    "horizon_y": 0.0~1.0,
    "tilt_deg": 0.0,
    "is_level": true,
    "balance_status": "BALANCED|LEFT_HEAVY|RIGHT_HEAVY"
  }},
  "composition": {{
    "recommended_name": "대각선 리딩라인 구도|가로대칭 구도 (수평 대칭)|세로대칭 구도 (좌우 대칭)|복합 대칭 구도 (대각선·세로·가로)|3x3 삼분할 황금비율 구도 (Rule of Thirds)|피사체 중심 배치 구도 (Center Framing)|360도 회전 오빗 구도 (Orbit)|슬로모션 시네마틱 트래킹 구도|항공 샷 버드아이 구도|광활한 풍경 파노라마 구도 (Negative Space)",
    "reason": "현재 보이는 장면과 프로젝트·선호도를 반영한 추천 사유 1~2문장",
    "target_x": -0.35~0.35 (중심 0.0 기준 안전 시야 오프셋: 0=정중앙, -0.30=좌측 1/3, +0.30=우측 1/3),
    "target_y": -0.35~0.35 (중심 0.0 기준 안전 시야 오프셋: 0=정중앙, -0.30=상단 1/3, +0.30=하단 1/3)
  }}
}}
"""
            try:
                reply_text, model_used = gemini_client.generate_vision(
                    prompt=prompt,
                    image_base64=image_base64,
                    system_instruction="당신은 전문 시네마틱 촬영 구도 AI입니다. 반드시 지정된 JSON 구조로만 응답하세요."
                )
                if reply_text and model_used:
                    clean_str = re.sub(r"^```json\s*", "", reply_text.strip(), flags=re.MULTILINE)
                    clean_str = re.sub(r"\s*```$", "", clean_str, flags=re.MULTILINE)
                    parsed = json.loads(clean_str)
                    if isinstance(parsed, dict) and "subject" in parsed and "composition" in parsed:
                        gemini_parsed = parsed
                        source_label = f"Google Gemini API ({model_used})"
                    else:
                        logger.warning(f"[AI SCENE] Gemini JSON lacks required keys: {list(parsed.keys()) if isinstance(parsed, dict) else type(parsed)}")
            except (json.JSONDecodeError, ValueError, TypeError) as parse_err:
                logger.warning(f"[AI SCENE] Gemini JSON decode failed: {parse_err}")
                gemini_parsed = None
            except Exception as gemini_err:
                logger.warning(f"[AI SCENE] Gemini Vision API call failed: {gemini_err}")
                gemini_parsed = None

        # 컴퓨터 비전 (PIL + NumPy) 에지 분석
        _, cv_data = cls._extract_cv_scene_features(image_base64)
        if not cv_data or not isinstance(cv_data, dict):
            logger.error("[AI SCENE] CV edge feature extraction completely failed. Applying default CV data.")
            cv_data = {
                "subject_center_x": 0.5,
                "subject_center_y": 0.5,
                "occupancy_ratio": 0.16,
                "size_status": "UNKNOWN",
                "bounding_box": {"x_min": 0.35, "y_min": 0.35, "x_max": 0.65, "y_max": 0.65},
                "lighting_type": "주간 맑은 조도",
                "sky_ratio": 0.42,
                "horizon_y": 0.45,
                "horizon_tilt": 0.0
            }

        subject_coord_source = "cv_edge_energy_estimate"
        if gemini_parsed:
            try:
                subj_raw = gemini_parsed.get("subject") or {}
                env_raw = gemini_parsed.get("environment") or {}
                horiz_raw = gemini_parsed.get("horizon") or {}
                comp_raw = gemini_parsed.get("composition") or {}

                # 피사체 좌표 유효성 검증: Gemini가 유효한 숫자 좌표를 반환했는지 확인
                raw_cx = subj_raw.get("center_x")
                raw_cy = subj_raw.get("center_y")
                parsed_cx = cls._safe_float(raw_cx, None)
                parsed_cy = cls._safe_float(raw_cy, None)

                has_valid_gemini_subject = (parsed_cx is not None and parsed_cy is not None)

                if has_valid_gemini_subject:
                    is_semantic_recognized = True
                    subject_cx = parsed_cx
                    subject_cy = parsed_cy
                    subject_coord_source = "gemini_multimodal_vision"
                    subject_name = str(subj_raw.get("name") or "인식된 피사체")
                    subject_type = str(subj_raw.get("type") or "피사체")
                else:
                    # Gemini가 null을 반환했거나 객체를 특정하지 못한 경우: CV 에지 에너지 중심 추정값 보조 사용 (피사체 인식 성공으로 간주하지 않음)
                    is_semantic_recognized = False
                    subject_cx = cls._safe_float(cv_data.get("subject_center_x"), 0.5)
                    subject_cy = cls._safe_float(cv_data.get("subject_center_y"), 0.5)
                    subject_coord_source = "cv_edge_energy_estimate"
                    gemini_name = subj_raw.get("name")
                    subject_name = f"{gemini_name} (에지 추정)" if gemini_name and str(gemini_name).strip() not in ["null", "None", ""] else "화면 내 에지 집중 영역 (피사체 미검출)"
                    subject_type = str(subj_raw.get("type") or "미상 피사체")
                    source_label = f"Google Gemini API ({model_used}) + CV 에지 추정 보조 (피사체 미검출)"

                occupancy = cls._safe_float(subj_raw.get("occupancy_ratio"), cls._safe_float(cv_data.get("occupancy_ratio"), 0.16))
                size_status = str(subj_raw.get("size_status") or cv_data.get("size_status", "APPROPRIATE"))
                bounding_box = subj_raw.get("bounding_box") or cv_data.get("bounding_box")

                env_type = str(env_raw.get("type") or "야외 촬영 환경")
                lighting = str(env_raw.get("lighting") or cv_data.get("lighting_type", "주간 맑은 조도"))
                sky_ratio = cls._safe_float(env_raw.get("sky_ratio"), cls._safe_float(cv_data.get("sky_ratio"), 0.42))
                env_summary = str(env_raw.get("summary") or f"{env_type} 내 {lighting} 환경")

                horizon_y = cls._safe_float(horiz_raw.get("horizon_y"), cls._safe_float(cv_data.get("horizon_y"), 0.45))
                horizon_tilt = cls._safe_float(horiz_raw.get("tilt_deg"), cls._safe_float(cv_data.get("horizon_tilt"), 0.0))
                balance_status = str(horiz_raw.get("balance_status") or "BALANCED")

                rec_name = str(comp_raw.get("recommended_name") or "중앙 배치 구도 (Center Framing)")
                rec_reason = str(comp_raw.get("reason") or "피사체와 배경의 조화를 극대화하는 추천 구도입니다.")
                # target_x, target_y는 중심 0.0 기준 오프셋 (-1.0 ~ +1.0)
                target_x = cls._safe_float(comp_raw.get("target_x"), 0.0)
                target_y = cls._safe_float(comp_raw.get("target_y"), 0.0)
            except (KeyError, TypeError, ValueError) as field_err:
                logger.warning(f"[AI SCENE] Gemini field extraction failed: {field_err}. Switching to CV rule engine.")
                gemini_parsed = None

        if not gemini_parsed:
            # Fallback 규칙 기반 처리 (실제 피사체 의미 인식 불가함을 명시)
            is_semantic_recognized = False
            subject_coord_source = "cv_edge_energy_estimate"
            source_label = "컴퓨터 비전 규칙 엔진 (PIL+NumPy 에지 분석, 의미 인식 제한)"
            subject_type = "미상 피사체"
            subject_name = "화면 내 에지 에너지 중심 검출 영역 (의미 인식 제한)"
            env_type = "현장 조도 및 수평 분석"
            env_summary = "조도 및 수평선 그래디언트 기반 기하학적 분석 (장소 의미 인식 제한)"

            subject_cx = cls._safe_float(cv_data.get("subject_center_x"), 0.5)
            subject_cy = cls._safe_float(cv_data.get("subject_center_y"), 0.5)
            occupancy = cls._safe_float(cv_data.get("occupancy_ratio"), 0.16)
            size_status = str(cv_data.get("size_status", "UNKNOWN"))
            bounding_box = cv_data.get("bounding_box")
            lighting = str(cv_data.get("lighting_type", "주간 맑은 조도"))
            sky_ratio = cls._safe_float(cv_data.get("sky_ratio"), 0.42)
            horizon_y = cls._safe_float(cv_data.get("horizon_y"), 0.45)
            horizon_tilt = cls._safe_float(cv_data.get("horizon_tilt"), 0.0)
            balance_status = "LEFT_HEAVY" if subject_cx < 0.4 else ("RIGHT_HEAVY" if subject_cx > 0.6 else "BALANCED")

            # 촬영 목적, 현장 사전 사진 분석(LocationAsset), 선호 기법/구도 반영 목표 구도 결정
            prescan_comp = location_asset_data.get("prescan_composition") if isinstance(location_asset_data, dict) else None
            if is_personalized and user_pref_data.get("top_composition"):
                pref_c = str(user_pref_data.get("top_composition"))
                if any(k in pref_c for k in ["thirds", "삼분할", "golden", "황금비율"]):
                    rec_name = "3x3 삼분할 황금비율 구도 (Rule of Thirds) [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 피사체와 배경 여백을 1:2 황금비율로 안정 배치합니다."
                    target_x = 0.33 if subject_cx >= 0.5 else -0.33
                    target_y = 0.0
                elif any(k in pref_c for k in ["center", "중앙"]):
                    rec_name = "중앙 배치 구도 (Center Framing) [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 피사체를 화면 정중앙에 락온합니다."
                    target_x = 0.0
                    target_y = 0.0
                elif any(k in pref_c for k in ["leading", "리딩라인", "소실점"]):
                    rec_name = "리딩라인 소실점 구도 (Leading Lines) [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 소실점과 이동 경로의 원근감을 극대화합니다."
                    target_x = 0.0
                    target_y = 0.20
                elif any(k in pref_c for k in ["landscape", "수평선", "negative"]):
                    rec_name = "수평선 0도 랜드스케이프 구도 (Negative Space) [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 수평선을 안정적으로 조망합니다."
                    target_x = 0.0
                    target_y = 0.33
                elif any(k in pref_c for k in ["symmetry", "대칭"]):
                    rec_name = "좌우 대칭 밸런스 구도 (Symmetry Framing) [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 좌우 대칭 균형을 포착합니다."
                    target_x = 0.0
                    target_y = 0.0
                else:
                    rec_name = f"{pref_c} [맞춤]"
                    rec_reason = f"사용자 선호 구도({pref_c})를 반영하여 안내합니다."
                    target_x = 0.0
                    target_y = 0.0
            elif isinstance(prescan_comp, dict) and prescan_comp.get("composition_name"):
                rec_name = str(prescan_comp.get("composition_name"))
                rec_reason = str(prescan_comp.get("rationale") or "모바일에서 사전 업로드한 현장 이미지 분석 구도를 반영합니다.")
                target_x = cls._safe_float(prescan_comp.get("target_x"), 0.0)
                target_y = cls._safe_float(prescan_comp.get("target_y"), 0.0)
                if location_asset_data.get("matched_poi_name"):
                    subject_name = str(location_asset_data.get("matched_poi_name"))
            else:
                effective_tech = (user_pref_data.get("top_technique") if is_personalized else None) or purpose or effective_base_tech
                p_lower = str(effective_tech).lower()
                if any(k in p_lower for k in ["diagonal", "reveal", "대각선", "사선"]):
                    rec_name = "대각선 리딩라인 구도 (Diagonal Reveal)"
                    rec_reason = "전경에서 후경으로 뻗는 대각선 시선 유도선을 살려 입체감과 원근감을 극대화합니다."
                    target_x = 0.25 if subject_cx >= 0.5 else -0.25
                    target_y = 0.15
                elif any(k in p_lower for k in ["thirds", "rule_of_thirds", "golden", "lateral"]):
                    rec_name = "3x3 삼분할 황금비율 구도 (Rule of Thirds)"
                    rec_reason = "피사체와 배경 여백을 1:2 황금비율로 배치하여 시선의 여유와 역동적인 안정감을 극대화합니다."
                    target_x = 0.33 if subject_cx >= 0.5 else -0.33
                    target_y = 0.0
                elif any(k in p_lower for k in ["orbit", "360", "회전"]):
                    rec_name = "360도 회전 오빗 구도 (피사체 중심)"
                    rec_reason = "피사체를 화면 정중앙에 안정적으로 고정한 채 선회하여 입체적인 공간감을 연출합니다."
                    target_x = 0.0
                    target_y = 0.0
                elif any(k in p_lower for k in ["top_down", "spiral", "flyby", "항공", "버드아이"]):
                    rec_name = "항공 샷 버드아이 구도 (Aerial View)"
                    rec_reason = "상공 시점에서 지형과 공간 패턴을 시원하게 조망하는 항공 드론 구도입니다."
                    target_x = 0.0
                    target_y = 0.0
                elif any(k in p_lower for k in ["dronie", "leading_line", "flyover"]):
                    rec_name = "리딩라인 소실점 구도 (Leading Lines)"
                    rec_reason = "선형 지형의 소실점과 피사체를 직선 경로에 일치시켜 원근감을 부여합니다."
                    target_x = 0.0
                    target_y = 0.20
                elif any(k in p_lower for k in ["landscape", "horizon", "negative_space", "panorama", "풍경"]):
                    rec_name = "광활한 풍경 파노라마 구도 (Negative Space)"
                    rec_reason = "수평선을 하단 1/3 지점에 반듯하게 배치하고 상단 하늘 여백을 시원하게 조망하기에 최적입니다."
                    target_x = 0.0
                    target_y = 0.33
                elif any(k in p_lower for k in ["symmetry", "reflect", "대칭"]):
                    rec_name = "세로·가로 대칭 밸런스 구도 (Symmetry Framing)"
                    rec_reason = "피사체 좌우 및 상하 여백의 균형을 정밀하게 맞추어 정갈하고 집중도 높은 시각적 완성도를 제공합니다."
                    target_x = 0.0
                    target_y = 0.0
                else:
                    rec_name = "피사체 중심 배치 구도 (Center Framing)"
                    rec_reason = "피사체를 화면 정중앙에 락온하여 부드러운 궤적을 왜곡 없이 포착하기 적합합니다."
                    target_x = 0.0
                    target_y = 0.0

        # =====================================================================
        # Step 4. 촬영 방향 안내 (Shooting Guide) 및 초록색 프레임 판정
        # =====================================================================
        # 화면 안전 시야 내부([-0.35, +0.35])로 목표 구도 좌표 엄격 제한 (프레임 밖 유도 원천 차단)
        target_x = round(max(-0.35, min(0.35, cls._safe_float(target_x, 0.0))), 3)
        target_y = round(max(-0.35, min(0.35, cls._safe_float(target_y, 0.0))), 3)

        curr_x_norm = round((subject_cx - 0.5) * 2.0, 3)
        curr_y_norm = round((subject_cy - 0.5) * 2.0, 3)
        offset_x = round(curr_x_norm - target_x, 3)
        offset_y = round(curr_y_norm - target_y, 3)
        dist = round(math.hypot(offset_x, offset_y), 3)

        # 수평도 판정: 기기 센서 roll 우선 (PC 웹캠 등 자이로 미지원 환경은 수평선 기울기/기본 0도 폴백 허용)
        has_sensor_roll = (current_roll is not None)
        has_horizon_tilt = (horizon_tilt is not None and abs(horizon_tilt) > 0.01)

        if has_sensor_roll:
            effective_roll = float(current_roll)
            is_level = abs(effective_roll) <= 7.0
            roll_status_available = True
        elif has_horizon_tilt:
            effective_roll = float(horizon_tilt)
            is_level = abs(effective_roll) <= 7.0
            roll_status_available = True
        else:
            effective_roll = 0.0
            is_level = True
            roll_status_available = True

        if not roll_status_available:
            is_aligned = False
            guide_direction = "sensor_waiting"
            guide_message = "기기 수평 센서 신호 대기 중입니다. 기기를 반듯하게 수평으로 유지해 주세요."
            frame_score = 60
        elif not is_level:
            is_aligned = False
            tilt_val = abs(round(effective_roll, 1))
            guide_direction = "level_right" if effective_roll > 0 else "level_left"
            guide_message = f"기기가 {'우측' if effective_roll > 0 else '좌측'}으로 기울어졌습니다 ({tilt_val}°). 반듯하게 수평을 맞춰주세요."
            frame_score = max(50, 85 - int(tilt_val * 3))
        elif dist > 0.20:
            # 1순위: 화면 내 피사체 조준 및 팬/틸트 정렬 (이동 중 단순 후진 오안내 원천 배제)
            is_aligned = False
            frame_score = max(55, int(92 - dist * 65))
            if abs(offset_x) >= abs(offset_y):
                if offset_x > 0:
                    guide_direction = "right"
                    guide_message = "피사체가 화면 우측에 있습니다. 카메라를 ➡️ 오른쪽으로 회전하세요 (우측 패닝)."
                else:
                    guide_direction = "left"
                    guide_message = "피사체가 화면 좌측에 있습니다. 카메라를 ⬅️ 왼쪽으로 회전하세요 (좌측 패닝)."
            else:
                if offset_y > 0:
                    guide_direction = "down"
                    guide_message = "피사체가 화면 하단에 있습니다. 카메라 앵글을 ⬇️ 아래쪽으로 내리세요 (틸트다운)."
                else:
                    guide_direction = "up"
                    guide_message = "피사체가 화면 상단에 있습니다. 카메라 앵글을 ⬆️ 위쪽으로 올리세요 (틸트업)."
        else:
            # 2순위: dist <= 0.28 (화면 정렬 일치 상태 — 스타트 지점 녹색 락온)
            if is_semantic_recognized and size_status == "TOO_LARGE" and occupancy >= 0.65:
                is_aligned = False
                guide_direction = "step_back"
                guide_message = f"피사체 점유율({int(occupancy*100)}%)이 큽니다. 뒤로 물러나거나 화각을 넓혀 적절한 여백을 확보하세요."
                frame_score = 68
            elif is_semantic_recognized and size_status == "TOO_SMALL" and occupancy <= 0.04:
                is_aligned = False
                guide_direction = "step_forward"
                guide_message = f"피사체 점유율({int(occupancy*100)}%)이 작습니다. 조금 더 가까이 접근해 피사체를 강조하세요."
                frame_score = 72
            else:
                # Gemini 비전 또는 CV 구도 정렬 충족 시 정상 스타트 지점 락온 및 초록색 프레임 활성화
                is_aligned = True
                guide_direction = "none"
                guide_message = f"✓ [{rec_name}] 일치! 스타트 지점 구도에 안정적으로 락온되었습니다. 방향을 유지하며 이동하세요."
                frame_score = min(98, max(88, int(100 - dist * 35)))

        # 초록색 프레임 조건: 카메라 구도 및 수평도 일치 (is_aligned and is_level)
        is_ready = bool(is_aligned and is_level)

        subject_dict = {
            "type": subject_type,
            "name": subject_name,
            "position": {"x": curr_x_norm, "y": curr_y_norm},
            "occupancy_ratio": occupancy,
            "size_status": size_status,
            "bounding_box": bounding_box,
            "is_semantic_recognized": is_semantic_recognized,
            "coordinate_source": subject_coord_source
        }

        env_dict = {
            "type": env_type,
            "lighting": lighting,
            "sky_ratio": sky_ratio,
            "summary": env_summary,
            "horizon": {
                "horizon_y": horizon_y,
                "tilt_deg": effective_roll,
                "is_level": is_level,
                "balance_status": balance_status
            }
        }

        shooting_guide = {
            "guide_direction": guide_direction,
            "offset_x": offset_x,
            "offset_y": offset_y,
            "distance": dist,
            "is_aligned": is_aligned,
            "is_level": is_level,
            "horizon_tilt_deg": effective_roll,
            "message": guide_message,
            "target_position": {"target_x": target_x, "target_y": target_y}
        }

        context_info = {
            "project_info": project_data,
            "location_asset_info": location_asset_data,
            "path_info": path_data,
            "user_preference_info": {
                **user_pref_data,
                "is_personalized": is_personalized,
                "personalized_reason": personalized_reason or fallback_reason,
                "fallback_reason": fallback_reason
            },
            "is_semantic_recognized": is_semantic_recognized,
            "integrated_at": datetime.utcnow().isoformat()
        }

        # =====================================================================
        # Step 4.5 [Phase A-4 & A-6] 촬영 사례 기반 실시간 구도 및 기법 추천 연계
        # =====================================================================
        reference_case: Optional[Dict[str, Any]] = None
        recommended_technique = effective_base_tech

        if db:
            try:
                from backend.services.case_study_service import case_study_service
                comp_kw = None
                if is_personalized and user_pref_data.get("top_composition"):
                    comp_kw = str(user_pref_data.get("top_composition"))
                elif "대각선" in rec_name or "사선" in rec_name:
                    comp_kw = "대각선"
                elif "가로대칭" in rec_name:
                    comp_kw = "가로대칭"
                elif "세로대칭" in rec_name:
                    comp_kw = "세로대칭"
                elif "대칭" in rec_name:
                    comp_kw = "대칭"
                elif "삼분할" in rec_name or "황금비율" in rec_name:
                    comp_kw = "삼분할"
                elif "360" in rec_name or "오빗" in rec_name or "회전" in rec_name:
                    comp_kw = "360"
                elif "슬로모션" in rec_name:
                    comp_kw = "슬로모션"
                elif "항공" in rec_name or "버드아이" in rec_name or "탑다운" in rec_name:
                    comp_kw = "항공"
                elif "풍경" in rec_name or "파노라마" in rec_name:
                    comp_kw = "풍경"
                elif "중앙" in rec_name or "중심" in rec_name:
                    comp_kw = "중앙"
                elif "리딩라인" in rec_name or "소실점" in rec_name:
                    comp_kw = "리딩라인"
                elif "수평선" in rec_name or "네거티브" in rec_name:
                    comp_kw = "수평선"

                # 유사 촬영 사례 검색 (인간 검증 완료된 HUMAN_VERIFIED 사례만 조회)
                # 1순위: 구도 유형 + 촬영 기법 동시 일치 (가장 정밀한 매칭)
                matched_cases = []
                if comp_kw and effective_base_tech:
                    matched_cases = case_study_service.search_compositions(
                        db=db,
                        composition_type=comp_kw,
                        technique=effective_base_tech,
                        min_confidence=0.5,
                        limit=5
                    )

                # 2순위: 구도 유형 일치
                if not matched_cases and comp_kw:
                    matched_cases = case_study_service.search_compositions(
                        db=db,
                        composition_type=comp_kw,
                        min_confidence=0.5,
                        limit=5
                    )

                # 3순위: 기법 일치
                if not matched_cases and effective_base_tech:
                    matched_cases = case_study_service.search_compositions(
                        db=db,
                        technique=effective_base_tech,
                        min_confidence=0.5,
                        limit=5
                    )

                # 4순위: 장면 유형 일치
                if not matched_cases and env_type:
                    scene_kw = "자연" if any(k in env_type for k in ["자연", "산림", "야외", "우림", "풍경"]) else ("도시" if any(k in env_type for k in ["도심", "스카이라인", "건축"]) else None)
                    if scene_kw:
                        matched_cases = case_study_service.search_compositions(
                            db=db,
                            scene_type=scene_kw,
                            min_confidence=0.5,
                            limit=5
                        )

                if matched_cases:
                    best = matched_cases[0]
                    recommended_technique = effective_base_tech or best.get("technique")
                    v_title = best.get("video_title") or "촬영 사례"
                    ref_note = f"YouTube 레퍼런스 '{v_title}' ({best.get('composition_type')}) 사례를 참고하여 {recommended_technique} 기법으로 연출합니다."
                    if is_personalized:
                        ref_note += f" [👤 맞춤 추천 반영]"
                    raw_sp = best.get("storage_path")
                    resolved_thumb = (raw_sp if str(raw_sp).startswith("http") else f"/{raw_sp}") if raw_sp else None
                    reference_case = {
                        "case_id": best.get("case_id"),
                        "case_code": best.get("case_code"),
                        "video_title": v_title,
                        "source_type": best.get("source_type"),
                        "video_ref_url": best.get("video_ref_url"),
                        "frame_id": best.get("frame_id"),
                        "timestamp_sec": best.get("timestamp_sec"),
                        "storage_path": raw_sp,
                        "thumbnail_url": resolved_thumb,
                        "scene_type": best.get("scene_type"),
                        "primary_subject": best.get("primary_subject"),
                        "composition_type": best.get("composition_type"),
                        "technique": recommended_technique,
                        "confidence_score": best.get("confidence_score"),
                        "reference_note": ref_note
                    }
                    # 안내 메시지에 참고 사례 연계 정보 추가
                    short_title = v_title if len(v_title) <= 22 else (v_title[:20] + "...")
                    pers_tag = " [👤 맞춤]" if is_personalized else ""
                    guide_message = f"{guide_message} [🎬 참고: {short_title} - {best.get('composition_type')}]{pers_tag}"
                    if is_ready:
                        shooting_guide["message"] = f"{shooting_guide.get('message', '')} [🎬 참고: {short_title}]{pers_tag}"
            except Exception as ref_err:
                logger.warning(f"[AI SCENE] Reference case study search failed: {ref_err}")
                reference_case = None

        # =====================================================================
        # Step 5. 분석 결과 DB(shooting_analyses) 저장
        # =====================================================================
        saved_analysis_id = None
        if save_to_db and db:
            try:
                coords_data = {
                    "user_id": effective_user_id,
                    "shooting_number": shooting_number or 1,
                    "target_x": target_x,
                    "target_y": target_y,
                    "offset_x": offset_x,
                    "offset_y": offset_y,
                    "distance": dist,
                    "guide_direction": guide_direction,
                    "is_aligned": is_aligned,
                    "horizon_tilt_deg": effective_roll,
                    "shooting_guide": shooting_guide,
                    "walking_guide": walking_guide,
                    "context_info": context_info,
                    "reference_case_study": reference_case,
                    "recommended_technique": recommended_technique,
                    "is_personalized": is_personalized,
                    "personalized_reason": personalized_reason or fallback_reason,
                    "subject_details": subject_dict,
                    "environment_details": env_dict,
                    "source": source_label
                }
                analysis_record = ShootingAnalysis(
                    project_id=project_id,
                    analysis_status="completed",
                    target_summary=f"{subject_type} ({subject_name}, 점유율 {int(occupancy*100)}% {size_status})",
                    environment_summary=f"{env_type} · {lighting}",
                    recommended_composition=rec_name,
                    target_coordinates=coords_data,
                    composition_score=float(frame_score),
                    guide_message=guide_message,
                    representative_image_path=None,
                    created_at=datetime.utcnow()
                )
                db.add(analysis_record)
                db.commit()
                db.refresh(analysis_record)
                saved_analysis_id = analysis_record.analysis_id
            except Exception:
                db.rollback()

        return AnalyzeResponse(
            project_id=project_id,
            frame_score=frame_score,
            is_ready=is_ready,
            guide_direction=guide_direction,
            offset_x=offset_x,
            offset_y=offset_y,
            guide_message=guide_message,
            subject=f"{subject_name} ({subject_type})",
            subject_details=subject_dict,
            environment_details=env_dict,
            recommended_composition=rec_name,
            recommendation_reason=rec_reason,
            target_position={"target_x": target_x, "target_y": target_y},
            is_aligned=is_aligned,
            analysis_id=saved_analysis_id,
            shooting_number=shooting_number or 1,
            user_id=effective_user_id,
            source=source_label,
            walking_guide=walking_guide,
            shooting_guide=shooting_guide,
            context_info=context_info,
            reference_case_study=reference_case,
            recommended_technique=recommended_technique,
            is_personalized=is_personalized,
            personalized_reason=personalized_reason or fallback_reason
        )

ai_service = AIService()
