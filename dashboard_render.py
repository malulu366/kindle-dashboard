#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kindle 极简看板渲染脚本  (天气 + 日历 + 时钟)
在树莓派 / NAS 上定时运行，输出一张适配 Kindle PW3 的高对比 8-bit 灰度 PNG。
Kindle 端用 kindle-dash 定时拉取这张图并用 fbink 全屏刷新。

依赖:  pip3 install pillow requests
中文字体(树莓派):  sudo apt install fonts-noto-cjk fonts-dejavu
数据源:  天气=Open-Meteo(免费免密钥)   日历=任意 ICS 链接(如 Google 日历的私密 iCal 地址)

用法:
  python3 dashboard_render.py            # 正常：联网取数据，输出 OUT_PATH
  python3 dashboard_render.py --sample   # 离线样图：用假数据预览布局
"""

import os, sys, math, datetime as dt, urllib.request, json, textwrap

# ============== 需要你改的配置 ==============
CITY_NAME = "Orange, CT"         # 显示用地名
LAT, LON  = 41.279, -73.026      # 你的纬度、经度(Open-Meteo 用)
TZ        = "America/New_York"   # 时区
ICS_URL   = os.environ.get("DASH_ICS_URL", "")  # 日历 ICS 链接；留空则不显示日历。建议用环境变量传入，别写死在文件里
NEWS_URL  = os.environ.get("DASH_NEWS_URL", "https://news.google.com/rss?hl=zh-CN&gl=CN&ceid=CN:zh-Hans")  # 新闻 RSS(默认 Google 新闻简体)；留空则不显示
OUT_PATH  = os.environ.get("DASH_OUT", "/var/www/html/dashboard.png")  # 输出路径(放到你的网页服务器根目录)
MAX_EVENTS = 5                   # 日历最多显示几条
MAX_NEWS   = 6                   # 新闻最多显示几条
# ===========================================

W, H = 1072, 1448                # PW3 分辨率(竖屏)
MARGIN = 48
BLACK, GRAY, LGRAY, WHITE = 0, 110, 190, 255

from PIL import Image, ImageDraw, ImageFont

def _find_font(cands):
    for p in cands:
        if os.path.exists(p):
            return p
    return None

SANS = _find_font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
])
SANS_B = _find_font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
])
CJK = _find_font([
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
])
CJK_B = _find_font([
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
]) or CJK

def font(size, bold=False, cjk=False):
    path = (CJK_B if bold else CJK) if (cjk and CJK) else (SANS_B if bold else SANS)
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()

# 天气代码 -> 简短中文描述 + 符号(Open-Meteo WMO code)
WMO = {
    0:("晴","☀"),1:("多云间晴","🌤"),2:("多云","⛅"),3:("阴","☁"),
    45:("雾","🌫"),48:("雾凇","🌫"),
    51:("毛毛雨","🌧"),53:("小雨","🌧"),55:("中雨","🌧"),
    61:("小雨","🌧"),63:("中雨","🌧"),65:("大雨","🌧"),
    71:("小雪","❄"),73:("中雪","❄"),75:("大雪","❄"),77:("雪粒","❄"),
    80:("阵雨","🌦"),81:("阵雨","🌦"),82:("强阵雨","⛈"),
    85:("阵雪","❄"),86:("强阵雪","❄"),
    95:("雷阵雨","⛈"),96:("雷阵雨伴雹","⛈"),99:("强雷暴","⛈"),
}

def get_weather():
    url = (f"https://api.open-meteo.com/v1/forecast?latitude={LAT}&longitude={LON}"
           f"&current=temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m"
           f"&daily=weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"
           f"&timezone={urllib.parse.quote(TZ)}&forecast_days=4&temperature_unit=celsius&wind_speed_unit=kmh")
    with urllib.request.urlopen(url, timeout=20) as r:
        return json.load(r)

def parse_ics(text, now, days=7):
    """极简 ICS 解析：取未来 days 天内的非重复事件(SUMMARY/DTSTART)。不处理 RRULE 重复规则。"""
    events = []
    cur = {}
    # 处理折行(以空格/制表符开头的续行)
    lines = []
    for raw in text.splitlines():
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    for ln in lines:
        if ln == "BEGIN:VEVENT":
            cur = {}
        elif ln == "END:VEVENT":
            if "start" in cur:
                events.append(cur)
            cur = {}
        elif ln.startswith("SUMMARY"):
            cur["summary"] = ln.split(":", 1)[-1].strip()
        elif ln.startswith("DTSTART"):
            v = ln.split(":", 1)[-1].strip()
            cur["start"], cur["allday"] = _parse_dt(v, ln)
    end = now + dt.timedelta(days=days)
    out = [e for e in events if e.get("start") and now.date() <= e["start"].date() <= end.date()]
    out.sort(key=lambda e: e["start"])
    return out

def _parse_dt(v, header):
    try:
        if "VALUE=DATE" in header or (len(v) == 8 and v.isdigit()):
            return dt.datetime.strptime(v[:8], "%Y%m%d"), True
        if v.endswith("Z"):
            d = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
            return d, False
        return dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S"), False
    except Exception:
        return None, False

def get_events(now):
    if not ICS_URL:
        return []
    try:
        req = urllib.request.Request(ICS_URL, headers={"User-Agent": "kindle-dash"})
        with urllib.request.urlopen(req, timeout=20) as r:
            text = r.read().decode("utf-8", "replace")
        return parse_ics(text, now)[:MAX_EVENTS]
    except Exception as e:
        return [{"summary": f"(日历读取失败: {e})", "start": now, "allday": True}]

import re, html
def get_news():
    if not NEWS_URL:
        return []
    try:
        req = urllib.request.Request(NEWS_URL, headers={"User-Agent": "Mozilla/5.0 kindle-dash"})
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode("utf-8", "replace")
        # 取每个 <item>/<entry> 里的第一个 <title>（跳过频道标题）
        items = re.findall(r"<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>", raw, re.S | re.I)
        titles = []
        for it in items:
            m = re.search(r"<title\b[^>]*>(.*?)</title>", it, re.S | re.I)
            if not m:
                continue
            t = m.group(1)
            t = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", t, flags=re.S)
            t = re.sub(r"<[^>]+>", "", t)
            t = html.unescape(t).strip()
            t = re.sub(r"\s+[-—–]\s+[^-—–]{1,20}$", "", t)  # 去掉 Google 新闻的 " - 来源" 后缀
            if t:
                titles.append(t)
            if len(titles) >= MAX_NEWS:
                break
        return titles
    except Exception as e:
        return [f"(新闻读取失败: {e})"]

# ---------------- 天气图标(矢量手绘，黑白高对比) ----------------
def wmo_kind(code):
    c = int(code)
    if c == 0: return "sun"
    if c in (1,2): return "partly"
    if c == 3: return "cloud"
    if c in (45,48): return "fog"
    if c in (51,53,55,61,63,65,80,81,82): return "rain"
    if c in (71,73,75,77,85,86): return "snow"
    if c in (95,96,99): return "thunder"
    return "cloud"

def _cloud(d, cx, cy, w, outline=BLACK, fill=WHITE, lw=4):
    # 以 (cx,cy) 为云体中心，w 为宽度画一朵云
    r = w*0.28
    lobes = [(cx-w*0.28, cy, r), (cx+w*0.05, cy-r*0.55, r*1.15), (cx+w*0.30, cy, r*0.95)]
    base_top = cy+r*0.2
    d.rounded_rectangle([cx-w*0.42, base_top-r*0.5, cx+w*0.42, cy+r*0.9],
                        radius=r*0.7, fill=fill, outline=None)
    for lx, ly, lr in lobes:
        d.ellipse([lx-lr, ly-lr, lx+lr, ly+lr], fill=fill, outline=None)
    # 轮廓(再描一遍边)
    d.rounded_rectangle([cx-w*0.42, base_top-r*0.5, cx+w*0.42, cy+r*0.9],
                        radius=r*0.7, outline=outline, width=lw)
    for lx, ly, lr in lobes:
        d.arc([lx-lr, ly-lr, lx+lr, ly+lr], 180, 360, fill=outline, width=lw)

def _sun(d, cx, cy, r, rays=True, outline=BLACK, fill=LGRAY, lw=4):
    if rays:
        for a in range(0, 360, 45):
            rad = math.radians(a)
            x1 = cx + math.cos(rad)*(r*1.35); y1 = cy + math.sin(rad)*(r*1.35)
            x2 = cx + math.cos(rad)*(r*1.75); y2 = cy + math.sin(rad)*(r*1.75)
            d.line([x1,y1,x2,y2], fill=outline, width=lw)
    d.ellipse([cx-r, cy-r, cx+r, cy+r], fill=fill, outline=outline, width=lw)

def draw_icon(d, x, y, size, kind):
    """在以 (x,y) 为左上、size 为边长的方框里画天气图标。"""
    cx, cy = x+size/2, y+size/2
    lw = max(3, int(size/20))
    if kind == "sun":
        _sun(d, cx, cy, size*0.26, lw=lw)
    elif kind == "partly":
        _sun(d, cx+size*0.18, cy-size*0.16, size*0.17, lw=max(2,lw-1))
        _cloud(d, cx-size*0.05, cy+size*0.12, size*0.74, lw=lw)
    elif kind == "cloud":
        _cloud(d, cx, cy, size*0.82, lw=lw)
    elif kind == "fog":
        _cloud(d, cx, cy-size*0.12, size*0.74, lw=lw)
        for i in range(3):
            yy = cy+size*0.22+i*size*0.14
            d.line([cx-size*0.34, yy, cx+size*0.34, yy], fill=GRAY, width=lw)
    elif kind == "rain":
        _cloud(d, cx, cy-size*0.12, size*0.78, lw=lw)
        for i in range(3):
            xx = cx-size*0.24+i*size*0.24
            d.line([xx, cy+size*0.20, xx-size*0.08, cy+size*0.40], fill=BLACK, width=lw)
    elif kind == "snow":
        _cloud(d, cx, cy-size*0.12, size*0.78, lw=lw)
        for i in range(3):
            xx = cx-size*0.24+i*size*0.24; yy = cy+size*0.28
            for a in (0,60,120):
                rad = math.radians(a)
                d.line([xx-math.cos(rad)*size*0.07, yy-math.sin(rad)*size*0.07,
                        xx+math.cos(rad)*size*0.07, yy+math.sin(rad)*size*0.07], fill=BLACK, width=max(2,lw-1))
    elif kind == "thunder":
        _cloud(d, cx, cy-size*0.12, size*0.78, lw=lw)
        bolt = [(cx+size*0.04, cy+size*0.10),(cx-size*0.14, cy+size*0.34),
                (cx-size*0.01, cy+size*0.34),(cx-size*0.10, cy+size*0.52),
                (cx+size*0.18, cy+size*0.22),(cx+size*0.03, cy+size*0.22)]
        d.polygon(bolt, fill=BLACK)

# ---------------- 绘制 ----------------
WD = ["周一","周二","周三","周四","周五","周六","周日"]

def draw(now, weather, events, news):
    img = Image.new("L", (W, H), WHITE)
    d = ImageDraw.Draw(img)
    x = MARGIN; y = MARGIN

    # 顶部：大时钟
    clock = now.strftime("%H:%M")
    f_clock = font(220, bold=True)
    d.text((x, y-20), clock, font=f_clock, fill=BLACK)
    # 日期(右上)
    datestr = f"{now.month}月{now.day}日 {WD[now.weekday()]}"
    f_date = font(46, bold=True, cjk=True)
    dbox = d.textbbox((0,0), datestr, font=f_date)
    d.text((W-MARGIN-(dbox[2]-dbox[0]), y+40), datestr, font=f_date, fill=BLACK)
    f_city = font(34, cjk=True)
    cbox = d.textbbox((0,0), CITY_NAME, font=f_city)
    d.text((W-MARGIN-(cbox[2]-cbox[0]), y+108), CITY_NAME, font=f_city, fill=GRAY)
    y += 260
    d.line([(MARGIN,y),(W-MARGIN,y)], fill=BLACK, width=3); y += 40

    # 当前天气大块
    cur = weather.get("current", {})
    code = int(cur.get("weather_code", 0))
    desc, _sym = WMO.get(code, ("—",""))
    temp = cur.get("temperature_2m")
    feels = cur.get("apparent_temperature")
    hum = cur.get("relative_humidity_2m")
    wind = cur.get("wind_speed_10m")
    f_temp = font(150, bold=True)
    d.text((x, y), f"{round(temp)}°", font=f_temp, fill=BLACK)
    f_desc = font(60, bold=True, cjk=True)
    d.text((x+300, y+10), desc, font=f_desc, fill=BLACK)
    f_sub = font(38, cjk=True)
    d.text((x+300, y+90), f"体感 {round(feels)}°  湿度 {hum}%  风 {round(wind)}km/h",
           font=f_sub, fill=GRAY)
    draw_icon(d, W-MARGIN-190, y-6, 190, wmo_kind(code))
    y += 210
    d.line([(MARGIN,y),(W-MARGIN,y)], fill=LGRAY, width=2); y += 36

    # 未来几天预报
    daily = weather.get("daily", {})
    dates = daily.get("time", [])
    n = min(4, len(dates))
    if n:
        colw = (W-2*MARGIN)//n
        f_dd = font(34, bold=True, cjk=True)
        f_dt = font(40, bold=True)
        f_dp = font(28, cjk=True)
        for i in range(n):
            cx = MARGIN + i*colw
            dd = dt.datetime.strptime(dates[i], "%Y-%m-%d")
            lab = "今天" if i == 0 else WD[dd.weekday()]
            d.text((cx, y), lab, font=f_dd, fill=BLACK)
            dcode = int(daily["weather_code"][i])
            draw_icon(d, cx, y+42, 78, wmo_kind(dcode))
            hi = round(daily["temperature_2m_max"][i]); lo = round(daily["temperature_2m_min"][i])
            d.text((cx+96, y+52), f"{hi}°", font=f_dt, fill=BLACK)
            d.text((cx+96, y+98), f"{lo}°", font=f_dp, fill=GRAY)
            pop = daily.get("precipitation_probability_max",[None]*n)[i]
            if pop is not None:
                d.text((cx, y+140), f"降水 {pop}%", font=f_dp, fill=GRAY)
        y += 210
    d.line([(MARGIN,y),(W-MARGIN,y)], fill=BLACK, width=3); y += 36

    # 日历议程（仅在配置了日历时显示）
    if ICS_URL:
        f_h = font(48, bold=True, cjk=True)
        d.text((x, y), "日程", font=f_h, fill=BLACK); y += 76
        f_ev = font(40, cjk=True)
        f_evt = font(36, bold=True, cjk=True)
        if not events:
            d.text((x, y), "— 暂无即将到来的日程 —", font=f_ev, fill=GRAY); y += 60
        else:
            last_day = None
            for e in events:
                st = e["start"]; day = st.date()
                if day != last_day:
                    lab = "今天" if day == now.date() else (
                          "明天" if day == now.date()+dt.timedelta(days=1) else f"{day.month}月{day.day}日 {WD[day.weekday()]}")
                    d.text((x, y), lab, font=font(30, bold=True, cjk=True), fill=GRAY); y += 46
                    last_day = day
                tlab = "全天" if e.get("allday") else st.strftime("%H:%M")
                d.text((x+16, y), tlab, font=f_evt, fill=BLACK)
                summ = e.get("summary","(无标题)")
                maxw = W - MARGIN - (x+180)
                while d.textbbox((0,0), summ, font=f_ev)[2] > maxw and len(summ) > 1:
                    summ = summ[:-2]
                if summ != e.get("summary"): summ += "…"
                d.text((x+180, y), summ, font=f_ev, fill=BLACK); y += 58
                if y > H-240: break
        y += 20
        d.line([(MARGIN,y),(W-MARGIN,y)], fill=LGRAY, width=2); y += 36

    # 新闻
    if news:
        f_h = font(48, bold=True, cjk=True)
        d.text((x, y), "新闻", font=f_h, fill=BLACK); y += 78
        f_n = font(36, cjk=True)
        lh = 50
        for t in news:
            d.ellipse([x+4, y+16, x+16, y+28], fill=BLACK)
            # 按宽度折成最多两行
            maxw = W - MARGIN - (x+40)
            rest = t; rows = []
            while rest and len(rows) < 2:
                cut = len(rest)
                while cut > 1 and d.textbbox((0,0), rest[:cut], font=f_n)[2] > maxw:
                    cut -= 1
                rows.append(rest[:cut]); rest = rest[cut:]
            if rest:
                rows[-1] = rows[-1][:-1] + "…"
            for r in rows:
                d.text((x+40, y), r, font=f_n, fill=BLACK); y += lh
            y += 14
            if y > H-110: break

    # 底部：更新时间
    f_foot = font(28, cjk=True)
    foot = f"更新于 {now.strftime('%Y-%m-%d %H:%M')}"
    d.text((MARGIN, H-MARGIN-10), foot, font=f_foot, fill=GRAY)

    return img

def main():
    sample = "--sample" in sys.argv
    import zoneinfo
    try:
        now = dt.datetime.now(zoneinfo.ZoneInfo(TZ)).replace(tzinfo=None)
    except Exception:
        now = dt.datetime.now()
    if sample:
        now = dt.datetime(2026,12,28,9,45)
        weather = {"current":{"weather_code":3,"temperature_2m":1.4,"apparent_temperature":-3.2,
                   "relative_humidity_2m":72,"wind_speed_10m":18},
                   "daily":{"time":["2026-12-28","2026-12-29","2026-12-30","2026-12-31"],
                   "weather_code":[3,71,2,0],"temperature_2m_max":[3,0,5,6],
                   "temperature_2m_min":[-2,-5,-1,0],"precipitation_probability_max":[20,80,10,0]}}
        events = [
            {"summary":"晨会 / Standup","start":now.replace(hour=10,minute=0),"allday":False},
            {"summary":"供应商电话 (Zhengzhou OEM)","start":now.replace(hour=14,minute=30),"allday":False},
            {"summary":"Hannah 钢琴课","start":(now+dt.timedelta(days=1)).replace(hour=16,minute=0),"allday":False},
            {"summary":"车型评审材料截止","start":(now+dt.timedelta(days=2)),"allday":True},
            {"summary":"周五团队复盘","start":(now+dt.timedelta(days=3)).replace(hour=15,minute=0),"allday":False},
        ]
        news = ["示例新闻标题一：这是一条用于预览布局的较长的新闻标题可能会折成两行",
                "示例新闻标题二：天气与看板联动测试",
                "示例新闻标题三：Kindle 墨水屏低功耗看板上线",
                "示例新闻标题四：供应链与车市动态",
                "示例新闻标题五：本地要闻速览"]
    else:
        try: weather = get_weather()
        except Exception as e:
            weather = {"current":{"weather_code":0,"temperature_2m":0,"apparent_temperature":0,
                       "relative_humidity_2m":0,"wind_speed_10m":0},"daily":{}}
            print("weather error:", e, file=sys.stderr)
        events = get_events(now)
        news = get_news()

    img = draw(now, weather, events, news)
    tmp = OUT_PATH + ".tmp.png"
    os.makedirs(os.path.dirname(os.path.abspath(OUT_PATH)) or ".", exist_ok=True)
    img.save(tmp, "PNG")
    os.replace(tmp, OUT_PATH)
    print("wrote", OUT_PATH)

if __name__ == "__main__":
    import urllib.parse
    main()
