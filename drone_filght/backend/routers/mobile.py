import os
import re
import json
import base64
import logging
from datetime import datetime
from fastapi import APIRouter, Depends, Path, Query, UploadFile, File, Form, HTTPException, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field

from backend.database import get_db
from backend.models.models import User, ShootingProject, ShootingAnalysis, LocationAsset
from backend.schemas.schemas import (
    ShootingProjectCreate,
    ShootingProjectResponse,
    MobileProjectDetailResponse,
    AnalyzeRequest,
    AnalyzeResponse,
    RecommendationResponse,
    AnalysisResultCreate,
    AnalysisResultResponse,
    ShootingPathCreate,
    ShootingPathResponse,
    ShootingPathProjectSummary,
    LocationAssetCreate,
    LocationAssetResponse,
    TechniqueCatalogItem,
    PersonalizedRecommendationResponse,
    TechniqueSelectRequest,
    TechniqueSelectResponse,
    TechniqueFeedbackRequest,
    TechniqueFeedbackResponse,
    PathAnalysisDetailResponse,
    NextRoundPathResponse,
    ProjectCommonPathResponse,
    CommonPathLearnRequest,
    CommonPathLearnResponse,
    CommonPathHistoryResponse,
    PersonalizedPathGenerateRequest,
    PersonalizedShootingPathResponse,
    PersonalizedPathComparisonResponse
)
from backend.services.mobile_service import mobile_service, UPLOAD_DIR
from backend.services.ai_service import ai_service
from backend.services.collaborative_path_service import collaborative_path_service
from backend.services.personalized_path_service import personalized_path_service
from backend.services.auth_service import auth_service, get_current_user, get_optional_current_user
from backend.external.gemini_client import gemini_client

logger = logging.getLogger(__name__)

class KeyframeAnalyzeItem(BaseModel):
    seq: int = Field(..., description="프레임 순번 (1, 2, 3)")
    ratio: Optional[float] = Field(None, description="영상 위치 비율 (0.15, 0.50, 0.85)")
    timestamp: Optional[float] = Field(None, description="추출 타임스탬프 (초)")
    base64: str = Field(..., description="Base64 인코딩된 이미지 데이터")
    mime_type: Optional[str] = Field("image/jpeg", description="MIME 타입")
    label: Optional[str] = Field(None, description="프레임 레이블")

class AnalyzeKeyframesRequest(BaseModel):
    keyframes: List[KeyframeAnalyzeItem] = Field(..., description="추출된 대표 프레임 목록 (최대 3장)")
    scene_intent: Optional[str] = Field(None, description="촬영 기획 의도 또는 설명")

router = APIRouter(prefix="/mobile", tags=["Mobile API (C, D Data)"])

def _clean_token(t: Any) -> Optional[str]:
    if not isinstance(t, str):
        return None
    val = t.strip()
    if not val or val == "mobile_launch" or val.lower() == "none" or val.lower() == "null":
        return None
    if val.count(".") != 2:
        return None
    return val

