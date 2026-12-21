import math
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
import requests
import streamlit as st
import pandas as pd

st.set_page_config(page_title="실시간 이동 최적화", layout="centered")

st.markdown("""
<style>
    .block-container { padding-top: 1.5rem; max-width: 520px; }
    .result-card {
        border: 1px solid #E5E7EB;
        border-radius: 12px;
        padding: 14px 16px;
        margin-bottom: 10px;
        background-color: #FFFFFF;
        color: #111827;
    }
    .best-card {
        border: 2px solid #2563EB;
        background-color: #F8FAFC;
    }
    .badge {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 11px;
        font-weight: 600;
        background-color: #EFF6FF;
        color: #1D4ED8;
        margin-right: 6px;
    }
    .badge-warn {
        background-color: #FEF2F2;
        color: #B91C1C;
    }
    .route-path {
        margin-top: 8px;
        padding: 8px 10px;
        background-color: #F3F4F6;
        border-radius: 8px;
        font-size: 12.5px;
        color: #1F2937;
        line-height: 1.5;
    }
    .sub-info {
        font-size: 12px;
        color: #6B7280;
        margin-bottom: 8px;
    }
</style>
""", unsafe_allow_html=True)

# 수도권 교통카드 기본요금 기준
BUS_FARES = {
    "성인": 1500,
    "청소년": 1050,
    "어린이": 600,
    "노인 (만 65세 이상)": 1500,
}

SUBWAY_FARES = {
    "성인": 1550,
    "청소년": 900,
    "어린이": 550,
    "노인 (만 65세 이상)": 0,
}

SUBWAY_LINE_NAMES = {
    "1001": "1호선", "1002": "2호선", "1003": "3호선", "1004": "4호선",
    "1005": "5호선", "1006": "6호선", "1007": "7호선", "1008": "8호선",
    "1009": "9호선", "1063": "경의중앙", "1065": "공항철도", "1075": "수인분당",
    "1077": "신분당", "1092": "우이신설", "1093": "서해선",
}

# ---------------------------------------------------------
# 유틸리티: 거리 계산 & 대표 건물/장소 검색
# ---------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

@st.cache_data(ttl=300)
def search_landmarks(query: str):
    url = "https://nominatim.openstreetmap.org/search"
    params = {
        "q": query,
        "format": "json",
        "addressdetails": 1,
        "countrycodes": "kr",
        "limit": 12,
        "accept-language": "ko",
    }
    headers = {"User-Agent": "SmartMobilityApp/1.0"}
    res = requests.get(url, params=params, headers=headers, timeout=8)
    res.raise_for_status()
    raw = res.json()

    filtered = []
    seen_names = set()
    for item in raw:
        if item.get("type") in ("bus_stop", "platform") or item.get("class") == "highway":
            continue
        name = item.get("name") or item.get("display_name", "").split(",")[0].strip()
        if not name:
            continue

        addr = item.get("address", {})
        region_parts = [
            addr.get("city") or addr.get("province") or "",
            addr.get("borough") or addr.get("county") or addr.get("suburb") or "",
            addr.get("quarter") or addr.get("neighbourhood") or addr.get("road") or "",
        ]
        short_addr = " ".join([p for p in region_parts if p]).strip() or item.get("display_name", "")[:40]

        dedup_key = f"{name}_{short_addr}"
        if dedup_key in seen_names:
            continue
        seen_names.add(dedup_key)

        filtered.append({
            "name": name,
            "addr": short_addr,
            "lat": float(item["lat"]),
            "lon": float(item["lon"]),
        })
        if len(filtered) >= 6:
            break

    return filtered

