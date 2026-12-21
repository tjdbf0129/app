import math
import urllib.parse
import requests
import streamlit as st
import pandas as pd

# 페이지 기본 설정 (깔끔한 화이트 테마)
st.set_page_config(page_title="실시간 이동 최적화", layout="centered")

st.markdown("""
<style>
    .block-container { padding-top: 2rem; max-width: 720px; }
    .metric-card {
        border: 1px solid #E5E7EB;
        border-radius: 10px;
        padding: 14px 16px;
        margin-bottom: 10px;
        background-color: #FFFFFF;
    }
    .best-card {
        border: 2px solid #2563EB;
        background-color: #F8FAFC;
    }
    .tag {
        display: inline-block;
        padding: 2px 8px;
        border-radius: 999px;
        font-size: 12px;
        font-weight: 600;
        background-color: #EFF6FF;
        color: #1D4ED8;
        margin-right: 6px;
    }
    .warn-tag {
        background-color: #FEF2F2;
        color: #B91C1C;
    }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------
# TAGO API 호출 함수
# ---------------------------------------------------------
def get_clean_key(raw_key: str) -> str:
    return urllib.parse.unquote(raw_key.strip())

def search_bus_stops(api_key: str, city_code: str, stop_name: str):
    url = "https://apis.data.go.kr/1613000/BusSttnInfoInqireService/getSttnNoList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "cityCode": city_code,
        "nodeNm": stop_name,
        "numOfRows": 20,
        "pageNo": 1,
        "_type": "json",
    }
    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()
    data = res.json()
    items = data.get("response", {}).get("body", {}).get("items", "")
    if not items:
        return []
    item_list = items.get("item", [])
    return [item_list] if isinstance(item_list, dict) else item_list

def get_realtime_arrivals(api_key: str, city_code: str, node_id: str):
    url = "https://apis.data.go.kr/1613000/ArvlInfoInqireService/getSttnAcctoArvlPrearngeInfoList"
    params = {
        "serviceKey": get_clean_key(api_key),
        "cityCode": city_code,
        "nodeId": node_id,
        "numOfRows": 30,
        "pageNo": 1,
        "_type": "json",
    }
    res = requests.get(url, params=params, timeout=10)
    res.raise_for_status()
    data = res.json()
    items = data.get("response", {}).get("body", {}).get("items", "")
    if not items:
        return []
    item_list = items.get("item", [])
    arrivals = [item_list] if isinstance(item_list, dict) else item_list
    # 도착 예정 시간(초) 기준 오름차순 정렬
    return sorted(arrivals, key=lambda x: int(x.get("arrtime", 99999)))

# ---------------------------------------------------------
# 지쿠(GCOO) 요금 계산 함수 (스탠다드 기준)
# ---------------------------------------------------------
def calc_gcoo_best_plan(dist_km: float, speed_kmh: float, is_night: bool = False):
    unlock_fee = 1200 if is_night else 800
    ride_min = (dist_km / speed_kmh) * 60

    # 분당 요금제: 잠금해제 + 분당 180원
    time_plan_cost = unlock_fee + math.ceil(ride_min) * 180
    # 거리 우선 요금제: 잠금해제 + 100m당 80원 + 분당 30원
    dist_plan_cost = unlock_fee + math.ceil(dist_km * 10) * 80 + math.ceil(ride_min) * 30

    if time_plan_cost <= dist_plan_cost:
        best_plan = "분당 요금제"
        best_cost = time_plan_cost
        saved = dist_plan_cost - time_plan_cost
    else:
        best_plan = "거리 우선 요금제"
        best_cost = dist_plan_cost
        saved = time_plan_cost - dist_plan_cost

    return {
        "ride_min": ride_min,
        "best_plan": best_plan,
        "best_cost": best_cost,
        "saved": saved,
        "time_cost": time_plan_cost,
        "dist_cost": dist_plan_cost,
    }

# ---------------------------------------------------------
# 사이드바: 1회 설정 (API 키 & 개인 속도)
# ---------------------------------------------------------
with st.sidebar:
    st.subheader("기본 설정")
    default_key = st.secrets.get("TAGO_API_KEY", "") if hasattr(st, "secrets") else ""
    api_key = st.text_input("TAGO 인증키 (공공데이터포털)", value=default_key, type="password")

    st.divider()
    st.subheader("내 이동 기준")
    walk_speed = st.slider("내 평균 걸음 속도 (km/h)", 3.0, 7.0, 4.2, 0.1,
                           help="일반 성인 평균은 4.2 km/h입니다. 측정 전에는 기본값을 사용하세요.")
    gcoo_speed = st.slider("지쿠 예상 평균 속도 (km/h)", 8.0, 22.0, 14.0, 0.5,
                           help="신호 대기 포함 평균 속도. 11.25 km/h 초과 시 분당 요금제가 유리합니다.")
    is_night = st.checkbox("심야 시간대 (잠금해제 1,200원)", value=False)
    transit_fare = st.number_input("대중교통 기본 요금 (원)", value=1500, step=50)

# ---------------------------------------------------------
# 메인 화면
# ---------------------------------------------------------
st.title("실시간 버스 ETA · 지쿠 비교")
st.caption("실시간 버스 도착 시간과 내 걸음 속도, 지쿠 요금제를 바탕으로 실제 시간과 비용을 비교합니다.")

# 1. 정류장 검색 & 실시간 버스 조회
CITY_CODES = {
    "인천광역시 (23)": "23",
    "경기도 (31)": "31",
    "부산광역시 (21)": "21",
    "대구광역시 (22)": "22",
    "대전광역시 (25)": "25",
    "광주광역시 (24)": "24",
    "직접 입력": "CUSTOM",
}

col1, col2 = st.columns([1, 2])
with col1:
    city_label = st.selectbox("지역 선택", list(CITY_CODES.keys()), index=0)
    if CITY_CODES[city_label] == "CUSTOM":
        city_code = st.text_input("도시 코드 입력", value="23")
    else:
        city_code = CITY_CODES[city_label]
with col2:
    stop_query = st.text_input("출발 정류장 이름", placeholder="예: 부평역, 삼산체육관")

if "stops" not in st.session_state:
    st.session_state.stops = []
if "arrivals" not in st.session_state:
    st.session_state.arrivals = []

if st.button("정류장 검색", use_container_width=True):
    if not api_key:
        st.error("왼쪽 사이드바에 공공데이터포털 TAGO 인증키를 입력해 주세요.")
    elif not stop_query.strip():
        st.warning("정류장 이름을 입력해 주세요.")
    else:
        try:
            st.session_state.stops = search_bus_stops(api_key, city_code, stop_query.strip())
            st.session_state.arrivals = []
            if not st.session_state.stops:
                st.info("검색된 정류장이 없습니다. 정류장 이름 일부만 입력해 보세요.")
        except Exception as e:
            st.error(f"정류장 조회 실패: {e}")

selected_bus_eta_min = None
selected_bus_name = None

if st.session_state.stops:
    stop_options = {
        f"{s.get('nodenm')} (정류소번호: {s.get('nodeno', '-')})": s.get("nodeid")
        for s in st.session_state.stops
    }
    chosen_stop_label = st.selectbox("정류장 선택", list(stop_options.keys()))
    chosen_node_id = stop_options[chosen_stop_label]

    if st.button("실시간 버스 도착 정보 불러오기", type="primary", use_container_width=True):
        try:
            st.session_state.arrivals = get_realtime_arrivals(api_key, city_code, chosen_node_id)
            if not st.session_state.arrivals:
                st.info("현재 이 정류장에 도착 예정인 버스가 없습니다.")
        except Exception as e:
            st.error(f"실시간 도착 정보 조회 실패: {e}")

if st.session_state.arrivals:
    bus_options = {}
    for a in st.session_state.arrivals:
        route = a.get("routeno", "?")
        sec = int(a.get("arrtime", 0))
        prev = a.get("arrprevstationcnt", "?")
        mins, rem_sec = divmod(sec, 60)
        label = f"{route}번 — {mins}분 {rem_sec}초 후 도착 ({prev}정거장 전)"
        bus_options[label] = (route, sec / 60.0)

    chosen_bus_label = st.selectbox("비교할 실시간 버스 선택", list(bus_options.keys()))
    selected_bus_name, selected_bus_eta_min = bus_options[chosen_bus_label]

st.divider()

# 2. 구간 거리 및 옵션 입력
st.subheader("이동 구간 설정")
include_gcoo = st.toggle("지쿠(GCOO) 포함하여 비교하기", value=True)

c1, c2, c3 = st.columns(3)
with c1:
    dist_to_stop_km = st.number_input("정류장까지 거리 (km)", min_value=0.05, max_value=5.0, value=0.45, step=0.05)
with c2:
    bus_ride_min = st.number_input("버스 탑승 시간 (분)", min_value=1, max_value=120, value=14, step=1)
with c3:
    total_direct_km = st.number_input("목적지 직선/자전거 거리 (km)", min_value=0.3, max_value=20.0, value=3.2, step=0.1)

dest_walk_min = st.number_input("하차 후 목적지까지 도보 시간 (분)", min_value=0, max_value=60, value=3, step=1)

# ---------------------------------------------------------
# 3. 실시간 비교 결과 계산
# ---------------------------------------------------------
if selected_bus_eta_min is not None:
    st.divider()
    st.subheader("비교 결과")

    walk_to_stop_min = (dist_to_stop_km / walk_speed) * 60
    can_catch_by_walk = walk_to_stop_min <= selected_bus_eta_min

    results = []

    # (1) 도보 + 실시간 버스
    if can_catch_by_walk:
        wait_min = selected_bus_eta_min - walk_to_stop_min
        bus_total_min = selected_bus_eta_min + bus_ride_min + dest_walk_min
        results.append({
            "수단": f"도보 + {selected_bus_name}번 버스",
            "총 소요 시간": round(bus_total_min, 1),
            "실제 비용": transit_fare,
            "상세": f"정류장 도보 {walk_to_stop_min:.1f}분 → 대기 {wait_min:.1f}분 → 탑승 {bus_ride_min}분 → 하차 도보 {dest_walk_min}분",
            "상태": "탑승 가능"
        })
    else:
        results.append({
            "수단": f"도보 + {selected_bus_name}번 버스",
            "총 소요 시간": None,
            "실제 비용": transit_fare,
            "상세": f"정류장 도보 {walk_to_stop_min:.1f}분 소요 > 버스 도착 {selected_bus_eta_min:.1f}분 (지금 걸어가면 놓침)",
            "상태": "놓침"
        })

    # (2) 지쿠 옵션 포함 시: 지쿠 단독 & 지쿠+버스 복합
    if include_gcoo:
        # 지쿠 단독
        gcoo_direct = calc_gcoo_best_plan(total_direct_km, gcoo_speed, is_night)
        results.append({
            "수단": f"지쿠 단독 ({gcoo_direct['best_plan']})",
            "총 소요 시간": round(gcoo_direct["ride_min"] + 1.0, 1),  # 대여/반납 1분 포함
            "실제 비용": gcoo_direct["best_cost"],
            "상세": f"주행 {gcoo_direct['ride_min']:.1f}분 (+대여/반납 1분) · 반대 요금제 대비 {gcoo_direct['saved']:,}원 절약",
            "상태": "즉시 출발"
        })

        # 복합 경로: 지쿠로 정류장까지 이동 후 버스 탑승
        gcoo_to_stop = calc_gcoo_best_plan(dist_to_stop_km, gcoo_speed, is_night)
        gcoo_access_min = gcoo_to_stop["ride_min"] + 1.0
        if gcoo_access_min <= selected_bus_eta_min:
            wait_after_gcoo = selected_bus_eta_min - gcoo_access_min
            hybrid_total_min = selected_bus_eta_min + bus_ride_min + dest_walk_min
            results.append({
                "수단": f"복합 (지쿠 + {selected_bus_name}번 버스)",
                "총 소요 시간": round(hybrid_total_min, 1),
                "실제 비용": gcoo_to_stop["best_cost"] + transit_fare,
                "상세": f"지쿠 {gcoo_access_min:.1f}분({gcoo_to_stop['best_cost']:,}원) → 대기 {wait_after_gcoo:.1f}분 → 버스 {bus_ride_min}분",
                "상태": "놓칠 버스 탑승 가능" if not can_catch_by_walk else "탑승 가능"
            })

    # (3) 완전 도보
    full_walk_min = (total_direct_km / walk_speed) * 60
    results.append({
        "수단": "도보 단독",
        "총 소요 시간": round(full_walk_min, 1),
        "실제 비용": 0,
        "상세": f"내 걸음 속도({walk_speed} km/h) 기준 {total_direct_km} km 이동",
        "상태": "무료"
    })

    # 가장 빠른 수단 찾기
    valid_times = [r["총 소요 시간"] for r in results if r["총 소요 시간"] is not None]
    fastest_time = min(valid_times) if valid_times else None

    for r in results:
        is_best = (r["총 소요 시간"] == fastest_time)
        card_class = "metric-card best-card" if is_best else "metric-card"
        tag_class = "tag warn-tag" if r["상태"] == "놓침" else "tag"
        time_str = f"{r['총 소요 시간']}분" if r["총 소요 시간"] is not None else "탑승 불가"

        st.markdown(f"""
        <div class="{card_class}">
            <div style="display:flex; justify-content:space-between; align-items:center;">
                <div>
                    <span class="{tag_class}">{r['상태']}</span>
                    <strong>{r['수단']}</strong>
                </div>
                <div style="text-align:right;">
                    <span style="font-size:18px; font-weight:700; color:#111827;">{time_str}</span>
                    <span style="margin-left:10px; font-size:15px; color:#2563EB; font-weight:600;">{r['실제 비용']:,}원</span>
                </div>
            </div>
            <div style="margin-top:6px; font-size:13px; color:#4B5563;">{r['상세']}</div>
        </div>
        """, unsafe_allow_html=True)

    if include_gcoo:
        if gcoo_speed > 11.25:
            st.caption(f"요금제 팁: 현재 예상 속도({gcoo_speed} km/h)가 손익분기 속도(11.25 km/h)보다 빠르므로 **분당 요금제**가 유리합니다.")
        else:
            st.caption(f"요금제 팁: 현재 예상 속도({gcoo_speed} km/h)가 손익분기 속도(11.25 km/h) 이하이므로 **거리 우선 요금제**가 유리합니다.")
else:
    st.info("위에서 출발 정류장을 검색하고 실시간 버스를 선택하면, 즉시 시간·비용 비교 결과가 표시됩니다.")
