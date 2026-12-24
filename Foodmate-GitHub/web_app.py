# -*- coding: utf-8 -*-
"""
AI 食谱推荐助手 —— 网页版（零依赖）
=====================================
把 recipe_bot.py 包装成一个带界面的网页应用。
不用装任何库，Python 自带功能即可运行。
Key 直接用你在 recipe_bot.py 里填好的那份，不用重复填。

运行方法：
  1. 确保 recipe_bot.py 和本文件在同一个文件夹
  2. 右键 Run 本文件（web_app.py）
  3. 浏览器会自动打开；没自动打开就手动访问底部显示的地址
  4. 停止：在 PyCharm 控制台按 Ctrl + C

本次更新：
  · 修复用户发出的消息气泡不显示文字的问题
  · AI 回答按小标题 / 列表 / 卡片分区展示，层次更清楚
  · 一日三餐用醒目的餐次卡片展示
  · 新增「今日食谱」：一键设为今日食谱、增减菜品、调整分量、保存、导出；
    入口改为页面右侧悬浮按钮，更醒目
  · 问「第 N 周吃什么」时展示整周 7 天食谱，可按天切换后再设为今日食谱
"""
import os
import re
import sys
import json
import socket
import time
import webbrowser
import threading
import urllib.error
import urllib.parse
import urllib.request
try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:  # Python 3.6 没有 ThreadingHTTPServer，手动组合一个
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import socketserver

    class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
        daemon_threads = True
        allow_reuse_address = True

# 复用核心逻辑（Key、知识库、检索、调模型全在里面）
import recipe_bot

# ---------- 配置 ----------
HOST = "0.0.0.0"   # 绑定所有网卡，手机才能通过局域网访问；本机仍可用 localhost
PORT = 8765

PLAN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "today_recipe.json")
PLAN_LOCK = threading.Lock()
MEAL_KEYS = ("早餐", "午餐", "晚餐", "加餐")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "userdata")   # 按用户码保存的数据都放这里

# ============ 用户数据仓库：一个用户码一个 JSON 文件 ============
_USER_LOCK = threading.Lock()
_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{2,64}$")   # 只允许字母数字和 -_，防路径穿越


def _user_path(code):
    code = (code or "").strip()
    if not _CODE_RE.match(code):
        return None
    return os.path.join(DATA_DIR, code + ".json")


def _empty_user():
    return {"profile": None, "logs": [], "chat": [], "week_plan": None,
            "diet_days": {}, "transient": [], "week_start": None, "updated_at": None}


def load_user(code):
    path = _user_path(code)
    if not path:
        return dict(_empty_user(), exists=False, error="用户码格式不正确")
    try:
        with _USER_LOCK:
            if not os.path.exists(path):
                return dict(_empty_user(), exists=False)
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
        return {"profile": d.get("profile"), "logs": d.get("logs") or [],
                "chat": d.get("chat") or [], "week_plan": d.get("week_plan"),
                "diet_days": d.get("diet_days") or {}, "transient": d.get("transient") or [],
                "week_start": d.get("week_start"), "updated_at": d.get("updated_at"), "exists": True}
    except Exception as e:
        return dict(_empty_user(), exists=False, error=str(e))