@st.cache_data(ttl=300)
def get_nearby_subway_stations(lat: float, lon: float, radius_m: int = 1800):
    query = f"""
    [out:json][timeout:6];
    (
      node["railway"="station"]["name"](around:{radius_m},{lat},{lon});
      way["railway"="station"]["name"](around:{radius_m},{lat},{lon});
    );
    out center;
    """
    seen = {}
    try:
        res = requests.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=7,
        )
        res.raise_for_status()
        for el in res.json().get("elements", []):
            raw_name = el.get("tags", {}).get("name", "").strip()
            e_lat = el.get("lat") or el.get("center", {}).get("lat")
            e_lon = el.get("lon") or el.get("center", {}).get("lon")
            if not raw_name or not e_lat or not e_lon:
                continue
            clean_name = raw_name[:-1] if raw_name.endswith("역") and len(raw_name) > 1 else raw_name
            dist = haversine_km(lat, lon, e_lat, e_lon)
            if clean_name not in seen or dist < seen[clean_name]["dist_km"]:
                seen[clean_name] = {"name": clean_name, "lat": e_lat, "lon": e_lon, "dist_km": dist}
    except Exception:
        pass

    if not seen:
        try:
            d_deg = 0.018
            url = "https://nominatim.openstreetmap.org/search"
            params = {
                "q": "역",
                "format": "json",
                "countrycodes": "kr",
                "viewbox": f"{lon-d_deg},{lat+d_deg},{lon+d_deg},{lat-d_deg}",
                "bounded": 1,
                "limit": 8,
                "accept-language": "ko",
            }
            res = requests.get(url, params=params, headers={"User-Agent": "SmartMobilityApp/1.0"}, timeout=7)
            res.raise_for_status()
            for item in res.json():
                raw_name = item.get("display_name", "").split(",")[0].strip()
                if not raw_name.endswith("역"):
                    continue
                clean_name = raw_name[:-1]
                e_lat, e_lon = float(item["lat"]), float(item["lon"])
                dist = haversine_km(lat, lon, e_lat, e_lon)
                if clean_name not in seen or dist < seen[clean_name]["dist_km"]:
                    seen[clean_name] = {"name": clean_name, "lat": e_lat, "lon": e_lon, "dist_km": dist}
        except Exception:
            pass

    return sorted(seen.values(), key=lambda x: x["dist_km"])[:6]

# ---------------------------------------------------------
# TAGO 버스 API (정류장 + 경유노선 필터링 + 실시간 도착)
# ---------------------------------------------------------
def get_clean_key(raw_key: str) -> str:
    return urllib.parse.unquote(raw_key.strip())

def parse_tago_items(data):
    if not isinstance(data, dict):
        return []
    resp = data.get("response")
    if not isinstance(resp, dict):
        return []
    body = resp.get("body")
    if not isinstance(body, dict):
        return []
    items = body.get("items")
    if not isinstance(items, dict):
        return []
    item_list = items.get("item", [])
    if isinstance(item_list, dict):
        return [item_list]
    if isinstance(item_list, list):
        return [x for x in item_list if isinstance(x, dict)]
    return []

@st.cache_data(ttl=120)
def get_nearby_stops(api_key: str, lat: float, lon: float):
    url = "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getCrdntPrxmtSttnList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "gpsLati": lat,
        "gpsLong": lon,
        "numOfRows": 10,
        "pageNo": 1,
        "_type": "json",
    }
    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()
    stops = parse_tago_items(res.json())
    for s in stops:
        s["_dist_km"] = haversine_km(lat, lon, float(s["gpslati"]), float(s["gpslong"]))
    return sorted(stops, key=lambda x: x["_dist_km"])

@st.cache_data(ttl=600)
def get_stop_route_numbers(api_key: str, city_code: str, node_id: str):
    url = "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnThrghRouteList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "cityCode": city_code,
        "nodeid": node_id,
        "numOfRows": 50,
        "pageNo": 1,
        "_type": "json",
    }
    try:
        res = requests.get(url, params=params, timeout=8)
        res.raise_for_status()
        items = parse_tago_items(res.json())
        return {str(it.get("routeno", "")).strip() for it in items if it.get("routeno")}
    except Exception:
        return set()

def get_realtime_bus_arrivals(api_key: str, city_code: str, node_id: str):
    url = "https://apis.data.go.kr/1613000/ArvlInfoInqireService/getSttnAcctoArvlPrearngeInfoList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "cityCode": city_code,
        "nodeId": node_id,
        "numOfRows": 20,
        "pageNo": 1,
        "_type": "json",
    }
    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()
    arrivals = parse_tago_items(res.json())
    return sorted(arrivals, key=lambda x: int(x.get("arrtime", 99999)))

# ---------------------------------------------------------
# 지하철 도착 정보 (1차: sample 실시간 / 2차: 배차간격 자동 추정)
# ---------------------------------------------------------
def get_subway_arrivals_safe(station_name: str, seoul_key: str = "sample"):
    clean_name = station_name.strip().removesuffix("역")
    if not clean_name:
        return [], "none"

    try:
        key = seoul_key.strip() or "sample"
        limit = 5 if key.lower() == "sample" else 15
        encoded = urllib.parse.quote(clean_name)
        url = f"http://swopenapi.seoul.go.kr/api/subway/{key}/json/realtimeStationArrival/0/{limit}/{encoded}"
        res = requests.get(url, timeout=6)
        res.raise_for_status()
        data = res.json()
        arrivals = data.get("realtimeArrivalList", [])
        if isinstance(arrivals, list) and arrivals:
            parsed = []
            for s in arrivals:
                sec = int(s.get("barvlDt", 0) or 0)
                line = SUBWAY_LINE_NAMES.get(str(s.get("subwayId", "")), "지하철")
                parsed.append({
                    "route": line,
                    "title": s.get("trainLineNm", f"{clean_name}역 방면"),
                    "rem_sec": sec,
                    "msg": s.get("arvlMsg2", "곧 도착"),
                    "is_live": True,
                })
            return sorted(parsed, key=lambda x: x["rem_sec"]), "live"
    except Exception:
        pass

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    hour = now_kst.hour
    is_rush = (7 <= hour <= 9) or (17 <= hour <= 20)
    headway_min = 4 if is_rush else 7
    rem_sec = (headway_min - (now_kst.minute % headway_min)) * 60 - now_kst.second
    if rem_sec < 30:
        rem_sec += headway_min * 60

    fallback = [
        {
            "route": "지하철",
            "title": f"{clean_name}역 다음 열차 (배차 {headway_min}분 기준 추정)",
            "rem_sec": rem_sec,
            "msg": "곧 도착",
            "is_live": False,
        }
    ]
    return fallback, "estimated"

