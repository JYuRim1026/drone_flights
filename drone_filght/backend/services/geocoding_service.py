import re
import math
import requests
from typing import Dict, Any, Tuple, Optional, List


# 자주 쓰이는 한국어 약칭 → 정식 명칭 확장 사전 (검색 정확도 극대화)
KOREAN_ABBREV_MAP = {
    "한양여대": "한양여자대학교",
    "서울대": "서울대학교",
    "연세대": "연세대학교",
    "고려대": "고려대학교",
    "성균관대": "성균관대학교",
    "중앙대": "중앙대학교",
    "경희대": "경희대학교",
    "한국외대": "한국외국어대학교",
    "건국대": "건국대학교",
    "동국대": "동국대학교",
    "홍익대": "홍익대학교",
    "이화여대": "이화여자대학교",
    "숙명여대": "숙명여자대학교",
    "성신여대": "성신여자대학교",
    "덕성여대": "덕성여자대학교",
    "동덕여대": "동덕여자대학교",
    "서울여대": "서울여자대학교",
    "숭실대": "숭실대학교",
    "국민대": "국민대학교",
    "세종대": "세종대학교",
    "단국대": "단국대학교",
    "인하대": "인하대학교",
    "아주대": "아주대학교",
    "한신대": "한신대학교",
    "가천대": "가천대학교",
    "부산대": "부산대학교",
    "부경대": "부경대학교",
    "경북대": "경북대학교",
    "전남대": "전남대학교",
    "전북대": "전북대학교",
    "충남대": "충남대학교",
    "충북대": "충북대학교",
    "강원대": "강원대학교",
    "제주대": "제주대학교",
    "여의도 한강": "여의도 한강공원",
    "반포 한강": "반포 한강공원",
    "뚝섬 한강": "뚝섬 한강공원",
    "잠실 한강": "잠실 한강공원",
    "광안리": "광안리해수욕장",
    "해운대": "해운대해수욕장",
    "경포대": "경포해변",
}

SIDO_NORMALIZE_MAP = {
    "서울": "서울특별시",
    "부산": "부산광역시",
    "대구": "대구광역시",
    "인천": "인천광역시",
    "광주": "광주광역시",
    "대전": "대전광역시",
    "울산": "울산광역시",
    "세종": "세종특별자치시",
    "경기": "경기도",
    "강원": "강원특별자치도",
    "충북": "충청북도",
    "충남": "충청남도",
    "전북": "전북특별자치도",
    "전남": "전라남도",
    "경북": "경상북도",
    "경남": "경상남도",
    "제주": "제주특별자치도",
}

_HTTP_SESSION = requests.Session()
_HTTP_HEADERS = {"User-Agent": "SkyCommandDroneApp/3.0 (contact: pilot@skycommand.kr)"}


def clean_user_input(raw_input: str) -> str:
    """사용자가 입력한 검색어에서 불필요한 조사, 술어 및 공백 정제"""
    if not raw_input:
        return ""
    q = re.sub(r"\s+", " ", str(raw_input)).strip()
    # 괄호 안 참고문구(단, 법정동 괄호 제외)나 물음표·느낌표 정리
    q = q.strip("?!.,\"'")

    # 1. '...에서 드론/비행/촬영...' 문장형 정제
    m = re.search(
        r"([가-힣A-Za-z0-9\-\s]+?)(?:에서|부근|근처|인근|앞에서|앞)(?:\s*(?:비행|드론|날리|촬영|가능|신청|가서|띄우|알려|확인).*)$",
        q,
    )
    if m:
        cand = m.group(1).strip()
        if cand and len(cand) >= 2 and cand not in ("여기", "거기", "어디", "지금", "오늘", "내일"):
            q = cand

    # 2. 질문형 어미 제거
    cleaned = re.sub(
        r"(?:\s*(?:드론|비행|날리|촬영|공역|날씨))*\s*(?:가능해\??|돼\??|되나\??|어때\??|할래|할게|하고\s*싶어|신청해줘|신청\s*어떻게|알려줘|찾아줘).*$",
        "",
        q,
    ).strip()
    if cleaned and len(cleaned) >= 2:
        for suffix in ("에서", " 부근", " 인근", " 근처", " 앞"):
            if cleaned.endswith(suffix):
                cleaned = cleaned[:-len(suffix)].strip()
        q = cleaned

    return q


