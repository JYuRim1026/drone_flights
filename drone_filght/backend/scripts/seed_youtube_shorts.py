"""
Seed 15 curated YouTube Shorts into:
1. shooting_case_studies + case_study_frames (AI composition recommendation reference DB)
2. videos (User Community video feed DB)

Idempotent: safe to re-run without creating duplicates.
"""
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "sky_command_demo.db"

CURATED_SHORTS = [
    {
        "video_id": "XBGo1N8zjAo",
        "title": "[대각선 구도] 역동적인 사선 리딩라인 촬영 #1",
        "description": "대각선 구도를 활용해 시선 유도선과 깊이감을 강조한 유튜브 쇼츠 레퍼런스",
        "declared_technique": "DIAGONAL_REVEAL",
        "verified_technique": "DIAGONAL_REVEAL",
        "scene_type": "자연",
        "primary_subject": "사선 지형 및 풍경 피사체",
        "composition_type": "대각선 리딩라인 구도",
        "background": "자연/산림",
        "time_slot": "주간",
        "community_composition": "대각선 구도",
        "content_techniques": ["reveal_obstacle", "DIAGONAL_REVEAL"],
        "extra_frames": []
    },
    {
        "video_id": "_s-wAJwXEn0",
        "title": "[대각선 구도] 사선 원근감 시네마틱 샷 #2",
        "description": "전경에서 후경으로 이어지는 대각선 프레이밍 레퍼런스 영상",
        "declared_technique": "DIAGONAL_REVEAL",
        "verified_technique": "DIAGONAL_REVEAL",
        "scene_type": "도시",
        "primary_subject": "사선 건축 및 도로 라인",
        "composition_type": "대각선 원근 구도",
        "background": "수변/도시",
        "time_slot": "골든아워",
        "community_composition": "대각선 구도",
        "content_techniques": ["reveal_obstacle", "DIAGONAL_REVEAL"],
        "extra_frames": []
    },
    {
        "video_id": "I_oZFCn-WlM",
        "title": "[가로대칭 구도] 상하 수평 균형 대칭 촬영",
        "description": "수평선과 상하 반사 균형을 활용한 가로대칭 구도 레퍼런스",
        "declared_technique": "LATERAL",
        "verified_technique": "LATERAL",
        "scene_type": "자연",
        "primary_subject": "수평 대칭 수변 및 스카이라인",
        "composition_type": "가로대칭 구도 (수평 대칭)",
        "background": "수변/도시",
        "time_slot": "골든아워",
        "community_composition": "가로대칭 구도",
        "content_techniques": ["symmetry_reflection", "LATERAL"],
        "extra_frames": []
    },
    {
        "video_id": "30IILRZ1a8I",
        "title": "[세로대칭 구도] 좌우 균형 소실점 촬영 #1",
        "description": "수직 중심축을 기준으로 좌우 완벽 대칭을 맞춘 구도 레퍼런스",
        "declared_technique": "FORWARD",
        "verified_technique": "FORWARD",
        "scene_type": "도시",
        "primary_subject": "좌우 대칭 건축물 및 통로",
        "composition_type": "세로대칭 구도 (좌우 대칭)",
        "background": "건축/캠퍼스",
        "time_slot": "주간",
        "community_composition": "세로대칭 구도",
        "content_techniques": ["symmetry_reflection", "FORWARD"],
        "extra_frames": []
    },
    {
        "video_id": "yxIxyHGUPcc",
        "title": "[세로대칭 구도] 수직 축 중앙 대칭 샷 #2",
        "description": "중앙 수직선 기준으로 안정적인 좌우 대칭감을 구현한 레퍼런스",
        "declared_technique": "FORWARD",
        "verified_technique": "FORWARD",
        "scene_type": "자연",
        "primary_subject": "중앙 길 및 수직 대칭 배경",
        "composition_type": "세로대칭 구도 (좌우 대칭)",
        "background": "자연/산림",
        "time_slot": "주간",
        "community_composition": "세로대칭 구도",
        "content_techniques": ["symmetry_reflection", "FORWARD"],
        "extra_frames": []
    },
    {
        "video_id": "5_2ap8jeoc0",
        "title": "[삼분할 구도] 황금비율 삼분할 프레이밍 #1",
        "description": "3x3 교차점에 핵심 피사체를 배치해 균형감을 높인 삼분할 구도 레퍼런스",
        "declared_technique": "LATERAL",
        "verified_technique": "LATERAL",
        "scene_type": "자연",
        "primary_subject": "삼분할 교차점 주 피사체",
        "composition_type": "삼분할 황금비율 구도",
        "background": "자연/산림",
        "time_slot": "골든아워",
        "community_composition": "삼분할 구도",
        "content_techniques": ["active_track_thirds", "LATERAL"],
        "extra_frames": []
    },
    {
        "video_id": "au3eZc0h4J4",
        "title": "[삼분할 구도] 피사체 삼분할 배치 샷 #2",
        "description": "수평선과 주 피사체를 1/3 지점에 정렬한 시네마틱 삼분할 레퍼런스",
        "declared_technique": "LATERAL",
        "verified_technique": "LATERAL",
        "scene_type": "자연",
        "primary_subject": "해안 및 삼분할 포인트 피사체",
        "composition_type": "삼분할 균형 구도",
        "background": "바다/해안",
        "time_slot": "주간",
        "community_composition": "삼분할 구도",
        "content_techniques": ["active_track_thirds", "LATERAL"],
        "extra_frames": []
    },
    {
        "video_id": "oiX42xsE19g",
        "title": "[피사체 중심] 중앙 집중 포커스 촬영",
        "description": "주 피사체를 프레임 정중앙에 고정해 시선 집중도를 극대화한 레퍼런스",
        "declared_technique": "FORWARD",
        "verified_technique": "FORWARD",
        "scene_type": "도시",
        "primary_subject": "중앙 단독 피사체",
        "composition_type": "피사체 중심 배치 구도 (중앙 배치)",
        "background": "건축/캠퍼스",
        "time_slot": "주간",
        "community_composition": "피사체 중심 구도",
        "content_techniques": ["straight_dronie", "FORWARD"],
        "extra_frames": []
    },
    {
        "video_id": "t_le6xiH-aI",
        "title": "[360° 회전 · 피사체 중심] 중앙 고정 360도 오빗 촬영",
        "description": "피사체를 화면 정중앙에 유지하며 360도 선회하는 복합 오빗 레퍼런스 (피사체 중심 + 360도 회전)",
        "declared_technique": "ORBIT",
        "verified_technique": "ORBIT",
        "scene_type": "자연",
        "primary_subject": "중앙 고정 피사체 (360° 선회)",
        "composition_type": "360도 회전 오빗 구도 (피사체 중심)",
        "background": "자연/산림",
        "time_slot": "주간",
        "community_composition": "360도 회전 · 피사체 중심",
        "content_techniques": ["orbit_poi", "ORBIT", "FORWARD"],
        "extra_frames": [
            {
                "frame_index": 1,
                "timestamp_sec": 6.0,
                "extracted_ratio": 0.55,
                "composition_type": "피사체 중심 배치 구도 (중앙 배치)",
                "estimated_technique": "FORWARD",
                "verified_technique": "FORWARD",
                "confidence_score": 0.93
            }
        ]
    },
    {
        "video_id": "XJBPzbNy3SQ",
        "title": "[슬로모션] 시네마틱 저속 모션 촬영",
        "description": "부드러운 저속 프레임과 안정적 카메라 무빙으로 몰입감을 높인 슬로모션 레퍼런스",
        "declared_technique": "LATERAL",
        "verified_technique": "LATERAL",
        "scene_type": "도시",
        "primary_subject": "동적 피사체 슬로모션 트래킹",
        "composition_type": "슬로모션 시네마틱 트래킹 구도",
        "background": "수변/도시",
        "time_slot": "골든아워",
        "community_composition": "슬로모션",
        "content_techniques": ["low_angle_ground", "LATERAL"],
        "extra_frames": []
    },
    {
        "video_id": "qAXmNaTrox4",
        "title": "[360도 회전] 피사체 중심 360° 오빗 선회",
        "description": "피사체 주변을 360도 회전하며 입체적 공간감을 표현한 오빗 레퍼런스",
        "declared_technique": "ORBIT",
        "verified_technique": "ORBIT",
        "scene_type": "도시",
        "primary_subject": "360도 회전 중심 조형물/피사체",
        "composition_type": "360도 회전 오빗 구도",
        "background": "수변/도시",
        "time_slot": "골든아워",
        "community_composition": "360도 회전",
        "content_techniques": ["orbit_poi", "ORBIT"],
        "extra_frames": []
    },
    {
        "video_id": "7_AIW06Ln_w",
        "title": "[항공 샷] 고고도 버드아이 드론 뷰 #1",
        "description": "상공에서 지형과 공간을 넓게 내려다보는 항공 샷 드론 레퍼런스",
        "declared_technique": "PANORAMA",
        "verified_technique": "PANORAMA",
        "scene_type": "자연",
        "primary_subject": "상공 조감 지형 및 풍경",
        "composition_type": "항공 샷 버드아이 구도",
        "background": "자연/산림",
        "time_slot": "주간",
        "community_composition": "항공 샷",
        "content_techniques": ["top_down_overhead", "high_spiral", "PANORAMA"],
        "extra_frames": []
    },
    {
        "video_id": "XJug6bqbZlQ",
        "title": "[항공 샷] 상공 하이앵글 항공 드론 샷 #2",
        "description": "드론 고도를 살려 광활한 원근감을 담아낸 항공 샷 레퍼런스",
        "declared_technique": "FORWARD",
        "verified_technique": "FORWARD",
        "scene_type": "자연",
        "primary_subject": "항공 하이앵글 해안·도심 전경",
        "composition_type": "항공 샷 하이앵글 구도",
        "background": "바다/해안",
        "time_slot": "골든아워",
        "community_composition": "항공 샷",
        "content_techniques": ["top_down_overhead", "high_speed_flyby", "FORWARD"],
        "extra_frames": []
    },
    {
        "video_id": "Nhf8Hx6dKn0",
        "title": "[풍경 촬영] 광활한 여백 파노라마 풍경 샷",
        "description": "넓은 하늘과 지평선 여백을 강조해 개방감을 극대화한 풍경 촬영 레퍼런스",
        "declared_technique": "PANORAMA",
        "verified_technique": "PANORAMA",
        "scene_type": "자연",
        "primary_subject": "광활한 자연 지평선 및 풍경",
        "composition_type": "풍경 수평선 파노라마 구도 (네거티브 스페이스)",
        "background": "자연/산림",
        "time_slot": "골든아워",
        "community_composition": "풍경 촬영",
        "content_techniques": ["negative_space_landscape", "PANORAMA"],
        "extra_frames": []
    },
    {
        "video_id": "CWWyDoy2yso",
        "title": "[복합 대칭] 대각선·세로·가로 다중 대칭 구도",
        "description": "대각선, 세로, 가로 대칭 원리를 복합적으로 활용한 고급 대칭 구도 레퍼런스",
        "declared_technique": "FORWARD",
        "verified_technique": "FORWARD",
        "scene_type": "도시",
        "primary_subject": "다중 대칭 구조 피사체",
        "composition_type": "복합 대칭 구도 (대각선·세로·가로 대칭)",
        "background": "건축/캠퍼스",
        "time_slot": "주간",
        "community_composition": "대칭(대각선·세로·가로)",
        "content_techniques": ["symmetry_reflection", "reveal_obstacle", "FORWARD"],
        "extra_frames": [
            {
                "frame_index": 1,
                "timestamp_sec": 5.0,
                "extracted_ratio": 0.45,
                "composition_type": "대각선 대칭 구도",
                "estimated_technique": "DIAGONAL_REVEAL",
                "verified_technique": "DIAGONAL_REVEAL",
                "confidence_score": 0.91
            },
            {
                "frame_index": 2,
                "timestamp_sec": 9.0,
                "extracted_ratio": 0.78,
                "composition_type": "가로·세로 대칭 구도",
                "estimated_technique": "LATERAL",
                "verified_technique": "LATERAL",
                "confidence_score": 0.92
            }
        ]
    }
]


