import os
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin
import xml.etree.ElementTree as ET
from xml.dom import minidom
import requests
from bs4 import BeautifulSoup

URL = "https://ctvlimon.com/programacion/"
OUTPUT_XML = "epg_ctvlimon.xml"
CHANNEL_ID = "CTVLimon.cr"
CHANNEL_NAME = "CTV Limón (Casino TV)"
CHANNEL_LOGO = "https://ctvlimon.com/uploads/a05a1fe9bfecb390c13858bd.png"

TZ_CR = timezone(timedelta(hours=-6))

DIAS_MAP = {
    0: "Lunes",
    1: "Martes",
    2: "Miércoles",
    3: "Jueves",
    4: "Viernes",
    5: "Sábado",
    6: "Domingo",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-CR,es;q=0.9,en;q=0.8",
}

TIME_RANGE_RE = re.compile(r"^(\d{1,2}:\d{2})\s*[–\-—]\s*(\d{1,2}:\d{2})$")


def fetch_html(url: str, intentos: int = 3) -> str:
    """Descarga el HTML con reintentos y codificación UTF-8 segura."""
    last_error = None
    for intento in range(1, intentos + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.text
        except requests.RequestException as e:
            last_error = e
            print(f"[AVISO] Intento {intento}/{intentos} falló: {e}")
            if intento < intentos:
                time.sleep(2 * intento)
    raise last_error


def fetch_schedule_by_day() -> tuple[dict[str, list[dict]], str]:
    """Extrae la programación semanal directamente desde las tarjetas HTML de ctvlimon.com/programacion/."""
    html = fetch_html(URL)
    soup = BeautifulSoup(html, "html.parser")

    channel_logo = CHANNEL_LOGO
    icon_link = soup.select_one('link[rel~="icon"][href]')
    if icon_link and icon_link.get("href"):
        channel_logo = urljoin(URL, icon_link["href"].strip())

    schedule: dict[str, list[dict]] = {day: [] for day in DIAS_MAP.values()}

    panels = soup.select("div.ps-week-panel[data-ps-week-panel]")
    for panel in panels:
        day_heading = panel.select_one("h3.ps-week-day-title")
        if not day_heading:
            continue
        day_name = day_heading.get_text(" ", strip=True)
        if day_name not in schedule:
            continue

        for card in panel.select("article.ps-card"):
            time_el = card.select_one("span.ps-time")
            title_el = card.select_one("h3.ps-title")
            if not time_el or not title_el:
                continue

            time_text = " ".join(time_el.get_text(" ", strip=True).split())
            match = TIME_RANGE_RE.match(time_text)
            if not match:
                continue

            start_str, end_str = match.group(1), match.group(2)
            title = " ".join(title_el.get_text(" ", strip=True).split())

            cat_el = card.select_one("span.ps-cat-name")
            category = (
                " ".join(cat_el.get_text(" ", strip=True).split())
                if cat_el
                else "General"
            )

            desc_el = card.select_one("p.ps-desc")
            desc = (
                " ".join(desc_el.get_text(" ", strip=True).split())
                if desc_el
                else ""
            )

            img_el = card.select_one("div.ps-pcard-media img[src]")
            icon = (
                urljoin(URL, img_el["src"].strip())
                if img_el and img_el.get("src")
                else ""
            )

            schedule[day_name].append({
                "start": start_str,
                "end": end_str,
                "category": category,
                "title": title,
                "desc": desc,
                "icon": icon,
            })

    return schedule, channel_logo


def normalize_day_intervals(day_date, programs: list[dict]) -> list[dict]:
    """Convierte HH:MM a datetime en -0600 y resuelve bloques solapados sin dejar duraciones 0."""
    raw_events = []
    day_end_limit = datetime(
        day_date.year, day_date.month, day_date.day, tzinfo=TZ_CR
    ) + timedelta(days=1)

    for p in programs:
        sh, sm = map(int, p["start"].split(":"))
        eh, em = map(int, p["end"].split(":"))

        start_dt = datetime(
            day_date.year, day_date.month, day_date.day, sh, sm, tzinfo=TZ_CR
        )
        if eh == 0 and em == 0:
            end_dt = day_end_limit
        else:
            end_dt = datetime(
                day_date.year, day_date.month, day_date.day, eh, em, tzinfo=TZ_CR
            )
            if end_dt <= start_dt:
                end_dt = min(end_dt + timedelta(days=1), day_end_limit)

        if end_dt <= start_dt:
            continue

        raw_events.append({
            "start": start_dt,
            "end": end_dt,
            "title": p["title"],
            "desc": p["desc"],
            "category": p["category"],
            "icon": p["icon"],
        })

    if not raw_events:
        return []

    boundaries = sorted(
        {ev["start"] for ev in raw_events} | {ev["end"] for ev in raw_events}
    )
    timeline = []
    for i in range(len(boundaries) - 1):
        seg_start = boundaries[i]
        seg_end = boundaries[i + 1]
        active = [
            ev
            for ev in raw_events
            if ev["start"] <= seg_start and ev["end"] >= seg_end
        ]
        if not active:
            continue

        winner = min(active, key=lambda ev: (ev["end"] - ev["start"], ev["start"]))

        if (
            timeline
            and timeline[-1]["end"] == seg_start
            and timeline[-1]["title"] == winner["title"]
            and timeline[-1]["desc"] == winner["desc"]
            and timeline[-1]["category"] == winner["category"]
            and timeline[-1]["icon"] == winner["icon"]
        ):
            timeline[-1]["end"] = seg_end
        else:
            timeline.append({
                "start": seg_start,
                "end": seg_end,
                "title": winner["title"],
                "desc": winner["desc"],
                "category": winner["category"],
                "icon": winner["icon"],
            })

    return timeline


def build_fallback_programs(start_date, days: int = 3, channel_logo: str = CHANNEL_LOGO) -> list[dict]:
    events = []
    for d in range(days):
        curr = start_date + timedelta(days=d)
        for hour in range(0, 24, 2):
            s = datetime(curr.year, curr.month, curr.day, hour, 0, tzinfo=TZ_CR)
            e = s + timedelta(hours=2)
            events.append({
                "start": s,
                "end": e,
                "title": "Programación Regular CTV Limón",
                "desc": "Transmisión continua las 24 horas desde Limón, Costa Rica.",
                "category": "Entretenimiento",
                "icon": channel_logo,
            })
    return events


def xml_has_fresh_programs(path: str, today_cr) -> bool:
    """True si el XML existente tiene al menos un programa vigente desde hoy."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    today_dt = datetime(today_cr.year, today_cr.month, today_cr.day, tzinfo=TZ_CR)
    try:
        root = ET.parse(path).getroot()
        for prog in root.findall("programme"):
            start_raw = prog.attrib.get("start", "").split(" ")[0]
            if len(start_raw) == 14:
                dt_start = datetime.strptime(start_raw, "%Y%m%d%H%M%S").replace(
                    tzinfo=TZ_CR
                )
                if dt_start >= today_dt:
                    return True
    except (ET.ParseError, ValueError):
        return False
    return False


def generate_xmltv(events: list[dict], channel_logo: str = CHANNEL_LOGO) -> str:
    sorted_events = sorted(
        (ev for ev in events if ev["end"] > ev["start"]),
        key=lambda x: x["start"],
    )

    tv = ET.Element("tv", {
        "generator-info-name": "CTVLimon-EPG-Scraper",
        "generator-info-url": URL,
    })

    channel = ET.SubElement(tv, "channel", {"id": CHANNEL_ID})
    disp_name = ET.SubElement(channel, "display-name", {"lang": "es"})
    disp_name.text = CHANNEL_NAME
    if channel_logo:
        ET.SubElement(channel, "icon", {"src": channel_logo})

    for ev in sorted_events:
        prog = ET.SubElement(tv, "programme", {
            "start": ev["start"].strftime("%Y%m%d%H%M%S %z"),
            "stop": ev["end"].strftime("%Y%m%d%H%M%S %z"),
            "channel": CHANNEL_ID,
        })
        title_el = ET.SubElement(prog, "title", {"lang": "es"})
        title_el.text = ev["title"]

        if ev.get("desc"):
            desc_el = ET.SubElement(prog, "desc", {"lang": "es"})
            desc_el.text = ev["desc"]

        if ev.get("category"):
            cat_el = ET.SubElement(prog, "category", {"lang": "es"})
            cat_el.text = ev["category"]

        if ev.get("icon"):
            ET.SubElement(prog, "icon", {"src": ev["icon"]})

    xml_bytes = ET.tostring(tv, encoding="utf-8")
    pretty_xml = minidom.parseString(xml_bytes).toprettyxml(
        indent="  ", encoding="utf-8"
    )
    return pretty_xml.decode("utf-8")


def main():
    now_cr = datetime.now(TZ_CR)
    today_cr = now_cr.date()
    all_events = []
    channel_logo = CHANNEL_LOGO

    try:
        weekly_schedule, channel_logo = fetch_schedule_by_day()
        for offset in range(3):
            target_date = today_cr + timedelta(days=offset)
            day_name = DIAS_MAP[target_date.weekday()]
            day_programs = weekly_schedule.get(day_name, [])
            if day_programs:
                all_events.extend(normalize_day_intervals(target_date, day_programs))
            else:
                print(f"[AVISO] Sin programas para {day_name} ({target_date}).")
    except Exception as e:
        print(f"[ERROR] No se pudo extraer la programación: {e}")

    if all_events:
        covered_dates = {ev["start"].date() for ev in all_events}
        for offset in range(3):
            target_date = today_cr + timedelta(days=offset)
            if target_date not in covered_dates:
                print(f"[INFO] Completando respaldo para {target_date}.")
                all_events.extend(
                    build_fallback_programs(target_date, days=1, channel_logo=channel_logo)
                )
    elif xml_has_fresh_programs(OUTPUT_XML, today_cr):
        print("No se obtuvieron programas nuevos; se conserva el XML vigente.")
        return
    else:
        print("Generando programación genérica de respaldo para 3 días en -0600.")
        all_events = build_fallback_programs(today_cr, days=3, channel_logo=channel_logo)

    xml_content = generate_xmltv(all_events, channel_logo=channel_logo)
    with open(OUTPUT_XML, "w", encoding="utf-8") as f:
        f.write(xml_content)

    print(
        f"EPG generado correctamente: {OUTPUT_XML} ({len(all_events)} bloques para 3 días)."
    )


if __name__ == "__main__":
    main()