def _strip_detail_unit(addr: str) -> str:
    """상세 호수·층수·동호수(예: 101동 202호, 3층, B1층, 지하1층) 제거"""
    s = re.sub(r"\([^)]*\)", " ", addr)
    s = re.sub(r"\b\d+동\s*\d+호\b", "", s)
    s = re.sub(r"\b\d+호\b", "", s)
    s = re.sub(r"(?:지하\s*)?[Bb]?\d+층\b", "", s)
    s = re.sub(r"\s+", " ", s).strip(" ,")
    return s


def _expand_abbreviations(text: str) -> str:
    """한국어 대학/명소 약칭 및 시·도 약칭 확장"""
    out = text.strip()
    for abbr, full in KOREAN_ABBREV_MAP.items():
        if out == abbr:
            return full
        if abbr in out and full not in out:
            out = out.replace(abbr, full)
    parts = out.split()
    if parts and parts[0] in SIDO_NORMALIZE_MAP:
        parts[0] = SIDO_NORMALIZE_MAP[parts[0]]
        out = " ".join(parts)
    return out


def detect_query_kind(query: str) -> str:
    """입력 쿼리 유형 분류: 'road' | 'parcel' | 'district' | 'place'"""
    q = _strip_detail_unit(query)
    if re.search(r"[가-힣0-9]+(?:대로|로|길)\s*\d+(?:-\d+)?(?:\s|$)", q):
        return "road"
    if re.search(r"[가-힣0-9]+(?:동|리|가)\s*(?:산\s*)?\d+(?:-\d+)?(?:\s|$)", q):
        return "parcel"
    if re.search(r"(?:특별시|광역시|특별자치시|특별자치도|도|시|군|구|읍|면|동|리)$", q) and len(q.split()) <= 3:
        return "district"
    return "place"


def build_query_variants(raw_query: str) -> List[Tuple[str, str]]:
    """
    검색 성공률을 극대화하기 위한 단계별 한국 주소 변형 리스트 생성:
    [(variant_text, approx_level)]  approx_level: 'exact' | 'road' | 'district'
    """
    base = clean_user_input(raw_query)
    if not base:
        return []

    variants: List[Tuple[str, str]] = []
    seen = set()

    def _add(text: str, level: str = "exact"):
        t = re.sub(r"\s+", " ", (text or "")).strip(" ,")
        if t and len(t) >= 2 and t not in seen:
            seen.add(t)
            variants.append((t, level))

    # 1. 원본 정제 + 약칭 확장
    expanded = _expand_abbreviations(base)
    stripped = _strip_detail_unit(expanded)
    stripped_raw = _strip_detail_unit(base)

    _add(stripped, "exact")
    _add(expanded, "exact")
    _add(stripped_raw, "exact")
    _add(base, "exact")

    # 2. 도로명 띄어쓰기 보정 (예: '테헤란로152' -> '테헤란로 152', '살곶이길200' -> '살곶이길 200')
    spaced = re.sub(r"([가-힣]+(?:대로|로|길))(\d+)", r"\1 \2", stripped)
    _add(spaced, "exact")

    # 3. 건물번호/지번 제거 상위 도로·동 폴백 (상세 번지가 지도에 없을 때 동네·도로까지는 반드시 찾아줌)
    no_num = re.sub(r"\s*(?:산\s*)?\d+(?:-\d+)?\s*$", "", spaced).strip()
    if no_num and no_num != spaced and len(no_num) >= 2:
        _add(no_num, "road" if re.search(r"(?:대로|로|길)$", no_num) else "district")

    # 4. 앞 시/도·구/동 2~3토큰 상위 행정구역 폴백
    tokens = no_num.split() if no_num else spaced.split()
    if len(tokens) >= 3:
        _add(" ".join(tokens[:3]), "district")
    if len(tokens) >= 2:
        _add(" ".join(tokens[:2]), "district")

    return variants