# ---------------------------------------------------------
# 지쿠(GCOO) 요금제 최적화 (스탠다드 기준)
# ---------------------------------------------------------
def calc_gcoo(dist_km: float, speed_kmh: float, is_night: bool = False):
    unlock = 1200 if is_night else 800
    ride_min = (dist_km / speed_kmh) * 60
    time_cost = unlock + math.ceil(ride_min) * 180
    dist_cost = unlock + math.ceil(dist_km * 10) * 80 + math.ceil(ride_min) * 30
    if time_cost <= dist_cost:
        return ride_min, "분당 요금제", time_cost, dist_cost - time_cost
    return ride_min, "거리 우선 요금제", dist_cost, time_cost - dist_cost

# ---------------------------------------------------------
# 세션 상태 초기화
# ---------------------------------------------------------
for key, default in [
    ("origin", None),
    ("dest", None),
    ("search_mode", None),
    ("bus_cache", []),
    ("dest_route_nos", set()),
    ("subway_cache", []),
    ("subway_source", "none"),
    ("fetched_at", None),
    ("fetched_bus_stop_id", None),
    ("fetched_subway_name", None),
    ("fetched_kst", ""),
]:
    if key not in st.session_state:
        st.session_state[key] = default

# 사이드바: 설정
with st.sidebar:
    st.subheader("API 설정")
    default_tago = st.secrets.get("TAGO_API_KEY", "") if hasattr(st, "secrets") else ""
    default_seoul = st.secrets.get("SEOUL_SUBWAY_KEY", "sample") if hasattr(st, "secrets") else "sample"
    tago_key = st.text_input("TAGO 버스 인증키", value=default_tago, type="password")
    seoul_key = st.text_input("서울 지하철 키 (기본: sample)", value=default_seoul)

    st.divider()
    fare_type = st.radio("대중교통 요금 유형 (교통카드)", list(BUS_FARES.keys()), index=1)
    bus_fare = BUS_FARES[fare_type]
    subway_fare = SUBWAY_FARES[fare_type]
    transfer_fare = max(bus_fare, subway_fare)
    st.caption(f"버스 **{bus_fare:,}원** · 지하철 **{subway_fare:,}원** · 환승비 **0원**")

    st.divider()
    direct_bus_only = st.checkbox("도착지 경유 직통 버스만 표시 (권장)", value=True)
    walk_speed = st.slider("내 걸음 속도 (km/h)", 3.0, 7.0, 4.2, 0.1)
    gcoo_speed = st.slider("지쿠 평균 속도 (km/h)", 8.0, 22.0, 14.0, 0.5)
    is_night = st.checkbox("심야 시간대 (잠금해제 1,200원)", value=False)

