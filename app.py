def parse_tago_items(data):
    """TAGO API 응답에서 items가 문자열/빈 값일 때도 안전하게 리스트로 변환"""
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