def interpret_place_with_gemini(raw_input: str) -> str:
    """
    모호한 긴 자연어 문장일 때만 Gemini AI로 검색어 1행을 추출합니다.
    일반 주소/장소명은 즉시 룰 정제를 반환해 지연을 없앱니다.
    """
    raw_text = (raw_input or "").strip()
    if not raw_text:
        return ""
    basic_cleaned = clean_user_input(raw_text)

    # 이미 깔끔한 주소/장소명이면 Gemini 호출 없이 즉시 반환 (속도 향상)
    if len(raw_text) <= 24 and not any(w in raw_text for w in ("싶어", "어디", "추천", "근처에", "갈건데", "날려도")):
        return basic_cleaned

    try:
        from backend.external.gemini_client import gemini_client
        prompt = (
            f'사용자 입력 문장: "{raw_text}"\n'
            f"대한민국 지도 API(VWorld/도로명주소/OSM)에서 검색할 핵심 장소명 또는 주소 1개만 단일 행으로 출력하세요. "
            f"설명·따옴표 없이 검색어만 출력하고, 좌표를 추측하지 마세요."
        )
        res, _ = gemini_client.generate_text(
            prompt=prompt,
            system_instruction="한국 주소·장소 검색어 추출기. 검색어 1행만 출력.",
            timeout=1.2,
        )
        if res and res.strip():
            candidate = res.strip().split("\n")[0].strip().replace('"', "").replace("'", "")
            if len(candidate) >= 2 and not candidate.startswith(("오류", "Error")):
                return candidate
    except Exception:
        pass
    return basic_cleaned


def _is_in_korea(lat: float, lon: float) -> bool:
    return 33.0 <= lat <= 39.2 and 124.4 <= lon <= 132.1


def _format_korean_nominatim_address(item: Dict[str, Any], fallback: str) -> Tuple[str, str]:
    """Nominatim addressdict를 깔끔한 한국식 표준 주소 순서로 조합"""
    addr = item.get("address") or {}
    parts = []
    for key in ("province", "city", "county", "borough", "suburb", "town", "village", "quarter", "neighbourhood", "road", "house_number"):
        val = addr.get(key)
        if val and val not in parts:
            parts.append(str(val))
    name = (item.get("name") or "").strip()
    if parts:
        formatted = " ".join(parts)
    else:
        raw_disp = item.get("display_name") or fallback
        # 역순 영문식 쉼표 나열을 한국식으로 반전
        segs = [s.strip() for s in raw_disp.split(",") if s.strip() and s.strip() != "대한민국" and not re.fullmatch(r"\d{5}", s.strip())]
        formatted = " ".join(reversed(segs)) if len(segs) >= 2 else raw_disp
    return (name or formatted or fallback), formatted


def _query_vworld_geocoder(query: str, vworld_key: str, addr_type: str) -> List[Dict[str, Any]]:
    """VWorld 공식 주소 지오코더 (road / parcel)"""
    results = []
    try:
        res = _HTTP_SESSION.get(
            "https://api.vworld.kr/req/address",
            params={
                "service": "address",
                "request": "getCoord",
                "version": "2.0",
                "crs": "epsg:4326",
                "address": query,
                "refine": "true",
                "simple": "false",
                "format": "json",
                "type": addr_type,
                "key": vworld_key,
            },
            timeout=2.2,
        )
        if res.status_code == 200:
            resp = res.json().get("response", {})
            if resp.get("status") == "OK":
                pt = resp.get("result", {}).get("point", {})
                refined = resp.get("refined", {})
                lat, lon = float(pt["y"]), float(pt["x"])
                if _is_in_korea(lat, lon):
                    text_addr = refined.get("text") or query
                    results.append({
                        "name": text_addr,
                        "address": text_addr,
                        "road_address": text_addr if addr_type == "road" else "",
                        "jibun_address": text_addr if addr_type == "parcel" else "",
                        "category": "도로명주소" if addr_type == "road" else "지번주소",
                        "latitude": round(lat, 6),
                        "longitude": round(lon, 6),
                        "source": f"VWorld 정밀지오코더({addr_type})",
                        "priority": 100,
                    })
    except Exception:
        pass
    return results