# ---------------------------------------------------------
# 1초마다 자동 카운트다운되는 실시간 결과 영역
# ---------------------------------------------------------
@st.fragment(run_every=1)
def render_live_comparison(
    transit_mode, orig_name, dest_name, direct_km,
    bus_ride_km, orig_stop_dist_km, dest_stop_dist_km, orig_stop_name, dest_stop_name,
    subway_ride_km, orig_sub_dist_km, dest_sub_dist_km, orig_sub_name, dest_sub_name,
    include_gcoo, direct_bus_only, walk_speed, gcoo_speed, is_night, bus_fare, subway_fare, transfer_fare
):
    use_bus = transit_mode in ("지하철 + 버스", "버스 only")
    use_sub = transit_mode in ("지하철 + 버스", "지하철 only")

    fetched_at = st.session_state.fetched_at
    elapsed = int(time.time() - fetched_at) if fetched_at else 0

    bus_eta_min, bus_name = None, None
    sub_eta_min, sub_route = None, None

    if use_bus and st.session_state.bus_cache:
        dest_routes = st.session_state.dest_route_nos
        if direct_bus_only and dest_routes:
            filtered_buses = [
                a for a in st.session_state.bus_cache
                if str(a.get("routeno", "")).strip() in dest_routes
            ]
        else:
            filtered_buses = st.session_state.bus_cache

        if filtered_buses:
            bus_map = {}
            for idx, a in enumerate(filtered_buses):
                rem_sec = max(0, int(a.get("arrtime", 0)) - elapsed)
                m, s_rem = divmod(rem_sec, 60)
                t_str = f"{m}분 {s_rem:02d}초 후" if rem_sec > 0 else "곧 도착"
                label = f"{a.get('routeno')}번 — {t_str} ({a.get('arrprevstationcnt')}정거장 전)"
                bus_map[idx] = (label, a.get("routeno"), rem_sec / 60.0)
            b_idx = st.selectbox(
                "실시간 직통 버스" if (direct_bus_only and dest_routes) else "실시간 버스 (전체)",
                options=list(bus_map.keys()),
                format_func=lambda i: bus_map[i][0],
                key="live_bus_select",
            )
            _, bus_name, bus_eta_min = bus_map[b_idx]
        else:
            st.info("출발 정류장에서 도착지 근처로 바로 가는 직통 버스가 현재 없습니다. (지하철 또는 지쿠를 비교해 보세요)")

    if use_sub and st.session_state.subway_cache:
        sub_map = {}
        for idx, s in enumerate(st.session_state.subway_cache):
            rem_sec = max(0, int(s["rem_sec"]) - elapsed)
            m, s_rem = divmod(rem_sec, 60)
            t_str = f"{m}분 {s_rem:02d}초 후" if rem_sec > 0 else s["msg"]
            label = f"[{s['route']}] {s['title']} — {t_str}"
            sub_map[idx] = (label, s["route"], rem_sec / 60.0)
        s_title = "실시간 지하철" if st.session_state.subway_source == "live" else "지하철 (배차 간격 기준)"
        s_idx = st.selectbox(
            s_title,
            options=list(sub_map.keys()),
            format_func=lambda i: sub_map[i][0],
            key="live_sub_select",
        )
        _, sub_route, sub_eta_min = sub_map[s_idx]

    if st.session_state.fetched_kst:
        st.caption(f"조회 기준: {st.session_state.fetched_kst} (경과 {elapsed}초 · 1초마다 자동 감소)")

    results = []
    est_bus_ride_min = max(2.0, (bus_ride_km / 18.0) * 60)
    est_sub_ride_min = max(2.0, (subway_ride_km / 32.0) * 60)
    dest_bus_walk_min = (dest_stop_dist_km / walk_speed) * 60
    dest_sub_walk_min = (dest_sub_dist_km / walk_speed) * 60

    o_stop_txt = orig_stop_name or "출발 정류장"
    d_stop_txt = dest_stop_name or "도착 정류장"
    o_sub_txt = f"{orig_sub_name}역" if orig_sub_name else "출발역"
    d_sub_txt = f"{dest_sub_name}역" if dest_sub_name else "도착역"

    # 1) 도보 + 직통 버스
    if use_bus and bus_eta_min is not None:
        w_min = (orig_stop_dist_km / walk_speed) * 60
        if bus_eta_min > 0 and w_min <= bus_eta_min:
            wait = bus_eta_min - w_min
            results.append({
                "수단": f"도보 + {bus_name}번 버스",
                "시간": round(bus_eta_min + est_bus_ride_min + dest_bus_walk_min, 1),
                "비용": bus_fare,
                "상태": "탑승 가능",
                "경로": f"<b>{o_stop_txt}</b> 승차 ({bus_name}번) → <b>{d_stop_txt}</b> 하차",
                "상세": f"정류장 도보 {w_min:.1f}분 → 대기 {wait:.1f}분 → 버스 약 {est_bus_ride_min:.0f}분 → 하차 도보 {dest_bus_walk_min:.1f}분",
            })
        else:
            results.append({
                "수단": f"도보 + {bus_name}번 버스",
                "시간": None,
                "비용": bus_fare,
                "상태": "놓침",
                "경로": f"<b>{o_stop_txt}</b> 승차 ({bus_name}번) → <b>{d_stop_txt}</b> 하차",
                "상세": f"승차 도보 {w_min:.1f}분 > 버스 도착 {bus_eta_min:.1f}분 (지금 걸어가면 놓침)",
            })

    # 2) 도보 + 지하철
    if use_sub and sub_eta_min is not None:
        w_sub_min = (orig_sub_dist_km / walk_speed) * 60 + 2.0
        if sub_eta_min > 0 and w_sub_min <= sub_eta_min:
            wait = sub_eta_min - w_sub_min
            results.append({
                "수단": f"도보 + {sub_route}",
                "시간": round(sub_eta_min + est_sub_ride_min + dest_sub_walk_min + 1.5, 1),
                "비용": subway_fare,
                "상태": "탑승 가능",
                "경로": f"<b>{o_sub_txt}</b> 승차 ({sub_route}) → <b>{d_sub_txt}</b> 하차",
                "상세": f"역 도보(+개찰구) {w_sub_min:.1f}분 → 대기 {wait:.1f}분 → 열차 약 {est_sub_ride_min:.0f}분 → 하차 도보 {dest_sub_walk_min:.1f}분",
            })
        else:
            results.append({
                "수단": f"도보 + {sub_route}",
                "시간": None,
                "비용": subway_fare,
                "상태": "놓침",
                "경로": f"<b>{o_sub_txt}</b> 승차 ({sub_route}) → <b>{d_sub_txt}</b> 하차",
                "상세": f"역 도보(+개찰구) {w_sub_min:.1f}분 > 열차 도착 {sub_eta_min:.1f}분",
            })

    # 3) 버스 + 지하철 환승 (환승비 0원)
    if transit_mode == "지하철 + 버스" and bus_eta_min is not None and sub_eta_min is not None:
        w_min = (orig_stop_dist_km / walk_speed) * 60
        if bus_eta_min > 0 and w_min <= bus_eta_min:
            bus_to_sub_min = max(2.0, (orig_sub_dist_km / 18.0) * 60)
            transfer_wait_min = 4.0
            total_transfer_min = bus_eta_min + bus_to_sub_min + transfer_wait_min + est_sub_ride_min + dest_sub_walk_min + 1.5
            results.append({
                "수단": f"환승 ({bus_name}번 버스 + {sub_route})",
                "시간": round(total_transfer_min, 1),
                "비용": transfer_fare,
                "상태": "환승비 0원",
                "경로": f"<b>{o_stop_txt}</b> 승차({bus_name}번) → <b>{o_sub_txt}</b> 환승({sub_route}) → <b>{d_sub_txt}</b> 하차",
                "상세": f"버스 {bus_to_sub_min:.0f}분 → 환승 약 {transfer_wait_min:.0f}분 → 열차 약 {est_sub_ride_min:.0f}분 → 하차 도보 {dest_sub_walk_min:.1f}분",
            })

    # 4) 지쿠 단독 & 복합 경로
    if include_gcoo:
        ride_min, plan, cost, saved = calc_gcoo(direct_km, gcoo_speed, is_night)
        results.append({
            "수단": f"지쿠 단독 ({plan})",
            "시간": round(ride_min + 1.0, 1),
            "비용": cost,
            "상태": "즉시 출발",
            "경로": f"<b>{orig_name}</b> 출발 → <b>{dest_name}</b> 도착 (직행)",
            "상세": f"약 {direct_km:.1f}km 주행 {ride_min:.1f}분 · 반대 요금제 대비 {saved:,}원 절약",
        })

        if use_bus and bus_eta_min is not None:
            g_min, _, g_cost, _ = calc_gcoo(orig_stop_dist_km, gcoo_speed, is_night)
            if bus_eta_min > 0 and g_min + 1.0 <= bus_eta_min:
                results.append({
                    "수단": f"복합 (지쿠 + {bus_name}번 버스)",
                    "시간": round(bus_eta_min + est_bus_ride_min + dest_bus_walk_min, 1),
                    "비용": g_cost + bus_fare,
                    "상태": "탑승 가능",
                    "경로": f"<b>{orig_name}</b> → (지쿠) → <b>{o_stop_txt}</b> 승차({bus_name}번) → <b>{d_stop_txt}</b> 하차",
                    "상세": f"지쿠 {g_min+1:.1f}분({g_cost:,}원) → 대기 {bus_eta_min-(g_min+1):.1f}분 → 버스 약 {est_bus_ride_min:.0f}분 → 하차 도보 {dest_bus_walk_min:.1f}분",
                })

        if use_sub and sub_eta_min is not None:
            g_min, _, g_cost, _ = calc_gcoo(orig_sub_dist_km, gcoo_speed, is_night)
            if sub_eta_min > 0 and g_min + 3.0 <= sub_eta_min:
                results.append({
                    "수단": f"복합 (지쿠 + {sub_route})",
                    "시간": round(sub_eta_min + est_sub_ride_min + dest_sub_walk_min + 1.5, 1),
                    "비용": g_cost + subway_fare,
                    "상태": "탑승 가능",
                    "경로": f"<b>{orig_name}</b> → (지쿠) → <b>{o_sub_txt}</b> 승차({sub_route}) → <b>{d_sub_txt}</b> 하차",
                    "상세": f"역까지 지쿠 {g_min+1:.1f}분({g_cost:,}원) → 대기 {sub_eta_min-(g_min+3):.1f}분 → 열차 약 {est_sub_ride_min:.0f}분 → 하차 도보 {dest_sub_walk_min:.1f}분",
                })

    # 5) 도보 단독
    full_walk_min = (direct_km / walk_speed) * 60
    results.append({
        "수단": "도보 단독",
        "시간": round(full_walk_min, 1),
        "비용": 0,
        "상태": "무료",
        "경로": f"<b>{orig_name}</b> → <b>{dest_name}</b> (도보 직행)",
        "상세": f"내 걸음 속도({walk_speed} km/h) 기준 약 {direct_km:.1f}km",
    })

    valid_times = [r["시간"] for r in results if r["시간"] is not None]
    best_time = min(valid_times) if valid_times else None

    for r in results:
        is_best = r["시간"] == best_time
        card_cls = "result-card best-card" if is_best else "result-card"
        badge_cls = "badge badge-warn" if r["상태"] == "놓침" else "badge"
        time_txt = f"{r['시간']}분" if r["시간"] is not None else "탑승 불가"

        st.markdown(f"""
        <div class="{card_cls}">
            <div style="display:flex; justify-content:space-between; align-items:center;">
                <div>
                    <span class="{badge_cls}">{r['상태']}</span>
                    <strong>{r['수단']}</strong>
                </div>
                <div>
                    <strong style="font-size:17px; color:#111827;">{time_txt}</strong>
                    <span style="margin-left:8px; font-size:14px; font-weight:600; color:#2563EB;">{r['비용']:,}원</span>
                </div>
            </div>
            <div class="route-path">{r['경로']}</div>
            <div style="margin-top:6px; font-size:12px; color:#4B5563;">{r['상세']}</div>
        </div>
        """, unsafe_allow_html=True)