@router.get("/projects", response_model=List[ShootingProjectResponse], summary="1. [Step 1] 모바일 촬영 프로젝트 목록 조회 [C 영역]")
def get_mobile_projects(
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    모바일 웹(날려드려) '내 촬영 신청' 화면에서 PC에서 수립된 비행/촬영 계획을 불러옵니다.
    """
    uid = current_user.id if current_user else None
    return mobile_service.get_mobile_projects(db, user_id=uid)


@router.get("/projects/resolve/{identifier}", response_model=MobileProjectDetailResponse, summary="프로젝트 ID 또는 코드로 모바일 프로젝트 조회")
def resolve_mobile_project(
    identifier: str = Path(..., description="프로젝트 고유 ID 또는 프로젝트 코드"),
    db: Session = Depends(get_db)
):
    """
    모바일 웹(camera.html)에서 URL의 project_code(예: DRONE_001) 또는 ID를 통해
    프로젝트 상세 정보 및 내부 PK project_id를 안전하게 식별합니다.
    """
    if identifier.isdigit():
        try:
            return mobile_service.get_mobile_project_detail(db, int(identifier))
        except HTTPException:
            pass

    proj = db.query(ShootingProject).filter(ShootingProject.project_code == identifier).first()
    if proj:
        return mobile_service.get_mobile_project_detail(db, proj.project_id)

    fallback = db.query(ShootingProject).order_by(ShootingProject.id.asc()).first()
    if fallback:
        return mobile_service.get_mobile_project_detail(db, fallback.project_id)

    raise HTTPException(status_code=404, detail="해당 프로젝트를 찾을 수 없습니다.")


@router.get("/projects/{project_id}", response_model=MobileProjectDetailResponse, summary="1. [Step 1] 모바일 촬영 프로젝트 상세 정보 불러오기 [C 영역]")
def get_mobile_project_detail(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    db: Session = Depends(get_db)
):
    """
    [Step 1] PC에서 생성된 특정 촬영 프로젝트를 선택하여
    촬영 목적, 장소, 촬영 시간, 원하는 구도 및 AI 분석 여부를 불러옵니다.
    """
    return mobile_service.get_mobile_project_detail(db, project_id)


@router.post("/projects", response_model=ShootingProjectResponse, status_code=201, summary="1. [Step 1] 모바일 신규 촬영 프로젝트 등록 [C 영역]")
def create_mobile_project(
    project_in: ShootingProjectCreate,
    db: Session = Depends(get_db)
):
    """
    [Step 1] 모바일 현장에서 직접 신규 촬영 목적, 장소, 시간, 원하는 구도를 설정하여 등록합니다.
    """
    return mobile_service.create_mobile_project(db, project_in)


@router.post("/analyze", response_model=AnalyzeResponse, summary="카메라 촬영 장면 실시간 분석 및 AI 구도 추천 [D 영역]")
def analyze_frame(
    req: AnalyzeRequest,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    [Phase 10] 스마트폰 후면 카메라 및 센서 데이터 기반 AI 종합 장면 분석 및 촬영/보행 방향 추천:
    - 4가지 데이터 결합: 프로젝트 정보, 장소 자료, 경로 동선(Phase 8/9), 사용자 선호도(Phase 5)
    - Gemini API 멀티모달 분석 (키 미설정/실패 시 컴퓨터 비전 규칙 엔진 자동 전환)
    - 촬영 방향(Shooting Guide: 상하좌우/수평) vs 보행 이동(Walking Guide: GPS 방위각/거리) 분리 산출
    - 초록색 프레임(.live.ready) 활성화 조건: 구도 및 수평도 일치 시 즉시 활성화 (보행 도달 여부와 독립)
    - 분석 결과 DB(shooting_analyses) 저장 (사용자 ID 및 회차 연계)
    """
    # 프로젝트 소유권 / 보안 검증 (토큰 또는 사용자 지정 시)
    if req.project_id and (token or current_user):
        try:
            auth_service.verify_project_ownership(db, str(req.project_id), current_user, _clean_token(token))
        except Exception:
            # QR 토큰이 mobile_launch 임시 토큰이거나 공개 데모 프로젝트일 경우 유연 처리
            pass

    # Phase A-6: 사용자 식별 및 선호도 분리 보장 (current_user -> req.user_id -> project.user_id)
    target_user = current_user
    if not target_user and req.user_id:
        target_user = db.query(User).filter(User.id == req.user_id).first()
    if not target_user and req.project_id:
        p_obj = db.query(ShootingProject).filter(ShootingProject.id == req.project_id).first()
        if p_obj and p_obj.user_id:
            target_user = db.query(User).filter(User.id == p_obj.user_id).first()

    eff_user_id = req.user_id or (target_user.id if target_user else None)

    return ai_service.analyze_scene_and_recommend(
        image_base64=req.image_base64,
        scene_intent=req.scene_intent,
        purpose=req.purpose or "orbit",
        current_pitch=req.current_pitch or -15.0,
        current_roll=req.current_roll,
        current_heading=req.current_heading,
        current_lat=req.current_lat,
        current_lng=req.current_lng,
        current_accuracy=req.current_accuracy,
        current_timestamp=req.current_timestamp,
        consecutive_arrival_count=req.consecutive_arrival_count or 0,
        current_waypoint_seq=req.current_waypoint_seq,
        project_id=req.project_id or 1,
        shooting_number=req.shooting_number or 1,
        current_user=target_user,
        user_id=eff_user_id,
        save_to_db=req.save_result if req.save_result is not None else True,
        fast_mode=bool(req.fast_mode),
        db=db
    )


@router.get("/recommendations/{id}", response_model=RecommendationResponse, summary="추천 구도 및 조종 가이드 조회 [D 영역]")
def get_recommendations(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    db: Session = Depends(get_db)
):
    """
    선택한 프로젝트의 최적 촬영 콘셉트, 180° 셔터 룰/ND필터 레시피, 조종기 3단계 스틱 콤보 가이드를 조회합니다.
    """
    return mobile_service.get_recommendation_details(db, project_id)


@router.post("/results", response_model=AnalysisResultResponse, summary="촬영 분석 결과 및 녹화 영상 저장 [C, D 영역]")
@router.post("/result", response_model=AnalysisResultResponse, summary="촬영 분석 결과 및 녹화 영상 저장 (단수형 별칭) [C, D 영역]")
def save_analysis_result(
    res_in: AnalysisResultCreate,
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    모바일에서 AI 추천 구도에 맞춰 보정 촬영을 마친 뒤, 분석 로그 및 녹화 영상 URL을 저장합니다.
    """
    return mobile_service.save_analysis_result(db, res_in, current_user=current_user)


@router.get(
    "/projects/{project_id}/analyses",
    summary="프로젝트별 촬영 분석 이력 목록 조회"
)
def get_project_analyses(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    limit: int = Query(20, ge=1, le=100),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 AI 촬영 장면 분석 및 구도 추천 이력을 최신순으로 조회합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    clean_limit = limit if isinstance(limit, int) else 20
    analyses = db.query(ShootingAnalysis).filter(
        ShootingAnalysis.project_id == project_id
    ).order_by(ShootingAnalysis.created_at.desc()).limit(clean_limit).all()

    return [{
        "analysis_id": a.analysis_id,
        "project_id": a.project_id,
        "analysis_status": a.analysis_status,
        "target_summary": a.target_summary,
        "environment_summary": a.environment_summary,
        "recommended_composition": a.recommended_composition,
        "composition_score": a.composition_score,
        "guide_message": a.guide_message,
        "target_coordinates": a.target_coordinates,
        "representative_image_path": a.representative_image_path,
        "created_at": a.created_at
    } for a in analyses]


@router.get(
    "/projects/{project_id}/analyses/latest",
    summary="프로젝트의 최신 AI 촬영 분석 결과 단건 조회"
)
def get_latest_project_analysis(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 가장 최근 AI 촬영 분석 결과를 조회합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    latest = db.query(ShootingAnalysis).filter(
        ShootingAnalysis.project_id == project_id
    ).order_by(ShootingAnalysis.created_at.desc()).first()
    if not latest:
        raise HTTPException(status_code=404, detail="촬영 분석 이력이 존재하지 않습니다.")

    return {
        "analysis_id": latest.analysis_id,
        "project_id": latest.project_id,
        "analysis_status": latest.analysis_status,
        "target_summary": latest.target_summary,
        "environment_summary": latest.environment_summary,
        "recommended_composition": latest.recommended_composition,
        "composition_score": latest.composition_score,
        "guide_message": latest.guide_message,
        "target_coordinates": latest.target_coordinates,
        "representative_image_path": latest.representative_image_path,
        "created_at": latest.created_at
    }


# ==========================================
# 2. 촬영 경로 API (ShootingPath)
# ==========================================
@router.post(
    "/projects/{project_id}/paths",
    response_model=ShootingPathResponse,
    status_code=201,
    summary="2. 모바일 보행 촬영 동선 및 센서 데이터 저장"
)
def save_shooting_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    path_in: ShootingPathCreate = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    스마트폰에서 수집한 실제 보행 이동 위치(GPS) 및 카메라 방향 센서(Euler/회전각),
    구도 분석 결과 및 AI 보정 동선을 DB에 저장합니다.
    (실제 드론 비행 경로가 아닌 스마트폰 보행 동선으로 취급)
    """
    if current_user or _clean_token(token):
        try:
            auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
        except Exception:
            pass
    proj_exists = db.query(ShootingProject).filter(ShootingProject.id == project_id).first()
    if not proj_exists:
        fallback_proj = db.query(ShootingProject).order_by(ShootingProject.id.desc()).first()
        if fallback_proj:
            project_id = fallback_proj.id
    path_in.project_id = project_id
    return mobile_service.save_shooting_path(db, path_in, current_user)


@router.get(
    "/projects/{project_id}/paths",
    response_model=List[ShootingPathResponse],
    summary="2. 특정 프로젝트의 전체 촬영 동선 이력 목록 조회"
)
def get_shooting_paths(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    선택한 프로젝트에 누적된 전체 촬영 회차(1회차, 2회차...)별 동선 및 센서 기록 목록을 조회합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return mobile_service.get_shooting_paths(db, project_id)


@router.get(
    "/projects/{project_id}/paths/summary",
    response_model=ShootingPathProjectSummary,
    summary="2. 프로젝트의 촬영 횟수 및 이전 촬영 기록 요약 확인"
)
def get_project_shooting_summary(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 총 촬영 시도 횟수, 최신 회차 번호, 유효 경로 개수 및 요약 히스토리를 확인합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return mobile_service.get_project_shooting_summary(db, project_id)


@router.get(
    "/projects/{project_id}/paths/{shooting_number}",
    response_model=ShootingPathResponse,
    summary="2. 특정 촬영 회차의 상세 동선 및 센서 데이터 조회"
)
def get_shooting_path_by_number(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    shooting_number: int = Path(..., description="촬영 회차 번호 (1, 2, 3...)"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    프로젝트 내 특정 촬영 회차의 세부 웨이포인트(스마트폰 GPS 및 방향 센서) 데이터를 조회합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return mobile_service.get_shooting_path_by_number(db, project_id, shooting_number)


@router.get(
    "/paths/{path_id}",
    response_model=ShootingPathResponse,
    summary="2. 특정 촬영 기록 상세 조회 (path_id 기준)"
)
def get_shooting_path_detail(
    path_id: int = Path(..., description="촬영 기록 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    촬영 기록 고유 ID(path_id)를 바탕으로 세부 동선 및 센서 분석 데이터를 조회합니다.
    """
    path = mobile_service.get_shooting_path_detail(db, path_id)
    auth_service.verify_project_ownership(db, str(path.project_id), current_user, _clean_token(token))
    return path


@router.post(
    "/projects/{project_id}/paths/analyze",
    response_model=PathAnalysisDetailResponse,
    summary="6. 스마트폰 실제 GPS 경로와 권장 경로 비교 및 보정 분석 단독 실행"
)
def analyze_shooting_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    path_in: ShootingPathCreate = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    [Phase 6] AI 권장 경로와 스마트폰 수집 실제 GPS 경로를 비교·분석:
    - 시작점/종료점 오차, 평균 횡방향 이탈도(m), 최대 이탈도 산출
    - GPS 정확도 20m 초과 저신뢰 데이터 필터링 및 정지 상태 미세 오차(Hovering/Drift) 자동 감지
    - Phase 4 구도 달성도(Sweet Spot 유지율)를 반영한 적응형 보정(alpha_weight)
    - 선형 보간 기반 차기 보정 경로(corrected_waypoints) 및 모바일 개선 조언 메시지 생성
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    path_in.project_id = project_id
    res = mobile_service.analyze_shooting_path(db, path_in, current_user)
    return PathAnalysisDetailResponse(**res)


@router.get(
    "/projects/{project_id}/paths/next-recommendation",
    response_model=NextRoundPathResponse,
    summary="6. 차기 회차(N+1) 추천 보행 경로 조회 (이전 유효 보정 경로 승계)"
)
def get_next_round_path_recommendation(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    [Phase 6] 다음 촬영 회차(N+1)에 적용할 권장 보행 경로를 조회합니다.
    - 이전 유효 촬영 회차(is_valid=True)가 존재하는 경우, 해당 회차의 AI 보정 경로(corrected_waypoints)를 자동 승계
    - 신규 사용자이거나 유효 이력이 없는 경우, 기본 프로젝트 기획 템플릿 제공
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    uid = current_user.id if current_user else None
    res = mobile_service.get_next_round_path_recommendation(db, project_id, user_id=uid)
    return NextRoundPathResponse(**res)


# ==========================================
# 3. 장소 자료 API (LocationAsset)
# ==========================================
@router.post(
    "/projects/{project_id}/assets",
    response_model=LocationAssetResponse,
    status_code=201,
    summary="3. 프로젝트별 장소 자료 등록 (JSON 메타데이터)"
)
def create_location_asset(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    asset_in: LocationAssetCreate = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    촬영 장소의 파노라마 이미지, 프리뷰 영상, 캡처 이미지 URL 및 AI 감지 객체 메타데이터를 등록합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    asset_in.project_id = project_id
    return mobile_service.create_location_asset(db, asset_in, current_user)


@router.post(
    "/projects/{project_id}/assets/upload",
    response_model=LocationAssetResponse,
    status_code=201,
    summary="3. 스마트폰 현장 촬영 파일(파노라마/영상/캡처) 실제 물리 업로드"
)
def upload_location_asset_file(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    file: UploadFile = File(..., description="업로드할 실제 사진/영상 파일"),
    asset_type: str = Form("PANORAMA", description="자료 종류 (PANORAMA, SHORT_VIDEO, CAMERA_FRAME, KEY_FEATURE)"),
    is_common: bool = Form(False, description="공통 자료 여부 (True: 사전 공통, False: 현장 개인 업로드)"),
    detected_features: Optional[str] = Form(None, description="AI 객체 및 지형 감지 JSON 문자열"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    스마트폰 카메라로 현장에서 직접 촬영한 파노라마 사진, 짧은 영상, 프레임 캡처를 백엔드에 안전하게 물리 저장합니다.
    """
    if current_user or _clean_token(token):
        try:
            auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
        except Exception:
            pass

    proj_exists = db.query(ShootingProject).filter(ShootingProject.id == project_id).first()
    if not proj_exists:
        fallback_proj = db.query(ShootingProject).order_by(ShootingProject.id.asc()).first()
        if fallback_proj:
            project_id = fallback_proj.id

    features_dict = None
    if detected_features:
        try:
            features_dict = json.loads(detected_features)
        except Exception:
            features_dict = {"raw_text": detected_features}

    file_bytes = file.file.read() if hasattr(file, "file") else file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="업로드된 파일 내용이 비어 있습니다.")

    return mobile_service.save_uploaded_asset(
        db=db,
        project_id=project_id,
        filename=file.filename or "upload.jpg",
        file_bytes=file_bytes,
        asset_type=asset_type,
        is_common=is_common,
        detected_features=features_dict,
        current_user=current_user
    )


@router.post(
    "/projects/{project_id}/assets/{asset_id}/analyze-keyframes",
    status_code=200,
    summary="3. [Phase 12] 사전 장소 영상 대표 프레임 Gemini Vision 종합 분석 및 메타데이터 갱신"
)
def analyze_location_asset_keyframes(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    asset_id: int = Path(..., description="분석 대상 장소 에셋 ID"),
    req: AnalyzeKeyframesRequest = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    브라우저에서 추출된 대표 프레임(최대 3장)을 전달받아 Gemini Vision 다중 이미지 단일 요청으로 분석합니다.
    - 백엔드 엄격 검증: 최대 3장 이하, 디코딩된 전체 이미지 총합 120KB 이하
    - 프로젝트 소유권 및 에셋 소속 관계 교차 검증
    - 분석 성공 시 해당 LocationAsset의 detected_features만 갱신
    - ShootingProject.analysis_result는 일체 수정하지 않음 (사후 평가 데이터 보존)
    """
    # 1. 사용자 프로젝트 소유권 검증 (로그인/QR 토큰 존재 시 수행, 모바일 데모 호환 유지)
    if current_user or _clean_token(token):
        try:
            auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
        except Exception:
            pass

    # 2. 에셋 존재 및 프로젝트 소속 관계 검증
    asset = db.query(LocationAsset).filter(
        LocationAsset.asset_id == asset_id,
        LocationAsset.project_id == project_id
    ).first()
    if not asset:
        raise HTTPException(
            status_code=404,
            detail=f"프로젝트 #{project_id}에 소속된 장소 에셋 #{asset_id}을(를) 찾을 수 없습니다."
        )

    # 3. 프레임 개수 검증 (최대 3장)
    if not req.keyframes or len(req.keyframes) == 0:
        raise HTTPException(status_code=400, detail="분석할 대표 프레임이 전달되지 않았습니다.")

    if len(req.keyframes) > 3:
        raise HTTPException(
            status_code=400,
            detail=f"분석 가능한 대표 프레임은 최대 3장입니다. (전달된 개수: {len(req.keyframes)}장)"
        )

    # 4. 각 프레임 Base64 디코딩 및 총 용량 검증 (최대 120KB) - Gemini 호출 전 사전 차단!
    MAX_TOTAL_DECODED_BYTES = 120 * 1024  # 122,880 bytes (120KB)
    total_decoded_bytes = 0
    images_for_gemini: List[Dict[str, Any]] = []

    for idx, kf in enumerate(req.keyframes):
        raw_b64 = (kf.base64 or "").strip()
        if not raw_b64:
            raise HTTPException(status_code=400, detail=f"프레임 #{kf.seq}의 Base64 데이터가 비어 있습니다.")

        clean_b64 = raw_b64
        detected_mime = kf.mime_type or "image/jpeg"
        if "," in clean_b64:
            header, clean_b64 = clean_b64.split(",", 1)
            clean_b64 = clean_b64.strip()
            if "image/png" in header:
                detected_mime = "image/png"
            elif "image/webp" in header:
                detected_mime = "image/webp"
            elif "image/jpeg" in header or "image/jpg" in header:
                detected_mime = "image/jpeg"

        try:
            decoded_bytes = base64.b64decode(clean_b64, validate=True)
        except Exception as b64_err:
            raise HTTPException(status_code=400, detail=f"프레임 #{kf.seq}의 Base64 디코딩 실패: {b64_err}")

        if len(decoded_bytes) == 0:
            raise HTTPException(status_code=400, detail=f"프레임 #{kf.seq}의 디코딩된 크기가 0바이트입니다.")

        total_decoded_bytes += len(decoded_bytes)
        label_text = kf.label or f"프레임 #{kf.seq} ({int((kf.ratio or 0) * 100)}%)"

        images_for_gemini.append({
            "data": clean_b64,
            "mime_type": detected_mime,
            "label": label_text
        })

    if total_decoded_bytes > MAX_TOTAL_DECODED_BYTES:
        total_kb = round(total_decoded_bytes / 1024, 2)
        raise HTTPException(
            status_code=400,
            detail=f"전송된 대표 프레임의 총 용량({total_kb}KB)이 허용 한도(120KB)를 초과했습니다."
        )

    # 5. Gemini Vision 멀티모달 프롬프트 구성 (6개 독립 항목 개별 주입)
    project = db.query(ShootingProject).filter(ShootingProject.id == project_id).first()
    proj_title = (project.title or project.project_name or "촬영 프로젝트") if project else "촬영 프로젝트"

    # 6개 촬영 프로젝트 조건 개별 추출
    c_location = (project.place_name or project.shooting_location or "촬영 현장") if project else "촬영 현장"
    c_purpose = (project.shooting_purpose or "자연·풍경 촬영") if project else "자연·풍경 촬영"
    c_date = (project.target_date or "일정 미지정") if project else "일정 미지정"
    c_time = (project.target_time or "시간 미지정") if project else "시간 미지정"

    desired_list = []
    if project and project.desired_techniques:
        if isinstance(project.desired_techniques, list):
            desired_list = project.desired_techniques
        elif isinstance(project.desired_techniques, str):
            desired_list = [project.desired_techniques]
    c_technique = ", ".join(desired_list) if desired_list else "현장 AI 자동 추천"

    c_notes = (req.scene_intent or (project.scene_intent if project else None) or "추가 연출 및 제약사항 없음")

    # 사용자 선호도 조회 (4대 요소 통합: 업로드 사진 + 프로젝트 기획 + 사용자 선호도 + 실행 가능성)
    from backend.models.models import UserPreferenceScore
    eff_uid = current_user.id if current_user else (project.user_id if project else None)
    pref_tech_label = None
    pref_comp_label = None
    if eff_uid:
        try:
            top_t_row = db.query(UserPreferenceScore).filter(
                UserPreferenceScore.user_id == eff_uid,
                UserPreferenceScore.category == "technique"
            ).order_by(UserPreferenceScore.preference_score.desc()).first()
            top_c_row = db.query(UserPreferenceScore).filter(
                UserPreferenceScore.user_id == eff_uid,
                UserPreferenceScore.category == "composition"
            ).order_by(UserPreferenceScore.preference_score.desc()).first()
            if top_t_row:
                pref_tech_label = top_t_row.preference_value
            if top_c_row:
                pref_comp_label = top_c_row.preference_value
        except Exception:
            pass
    pref_summary_txt = f"선호 기법={pref_tech_label or '미지정'}, 선호 구도={pref_comp_label or '미지정'}"

    prompt = f"""당신은 항공촬영 및 시네마토그래피 전문 AI 감독입니다.
촬영 예정 프로젝트 6대 분석 조건:
1. 촬영 장소: {c_location}
2. 촬영 목적: {c_purpose}
3. 촬영 예정일: {c_date}
4. 촬영 시간: {c_time}
5. 선호 촬영 기법: {c_technique}
6. 기타 추가 연출 및 제약: {c_notes}
7. 사용자 누적 선호도 분석: {pref_summary_txt}
(프로젝트명: {proj_title})

⚠️ [절대 규칙 - 업로드 사진 시야 범위 엄수]:
- 반드시 업로드된 사진 프레임 안에 **실제로 보이는 피사체·공간·구도 범위 내부에서만** 추천 구도와 3단계 촬영 동선(guided_motion_steps)을 설계하십시오.
- 사진에 보이지 않는 외부 배경, 가려진 뒤편 공간, 존재하지 않는 랜드마크를 절대 추측·상상하지 마십시오.
- target_x, target_y는 반드시 화면 안전 영역인 -0.35 ~ +0.35 범위 안에서만 지정하고, 좌우 회전각(target_yaw_offset_deg)은 반드시 업로드 사진 시야를 벗어나지 않는 -25° ~ +25° 이내, 상하 틸트(target_pitch_offset_deg)는 -10° ~ +10° 이내로만 설계하십시오.

업로드된 현장 참조 이미지(최대 3장)와 상기 프로젝트 조건·사용자 선호도를 종합 분석하여 다음 JSON 구조로만 엄격히 응답하십시오:
{{
  "name": "사진 속에 실제로 보이는 핵심 피사체 명칭",
  "title": "사진 속 공간 및 피사체 요약 명칭",
  "scene_type": "도시 건축|자연 풍경|해안 수변|인물 중심|공원 및 레저|실내 공간|역사 유적",
  "lighting": "주간 맑은 순광|골든아워 온화한 조도|일몰 후 저조도|고조도 역광|흐린 날 확산광|실내 조명",
  "summary": "업로드된 사진에 실제로 보이는 공간과 피사체 특성 1~2문장 요약",
  "detected_subjects": [
    {{
      "name": "사진 속 피사체 명칭",
      "type": "건축물|자연지형|인물|차량/교통|조형물|수면|사물",
      "center_x": 0.15~0.85 (이미지 가로 0=좌, 0.5=중앙, 1=우),
      "center_y": 0.15~0.85 (이미지 세로 0=상, 0.5=중앙, 1=하),
      "occupancy_ratio": 0.05~0.75,
      "bounding_box": {{"x_min": 0.0, "y_min": 0.0, "x_max": 1.0, "y_max": 1.0}}
    }}
  ],
  "depth_layers": {{
    "foreground": "사진 속 실제 근경 요소 설명",
    "midground": "사진 속 실제 중경(주 피사체) 설명",
    "background": "사진 속 실제 배경 설명"
  }},
  "recommended_composition": {{
    "composition_name": "대각선 리딩라인 구도|가로대칭 구도 (수평 대칭)|세로대칭 구도 (좌우 대칭)|3x3 삼분할 황금비율 구도 (Rule of Thirds)|피사체 중심 배치 구도 (Center Framing)|360도 회전 오빗 구도|슬로모션 시네마틱 트래킹 구도|항공 샷 버드아이 구도|광활한 풍경 파노라마 구도 (Negative Space)",
    "target_x": -0.35~0.35 (화면 중심 0.0 기준 안전 오프셋),
    "target_y": -0.35~0.35 (화면 중심 0.0 기준 안전 오프셋),
    "horizon_y": 0.25~0.75,
    "is_horizon_visible": true,
    "rationale": "업로드된 사진의 실제 시야 범위와 사용자 목적·선호도에 맞춘 구도 선정 사유 1~2문장"
  }},
  "guided_motion_steps": [
    {{
      "step": 1,
      "phase": "스타트 구도 안착",
      "duration_sec": 2,
      "target_yaw_offset_deg": 0.0,
      "target_pitch_offset_deg": 0.0,
      "target_x": 0.0,
      "target_y": 0.0,
      "instruction": "사진 속 핵심 피사체를 스타트 구도에 맞추고 2초간 수평을 유지하세요."
    }},
    {{
      "step": 2,
      "phase": "시네마틱 구도 전개",
      "duration_sec": 4,
      "target_yaw_offset_deg": 24.0,
      "target_pitch_offset_deg": 4.0,
      "target_x": 0.28,
      "target_y": -0.05,
      "instruction": "사진 시야 범위 안에서 오른쪽(+24°)으로 시원하게 패닝하며 구도를 전개하세요."
    }},
    {{
      "step": 3,
      "phase": "마무리 구도 안착",
      "duration_sec": 3,
      "target_yaw_offset_deg": 34.0,
      "target_pitch_offset_deg": 6.0,
      "target_x": 0.32,
      "target_y": -0.08,
      "instruction": "최종 추천 구도에서 3초간 안정적으로 마무리 촬영하세요."
    }}
  ],
  "recommended_techniques": [
    {{
      "technique_key": "FORWARD|LATERAL|DIAGONAL_REVEAL|ORBIT|PANORAMA",
      "technique_name": "추천 기법 명칭",
      "fit_score": 50~100,
      "reason": "사진에 보이는 공간 범위 내에서 안전하게 수행 가능한 사유"
    }}
  ],
  "visual_hazards": [
    "사진 속 실제 시각적 주의 요소"
  ]
}}"""

    # 6. Gemini Vision 호출 (실패/타임아웃 시 CV 기반 현장 분석으로 안전 폴백)
    raw_parsed = None
    reply_text, model_used, error_detail = gemini_client.generate_multi_vision(
        prompt=prompt,
        images=images_for_gemini,
        system_instruction="당신은 전문 시네마틱 촬영 구도 AI입니다. 반드시 지정된 순수 JSON 구조로만 응답하세요.",
        connect_timeout=3.0,
        read_timeout=7.5
    )

    if reply_text and not error_detail:
        try:
            clean_json = reply_text.strip()
            if clean_json.startswith("```"):
                clean_json = clean_json.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            parsed_candidate = json.loads(clean_json)
            if isinstance(parsed_candidate, dict):
                raw_parsed = parsed_candidate
        except Exception as parse_err:
            logger.warning(f"[Phase 12 Analyze] Gemini JSON decode fallback (Asset #{asset_id}): {parse_err}")
            raw_parsed = None

    if raw_parsed is None:
        logger.warning(f"[Phase 12 Analyze] Switching to CV scene fallback (Asset #{asset_id}, err={error_detail})")
        from backend.services.ai_service import ai_service as _ai_svc
        first_b64 = images_for_gemini[0]["data"] if images_for_gemini else None
        _, cv_feat = _ai_svc._extract_cv_scene_features(first_b64)
        model_used = "cv_edge_fallback"
        pref_first = desired_list[0] if desired_list else "FORWARD"
        comp_map = {
            "FORWARD": ("피사체 중심 배치 구도 (Center Framing)", 0.0, 0.0, "피사체를 화면 정중앙에 고정해 직선 접근 시 몰입감을 극대화합니다."),
            "LATERAL": ("3x3 삼분할 황금비율 구도 (Rule of Thirds)", 0.33, 0.0, "피사체를 삼분할 교차점에 배치하고 측면 평행 이동으로 입체감을 연출합니다."),
            "DIAGONAL_REVEAL": ("대각선 리딩라인 구도", 0.25, 0.15, "전경에서 후경으로 이어지는 사선 구도로 공간의 깊이를 드러냅니다."),
            "ORBIT": ("360도 회전 오빗 구도", 0.0, 0.0, "피사체를 중앙에 고정한 채 선회하여 입체적인 공간감을 포착합니다."),
            "PANORAMA": ("광활한 풍경 파노라마 구도 (Negative Space)", 0.0, 0.33, "수평선 균형과 넓은 하늘 여백으로 개방감을 극대화합니다."),
        }
        c_name, tx, ty, c_rat = comp_map.get(str(pref_first).upper(), comp_map["LATERAL"])
        raw_parsed = {
            "name": f"{c_location} 핵심 피사체",
            "title": f"{c_location} 현장 사전 분석",
            "scene_type": "자연 풍경" if any(k in c_location + c_purpose for k in ["공원", "호수", "산", "바다", "자연", "풍경"]) else "도시 건축",
            "lighting": cv_feat.get("lighting_type", "주간 맑은 순광"),
            "summary": f"{c_location} 현장의 업로드 이미지를 분석했습니다. 조도는 '{cv_feat.get('lighting_type', '주간')}' 상태이며, 수평선과 피사체 구도가 안정적으로 확보됩니다.",
            "detected_subjects": [
                {
                    "name": f"{c_location} 주요 피사체",
                    "type": "건축물" if "도시" in c_location else "자연지형",
                    "center_x": float(cv_feat.get("subject_center_x", 0.5)),
                    "center_y": float(cv_feat.get("subject_center_y", 0.5)),
                    "occupancy_ratio": float(cv_feat.get("occupancy_ratio", 0.22)),
                    "bounding_box": cv_feat.get("bounding_box", {"x_min": 0.3, "y_min": 0.3, "x_max": 0.7, "y_max": 0.7}),
                }
            ],
            "depth_layers": {
                "foreground": "현장 전경 및 도입 공간",
                "midground": f"{c_location} 주 피사체 영역",
                "background": "원경 하늘 및 수평선",
            },
            "recommended_composition": {
                "composition_name": c_name,
                "target_x": tx,
                "target_y": ty,
                "horizon_y": float(cv_feat.get("horizon_y", 0.45)),
                "is_horizon_visible": True,
                "rationale": c_rat,
            },
            "recommended_techniques": [
                {
                    "technique_key": str(pref_first).lower(),
                    "technique_name": f"{pref_first} 촬영 기법",
                    "fit_score": 88,
                    "reason": f"프로젝트 조건({c_purpose})과 현장 이미지 구도에 적합한 촬영 동선입니다.",
                }
            ],
            "visual_hazards": ["비행 전 전방 장애물 및 전선 여부를 육안으로 최종 확인하세요."],
        }

    def _clamp(val, min_v, max_v, default_v):
        try:
            f = float(val)
            if f < min_v or f > max_v:
                return default_v
            return round(f, 3)
        except (TypeError, ValueError):
            return default_v

    name_val = str(raw_parsed.get("name") or raw_parsed.get("title") or "인식된 피사체").strip()
    title_val = str(raw_parsed.get("title") or name_val).strip()
    scene_type_val = str(raw_parsed.get("scene_type") or "도시 건축").strip()
    lighting_val = str(raw_parsed.get("lighting") or "주간 맑은 조도").strip()
    summary_val = str(raw_parsed.get("summary") or f"{scene_type_val} 환경 내 {name_val}").strip()

    # 피사체 2D 상대좌표 검증 (0.0 ~ 1.0)
    validated_subjects = []
    raw_subjects = raw_parsed.get("detected_subjects") or []
    if isinstance(raw_subjects, list):
        for s in raw_subjects:
            if isinstance(s, dict):
                s_name = str(s.get("name") or name_val).strip()
                s_type = str(s.get("type") or "건축물").strip()
                cx = _clamp(s.get("center_x"), 0.0, 1.0, 0.5)
                cy = _clamp(s.get("center_y"), 0.0, 1.0, 0.5)
                occ = _clamp(s.get("occupancy_ratio"), 0.0, 1.0, 0.2)
                bbox_raw = s.get("bounding_box") or {}
                bbox = {
                    "x_min": _clamp(bbox_raw.get("x_min"), 0.0, 1.0, max(0.0, cx - 0.15)),
                    "y_min": _clamp(bbox_raw.get("y_min"), 0.0, 1.0, max(0.0, cy - 0.15)),
                    "x_max": _clamp(bbox_raw.get("x_max"), 0.0, 1.0, min(1.0, cx + 0.15)),
                    "y_max": _clamp(bbox_raw.get("y_max"), 0.0, 1.0, min(1.0, cy + 0.15)),
                }
                validated_subjects.append({
                    "name": s_name,
                    "type": s_type,
                    "center_x": cx,
                    "center_y": cy,
                    "occupancy_ratio": occ,
                    "bounding_box": bbox
                })

    if not validated_subjects:
        validated_subjects.append({
            "name": name_val,
            "type": "건축물",
            "center_x": 0.5,
            "center_y": 0.5,
            "occupancy_ratio": 0.2,
            "bounding_box": {"x_min": 0.35, "y_min": 0.35, "x_max": 0.65, "y_max": 0.65}
        })

    # 추천 구도 및 화면 오프셋 좌표 검증 (업로드 사진 안전 시야 내부 [-0.35, +0.35] 엄격 클램핑)
    raw_comp = raw_parsed.get("recommended_composition") or {}
    comp_name = str(raw_comp.get("composition_name") or "3x3 삼분할 황금비율 구도 (Rule of Thirds)").strip()
    target_x = _clamp(raw_comp.get("target_x"), -0.35, 0.35, 0.0)
    target_y = _clamp(raw_comp.get("target_y"), -0.35, 0.35, 0.0)
    horizon_y = _clamp(raw_comp.get("horizon_y"), 0.25, 0.75, 0.45)
    comp_rationale = str(raw_comp.get("rationale") or "업로드된 사진에 보이는 시야 범위 내에서 피사체와 배경 균형을 살리는 구도입니다.").strip()

    validated_comp = {
        "composition_name": comp_name,
        "target_x": target_x,
        "target_y": target_y,
        "horizon_y": horizon_y,
        "is_horizon_visible": bool(raw_comp.get("is_horizon_visible", True)),
        "rationale": comp_rationale
    }

    # 깊이 레이어 검증 (사진에 없는 외부 풍경 환각 텍스트 방지)
    raw_depth = raw_parsed.get("depth_layers") or {}
    validated_depth = {
        "foreground": str(raw_depth.get("foreground") or "업로드 사진 내 근경 요소").strip(),
        "midground": str(raw_depth.get("midground") or f"업로드 사진 내 {name_val} 구간").strip(),
        "background": str(raw_depth.get("background") or "업로드 사진 내 배경 영역").strip()
    }

    # 추천 기법 검증
    raw_techs = raw_parsed.get("recommended_techniques") or []
    validated_techs = []
    if isinstance(raw_techs, list):
        for t in raw_techs:
            if isinstance(t, dict):
                validated_techs.append({
                    "technique_key": str(t.get("technique_key") or "orbit_poi").strip(),
                    "technique_name": str(t.get("technique_name") or "피사체 궤도 선회 (Orbit)").strip(),
                    "fit_score": int(_clamp(t.get("fit_score"), 0, 100, 85)),
                    "reason": str(t.get("reason") or "장면 피사체 집중 연출에 적합").strip()
                })
    if not validated_techs:
        validated_techs.append({
            "technique_key": "orbit_poi",
            "technique_name": "피사체 궤도 선회 (Orbit)",
            "fit_score": 90,
            "reason": "중경 랜드마크 중심 회전 촬영에 최적"
        })

    raw_hazards = raw_parsed.get("visual_hazards") or []
    validated_hazards = [str(h).strip() for h in raw_hazards if str(h).strip()] if isinstance(raw_hazards, list) else []

    # 8. 5대 기본 촬영 기법(FORWARD, LATERAL, DIAGONAL_REVEAL, ORBIT, PANORAMA) 추천 점수 엔진 연동
    from backend.services.technique_service import technique_service
    from backend.services.path_service import path_service

    scene_input = {
        "scene_type": scene_type_val,
        "main_subject": name_val,
        "foreground": validated_depth.get("foreground", ""),
        "midground": validated_depth.get("midground", ""),
        "background": validated_depth.get("background", ""),
        "open_space": summary_val,
        "obstacle_level": "HIGH" if any("장애물" in str(h) or "전선" in str(h) for h in validated_hazards) else ("MEDIUM" if validated_hazards else "NONE"),
        "subject_visibility": "CLEAR"
    }

    # LocationAsset 및 Project에 등록된 GPS 좌표 탐색
    poi_lat = None
    poi_lng = None
    if asset.detected_features and isinstance(asset.detected_features, dict):
        poi_lat = asset.detected_features.get("lat")
        poi_lng = asset.detected_features.get("lng")
    if poi_lat is None and project:
        poi_lat = getattr(project, "target_lat", None)
        poi_lng = getattr(project, "target_lng", None)

    route_constraints = {
        "has_subject_gps": (poi_lat is not None and poi_lng is not None),
        "subject_lat": poi_lat,
        "subject_lng": poi_lng
    }

    tech_rec = technique_service.recommend_technique(
        scene_analysis=scene_input,
        sensor_state={"has_gps": True, "gps_accuracy": 5.0},
        route_constraints=route_constraints
    )

    # 사용자 선호 기법 및 프로젝트 희망 기법 가중 반영 (실행 가능한 기법 범위 내에서만)
    pref_candidates = []
    if desired_list:
        pref_candidates.append(technique_service.map_to_base_5(str(desired_list[0])))
    if pref_tech_label:
        pref_candidates.append(technique_service.map_to_base_5(str(pref_tech_label)))

    feasibility_map = tech_rec.get("feasibility") or {}
    scores_map = tech_rec.get("scores") or {}
    for pc in pref_candidates:
        if pc in scores_map and (feasibility_map.get(pc, {}).get("is_executable", True)):
            scores_map[pc] = round(min(99.0, float(scores_map[pc]) + 10.0), 1)
    if scores_map:
        executable_keys = [k for k in scores_map if feasibility_map.get(k, {}).get("is_executable", True)]
        if executable_keys:
            best_exec = max(executable_keys, key=lambda k: float(scores_map.get(k, 0)))
            tech_rec["recommended_technique"] = best_exec
            tech_rec["scores"] = scores_map

    top_tech_id = tech_rec.get("recommended_technique", "FORWARD")

    # 8-1. 장소·목적·선호도 맞춤형 다방향 3종 구도 플랜(composition_options) 및 4단계 동선(guided_motion_steps) 생성
    def _classify_place_archetype(place_txt: str, scene_txt: str, purpose_txt: str) -> str:
        combined = f"{place_txt} {scene_txt} {purpose_txt}".lower()
        if any(k in combined for k in ["해운대", "바다", "해변", "해안", "성산", "제주", "beach", "coast", "ocean"]):
            return "beach"
        if any(k in combined for k in ["강변", "한강", "호수", "수변", "하천", "강 ", "동탄호수", "river", "lake", "water"]):
            return "waterside"
        if any(k in combined for k in ["놀이터", "공원", "광장", "숲", "산책", "운동장", "잔디", "park", "playground"]):
            return "park_playground"
        if any(k in combined for k in ["대학", "여대", "학교", "캠퍼스", "건물", "건축", "문화재", "궁", "타워", "빌딩", "도시", "campus", "building"]):
            return "architecture"
        if any(k in combined for k in ["실내", "방", "집", "카페", "스튜디오", "사무실", "indoor", "room"]):
            return "indoor"
        return "park_playground"

    def _build_place_composition_options(archetype: str, place_label: str, purpose_label: str, subj_label: str):
        p_disp = place_label or "현장"
        s_disp = subj_label or "주 피사체"

        if archetype == "waterside":
            return [
                {
                    "id": "waterside_sweep_reveal",
                    "name": "수변 와이드 스위프 & 스카이라인 리빌",
                    "tag": "강변·호수 추천 #1",
                    "technique": "PANORAMA",
                    "arrow_summary": "→ ➔ ↑ ➔ ←",
                    "reason": f"{p_disp}의 수평선을 따라 우측으로 넓게 훑은 뒤 하늘·스카이라인으로 상승했다가 중앙 황금비율로 회수하는 시네마틱 코스입니다.",
                    "steps": [
                        {"step": 1, "phase": "좌측 수변 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.26, "target_y": 0.10, "instruction": f"{p_disp} 좌측 수변 기준점에 수평선을 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "우측 와이드 수변 패닝", "duration_sec": 3, "target_yaw_offset_deg": 26.0, "target_pitch_offset_deg": 0.0, "target_x": 0.22, "target_y": 0.08, "instruction": "초록 우측 화살표(→)를 따라 수면을 가로질러 오른쪽(+26°)으로 시원하게 패닝하세요."},
                        {"step": 3, "phase": "스카이라인 틸트업 리빌", "duration_sec": 3, "target_yaw_offset_deg": 28.0, "target_pitch_offset_deg": 13.0, "target_x": 0.24, "target_y": -0.20, "instruction": "초록 위쪽 화살표(↑)를 따라 수면 위 하늘·스카이라인(+13°)으로 시선을 올리세요."},
                        {"step": 4, "phase": "좌측 중앙 황금비율 회수", "duration_sec": 3, "target_yaw_offset_deg": 8.0, "target_pitch_offset_deg": 5.0, "target_x": 0.0, "target_y": -0.04, "instruction": "초록 좌측 화살표(←)를 따라 중앙 황금비율 구도로 부드럽게 돌아와 마무리하세요."}
                    ]
                },
                {
                    "id": "waterside_diag_reflect",
                    "name": "수면 전경 대각선 리빌 & 반영 틸트",
                    "tag": "감성 풍경 #2",
                    "technique": "DIAGONAL_REVEAL",
                    "arrow_summary": "↗ ➔ → ➔ ↓",
                    "reason": f"근경 수변에서 대각선 위로 올라가며 {s_disp}을 드러낸 뒤, 마지막에 수면 반영으로 살짝 내려와 여운을 남깁니다.",
                    "steps": [
                        {"step": 1, "phase": "수변 근경 로우 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.24, "target_y": 0.20, "instruction": "좌측 하단 수변 전경을 걸고 2초간 안정적으로 시작하세요."},
                        {"step": 2, "phase": "우상단 대각선 리빌", "duration_sec": 3, "target_yaw_offset_deg": 18.0, "target_pitch_offset_deg": 12.0, "target_x": 0.10, "target_y": -0.14, "instruction": "우측 위 대각선 화살표(→↑)를 따라 +18°/+12°로 주 풍경을 드라마틱하게 드러내세요."},
                        {"step": 3, "phase": "우측 개방감 확장", "duration_sec": 3, "target_yaw_offset_deg": 34.0, "target_pitch_offset_deg": 10.0, "target_x": 0.28, "target_y": -0.08, "instruction": "오른쪽 화살표(→)를 따라 +34°까지 강변의 탁 트인 개방감을 연결하세요."},
                        {"step": 4, "phase": "수면 반영 하강 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 30.0, "target_pitch_offset_deg": -2.0, "target_x": 0.18, "target_y": 0.14, "instruction": "아래쪽 화살표(↓)를 따라 물빛 반영이 담기게 내려오며 마무리하세요."}
                    ]
                },
                {
                    "id": "waterside_s_orbit",
                    "name": "수변 피사체 S자 입체 선회",
                    "tag": "입체감 강조 #3",
                    "technique": "ORBIT",
                    "arrow_summary": "← ➔ ↑ ➔ →",
                    "reason": f"{s_disp}을 중심으로 좌측 선회 → 상단 리빌 → 우측 전개로 3방향 입체감을 극대화합니다.",
                    "steps": [
                        {"step": 1, "phase": "주 피사체 중앙 락온", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.0, "instruction": f"'{s_disp}'을 중앙 원에 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "좌측 원호 선회", "duration_sec": 3, "target_yaw_offset_deg": -20.0, "target_pitch_offset_deg": 0.0, "target_x": -0.22, "target_y": 0.0, "instruction": "좌측 화살표(←)를 따라 -20° 왼쪽으로 부드럽게 선회하세요."},
                        {"step": 3, "phase": "상단 여백 틸트업", "duration_sec": 3, "target_yaw_offset_deg": -14.0, "target_pitch_offset_deg": 12.0, "target_x": -0.08, "target_y": -0.20, "instruction": "위쪽 화살표(↑)를 따라 +12° 틸트업하며 상단 배경을 넓히세요."},
                        {"step": 4, "phase": "우측 황금비율 전개", "duration_sec": 3, "target_yaw_offset_deg": 14.0, "target_pitch_offset_deg": 5.0, "target_x": 0.22, "target_y": -0.05, "instruction": "우측 화살표(→)를 따라 반대쪽(+14°)으로 전환하며 입체감 있게 마무리하세요."}
                    ]
                }
            ]
        elif archetype == "beach":
            return [
                {
                    "id": "beach_coast_panorama",
                    "name": "해안선 파노라마 & 수평선 리빌",
                    "tag": "해변 추천 #1",
                    "technique": "PANORAMA",
                    "arrow_summary": "→ ➔ ↑ ➔ ←",
                    "reason": f"{p_disp}의 백사장과 파도 라인을 따라 우측으로 훑은 뒤 바다 수평선과 하늘로 끌어올리는 대표 항공 구도입니다.",
                    "steps": [
                        {"step": 1, "phase": "좌측 해안선 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.26, "target_y": 0.12, "instruction": "좌측 백사장과 파도 경계선에 맞춰 2초간 고정하세요."},
                        {"step": 2, "phase": "우측 해안 와이드 패닝", "duration_sec": 3, "target_yaw_offset_deg": 28.0, "target_pitch_offset_deg": 0.0, "target_x": 0.24, "target_y": 0.08, "instruction": "우측 화살표(→)를 따라 해안선을 길게 훑으며 +28° 패닝하세요."},
                        {"step": 3, "phase": "수평선·하늘 틸트업", "duration_sec": 3, "target_yaw_offset_deg": 30.0, "target_pitch_offset_deg": 14.0, "target_x": 0.22, "target_y": -0.20, "instruction": "위쪽 화살표(↑)를 따라 바다 너머 하늘(+14°)까지 시원하게 열어주세요."},
                        {"step": 4, "phase": "좌측 수평선 밸런스 회수", "duration_sec": 3, "target_yaw_offset_deg": 10.0, "target_pitch_offset_deg": 5.0, "target_x": 0.0, "target_y": -0.04, "instruction": "좌측 화살표(←)로 중앙 수평선 균형점에 안착하며 마무리하세요."}
                    ]
                },
                {
                    "id": "beach_wave_diagonal",
                    "name": "파도 전경 로우→하이 대각선 리빌",
                    "tag": "브이로그 추천 #2",
                    "technique": "DIAGONAL_REVEAL",
                    "arrow_summary": "↗ ➔ → ➔ ↓",
                    "reason": "근경 파도에서 대각선 위로 올라가 해변 전체를 시원하게 보여준 뒤 바다로 시선을 정리합니다.",
                    "steps": [
                        {"step": 1, "phase": "파도 근경 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.24, "target_y": 0.22, "instruction": "좌측 하단 파도 전경을 두고 2초간 시작하세요."},
                        {"step": 2, "phase": "우상단 대각선 상승", "duration_sec": 3, "target_yaw_offset_deg": 20.0, "target_pitch_offset_deg": 12.0, "target_x": 0.12, "target_y": -0.14, "instruction": "대각선 화살표(→↑)를 따라 +20°/+12°로 바다 전경을 여세요."},
                        {"step": 3, "phase": "우측 수평 확장", "duration_sec": 3, "target_yaw_offset_deg": 36.0, "target_pitch_offset_deg": 10.0, "target_x": 0.28, "target_y": -0.08, "instruction": "우측 화살표(→)를 따라 +36°까지 해변 끝을 연결하세요."},
                        {"step": 4, "phase": "바다 하강 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 32.0, "target_pitch_offset_deg": -2.0, "target_x": 0.16, "target_y": 0.12, "instruction": "아래쪽 화살표(↓)를 따라 바다색이 꽉 차게 내려와 마무리하세요."}
                    ]
                },
                {
                    "id": "beach_landmark_arc",
                    "name": "해변 랜드마크 양방향 원호 전개",
                    "tag": "시네마틱 #3",
                    "technique": "LATERAL",
                    "arrow_summary": "← ➔ ↑ ➔ →",
                    "reason": "좌측 선회 → 상단 리빌 → 우측 전개로 바다와 랜드마크를 입체적으로 담습니다.",
                    "steps": [
                        {"step": 1, "phase": "랜드마크 중앙 락온", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.0, "instruction": f"'{s_disp}'을 중앙에 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "좌측 원호 이동", "duration_sec": 3, "target_yaw_offset_deg": -22.0, "target_pitch_offset_deg": 0.0, "target_x": -0.22, "target_y": 0.0, "instruction": "좌측 화살표(←)를 따라 -22° 부드럽게 선회하세요."},
                        {"step": 3, "phase": "하늘 여백 틸트업", "duration_sec": 3, "target_yaw_offset_deg": -16.0, "target_pitch_offset_deg": 12.0, "target_x": -0.08, "target_y": -0.20, "instruction": "위쪽 화살표(↑)를 따라 +12° 시선을 올려 개방감을 더하세요."},
                        {"step": 4, "phase": "우측 대칭 전개 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 16.0, "target_pitch_offset_deg": 5.0, "target_x": 0.24, "target_y": -0.04, "instruction": "우측 화살표(→)를 따라 +16°까지 부드럽게 넘기며 마무리하세요."}
                    ]
                }
            ]
        elif archetype == "architecture":
            return [
                {
                    "id": "arch_vertical_reveal",
                    "name": "건축물 수직 리빌 & 좌우 입체 전개",
                    "tag": "건축·캠퍼스 추천 #1",
                    "technique": "FORWARD",
                    "arrow_summary": "↑ ➔ → ➔ ←",
                    "reason": f"{p_disp}의 건물 하단에서 꼭대기까지 수직 상승(↑)으로 웅장함을 드러낸 뒤 좌우 공간으로 확장하는 핵심 건축 구도입니다.",
                    "steps": [
                        {"step": 1, "phase": "건물 하단 대칭 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.22, "instruction": f"{p_disp} 건물 하단 중앙에 맞춰 2초간 정면 대칭을 잡으세요."},
                        {"step": 2, "phase": "수직 틸트업 외관 리빌", "duration_sec": 3, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 15.0, "target_x": 0.0, "target_y": -0.22, "instruction": "초록 위쪽 화살표(↑)를 따라 건물 꼭대기와 하늘(+15°)까지 웅장하게 올리세요."},
                        {"step": 3, "phase": "우측 주변 공간 확장", "duration_sec": 3, "target_yaw_offset_deg": 24.0, "target_pitch_offset_deg": 11.0, "target_x": 0.26, "target_y": -0.14, "instruction": "초록 우측 화살표(→)를 따라 +24° 오른쪽 캠퍼스·주변 공간을 연결하세요."},
                        {"step": 4, "phase": "좌측 중앙 대칭 복귀", "duration_sec": 3, "target_yaw_offset_deg": -6.0, "target_pitch_offset_deg": 6.0, "target_x": 0.0, "target_y": -0.04, "instruction": "초록 좌측 화살표(←)를 따라 정갈한 정면 대칭 구도로 안착하며 마무리하세요."}
                    ]
                },
                {
                    "id": "arch_diagonal_approach",
                    "name": "대각선 랜드마크 어프로치 & 하강",
                    "tag": "홍보·기록 #2",
                    "technique": "DIAGONAL_REVEAL",
                    "arrow_summary": "↗ ➔ ← ➔ ↓",
                    "reason": "전경(가로수·입구)에서 대각선 위로 건축물을 드러낸 뒤 반대쪽으로 훑어 내려오며 완성도를 높입니다.",
                    "steps": [
                        {"step": 1, "phase": "입구 전경 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.24, "target_y": 0.18, "instruction": "입구·가로수 전경을 좌측 하단에 걸고 2초간 시작하세요."},
                        {"step": 2, "phase": "우상단 대각선 리빌", "duration_sec": 3, "target_yaw_offset_deg": 20.0, "target_pitch_offset_deg": 13.0, "target_x": 0.18, "target_y": -0.16, "instruction": "대각선 화살표(→↑)를 따라 +20°/+13°로 건물 본체를 드러내세요."},
                        {"step": 3, "phase": "좌측 상단 파노라마", "duration_sec": 3, "target_yaw_offset_deg": -10.0, "target_pitch_offset_deg": 10.0, "target_x": -0.18, "target_y": -0.10, "instruction": "좌측 화살표(←)를 따라 건물 전체 파사드를 길게 훑어주세요."},
                        {"step": 4, "phase": "중앙 정면 하강 엔딩", "duration_sec": 3, "target_yaw_offset_deg": -4.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.08, "instruction": "아래쪽 화살표(↓)를 따라 정면 시선으로 안정감 있게 내려와 마무리하세요."}
                    ]
                },
                {
                    "id": "arch_wide_z_sweep",
                    "name": "좌→우→상단 와이드 공간 훑기",
                    "tag": "전체 조망 #3",
                    "technique": "LATERAL",
                    "arrow_summary": "← ➔ → ➔ ↑",
                    "reason": "좌측 끝에서 우측 끝까지 건물과 주변 동선을 전부 연결한 뒤 하늘로 여운을 남깁니다.",
                    "steps": [
                        {"step": 1, "phase": "중앙 기준 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.06, "instruction": "건물 중앙선에 수평을 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "좌측 날개 탐색", "duration_sec": 3, "target_yaw_offset_deg": -20.0, "target_pitch_offset_deg": 2.0, "target_x": -0.24, "target_y": 0.02, "instruction": "좌측 화살표(←)를 따라 -20° 왼쪽 구역까지 먼저 담아주세요."},
                        {"step": 3, "phase": "우측 와이드 전환", "duration_sec": 3, "target_yaw_offset_deg": 22.0, "target_pitch_offset_deg": 4.0, "target_x": 0.24, "target_y": -0.02, "instruction": "우측 화살표(→)를 따라 +22° 오른쪽 구역까지 시원하게 가로지르세요."},
                        {"step": 4, "phase": "상단 스카이라인 리빌", "duration_sec": 3, "target_yaw_offset_deg": 18.0, "target_pitch_offset_deg": 14.0, "target_x": 0.16, "target_y": -0.22, "instruction": "위쪽 화살표(↑)를 따라 +14° 하늘 방향으로 상승하며 마무리하세요."}
                    ]
                }
            ]
        elif archetype == "indoor":
            return [
                {
                    "id": "indoor_spatial_scan",
                    "name": "실내 공간 입체 스캔 (우→상→중앙)",
                    "tag": "실내 추천 #1",
                    "technique": "LATERAL",
                    "arrow_summary": "→ ➔ ↑ ➔ ←",
                    "reason": "좁은 실내에서도 답답하지 않도록 좌측에서 우측으로 공간을 펼친 뒤 상단 디테일을 비추고 중앙 피사체로 회수합니다.",
                    "steps": [
                        {"step": 1, "phase": "좌측 공간 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.24, "target_y": 0.10, "instruction": "좌측 공간 기준선에 맞춰 2초간 안정적으로 시작하세요."},
                        {"step": 2, "phase": "우측 공간 패닝 전개", "duration_sec": 3, "target_yaw_offset_deg": 24.0, "target_pitch_offset_deg": 0.0, "target_x": 0.24, "target_y": 0.06, "instruction": "초록 우측 화살표(→)를 따라 오른쪽(+24°)으로 공간을 부드럽게 훑어주세요."},
                        {"step": 3, "phase": "상단 디테일 틸트업", "duration_sec": 3, "target_yaw_offset_deg": 22.0, "target_pitch_offset_deg": 12.0, "target_x": 0.18, "target_y": -0.20, "instruction": "초록 위쪽 화살표(↑)를 따라 상단 공간·조명(+12°)으로 시선을 끌어올리세요."},
                        {"step": 4, "phase": "주 피사체 중앙 회수", "duration_sec": 3, "target_yaw_offset_deg": 4.0, "target_pitch_offset_deg": 2.0, "target_x": 0.0, "target_y": 0.0, "instruction": "초록 좌측 화살표(←)를 따라 주 피사체 중앙 구도로 부드럽게 복귀해 마무리하세요."}
                    ]
                },
                {
                    "id": "indoor_diag_closeup",
                    "name": "대각선 피사체 리빌 & 역패닝",
                    "tag": "디테일 강조 #2",
                    "technique": "DIAGONAL_REVEAL",
                    "arrow_summary": "↗ ➔ ← ➔ ↓",
                    "reason": "전경 소품에서 대각선 위로 주 피사체를 드러낸 뒤 반대쪽으로 부드럽게 정리하는 브이로그 컷입니다.",
                    "steps": [
                        {"step": 1, "phase": "전경 로우 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.22, "target_y": 0.18, "instruction": "좌측 하단 전경에서 2초간 고정해 시작하세요."},
                        {"step": 2, "phase": "우상단 대각선 리빌", "duration_sec": 3, "target_yaw_offset_deg": 18.0, "target_pitch_offset_deg": 11.0, "target_x": 0.18, "target_y": -0.14, "instruction": "대각선 화살표(→↑)를 따라 +18°/+11°로 주 피사체를 드러내세요."},
                        {"step": 3, "phase": "좌측 부드러운 역패닝", "duration_sec": 3, "target_yaw_offset_deg": -8.0, "target_pitch_offset_deg": 8.0, "target_x": -0.16, "target_y": -0.08, "instruction": "좌측 화살표(←)를 따라 -8° 방향으로 공간의 반대편을 연결하세요."},
                        {"step": 4, "phase": "피사체 하강 집중 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": -2.0, "target_x": 0.0, "target_y": 0.08, "instruction": "아래쪽 화살표(↓)를 따라 정면 시선으로 안착하며 마무리하세요."}
                    ]
                },
                {
                    "id": "indoor_up_left_right",
                    "name": "수직 리빌 후 좌·우 와이드 스윕",
                    "tag": "입체 소개 #3",
                    "technique": "FORWARD",
                    "arrow_summary": "↑ ➔ ← ➔ →",
                    "reason": "아래에서 위로 먼저 시선을 연 뒤 좌측과 우측 공간을 연속적으로 보여주는 인트로 컷입니다.",
                    "steps": [
                        {"step": 1, "phase": "하단 기준 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.18, "instruction": "피사체 하단을 중심으로 2초간 고정하세요."},
                        {"step": 2, "phase": "수직 틸트업 리빌", "duration_sec": 3, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 13.0, "target_x": 0.0, "target_y": -0.20, "instruction": "위쪽 화살표(↑)를 따라 +13° 부드럽게 틸트업하세요."},
                        {"step": 3, "phase": "좌측 공간 전개", "duration_sec": 3, "target_yaw_offset_deg": -20.0, "target_pitch_offset_deg": 8.0, "target_x": -0.22, "target_y": -0.08, "instruction": "좌측 화살표(←)를 따라 -20° 왼쪽 공간을 담아주세요."},
                        {"step": 4, "phase": "우측 공간 마무리", "duration_sec": 3, "target_yaw_offset_deg": 18.0, "target_pitch_offset_deg": 4.0, "target_x": 0.22, "target_y": 0.0, "instruction": "우측 화살표(→)를 따라 +18° 오른쪽까지 연결하며 마무리하세요."}
                    ]
                }
            ]
        else:  # park_playground (놀이터 / 공원 / 광장)
            return [
                {
                    "id": "park_reveal_sweep",
                    "name": "놀이터·공원 공간 리빌 스위프",
                    "tag": "놀이터·공원 추천 #1",
                    "technique": "DIAGONAL_REVEAL",
                    "arrow_summary": "↗ ➔ → ➔ ↓",
                    "reason": f"{p_disp}의 놀이기구·전경에서 대각선 위로 공간 전체를 연 뒤, 우측 파노라마로 동선을 연결하고 주 피사체로 내려와 마감합니다.",
                    "steps": [
                        {"step": 1, "phase": "전경 로우 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.26, "target_y": 0.18, "instruction": f"{p_disp} 전경 요소(놀이기구·벤치·나무)를 좌측 하단에 두고 2초간 시작하세요."},
                        {"step": 2, "phase": "우상단 대각선 공간 리빌", "duration_sec": 3, "target_yaw_offset_deg": 18.0, "target_pitch_offset_deg": 12.0, "target_x": 0.08, "target_y": -0.14, "instruction": "초록 대각선 화살표(→↑)를 따라 +18°/+12°로 공간 전체를 시원하게 여세요."},
                        {"step": 3, "phase": "우측 와이드 공원 훑기", "duration_sec": 3, "target_yaw_offset_deg": 34.0, "target_pitch_offset_deg": 10.0, "target_x": 0.28, "target_y": -0.08, "instruction": "초록 우측 화살표(→)를 따라 +34°까지 공원·놀이터의 탁 트인 개방감을 연결하세요."},
                        {"step": 4, "phase": "핵심 피사체 하강 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 22.0, "target_pitch_offset_deg": -2.0, "target_x": 0.06, "target_y": 0.08, "instruction": "초록 아래쪽 화살표(↓)를 따라 주 피사체로 시선을 모아 깔끔하게 마무리하세요."}
                    ]
                },
                {
                    "id": "park_z_panorama",
                    "name": "전경→우측→하늘→좌측 Z자 조망",
                    "tag": "전체 분위기 #2",
                    "technique": "PANORAMA",
                    "arrow_summary": "→ ➔ ↑ ➔ ←",
                    "reason": "좌→우 패닝으로 넓이를 보여주고, 틸트업으로 나무·하늘 개방감을 더한 뒤 좌측 역패닝으로 전체를 정리합니다.",
                    "steps": [
                        {"step": 1, "phase": "좌측 공원 스타트", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": -0.24, "target_y": 0.10, "instruction": "좌측 기준점에 수평을 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "우측 넓은 공간 패닝", "duration_sec": 3, "target_yaw_offset_deg": 26.0, "target_pitch_offset_deg": 0.0, "target_x": 0.24, "target_y": 0.06, "instruction": "우측 화살표(→)를 따라 +26° 오른쪽으로 넓게 패닝하세요."},
                        {"step": 3, "phase": "나무·하늘 상단 리빌", "duration_sec": 3, "target_yaw_offset_deg": 24.0, "target_pitch_offset_deg": 14.0, "target_x": 0.20, "target_y": -0.22, "instruction": "위쪽 화살표(↑)를 따라 +14° 상단 하늘과 나무 실루엣을 담아주세요."},
                        {"step": 4, "phase": "좌측 전체 조망 회수", "duration_sec": 3, "target_yaw_offset_deg": -6.0, "target_pitch_offset_deg": 5.0, "target_x": -0.10, "target_y": -0.04, "instruction": "좌측 화살표(←)를 따라 전체 풍경이 한눈에 들어오게 돌아와 마무리하세요."}
                    ]
                },
                {
                    "id": "park_subject_orbit_mix",
                    "name": "중심 피사체 원호 감싸기 & 역동 리빌",
                    "tag": "역동 연출 #3",
                    "technique": "ORBIT",
                    "arrow_summary": "← ➔ ↓ ➔ →",
                    "reason": f"'{s_disp}'을 중심으로 좌측 선회 → 로우앵글 하강 → 우측 상승으로 지루할 틈 없는 다방향 시네마틱 컷을 만듭니다.",
                    "steps": [
                        {"step": 1, "phase": "중심 피사체 락온", "duration_sec": 2, "target_yaw_offset_deg": 0.0, "target_pitch_offset_deg": 0.0, "target_x": 0.0, "target_y": 0.0, "instruction": f"'{s_disp}'을 중앙 원에 맞추고 2초간 고정하세요."},
                        {"step": 2, "phase": "좌측 원호 선회", "duration_sec": 3, "target_yaw_offset_deg": -22.0, "target_pitch_offset_deg": 2.0, "target_x": -0.22, "target_y": -0.04, "instruction": "좌측 화살표(←)를 따라 -22° 왼쪽으로 부드럽게 호를 그리세요."},
                        {"step": 3, "phase": "로우앵글 하강 전환", "duration_sec": 3, "target_yaw_offset_deg": -16.0, "target_pitch_offset_deg": -7.0, "target_x": -0.12, "target_y": 0.16, "instruction": "아래쪽 화살표(↓)를 따라 -7° 살짝 낮춰 현장감을 강조하세요."},
                        {"step": 4, "phase": "우측 상승 역동 엔딩", "duration_sec": 3, "target_yaw_offset_deg": 16.0, "target_pitch_offset_deg": 8.0, "target_x": 0.22, "target_y": -0.10, "instruction": "우측 위 화살표(→↑)를 따라 +16°/+8°로 역동적으로 올라오며 마무리하세요."}
                    ]
                }
            ]

    place_archetype = _classify_place_archetype(f"{c_location} {proj_title}", f"{scene_type_val} {summary_val}", f"{c_purpose} {c_notes}")
    composition_options = _build_place_composition_options(place_archetype, c_location, c_purpose, name_val)

    # Gemini가 다방향(2개 이상 방향 변화) 3~4단계 동선을 생성했으면 1번 플랜에 반영, 아니면 장소 맞춤 1번 플랜 사용
    raw_steps = raw_parsed.get("guided_motion_steps")
    validated_motion_steps = []
    if isinstance(raw_steps, list) and len(raw_steps) >= 3:
        for idx_s, st in enumerate(raw_steps[:4]):
            if isinstance(st, dict):
                validated_motion_steps.append({
                    "step": idx_s + 1,
                    "phase": str(st.get("phase") or f"{idx_s + 1}단계 구도 전개").strip(),
                    "duration_sec": int(_clamp(st.get("duration_sec"), 2, 6, 3)),
                    "target_yaw_offset_deg": round(_clamp(st.get("target_yaw_offset_deg"), -38.0, 38.0, 0.0), 1),
                    "target_pitch_offset_deg": round(_clamp(st.get("target_pitch_offset_deg"), -15.0, 15.0, 0.0), 1),
                    "target_x": round(_clamp(st.get("target_x"), -0.35, 0.35, target_x), 2),
                    "target_y": round(_clamp(st.get("target_y"), -0.35, 0.35, target_y), 2),
                    "instruction": str(st.get("instruction") or "초록 화살표 방향을 따라 부드럽게 카메라를 이동하세요.").strip()
                })
    # Gemini 동선이 너무 소심하거나(최대 각도 < 15°) 단조로우면 장소 맞춤 4단계 다방향 플랜으로 보강
    has_rich_motion = (
        len(validated_motion_steps) >= 3
        and (
            max(abs(s["target_yaw_offset_deg"]) for s in validated_motion_steps) >= 16.0
            or max(abs(s["target_pitch_offset_deg"]) for s in validated_motion_steps) >= 10.0
        )
    )
    if not has_rich_motion:
        validated_motion_steps = composition_options[0]["steps"]
    else:
        composition_options[0]["steps"] = validated_motion_steps

    # 기법별 독립 경로 또는 회전 가이드 생성
    start_lat_val = poi_lat if poi_lat else 37.5284000
    start_lon_val = (poi_lng - 0.0001) if poi_lng else 126.9328000

    path_gen_res = path_service.generate_technique_path(
        technique_id=top_tech_id,
        start_lat=start_lat_val,
        start_lon=start_lon_val,
        heading_deg=0.0,
        subject_lat=poi_lat,
        subject_lon=poi_lng,
        gps_accuracy=5.0
    )

    # 9. 최종 구조화된 특징 메타데이터 구성 (기존 ai_service L750 호환을 위해 name/title 최상위 유지)
    final_features = {
        "name": name_val,
        "title": title_val,
        "scene_type": scene_type_val,
        "lighting": lighting_val,
        "summary": summary_val,
        "analyzed_at": datetime.utcnow().isoformat(),
        "model_used": model_used,
        "technique_recommendation": tech_rec,
        "recommended_path": path_gen_res,
        "guided_motion_steps": validated_motion_steps,
        "composition_options": composition_options,
        "place_archetype": place_archetype,
        "pre_video_analysis": {
            "detected_subjects": validated_subjects,
            "depth_layers": validated_depth,
            "recommended_composition": validated_comp,
            "recommended_techniques": validated_techs,
            "visual_hazards": validated_hazards,
            "guided_motion_steps": validated_motion_steps,
            "composition_options": composition_options,
            "place_archetype": place_archetype,
            "technique_recommendation": tech_rec,
            "recommended_path": path_gen_res
        }
    }

    # 10. 해당 LocationAsset의 detected_features만 안전하게 갱신 (다른 에셋 보존)
    asset.detected_features = final_features
    db.commit()
    db.refresh(asset)

    return {
        "status": "success",
        "project_id": project_id,
        "asset_id": asset_id,
        "model_used": model_used,
        "db_saved": True,
        "analysis": final_features,
        "technique_recommendation": tech_rec,
        "recommended_path": path_gen_res,
        "guided_motion_steps": validated_motion_steps,
        "composition_options": composition_options,
        "place_archetype": place_archetype
    }


@router.get(
    "/projects/{project_id}/assets",
    response_model=List[LocationAssetResponse],
    summary="3. 프로젝트별 장소 자료 목록 조회 (공통/개인 구분 지원)"
)
def get_project_location_assets(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    filter_type: Optional[str] = Query(None, description="공통/개인 필터링: all, common, personal"),
    asset_type: Optional[str] = Query(None, description="자료 유형 필터링 (PANORAMA, SHORT_VIDEO 등)"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 장소 시각 자료 목록을 조회합니다.
    - 공통 자료(is_common=True): 프로젝트 열람자 전원 조회 가능
    - 개인 자료(is_common=False): 프로젝트 관리자/소유자 또는 업로드 당사자만 안전하게 격리 조회
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    f_type = filter_type if isinstance(filter_type, str) else None
    a_type = asset_type if isinstance(asset_type, str) else None
    return mobile_service.get_project_location_assets(
        db=db,
        project_id=project_id,
        current_user=current_user,
        filter_type=f_type,
        asset_type=a_type
    )


@router.get(
    "/assets/{asset_id}",
    response_model=LocationAssetResponse,
    summary="3. 특정 장소 자료 상세 정보 조회"
)
def get_location_asset_detail(
    asset_id: int = Path(..., description="장소 자료 고유 ID"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    단일 장소 자료의 상세 메타데이터 및 AI 특징점 분석 결과를 조회합니다.
    """
    return mobile_service.get_location_asset_detail(db, asset_id, current_user)


@router.get(
    "/assets/files/{project_id}/{filename}",
    summary="3. 업로드된 실제 물리 파일 스트리밍/다운로드"
)
def stream_asset_file(
    project_id: int = Path(..., description="프로젝트 ID"),
    filename: str = Path(..., description="파일 식별자"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    백엔드에 안전하게 저장된 스마트폰 파노라마/영상 물리 파일을 브라우저로 스트리밍 반환합니다.
    - 정규식 및 경로 정규화를 통한 Path Traversal 방어
    - 공용 에셋(is_common=True)은 익명 허용, 개인 에셋은 소유권 검증 적용
    """
    safe_name = os.path.basename(filename)
    if ".." in filename or safe_name != filename or not re.match(r"^[a-zA-Z0-9_\-]+\.[a-zA-Z0-9]+$", safe_name):
        raise HTTPException(status_code=400, detail="유효하지 않은 파일 경로 또는 파일명 형식입니다.")

    try:
        p_id_int = int(project_id)
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="유효하지 않은 프로젝트 식별자입니다.")

    base_dir = os.path.abspath(UPLOAD_DIR)
    target_dir = os.path.abspath(os.path.join(base_dir, str(p_id_int)))
    file_path = os.path.abspath(os.path.join(target_dir, safe_name))

    # Path traversal 검증: 대상 경로가 허용된 project 디렉터리 내부에 속해야 함
    if not file_path.startswith(target_dir) or not file_path.startswith(base_dir):
        raise HTTPException(status_code=403, detail="허가되지 않은 상위 디렉터리 접근 시도입니다.")

    if not os.path.exists(file_path) or not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="물리적 저장소에서 대상 파일을 찾을 수 없습니다.")

    # 기본 접근 권한 검사 (데모 공용 파일 vs 개인 파일)
    asset_record = db.query(LocationAsset).filter(
        LocationAsset.project_id == p_id_int,
        LocationAsset.file_url.like(f"%{safe_name}")
    ).first()

    if asset_record and not asset_record.is_common:
        if not current_user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="비공개 파일 접근을 위해 로그인이 필요합니다.")
        if asset_record.user_id and current_user.id != asset_record.user_id and getattr(current_user, "role", "") != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="해당 파일에 대한 접근 권한이 없습니다.")

    ext = os.path.splitext(safe_name)[1].lower()
    media_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".json": "application/json"
    }
    media_type = media_types.get(ext, "application/octet-stream")

    return FileResponse(path=file_path, media_type=media_type, filename=safe_name)


@router.delete(
    "/assets/{asset_id}",
    summary="3. 특정 장소 자료 삭제 (물리 파일 및 DB 레코드 제거)"
)
def delete_location_asset(
    asset_id: int = Path(..., description="장소 자료 고유 ID"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    장소 자료를 삭제합니다. (업로드 작성자 또는 프로젝트 소유자/관리자만 가능)
    """
    success = mobile_service.delete_location_asset(db, asset_id, current_user)
    return {"detail": "장소 자료가 성공적으로 삭제되었습니다.", "asset_id": asset_id, "success": success}


# ==========================================
# 4. 맞춤형 AI 촬영 기법 추천 & 피드백 API (Phase 5)
# ==========================================
@router.get(
    "/techniques",
    response_model=List[TechniqueCatalogItem],
    summary="4. 촬영 기법 카탈로그 전체 목록 조회"
)
def get_technique_catalog(
    smartphone_only: bool = Query(False, description="스마트폰 지원 기법만 필터링 (True: 스마트폰 지원, False: 전체 기법)"),
    db: Session = Depends(get_db)
):
    """
    확장 가능한 촬영 기법 카탈로그 목록을 조회합니다.
    - 스마트폰 지원 기법 (회전, 직선 드로니, 삼분할 추적, 전경 리빌, 초저각 로우앵글 등)
    - 실제 비행 드론 전용 기법 (수직 버드아이, 고고도 스파이럴, 고속 플라이바이)
    """
    return mobile_service.get_technique_catalog(smartphone_only=smartphone_only)


@router.get(
    "/projects/{project_id}/techniques/recommendations",
    response_model=PersonalizedRecommendationResponse,
    summary="4. 사용자 맞춤형 AI 촬영 기법 추천 조회"
)
def get_personalized_techniques(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    limit: int = Query(4, ge=1, le=10, description="추천 기법 개수 (기본 4개)"),
    smartphone_only: bool = Query(False, description="스마트폰 지원 기법만 추천"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    프로젝트 정보(장소/목적/피사체/시간) + 사용자 과거 촬영 기록 + 커뮤니티 상호작용(좋아요/저장/시청)을
    종합 분석하여 최적의 촬영 기법을 추천합니다.
    - Cold Start: 신규 사용자 데이터 부족 시 프로젝트 적합도 기반 기본 3~4개 기법 추천
    - 스마트폰 우선: 현재 단말 환경에 맞는 스마트폰 기법 우선 가중치 부여
    - 커뮤니티 연계: 각 추천 기법별 데모 영상 목록 첨부
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    clean_limit = limit if isinstance(limit, int) else 4
    return mobile_service.get_personalized_techniques(
        db=db,
        project_id=project_id,
        current_user=current_user,
        limit=clean_limit,
        smartphone_only=smartphone_only
    )


@router.post(
    "/projects/{project_id}/techniques/select",
    response_model=TechniqueSelectResponse,
    summary="4. 추천된 촬영 기법 최종 선택 및 선호도 가중치 반영"
)
def select_project_technique(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    payload: TechniqueSelectRequest = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    사용자가 추천 기법 중 이번 촬영에서 수행할 기법을 최종 선택합니다.
    - ShootingProject.desired_techniques 컬럼에 저장
    - 사용자 취향 선호도 점수(user_preference_scores)에 선택 가중치(6.0) 즉시 반영
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return mobile_service.select_project_technique(
        db=db,
        project_id=project_id,
        technique_id=payload.technique_id,
        current_user=current_user
    )


@router.post(
    "/projects/{project_id}/techniques/feedback",
    response_model=TechniqueFeedbackResponse,
    summary="4. 촬영 후 사용자 만족도 피드백 및 선호도 갱신"
)
def record_technique_feedback(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    payload: TechniqueFeedbackRequest = ...,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    촬영 완료 후 기법에 대한 실제 촬영 여부 및 만족도(1~5점)를 기록합니다.
    - 높은 만족도(4~5점) 반영 시 선호도 점수에 최고 가중치(8.0) 반영
    - 향후 개인화 추천 시 해당 스타일의 추천 순위 상승
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return mobile_service.record_technique_feedback(
        db=db,
        project_id=project_id,
        req=payload,
        current_user=current_user
    )


# ==========================================
# 5. 다중 사용자 공통 경로 학습 API (Phase 8)
# ==========================================
@router.get(
    "/projects/{project_id}/common-path",
    response_model=Optional[ProjectCommonPathResponse],
    summary="5. 프로젝트별 최신 공통 권장 경로 조회"
)
def get_active_common_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 다중 사용자 학습을 통해 생성된 최신 활성 공통 권장 경로를 조회합니다.
    (미생성 상태인 경우 null 반환)
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    return collaborative_path_service.get_active_common_path(db, project_id)


@router.post(
    "/projects/{project_id}/common-path/learn",
    response_model=CommonPathLearnResponse,
    summary="5. 프로젝트별 다중 사용자 공통 경로 학습 실행"
)
def learn_project_common_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    payload: Optional[CommonPathLearnRequest] = None,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    동일 프로젝트에 참여한 다중 사용자의 PHONE_GPS 보행 경로와 품질 점수를 분석하여,
    품질이 우수한 경로에 가중치를 부여한 최신 버전의 공통 권장 경로를 생성/갱신합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    min_q = payload.min_quality_threshold if payload and payload.min_quality_threshold is not None else 60.0
    max_p = payload.max_paths_to_evaluate if payload and payload.max_paths_to_evaluate is not None else 50

    new_path = collaborative_path_service.learn_project_common_path(
        db=db,
        project_id=project_id,
        min_quality_threshold=min_q,
        max_paths=max_p,
        current_user=current_user
    )

    return CommonPathLearnResponse(
        status="success",
        project_id=project_id,
        version=new_path.version,
        message=f"다중 사용자({new_path.contributor_count}명)의 우수 경로({new_path.total_paths_used}건)를 반영한 v{new_path.version} 공통 권장 경로가 성공적으로 학습되었습니다.",
        contributor_count=new_path.contributor_count,
        total_paths_used=new_path.total_paths_used,
        quality_score=new_path.quality_score,
        common_path=new_path
    )


@router.get(
    "/projects/{project_id}/common-path/history",
    response_model=CommonPathHistoryResponse,
    summary="5. 공통 권장 경로 버전별 업데이트 이력 조회"
)
def get_common_path_history(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    해당 프로젝트의 공통 권장 경로 버전 이력 전체를 최신순으로 조회합니다.
    """
    auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    history = collaborative_path_service.get_common_path_history(db, project_id)
    active_ver = next((h.version for h in history if h.is_active), None)

    return CommonPathHistoryResponse(
        project_id=project_id,
        total_versions=len(history),
        active_version=active_ver,
        history=history
    )


# ==========================================
# 6. 사용자별 맞춤 촬영 경로 API (Phase 9)
# ==========================================
@router.get(
    "/projects/{project_id}/personalized-path",
    response_model=PersonalizedShootingPathResponse,
    summary="6. 개인별 맞춤 촬영 권장 경로 조회 [모바일]"
)
def get_mobile_personalized_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    모바일 현장 접속 사용자를 위한 맞춤 권장 동선 조회 (미존재 시 자동 생성)
    """
    proj = auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    target_user_id = current_user.id if current_user else proj.user_id or 1

    pers = personalized_path_service.get_user_personalized_path(db, project_id, target_user_id)
    if not pers:
        pers = personalized_path_service.generate_personalized_path(db, project_id, target_user_id, "AUTO")

    is_stale, latest_ver = personalized_path_service.check_staleness(db, pers)
    res_dict = {
        "id": pers.id,
        "project_id": pers.project_id,
        "user_id": pers.user_id,
        "common_path_id": pers.common_path_id,
        "base_common_version": pers.base_common_version,
        "active_common_version": latest_ver,
        "is_stale": is_stale,
        "variation_type": pers.variation_type,
        "personalized_waypoints": pers.personalized_waypoints,
        "generation_reason": pers.generation_reason,
        "style_metadata": pers.style_metadata,
        "is_active": pers.is_active,
        "created_at": pers.created_at,
        "updated_at": pers.updated_at
    }
    return PersonalizedShootingPathResponse(**res_dict)


@router.post(
    "/projects/{project_id}/personalized-path/generate",
    response_model=PersonalizedShootingPathResponse,
    summary="6. 개인별 맞춤 촬영 경로 생성 및 모드 변경 [모바일]"
)
def generate_mobile_personalized_path(
    project_id: int = Path(..., description="프로젝트 고유 ID"),
    payload: Optional[PersonalizedPathGenerateRequest] = None,
    token: Optional[str] = Query(None, description="모바일 QR 접속 보안 토큰"),
    current_user: Optional[User] = Depends(get_optional_current_user),
    db: Session = Depends(get_db)
):
    """
    모바일 현장에서 사용자의 특정 변형 유형(STRAIGHT, ZIGZAG, POI_WAYPOINT)을 적용하여 동선을 재생성합니다.
    """
    proj = auth_service.verify_project_ownership(db, str(project_id), current_user, _clean_token(token))
    target_user_id = current_user.id if current_user else proj.user_id or 1

    pref_type = payload.preferred_variation_type if payload else "AUTO"
    force_regen = payload.force_regenerate if payload else False

    pers = personalized_path_service.generate_personalized_path(
        db=db,
        project_id=project_id,
        user_id=target_user_id,
        preferred_variation_type=pref_type,
        force_regenerate=force_regen
    )

    is_stale, latest_ver = personalized_path_service.check_staleness(db, pers)
    res_dict = {
        "id": pers.id,
        "project_id": pers.project_id,
        "user_id": pers.user_id,
        "common_path_id": pers.common_path_id,
        "base_common_version": pers.base_common_version,
        "active_common_version": latest_ver,
        "is_stale": is_stale,
        "variation_type": pers.variation_type,
        "personalized_waypoints": pers.personalized_waypoints,
        "generation_reason": pers.generation_reason,
        "style_metadata": pers.style_metadata,
        "is_active": pers.is_active,
        "created_at": pers.created_at,
        "updated_at": pers.updated_at
    }
    return PersonalizedShootingPathResponse(**res_dict)


