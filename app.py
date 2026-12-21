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
# 유틸리티: 거리 계산 & 장소/주변 지하철역 검색(OSM)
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

@st.cache_data(ttl=300)
def get_nearby_subway_stations(lat: float, lon: float, radius_m: int = 1500):
    query = f"""
    [out:json][timeout:8];
    node["railway"="station"]["name"](around:{radius_m},{lat},{lon});
    out body;
    """
    try:
        res = requests.post(
            "https://overpass-api.de/api/interpreter",
            data={"data": query},
            timeout=10,
        )
        res.raise_for_status()
        elements = res.json().get("elements", [])
        seen = {}
        for el in elements:
            raw_name = el.get("tags", {}).get("name", "").strip()
            if not raw_name:
                continue
            clean_name = raw_name[:-1] if raw_name.endswith("역") and len(raw_name) > 1 else raw_name
            dist = haversine_km(lat, lon, el["lat"], el["lon"])
            if clean_name not in seen or dist < seen[clean_name]["dist_km"]:
                seen[clean_name] = {
                    "name": clean_name,
                    "lat": el["lat"],
                    "lon": el["lon"],
                    "dist_km": dist,
                }
        return sorted(seen.values(), key=lambda x: x["dist_km"])[:6]
    except Exception:
        return []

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
        "pageNo