def _query_vworld_search(query: str, vworld_key: str, search_type: str, category: Optional[str] = None, size: int = 5) -> List[Dict[str, Any]]:
    """VWorld 검색 API 2.0 (place / address[road,parcel] / district)"""
    results = []
    try:
        params = {
            "service": "search",
            "request": "search",
            "version": "2.0",
            "crs": "epsg:4326",
            "size": size,
            "page": 1,
            "query": query,
            "type": search_type,
            "format": "json",
            "key": vworld_key,
        }
        if category:
            params["category"] = category
        res = _HTTP_SESSION.get("https://api.vworld.kr/req/search", params=params, timeout=2.2)
        if res.status_code == 200:
            items = res.json().get("response", {}).get("result", {}).get("items", []) or []
            for idx, item in enumerate(items):
                pt = item.get("point") or {}
                if pt.get("y") is None or pt.get("x") is None:
                    continue
                lat, lon = float(pt["y"]), float(pt["x"])
                if not _is_in_korea(lat, lon):
                    continue
                addr_obj = item.get("address") or {}
                road = (addr_obj.get("road") or "").strip()
                parcel = (addr_obj.get("parcel") or "").strip()
                title = (item.get("title") or road or parcel or query).strip()
                best_addr = road or parcel or title
                cat_label = (
                    "도로명주소" if category == "road"
                    else "지번주소" if category == "parcel"
                    else "행정구역" if search_type == "district"
                    else (item.get("category") or "장소")
                )
                results.append({
                    "name": title,
                    "address": best_addr,
                    "road_address": road or best_addr,
                    "jibun_address": parcel,
                    "category": cat_label,
                    "latitude": round(lat, 6),
                    "longitude": round(lon, 6),
                    "source": "VWorld 국가공간정보플랫폼",
                    "priority": 95 - idx * 3,
                })
    except Exception:
        pass
    return results


def _query_nominatim(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """OpenStreetMap Nominatim (countrycodes=kr, 한국어 표준 주소 정규화)"""
    results = []
    try:
        res = _HTTP_SESSION.get(
            "https://nominatim.openstreetmap.org/search",
            params={
                "q": query,
                "countrycodes": "kr",
                "format": "json",
                "limit": limit,
                "addressdetails": 1,
                "accept-language": "ko",
            },
            headers=_HTTP_HEADERS,
            timeout=3.0,
        )
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, list):
                for idx, item in enumerate(data):
                    lat, lon = float(item["lat"]), float(item["lon"])
                    if not _is_in_korea(lat, lon):
                        continue
                    name, formatted = _format_korean_nominatim_address(item, query)
                    osm_type = item.get("type") or item.get("class") or "장소"
                    cat_kr = {
                        "administrative": "행정구역",
                        "park": "공원",
                        "university": "대학교",
                        "school": "학교",
                        "playground": "놀이터",
                        "station": "역/교통",
                        "apartments": "아파트",
                        "residential": "도로/주거",
                    }.get(osm_type, "지도 검색")
                    results.append({
                        "name": name,
                        "address": formatted,
                        "road_address": formatted,
                        "jibun_address": "",
                        "category": cat_kr,
                        "latitude": round(lat, 6),
                        "longitude": round(lon, 6),
                        "source": "OpenStreetMap Nominatim",
                        "priority": 80 - idx * 3,
                    })
    except Exception:
        pass
    return results