# ---------------------------------------------------------
# 화면 3: 출발지 / 도착지 대표 건물·장소 검색 화면
# ---------------------------------------------------------
if st.session_state.search_mode in ("origin", "dest"):
    target_label = "출발지" if st.session_state.search_mode == "origin" else "도착지"
    col_back, col_title = st.columns([1, 4])
    with col_back:
        if st.button("← 뒤로"):
            st.session_state.search_mode = None
            st.rerun()
    with col_title:
        st.subheader(f"{target_label} 대표 건물 검색")

    query = st.text_input(
        f"{target_label} 건물·장소 입력",
        placeholder="예: 부평고등학교, 삼산월드체육관, 부평역, 롯데백화점 중동점",
        label_visibility="collapsed",
    )
    if query.strip():
        try:
            results = search_landmarks(query.strip())
            if not results:
                st.info("검색된 대표 건물·장소가 없습니다. 학교, 역, 마트, 백화점 이름 등으로 검색해 보세요.")
            else:
                st.caption("대표 건물·장소를 선택하세요 (주변 정류장과 지하철역은 자동 연결됩니다)")
                for idx, item in enumerate(results):
                    if st.button(f"{item['name']}\n{item['addr']}", key=f"res_{idx}", use_container_width=True):
                        st.session_state[st.session_state.search_mode] = {
                            "name": item["name"],
                            "lat": item["lat"],
                            "lon": item["lon"],
                        }
                        st.session_state.search_mode = None
                        st.session_state.fetched_bus_stop_id = None
                        st.session_state.fetched_subway_name = None
                        st.rerun()
        except Exception as e:
            st.error(f"검색 중 오류가 발생했습니다: {e}")

