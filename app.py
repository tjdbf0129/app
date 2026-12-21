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

# ---------------------------------------------------------
# 유틸리티: 거리 계산 & 대표 건물/장소 검색 (버스정류장 제외)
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
    """버스 정류장을 제외하고 대표 건물·시설·역 위주로 검색"""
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
        # 버스 정류장 노드는 출발/도착 대표 건물 목록에서 제외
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
        short_addr = " ".join([p for p in region_parts if p]).strip()
        if not short_addr:
            short_addr = item.get("display_name", "")[:40]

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
    """1차 Overpass + 2차 Nominatim 백업으로 주변 지하철역 탐색"""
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
# TAGO 공통 파서 + 버스/지하철 API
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
    # 거리순 정렬
    for s in stops:
        s["_dist_km"] = haversine_km(lat, lon, float(s["gpslati"]), float(s["gpslong"]))
    return sorted(stops, key=lambda x: x["_dist_km"])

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

@st.cache_data(ttl=600)
def find_tago_subway_stations(api_key: str, station_name: str):
    url = "https://apis.data.go.kr/1613000/SubwayInfoService/getKwrdFndSubwaySttnList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "subwayStationName": station_name,
        "numOfRows": 10,
        "pageNo": 1,
        "_type": "json",
    }
    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()
    items = parse_tago_items(res.json())
    exact = [x for x in items if str(x.get("subwayStationName", "")).strip() == station_name]
    return exact if exact else items

def get_tago_subway_upcoming(api_key: str, station_name: str):
    stations = find_tago_subway_stations(api_key, station_name)
    if not stations:
        return []

    now_kst = datetime.now(timezone(timedelta(hours=9)))
    wd = now_kst.weekday()
    daily_code = "01" if wd < 5 else ("02" if wd == 5 else "03")
    now_sec = now_kst.hour * 3600 + now_kst.minute * 60 + now_kst.second

    upcoming = []
    url = "https://apis.data.go.kr/1613000/SubwayInfoService/getSubwaySttnAcctoSchdulList"

    for stn in stations[:2]:
        stn_id = stn.get("subwayStationId")
        route_name = stn.get("subwayRouteName", "지하철")
        if not stn_id:
            continue

        for up_down, dir_label in [("U", "상행/내선"), ("D", "하행/외선")]:
            try:
                params = {
                    "serviceKey": get_clean_key(api_key),
                    "subwayStationId": stn_id,
                    "dailyTypeCode": daily_code,
                    "upDownTypeCode": up_down,
                    "numOfRows": 200,
                    "pageNo": 1,
                    "_type": "json",
                }
                res = requests.get(url, params=params, timeout=10)
                res.raise_for_status()
                schduls = parse_tago_items(res.json())

                dir_next = []
                for sc in schduls:
                    dep = str(sc.get("depTime", "")).strip().zfill(6)
                    if len(dep) != 6 or not dep.isdigit():
                        continue
                    h, m, s = int(dep[:2]), int(dep[2:4]), int(dep[4:6])
                    dep_sec = h * 3600 + m * 60 + s
                    diff = dep_sec - now_sec
                    if 0 <= diff <= 3600:
                        dir_next.append({
                            "route": route_name,
                            "dir": dir_label,
                            "end_stn": sc.get("endSubwayStationNm", ""),
                            "dep_str": f"{h:02d}:{m:02d}",
                            "rem_sec": diff,
                        })
                dir_next.sort(key=lambda x: x["rem_sec"])
                upcoming.extend(dir_next[:2])
            except Exception:
                continue

    return sorted(upcoming, key=lambda x: x["rem_sec"])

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
    ("subway_cache", []),
    ("fetched_at", None),
    ("fetched_bus_stop_id", None),
    ("fetched_subway_name", None),
    ("fetched_kst", ""),
]:
    if key not in st.session_state:
        st.session_state[key] = default

