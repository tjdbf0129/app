import math
import urllib.parse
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
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------
# 유틸리티: 거리 계산(하버사인) & 장소 검색(OpenStreetMap)
# ---------------------------------------------------------
def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

@st.cache_data(ttl=300)
def search_places(query: str):
    url = "https://nominatim.openstreetmap.org/search"
    params = {
        "q": query,
        "format": "json",
        "countrycodes": "kr",
        "limit": 6,
        "accept-language": "ko",
    }
    headers = {"User-Agent": "SmartMobilityApp/1.0"}
    res = requests.get(url, params=params, headers=headers, timeout=8)
    res.raise_for_status()
    return res.json()

# ---------------------------------------------------------
# TAGO API: 안전한 응답 파싱 + 주변 정류장 & 실시간 버스 ETA
# ---------------------------------------------------------
def get_clean_key(raw_key: str) -> str:
    return urllib.parse.unquote(raw_key.strip())

def parse_tago_items(data):
    if not isinstance(data, dict):
        return []
    response = data.get("response")
    if not isinstance(response, dict):
        return []
    body = response.get("body")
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
    return parse_tago_items(res.json())

def get_realtime_arrivals(api_key: str, city_code: str, node_id: str):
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
]:
    if key not in st.session_state:
        st.session_state[key] = default

# 사이드바: 개인 속도 및 API 설정
with st.sidebar:
    st.subheader("설정")
    default_key = st.secrets.get("TAGO_API_KEY", "") if hasattr(st, "secrets") else ""
    api_key = st.text_input("TAGO 인증키", value=default_key, type="password")
    walk_speed = st.slider("내 걸음 속도 (km/h)", 3.0, 7.0, 4.2, 0.1)
    gcoo_speed = st.slider("지쿠 평균 속도 (km/h)", 8.0, 22.0, 14.0, 0.5)
    is_night = st.checkbox("심야 시간대 (잠금해제 1,200원)", value=False)
    transit_fare = st.number_input("대중교통 요금 (원)", value=1500, step=50)