# ---------------------------------------------------------
# 화면 1 & 화면 2: 메인 화면
# ---------------------------------------------------------
else:
    both_ready = st.session_state.origin is not None and st.session_state.dest is not None

    with st.container(border=True):
        if both_ready:
            c_in, c_swap = st.columns([5, 1])
            with c_in:
                if st.button(f"출발지 : {st.session_state.origin['name']}", use_container_width=True):
                    st.session_state.search_mode = "origin"
                    st.rerun()
                if st.button(f"도착지 : {st.session_state.dest['name']}", use_container_width=True):
                    st.session_state.search_mode = "dest"
                    st.rerun()
            with c_swap:
                st.write("")
                if st.button("⇅", help="출발지·도착지 교환", use_container_width=True):
                    st.session_state.origin, st.session_state.dest = st.session_state.dest, st.session_state.origin
                    st.session_state.fetched_bus_stop_id = None
                    st.session_state.fetched_subway_name = None
                    st.rerun()
        else:
            orig_text = f"출발지 : {st.session_state.origin['name']}" if st.session_state.origin else "출발지 대표 건물 입력"
            dest_text = f"도착지 : {st.session_state.dest['name']}" if st.session_state.dest else "도착지 대표 건물 입력"
            if st.button(orig_text, use_container_width=True):
                st.session_state.search_mode = "origin"
                st.rerun()
            if st.button(dest_text, use_container_width=True):
                st.session_state.search_mode = "dest"
                st.rerun()

    if not both_ready:
        points = []
        if st.session_state.origin:
            points.append({"lat": st.session_state.origin["lat"], "lon": st.session_state.origin["lon"]})
        if st.session_state.dest:
            points.append({"lat": st.session_state.dest["lat"], "lon": st.session_state.dest["lon"]})
        if not points:
            points = [{"lat": 37.5070, "lon": 126.7218}]
        st.map(pd.DataFrame(points), zoom=13)
        st.caption("출발지와 도착지의 대표 건물을 선택하면 주변 버스·지하철·지쿠를 자동 비교합니다.")
    else:
        orig, dest = st.session_state.origin, st.session_state.dest
        direct_km = max(0.2, haversine_km(orig["lat"], orig["lon"], dest["lat"], dest["lon"]) * 1.25)

        transit_mode = st.radio(
            "대중교통 설정",
            ["지하철 + 버스", "버스 only", "지하철 only"],
            horizontal=True,
            label_visibility="collapsed",
        )
        use_bus = transit_mode in ("지하철 + 버스", "버스 only")
        use_sub = transit_mode in ("지하철 + 버스", "지하철 only")

        col_opt1, col_opt2, col_opt3 = st.columns([2, 1, 1])
        with col_opt1:
            include_gcoo = st.toggle("지쿠(GCOO) 포함", value=True)
        with col_opt2:
            force_refresh = st.button("새로고침", use_container_width=True)
        with col_opt3:
            if st.button("초기화", use_container_width=True):
                st.session_state.origin = None
                st.session_state.dest = None
                st.session_state.fetched_bus_stop_id = None
                st.session_state.fetched_subway_name = None
                st.rerun()

        with st.expander("지도에서 위치 보기", expanded=False):
            st.map(pd.DataFrame([
                {"lat": orig["lat"], "lon": orig["lon"]},
                {"lat": dest["lat"], "lon": dest["lon"]},
            ]))

        orig_stop_dist_km, dest_stop_dist_km, bus_ride_km = 0.35, 0.35, direct_km
        orig_sub_dist_km, dest_sub_dist_km, subway_ride_km = 0.5, 0.5, direct_km
        orig_stop_name, dest_stop_name = "", ""
        orig_sub_name, dest_sub_name = "", ""
        auto_summary = []

        orig_stops = get_nearby_stops(tago_key, orig["lat"], orig["lon"]) if (use_bus and tago_key) else []
        dest_stops = get_nearby_stops(tago_key, dest["lat"], dest["lon"]) if (use_bus and tago_key) else []
        orig_subs = get_nearby_subway_stations(orig["lat"], orig["lon"]) if use_sub else []
        dest_subs = get_nearby_subway_stations(dest["lat"], dest["lon"]) if use_sub else []

        chosen_orig_stop = orig_stops[0] if orig_stops else None
        chosen_dest_stop = dest_stops[0] if dest_stops else None
        chosen_orig_sub = orig_subs[0] if orig_subs else None
        chosen_dest_sub = dest_subs[0] if dest_subs else None

        with st.expander("승·하차 정류장 / 지하철역 변경 (자동 선택됨)", expanded=False):
            if use_bus:
                c_s1, c_s2 = st.columns(2)
                with c_s1:
                    if orig_stops:
                        o_map = {f"{s.get('nodenm')} ({s['_dist_km']*1000:.0f}m)": s for s in orig_stops}
                        chosen_orig_stop = o_map[st.selectbox("승차 정류장", list(o_map.keys()))]
                    else:
                        st.caption("출발지 주변 정류장 없음")
                with c_s2:
                    if dest_stops:
                        d_map = {f"{s.get('nodenm')} ({s['_dist_km']*1000:.0f}m)": s for s in dest_stops}
                        chosen_dest_stop = d_map[st.selectbox("하차 정류장", list(d_map.keys()))]
                    else:
                        st.caption("도착지 주변 정류장 없음")

            if use_sub:
                c_sub1, c_sub2 = st.columns(2)
                with c_sub1:
                    if orig_subs:
                        os_map = {f"{s['name']}역 ({s['dist_km']*1000:.0f}m)": s for s in orig_subs}
                        chosen_orig_sub = os_map[st.selectbox("승차 지하철역", list(os_map.keys()))]
                    else:
                        manual_orig = st.text_input("승차 지하철역 직접 입력", placeholder="예: 굴포천, 부평")
                        if manual_orig.strip():
                            orig_sub_name = manual_orig.strip().removesuffix("역")
                with c_sub2:
                    if dest_subs:
                        ds_map = {f"{s['name']}역 ({s['dist_km']*1000:.0f}m)": s for s in dest_subs}
                        chosen_dest_sub = ds_map[st.selectbox("하차 지하철역", list(ds_map.keys()))]
                    else:
                        manual_dest = st.text_input("하차 지하철역 직접 입력", placeholder="예: 신중동, 구로")
                        if manual_dest.strip():
                            dest_sub_name = manual_dest.strip().removesuffix("역")

        # 버스 조회 + 도착지 경유 노선 수집
        if use_bus and tago_key:
            try:
                if chosen_orig_stop:
                    orig_stop_dist_km = max(0.05, chosen_orig_stop["_dist_km"] * 1.2)
                    orig_stop_name = str(chosen_orig_stop.get("nodenm", ""))
                if chosen_dest_stop:
                    dest_stop_dist_km = max(0.05, chosen_dest_stop["_dist_km"] * 1.2)
                    dest_stop_name = str(chosen_dest_stop.get("nodenm", ""))
                if orig_stop_name:
                    auto_summary.append(f"버스: {orig_stop_name} → {dest_stop_name or '도착지'}")
                if chosen_orig_stop and chosen_dest_stop:
                    bus_ride_km = max(
                        0.2,
                        haversine_km(
                            float(chosen_orig_stop["gpslati"]), float(chosen_orig_stop["gpslong"]),
                            float(chosen_dest_stop["gpslati"]), float(chosen_dest_stop["gpslong"])
                        ) * 1.25
                    )

                if chosen_orig_stop:
                    stop_id = str(chosen_orig_stop["nodeid"])
                    if force_refresh or st.session_state.fetched_bus_stop_id != stop_id:
                        st.session_state.bus_cache = get_realtime_bus_arrivals(tago_key, str(chosen_orig_stop["citycode"]), stop_id)
                        dest_routes = set()
                        for ds in dest_stops[:4]:
                            dest_routes.update(get_stop_route_numbers(tago_key, str(ds["citycode"]), str(ds["nodeid"])))
                        st.session_state.dest_route_nos = dest_routes
                        st.session_state.fetched_bus_stop_id = stop_id
                        st.session_state.fetched_at = time.time()
                        st.session_state.fetched_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%H:%M:%S")
                else:
                    st.session_state.bus_cache = []
            except Exception as e:
                st.warning(f"버스 조회 오류: {e}")

        # 지하철 조회
        if use_sub:
            if chosen_orig_sub:
                orig_sub_dist_km = max(0.05, chosen_orig_sub["dist_km"] * 1.2)
                orig_sub_name = chosen_orig_sub["name"]
            if chosen_dest_sub:
                dest_sub_dist_km = max(0.05, chosen_dest_sub["dist_km"] * 1.2)
                dest_sub_name = chosen_dest_sub["name"]
            if orig_sub_name:
                auto_summary.append(f"지하철: {orig_sub_name}역 → {dest_sub_name + '역' if dest_sub_name else '도착지'}")
            if chosen_orig_sub and chosen_dest_sub:
                subway_ride_km = max(
                    0.5,
                    haversine_km(
                        chosen_orig_sub["lat"], chosen_orig_sub["lon"],
                        chosen_dest_sub["lat"], chosen_dest_sub["lon"]
                    ) * 1.15
                )

            if orig_sub_name:
                if force_refresh or st.session_state.fetched_subway_name != orig_sub_name:
                    sub_list, src = get_subway_arrivals_safe(orig_sub_name, seoul_key)
                    st.session_state.subway_cache = sub_list
                    st.session_state.subway_source = src
                    st.session_state.fetched_subway_name = orig_sub_name
                    st.session_state.fetched_at = time.time()
                    st.session_state.fetched_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%H:%M:%S")
            else:
                st.session_state.subway_cache = []

        if auto_summary:
            st.markdown(f"<div class='sub-info'>자동 연결 · {' / '.join(auto_summary)}</div>", unsafe_allow_html=True)

        render_live_comparison(
            transit_mode, orig["name"], dest["name"], direct_km,
            bus_ride_km, orig_stop_dist_km, dest_stop_dist_km, orig_stop_name, dest_stop_name,
            subway_ride_km, orig_sub_dist_km, dest_sub_dist_km, orig_sub_name, dest_sub_name,
            include_gcoo, direct_bus_only, walk_speed, gcoo_speed, is_night, bus_fare, subway_fare, transfer_fare
        )