# 사이드바: 개인 설정
with st.sidebar:
    st.subheader("API 설정")
    default_tago = st.secrets.get("TAGO_API_KEY", "") if hasattr(st, "secrets") else ""
    tago_key = st.text_input("TAGO 인증키 (버스·지하철 공통)", value=default_tago, type="password")

    st.divider()
    fare_type = st.radio("대중교통 요금 유형 (교통카드)", list(BUS_FARES.keys()), index=1)
    bus_fare = BUS_FARES[fare_type]
    subway_fare = SUBWAY_FARES[fare_type]
    transfer_fare = max(bus_fare, subway_fare)
    st.caption(f"버스 **{bus_fare:,}원** · 지하철 **{subway_fare:,}원** · 환승비 **0원**")

    st.divider()
    walk_speed = st.slider("내 걸음 속도 (km/h)", 3.0, 7.0, 4.2, 0.1)
    gcoo_speed = st.slider("지쿠 평균 속도 (km/h)", 8.0, 22.0, 14.0, 0.5)
    is_night = st.checkbox("심야 시간대 (잠금해제 1,200원)", value=False)

# ---------------------------------------------------------
# 1초마다 자동 카운트다운되는 실시간 결과 영역
# ---------------------------------------------------------
@st.fragment(run_every=1)
def render_live_comparison(
    transit_mode, direct_km, bus_ride_km, orig_stop_dist_km, dest_stop_dist_km,
    subway_ride_km, orig_sub_dist_km, dest_sub_dist_km, orig_sub_name,
    include_gcoo, walk_speed, gcoo_speed, is_night, bus_fare, subway_fare, transfer_fare
):
    use_bus = transit_mode in ("지하철 + 버스", "버스 only")
    use_sub = transit_mode in ("지하철 + 버스", "지하철 only")

    fetched_at = st.session_state.fetched_at
    elapsed = int(time.time() - fetched_at) if fetched_at else 0

    bus_eta_min, bus_name = None, None
    sub_eta_min, sub_label = None, None

    if use_bus and st.session_state.bus_cache:
        bus_map = {}
        for idx, a in enumerate(st.session_state.bus_cache):
            rem_sec = max(0, int(a.get("arrtime", 0)) - elapsed)
            m, s_rem = divmod(rem_sec, 60)
            t_str = f"{m}분 {s_rem:02d}초 후" if rem_sec > 0 else "곧 도착"
            label = f"{a.get('routeno')}번 — {t_str} ({a.get('arrprevstationcnt')}정거장 전)"
            bus_map[idx] = (label, a.get("routeno"), rem_sec / 60.0)
        b_idx = st.selectbox(
            "실시간 버스",
            options=list(bus_map.keys()),
            format_func=lambda i: bus_map[i][0],
            key="live_bus_select",
        )
        _, bus_name, bus_eta_min = bus_map[b_idx]

    if use_sub and st.session_state.subway_cache:
        sub_map = {}
        for idx, s in enumerate(st.session_state.subway_cache):
            rem_sec = max(0, int(s["rem_sec"]) - elapsed)
            m, s_rem = divmod(rem_sec, 60)
            t_str = f"{m}분 {s_rem:02d}초 후 ({s['dep_str']})" if rem_sec > 0 else "출발 시각 도달"
            end_str = f"{s['end_stn']}행" if s["end_stn"] else s["dir"]
            label = f"[{s['route']}] {end_str} — {t_str}"
            sub_map[idx] = (label, f"{s['route']} ({orig_sub_name}역)", rem_sec / 60.0)
        s_idx = st.selectbox(
            "지하철 (TAGO 시간표 기준)",
            options=list(sub_map.keys()),
            format_func=lambda i: sub_map[i][0],
            key="live_sub_select",
        )
        _, sub_label, sub_eta_min = sub_map[s_idx]

    if st.session_state.fetched_kst:
        st.caption(f"조회 기준: {st.session_state.fetched_kst} (경과 {elapsed}초 · 1초마다 자동 감소)")

    results = []
    est_bus_ride_min = max(2.0, (bus_ride_km / 18.0) * 60)
    est_sub_ride_min = max(2.0, (subway_ride_km / 32.0) * 60)
    dest_bus_walk_min = (dest_stop_dist_km / walk_speed) * 60
    dest_sub_walk_min = (dest_sub_dist_km / walk_speed) * 60

    # 1) 도보 + 버스
    if use_bus and bus_eta_min is not None:
        w_min = (orig_stop_dist_km / walk_speed) * 60
        if bus_eta_min > 0 and w_min <= bus_eta_min:
            wait = bus_eta_min - w_min
            results.append({
                "수단": f"도보 + {bus_name}번 버스",
                "시간": round(bus_eta_min + est_bus_ride_min + dest_bus_walk_min, 1),
                "비용": bus_fare,
                "상태": "탑승 가능",
                "상세": f"도보 {w_min:.1f}분 → 대기 {wait:.1f}분 → 버스 약 {est_bus_ride_min:.0f}분 → 하차 도보 {dest_bus_walk_min:.1f}분",
            })
        else:
            results.append({
                "수단": f"도보 + {bus_name}번 버스",
                "시간": None,
                "비용": bus_fare,
                "상태": "놓침",
                "상세": f"승차 도보 {w_min:.1f}분 > 버스 도착 {bus_eta_min:.1f}분",
            })

    # 2) 도보 + 지하철
    if use_sub and sub_eta_min is not None:
        w_sub_min = (orig_sub_dist_km / walk_speed) * 60 + 2.0
        if sub_eta_min > 0 and w_sub_min <= sub_eta_min:
            wait = sub_eta_min - w_sub_min
            results.append({
                "수단": f"도보 + {sub_label}",
                "시간": round(sub_eta_min + est_sub_ride_min + dest_sub_walk_min + 1.5, 1),
                "비용": subway_fare,
                "상태": "탑승 가능",
                "상세": f"역 도보 {w_sub_min:.1f}분 → 대기 {wait:.1f}분 → 열차 약 {est_sub_ride_min:.0f}분 → 하차 도보 {dest_sub_walk_min:.1f}분",
            })
        else:
            results.append({
                "수단": f"도보 + {sub_label}",
                "시간": None,
                "비용": subway_fare,
                "상태": "놓침",
                "상세": f"역 도보(+개찰구) {w_sub_min:.1f}분 > 열차 출발 {sub_eta_min:.1f}분",
            })

    # 3) 버스 + 지하철 환승 (환승비 0원)
    if transit_mode == "지하철 + 버스" and bus_eta_min is not None and sub_eta_min is not None:
        w_min = (orig_stop_dist_km / walk_speed) * 60
        if bus_eta_min > 0 and w_min <= bus_eta_min:
            bus_to_sub_min = max(2.0, (orig_sub_dist_km / 18.0) * 60)
            transfer_wait_min = 4.0
            total_transfer_min = bus_eta_min + bus_to_sub_min + transfer_wait_min + est_sub_ride_min + dest_sub_walk_min + 1.5
            results.append({
                "수단": f"환승 ({bus_name}번 버스 + {sub_label})",
                "시간": round(total_transfer_min, 1),
                "비용": transfer_fare,
                "상태": "환승비 0원",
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
                    "상세": f"지쿠 {g_min+1:.1f}분({g_cost:,}원) → 대기 {bus_eta_min-(g_min+1):.1f}분 → 버스 약 {est_bus_ride_min:.0f}분",
                })

        if use_sub and sub_eta_min is not None:
            g_min, _, g_cost, _ = calc_gcoo(orig_sub_dist_km, gcoo_speed, is_night)
            if sub_eta_min > 0 and g_min + 3.0 <= sub_eta_min:
                results.append({
                    "수단": f"복합 (지쿠 + {sub_label})",
                    "시간": round(sub_eta_min + est_sub_ride_min + dest_sub_walk_min + 1.5, 1),
                    "비용": g_cost + subway_fare,
                    "상태": "탑승 가능",
                    "상세": f"역까지 지쿠 {g_min+1:.1f}분({g_cost:,}원) → 대기 {sub_eta_min-(g_min+3):.1f}분 → 열차 약 {est_sub_ride_min:.0f}분",
                })

    # 5) 도보 단독
    full_walk_min = (direct_km / walk_speed) * 60
    results.append({
        "수단": "도보 단독",
        "시간": round(full_walk_min, 1),
        "비용": 0,
        "상태": "무료",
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
        placeholder="예: 부평고등학교, 삼산월드체육관, 부평역, 롯데마트 삼산점",
        label_visibility="collapsed",
    )
    if query.strip():
        try:
            results = search_landmarks(query.strip())
            if not results:
                st.info("검색된 대표 건물·장소가 없습니다. 학교, 역, 마트, 아파트 이름 등으로 검색해 보세요.")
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

    # 화면 1: 지도 표시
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

    # 화면 2: 실행결과창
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
        orig_sub_name = ""
        auto_summary = []

        if tago_key:
            orig_stops = get_nearby_stops(tago_key, orig["lat"], orig["lon"]) if use_bus else []
            dest_stops = get_nearby_stops(tago_key, dest["lat"], dest["lon"]) if use_bus else []
            orig_subs = get_nearby_subway_stations(orig["lat"], orig["lon"]) if use_sub else []
            dest_subs = get_nearby_subway_stations(dest["lat"], dest["lon"]) if use_sub else []

            chosen_orig_stop = orig_stops[0] if orig_stops else None
            chosen_dest_stop = dest_stops[0] if dest_stops else None
            chosen_orig_sub = orig_subs[0] if orig_subs else None
            chosen_dest_sub = dest_subs[0] if dest_subs else None

            # 정류장·지하철역은 자동 선택하되, 필요할 때만 펼쳐서 변경 가능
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
                            manual_orig = st.text_input("승차 지하철역 직접 입력", placeholder="예: 부평, 삼산체육관")
                            if manual_orig.strip():
                                orig_sub_name = manual_orig.strip().removesuffix("역")
                    with c_sub2:
                        if dest_subs:
                            ds_map = {f"{s['name']}역 ({s['dist_km']*1000:.0f}m)": s for s in dest_subs}
                            chosen_dest_sub = ds_map[st.selectbox("하차 지하철역", list(ds_map.keys()))]
                        else:
                            st.text_input("하차 지하철역 직접 입력", placeholder="예: 구로, 신도림")

            # 버스 거리 및 실시간 도착 조회
            if use_bus:
                try:
                    if chosen_orig_stop:
                        orig_stop_dist_km = max(0.05, chosen_orig_stop["_dist_km"] * 1.2)
                        auto_summary.append(f"버스: {chosen_orig_stop.get('nodenm')} → {chosen_dest_stop.get('nodenm') if chosen_dest_stop else '도착지'}")
                    if chosen_dest_stop:
                        dest_stop_dist_km = max(0.05, chosen_dest_stop["_dist_km"] * 1.2)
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
                            st.session_state.fetched_bus_stop_id = stop_id
                            st.session_state.fetched_at = time.time()
                            st.session_state.fetched_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%H:%M:%S")
                    else:
                        st.session_state.bus_cache = []
                except Exception as e:
                    st.warning(f"버스 조회 오류: {e}")

            # 지하철 거리 및 시간표 조회
            if use_sub:
                if chosen_orig_sub:
                    orig_sub_dist_km = max(0.05, chosen_orig_sub["dist_km"] * 1.2)
                    orig_sub_name = chosen_orig_sub["name"]
                    auto_summary.append(f"지하철: {orig_sub_name}역 → {chosen_dest_sub['name'] + '역' if chosen_dest_sub else '도착지'}")
                if chosen_dest_sub:
                    dest_sub_dist_km = max(0.05, chosen_dest_sub["dist_km"] * 1.2)
                if chosen_orig_sub and chosen_dest_sub:
                    subway_ride_km = max(
                        0.5,
                        haversine_km(
                            chosen_orig_sub["lat"], chosen_orig_sub["lon"],
                            chosen_dest_sub["lat"], chosen_dest_sub["lon"]
                        ) * 1.15
                    )

                if orig_sub_name:
                    try:
                        if force_refresh or st.session_state.fetched_subway_name != orig_sub_name:
                            st.session_state.subway_cache = get_tago_subway_upcoming(tago_key, orig_sub_name)
                            st.session_state.fetched_subway_name = orig_sub_name
                            st.session_state.fetched_at = time.time()
                            st.session_state.fetched_kst = datetime.now(timezone(timedelta(hours=9))).strftime("%H:%M:%S")
                    except Exception as e:
                        st.warning(f"지하철 조회 오류: {e}")
                else:
                    st.session_state.subway_cache = []

            if auto_summary:
                st.markdown(f"<div class='sub-info'>자동 연결 · {' / '.join(auto_summary)}</div>", unsafe_allow_html=True)
        else:
            st.warning("사이드바 또는 Secrets에 TAGO 인증키를 넣어주세요.")

        render_live_comparison(
            transit_mode, direct_km, bus_ride_km, orig_stop_dist_km, dest_stop_dist_km,
            subway_ride_km, orig_sub_dist_km, dest_sub_dist_km, orig_sub_name,
            include_gcoo, walk_speed, gcoo_speed, is_night, bus_fare, subway_fare, transfer_fare
        )