def _query_photon(query: str, limit: int = 5) -> List[Dict[str, Any]]:
    """Komoot Photon OSM 퍼지 검색 (한국어 부분일치·건물명·공원 보강)"""
    results = []
    try:
        res = _HTTP_SESSION.get(
            "https://photon.komoot.io/api/",
            params={"q": query, "lat": 36.5, "lon": 127.8, "limit": limit},
            headers=_HTTP_HEADERS,
            timeout=2.5,
        )
        if res.status_code == 200:
            feats = res.json().get("features", []) or []
            for idx, feat in enumerate(feats):
                coords = (feat.get("geometry") or {}).get("coordinates") or []
                if len(coords) < 2:
                    continue
                lon, lat = float(coords[0]), float(coords[1])
                if not _is_in_korea(lat, lon):
                    continue
                props = feat.get("properties") or {}
                name = (props.get("name") or query).strip()
                parts = [props.get(k) for k in ("state", "city", "county", "district", "street", "housenumber") if props.get(k)]
                addr = " ".join(str(p) for p in parts) if parts else name
                results.append({
                    "name": name,
                    "address": addr,
                    "road_address": addr,
                    "jibun_address": "",
                    "category": "장소/건물",
                    "latitude": round(lat, 6),
                    "longitude": round(lon, 6),
                    "source": "Photon OSM 지오코더",
                    "priority": 70 - idx * 3,
                })
    except Exception:
        pass
    return results


def _dedupe_candidates(items: List[Dict[str, Any]], limit: int = 6) -> List[Dict[str, Any]]:
    """근접 좌표(약 35m 이내) 중복 제거 후 우선순위순 정렬"""
    sorted_items = sorted(items, key=lambda x: x.get("priority", 0), reverse=True)
    merged: List[Dict[str, Any]] = []
    for cand in sorted_items:
        dup = False
        for existing in merged:
            dlat = abs(cand["latitude"] - existing["latitude"])
            dlon = abs(cand["longitude"] - existing["longitude"])
            if dlat < 0.00032 and dlon < 0.00038:
                # 기존 항목에 지번/도로명 보충
                if not existing.get("jibun_address") and cand.get("jibun_address"):
                    existing["jibun_address"] = cand["jibun_address"]
                dup = True
                break
        if not dup:
            merged.append(cand)
        if len(merged) >= limit:
            break
    return merged