# ---------------------------------------------------------
# 화면 3: 출발지 / 도착지 관련 검색어 선택 화면
# ---------------------------------------------------------
if st.session_state.search_mode in ("origin", "dest"):
    target_label = "출발지" if st.session_state.search_mode == "origin" else "도착지"
    col_back, col_title = st.columns([1, 4])
    with col_back:
        if st.button("← 뒤로"):
            st.session_state.search_mode = None
            st.rerun()
    with col_title:
        st.subheader(f"{target_label} 검색")

    query = st.text_input(
        f"{target_label} 입력",
        placeholder="예: 부평역, 삼산체육관, 부평고등학교",
        label_visibility="collapsed",
    )
    if query.strip():
        try:
            results = search_places(query.strip())
            if not results:
                st.info("관련 검색어가 없습니다. 동 이름이나 역 이름으로 검색해 보세요.")
            else:
                st.caption("관련 검색어 중 선택하세요")
                for idx, item in enumerate(results):
                    short_name = item.get("display_name", "").split(",")[0]
                    full_addr = item.get("display_name", "")
                    if st.button(f"{short_name}\n({full_addr[:42]}...)", key=f"res_{idx}", use_container_width=True):
                        st.session_state[st.session_state.search_mode] = {
                            "name": short_name,
                            "lat": float(item["lat"]),
                            "lon": float(item["lon"]),
                        }
                        st.session_state.search_mode = None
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
                    st.rerun()
        else:
            orig_text = f"출발지 : {st.session_state.origin['name']}" if st.session_state.origin else "출발지 입력"
            dest_text = f"도착지 : {st.session_state.dest['name']}" if st.session_state.dest else "도착지 입력"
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
        st.caption("출발지와 도착지를 모두 입력하면 실시간 이동 비교 결과가 표시됩니다.")

    # 화면 2: 실행결과창
    else:
        orig = st.session_state.origin
        dest = st.session_state.dest

        direct_km = max(0.2, haversine_km(orig["lat"], orig["lon"], dest["lat"], dest["lon"]) * 1.25)

        col_opt1, col_opt2 = st.columns([2, 1])
        with col_opt1:
            include_gcoo = st.toggle("지쿠(GCOO) 포함", value=True)
        with col_opt2:
            if st.button("초기화", use_container_width=True):
                st.session_state.origin = None
                st.session_state.dest = None
                st.rerun()

        with st.expander("지도에서 위치 보기", expanded=False):
            st.map(pd.DataFrame([
                {"lat": orig["lat"], "lon": orig["lon"]},
                {"lat": dest["lat"], "lon": dest["lon"]},
            ]))

        # 출발지 & 도착지 주변 정류장 조회
        bus_eta_min = None
        bus_name = None
        orig_stop_dist_km = 0.35
        dest_stop_dist_km = 0.35
        bus_ride_km = direct_km

        if api_key:
            try:
                orig_stops = get_nearby_stops(api_key, orig["lat"], orig["lon"])
                dest_stops = get_nearby_stops(api_key, dest["lat"], dest["lon"])

                chosen_orig_stop = None
                chosen_dest_stop = None

                c_s1, c_s2 = st.columns(2)
                with c_s1:
                    if orig_stops:
                        o_map = {
                            f"{s.get('nodenm')} ({haversine_km(orig['lat'], orig['lon'], float(s['gpslati']), float(s['gpslong']))*1000:.0f}m)": s
                            for s in orig_stops
                        }
                        o_label = st.selectbox("승차 정류장 (출발지)", list(o_map.keys()))
                        chosen_orig_stop = o_map[o_label]
                        orig_stop_dist_km = max(
                            0.05,
                            haversine_km(orig["lat"], orig["lon"], float(chosen_orig_stop["gpslati"]), float(chosen_orig_stop["gpslong"])) * 1.2
                        )
                    else:
                        st.info("출발지 주변 정류장 없음")

                with c_s2:
                    if dest_stops:
                        d_map = {
                            f"{s.get('nodenm')} ({haversine_km(dest['lat'], dest['lon'], float(s['gpslati']), float(s['gpslong']))*1000:.0f}m)": s
                            for s in dest_stops
                        }
                        d_label = st.selectbox("하차 정류장 (도착지)", list(d_map.keys()))
                        chosen_dest_stop = d_map[d_label]
                        dest_stop_dist_km = max(
                            0.05,
                            haversine_km(dest["lat"], dest["lon"], float(chosen_dest_stop["gpslati"]), float(chosen_dest_stop["gpslong"])) * 1.2
                        )
                    else:
                        st.info("도착지 주변 정류장 없음")

                if chosen_orig_stop and chosen_dest_stop:
                    bus_ride_km = max(
                        0.2,
                        haversine_km(
                            float(chosen_orig_stop["gpslati"]), float(chosen_orig_stop["gpslong"]),
                            float(chosen_dest_stop["gpslati"]), float(chosen_dest_stop["gpslong"])
                        ) * 1.25
                    )

                if chosen_orig_stop:
                    arrivals = get_realtime_arrivals(api_key, str(chosen_orig_stop["citycode"]), str(chosen_orig_stop["nodeid"]))
                    if arrivals:
                        bus_map = {}
                        for a in arrivals:
                            sec = int(a.get("arrtime", 0))
                            m, s_rem = divmod(sec, 60)
                            label = f"{a.get('routeno')}번 — {m}분 {s_rem}초 후 도착 ({a.get('arrprevstationcnt')}정거장 전)"
                            bus_map[label] = (a.get("routeno"), sec / 60.0)
                        chosen_bus = st.selectbox("실시간 버스 선택", list(bus_map.keys()))
                        bus_name, bus_eta_min = bus_map[chosen_bus]
                    else:
                        st.info("승차 정류장에 현재 도착 예정인 버스가 없습니다.")
            except Exception as e:
                st.warning(f"실시간 버스 조회 오류: {e}")
        else:
            st.warning("사이드바 또는 Secrets에 TAGO 인증키를 넣으면 실시간 버스 ETA가 자동 연동됩니다.")

        # 비교 결과 계산
        results = []
        est_bus_ride_min = max(2.0, (bus_ride_km / 18.0) * 60)
        dest_walk_min = (dest_stop_dist_km / walk_speed) * 60

        if bus_eta_min is not None:
            walk_to_stop_min = (orig_stop_dist_km / walk_speed) * 60
            if walk_to_stop_min <= bus_eta_min:
                wait_min = bus_eta_min - walk_to_stop_min
                total_min = bus_eta_min + est_bus_ride_min + dest_walk_min
                results.append({
                    "수단": f"도보 + {bus_name}번 버스",
                    "시간": round(total_min, 1),
                    "비용": transit_fare,
                    "상태": "탑승 가능",
                    "상세": f"승차 도보 {walk_to_stop_min:.1f}분 → 대기 {wait_min:.1f}분 → 탑승 약 {est_bus_ride_min:.0f}분 → 하차 도보 {dest_walk_min:.1f}분",
                })
            else:
                results.append({
                    "수단": f"도보 + {bus_name}번 버스",
                    "시간": None,
                    "비용": transit_fare,
                    "상태": "놓침",
                    "상세": f"승차 도보 {walk_to_stop_min:.1f}분 > 버스 도착 {bus_eta_min:.1f}분 (지금 걸어가면 놓침)",
                })

        if include_gcoo:
            ride_min, plan, cost, saved = calc_gcoo(direct_km, gcoo_speed, is_night)
            results.append({
                "수단": f"지쿠 단독 ({plan})",
                "시간": round(ride_min + 1.0, 1),
                "비용": cost,
                "상태": "즉시 출발",
                "상세": f"약 {direct_km:.1f}km 주행 {ride_min:.1f}분 · 반대 요금제 대비 {saved:,}원 절약",
            })

            if bus_eta_min is not None:
                g_min, g_plan, g_cost, _ = calc_gcoo(orig_stop_dist_km, gcoo_speed, is_night)
                if g_min + 1.0 <= bus_eta_min:
                    wait_after = bus_eta_min - (g_min + 1.0)
                    results.append({
                        "수단": f"복합 (지쿠 + {bus_name}번 버스)",
                        "시간": round(bus_eta_min + est_bus_ride_min + dest_walk_min, 1),
                        "비용": g_cost + transit_fare,
                        "상태": "탑승 가능",
                        "상세": f"승차 지쿠 {g_min+1:.1f}분({g_cost:,}원) → 대기 {wait_after:.1f}분 → 버스 약 {est_bus_ride_min:.0f}분 → 하차 도보 {dest_walk_min:.1f}분",
                    })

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