def save_user(code, payload):
    """保存用户数据；未传的字段保留原值，避免前端 pushAccount 覆盖掉周食谱/饮食记录。"""
    path = _user_path(code)
    if not path:
        return {"ok": False, "error": "用户码格式不正确"}
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with _USER_LOCK:
            old = {}
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        old = json.load(f)
                except Exception:
                    old = {}
            data = {
                "profile": payload["profile"] if "profile" in payload else old.get("profile"),
                "logs": payload.get("logs") if "logs" in payload else (old.get("logs") or []),
                "chat": payload.get("chat") if "chat" in payload else (old.get("chat") or []),
                "week_plan": payload["week_plan"] if "week_plan" in payload else old.get("week_plan"),
                "diet_days": payload["diet_days"] if "diet_days" in payload else (old.get("diet_days") or {}),
                "transient": payload["transient"] if "transient" in payload else (old.get("transient") or []),
                "week_start": payload["week_start"] if "week_start" in payload else old.get("week_start"),
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def build_report_text(code):
    d = load_user(code)
    p = d.get("profile") or {}
    logs = d.get("logs") or []
    lines = ["Foodmate · 饮食周报", "=" * 30, f"健康ID：{code}",
             f"生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    if p:
        bits = []
        if p.get("gender"): bits.append(str(p["gender"]))
        if p.get("age"): bits.append(str(p["age"]) + "岁")
        if p.get("city"): bits.append(str(p["city"]))
        if p.get("constitution") and p["constitution"] != "不清楚": bits.append(str(p["constitution"]))
        lines.append("健康档案：" + (" · ".join(bits) if bits else "已填写"))
    else:
        lines.append("健康档案：未填写")
    lines.append("")
    if logs:
        week = [l for l in logs if time.time() - (l.get("time") or 0) / 1000 < 7 * 86400]
        show = (week or logs)[:20]
        lines.append(f"最近饮食记录（共 {len(show)} 餐）：")
        for l in show:
            t = l.get("time")
            stamp = time.strftime("%m-%d %H:%M", time.localtime(t / 1000)) if t else ""
            lines.append(f"  · {stamp}  {l.get('meal', '')}")
            for one in (l.get("lines") or [])[:2]:
                lines.append("      " + one)
    else:
        lines.append("最近饮食记录：还没有，去「饮食记录」记下第一餐吧～")
    # 与当日小结同源，按最近 7 天生成一周小结
    ws = weekly_summary(d.get("diet_days") or {}, p)
    lines += ["", "【本周饮食小结】", ws.get("summary") or ""]
    for s in (ws.get("suggestions") or []):
        lines.append("  · " + s)
    std = ws.get("profile_standards") or {}
    if std.get("avoid"):
        lines += ["", "【统一避雷 · 与今日推荐一致】"]
        for a in std["avoid"][:5]:
            lines.append("  · " + a)
    if std.get("standards"):
        lines += ["", "【每日量化目标】"]
        for s in std["standards"][:5]:
            lines.append("  · " + s)
    lines += ["", "（本报告由 Foodmate 自动整理，仅供食养参考，不替代医生面诊。）"]
    return "\n".join(lines)


# ============ 天气实时系统（Open-Meteo，免 Key）============
import urllib.request
from datetime import datetime, timedelta

_WMO = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇",
    51: "毛毛雨", 53: "小雨", 55: "中雨", 56: "冻雨", 57: "冻雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "阵雨", 81: "阵雨", 82: "强阵雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨",
}
_WEATHER_CACHE = {}
_WEATHER_LOCK = threading.Lock()

# 常用城市坐标兜底表：Open-Meteo 中文地名索引对部分城市（如「厦门」「泉州」）
# 只收「厦门市」「泉州市」，直接填简称会搜不到；内置坐标保证手动填城市必有实时天气。
_CITY_COORDS = {
    "厦门": (24.4798, 118.0894), "福州": (26.0745, 119.2965), "泉州": (24.8741, 118.6757),
    "漳州": (24.5135, 117.6471), "莆田": (25.4540, 119.0076), "宁德": (26.6655, 119.5485),
    "龙岩": (25.0755, 117.0175), "三明": (26.2654, 117.6366), "南平": (26.6395, 118.1787),
    "北京": (39.9042, 116.4074), "上海": (31.2304, 121.4737), "天津": (39.3434, 117.3616),
    "重庆": (29.5630, 106.5516), "广州": (23.1291, 113.2644), "深圳": (22.5431, 114.0579),
    "杭州": (30.2741, 120.1551), "南京": (32.0603, 118.7969), "苏州": (31.2989, 120.5853),
    "成都": (30.5728, 104.0668), "武汉": (30.5928, 114.3055), "西安": (34.3416, 108.9398),
    "长沙": (28.2282, 112.9388), "郑州": (34.7466, 113.6254), "济南": (36.6512, 117.1201),
    "青岛": (36.0671, 120.3826), "宁波": (29.8683, 121.5440), "温州": (27.9944, 120.6994),
    "合肥": (31.8206, 117.2272), "南昌": (28.6829, 115.8582), "昆明": (25.0389, 102.7183),
    "贵阳": (26.6470, 106.6302), "南宁": (22.8170, 108.3665), "海口": (20.0440, 110.1999),
    "三亚": (18.2528, 109.5119), "太原": (37.8706, 112.5489), "石家庄": (38.0428, 114.5149),
    "沈阳": (41.8057, 123.4315), "大连": (38.9140, 121.6147), "长春": (43.8171, 125.3235),
    "哈尔滨": (45.8038, 126.5349), "兰州": (36.0611, 103.8343), "西宁": (36.6171, 101.7782),
    "银川": (38.4872, 106.2309), "呼和浩特": (40.8426, 111.7492), "乌鲁木齐": (43.8256, 87.6168),
    "拉萨": (29.6525, 91.1721), "珠海": (22.2707, 113.5767), "佛山": (23.0218, 113.1219),
    "东莞": (23.0207, 113.7518), "中山": (22.5177, 113.3928), "惠州": (23.1116, 114.4162),
    "无锡": (31.4912, 120.3119), "常州": (31.8108, 119.9741), "厦门岛": (24.4798, 118.0894),
    "中国香港": (22.3193, 114.1694), "香港": (22.3193, 114.1694),
    "中国澳门": (22.1987, 113.5439), "澳门": (22.1987, 113.5439),
    "中国台湾": (25.0330, 121.5654), "台北": (25.0330, 121.5654),
}


def _norm_city(city):
    c = re.sub(r"\s+", "", str(city or "").strip())
    if len(c) > 2 and c.endswith("市"):
        c = c[:-1]
    return c


def _geocode_city(city):
    """返回 (latitude, longitude, 显示名)；内置城市优先，联网按 简称→+市→+县 逐级回退。"""
    key = _norm_city(city)
    if key in _CITY_COORDS:
        lat, lon = _CITY_COORDS[key]
        return lat, lon, city
    for q in (key, key + "市", key + "县", key + "区"):
        if not q:
            continue
        geo_url = ("https://geocoding-api.open-meteo.com/v1/search?name="
                   + urllib.parse.quote(q) + "&count=8&language=zh&format=json")
        try:
            with urllib.request.urlopen(geo_url, timeout=8) as r:
                g = json.loads(r.read().decode("utf-8"))
        except Exception:
            continue
        results = g.get("results") or []
        if not results:
            continue
        cn = [x for x in results if x.get("country_code") == "CN" or "中国" in str(x.get("country") or "")]
        res = (cn or results)[0]
        if res.get("latitude") is not None and res.get("longitude") is not None:
            return res["latitude"], res["longitude"], res.get("name", city)
    return None


def weather_of(city):
    """按城市取当前天气 + 未来7天预报，带当日缓存；失败返回 None。"""
    city = (city or "").strip() or "福州"
    now = datetime.now()
    ck = (_norm_city(city), now.strftime("%Y-%m-%d"))
    with _WEATHER_LOCK:
        if ck in _WEATHER_CACHE:
            return _WEATHER_CACHE[ck]
    try:
        geo = _geocode_city(city)
        if not geo:
            return None
        lat, lon, disp_city = geo
        fc_url = (f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
                  "&current=temperature_2m,relative_humidity_2m,weather_code,apparent_temperature"
                  "&daily=weather_code,temperature_2m_max,temperature_2m_min"
                  "&timezone=Asia%2FShanghai&forecast_days=7")
        with urllib.request.urlopen(fc_url, timeout=8) as r:
            f = json.loads(r.read().decode("utf-8"))
        cur = f.get("current") or {}
        daily = f.get("daily") or {}
        days = []
        for i, d in enumerate(daily.get("time") or []):
            code = (daily.get("weather_code") or [])[i] if i < len(daily.get("weather_code") or []) else 0
            days.append({
                "date": d,
                "code": code,
                "desc": _WMO.get(code, "多云"),
                "max": (daily.get("temperature_2m_max") or [None] * 7)[i],
                "min": (daily.get("temperature_2m_min") or [None] * 7)[i],
            })
        cc = cur.get("weather_code", 0)
        out = {
            "city": disp_city,
            "temp": cur.get("temperature_2m"),
            "feels": cur.get("apparent_temperature"),
            "humidity": cur.get("relative_humidity_2m"),
            "desc": _WMO.get(cc, "多云"),
            "code": cc,
            "days": days,
        }
        with _WEATHER_LOCK:
            _WEATHER_CACHE[ck] = out
        return out
    except Exception:
        return None


def weather_advice(w):
    """根据天气给一句话食养提示。"""
    if not w:
        return ""
    t = w.get("temp")
    desc = w.get("desc", "")
    tip = ""
    if t is not None and t <= 10:
        tip = "天冷，适合温热汤面、炖菜，少碰生冷冰饮～"
    elif t is not None and t >= 28:
        tip = "天气偏热，多补水，吃点清爽蔬果与清淡蒸煮更舒服～"
    elif any(k in desc for k in ("雨", "雪", "雾")):
        tip = "天气潮湿，饮食宜清淡温和，可加些祛湿的薏米、山药～"
    else:
        tip = "气温舒适，按平衡膳食搭配三餐就好～"
    return f"{w.get('city','')}当前 {w.get('temp','?')}℃ · {desc}，{tip}"


# ============ 推荐前确认的「短暂状态」选项（与档案长期状态区分）============
TRANSIENT_OPTIONS = [
    "经期", "饮酒", "久坐办公", "熬夜", "失眠",
    "感冒发烧", "腹泻/肠胃不适", "当天剧烈运动", "加班/出差外食",
    "孕期/哺乳期", "术后恢复", "情绪压力大/没胃口", "作息紊乱",
]

# 慢性病 / 过敏 → 饮食避雷与量化目标（依据《中国居民膳食指南2022》等权威出处）
_CHRONIC_ADVICE = {
    "高血压": ("控盐<5g/日，少咸菜腌制品加工肉，增富钾蔬果豆类（DASH）", "食盐<5g/日、钾充足"),
    "糖尿病": ("主食定量选低GI粗杂粮，先菜后肉后主食，控添加糖", "低GI、添加糖<25g"),
    "痛风": ("限高嘌呤（内脏/浓肉汤/部分海鲜），每日饮水≥2000ml，禁啤酒", "嘌呤受限、饮水≥2000ml"),
    "高尿酸血症": ("限高嘌呤，多饮水，控酒与含糖饮料", "嘌呤受限、饮水≥2000ml"),
    "高血脂": ("少油炸肥肉反式脂肪，多全谷豆类鱼类，控油25-30g", "烹调油25-30g/日"),
    "脂肪肝": ("控总能量与精制糖，减红肉内脏，增膳食纤维与优质蛋白", "控糖控油、减重"),
    "慢性胃炎": ("规律进餐、清淡温软，忌辛辣生冷过烫与空腹咖啡", "规律三餐、温软清淡"),
    "胃食管反流": ("忌辛辣咖啡过饱，晚餐不晚于睡前2-3小时，少食多餐", "睡前2-3h不进食"),
    "消化性溃疡": ("规律温软，避免辛辣、咖啡、酒精与非甾体抗炎药刺激", "规律进餐、避免刺激"),
    "慢性肾病": ("按分期限蛋白/钾/磷，优质蛋白优先，务必遵医嘱", "蛋白/钾/磷遵医嘱"),
    "便秘": ("增膳食纤维与饮水，多全谷蔬果，规律排便与活动", "蔬菜300-500g、足量饮水"),
    "贫血": ("补铁（瘦肉/动物血/深绿叶菜）配维C，饭后茶咖啡间隔", "铁+维C搭配"),
    "肥胖": ("控总能量、主食减精增粗、少油糖饮料，配合运动", "能量负平衡、不极端节食"),
    "超重": ("控总能量、少油少糖、规律三餐配合活动", "能量平衡"),
    "冠心病": ("低盐低脂、参考DASH，多蔬果全谷豆类坚果，控红肉", "盐<5g、低脂"),
    "骨质疏松": ("奶类300ml+/日、豆制品深绿叶菜、足量蛋白与维D", "钙充足、维D"),
    "肠易激综合征": ("规律进餐、记录诱因，减少高FODMAP与生冷辛辣", "低刺激、规律"),
    "甲状腺疾病": ("甲亢避高碘、甲减遵医嘱摄碘，保证优质蛋白", "碘遵医嘱"),
}
_ALLERGY_ADVICE = {
    "海鲜过敏": "禁用海鲜及海鲜调味，蛋白改禽蛋奶豆",
    "甲壳类过敏": "禁用虾蟹贝类，与鱼类过敏区分",
    "坚果过敏": "禁用坚果及坚果油，留意加工食品",
    "花生过敏": "严格避开花生/花生油/花生酱",
    "牛奶蛋白过敏": "禁用牛奶及乳制品，改豆浆/深度水解配方",
    "鸡蛋过敏": "禁用鸡蛋及含蛋制品",
    "乳糖不耐受": "选无乳糖奶或酸奶，分次少量",
    "麸质不耐": "避小麦大麦黑麦，改用米/玉米/藜麦/薯类",
    "乳糜泻": "严格无麸质饮食，防交叉污染",
    "大豆过敏": "避大豆及豆制品/酱油，蛋白改鱼禽蛋奶",
    "酒精不耐": "不饮酒，白水淡茶替代",
    "芒果过敏": "避芒果及果汁果干",
    "菠萝过敏": "避菠萝及果汁",
}
_TRANSIENT_ADVICE = {
    "经期": "补铁与优质蛋白，忌生冷冰饮，温热清淡（KB-040）",
    "饮酒": "多配水与蔬菜、避免空腹，之后清淡护肝（KB-043）",
    "久坐办公": "每小时起身活动，午餐多选清蒸清炒、加足蔬菜（KB-042）",
    "熬夜": "避夜间咖啡因与高糖夜宵，清淡不过饱（KB-041）",
    "失眠": "晚餐清淡、睡前2小时不进食，可温和牛奶小米粥（KB-041）",
    "感冒发烧": "清淡易消化、足量补水，忌生冷油腻（KB-044）",
    "腹泻/肠胃不适": "粥/汤面/蒸蛋等温软，补水补电解质（KB-044）",
    "当天剧烈运动": "补足优质蛋白与碳水，注意补水与电解质",
    "加班/出差外食": "外食选清蒸清炒、少油少盐，自备水果坚果",
    "孕期/哺乳期": "均衡增叶酸铁钙与优质蛋白，忌生食酒精，遵医嘱",
    "术后恢复": "足量优质蛋白与维C，清淡易消化，遵医嘱",
    "情绪压力大/没胃口": "少量多餐、温热开胃，避免靠甜食咖啡硬撑",
    "作息紊乱": "尽量规律三餐，别用夜宵替代正餐",
}
_SPECIAL_ADVICE = {
    "素食": "保证豆类/坚果/全谷补蛋白与铁锌B12，搭配维C促铁吸收",
    "减脂": "控总能量、优质蛋白与膳食纤维充足，主食减精增粗",
}


def _profile_avoid_standards(p):
    """根据档案算避雷、量化目标、近期提醒。"""
    p = p or {}
    avoid, standards, reminders = [], [], []
    for c in (p.get("chronic") or []):
        if c == "都没有":
            continue
        adv = _CHRONIC_ADVICE.get(c)
        if adv:
            avoid.append(f"{c}：{adv[0]}")
            standards.append(adv[1])
    for a in (p.get("allergy") or []):
        adv = _ALLERGY_ADVICE.get(a)
        if adv:
            avoid.append(f"{a}：{adv}")
    for sp in (p.get("special") or []):
        adv = _SPECIAL_ADVICE.get(sp)
        if adv:
            reminders.append(f"{sp}：{adv}")
    if not avoid:
        avoid.append("无特殊避雷 · 按《中国居民膳食指南(2022)》均衡搭配")
    if not standards:
        standards = ["食盐<5g/日", "烹调油25-30g/日", "蔬菜300-500g/日", "饮水1500-1700ml/日"]
    return avoid, standards, reminders


_ALLERGY_PATTERNS = {
    "海鲜过敏": r"鱼|虾|蟹|贝|海鲜|蚝|蛤|鱿鱼|鲍|参|紫菜|海带|鱼丸|巴沙鱼",
    "甲壳类过敏": r"虾|蟹|贝|甲壳|龙虾",
    "坚果过敏": r"核桃|杏仁|腰果|开心果|榛子|夏威夷果|坚果",
    "花生过敏": r"花生",
    "牛奶蛋白过敏": r"牛奶|酸奶|奶酪|奶油|鲜奶|乳酪",
    "鸡蛋过敏": r"蛋",
    "乳糖不耐受": r"牛奶|鲜奶|奶酪|奶油",
    "麸质不耐": r"面|馒头|馄饨|饺子|面包|大麦|黑麦|小麦|油条",
    "乳糜泻": r"面|馒头|馄饨|饺子|面包|大麦|黑麦|小麦|油条",
    "大豆过敏": r"豆腐|豆干|豆浆|豆花|毛豆|大豆|黄豆|酱油|腐竹|千张|豆皮",
    "酒精不耐": r"酒|料酒|啤酒|黄酒",
    "芒果过敏": r"芒果",
    "菠萝过敏": r"菠萝|凤梨",
}


def _seasonal_blocked(text, profile):
    """菜品/食材与用户档案避雷冲突时返回 True（安全层优先于时令层）"""
    p = profile or {}
    t = str(text or "")
    allergy = "、".join(p.get("allergy") or [])
    chronic = "、".join(p.get("chronic") or [])
    special = "、".join(p.get("special") or [])
    for a in (p.get("allergy") or []):
        pat = _ALLERGY_PATTERNS.get(a)
        if pat and re.search(pat, t):
            return True
    if "糖尿病" in chronic and re.search(r"冰糖|红枣|桂圆|蜂蜜|甜|糖|葡萄|荔枝|柿子", t):
        return True
    if any(k in chronic for k in ("痛风", "高尿酸")) and re.search(r"羊肉|浓汤|排骨|牛肉|海鲜|鱼|虾|内脏", t):
        return True
    if "慢性肾病" in chronic and re.search(r"排骨|浓汤|黑豆", t):
        return True
    if "素食" in special and re.search(r"羊肉|牛肉|排骨|鸡|鱼|虾|蟹|肉|鲈鱼|鲫鱼", t):
        return True
    return False


_SAFE_SWAPS = ["清炒时蔬", "香煎豆腐", "蒜蓉青菜", "清蒸南瓜", "白灼菜心", "番茄炒蛋", "冬瓜菌菇汤", "杂粮饭"]


def _sanitize_days_for_profile(days, profile):
    """档案修改后，对已锁定的一周菜谱做安全过滤：命中新避雷的菜品替换为安全菜。"""
    changed = []
    for day in (days or []):
        for meal_key in ("breakfast", "lunch", "dinner", "snack"):
            txt = str(day.get(meal_key) or "")
            if not txt:
                continue
            parts = [x.strip() for x in re.split(r"\s*\+\s*", txt) if x.strip()]
            kept = [x for x in parts if not _seasonal_blocked(x, profile)]
            removed = [x for x in parts if _seasonal_blocked(x, profile)]
            if not removed:
                continue
            safe = next((s for s in _SAFE_SWAPS if not _seasonal_blocked(s, profile)), "清炒时蔬")
            for _ in range(min(len(removed), 2)):
                if safe not in kept:
                    kept.append(safe)
            day[meal_key] = " + ".join(kept) if kept else safe
            changed.append({"meal": meal_key, "removed": "、".join(removed)})
    return changed


def _sync_seasonal_days(days, seasonal, profile):
    """按当前节气 + 实时天气，把当季食材同步进 7 天菜谱（安全避雷优先）。"""
    veg_pool = [v for v in seasonal["veg"] if not _seasonal_blocked(v, profile)]
    fruit_pool = [f for f in seasonal["fruit"] if not _seasonal_blocked(f, profile)]
    dish_pool = [d for d in seasonal["dishes"] if not _seasonal_blocked(d, profile)]
    if not dish_pool:
        dish_pool = ["清炒" + v for v in veg_pool[:4]] or ["蒜蓉时蔬", "豆腐菌菇汤"]
    term = seasonal["term"]
    w_tag = "、".join(seasonal["weather_tags"])
    reason = term + " · " + (w_tag + "食养" if w_tag and w_tag != "舒适" else "当季食养")
    applied = []
    used = set()
    idx = 0
    for m in days:
        txt = str(m.get("lunch") or "")
        chosen = None
        for off in range(len(dish_pool)):
            d = dish_pool[(idx + off) % len(dish_pool)]
            if d not in used and d not in txt:
                chosen = d
                idx = (idx + off + 1) % len(dish_pool)
                break
        if chosen:
            used.add(chosen)
            join = (" + " if " + " in txt else ("、" if txt and not txt.endswith(("、", "，")) else ""))
            m["lunch"] = (txt + join + "【" + term + "时令】" + chosen).strip()
            applied.append({"date": m.get("date"), "meal": "午餐", "dish": chosen, "reason": reason})
        snack = str(m.get("snack") or "")
        if fruit_pool and not any(f in snack for f in fruit_pool):
            fruit = fruit_pool[len(applied) % len(fruit_pool)]
            sjoin = (" + " if " + " in snack else ("、" if snack else ""))
            m["snack"] = (snack + sjoin + "当季水果·" + fruit).strip()
    return days, applied


def seasonal_prompt_text(weather=None):
    """给 AI 对话的节气时令 + 实时天气上下文（含权威出处编号）。"""
    s = recipe_bot.seasonal_context(weather)
    w = weather or {}
    w_desc = (f"{w.get('city','')}当前{w.get('temp','?')}℃·{w.get('desc','')}" if w else "暂未取到实时天气")
    lines = [
        f"当前节气：{s['term']}（{s['season']}季），气候标签：{'、'.join(s['weather_tags'])}；{w_desc}。",
        f"食养重点：{s['focus']}",
        f"当季蔬菜/食材：{'、'.join(s['veg'][:12])}",
        f"当季水果：{'、'.join(s['fruit'])}；当季蛋白：{'、'.join(s['protein'])}",
        f"推荐烹调：{s['cook']}",
        f"权威依据：见知识库 {'、'.join(s['kb'])}；出处 S31《中国居民膳食指南(2022)》准则三、S32 中国营养学会《传统节气与营养》、S33 二十四节气联合国非遗、S34《黄帝内经·四气调神大论》、S35「不时不食」。",
        "回答「吃什么/推荐食谱/当季食材」时须优先结合上述节气与天气，选用当季食材并说明与天气、节气的关系，可附出处编号。",
    ]
    return "\n".join(lines)


# ============ 对话式重新生成：把用户个性化诉求落到菜谱（需求1）============
# 每条规则：匹配用户原话 → 需要避开的做法/菜品词 → 可替换的清淡/适配菜 → 提醒文案
_EXTRA_PREF_RULES = [
    {"key": "清淡", "pat": r"清淡|少油|低脂|解腻|减脂|减肥|控油|轻食|不油腻|少盐",
     "avoid": ("炸", "烤", "红烧", "麻辣", "香锅", "火锅", "五花", "回锅", "糖醋", "油焖", "干锅", "肥牛", "肥肉", "卤", "干煸", "水煮", "酱"),
     "add": ["清蒸时蔬", "白灼青菜", "冬瓜汤", "清炒西兰花", "蒸蛋羹"],
     "remark": "已按你的『清淡少油』调整：优先蒸煮白灼，减少油炸红烧重口"},
    {"key": "降火", "pat": r"长痘|痘痘|祛痘|上火|降火|清火|口腔溃疡|嗓子疼|喉咙痛|牙龈|爆痘",
     "avoid": ("炸", "烤", "烧烤", "麻辣", "辣子", "香辣", "火锅", "辣椒", "水煮", "卤", "酱"),
     "add": ["冬瓜汤", "番茄蛋汤", "清炒西兰花", "凉拌黄瓜", "清蒸时蔬"],
     "remark": "已按你的『降火清润』调整：少辛辣油炸，多加清润蔬果"},
    {"key": "养胃", "pat": r"养胃|胃不舒服|胃疼|胃痛|胃胀|反酸|少辣|不辣|不吃辣|忌辣",
     "avoid": ("辣", "麻辣", "香辣", "酸辣", "炸", "冰"),
     "add": ["小米粥", "山药蒸蛋", "清蒸南瓜", "白灼青菜"],
     "remark": "已按你的『温和养胃』调整：少辛辣刺激，多选软烂温热"},
    {"key": "高纤", "pat": r"多蔬菜|多吃菜|高纤|膳食纤维|便秘|通便|蔬菜多一点",
     "avoid": (),
     "add": ["清炒时蔬", "凉拌菠菜", "蒜蓉西兰花", "番茄沙拉"],
     "remark": "已按你的『多蔬菜高纤』调整：每餐补一份深色蔬菜"},
    {"key": "素食", "pat": r"素食|吃素|不吃肉|全素|纯素",
     "avoid": ("鸡", "鸭", "猪", "牛", "羊", "鱼", "虾", "蟹", "肉", "排骨", "培根", "火腿", "牛排"),
     "add": ["香煎豆腐", "清炒时蔬", "香菇油菜", "凉拌豆干"],
     "remark": "已按你的『素食』调整：肉类换成豆制品与蔬菜"},
    {"key": "高蛋白", "pat": r"高蛋白|增肌|多蛋白|多补蛋白|健身",
     "avoid": (),
     "add": ["水煮鸡蛋", "嫩煎鸡胸", "清蒸鱼", "凉拌豆腐"],
     "remark": "已按你的『高蛋白』调整：每餐加一份优质蛋白"},
]


def _apply_extra_prefs(days, extra_prefs, reminders):
    """把对话里收集到的个性化诉求（清淡/降火/忌口等）落到一周菜谱上，返回实际生效的偏好说明。"""
    prefs = [str(x).strip() for x in (extra_prefs or []) if str(x).strip()]
    if not prefs:
        return [], []
    blob = "，".join(prefs)
    applied = []
    avoid_extra = []
    # 直接忌口：不吃XX / 不要XX / 忌XX
    for m in re.finditer(r"(?:不吃|不要|忌口|忌|别放|少放)([\u4e00-\u9fa5]{1,4})", blob):
        w = m.group(1)
        if w not in ("辣", "油", "糖", "盐", "肉", "饭", "油条"):
            avoid_extra.append(w)
    counter = 0
    for pref in prefs:
        matched = False
        for rule in _EXTRA_PREF_RULES:
            if not re.search(rule["pat"], pref):
                continue
            matched = True
            if rule["key"] in [a["key"] for a in applied]:
                continue
            avoid = list(rule["avoid"]) + avoid_extra
            add = list(rule["add"])
            hit = 0
            for day in days:
                for meal_key in ("breakfast", "lunch", "dinner", "snack"):
                    txt = str(day.get(meal_key) or "")
                    if not txt:
                        continue
                    parts = re.split(r"\s*[\+,，、/]\s*", txt)
                    kept, changed = [], False
                    for p in parts:
                        if any(w and w in p for w in avoid):
                            changed = True
                            continue
                        if p.strip():
                            kept.append(p.strip())
                    if changed:
                        for cand in add:
                            if cand not in txt and cand not in kept:
                                kept.append(cand)
                                break
                        day[meal_key] = " + ".join(kept)
                        hit += 1
                        counter += 1
                    elif rule["key"] in ("高纤", "高蛋白") and meal_key in ("lunch", "dinner"):
                        # 这类是「多加一份」，不冲突时直接补
                        cand = add[counter % len(add)]
                        if cand not in txt:
                            day[meal_key] = (txt + " + " + cand) if txt else cand
                            hit += 1
                            counter += 1
            if hit == 0:
                # 没有可替换的重口菜时，也在每天午/晚餐补一道适配的清淡菜，保证诉求看得见
                for di, day in enumerate(days):
                    for meal_key in ("lunch", "dinner"):
                        txt = str(day.get(meal_key) or "")
                        cand = add[di % len(add)]
                        if cand not in txt:
                            day[meal_key] = (txt + " + " + cand) if txt else cand
                            hit += 1
                            counter += 1
            applied.append({"key": rule["key"], "remark": rule["remark"], "changes": hit})
            if rule["remark"] not in reminders:
                reminders.append(rule["remark"])
            break
        if (not matched and len(pref) >= 2
                and not re.match(r"^(不吃|不要|忌口|忌|别放|少放)", pref)):
            note = "你的个性化需求：" + pref
            if note not in reminders:
                reminders.append(note)
    return applied, avoid_extra


def get_week_plan(code, profile, force=False, transient=None, weather=None, week_no=None, extra_prefs=None):
    """生成/读取一周食谱；一周内（自首次生成日起）除用户要求 force 外不再自动更换。"""
    d = load_user(code)
    today = datetime.now().date()
    start = d.get("week_start")
    saved = d.get("week_plan")
    try:
        start_dt = datetime.strptime(start, "%Y-%m-%d").date() if start else None
    except Exception:
        start_dt = None
    in_lock = bool(saved and start_dt and 0 <= (today - start_dt).days < 7)
    if in_lock and not force:
        plan = dict(saved)
        # 档案可能在上次生成后修改过：避雷/目标/提醒按最新档案实时重算，
        # 并对已锁定菜谱做安全过滤（新增过敏/慢病时立刻把冲突菜品替换掉），但保留本周主题与日期
        avoid, standards, profile_reminders = _profile_avoid_standards(profile)
        tr = transient if transient is not None else (d.get("transient") or [])
        reminders = list(profile_reminders)
        for t in tr:
            adv = _TRANSIENT_ADVICE.get(t)
            if adv:
                reminders.append(f"本次状态·{t}：{adv}")
        if weather:
            wa = weather_advice(weather)
            if wa:
                reminders.append("天气：" + wa)
        seasonal = recipe_bot.seasonal_context(weather)
        reminders.append(f"节气时令·{seasonal['term']}（{seasonal['season']}季）：" + seasonal["focus"])
        days = [dict(day) for day in (saved.get("days") or [])]
        sanitized = _sanitize_days_for_profile(days, profile)
        for ch in sanitized:
            reminders.append(f"已按最新档案替换冲突菜品（{ch['meal']}：{ch['removed']}）")
        plan["days"] = days
        plan["avoid"] = avoid
        plan["standards"] = standards
        plan["reminders"] = reminders
        plan["transient"] = tr
        plan["locked"] = True
        plan["days_left"] = 7 - (today - start_dt).days
        plan["weather"] = weather or plan.get("weather")
        if weather:
            plan["weather_advice"] = weather_advice(weather)
        # 展示用的节气时令按当前天气实时更新，同时按最新档案过滤当季推荐食材
        seasonal["veg"] = [v for v in seasonal["veg"] if not _seasonal_blocked(v, profile)]
        seasonal["fruit"] = [f for f in seasonal["fruit"] if not _seasonal_blocked(f, profile)]
        seasonal["dishes"] = [x for x in seasonal["dishes"] if not _seasonal_blocked(x, profile)]
        plan["seasonal"] = seasonal
        if sanitized or avoid != saved.get("avoid"):
            save_user(code, {"week_plan": plan})
        return plan

    # 生成新的一周
    if week_no is None:
        week_no = recipe_bot._current_week_no() if hasattr(recipe_bot, "_current_week_no") else 1
        # 用户主动点「重新生成」且未指定周次：顺延到下一套周主题，保证换来的是新食谱
        if force and saved and saved.get("week"):
            try:
                prev_week = int(saved.get("week") or 1)
                week_no = prev_week % 12 + 1
            except Exception:
                pass
    week_no = max(1, min(12, int(week_no)))
    target = [r for r in recipe_bot.RECIPES if r.get("week") == f"第{week_no}周"]
    if not target:
        target = [r for r in recipe_bot.RECIPES if r.get("week") == "第1周"]
    theme = str(target[0].get("theme") or "每周轮换").strip()
    days = []
    for r in target:
        days.append({
            "date": r.get("date"), "dow": r.get("dow"), "daytheme": r.get("daytheme") or "",
            "breakfast": str(r.get("breakfast") or "").strip(),
            "lunch": str(r.get("lunch") or "").strip(),
            "dinner": str(r.get("dinner") or "").strip(),
            "snack": str(r.get("snack") or "").strip(),
        })
    avoid, standards, reminders = _profile_avoid_standards(profile)
    tr = transient if transient is not None else (d.get("transient") or [])
    for t in tr:
        adv = _TRANSIENT_ADVICE.get(t)
        if adv:
            reminders.append(f"本次状态·{t}：{adv}")
    # 特色：结合节气时令 + 实时天气，把当季食材同步进 7 天菜谱（安全避雷优先）
    seasonal = recipe_bot.seasonal_context(weather)
    days, applied = _sync_seasonal_days(days, seasonal, profile)
    seasonal["applied"] = applied
    # 需求1：对话中收集的个性化诉求（清淡/降火/忌口等）落到菜谱
    extra_applied, extra_avoid = _apply_extra_prefs(days, extra_prefs, reminders)
    extra_prefs = [str(x).strip() for x in (extra_prefs or []) if str(x).strip()]
    if extra_prefs:
        summary_extra = "、".join(extra_prefs[:4])
    if weather:
        wa = weather_advice(weather)
        if wa:
            reminders.append("天气：" + wa)
    reminders.append(f"节气时令·{seasonal['term']}（{seasonal['season']}季）：" + seasonal["focus"])
    today_str = today.strftime("%Y-%m-%d")
    summary = (
        f"按你的档案，结合当下「{seasonal['term']}」节气与实时天气，"
        f"从 {today_str} 起算一周为你安排第{week_no}周（{theme}）7 天食谱，"
        f"已把当季食材同步进每天菜单；一周内不自动更换，需要调整随时跟小暖说～"
    )
    if extra_prefs:
        summary = summary[:-1] + "；已按你说的『" + summary_extra + "』做了调整～"
    plan = {
        "locked": False, "days_left": 7, "week": week_no, "week_title": f"第{week_no}周食谱",
        "theme": theme, "start_date": today_str, "transient": tr,
        "summary": summary, "days": days, "avoid": avoid, "standards": standards,
        "reminders": reminders, "weather": weather, "weather_advice": weather_advice(weather),
        "seasonal": seasonal, "extra_prefs": extra_prefs, "extra_applied": extra_applied,
    }
    save_user(code, {"week_plan": plan, "week_start": today_str, "transient": tr})
    return plan


# 各餐合理用餐时段与过晚阈值（依据《中国居民膳食指南(2022)》准则六：定时定量、三餐规律）
# (建议开始, 建议结束, 过晚判定点)，单位：当天分钟数
_MEAL_TIME_WINDOWS = {
    "早餐": (6 * 60 + 30, 8 * 60 + 30, 9 * 60 + 30),   # 建议 6:30-8:30，晚于 9:30 算过晚
    "午餐": (11 * 60 + 30, 13 * 60 + 30, 14 * 60),     # 建议 11:30-13:30，晚于 14:00 算过晚
    "晚餐": (18 * 60, 20 * 60, 20 * 60 + 30),          # 建议 18:00-20:00，晚于 20:30 算过晚
    "加餐": (10 * 60, 17 * 60, 21 * 60),               # 建议安排上午/下午，晚于 21:00 算过晚
}
# 委婉、鼓励式话术：(轻微偏晚, 明显偏晚)
_LATE_WORDING = {
    "早餐": (
        "早餐今天稍晚了一点点～下次试着早点起床，早点把早餐吃上，按时吃饭，一上午会更有精神（建议 6:30–8:30）。",
        "早餐今天吃得偏晚啦～下次早点起床、早点吃饭，按时吃上热乎的早餐，肠胃才舒服，上午也更有劲（建议 6:30–8:30）。",
    ),
    "午餐": (
        "午餐今天比平时稍晚一些～再忙也尽量按时吃饭，把午饭安排在 11:30–13:30，别让胃空太久哦。",
        "午餐今天吃得偏晚啦～忙归忙，还是要按时吃饭，尽量把午饭放在 11:30–13:30，两餐规律些更护胃。",
    ),
    "晚餐": (
        "晚餐今天略晚了一些～下次尽量早点吃晚饭，安排在 18:00–20:00 更合适，睡前 2 小时不进食，睡得也更踏实（KB-038）。",
        "晚餐今天吃得有点晚啦～下次早点吃晚饭吧，尽量安排在 18:00–20:00、清淡少油，别把饭拖到临睡前，肠胃也能好好休息（KB-038）。",
    ),
    "加餐": (
        "加餐时间偏晚了一点点～尽量把加餐挪到上午或下午，晚餐按时吃，夜里让肠胃歇一歇～",
        "这么晚还加餐呀～尽量把加餐放在白天，三餐按时吃、晚饭清淡些，太晚进食容易加重肠胃负担（KB-038）。",
    ),
}


def _parse_time_minutes(t):
    """把 'HH:MM' 转成当天分钟数；无效返回 None。"""
    try:
        parts = str(t or "").strip().split(":")
        if len(parts) < 2:
            return None
        h, m = int(parts[0]), int(parts[1])
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return None


# ---------- 饮食记录：营养定性画像 / 餐后感受 / 年轻人常吃食物（需求3）----------
# 说明：用户只填「吃了什么」没有称重份量，因此不编造精确热量/克数，
# 而是依据《中国食物成分表(第6版)》与膳食指南，按食物种类做定性画像（KB-059）。
_FOOD_GROUPS = [
    {"key": "staple", "label": "谷薯主食", "pat": r"米饭|饭|面条|面|粥|馒头|包子|饺子|馄饨|米粉|粉丝|年糕|红薯|土豆|玉米|燕麦|全麦|面包|饼|凉皮|河粉",
     "have": "主食有安排，能量有着落", "miss": "今天几乎没见到主食，记得给身体补点碳水，一拳头米饭/面条或一块红薯都行"},
    {"key": "protein", "label": "优质蛋白", "pat": r"鸡蛋|蛋羹|蛋|鸡胸|鸡肉|鸡腿|鸡翅|鱼|虾|蟹|贝|瘦肉|排骨|牛肉|羊肉|猪肉|豆腐|豆浆|豆干|千张|腐竹|牛奶|酸奶|奶酪|蛋白",
     "have": "优质蛋白落实到位，饱腹感和修复都够了", "miss": "今天蛋白质有点少，加个鸡蛋、一杯奶或一块豆腐就更稳了"},
    {"key": "veg", "label": "蔬菜", "pat": r"菜|蔬|西兰花|菠菜|番茄|西红柿|青菜|黄瓜|冬瓜|苦瓜|白菜|生菜|芹菜|茄子|豆角|菌|菇|木耳|海带|萝卜|彩椒|青椒|笋",
     "have": "有蔬菜打底，膳食纤维和维生素有着落", "miss": "今天蔬菜还没露面～餐餐来一份深色菜，300-500g更安心"},
    {"key": "fruit", "label": "水果", "pat": r"水果|苹果|香蕉|橙|橘|梨|葡萄|草莓|蓝莓|西瓜|桃|猕猴桃|樱桃|柚|芒果|菠萝|火龙果|荔枝",
     "have": "有水果补充，维生素C和水分都加分", "miss": "水果还没吃，随手来个苹果或橙子，200-350g刚刚好"},
    {"key": "dairy", "label": "奶豆坚果", "pat": r"牛奶|酸奶|奶酪|奶|豆浆|豆腐|豆干|坚果|花生|核桃|杏仁|腰果|芝麻",
     "have": "奶豆坚果有露面，钙和好脂肪补上了", "miss": "今天奶豆坚果偏少，加杯奶或一小把坚果更均衡"},
    {"key": "oil_sugar", "label": "高油高糖", "pat": r"炸|烤|烧烤|煎|薯条|薯片|蛋糕|甜点|冰淇淋|奶油|饼干|巧克力|奶茶|可乐|雪碧|果茶|甜饮|油条|肥肉|五花|火锅|麻辣|香锅|辣条",
     "have": "今天油炸/甜饮这类偏多一点，下一餐清淡些就平衡了", "miss": ""},
    {"key": "salt", "label": "加工高盐", "pat": r"火腿|香肠|培根|腊肉|咸菜|泡菜|腌|酸菜|午餐肉|罐头|辣条|方便面|泡面",
     "have": "有加工高盐食物，记得多喝点水，下一餐少盐少腌", "miss": ""},
]

# 餐后身体感受 → 口语化、温和建议
_FEELING_TIPS = {
    "吃撑了": "吃撑啦～下次试试把小碗换成小半碗、吃到七八分饱就停，胃会舒服很多。",
    "吃太急胃不适": "吃太急胃不舒服记住了～下次细嚼慢咽，别边刷手机边扒饭，饭后慢慢走两步。",
    "感觉上火": "感觉上火呀～接下来几餐少点辣和炸，多喝温水、多吃绿叶菜和梨，很快就会缓过来。",
    "辛辣流鼻涕": "吃辣流鼻涕很常见～下次微辣就好，喝点温水或牛奶能缓解不少。",
    "反酸烧心": "反酸烧心先别躺下，坐一会儿；下顿清淡点，晚餐别太晚太撑。",
    "犯困": "吃完就犯困，多半是主食或油糖偏多了～下次主食减一点、多点菜，饭后走一走。",
    "没吃饱": "没吃饱别硬扛，补份水果、酸奶或一个鸡蛋，下一餐提前点、主食给足。",
    "清爽舒服": "吃得清爽又舒服，这个状态特别棒，继续保持～",
}

# 年轻人常吃食物 → 不否定、给改良吃法的口语化建议
_YOUTH_FOOD_RULES = [
    (r"奶茶|果茶|含糖饮料|可乐|雪碧|甜饮|冰红茶|柠檬茶",
     "看到你点了甜甜的饮料～偶尔解馋完全没问题，下次试试三分糖/无糖，平时用白水或淡茶顶一顶，皮肤和体重都会感谢你。"),
    (r"烧烤|烤串|烤肉|撸串|烤鱼|炭火",
     "烧烤这顿吃得挺香吧～烤焦的部分尽量切掉，多配点生菜、青椒、番茄这类蔬果，一个月一两次就更安心啦。"),
    (r"泡面|方便面|桶面|速食面",
     "泡面赶时间对付一顿可以的～下次调料包少放一半，顺手卧个蛋、加把青菜，立马升级成一顿像样的饭。"),
    (r"蛋糕|甜点|冰淇淋|甜品|奶油|饼干|巧克力",
     "甜食让人开心～别天天当饭吃就好，挑小份、少奶油，和正餐错开吃，当天其他餐少点糖就平衡了。"),
    (r"炸鸡|炸串|薯条|油炸|鸡排|薯片|油条",
     "炸物香是香，就是油大了点～配杯无糖茶或一份清爽蔬菜解腻，这顿其他菜蒸煮清淡些，别有压力。"),
    (r"外卖|点餐|美团|饿了么",
     "外卖也能吃得聪明：备注少油少盐少糖，多点一份青菜或水果，尽量别当夜宵、睡前2小时就别点啦。"),
    (r"夜宵|宵夜|夜里吃|半夜吃|凌晨吃",
     "夜宵能少吃就少吃点～真饿了选杯温牛奶、一小把坚果或几个小番茄，顶饿又不给肠胃添负担。"),
]


def _nutrition_profile(blob):
    """按食物种类生成定性营养画像（不编造精确热量/克数）。"""
    items, labels_have, labels_miss = [], [], []
    oil_hits = 0
    for g in _FOOD_GROUPS:
        hit = bool(re.search(g["pat"], blob))
        if g["key"] in ("oil_sugar", "salt"):
            if hit:
                oil_hits += 1
                items.append({"label": g["label"], "level": "偏多", "text": g["have"]})
            continue
        if hit:
            labels_have.append(g["label"])
            items.append({"label": g["label"], "level": "到位", "text": g["have"]})
        else:
            labels_miss.append(g["label"])
            items.append({"label": g["label"], "level": "偏少", "text": g["miss"]})
    if labels_have and labels_miss:
        summary = "今天" + "、".join(labels_have) + "都有着落，再补一补" + "、".join(labels_miss[:2]) + "就更齐全啦～"
    elif labels_have:
        summary = "今天" + "、".join(labels_have) + "都吃到了，种类很齐全，继续保持～"
    else:
        summary = "记录内容还比较单一，尽量让主食、蛋白、蔬菜、水果都露个面～"
    if oil_hits:
        summary += " 不过油炸/甜饮/加工高盐这类偏多了一点，下一餐清淡些就平衡了。"
    return {
        "note": "你只填了吃了什么、没称份量，所以这里按食物种类做定性参考，不编造精确热量和克数；想要更准可以顺手记一下大概份量（如一碗/一个/一掌心）。",
        "items": items, "summary": summary,
        "sources": ["S38", "S37"],
    }


# 与「今日推荐」统一标准：按健康档案的慢病/过敏/长期偏好，对饮食记录做硬性避雷与量化提醒
_CHRONIC_RECORD_RULES = [
    ("高血压", r"咸菜|泡菜|腌|腊肉|火腿|香肠|培根|方便面|泡面|辣条|火锅|烧烤|重盐|酱料",
     "🩺 档案里有高血压：这顿加工高盐/重口食物偏多，控盐是重点（每日食盐<5g），多配新鲜蔬菜和白水，酱料少放一半～", "KB-019 / S1"),
    ("糖尿病", r"奶茶|甜饮|可乐|雪碧|蛋糕|甜点|糖果|冰糖|蜂蜜|白粥|稀饭|糯米|含糖",
     "🩺 档案里有糖尿病：甜饮和精制主食容易让血糖波动，下次换成无糖茶、主食粗细搭配，餐后慢慢走一走～", "KB-018 / S1"),
    ("痛风", r"啤酒|白酒|海鲜|虾|蟹|贝|内脏|浓汤|肉汤|火锅|羊肉|排骨",
     "🩺 档案里有痛风：这类高嘌呤食物和酒要少碰，多喝温水（每日≥2000ml）、多吃新鲜蔬菜，急性期更严格些～", "KB-024"),
    ("高尿酸血症", r"啤酒|白酒|海鲜|虾|蟹|贝|内脏|浓汤|肉汤|火锅|羊肉|排骨",
     "🩺 档案里高尿酸：高嘌呤和酒精容易加重负担，肉汤海鲜这顿先缓一缓，多喝白水、少喝含糖饮料～", "KB-024"),
    ("高血脂", r"肥肉|五花|油炸|炸鸡|薯条|油条|奶油|蛋糕|内脏|烧烤|猪油",
     "🩺 档案里有高血脂：油炸和肥肉饱和脂肪偏高，下次多用蒸煮、换点鱼虾豆制品和深色蔬菜～", "KB-026 / S1"),
    ("脂肪肝", r"酒|啤酒|奶茶|甜饮|可乐|炸|肥肉|夜宵|烧烤",
     "🩺 档案里有脂肪肝：酒精和含糖饮料最需要收一收，先把甜饮换白水，晚餐清淡七分饱就有帮助～", "KB-025 / S1"),
    ("肥胖/超重", r"炸|奶茶|甜饮|夜宵|蛋糕|吃撑|暴食|肥肉|可乐",
     "🩺 档案里标了肥胖/超重：不用饿肚子，先把油炸甜饮和夜宵减下来，主食减一点、蔬菜和蛋白给足更稳～", "KB-025"),
    ("冠心病", r"肥肉|五花|油炸|内脏|奶油|烧烤|咸菜|腌|火锅",
     "🩺 档案里有冠心病：少油少盐、避开肥肉和油炸，多蒸煮多蔬菜，具体遵医嘱～", "KB-026"),
    ("慢性胃炎", r"辣|麻|烧烤|冰|冷饮|咖啡|浓茶|泡面|空腹|油炸",
     "🩺 档案里有慢性胃炎：辛辣、冰饮和咖啡容易刺激胃，温热软烂、少量多餐更养胃～", "KB-028"),
    ("胃食管反流", r"辣|咖啡|浓茶|巧克力|薄荷|夜宵|吃撑|酒|躺",
     "🩺 档案里有胃食管反流：辛辣咖啡巧克力和夜宵尽量避开，晚餐别太晚太撑、饭后别马上躺～", "KB-028"),
    ("消化性溃疡", r"辣|咖啡|浓茶|酒|泡面|油炸|过烫",
     "🩺 档案里有消化性溃疡：少辣少酒少咖啡，规律温热软食，别让胃空太久～", "KB-028"),
    ("慢性肾病", r"咸菜|腌|腊肉|火腿|浓汤|黑豆|排骨|火锅|蛋白粉|烧烤",
     "🩺 档案里有慢性肾病：控盐、控蛋白，咸腌和浓汤尽量避开，具体限量请遵医嘱～", "S1"),
    ("肠易激综合征", r"辣|冰|奶茶|咖啡|油炸|生冷|豆类|洋葱",
     "🩺 档案里有肠易激：冰饮辛辣和油炸容易诱发不适，温热清淡、规律进餐更稳妥～", "KB-029"),
    ("骨质疏松", r"可乐|浓茶|咖啡|酒|咸菜|腌",
     "🩺 档案里有骨质疏松：少喝碳酸饮料和浓茶、控盐，日常给奶类、豆制品和深色菜留个位置～", "KB-027"),
]
_ALLERGY_RECORD_RULES = [
    ("海鲜过敏", r"鱼|虾|蟹|贝|海鲜|蚝|蛤|鱿鱼", "⚠️ 档案里填了海鲜过敏，记录里出现相关食材，一定要避开并留意调味料里的海鲜成分～", "KB-034"),
    ("甲壳类过敏", r"虾|蟹|贝|甲壳|龙虾|海鲜", "⚠️ 档案里甲壳类过敏，虾蟹贝类及海鲜调味料都要避开～", "KB-034"),
    ("坚果过敏", r"核桃|杏仁|腰果|开心果|坚果|巴旦木|榛子", "⚠️ 档案里坚果过敏，这类食材和含坚果点心要避开～", "S1"),
    ("花生过敏", r"花生|花生油|花生酱", "⚠️ 档案里花生过敏，花生及花生油、花生酱要严格避开～", "KB-033"),
    ("牛奶蛋白过敏", r"牛奶|酸奶|奶酪|奶粉|奶昔|拿铁|奶油", "⚠️ 档案里牛奶蛋白过敏，奶类和含奶制品要避开，补钙可咨询营养师选替代～", "S1"),
    ("乳糖不耐受", r"牛奶|鲜奶|奶昔|拿铁|冰淇淋", "⚠️ 档案里乳糖不耐受，普通牛奶可换成无乳糖奶或酸奶、豆浆～", "S1"),
    ("麸质不耐", r"面条|馒头|面包|饺子|包子|小麦|大麦|黑麦|蛋糕|饼干", "⚠️ 档案里麸质不耐，含小麦大麦的面食糕点要避开，改米/玉米/薯类～", "KB-031"),
    ("大豆过敏", r"豆腐|豆浆|豆干|腐竹|毛豆|黄豆|酱油|豆豉", "⚠️ 档案里大豆过敏，豆制品与含大豆调味要避开～", "KB-032"),
    ("酒精不耐", r"酒|啤酒|白酒|红酒|料酒", "⚠️ 档案里酒精不耐，含酒精的饮品和菜都先避开～", "KB-035"),
    ("芒果过敏", r"芒果", "⚠️ 档案里芒果过敏，芒果及果汁果干要避开～", "KB-036"),
    ("菠萝过敏", r"菠萝|凤梨", "⚠️ 档案里菠萝过敏，菠萝及果汁要避开～", "KB-036"),
]


def _profile_risk_suggestions(blob, profile):
    """当日/周报共用的档案硬约束：与「今日推荐」同一套避雷标准。"""
    p = profile or {}
    found, refs = [], set()
    chronic = p.get("chronic") or []
    allergy = p.get("allergy") or []
    special = p.get("special") or []
    for name, pat, tip, ref in _CHRONIC_RECORD_RULES:
        if name in chronic and re.search(pat, blob):
            found.append(tip)
            for one in re.split(r"\s*/\s*", ref):
                refs.add(one)
    for name, pat, tip, ref in _ALLERGY_RECORD_RULES:
        if name in allergy and re.search(pat, blob):
            found.append(tip)
            refs.add(ref)
    if "素食" in special and re.search(r"鸡|鸭|鱼|虾|蟹|肉|排骨|牛肉|羊肉|猪|火腿|培根", blob):
        found.append("🩺 档案里是素食：记录里出现荤食，下一餐用豆制品、菌菇和坚果补蛋白与铁锌～")
        refs.add("S1")
    if "减脂" in special and re.search(r"炸|奶茶|甜饮|蛋糕|夜宵|肥肉", blob):
        found.append("🩺 档案里在减脂：控总能量、优质蛋白和膳食纤维给足，主食减精增粗就好～")
        refs.add("S1")
    return found[:5], sorted(refs)


def _analysis_common(profile):
    """与「今日推荐」完全一致的避雷与量化目标，供当日小结、周报小结共用。"""
    avoid, standards, _reminders = _profile_avoid_standards(profile)
    return {"avoid": avoid, "standards": standards}


def analyze_diet_day(day_data, profile):
    """按日饮食记录分析：漏餐、逐餐时间合理性（委婉）、餐后感受、营养定性画像、年轻人常吃食物，给口语化建议。"""
    meals = ("早餐", "午餐", "晚餐", "加餐")
    rec = day_data.get("meals") or {}
    suggestions = []
    refs = []
    # 漏餐
    for m in ("早餐", "午餐", "晚餐"):
        item = rec.get(m) or {}
        if not str(item.get("text") or "").strip():
            if m == "早餐":
                suggestions.append("早餐还没记～早起吃口热乎的，上午更有精神；实在来不及也带个鸡蛋、牛奶或面包路上吃。")
            else:
                suggestions.append(f"{m}空着啦～三餐尽量定时定量，两餐间隔 4-6 小时，别让胃饿太久哦。")
            refs.append("KB-037")
    # 逐餐时间合理性：按用户填写的时间，检查每一顿是否在合理的时间，过晚给委婉话术
    time_ok = []
    late_cnt = 0
    last_min = -1
    for m in meals:
        item = rec.get(m) or {}
        if not str(item.get("text") or "").strip():
            continue
        mins = _parse_time_minutes(item.get("time"))
        if mins is None:
            continue
        if mins > last_min:
            last_min = mins
        win = _MEAL_TIME_WINDOWS.get(m)
        if not win:
            continue
        start, _end, late_at = win
        if mins > late_at:
            late_cnt += 1
            over = mins - late_at
            suggestions.append("⏰ " + _LATE_WORDING[m][1 if over > 60 else 0].replace("（KB-038）", ""))
            refs.append("KB-038" if m in ("晚餐", "加餐") else "KB-037")
        elif mins < start - 90:
            suggestions.append("⏰ " + m + "今天吃得比较早（" + str(item.get("time")) + "），定时定量就好，别间隔太久饿着下一餐哦。")
            refs.append("KB-037")
        else:
            time_ok.append(m)
    # 整体偏晚时补一句温和的作息鼓励
    if late_cnt >= 2 or last_min >= 21 * 60 + 30:
        suggestions.append("⏰ 今天整体用餐时间偏后一些～下次试着早点起床、按时吃饭，把三餐节奏慢慢往前调一调，身体会轻松很多，小暖陪你一点点来～")
        refs.append("KB-037")
    # 暴饮暴食关键词
    blob = " ".join(str((rec.get(m) or {}).get("text") or "") for m in meals)
    if re.search(r"吃撑|暴食|吃太多|撑死|加餐.*炸|夜里.*吃", blob):
        suggestions.append("这顿吃得偏多了些～下次慢一点、七八分饱就收，三餐大致按早3:中4:晚3来分配，胃会轻松很多。")
        refs.append("KB-039")
    # 餐后身体感受（需求3：用户自己填写的实际感受）
    feeling_seen = []
    for m in meals:
        item = rec.get(m) or {}
        feels = item.get("feels")
        if isinstance(feels, str):
            feels = [x.strip() for x in re.split(r"[,，、/]", feels) if x.strip()]
        for f in (feels or []):
            f = str(f).strip()
            if f and f in _FEELING_TIPS and f not in feeling_seen:
                if f == "清爽舒服":
                    suggestions.append("😊 " + _FEELING_TIPS[f])
                else:
                    suggestions.append("💬 " + f + "：" + _FEELING_TIPS[f])
                feeling_seen.append(f)
                refs.append("KB-060")
    # 营养定性画像（按食物种类，不编造精确数值）
    nutrition = _nutrition_profile(blob)
    if blob:
        suggestions.append("🧩 " + nutrition["summary"])
    refs.append("KB-059")
    # 年轻人常吃食物：不否定、给改良吃法
    youth_hit = []
    for pat, tip in _YOUTH_FOOD_RULES:
        if re.search(pat, blob):
            youth_hit.append(tip)
    for tip in youth_hit[:3]:
        suggestions.append("🍢 " + tip)
    if youth_hit:
        refs.append("KB-053")
    # 与「今日推荐」统一标准：结合档案（慢病/过敏/长期偏好）做硬性避雷提醒
    risk_tips, risk_refs = _profile_risk_suggestions(blob, profile)
    for tip in risk_tips:
        suggestions.insert(0, tip)
    refs.extend(risk_refs)
    # 蔬果不足
    if blob and not re.search(r"菜|蔬|西兰花|菠菜|番茄|青菜|水果|苹果|橙", blob):
        suggestions.append("记录里蔬菜水果偏少～明天餐餐加份蔬菜、来点应季水果，颜色丰富点更均衡。")
        refs.append("KB-037")
    if not suggestions:
        if time_ok:
            suggestions.append("三餐时间都在合适的区间，记录也挺规律～继续保持按时吃饭、少油少盐、足量饮水，小暖陪你慢慢把每一餐变好。")
        else:
            suggestions.append("三餐记录挺规律，继续保持定时定量、少油少盐、足量饮水～ 小暖陪你慢慢把每一餐变好。")
        refs.append("KB-037")
    src_map = {s["id"]: s for s in recipe_bot.DIET_SOURCES}
    used_src = [src_map[k] for k in ("S37", "S38", "S36") if k in src_map]
    return {"ok": True, "suggestions": suggestions, "refs": sorted(set(refs)),
            "nutrition": nutrition,
            "profile_standards": _analysis_common(profile),
            "feelings": feeling_seen,
            "youth_foods": len(youth_hit),
            "source": "《中国居民膳食指南(2022)》《中国食物成分表(第6版)》《外卖的现状与消费建议》 · 知识库 KB-037~060",
            "source_detail": used_src}


def _week_days_data(days_data):
    """取最近 7 天（含今天）的饮食记录；若近 7 天没记，则取最近 7 条有记录的日期。"""
    days = days_data or {}
    today = datetime.now().date()
    recent = []
    for i in range(7):
        key = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        if key in days:
            recent.append((key, days[key]))
    if recent:
        return recent
    keys = sorted([k for k in days.keys()
                   if re.match(r"^\d{4}-\d{2}-\d{2}$", str(k))], reverse=True)[:7]
    return [(k, days[k]) for k in keys]


def _weekly_nutrition_profile(recent, blob):
    """一周营养定性画像：按食物种类统计「本周有几天吃到」，同样不编造精确热量。"""
    n = len(recent)
    items, labels_have, labels_miss = [], [], []
    for g in _FOOD_GROUPS:
        hit_days = 0
        for _d, day in recent:
            rec = day.get("meals") or {}
            day_blob = " ".join(str((rec.get(m) or {}).get("text") or "") for m in ("早餐", "午餐", "晚餐", "加餐"))
            if re.search(g["pat"], day_blob):
                hit_days += 1
        if g["key"] in ("oil_sugar", "salt"):
            if hit_days:
                level = "偏多" if hit_days * 2 >= n else "偶尔"
                items.append({"label": g["label"], "level": level,
                              "text": f"本周有 {hit_days}/{n} 天出现，多配清淡饭菜就平衡啦"})
            continue
        level = "到位" if hit_days * 2 >= n else "偏少"
        if level == "到位":
            labels_have.append(g["label"])
        else:
            labels_miss.append(g["label"])
        items.append({"label": g["label"], "level": level,
                      "text": (f"本周 {hit_days}/{n} 天有吃到 · " + g["have"]) if level == "到位"
                              else (f"本周 {hit_days}/{n} 天有吃到 · " + g["miss"].replace("今天", "本周"))})
    if labels_have and labels_miss:
        summary = "本周" + "、".join(labels_have) + "大多有着落，再补一补" + "、".join(labels_miss[:2]) + "就更齐全啦～"
    elif labels_have:
        summary = "本周" + "、".join(labels_have) + "都吃到了，种类很齐全，继续保持～"
    else:
        summary = "记录内容还比较单一，尽量让主食、蛋白、蔬菜、水果都露个面～"
    return {
        "note": "按你填的食物种类做定性参考，不编造精确热量和克数；想更准可以顺手记一下大概份量。",
        "items": items, "summary": summary, "sources": ["S38", "S37"],
    }


def weekly_summary(days_data, profile):
    """周报小结：与「当日保存并分析」同源，把最近 7 天汇总成一周画像、发现与下周小目标。"""
    recent = _week_days_data(days_data)
    meals = ("早餐", "午餐", "晚餐", "加餐")
    blob_parts, miss_count = [], {}
    late_count, early_count, recorded_meals = 0, 0, 0
    feeling_seen, per_day_suggestions, refs = [], [], set()
    if recent:
        for _d, day in recent:
            rec = day.get("meals") or {}
            for m in meals:
                it = rec.get(m) or {}
                txt = str(it.get("text") or "").strip()
                if txt:
                    blob_parts.append(txt)
                    recorded_meals += 1
                    mins = _parse_time_minutes(it.get("time"))
                    win = _MEAL_TIME_WINDOWS.get(m)
                    if win and mins is not None:
                        if mins > win[2]:
                            late_count += 1
                        elif mins < win[0] - 90:
                            early_count += 1
                elif m in ("早餐", "午餐", "晚餐"):
                    miss_count[m] = miss_count.get(m, 0) + 1
                for f in (it.get("feels") or []):
                    f = str(f).strip()
                    if f in _FEELING_TIPS and f not in feeling_seen:
                        feeling_seen.append(f)
            a = analyze_diet_day({"meals": rec}, profile)
            for s in a.get("suggestions") or []:
                per_day_suggestions.append(s)
            for r in a.get("refs") or []:
                refs.add(r)
    blob = " ".join(blob_parts)
    nutrition = _weekly_nutrition_profile(recent, blob)
    n = len(recent)
    suggestions = []
    if not recent:
        suggestions.append("本周还没有饮食记录～去「饮食记录」记下今天四餐，周报就会慢慢丰富起来，小暖陪你一点点来～")
        summary = "还没有可分析的一周记录。"
    else:
        summary = f"本周记录了 {n} 天、共 {recorded_meals} 餐。" + nutrition["summary"]
        if miss_count:
            miss_txt = "、".join(f"{m}{c}天" for m, c in miss_count.items())
            summary += f" {miss_txt}没记全。"
        if late_count:
            summary += f" 有 {late_count} 餐吃得偏晚。"
        suggestions.append("🌟 " + (f"本周坚持记录了 {n} 天，这个习惯特别棒，小暖陪你慢慢把每一餐变好～"
                                    if n >= 3 else "这周开始记录啦～坚持记下去，变化会一点点看得见，小暖陪你慢慢来～"))
        if miss_count:
            worst = sorted(miss_count.items(), key=lambda x: -x[1])[:2]
            tip = "、".join(f"{m}有 {c} 天空着" for m, c in worst)
            suggestions.append("🍽 " + tip + "～三餐尽量定时定量，两餐间隔 4-6 小时；来不及就备个鸡蛋、牛奶或全麦面包。")
            refs.add("KB-037")
        if late_count:
            suggestions.append("⏰ 本周有 " + str(late_count) +
                               " 餐时间偏晚～下次试着早点起床、按时吃饭，晚餐尽量往前挪一点，身体会轻松很多。")
            refs.add("KB-037")
        if early_count:
            suggestions.append("⏰ 本周有几餐吃得比较早，定时定量就好，别让下一餐饿太久哦。")
            refs.add("KB-037")
        # 与「今日推荐」统一标准：把档案慢病/过敏/偏好硬约束放在周小结最前面
        risk_tips, risk_refs = _profile_risk_suggestions(blob, profile)
        for tip in risk_tips:
            suggestions.insert(1, tip.replace("这顿", "本周"))
        refs.update(risk_refs)
        if risk_tips:
            summary += " 已按你的健康档案（慢病/过敏/偏好）做重点提醒。"
        # 从每日建议里挑最高频的 2-3 条，避免与上面重复
        seen = set(" ".join(suggestions))
        counts = {}
        for s in per_day_suggestions:
            if s.startswith(("早餐还没记", "午餐空着", "晚餐空着", "今天",
                             "⏰ ", "🧩 ", "💬 ", "🍢 ", "🌟 ", "🍽 ", "🎯 ", "🩺 ", "⚠️ ")):
                continue
            counts[s] = counts.get(s, 0) + 1
        for s, _c in sorted(counts.items(), key=lambda x: -x[1]):
            if len(suggestions) >= 5:
                break
            if s in seen:
                continue
            suggestions.append(s)
            seen = set(" ".join(suggestions))
        for f in feeling_seen[:2]:
            if f != "清爽舒服" and len(suggestions) < 6:
                suggestions.append("💬 本周" + f + "：" + _FEELING_TIPS[f])
                refs.add("KB-060")
        for pat, tip in _YOUTH_FOOD_RULES:
            if len(suggestions) >= 6:
                break
            if re.search(pat, blob):
                suggestions.append("🍢 " + tip)
                refs.add("KB-053")
        # 下周一个小目标（只推一个最小可执行动作）
        weak = [it for it in nutrition["items"] if it.get("level") == "偏少"]
        if weak:
            goal = "下周一个小目标：每天给" + weak[0]["label"] + "留个位置，一点点补齐就好～"
        elif late_count:
            goal = "下周一个小目标：把三餐时间整体往前调 30 分钟，按时吃饭～"
        else:
            goal = "下周一个小目标：继续保持规律三餐、少油少盐、足量饮水～"
        suggestions.append("🎯 " + goal)
    src_map = {s["id"]: s for s in recipe_bot.DIET_SOURCES}
    used_src = [src_map[k] for k in ("S37", "S38", "S36") if k in src_map]
    return {
        "ok": True, "summary": summary, "nutrition": nutrition,
        "profile_standards": _analysis_common(profile),
        "suggestions": suggestions,
        "stats": {"days": n, "meals": recorded_meals, "miss": miss_count,
                  "late": late_count, "feelings": feeling_seen},
        "refs": sorted(refs),
        "source": "《中国居民膳食指南(2022)》《中国食物成分表(第6版)》《外卖的现状与消费建议》 · 知识库 KB-037~060",
        "source_detail": used_src,
    }


def get_lan_ip():
    """获取本机在局域网里的 IP，手机用这个地址访问"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))          # 不会真的发包，只是让系统选出口网卡
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip


# ---------------- 今日食谱的读写 ----------------
def _load_plan():
    try:
        with open(PLAN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _clean_plan(data):
    if not isinstance(data, dict):
        raise ValueError("食谱数据格式不正确")
    meals_in = data.get("meals")
    if not isinstance(meals_in, dict):
        meals_in = {}
    meals = {}
    for meal in MEAL_KEYS:
        arr = meals_in.get(meal)
        if not isinstance(arr, list):
            arr = []
        meals[meal] = [str(x).strip()[:120] for x in arr if str(x).strip()][:60]
    try:
        servings = float(data.get("servings", 1))
    except Exception:
        servings = 1.0
    servings = max(0.5, min(10.0, servings))
    return {
        "title": str(data.get("title") or "我的今日食谱")[:80],
        "date": str(data.get("date") or "")[:20],
        "servings": servings,
        "meals": meals,
        "savedAt": int(time.time() * 1000),
    }


def _save_plan(plan):
    data = json.dumps(plan, ensure_ascii=False, indent=2)
    tmp = PLAN_FILE + ".tmp"
    with PLAN_LOCK:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(tmp, PLAN_FILE)


# ---------------- 周食谱结构化 ----------------
def _is_week_query(question):
    """只有明确问“一周 / 第 N 周”时才返回整周计划，避免“今天吃什么”被展开成一周。"""
    q = str(question or "")
    if re.search(r"第\s*(?:\d+|[一二三四五六七八九十]+)\s*周", q):
        return True
    if re.search(r"(?:这|本|下|上|每)周|一周|整周|全周|周(?:食谱|菜单|安排)", q):
        return True
    # 默认也按一周推荐：含「吃什么/食谱/推荐/菜单/安排三餐」的题目也出整周卡片
    if re.search(r"吃什么|食谱|推荐|菜单|今天吃|今日吃|三餐|安排", q):
        return True
    return False


def _week_plan_from_context(context):
    """把 recipe_bot.get_recipe_context() 的文本转成前端可直接渲染的结构。

    兼容两种标题格式（旧版「初始食谱骨架 · 第N周」和新版「初始食谱 · 第N周（含…）」），
    日期行兼容「- 2026-12-19 周六（主题）」和「- 第1周期 第1天｜2026-12-19 周六（主题）」。
    """
    if not context:
        return None
    lines = str(context).splitlines()
    days = []
    cur = None
    week = None
    theme = ""
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        # 标题：兼容「初始食谱骨架 · 第N周 xxx」和「初始食谱 · 第N周（含…）」
        m = re.match(r"^【[^】]*?第\s*(\d+)\s*周[^】]*?】\s*$", s)
        if m:
            week = int(m.group(1))
            # 尝试从「第N周」后括号里取周主题；「含 N 个3天周期」这类不算主题
            tail = re.sub(r"^【[^】]*?第\s*\d+\s*周", "", s).strip("】 ")
            tail = re.sub(r"[（(]含\s*\d+\s*个.*?[）)]", "", tail).strip(" （）()")
            theme = tail if tail and "周期" not in tail else ""
            continue
        # 日期行：兼容「- 2026-12-19 周六（主题）：」和「- 第1周期 第1天｜2026-12-19 周六（主题）：」
        m = re.search(r"(\d{4}-\d{2}-\d{2})\s+(\S+?)\s*[（(](.*?)[）)]", s)
        if m and s.startswith(("-", "•")):
            cur = {
                "date": m.group(1),
                "dow": m.group(2).strip(),
                "daytheme": m.group(3).strip(),
                "title": "{} {} | {}".format(m.group(1), m.group(2).strip(), m.group(3).strip()),
                "meals": {meal: [] for meal in MEAL_KEYS},
            }
            days.append(cur)
            continue
        m = re.match(r"^(早餐|午餐|晚餐|加餐)\s*[:：]\s*(.+)$", s)
        if m and cur is not None:
            dishes = [x.strip() for x in re.split(r"\s*[+＋]\s*", m.group(2)) if x.strip()]
            cur["meals"][m.group(1)].extend(dishes)
    days = [d for d in days if any(d["meals"].values())]
    if not days:
        return None
    title = "第{}周 · {}".format(week, theme).strip(" ·") if week else "一周食谱"
    return {"week": week, "theme": theme, "title": title, "days": days}


# ---------------- 前端页面 ----------------
HTML_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover, maximum-scale=1.0, user-scalable=no">
<meta name="theme-color" content="#ffffff">
<meta name="apple-mobile-web-app-capable" content="yes">
<title>Foodmate · AI 暖心饮食规划师</title>
<style>
  :root{
    --bg:#faf6f0; --card:#ffffff; --brand:#e07a3f; --brand2:#f0a868;
    --ink:#3d3229; --muted:#8a7d6f; --line:#eee5da;
    --user:#e07a3f; --ai:#fff; --shadow:0 6px 24px rgba(120,80,40,.08);
    --safe-b:env(safe-area-inset-bottom, 0px);
  }
  *{box-sizing:border-box;margin:0;padding:0;-webkit-tap-highlight-color:transparent;}
  html,body{height:100%;}
  body{
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    background:linear-gradient(160deg,#fdf9f4 0%,#faf3ea 100%);
    color:var(--ink); display:flex; flex-direction:column;
    height:100vh; height:100dvh;   /* dvh 适配手机浏览器地址栏伸缩 */
    overflow:hidden;
  }
  button,input,select{font-family:inherit;}
  /* 顶栏 */
  header{
    display:flex; align-items:center; gap:12px; padding:12px 22px;
    padding-top:calc(12px + env(safe-area-inset-top, 0px));
    background:var(--card); border-bottom:1px solid var(--line); flex-shrink:0;
  }
  .logo{
    width:42px;height:42px;border-radius:50%;flex-shrink:0;
    background:linear-gradient(135deg,var(--brand2),var(--brand));
    display:flex;align-items:center;justify-content:center;
    font-size:22px; box-shadow:0 3px 10px rgba(224,122,63,.3);
  }
  .head-text{min-width:0;flex:1;}
  .title{font-size:17px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
  .title .role{font-size:13px;font-weight:400;color:var(--muted);}
  .subtitle{font-size:12px;color:var(--muted);margin-top:2px;}
  /* 今日食谱：侧边悬浮按钮 */
  .side-today-btn{
    position:fixed; right:0; top:38%; transform:translateY(-50%); z-index:90;
    display:flex; flex-direction:column; align-items:center; gap:6px;
    width:58px; padding:13px 7px 14px; border:none; border-radius:18px 0 0 18px;
    background:linear-gradient(160deg,#ffb26b 0%,#e88345 50%,#d46128 100%);
    color:#fff; cursor:pointer;
    box-shadow:-6px 6px 22px rgba(212,97,40,.42);
    transition:transform .18s ease, box-shadow .18s ease, filter .18s ease;
  }
  .side-today-btn::before{
    content:''; position:absolute; inset:3px; border-radius:15px 0 0 15px;
    border:1px solid rgba(255,255,255,.35); pointer-events:none;
  }
  .side-today-btn:hover{transform:translateY(-50%) translateX(-3px); filter:brightness(1.04);}
  .side-today-btn:active{transform:translateY(-50%) scale(.97);}
  .side-today-btn.has-plan{
    box-shadow:-6px 6px 24px rgba(212,97,40,.55), 0 0 0 3px rgba(255,255,255,.55);
  }
  .side-today-btn .side-icon{font-size:21px; line-height:1; position:relative;}
  .side-today-btn .side-text{
    writing-mode:vertical-rl; text-orientation:upright; letter-spacing:2px;
    font-size:14px; font-weight:800; line-height:1.1; position:relative;
  }
  .side-today-btn .side-badge{
    position:absolute; top:-5px; left:-7px; min-width:22px; height:22px; padding:0 5px;
    display:flex; align-items:center; justify-content:center;
    background:#fff; color:var(--brand); border-radius:11px;
    font-size:11px; font-weight:800; box-shadow:0 2px 8px rgba(0,0,0,.18);
  }
  .side-today-btn .side-badge[hidden]{display:none;}
  .status{
    margin-left:0;font-size:12px;color:#5a9e6f;flex-shrink:0;
    display:flex;align-items:center;gap:6px;
  }
  .status .dot{width:8px;height:8px;border-radius:50%;background:#5ab97a;}
  /* 账号区：健康ID + 切换 + 周报 */
  .account-chip{
    flex-shrink:0;display:flex;align-items:center;gap:6px;
    background:var(--bg);border:1px solid var(--line);border-radius:20px;
    padding:5px 6px 5px 11px;
  }
  .account-chip .aid{font-size:11.5px;color:var(--brand);font-family:ui-monospace,Menlo,monospace;font-weight:700;}
  .account-chip .aid-label{font-size:10.5px;color:var(--muted);margin-right:2px;}
  .account-chip button{
    border:none;background:var(--brand);color:#fff;border-radius:14px;
    font-size:11px;padding:4px 9px;cursor:pointer;font-weight:600;white-space:nowrap;
  }
  .account-chip button.ghost{background:transparent;color:var(--brand);border:1px solid var(--brand);}
  .account-chip button:active{opacity:.75;}
  .account-modal{
    position:fixed;inset:0;z-index:200;background:rgba(0,0,0,.42);
    display:flex;align-items:center;justify-content:center;padding:20px;
  }
  .account-modal[hidden]{display:none;}
  .account-card{
    background:var(--card);border-radius:18px;padding:22px;width:100%;max-width:360px;
    box-shadow:0 20px 60px rgba(0,0,0,.25);
  }
  .account-card h3{margin:0 0 6px;font-size:17px;}
  .account-card p{font-size:12.5px;color:var(--muted);line-height:1.6;margin:0 0 14px;}
  .account-card .cur{font-size:13px;margin-bottom:14px;}
  .account-card .cur b{color:var(--brand);font-family:ui-monospace,monospace;}
  .account-card .row{display:flex;gap:8px;margin-bottom:10px;}
  .account-card input{
    flex:1;min-width:0;border:1px solid var(--line);border-radius:10px;
    padding:9px 11px;font-size:13px;background:var(--bg);color:var(--ink);
  }
  .account-card .btn{
    border:none;border-radius:10px;padding:9px 14px;cursor:pointer;font-size:13px;font-weight:600;
    background:var(--brand);color:#fff;white-space:nowrap;
  }
  .account-card .btn.ghost{background:transparent;color:var(--brand);border:1px solid var(--brand);}
  .account-card .msg{font-size:12px;color:var(--brand);min-height:18px;margin-top:8px;}
  .account-card .close{width:100%;margin-top:6px;background:var(--bg);color:var(--muted);border:1px solid var(--line);}
  /* 消息区 */
  #chat{
    flex:1;min-height:0;overflow-y:auto;-webkit-overflow-scrolling:touch;
    padding:24px 20px;display:flex;flex-direction:column;gap:18px;
  }
  .chat-inner{width:100%;max-width:820px;margin:0 auto;display:flex;flex-direction:column;gap:18px;}
  .msg{display:flex;gap:10px;width:100%;}
  .msg.user{margin-left:auto;flex-direction:row-reverse;}
  .avatar{
    width:34px;height:34px;border-radius:50%;flex-shrink:0;
    display:flex;align-items:center;justify-content:center;font-size:17px;
  }
  .msg.ai .avatar{background:linear-gradient(135deg,var(--brand2),var(--brand));}
  .msg.user .avatar{background:#e9e2d8;}
  .msg-body{min-width:0;}
  .msg.ai .msg-body{flex:1;}
  .msg.user .msg-body{max-width:min(78%,560px);}
  .bubble{
    padding:12px 16px;border-radius:16px;line-height:1.7;font-size:14.5px;
    white-space:pre-wrap;word-break:break-word;max-width:min(75%,560px);
  }
  .msg.ai .bubble{background:var(--ai);border:1px solid var(--line);box-shadow:var(--shadow);border-top-left-radius:4px;}
  .msg.user .bubble{
    background:var(--user);color:#fff;border-top-right-radius:4px;max-width:100%;
    box-shadow:0 4px 14px rgba(224,122,63,.24);border:1px solid rgba(255,255,255,.18);
  }
  /* AI 结构化回答 */
  .bubble.rich{
    background:transparent;border:none;box-shadow:none;padding:0;
    width:100%;max-width:100%;white-space:normal;
  }
  .answer{display:flex;flex-direction:column;gap:10px;}
  .sections{display:flex;flex-direction:column;gap:10px;}
  .sec{
    background:var(--card);border:1px solid var(--line);border-radius:14px;
    box-shadow:var(--shadow);padding:13px 15px;border-left:4px solid var(--brand2);
  }
  .sec-title{
    display:flex;align-items:center;gap:6px;font-size:14px;font-weight:700;
    color:var(--ink);margin-bottom:6px;
  }
  .sec-title .sec-emoji{font-size:15px;}
  .sec-body{font-size:14.5px;line-height:1.75;color:#4a3e33;}
  .sec-body p{margin:4px 0;}
  .sec-body p:first-child{margin-top:0;}
  .sec-body p:last-child{margin-bottom:0;}
  .sec-body ul,.sec-body ol{margin:4px 0 4px 20px;padding:0;display:flex;flex-direction:column;gap:4px;}
  .sec-body li{padding-left:2px;}
  .sec-body strong{color:var(--brand);font-weight:700;}
  .sec-body code{background:#fbf2e8;border-radius:4px;padding:1px 4px;font-size:13px;}
  .sec-body .table-row{display:flex;flex-wrap:wrap;gap:8px;}
  .sec-body .table-row span{background:#fdf7f0;border-radius:8px;padding:3px 8px;}
  /* 推荐食谱卡片 */
  .plan-block{display:flex;flex-direction:column;gap:10px;}
  .plan-cards{display:flex;flex-direction:column;gap:10px;}
  .plan-block-title{
    display:flex;align-items:center;gap:6px;font-size:14px;font-weight:700;color:var(--ink);
  }
  .day-card{
    background:var(--card);border:1px solid var(--line);border-radius:16px;
    box-shadow:var(--shadow);padding:12px 14px 14px;
  }
  .day-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;}
  .day-title{
    display:flex;align-items:center;gap:6px;font-size:14px;font-weight:700;
    color:var(--ink);min-width:0;line-height:1.4;
  }
  .meal-grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;}
  .meal-card{
    border-radius:12px;padding:10px 12px;border:1px solid #f3e4d3;
    background:linear-gradient(180deg,#fffaf4,#fff6ec);
  }
  .meal-card.meal-早餐{border-top:3px solid #f0a868;}
  .meal-card.meal-午餐{border-top:3px solid #e07a3f;}
  .meal-card.meal-晚餐{border-top:3px solid #8b6bb1;}
  .meal-card.meal-加餐{border-top:3px solid #5a9e6f;}
  .meal-head{display:flex;align-items:center;gap:6px;font-weight:700;font-size:14px;margin-bottom:8px;}
  .meal-emoji{font-size:16px;}
  .meal-dishes{display:flex;flex-wrap:wrap;gap:6px;}
  .dish{
    display:inline-flex;align-items:center;background:#fff;border:1px solid var(--line);
    border-radius:10px;padding:4px 9px;font-size:13px;line-height:1.5;color:#4a3e33;
  }
  /* 食谱操作栏 */
  .recipe-toolbar{
    display:flex;flex-wrap:wrap;gap:8px;align-items:center;
    background:#fffaf4;border:1px dashed var(--brand2);border-radius:14px;padding:10px 12px;
  }
  .tool-btn{
    border:1px solid var(--line);background:#fff;color:var(--ink);border-radius:18px;
    padding:7px 12px;font-size:12.5px;font-weight:600;cursor:pointer;transition:.15s;white-space:nowrap;
  }
  .tool-btn:hover{border-color:var(--brand);color:var(--brand);}
  .tool-btn:active{transform:scale(.97);}
  .tool-btn.primary{
    background:linear-gradient(135deg,var(--brand2),var(--brand));color:#fff;
    border-color:transparent;box-shadow:0 3px 8px rgba(224,122,63,.25);
  }
  .serving-ctl{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted);}
  .serving-ctl button{
    width:26px;height:26px;border-radius:50%;border:1px solid var(--line);
    background:#fff;color:var(--brand);font-size:15px;line-height:1;cursor:pointer;
    display:inline-flex;align-items:center;justify-content:center;
  }
  .serving-ctl b{min-width:26px;text-align:center;color:var(--ink);font-size:13px;white-space:nowrap;}
  .week-nav{
    display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:6px;
    padding:2px 2px 6px;
  }
  .week-day{
    min-width:0;border:1px solid #f0d6bd;background:#fffdf9;
    border-radius:13px;padding:7px 2px 6px;cursor:pointer;text-align:center;
    color:#6b5544;transition:.16s;line-height:1.25;
  }
  .week-day:hover{border-color:var(--brand);color:var(--brand);}
  .week-day.active{
    background:linear-gradient(160deg,#ffb26b,#e88345);color:#fff;
    border-color:transparent;box-shadow:0 6px 14px rgba(212,97,40,.28);
  }
  .week-day .wd-dow{display:block;font-size:11px;font-weight:700;opacity:.85;}
  .week-day .wd-date{display:block;font-size:13px;font-weight:800;margin-top:2px;}
  .week-day .wd-theme{
    display:block;font-size:10px;margin-top:3px;opacity:.78;
    white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
  }
  .week-day.active .wd-dow,.week-day.active .wd-theme{opacity:.95;}
  @media(max-width:640px){
    .week-nav{gap:4px;}
    .week-day{padding:8px 1px 7px;border-radius:11px;}
    .week-day .wd-date{font-size:12px;}
    .week-day .wd-theme{display:none;}
  }
  /* 引用来源 */
  .refs{margin-top:2px;font-size:12px;color:var(--muted);}
  .refs summary{cursor:pointer;user-select:none;padding:4px 0;}
  .refs summary:hover{color:var(--brand);}
  .ref-item{padding:6px 10px;margin-top:6px;background:#fbf5ec;border-radius:8px;border-left:3px solid var(--brand2);}
  .ref-id{font-weight:700;color:var(--brand);}
  /* 快捷提问 */
  #quick{
    display:flex;gap:8px;padding:2px 20px 8px;flex-shrink:0;
    overflow-x:auto;-webkit-overflow-scrolling:touch;scrollbar-width:none;
  }
  #quick::-webkit-scrollbar{display:none;}
  .chip{
    background:var(--card);border:1px solid var(--line);border-radius:20px;
    padding:8px 14px;font-size:13px;color:var(--ink);cursor:pointer;transition:.15s;
    white-space:nowrap;flex-shrink:0;
  }
  .chip:hover,.chip:active{border-color:var(--brand);color:var(--brand);}
  /* 输入区 */
  #bar{
    display:flex;gap:10px;padding:12px 20px calc(14px + var(--safe-b));
    background:var(--card);border-top:1px solid var(--line);flex-shrink:0;
  }
  .bar-inner{width:100%;max-width:820px;margin:0 auto;display:flex;gap:10px;}
  #input{
    flex:1;min-width:0;border:1px solid var(--line);border-radius:24px;padding:12px 18px;
    font-size:16px;outline:none;background:#fdfbf8;color:var(--ink);
  }
  #input:focus{border-color:var(--brand2);box-shadow:0 0 0 3px rgba(224,122,63,.1);}
  #send{
    background:linear-gradient(135deg,var(--brand2),var(--brand));color:#fff;
    border:none;border-radius:24px;padding:0 26px;min-height:46px;font-size:15px;font-weight:600;
    cursor:pointer;box-shadow:0 3px 10px rgba(224,122,63,.28);transition:.15s;flex-shrink:0;
  }
  #send:hover{filter:brightness(1.05);}
  #send:active{transform:scale(.97);}
  #send:disabled{opacity:.5;cursor:not-allowed;}
  /* 加载动画 */
  .dots span{
    display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--brand2);
    margin:0 2px;animation:blink 1.2s infinite;
  }
  .dots span:nth-child(2){animation-delay:.2s;}
  .dots span:nth-child(3){animation-delay:.4s;}
  @keyframes blink{0%,60%,100%{opacity:.25;transform:translateY(0);}30%{opacity:1;transform:translateY(-4px);}}
  @keyframes fadeUp{from{opacity:0;transform:translateY(6px);}to{opacity:1;transform:translateY(0);}}
  .answer > *{animation:fadeUp .22s ease-out;}
  /* 弹层 */
  .overlay{
    position:fixed;inset:0;background:rgba(61,50,41,.42);z-index:100;
    display:flex;align-items:flex-end;justify-content:center;backdrop-filter:blur(2px);
  }
  .overlay[hidden]{display:none;}
  .sheet{
    width:min(620px,100%);max-height:88vh;max-height:88dvh;background:var(--bg);
    border-radius:20px 20px 0 0;box-shadow:0 -6px 30px rgba(0,0,0,.18);
    display:flex;flex-direction:column;overflow:hidden;
    animation:sheetIn .22s ease-out;
  }
  @keyframes sheetIn{from{transform:translateY(24px);opacity:.6;}to{transform:translateY(0);opacity:1;}}
  .sheet-head{
    display:flex;align-items:center;gap:8px;padding:14px 18px;background:#fff;
    border-bottom:1px solid var(--line);flex-shrink:0;
  }
  .sheet-head h2{font-size:16px;}
  .sheet-head .sheet-sub{font-size:12px;color:var(--muted);margin-left:4px;}
  .sheet-close{
    margin-left:auto;width:32px;height:32px;border-radius:50%;border:none;
    background:#f5eee5;color:var(--ink);font-size:15px;cursor:pointer;flex-shrink:0;
  }
  .sheet-body{flex:1;overflow-y:auto;padding:14px 16px 18px;-webkit-overflow-scrolling:touch;}
  .sheet-foot{
    display:flex;flex-wrap:wrap;gap:8px;padding:12px 16px calc(12px + var(--safe-b));
    background:#fff;border-top:1px solid var(--line);flex-shrink:0;
  }
  .sheet-foot[hidden]{display:none;}
  /* 今日食谱面板 */
  .plan-meta{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:8px;}
  .plan-title{font-size:14.5px;font-weight:700;color:var(--ink);}
  .plan-date{font-size:12px;color:var(--muted);}
  .plan-meta .serving-ctl{margin-left:auto;}
  .plan-hint{font-size:11.5px;color:var(--muted);line-height:1.6;margin-bottom:12px;}
  .plan-meal{
    background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px;
    margin-bottom:10px;box-shadow:0 3px 12px rgba(120,80,40,.05);
  }
  .plan-meal-head{display:flex;align-items:center;gap:6px;font-weight:700;font-size:14px;margin-bottom:8px;}
  .plan-meal-head .count{margin-left:auto;font-size:11.5px;font-weight:400;color:var(--muted);}
  .dish-list{display:flex;flex-direction:column;gap:6px;}
  .dish-empty{font-size:12.5px;color:var(--muted);padding:6px 2px;}
  .dish-row{
    display:flex;align-items:center;gap:8px;padding:7px 9px;border-radius:10px;
    background:#fdf8f2;font-size:13.5px;line-height:1.5;
  }
  .dish-row .txt{flex:1;min-width:0;word-break:break-word;}
  .dish-del{
    flex-shrink:0;border:none;background:#f6e5d8;color:#b95c2b;border-radius:50%;
    width:24px;height:24px;font-size:12px;line-height:1;cursor:pointer;
  }
  .add-row{display:flex;gap:6px;margin-top:8px;}
  .add-row input{
    flex:1;min-width:0;border:1px solid var(--line);border-radius:12px;padding:8px 10px;
    font-size:13px;background:#fff;outline:none;color:var(--ink);
  }
  .add-row input:focus{border-color:var(--brand2);box-shadow:0 0 0 2px rgba(224,122,63,.08);}
  .add-row button{
    border:1px solid var(--brand2);background:#fff7ef;color:var(--brand);border-radius:12px;
    padding:8px 12px;font-size:12.5px;font-weight:600;cursor:pointer;white-space:nowrap;
  }
  .empty-plan{text-align:center;padding:26px 12px;color:var(--muted);font-size:13.5px;line-height:1.9;}
  .empty-plan .emoji{font-size:38px;display:block;margin-bottom:8px;}
  .empty-actions{display:flex;flex-wrap:wrap;justify-content:center;gap:8px;margin-top:16px;}
  /* toast */
  #toast{
    position:fixed;left:50%;bottom:calc(28px + var(--safe-b));transform:translateX(-50%) translateY(10px);
    background:rgba(61,50,41,.92);color:#fff;padding:10px 18px;border-radius:22px;font-size:13px;
    z-index:200;opacity:0;pointer-events:none;transition:.2s;max-width:86vw;text-align:center;
  }
  #toast.show{opacity:1;transform:translateX(-50%) translateY(0);}

  /* ===== 手机端 ===== */
  @media(max-width:600px){
    header{padding:10px 14px;padding-top:calc(10px + env(safe-area-inset-top, 0px));gap:10px;}
    .logo{width:38px;height:38px;font-size:20px;}
    .title{font-size:15px;}
    .title .role{display:none;}          /* 手机空间小，隐藏标题里的角色后缀 */
    .subtitle{font-size:11px;}
    .status{font-size:0;gap:0;margin-left:0;}  /* 只留绿点 */
    .status .dot{width:9px;height:9px;}
    .side-today-btn{width:52px;padding:11px 5px 12px;gap:5px;}
    .side-today-btn .side-icon{font-size:19px;}
    .side-today-btn .side-text{font-size:13px;letter-spacing:1px;}
    #chat{padding:16px 12px;gap:14px;}
    .chat-inner{gap:14px;}
    .avatar{width:30px;height:30px;font-size:15px;}
    .bubble{font-size:14.5px;padding:11px 13px;max-width:82%;line-height:1.65;}
    .msg.user .msg-body{max-width:82%;}
    .sec{padding:12px 13px;}
    .meal-grid{grid-template-columns:1fr;}
    .recipe-toolbar{padding:9px 10px;gap:7px;}
    .tool-btn{padding:7px 10px;}
    #quick{padding:2px 12px 8px;}
    .chip{font-size:12.5px;padding:7px 12px;}
    #bar{padding:10px 12px calc(10px + var(--safe-b));gap:8px;}
    #input{padding:11px 15px;}
    #send{padding:0 18px;font-size:14px;}
    .sheet-body{padding:12px 12px 16px;}
    .sheet-foot{padding:10px 12px calc(10px + var(--safe-b));}
  }
  /* ===== 平板/大屏 ===== */
  @media(min-width:601px) and (max-width:900px){
    #chat{padding:20px 24px;}
    #quick{padding:2px 24px 8px;}
    #bar{padding:12px 24px calc(14px + var(--safe-b));}
  }
  /* 给右侧悬浮的「今日食谱」按钮留出空间，避免遮挡消息 */
  @media(max-width:980px){
    #chat{padding-right:80px;}
  }
  @media(min-width:700px){
    .overlay{align-items:center;padding:20px;}
    .sheet{border-radius:20px;max-height:84vh;}
  }
</style>
</head>
<body>
  <header>
    <div class="logo">🌿</div>
    <div class="head-text">
      <div class="title">Foodmate <span style="font-size:13px;font-weight:400;color:var(--muted);">· AI 暖心饮食规划师</span></div>
      <div class="subtitle">陪你把每一餐，慢慢变好</div>
    </div>
    <div class="account-chip" id="accountChip" hidden>
      <span class="aid-label">ID</span><span class="aid" id="accountIdText">—</span>
      <button type="button" class="ghost" id="weeklyReportBtn" title="下载周报">📅</button>
      <button type="button" id="accountSwitchBtn" title="切换账号">切换</button>
    </div>
    <div class="status"><span class="dot"></span>知识库已就绪</div>
  </header>

  <!-- 账号弹窗 -->
  <div id="accountModal" class="account-modal" hidden>
    <div class="account-card" role="dialog">
      <h3>账号与数据</h3>
      <p>档案和记录按健康ID保存在运行程序的这台电脑上；同一 WiFi 下，任何设备输同一个健康ID就能看到自己的数据。</p>
      <div class="cur">当前健康ID：<b id="accountModalId">—</b></div>
      <div class="row"><input id="accountSwitchInput" type="text" placeholder="输入健康ID" autocomplete="off"><button type="button" class="btn" id="btnSwitchAccount">恢复</button></div>
      <div class="row"><button type="button" class="btn ghost" id="btnNewAccount">生成新编码</button></div>
      <div class="row"><button type="button" class="btn" id="btnCopyId">复制当前ID</button></div>
      <div class="msg" id="accountModalMsg"></div>
      <button type="button" class="btn close" id="accountModalClose">关闭</button>
    </div>
  </div>

  <div id="chat">
    <div class="chat-inner" id="chat-inner">
      <div class="msg ai">
        <div class="avatar">🌿</div>
        <div class="msg-body">
          <div class="bubble">你好呀，我是小暖～ 我是 Foodmate 的 AI 暖心饮食规划师。想吃什么、今天身体的小状况，都可以跟我说。比如「中午吃了炸鸡」或者「第3周吃什么」，我陪你一起把饮食调整得舒服一点。</div>
        </div>
      </div>
    </div>
  </div>

  <div id="quick">
    <div class="chip">中午吃了炸鸡，晚上又喝了冰奶茶</div>
    <div class="chip">长痘是不是因为胃寒</div>
    <div class="chip">第3周吃什么</div>
    <div class="chip">我有高血压，帮我安排第2周的食谱</div>
    <div class="chip">米饭吃腻了能换点别的吗</div>
  </div>

  <div id="bar">
    <div class="bar-inner">
      <input id="input" type="text" placeholder="跟小暖说说你想吃什么，或今天的身体状态…" autocomplete="off">
      <button id="send">发送</button>
    </div>
  </div>

  <!-- 今日食谱：侧边悬浮入口 -->
  <button id="todayBtn" class="side-today-btn" type="button" title="查看/编辑今日食谱" aria-label="打开今日食谱">
    <span class="side-icon">🍽</span>
    <span class="side-text">今日食谱</span>
    <span class="side-badge" id="todayBadge" hidden>0</span>
  </button>

  <!-- 今日食谱面板 -->
  <div id="todayOverlay" class="overlay" hidden>
    <div class="sheet" role="dialog" aria-modal="true" aria-label="今日食谱">
      <div class="sheet-head">
        <h2>🍽 今日食谱</h2>
        <span class="sheet-sub">可增减菜品、调整分量</span>
        <button id="todayClose" class="sheet-close" type="button" aria-label="关闭">✕</button>
      </div>
      <div class="sheet-body" id="todayBody"></div>
      <div class="sheet-foot" id="todayFoot" hidden>
        <button class="tool-btn primary" id="todaySave" type="button">💾 保存</button>
        <button class="tool-btn" id="todayExport" type="button">📤 导出</button>
        <button class="tool-btn" id="todayClear" type="button">🧹 清空</button>
      </div>
    </div>
  </div>

  <div id="toast" role="status" aria-live="polite"></div>

<script>
  const chat = document.getElementById('chat');
  const chatInner = document.getElementById('chat-inner');
  const input = document.getElementById('input');
  const send = document.getElementById('send');
  const MEAL_NAMES = ['早餐', '午餐', '晚餐', '加餐'];
  const MEAL_ICON = {'早餐': '🌅', '午餐': '☀️', '晚餐': '🌙', '加餐': '🍎'};

  // ===== 用户码：按码把聊天/档案存到服务端，换设备输同一个码即可恢复 =====
  const LS = {
    get:(k,d)=>{try{return JSON.parse(localStorage.getItem(k))??d}catch(e){return d}},
    set:(k,v)=>localStorage.setItem(k,JSON.stringify(v)),
    remove:(k)=>localStorage.removeItem(k)
  };
  function newId(){return 'TCM-'+Math.random().toString(36).slice(2,6).toUpperCase()+'-'+Math.random().toString(36).slice(2,6).toUpperCase();}
  let CURRENT_ID = null;
  function currentId(){ return CURRENT_ID || LS.get('foodmate_id', null); }
  function ensureAccount(){
    let id = currentId();
    if(!id){ id = newId(); LS.set('foodmate_id', id); }
    CURRENT_ID = id;
    const t = document.getElementById('accountIdText');
    const m = document.getElementById('accountModalId');
    if(t) t.textContent = id;
    if(m) m.textContent = id;
    const chip = document.getElementById('accountChip');
    if(chip) chip.hidden = false;
    return id;
  }
  function applyRemote(res){
    if(res.chat) LS.set('foodmate_chat', res.chat);
    if(res.profile) LS.set('foodmate_profile', res.profile);
    if(res.logs) LS.set('foodmate_logs', res.logs);
  }
  function clearLocalData(){
    LS.remove('foodmate_profile'); LS.set('foodmate_logs', []); LS.set('foodmate_chat', []);
  }
  async function pushAccount(){
    const code = currentId(); if(!code) return;
    try{
      await post('/api/account/save', {
        code, profile: LS.get('foodmate_profile', null),
        logs: LS.get('foodmate_logs', []), chat: LS.get('foodmate_chat', [])
      });
    }catch(e){}
  }
  async function pullAccount(mode){
    const code = currentId(); if(!code) return;
    try{
      const res = await post('/api/account/load', {code});
      if(!res.ok) return;
      if(res.exists){ applyRemote(res); }
      else if(mode === 'switch'){ clearLocalData(); await pushAccount(); }
      else { await pushAccount(); }
    }catch(e){}
  }
  function renderChatFromStore(){
    const hist = LS.get('foodmate_chat', []);
    if(!hist.length) return false;
    chatInner.innerHTML = '';
    hist.forEach(m => {
      const o = addMsg(m.role, m.text, false);
      if(m.refs && m.refs.length) addRefs(o.body, m.refs);
    });
    return true;
  }
  const DAY_MARK = /(?:周|星期)[一二三四五六日天]|第\s*(?:\d+|[一二三四五六七八九十]+)\s*天|\d{1,2}\s*月\s*\d{1,2}\s*[日号]/;
  const DAY_WORD = /^(?:今天|今日|明天|后天)(?:的)?(?:食谱|三餐|安排|推荐|菜单)?[:：]?$/;

  // ===== 纯函数：解析 / 分量 / 文本（便于单独测试） =====
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
      {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]
    ));
  }

  function inline(s){
    return esc(s)
      .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
      .replace(/`([^`]+)`/g, '<code>$1</code>');
  }

  function stripMd(s){
    return String(s == null ? '' : s)
      .replace(/^\s*#{1,6}\s*/, '')
      .replace(/^\s*>\s*/, '')
      .replace(/^\s*[-*•·]\s+/, '')
      .replace(/^\s*\d+[、)）]\s*/, '')
      .replace(/^\s*\d+\.\s+/, '')
      .replace(/\*\*/g, '')
      .replace(/__/g, '')
      .trim();
  }

  function matchMeals(line){
    const re = /(早餐|午餐|晚餐|加餐)\s*(?:[（(][^（）()\n]{0,12}[）)])?\s*(?:\*{0,2})\s*(?:推荐|建议|安排|可以吃|吃|食谱|搭配)?\s*[:：]\s*/g;
    const out = [];
    let m;
    while ((m = re.exec(line))) {
      out.push({ meal: m[1], start: m.index, contentStart: re.lastIndex });
    }
    for (let i = 0; i < out.length; i++) {
      const end = i + 1 < out.length ? out[i + 1].start : line.length;
      out[i].text = line.slice(out[i].contentStart, end).trim();
    }
    return out;
  }

  function splitOutside(s, seps){
    const out = [];
    let buf = '';
    let depth = 0;
    for (const ch of String(s == null ? '' : s)) {
      if ('（(【['.includes(ch)) depth++;
      else if ('）)】]'.includes(ch)) depth = Math.max(0, depth - 1);
      if (depth === 0 && seps.includes(ch)) { out.push(buf); buf = ''; }
      else buf += ch;
    }
    out.push(buf);
    return out;
  }

  function splitDishes(text){
    let t = String(text == null ? '' : text).replace(/\*\*/g, '').trim();
    t = t.replace(/^[:：\s]+/, '').replace(/[。；;]\s*$/, '').trim();
    if (!t) return [];
    const out = [];
    const push = s => {
      s = s.trim()
        .replace(/^[-*•·]\s*/, '')
        .replace(/^\d+[.、．)）]\s*/, '')
        .replace(/^[，,。]+|[，,。]+$/g, '')
        .trim();
      if (s) out.push(s);
    };
    const parts = splitOutside(t, '+＋、;；');
    for (const p of parts) {
      const subs = splitOutside(p, '，,');
      if (subs.length > 1 && subs.every(x => x.trim() && x.trim().length <= 12)) {
        subs.forEach(push);
      } else {
        push(p);
      }
    }
    return out;
  }

  function addDishes(day, meal, dishes){
    if (!day.meals[meal]) day.meals[meal] = [];
    for (const d of dishes) {
      if (d && !day.meals[meal].includes(d)) day.meals[meal].push(d);
    }
    if (day.meals[meal].length && !day.order.includes(meal)) day.order.push(meal);
  }

  function isDishLikeLine(line){
    const t = String(line == null ? '' : line).trim();
    if (!t) return false;
    if (/^[-*•·]\s+/.test(t)) return true;
    if (/^\d+[.、．)）]\s*/.test(t)) return true;
    if (/[+＋、]/.test(t)) return true;
    const c = stripMd(t);
    return c.length > 0 && c.length <= 14 && !/[：:。！？!?]/.test(c);
  }

  function detectDayHeaderLine(line){
    const t = stripMd(line);
    if (!t) return null;
    if (matchMeals(line).length) return null;
    if (t.length > 36) return null;
    if (/[。！？!?]/.test(t)) return null;
    if (DAY_WORD.test(t)) return t.replace(/[:：]\s*$/, '').trim();
    if (DAY_MARK.test(t)) {
      if (/[，,]/.test(t) && t.length > 16) return null;
      return t.replace(/[:：]\s*$/, '').trim();
    }
    return null;
  }

  function parseRecipePlan(text){
    const lines = String(text == null ? '' : text).split(/\r?\n/);
    const hasAnyMeal = lines.some(l => matchMeals(l).length > 0);
    if (!hasAnyMeal) return { days: [], consumed: new Set() };
    const days = [];
    const consumed = new Set();
    let cur = null;
    let pending = null;

    function newDay(title){
      cur = { title: title || '', meals: {}, order: [] };
      days.push(cur);
      return cur;
    }

    for (let i = 0; i < lines.length; i++) {
      const raw = lines[i];
      const trimmed = raw.trim();
      if (!trimmed) { pending = null; continue; }
      const meals = matchMeals(raw);
      if (meals.length) {
        pending = null;
        const prefix = raw.slice(0, meals[0].start);
        const pclean = stripMd(prefix);
        let dayTitle = '';
        if (pclean && detectDayHeaderLine(prefix)) dayTitle = detectDayHeaderLine(prefix);
        const hasMeals = !!cur && Object.keys(cur.meals).length > 0;
        const repeated = !!cur && meals.some(m => cur.meals[m.meal]);
        if (!cur || repeated || (dayTitle && hasMeals)) {
          newDay(dayTitle);
        } else if (dayTitle && !cur.title) {
          cur.title = dayTitle;
        }
        let any = false;
        for (const m of meals) {
          const dishes = splitDishes(m.text);
          if (dishes.length) { addDishes(cur, m.meal, dishes); any = true; }
        }
        consumed.add(i);
        if (!any) pending = { day: cur, meal: meals[meals.length - 1].meal };
        continue;
      }
      const header = detectDayHeaderLine(raw);
      if (header) {
        pending = null;
        consumed.add(i);
        const hasMeals = !!cur && Object.keys(cur.meals).length > 0;
        if (!cur || hasMeals) newDay(header);
        else if (!cur.title) cur.title = header;
        continue;
      }
      if (pending) {
        if (isDishLikeLine(trimmed)) {
          const dishes = splitDishes(trimmed);
          if (dishes.length) {
            addDishes(pending.day, pending.meal, dishes);
            consumed.add(i);
            continue;
          }
        }
        pending = null;
      }
    }
    const out = days.filter(d => Object.keys(d.meals).length > 0);
    out.forEach((d, i) => {
      if (!d.title) d.title = out.length > 1 ? ('第 ' + (i + 1) + ' 天') : '今日推荐';
    });
    return { days: out, consumed: consumed };
  }

  function detectHeading(line){
    const t = String(line == null ? '' : line).trim();
    let m;
    if ((m = t.match(/^#{1,6}\s+(.+)$/))) {
      return { title: m[1].replace(/\*\*/g, '').replace(/[:：]\s*$/, '').trim(), rest: '' };
    }
    if ((m = t.match(/^【([^】]+)】\s*(.*)$/))) {
      return { title: m[1].trim(), rest: m[2].trim() };
    }
    if ((m = t.match(/^\*\*([^*]+)\*\*\s*(.*)$/))) {
      const rest = m[2].trim().replace(/^[:：]\s*/, '');
      return { title: m[1].trim().replace(/[:：]\s*$/, ''), rest: rest };
    }
    if ((m = t.match(/^([一二三四五六七八九十]+)[、.．]\s*(.{1,24})$/)) && !/[。！？!?；;:]/.test(m[2])) {
      return { title: m[2].trim(), rest: '' };
    }
    if ((m = t.match(/^([^：:]{1,18})[：:]\s*(.*)$/))) {
      const title = m[1].trim();
      if (!title || /^\d+$/.test(title)) return null;
      return { title: title, rest: m[2].trim() };
    }
    return null;
  }

  function iconFor(title){
    const t = String(title == null ? '' : title);
    if (/早餐|早上/.test(t)) return '🌅';
    if (/午餐|中午/.test(t)) return '☀️';
    if (/晚餐|晚上/.test(t)) return '🌙';
    if (/加餐|零食|下午茶/.test(t)) return '🍎';
    if (/建议|小贴士|贴士|提示|可以试试/.test(t)) return '💡';
    if (/原因|依据|为什么|原理|出处/.test(t)) return '🔍';
    if (/注意|提醒|安全|免责|风险|禁忌/.test(t)) return '⚠️';
    if (/替换|替代|换/.test(t)) return '🔄';
    if (/采购|清单|购物/.test(t)) return '🛒';
    if (/记录|周报|总结|对比/.test(t)) return '📊';
    if (/食谱|菜单|三餐|安排|餐/.test(t)) return '🍽';
    if (/目标|原则|规则|方案|计划/.test(t)) return '🎯';
    return '💬';
  }

  function scaleDish(text, factor){
    const f = Number(factor) || 1;
    if (Math.abs(f - 1) < 1e-9) return String(text == null ? '' : text);
    const re = /(\d+(?:\.\d+)?)(?:(\s*[-~～至]\s*)(\d+(?:\.\d+)?))?\s*(克|千克|kg|KG|g|G|毫升|ml|mL|ML|升|个|颗|只|片|根|块|碗|杯|勺|份|两|斤|袋|盒|把|瓣|条|串|张|枚|粒|滴)/g;
    const fmt = n => String(Math.round(n * 100) / 100);
    return String(text == null ? '' : text).replace(re, (m, a, range, b, unit) => {
      const va = fmt(parseFloat(a) * f);
      if (range && b) return va + range + fmt(parseFloat(b) * f) + unit;
      return va + unit;
    });
  }

  function clampServings(v){
    let n = Number(v);
    if (!Number.isFinite(n)) n = 1;
    n = Math.round(n * 10) / 10;
    return Math.min(10, Math.max(0.5, n));
  }

  function fmtServings(v){
    const n = clampServings(v);
    return Number.isInteger(n) ? String(n) : n.toFixed(1);
  }

  function hasAnyDish(plan){
    return !!plan && !!plan.meals && MEAL_NAMES.some(m => Array.isArray(plan.meals[m]) && plan.meals[m].length > 0);
  }

  function planToText(plan){
    const lines = ['Foodmate · 今日食谱'];
    if (plan && plan.date) lines.push('日期：' + plan.date);
    if (plan && plan.title) lines.push('食谱：' + plan.title);
    lines.push('分量：' + fmtServings(plan && plan.servings) + ' 人份');
    lines.push('');
    let any = false;
    MEAL_NAMES.forEach(meal => {
      const dishes = (plan && plan.meals && plan.meals[meal]) || [];
      if (!dishes.length) return;
      any = true;
      lines.push('【' + meal + '】');
      dishes.forEach(d => lines.push('· ' + scaleDish(d, plan.servings)));
      lines.push('');
    });
    if (!any) lines.push('（还没有菜品）');
    lines.push('—— 由 Foodmate AI 暖心饮食规划师生成，仅供日常膳食参考 ——');
    return lines.join('\n');
  }


  // ===== 界面渲染 =====
  const STORE_KEY = 'foodmate.todayPlan.v1';
  let todayPlan = null;
  let todayFocusMeal = null;
  let saveTimer = null;
  let toastTimer = null;

  function div(cls){
    const d = document.createElement('div');
    if (cls) d.className = cls;
    return d;
  }

  function toolBtn(text, cls){
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'tool-btn' + (cls ? ' ' + cls : '');
    b.textContent = text;
    return b;
  }

  function todayStr(){
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }

  function showToast(msg){
    const t = document.getElementById('toast');
    t.textContent = msg;
    t.classList.add('show');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2300);
  }

  function scrollBottom(){ chat.scrollTop = chat.scrollHeight; }

  function addMsg(role, text, record){
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + role;
    const av = document.createElement('div');
    av.className = 'avatar';
    av.textContent = role === 'ai' ? '🌿' : '🙂';
    const body = document.createElement('div');
    body.className = 'msg-body';
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    if (text) bubble.textContent = text;
    body.appendChild(bubble);
    wrap.appendChild(av);
    wrap.appendChild(body);
    chatInner.appendChild(wrap);
    scrollBottom();
    return { body: body, bubble: bubble };
  }

  function addRefs(body, refs){
    if (!refs || !refs.length) return;
    const box = document.createElement('details');
    box.className = 'refs';
    const sum = document.createElement('summary');
    sum.textContent = '📚 查看本次依据（' + refs.length + ' 条知识库条目）';
    box.appendChild(sum);
    refs.forEach(r => {
      const d = document.createElement('div');
      d.className = 'ref-item';
      const id = document.createElement('span');
      id.className = 'ref-id';
      id.textContent = r.id;
      d.appendChild(id);
      d.appendChild(document.createTextNode(' · ' + (r.cat || '')));
      d.appendChild(document.createElement('br'));
      d.appendChild(document.createTextNode(r.situation || ''));
      box.appendChild(d);
    });
    body.appendChild(box);
  }

  function renderSections(container, text){
    const lines = String(text == null ? '' : text).split(/\r?\n/);
    let cur = null;
    let listEl = null;
    let listType = null;

    function newSection(title){
      listEl = null;
      listType = null;
      const sec = div('sec');
      const head = div('sec-title');
      const emoji = document.createElement('span');
      emoji.className = 'sec-emoji';
      emoji.textContent = iconFor(title);
      const t = document.createElement('span');
      t.innerHTML = inline(title);
      head.appendChild(emoji);
      head.appendChild(t);
      const body = div('sec-body');
      sec.appendChild(head);
      sec.appendChild(body);
      container.appendChild(sec);
      cur = { sec: sec, body: body };
    }
    function ensureSection(){
      if (!cur) newSection('小暖的建议');
    }
    function addPara(t){
      ensureSection();
      listEl = null;
      listType = null;
      const p = document.createElement('p');
      p.innerHTML = inline(t);
      cur.body.appendChild(p);
    }
    function addList(t, ordered){
      ensureSection();
      const type = ordered ? 'ol' : 'ul';
      if (!listEl || listType !== type) {
        listEl = document.createElement(type);
        listType = type;
        cur.body.appendChild(listEl);
      }
      const li = document.createElement('li');
      li.innerHTML = inline(t);
      listEl.appendChild(li);
    }

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) continue;
      if (/^([-*_])\1{2,}$/.test(line)) continue;
      let m;
      if ((m = line.match(/^[-*•·]\s+(.+)$/))) {
        addList(m[1], false);
        continue;
      }
      if ((m = line.match(/^(\d+)\s*[、)）]\s*(.+)$/)) || (m = line.match(/^(\d+)[.．](?!\d)\s*(.+)$/))) {
        addList(m[2], true);
        continue;
      }
      const h = detectHeading(line);
      if (h) {
        newSection(h.title);
        if (h.rest) addPara(h.rest);
        continue;
      }
      if (/^\|.*\|$/.test(line)) {
        const cells = line.split('|').slice(1, -1).map(x => x.trim()).filter(x => !/^:?-{2,}:?$/.test(x));
        if (cells.length) {
          ensureSection();
          listEl = null;
          listType = null;
          const p = document.createElement('p');
          p.className = 'table-row';
          p.innerHTML = cells.map(c => '<span>' + inline(c) + '</span>').join('');
          cur.body.appendChild(p);
        }
        continue;
      }
      addPara(line);
    }
  }

  function renderPlanCards(container, state){
    container.innerHTML = '';
    state.dayEls = {};
    const idx = state.dayIndex;
    const day = state.plan[idx];
    if (!day) return;
    const card = div('day-card');
    card.dataset.day = String(idx);
    const head = div('day-head');
    const title = div('day-title');
    title.innerHTML = '<span>📅</span><span>' + esc(day.title) + '</span>';
    head.appendChild(title);
    card.appendChild(head);
    const grid = div('meal-grid');
    MEAL_NAMES.forEach(meal => {
      const dishes = day.meals[meal];
      if (!dishes || !dishes.length) return;
      const mc = div('meal-card meal-' + meal);
      const mh = div('meal-head');
      mh.innerHTML = '<span class="meal-emoji">' + MEAL_ICON[meal] + '</span><span>' + meal + '</span>';
      const dl = div('meal-dishes');
      dishes.forEach(d => {
        const sp = document.createElement('span');
        sp.className = 'dish';
        sp.dataset.raw = d;
        sp.textContent = scaleDish(d, state.servings);
        dl.appendChild(sp);
      });
      mc.appendChild(mh);
      mc.appendChild(dl);
      grid.appendChild(mc);
    });
    card.appendChild(grid);
    container.appendChild(card);
    state.dayEls[idx] = card;
  }

  function refreshRecipePreview(state){
    Object.keys(state.dayEls).forEach(k => {
      const card = state.dayEls[k];
      card.querySelectorAll('.dish').forEach(sp => {
        sp.textContent = scaleDish(sp.dataset.raw || sp.textContent, state.servings);
      });
    });
  }

  function dayInfo(day, idx){
    const d = day || {};
    const title = String(d.title || '');
    let date = String(d.date || '');
    let dow = String(d.dow || '');
    let theme = String(d.daytheme || '');
    if (!date) {
      const m = title.match(/(\d{4})[-\/.](\d{1,2})[-\/.](\d{1,2})/);
      if (m) date = m[1] + '-' + String(m[2]).padStart(2, '0') + '-' + String(m[3]).padStart(2, '0');
    }
    if (!dow) {
      const m = title.match(/(周[一二三四五六日天]|星期[一二三四五六日天])/);
      if (m) dow = m[1];
    }
    if (!theme) {
      const m = title.match(/[|｜]\s*(.+)$/);
      if (m) theme = m[1].trim();
      else {
        const m2 = title.match(/[（(]([^（）()]+)[）)]\s*$/);
        if (m2) theme = m2[1].trim();
      }
    }
    const dm = date.match(/\d{4}-(\d{2})-(\d{2})/);
    const shortDate = dm ? (Number(dm[1]) + '/' + Number(dm[2])) : '';
    return {
      title: title,
      date: date,
      dow: dow || ('第' + (idx + 1) + '天'),
      theme: theme,
      shortDate: shortDate
    };
  }

  function defaultDayIndex(days){
    const today = todayStr();
    const exact = days.findIndex(d => {
      const info = dayInfo(d, 0);
      return info.date === today || String(d.title || '').includes(today);
    });
    if (exact >= 0) return exact;
    const dates = days.map((d, i) => dayInfo(d, i).date).filter(Boolean).sort();
    if (dates.length && (today < dates[0] || today > dates[dates.length - 1])) return 0;
    const names = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
    const todayName = names[new Date().getDay()];
    const alt = todayName.replace('周', '星期');
    const idx = days.findIndex(d => {
      const info = dayInfo(d, 0);
      return info.dow.includes(todayName) || info.dow.includes(alt) ||
        String(d.title || '').includes(todayName) || String(d.title || '').includes(alt);
    });
    return idx >= 0 ? idx : 0;
  }

  function buildWeekNav(state){
    if (!state.plan || state.plan.length <= 1) return null;
    const wrap = div('week-nav');
    wrap.setAttribute('role', 'tablist');
    wrap.setAttribute('aria-label', '选择一周中的某一天');
    state.plan.forEach((d, i) => {
      const info = dayInfo(d, i);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'week-day' + (i === state.dayIndex ? ' active' : '');
      btn.dataset.day = String(i);
      btn.title = info.title || info.dow;
      btn.setAttribute('role', 'tab');
      btn.setAttribute('aria-selected', i === state.dayIndex ? 'true' : 'false');
      const dow = document.createElement('span');
      dow.className = 'wd-dow';
      dow.textContent = info.dow;
      const date = document.createElement('span');
      date.className = 'wd-date';
      date.textContent = info.shortDate || ('第' + (i + 1) + '天');
      btn.appendChild(dow);
      btn.appendChild(date);
      if (info.theme) {
        const theme = document.createElement('span');
        theme.className = 'wd-theme';
        theme.textContent = info.theme;
        btn.appendChild(theme);
      }
      btn.onclick = () => {
        state.dayIndex = i;
        if (state.weekNavEl) {
          state.weekNavEl.querySelectorAll('.week-day').forEach((b, j) => {
            b.classList.toggle('active', j === i);
            b.setAttribute('aria-selected', j === i ? 'true' : 'false');
          });
        }
        if (state.cardsEl) {
          renderPlanCards(state.cardsEl, state);
          refreshRecipePreview(state);
        }
      };
      wrap.appendChild(btn);
    });
    state.weekNavEl = wrap;
    return wrap;
  }

  function buildRecipeToolbar(state){
    const bar = div('recipe-toolbar');
    const imp = toolBtn('⭐ 设为今日食谱', 'primary');
    imp.onclick = () => importRecipeDay(state);
    bar.appendChild(imp);

    const ctl = div('serving-ctl');
    const lab = document.createElement('span');
    lab.textContent = '🍽 分量';
    const minus = document.createElement('button');
    minus.type = 'button';
    minus.textContent = '−';
    minus.title = '减少分量';
    const num = document.createElement('b');
    const plus = document.createElement('button');
    plus.type = 'button';
    plus.textContent = '+';
    plus.title = '增加分量';
    const apply = () => {
      num.textContent = fmtServings(state.servings) + ' 人份';
      refreshRecipePreview(state);
    };
    minus.onclick = () => { state.servings = clampServings(state.servings - 0.5); apply(); };
    plus.onclick = () => { state.servings = clampServings(state.servings + 0.5); apply(); };
    ctl.appendChild(lab);
    ctl.appendChild(minus);
    ctl.appendChild(num);
    ctl.appendChild(plus);
    apply();
    bar.appendChild(ctl);

    const exp = toolBtn('📤 导出');
    exp.onclick = () => exportPlan(dayToPlan(state.plan[state.dayIndex], state.servings));
    bar.appendChild(exp);
    return bar;
  }

  function renderAnswer(bubble, text, recipePlan){
    bubble.classList.add('rich');
    const answer = div('answer');
    bubble.appendChild(answer);
    const source = String(text == null ? '' : text);
    const lines = source.split(/\r?\n/);
    const parsed = parseRecipePlan(source);
    const recipeDays = recipePlan && Array.isArray(recipePlan.days)
      ? recipePlan.days.filter(d => hasAnyDish(d)) : [];
    const useStructured = recipeDays.length > parsed.days.length;
    const planDays = useStructured ? recipeDays : parsed.days;
    let firstUsed = -1;
    if (parsed.days.length) {
      for (let i = 0; i < lines.length; i++) {
        if (parsed.consumed.has(i)) { firstUsed = i; break; }
      }
    }
    let preText = '';
    if (firstUsed > 0) preText = lines.slice(0, firstUsed).join('\n').trim();
    else if (planDays.length && !parsed.days.length) preText = source.trim();
    if (preText) renderSections(answer, preText);
    if (planDays.length) {
      const block = div('plan-block');
      const title = div('plan-block-title');
      let label = '推荐食谱';
      if (planDays.length > 1) {
        const weekLabel = recipePlan && recipePlan.week
          ? ('第' + recipePlan.week + '周' + (recipePlan.theme ? ' · ' + recipePlan.theme : '') + '（' + planDays.length + ' 天）')
          : (planDays.length + ' 天可选');
        label += ' · ' + weekLabel;
      }
      const icon = document.createElement('span');
      icon.textContent = '🍽';
      const textSpan = document.createElement('span');
      textSpan.textContent = label;
      title.appendChild(icon);
      title.appendChild(textSpan);
      block.appendChild(title);
      const state = {
        plan: planDays, servings: 1, dayIndex: defaultDayIndex(planDays),
        dayEls: {}, weekNavEl: null
      };
      const cardsEl = div('plan-cards');
      state.cardsEl = cardsEl;
      block.appendChild(buildRecipeToolbar(state));
      const weekNav = buildWeekNav(state);
      if (weekNav) block.appendChild(weekNav);
      block.appendChild(cardsEl);
      renderPlanCards(cardsEl, state);
      answer.appendChild(block);
    }
    let postText = '';
    if (parsed.days.length) {
      const rest = [];
      const start = firstUsed >= 0 ? firstUsed : 0;
      for (let i = start; i < lines.length; i++) {
        if (!parsed.consumed.has(i)) rest.push(lines[i]);
      }
      postText = rest.join('\n').trim();
    } else if (!planDays.length) {
      postText = source.trim();
    }
    if (postText) renderSections(answer, postText);
    if (!answer.children.length) {
      const sec = div('sec');
      const body = div('sec-body');
      body.textContent = '（小暖没有返回内容）';
      sec.appendChild(body);
      answer.appendChild(sec);
    }
    scrollBottom();
  }

  function normalizePlan(p){
    p = p || {};
    const meals = {};
    MEAL_NAMES.forEach(m => {
      const arr = p.meals && Array.isArray(p.meals[m]) ? p.meals[m] : [];
      meals[m] = arr.map(x => String(x).trim().slice(0, 120)).filter(Boolean).slice(0, 60);
    });
    return {
      date: String(p.date || todayStr()).slice(0, 20),
      title: String(p.title || '我的今日食谱').slice(0, 80),
      servings: clampServings(p.servings),
      meals: meals,
      savedAt: Number(p.savedAt) || Date.now()
    };
  }

  function readLocalPlan(){
    try {
      const raw = localStorage.getItem(STORE_KEY);
      if (!raw) return null;
      const p = JSON.parse(raw);
      if (p && p.meals) return normalizePlan(p);
    } catch (e) {}
    return null;
  }

  function persistLocal(){
    if (!todayPlan) return;
    try { localStorage.setItem(STORE_KEY, JSON.stringify(todayPlan)); } catch (e) {}
  }

  function countTodayDishes(plan){
    if (!plan || !plan.meals) return 0;
    let n = 0;
    MEAL_NAMES.forEach(m => { n += Array.isArray(plan.meals[m]) ? plan.meals[m].length : 0; });
    return n;
  }

  function updateTodayBtn(){
    const b = document.getElementById('todayBtn');
    if (!b) return;
    const count = countTodayDishes(todayPlan);
    b.classList.toggle('has-plan', count > 0);
    const badge = document.getElementById('todayBadge');
    if (badge) {
      badge.hidden = count === 0;
      badge.textContent = String(count);
    }
  }

  function scheduleServerSave(){
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { saveTimer = null; saveServer(true); }, 900);
  }

  async function saveServer(silent){
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; }
    if (!todayPlan) return false;
    todayPlan.savedAt = Date.now();
    persistLocal();
    try {
      const resp = await fetch('/api/today', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(todayPlan)
      });
      const data = await resp.json();
      if (!data.ok) throw new Error(data.error || '保存失败');
      if (!silent) showToast('已保存今日食谱');
      return true;
    } catch (e) {
      if (!silent) showToast('保存失败：' + e.message + '（已保存在本机浏览器）');
      return false;
    }
  }

  function setTodayPlan(plan){
    todayPlan = normalizePlan(plan);
    persistLocal();
    scheduleServerSave();
    updateTodayBtn();
    renderTodayPanel();
  }

  function dayToPlan(day, servings){
    const meals = {};
    MEAL_NAMES.forEach(m => {
      meals[m] = (day && day.meals && Array.isArray(day.meals[m])) ? day.meals[m].slice() : [];
    });
    return normalizePlan({
      date: todayStr(),
      title: (day && day.title) || 'AI 推荐食谱',
      servings: servings,
      meals: meals,
      savedAt: Date.now()
    });
  }

  function importRecipeDay(state, idx){
    idx = Number.isInteger(idx) ? idx : state.dayIndex;
    const day = state.plan[idx];
    if (!day) return;
    const plan = dayToPlan(day, state.servings);
    if (todayPlan && hasAnyDish(todayPlan) &&
        !confirm('当前今日食谱已有菜品，替换后原内容会被覆盖（建议先导出保存）。继续吗？')) {
      return;
    }
    setTodayPlan(plan);
    saveServer(true);
    showToast('已设为今日食谱，可继续增减菜品');
    openToday(true);
  }

  function makeServingStepper(value, onChange){
    const ctl = div('serving-ctl');
    const lab = document.createElement('span');
    lab.textContent = '🍽 分量';
    const minus = document.createElement('button');
    minus.type = 'button';
    minus.textContent = '−';
    minus.title = '减少分量';
    const num = document.createElement('b');
    num.textContent = fmtServings(value) + ' 人份';
    const plus = document.createElement('button');
    plus.type = 'button';
    plus.textContent = '+';
    plus.title = '增加分量';
    minus.onclick = () => onChange(clampServings(value - 0.5));
    plus.onclick = () => onChange(clampServings(value + 0.5));
    ctl.appendChild(lab);
    ctl.appendChild(minus);
    ctl.appendChild(num);
    ctl.appendChild(plus);
    return ctl;
  }

  function renderTodayPanel(){
    const body = document.getElementById('todayBody');
    const foot = document.getElementById('todayFoot');
    if (!body || !foot) return;
    const st = body.scrollTop;
    body.innerHTML = '';
    if (!todayPlan) {
      foot.hidden = true;
      const empty = div('empty-plan');
      empty.innerHTML = '<span class="emoji">🍽</span>还没有今日食谱～<br>可以点下面的按钮让小暖推荐，也可以手动添加菜品。';
      const actions = div('empty-actions');
      const askBtn = toolBtn('✨ 让小暖推荐今日三餐', 'primary');
      askBtn.onclick = () => {
        closeToday();
        ask('请帮我推荐今天的一日三餐，用「早餐：」「午餐：」「晚餐：」的格式写出来，并简单说明搭配理由。');
      };
      const manual = toolBtn('✏️ 手动添加菜品');
      manual.onclick = () => {
        todayFocusMeal = '早餐';
        setTodayPlan({
          date: todayStr(), title: '我的今日食谱', servings: 1,
          meals: { '早餐': [], '午餐': [], '晚餐': [], '加餐': [] }
        });
      };
      actions.appendChild(askBtn);
      actions.appendChild(manual);
      empty.appendChild(actions);
      body.appendChild(empty);
      body.scrollTop = st;
      return;
    }
    foot.hidden = false;
    const meta = div('plan-meta');
    const title = document.createElement('span');
    title.className = 'plan-title';
    title.textContent = todayPlan.title || '我的今日食谱';
    meta.appendChild(title);
    if (todayPlan.date) {
      const date = document.createElement('span');
      date.className = 'plan-date';
      date.textContent = todayPlan.date;
      meta.appendChild(date);
    }
    meta.appendChild(makeServingStepper(todayPlan.servings, v => {
      todayFocusMeal = null;
      todayPlan.servings = v;
      setTodayPlan(todayPlan);
    }));
    body.appendChild(meta);
    const hint = div('plan-hint');
    hint.textContent = '修改会自动保存在本机浏览器；点「保存」会同步写入本机文件，同一局域网的电脑/手机可共用。调整分量会换算菜品里的克数、个数。';
    body.appendChild(hint);

    MEAL_NAMES.forEach(meal => {
      const dishes = todayPlan.meals[meal] || [];
      if (meal === '加餐' && !dishes.length) return;
      const card = div('plan-meal');
      const head = div('plan-meal-head');
      head.innerHTML = '<span class="meal-emoji">' + MEAL_ICON[meal] + '</span><span>' + meal + '</span><span class="count">' + dishes.length + ' 道</span>';
      card.appendChild(head);
      const list = div('dish-list');
      if (!dishes.length) {
        const none = div('dish-empty');
        none.textContent = '还没有菜品，在下面添加吧～';
        list.appendChild(none);
      }
      dishes.forEach((dish, idx) => {
        const row = div('dish-row');
        const txt = document.createElement('span');
        txt.className = 'txt';
        txt.textContent = scaleDish(dish, todayPlan.servings);
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'dish-del';
        del.textContent = '✕';
        del.title = '删除这道菜';
        del.setAttribute('aria-label', '删除 ' + dish);
        del.onclick = () => {
          todayFocusMeal = null;
          todayPlan.meals[meal].splice(idx, 1);
          setTodayPlan(todayPlan);
        };
        row.appendChild(txt);
        row.appendChild(del);
        list.appendChild(row);
      });
      card.appendChild(list);
      const add = div('add-row');
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.placeholder = '添加' + meal + '菜品，如：水煮蛋 1个';
      inp.autocomplete = 'off';
      inp.dataset.meal = meal;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = '＋ 添加';
      const doAdd = () => {
        const v = inp.value.trim();
        if (!v) return;
        const base = scaleDish(v, 1 / todayPlan.servings);
        if (!todayPlan.meals[meal]) todayPlan.meals[meal] = [];
        todayPlan.meals[meal].push(base);
        todayFocusMeal = meal;
        setTodayPlan(todayPlan);
      };
      btn.onclick = doAdd;
      inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); doAdd(); } };
      add.appendChild(inp);
      add.appendChild(btn);
      card.appendChild(add);
      body.appendChild(card);
    });
    body.scrollTop = st;
    if (todayFocusMeal) {
      const target = body.querySelector('input[data-meal="' + todayFocusMeal + '"]');
      todayFocusMeal = null;
      if (target) setTimeout(() => target.focus(), 0);
    }
  }

  function openToday(show){
    const ov = document.getElementById('todayOverlay');
    if (show) {
      renderTodayPanel();
      ov.hidden = false;
    } else {
      ov.hidden = true;
    }
  }
  function closeToday(){ document.getElementById('todayOverlay').hidden = true; }

  function downloadText(filename, content){
    const blob = new Blob(['\ufeff' + content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }

  function exportPlan(plan){
    if (!plan || !hasAnyDish(plan)) { showToast('还没有可导出的菜品'); return; }
    const date = plan.date || todayStr();
    downloadText('Foodmate-今日食谱-' + date + '.txt', planToText(plan));
    showToast('已导出食谱文件');
  }

  async function initToday(){
    const local = readLocalPlan();
    if (local) todayPlan = local;
    updateTodayBtn();
    renderTodayPanel();
    try {
      const resp = await fetch('/api/today');
      const data = await resp.json();
      if (data.ok && data.plan) {
        const server = normalizePlan(data.plan);
        if (!todayPlan || (server.savedAt || 0) > (todayPlan.savedAt || 0)) {
          todayPlan = server;
          persistLocal();
          updateTodayBtn();
          renderTodayPanel();
        }
      }
    } catch (e) {}
  }

  async function ask(question){
    if (send.disabled) return;
    addMsg('user', question);
    input.value = '';
    send.disabled = true;
    const loading = addMsg('ai', '');
    const dots = document.createElement('div');
    dots.className = 'dots';
    dots.innerHTML = '<span></span><span></span><span></span>';
    loading.bubble.appendChild(dots);
    scrollBottom();
    try {
      const resp = await fetch('/api/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: question })
      });
      const data = await resp.json();
      loading.bubble.innerHTML = '';
      if (data.ok) {
        renderAnswer(loading.bubble, data.answer || '', data.recipe_plan || null);
        addRefs(loading.body, data.refs);
        // 记录到当前用户码，供跨设备恢复
        const arr = LS.get('foodmate_chat', []);
        arr.push({role:'user', text: question});
        arr.push({role:'ai', text: data.answer || '', refs: data.refs || []});
        LS.set('foodmate_chat', arr.slice(-80));
        pushAccount();
      } else {
        loading.bubble.textContent = '出错了：' + (data.error || '未知错误');
      }
    } catch (e) {
      loading.bubble.innerHTML = '';
      loading.bubble.textContent = '连接失败：' + e.message;
    } finally {
      send.disabled = false;
      input.focus();
      scrollBottom();
    }
  }

  send.onclick = () => { const q = input.value.trim(); if (q) ask(q); };
  input.onkeydown = e => { if (e.key === 'Enter') { const q = input.value.trim(); if (q) ask(q); } };
  document.querySelectorAll('.chip').forEach(c => c.onclick = () => ask(c.textContent.trim()));

  document.getElementById('todayBtn').onclick = () => openToday(true);
  document.getElementById('todayClose').onclick = closeToday;
  document.getElementById('todayOverlay').addEventListener('click', e => {
    if (e.target.id === 'todayOverlay') closeToday();
  });
  document.getElementById('todaySave').onclick = () => saveServer(false);
  document.getElementById('todayExport').onclick = () => exportPlan(todayPlan);
  document.getElementById('todayClear').onclick = () => {
    if (!todayPlan) return;
    if (!confirm('确定清空今日食谱的所有菜品吗？')) return;
    MEAL_NAMES.forEach(m => { todayPlan.meals[m] = []; });
    todayFocusMeal = null;
    setTodayPlan(todayPlan);
    showToast('已清空今日食谱');
  };

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') { closeToday(); document.getElementById('accountModal').hidden = true; }
  });

  // ===== 账号弹窗 / 周报下载 =====
  const accountModal = document.getElementById('accountModal');
  const accountMsg = document.getElementById('accountModalMsg');
  document.getElementById('accountSwitchBtn').onclick = () => { accountModal.hidden = false; };
  document.getElementById('accountModalClose').onclick = () => { accountModal.hidden = true; };
  document.getElementById('btnCopyId').onclick = async () => {
    try { await navigator.clipboard.writeText(currentId()); showToast('已复制健康ID'); }
    catch(e){ showToast('复制失败，请手动选中'); }
  };
  document.getElementById('btnSwitchAccount').onclick = async () => {
    const v = document.getElementById('accountSwitchInput').value.trim();
    if(!v){ accountMsg.textContent = '请输入健康ID'; return; }
    LS.set('foodmate_id', v); CURRENT_ID = v; ensureAccount();
    await pullAccount('switch');
    renderChatFromStore();
    accountMsg.textContent = '已切换到 ' + v + '，数据已加载。';
    accountModal.hidden = true;
  };
  document.getElementById('btnNewAccount').onclick = async () => {
    const id = newId();
    LS.set('foodmate_id', id); CURRENT_ID = id; clearLocalData();
    await pushAccount(); ensureAccount();
    chatInner.innerHTML = '';
    accountMsg.textContent = '已生成新编码 ' + id + '。';
  };
  document.getElementById('weeklyReportBtn').onclick = async () => {
    try {
      const res = await post('/api/account/report', {code: currentId()});
      if(!res.ok) throw new Error(res.error || '导出失败');
      downloadText('Foodmate周报_' + currentId() + '.txt', res.text);
      showToast('周报已下载');
    } catch(e){ showToast('导出失败：' + e.message); }
  };

  input.focus();
  initToday();
  // 先按本地缓存秒开，再从服务端按健康ID同步
  ensureAccount();
  const hadChat = renderChatFromStore();
  pullAccount('boot').then(() => {
    if(!hadChat) renderChatFromStore();
    else {
      // 服务端若有更新，重绘一次
      const hist = LS.get('foodmate_chat', []);
      if(hist.length){ chatInner.innerHTML=''; renderChatFromStore(); }
    }
  });
</script>
</body>
</html>"""


def load_html():
    """优先读同目录 index.html（多页面产品界面）；没有就用内嵌的单页界面兜底。"""
    path = os.path.join(BASE_DIR, "index.html")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except OSError:
            pass
    return HTML_PAGE


def load_promo():
    """读同目录 promo.html（宣传页）；与产品同源，按钮可直接跳到「/」。"""
    path = os.path.join(BASE_DIR, "promo.html")
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except OSError:
            pass
    return "<!doctype html><html><meta charset='utf-8'><title>Foodmate 小暖</title><body style='font-family:sans-serif;padding:40px'><h1>Foodmate 小暖</h1><p><a href='/'>点击进入产品 →</a></p></body></html>"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 不在控制台刷访问日志

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send(200, load_html())
        elif path in ("/promo", "/promo.html"):
            self._send(200, load_promo())
        elif path == "/api/health":
            self._send(200, json.dumps({"ok": True, "engine": "foodmate"}), "application/json; charset=utf-8")
        elif path == "/api/today":
            self._send(
                200,
                json.dumps({"ok": True, "plan": _load_plan()}, ensure_ascii=False),
                "application/json; charset=utf-8",
            )
        elif path == "/api/weather":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            city = (qs.get("city") or ["福州"])[0]
            w = weather_of(city)
            self._send(200, json.dumps({"ok": bool(w), "weather": w, "advice": weather_advice(w)},
                                       ensure_ascii=False), "application/json; charset=utf-8")
        elif path == "/api/seasonal":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            city = (qs.get("city") or ["福州"])[0]
            w = weather_of(city)
            s = recipe_bot.seasonal_context(w)
            s["weather"] = w
            s["weather_advice"] = weather_advice(w)
            self._send(200, json.dumps({"ok": True, "seasonal": s}, ensure_ascii=False),
                       "application/json; charset=utf-8")
        elif path == "/api/transient-options":
            self._send(200, json.dumps({"ok": True, "options": TRANSIENT_OPTIONS},
                                       ensure_ascii=False), "application/json; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        else:
            self._send(404, "Not Found", "text/plain; charset=utf-8")

    def do_POST(self):
        allowed = ("/api/ask", "/api/chat", "/api/today", "/api/recommend",
                   "/api/record-feedback", "/api/diet-analysis", "/api/weekly-summary", "/api/weather",
                   "/api/account/load", "/api/account/save", "/api/account/report")
        if self.path not in allowed:
            self._send(404, "Not Found", "text/plain; charset=utf-8")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            if self.path == "/api/today":
                plan = _clean_plan(data)
                _save_plan(plan)
                payload = {"ok": True, "plan": plan}
            elif self.path == "/api/weather":
                w = weather_of(data.get("city") or "福州")
                payload = {"ok": bool(w), "weather": w, "advice": weather_advice(w)}
            elif self.path == "/api/recommend":
                code = (data.get("code") or "").strip() or "TCM-DEMO-LOCAL"
                profile = data.get("profile")
                force = bool(data.get("force"))
                transient = data.get("transient")
                w = weather_of((profile or {}).get("city") or "福州")
                plan = get_week_plan(code, profile, force=force, transient=transient, weather=w,
                                     week_no=data.get("week"), extra_prefs=data.get("extra_prefs"))
                payload = dict(plan, ok=True)
            elif self.path == "/api/diet-analysis":
                payload = analyze_diet_day(data.get("day") or {}, data.get("profile"))
            elif self.path == "/api/weekly-summary":
                payload = weekly_summary(data.get("days") or data.get("diet_days") or {}, data.get("profile"))
            elif self.path == "/api/record-feedback":
                meal = str(data.get("meal") or "").strip()
                if not meal:
                    payload = {"ok": False, "error": "餐食描述不能为空"}
                else:
                    profile = data.get("profile") or {}
                    q = f"我吃了{meal}，请给温和的饮食调整建议"
                    if profile.get("chronic"):
                        q += "，我有" + "、".join(profile["chronic"])
                    if profile.get("allergy"):
                        q += "，我" + "、".join(profile["allergy"])
                    answer, hits, _, _ = recipe_bot.ask(q)
                    lines = [ln.strip(" -•·\t") for ln in answer.splitlines() if ln.strip()][:4]
                    suggestion = lines[-1] if lines else None
                    payload = {"ok": True,
                               "feedback": {"lines": lines or [answer[:80]], "suggestion": suggestion,
                                            "refs": [{"id": it["id"], "cat": it["cat"]} for _, it in hits]}}
            elif self.path == "/api/account/load":
                code = (data.get("code") or "").strip()
                if not code:
                    payload = {"ok": False, "error": "用户码不能为空"}
                else:
                    d = load_user(code)
                    if d.get("error"):
                        payload = {"ok": False, "error": d["error"]}
                    else:
                        payload = {"ok": True, "exists": d["exists"], "profile": d["profile"],
                                   "logs": d["logs"], "chat": d["chat"], "week_plan": d["week_plan"],
                                   "diet_days": d["diet_days"], "transient": d["transient"],
                                   "week_start": d["week_start"], "updated_at": d["updated_at"]}
            elif self.path == "/api/account/save":
                code = (data.get("code") or "").strip()
                if not code:
                    payload = {"ok": False, "error": "用户码不能为空"}
                else:
                    # 只纳入本次实际传来的字段，避免用 None 覆盖掉服务端已有的周食谱/饮食记录
                    fields = ("profile", "logs", "chat", "week_plan", "diet_days", "transient", "week_start")
                    patch = {k: data[k] for k in fields if k in data}
                    payload = save_user(code, patch)
            elif self.path == "/api/account/report":
                code = (data.get("code") or "").strip()
                payload = ({"ok": False, "error": "用户码不能为空"} if not code else
                           {"ok": True, "code": code, "text": build_report_text(code)})
            else:
                # /api/ask 与 /api/chat 共用；/api/chat 兼容多页面版字段 message
                question = (data.get("question") or data.get("message") or "").strip()
                if not question:
                    raise ValueError("问题不能为空")
                w = weather_of((data.get("profile") or {}).get("city") or "福州")
                answer, hits, has_recipe, has_rule = recipe_bot.ask(question, seasonal_prompt_text(w))
                refs = [
                    {"id": item["id"], "cat": item["cat"], "situation": item["situation"]}
                    for _, item in hits
                ]
                recipe_plan = None
                if _is_week_query(question) or has_recipe:
                    ctx = recipe_bot.get_recipe_context(question)
                    if ctx:
                        recipe_plan = _week_plan_from_context(ctx)
                    elif data.get("week_plan"):
                        recipe_plan = data.get("week_plan")
                regenerate = bool(re.search(r"不满意|重新生成|换一份|换一周|重做|重新推荐|不想吃这个|换掉", question))
                payload = {
                    "ok": True,
                    "answer": answer,
                    "refs": refs,
                    "recipe": has_recipe,
                    "rule": has_rule,
                    "recipe_plan": recipe_plan,
                    "regenerate": regenerate,
                }
        except urllib.error.HTTPError as e:
            if e.code == 401:
                msg = (
                    "密钥认证失败(401)。程序当前读到的密钥是：[{prev}]（来源：{src}）。"
                    "如果这个预览不是你那把 Key，说明 key.txt 没放对位置或跑的是旧脚本；"
                    "如果预览正确，去百炼控制台确认这把 Key 状态正常、未删除。"
                ).format(prev=recipe_bot.key_preview(), src=recipe_bot.KEY_SOURCE)
                payload = {"ok": False, "error": msg}
            else:
                payload = {"ok": False, "error": f"HTTP {e.code}：" + e.read().decode("utf-8", "ignore")[:200]}
        except Exception as e:
            payload = {"ok": False, "error": str(e)}
        self._send(200, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")


def pick_port(start):
    """端口被占用就往后找一个可用的"""
    import socket
    for p in range(start, start + 20):
        s = socket.socket()
        try:
            s.bind((HOST, p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return start


def main():
    if recipe_bot.API_KEY == "YOUR_API_KEY_HERE":
        print("还没有检测到密钥。请用记事本新建一个 key.txt 文件，")
        print("把 sk- 开头的密钥贴进去，和 web_app.py 放在同一个文件夹，再运行本文件。")
        return

    # 显示密钥预览和来源，方便排查（只露头尾，不泄露完整密钥）
    print(f"  当前使用的密钥：{recipe_bot.key_preview()}")
    print(f"  密钥来源：{recipe_bot.KEY_SOURCE}  ← 请确认这是你放 key.txt 的那个文件夹")

    port = pick_port(PORT)
    lan_ip = get_lan_ip()
    local_url = f"http://127.0.0.1:{port}"
    phone_url = f"http://{lan_ip}:{port}"
    print("=" * 56)
    print("  Foodmate · AI 暖心饮食规划师（网页版）已启动")
    print(f"  【电脑访问】{local_url}")
    print(f"  【手机访问】{phone_url}   ← 手机和电脑连同一个 WiFi")
    print("  手机用法：确保手机与电脑在同一 WiFi，用手机浏览器打开上面")
    print("           的「手机访问」地址即可（首次可能要允许防火墙）")
    print("  今日食谱保存到同目录 today_recipe.json，可导出为 txt")
    print(f"  用户数据保存位置：{DATA_DIR}  ← 按用户码存文件，别删这个文件夹")
    print("  多人展示：每人输自己的健康ID看各自数据；换设备输同一个码数据自动加载")
    print("  停止服务：在控制台按 Ctrl + C")
    print("=" * 56)

    # 稍等服务器起来再开浏览器（电脑上打开本机地址）；设 NO_BROWSER=1 可关闭
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(local_url)).start()
    server = ThreadingHTTPServer((HOST, port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务已停止，再见～")
        server.shutdown()


if __name__ == "__main__":
    main()