def search_candidates(query: str, limit: int = 6, simulate_offline: bool = False) -> List[Dict[str, Any]]:
    """
    [전국 만능 한국 주소/장소 다중 후보 검색 엔진]
    도로명주소 · 지번주소 · 건물명 · 상호 · 아파트 · 공원 · 학교 · 행정구역을 모두 지원합니다.
    """
    raw_query = str(query or "").strip()
    if not raw_query or simulate_offline:
        return []

    ai_kw = interpret_place_with_gemini(raw_query)
    variants = build_query_variants(ai_kw or raw_query)
    if not variants:
        return []

    vworld_key = ""
    try:
        from backend.config import settings
        vworld_key = (getattr(settings, "VWORLD_API_KEY", "") or "").strip()
    except Exception:
        pass

    collected: List[Dict[str, Any]] = []

    for v_idx, (v_text, approx_level) in enumerate(variants):
        kind = detect_query_kind(v_text)
        penalty = 0 if approx_level == "exact" else (12 if approx_level == "road" else 24)
        batch: List[Dict[str, Any]] = []

        # 1. VWorld 다중 타입 검색 (도로명 / 지번 / 장소 / 행정구역)
        if vworld_key:
            if kind == "road":
                batch.extend(_query_vworld_geocoder(v_text, vworld_key, "road"))
                batch.extend(_query_vworld_search(v_text, vworld_key, "address", "road", size=limit))
                batch.extend(_query_vworld_search(v_text, vworld_key, "place", None, size=3))
            elif kind == "parcel":
                batch.extend(_query_vworld_geocoder(v_text, vworld_key, "parcel"))
                batch.extend(_query_vworld_search(v_text, vworld_key, "address", "parcel", size=limit))
                batch.extend(_query_vworld_search(v_text, vworld_key, "place", None, size=3))
            elif kind == "district":
                batch.extend(_query_vworld_search(v_text, vworld_key, "district", None, size=limit))
                batch.extend(_query_vworld_search(v_text, vworld_key, "place", None, size=3))
            else:
                batch.extend(_query_vworld_search(v_text, vworld_key, "place", None, size=limit))
                batch.extend(_query_vworld_search(v_text, vworld_key, "address", "road", size=3))
                batch.extend(_query_vworld_search(v_text, vworld_key, "address", "parcel", size=2))

        # 2. Nominatim (countrycodes=kr) — VWorld 키가 없거나 결과가 적을 때 보강
        if len(batch) < 2:
            batch.extend(_query_nominatim(v_text, limit=limit))

        # 3. Photon OSM 퍼지 검색 — 여전히 결과가 적으면 보강
        if len(batch) < 1 and v_idx <= 1:
            batch.extend(_query_photon(v_text, limit=limit))

        for item in batch:
            item["priority"] = item.get("priority", 70) - penalty
            item["approx_level"] = approx_level
            collected.append(item)

        # 정확한(exact) 매치가 2건 이상 확보되면 하위 폴백 생략해 빠른 응답 보장
        if approx_level == "exact" and len(collected) >= 2:
            break
        # 상위 폴백에서도 1건 이상 확보되면 종료
        if approx_level != "exact" and len(collected) >= 1:
            break

    return _dedupe_candidates(collected, limit=limit)


def reverse_geocode(lat: float, lon: float, simulate_offline: bool = False) -> Dict[str, Any]:
    """
    위경도(EPSG:4326) → 실제 대한민국 도로명주소·지번주소·장소명 역지오코딩
    (지도 클릭 진단 / 현재 GPS 위치 진단에 사용)
    """
    if lat is None or lon is None or not _is_in_korea(float(lat), float(lon)):
        return {
            "verified": False,
            "name": "대한민국 영역 외 좌표",
            "address": "대한민국 영역 내 위치를 선택해 주세요.",
            "road_address": "",
            "jibun_address": "",
            "latitude": lat,
            "longitude": lon,
            "source": "영역 외",
        }

    lat_f = round(float(lat), 6)
    lon_f = round(float(lon), 6)

    if not simulate_offline:
        # 1. VWorld 역지오코딩 (도로명 + 지번 동시 조회)
        try:
            from backend.config import settings
            vworld_key = (getattr(settings, "VWORLD_API_KEY", "") or "").strip()
            if vworld_key:
                res = _HTTP_SESSION.get(
                    "https://api.vworld.kr/req/address",
                    params={
                        "service": "address",
                        "request": "getAddress",
                        "version": "2.0",
                        "crs": "epsg:4326",
                        "point": f"{lon_f},{lat_f}",
                        "format": "json",
                        "type": "both",
                        "zipcode": "false",
                        "simple": "false",
                        "key": vworld_key,
                    },
                    timeout=2.5,
                )
                if res.status_code == 200:
                    resp = res.json().get("response", {})
                    if resp.get("status") == "OK":
                        road_addr, parcel_addr = "", ""
                        for entry in resp.get("result", []) or []:
                            if entry.get("type") == "road":
                                road_addr = entry.get("text") or ""
                            elif entry.get("type") == "parcel":
                                parcel_addr = entry.get("text") or ""
                        best = road_addr or parcel_addr
                        if best:
                            return {
                                "verified": True,
                                "name": best,
                                "address": best,
                                "road_address": road_addr or best,
                                "jibun_address": parcel_addr,
                                "latitude": lat_f,
                                "longitude": lon_f,
                                "source": "VWorld 역지오코딩",
                            }
        except Exception:
            pass

        # 2. OpenStreetMap Nominatim 역지오코딩 폴백
        try:
            res = _HTTP_SESSION.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "lat": lat_f,
                    "lon": lon_f,
                    "format": "json",
                    "addressdetails": 1,
                    "accept-language": "ko",
                },
                headers=_HTTP_HEADERS,
                timeout=3.0,
            )
            if res.status_code == 200:
                item = res.json()
                if isinstance(item, dict) and not item.get("error"):
                    name, formatted = _format_korean_nominatim_address(item, f"위도 {lat_f}, 경도 {lon_f}")
                    return {
                        "verified": True,
                        "name": name,
                        "address": formatted,
                        "road_address": formatted,
                        "jibun_address": "",
                        "latitude": lat_f,
                        "longitude": lon_f,
                        "source": "OpenStreetMap 역지오코딩",
                    }
        except Exception:
            pass

    return {
        "verified": True,
        "name": f"선택 지점 ({lat_f:.4f}°, {lon_f:.4f}°)",
        "address": f"위도 {lat_f:.5f}°, 경도 {lon_f:.5f}°",
        "road_address": "",
        "jibun_address": "",
        "latitude": lat_f,
        "longitude": lon_f,
        "source": "지도 좌표 직접 지정",
    }