def seed_all():
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    now_sql = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cs_inserted = 0
    cs_skipped = 0
    vid_inserted = 0
    vid_skipped = 0

    for item in CURATED_SHORTS:
        vid_id = item["video_id"]
        shorts_url = f"https://www.youtube.com/shorts/{vid_id}"
        thumb_url = f"https://img.youtube.com/vi/{vid_id}/hqdefault.jpg"
        case_code = f"YT_SHORTS_{vid_id}"

        # ------------------------------------------------------------------
        # 1) AI 구도 추천 레퍼런스 DB: shooting_case_studies + case_study_frames
        # ------------------------------------------------------------------
        existing_cs = cur.execute(
            "SELECT id FROM shooting_case_studies WHERE case_code = ? OR video_ref_url LIKE ?",
            (case_code, f"%{vid_id}%")
        ).fetchone()

        if existing_cs:
            cs_skipped += 1
        else:
            audit_json = json.dumps([
                {
                    "audit_id": 1,
                    "verifier_id": None,
                    "verifier_name": "curated_admin",
                    "verifier_role": "admin",
                    "action": "HUMAN_VERIFIED",
                    "previous_technique": None,
                    "new_verified_technique": item["verified_technique"],
                    "notes": f"사용자 큐레이션 YouTube Shorts 구도 학습 데이터 등록 ({item['composition_type']})",
                    "verified_at": now_iso
                }
            ], ensure_ascii=False)

            cur.execute(
                """
                INSERT INTO shooting_case_studies (
                    case_code, title, description, source_type, video_ref_url,
                    duration_sec, place_name, latitude, longitude,
                    user_id, project_id, path_id,
                    declared_technique, verified_technique,
                    has_actual_gps, is_gps_time_synced, gps_quality_status,
                    is_path_usable, is_public, filming_started_at,
                    ai_analysis_status, verification_status, verifier_notes,
                    verification_audit, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    case_code,
                    item["title"],
                    item["description"],
                    "YOUTUBE_REF",
                    shorts_url,
                    15.0,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    item["declared_technique"],
                    item["verified_technique"],
                    0,  # has_actual_gps = False (Ground Truth 엄격 준수)
                    0,  # is_gps_time_synced = False
                    "UNCHECKED",
                    0,  # is_path_usable = False
                    1,  # is_public = True
                    None,
                    "COMPLETED",
                    "HUMAN_VERIFIED",
                    f"큐레이션 검증 완료: {item['composition_type']}",
                    audit_json,
                    now_sql,
                    now_sql,
                )
            )
            case_id = cur.lastrowid

            # Primary verified frame
            frames_to_insert = [
                {
                    "frame_index": 0,
                    "timestamp_sec": 3.0,
                    "extracted_ratio": 0.25,
                    "composition_type": item["composition_type"],
                    "estimated_technique": item["declared_technique"],
                    "verified_technique": item["verified_technique"],
                    "confidence_score": 0.94
                }
            ] + item.get("extra_frames", [])

            for f in frames_to_insert:
                cur.execute(
                    """
                    INSERT INTO case_study_frames (
                        case_id, frame_index, timestamp_sec, extracted_ratio,
                        storage_path, file_size_bytes, scene_type, primary_subject,
                        subject_bbox, depth_layers, composition_type,
                        estimated_technique, verified_technique, confidence_score,
                        raw_ai_analysis, ai_model_version, prompt_version,
                        is_verified, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        case_id,
                        f["frame_index"],
                        f["timestamp_sec"],
                        f["extracted_ratio"],
                        thumb_url,
                        None,
                        item["scene_type"],
                        item["primary_subject"],
                        json.dumps({"x": 0.25, "y": 0.2, "w": 0.5, "h": 0.6}),
                        json.dumps({"foreground": "전경 요소", "midground": item["primary_subject"], "background": item["background"]}, ensure_ascii=False),
                        f["composition_type"],
                        f["estimated_technique"],
                        f["verified_technique"],
                        f["confidence_score"],
                        json.dumps({"source": "curated_youtube_shorts", "video_id": vid_id, "composition": f["composition_type"]}, ensure_ascii=False),
                        "gemini-3.1-flash-lite",
                        "v1.0",
                        1,  # is_verified = True
                        now_sql,
                    )
                )
            cs_inserted += 1

        # ------------------------------------------------------------------
        # 2) 사용자 커뮤니티 동영상 DB: videos
        # ------------------------------------------------------------------
        existing_vid = cur.execute(
            "SELECT id FROM videos WHERE url LIKE ?",
            (f"%{vid_id}%",)
        ).fetchone()

        if existing_vid:
            vid_skipped += 1
        else:
            cur.execute(
                """
                INSERT INTO videos (
                    title, url, background, time_slot, composition, created_at, content_techniques
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["title"],
                    shorts_url,
                    item["background"],
                    item["time_slot"],
                    item["community_composition"],
                    now_iso,
                    json.dumps(item["content_techniques"], ensure_ascii=False),
                )
            )
            vid_inserted += 1

    conn.commit()
    total_cs = cur.execute("SELECT COUNT(*) FROM shooting_case_studies").fetchone()[0]
    total_frames = cur.execute("SELECT COUNT(*) FROM case_study_frames").fetchone()[0]
    total_vids = cur.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
    conn.close()

    print(f"[DONE] shooting_case_studies: +{cs_inserted} (skipped {cs_skipped}) -> total {total_cs} cases, {total_frames} frames")
    print(f"[DONE] community videos:      +{vid_inserted} (skipped {vid_skipped}) -> total {total_vids} videos")


def sync_demo_db_blob():
    import base64
    import gzip

    blob_path = DB_PATH.parent / "demo_db_blob.py"
    raw = DB_PATH.read_bytes()
    b64 = base64.b64encode(gzip.compress(raw, compresslevel=9)).decode("ascii")
    lines = [
        "import base64",
        "import gzip",
        "import os",
        "",
        f'_DEMO_DB_GZIP_B64 = "{b64}"',
        "",
        "def restore_demo_db_to(dest_path: str) -> bool:",
        "    try:",
        "        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)",
        "        raw_bytes = gzip.decompress(base64.b64decode(_DEMO_DB_GZIP_B64))",
        '        with open(dest_path, "wb") as f:',
        "            f.write(raw_bytes)",
        "        return True",
        "    except Exception as e:",
        '        print(f"[DEMO DB BLOB ERROR] Failed to unpack demo db: {e}")',
        "        return False",
        "",
    ]
    blob_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"[DONE] Synced demo_db_blob.py (db={len(raw)} bytes, b64={len(b64)} chars)")


if __name__ == "__main__":
    seed_all()
    sync_demo_db_blob()