def resolve_location(query: str, simulate_offline: bool = False) -> Dict[str, Any]:
    """
    [통합 동적 장소 검색 및 지도 API 연동 파이프라인]
    VWorld(4종: 도로명·지번·장소·행정구역) + Nominatim(KR) + Photon(퍼지) + 단계적 상위주소 폴백을 거쳐
    최적의 1순위 좌표·도로명주소·지번주소와 후보 목록(candidates)을 함께 반환합니다.
    """
    raw_query = str(query or "").strip()
    if not raw_query:
        return {
            "input_name": "",
            "name": "",
            "address": "주소를 불러올 수 없습니다. 비행 희망 장소를 입력해주세요.",
            "road_address": "",
            "jibun_address": "",
            "latitude": None,
            "longitude": None,
            "source": "검색어 없음",
            "verified": False,
            "candidates": [],
            "message": "장소명이 입력되지 않았습니다.",
        }

    candidates = search_candidates(raw_query, limit=6, simulate_offline=simulate_offline)
    if candidates:
        best = candidates[0]
        approx_note = ""
        if best.get("approx_level") == "road":
            approx_note = " (도로명 기준)"
        elif best.get("approx_level") == "district":
            approx_note = " (인근 행정구역 기준)"
        return {
            "input_name": raw_query,
            "name": best["name"],
            "address": best["address"],
            "road_address": best.get("road_address") or best["address"],
            "jibun_address": best.get("jibun_address") or "",
            "category": best.get("category") or "장소",
            "latitude": best["latitude"],
            "longitude": best["longitude"],
            "source": f"{best['source']}{approx_note}",
            "verified": True,
            "approx_level": best.get("approx_level", "exact"),
            "candidates": candidates,
        }

    return {
        "input_name": raw_query,
        "name": raw_query,
        "address": "주소를 불러올 수 없습니다. 상세 주소나 주변 랜드마크를 포함하여 다시 입력해주세요.",
        "road_address": "",
        "jibun_address": "",
        "latitude": None,
        "longitude": None,
        "source": "위치 검색 실패",
        "verified": False,
        "candidates": [],
        "message": "입력하신 장소의 위치를 확인할 수 없습니다. 도로명 주소나 인근 건물명·역명으로 다시 입력해 주세요.",
    }


def geocode_address(address_text: str) -> Tuple[Optional[float], Optional[float], str]:
    """기존 호출 호환성을 위한 튜플 반환 래퍼: (latitude, longitude, formatted_address)"""
    res = resolve_location(address_text)
    return res["latitude"], res["longitude"], res["address"]
