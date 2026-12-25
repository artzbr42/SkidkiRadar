"""Получение данных: Steam, Epic Games Store, GamerPower. Только стандартная библиотека."""
import html
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

STORE = "https://store.steampowered.com"
EPIC_URL = "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
GAMERPOWER_URL = "https://www.gamerpower.com/api/giveaways?platform=pc&type=game"


def fetch_json(url, params=None):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "SkidkiRadar/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8-sig"))


# ---------- Steam ----------
def _find(pattern, text, default=""):
    m = re.search(pattern, text, re.S)
    return html.unescape(m.group(1)).strip() if m else default


def header_image(appid):
    return f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg" if appid else ""


def cover(appid):
    """Точный адрес обложки из Steam, если стандартный не открылся."""
    data = fetch_json(STORE + "/api/appdetails", {"appids": int(appid), "filters": "basic"})
    info = (data.get(str(appid)) or {}).get("data") or {}
    return info.get("header_image", "") if isinstance(info, dict) else ""


def parse_search_html(page):
    items = []
    for row in re.split(r'(?=<a\s[^>]*?href="https://store\.steampowered\.com/(?:app|sub|bundle)/)', page):
        if "search_result_row" not in row:
            continue
        url = _find(r'href="([^"]+)"', row).split("?")[0]
        title = _find(r'<span class="title">(.*?)</span>', row)
        if not title:
            continue
        appid = _find(r'data-ds-appid="(\d+)"', row)
        items.append({
            "key": "steam:" + url, "appid": int(appid) if appid else None, "title": title, "url": url,
            "discount": int(_find(r'data-discount="(\d+)"', row, "0")),
            "price_value": int(_find(r'data-price-final="(\d+)"', row, "0")) / 100,
            "old_price": _find(r'class="discount_original_price">(.*?)<', row),
            "price": _find(r'class="discount_final_price[^"]*">(.*?)<', row),
            "image": header_image(appid), "thumb": _find(r'<img[^>]+src="([^"]+)"', row),
        })
    return items


def _steam_search(cc, pages=1, **extra):
    items, seen = [], set()
    for page in range(pages):
        params = {"query": "", "start": page * 100, "count": 100, "specials": 1,
                  "infinite": 1, "cc": cc, "l": "russian", **extra}
        data = fetch_json(STORE + "/search/results/", params)
        found = parse_search_html(data.get("results_html", ""))
        if page == 0 and not found and data.get("total_count", 0) > 0:
            raise ValueError("Steam изменил разметку страницы, нужен новый разбор")
        for item in found:
            if item["key"] not in seen:
                seen.add(item["key"])
                items.append(item)
        if len(found) < 100:
            break
    return items


SORTS = {"popular": "", "cheap": "Price_ASC", "reviews": "Reviews_DESC"}


def steam_page(cc="kz", start=0, sort="popular", min_discount=0):
    """Одна порция ленты скидок Steam. next = None, когда лента кончилась."""
    params = {"query": "", "start": start, "count": 100, "specials": 1, "infinite": 1, "cc": cc, "l": "russian"}
    if SORTS.get(sort):
        params["sort_by"] = SORTS[sort]
    data = fetch_json(STORE + "/search/results/", params)
    found = parse_search_html(data.get("results_html", ""))
    total = data.get("total_count", 0)
    if not found and start < total:
        raise ValueError("Steam изменил разметку страницы, нужен новый разбор")
    following = start + 100
    return {"items": [i for i in found if i["discount"] >= min_discount],
            "next": following if found and following < total else None}


EPIC_SORTS = {"popular": "DealRating", "cheap": "Price", "discount": "Savings"}


def parse_epic_deals(data):
    result = []
    for d in data:
        appid = d.get("steamAppID")
        appid = int(appid) if appid and str(appid).isdigit() else None
        deal = urllib.parse.quote(urllib.parse.unquote(d.get("dealID", "")), safe="")
        result.append({"key": "epicdeal:" + deal, "title": d.get("title", "?"), "shop": "Epic Games",
                       "url": "https://www.cheapshark.com/redirect?dealID=" + deal,
                       "discount": round(float(d.get("savings") or 0)),
                       "old_price": "$" + d.get("normalPrice", ""), "price": "$" + d.get("salePrice", ""),
                       "cover_id": appid, "thumb": d.get("thumb", "")})
    return result


def is_free_deal(d):
    """Платная игра, которую сейчас отдают со скидкой 100%."""
    return float(d.get("salePrice") or 1) == 0 and float(d.get("normalPrice") or 0) > 0


def epic_deals_free():
    """Скидки 100% в Epic из CheapShark: они тоже считаются раздачей."""
    data = fetch_json("https://www.cheapshark.com/api/1.0/deals",
                      {"storeID": 25, "onSale": 1, "upperPrice": 0, "pageSize": 60})
    return [{"key": i["key"], "title": i["title"], "store": "Epic Games", "url": i["url"], "until": "",
             "worth": i["old_price"], "cover_id": i["cover_id"], "thumb": i["thumb"]}
            for i in parse_epic_deals([d for d in data if is_free_deal(d)])]


def epic_deals(page=0, sort="popular"):
    data = fetch_json("https://www.cheapshark.com/api/1.0/deals",
                      {"storeID": 25, "onSale": 1, "pageSize": 60, "pageNumber": page,
                       "sortBy": EPIC_SORTS.get(sort, "DealRating")})
    return {"items": parse_epic_deals([d for d in data if not is_free_deal(d)]), "next": page + 1 if len(data) == 60 else None}


def steam_deals(cc="kz", min_discount=50, pages=3):
    return [i for i in _steam_search(cc, pages=pages) if i["discount"] >= min_discount]


def steam_free(cc="kz"):
    """Платные игры, которые сейчас отдают со скидкой 100%."""
    return [{"key": i["key"], "title": i["title"], "store": "Steam", "url": i["url"],
             "until": "", "worth": i["old_price"],
             "image": i["image"], "thumb": i["thumb"]}
            for i in _steam_search(cc, maxprice="free") if i["discount"] == 100]


def search_game(term, cc="kz"):
    data = fetch_json(STORE + "/api/storesearch/", {"term": term, "cc": cc, "l": "russian"})
    result = []
    for it in data.get("items", []):
        if it.get("type") != "app":
            continue
        price = it.get("price") or {}
        result.append({"appid": it["id"], "title": it["name"], "thumb": it.get("tiny_image", ""),
                       "price": f'{price["final"] / 100:.0f} {price.get("currency", "")}' if "final" in price else "нет цены"})
    return result


def get_price(appid, cc="kz"):
    data = fetch_json(STORE + "/api/appdetails", {"appids": appid, "cc": cc, "filters": "price_overview"})
    entry = data.get(str(appid)) or {}
    info = entry.get("data")
    p = info.get("price_overview") if isinstance(info, dict) else None
    if not p:
        return {"available": False, "discount": 0, "price": "нет цены", "old_price": ""}
    return {"available": True, "discount": p.get("discount_percent", 0),
            "price": p.get("final_formatted", ""), "old_price": p.get("initial_formatted", "")}


def game_info(appid, cc="kz"):
    data = fetch_json(STORE + "/api/appdetails", {"appids": appid, "cc": cc, "l": "russian"})
    info = (data.get(str(appid)) or {}).get("data") or {}
    reviews = fetch_json(f"{STORE}/appreviews/{int(appid)}",
                         {"json": 1, "language": "all", "purchase_type": "all", "num_per_page": 0}).get("query_summary", {})
    total = reviews.get("total_reviews", 0)
    return {
        "title": info.get("name"), "description": info.get("short_description"),
        "genres": [g.get("description") for g in info.get("genres", [])],
        "features": [c.get("description") for c in info.get("categories", [])],
        "release": (info.get("release_date") or {}).get("date"),
        "metacritic": (info.get("metacritic") or {}).get("score"),
        "reviews_total": total,
        "reviews_positive_percent": round(100 * reviews.get("total_positive", 0) / total) if total else None,
        "price": get_price(appid, cc),
    }


# ---------- Раздачи ----------
def _date(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def parse_epic(data, now=None):
    now = now or datetime.now(timezone.utc)
    result = []
    for el in data["data"]["Catalog"]["searchStore"]["elements"]:
        total = ((el.get("price") or {}).get("totalPrice")) or {}
        for group in ((el.get("promotions") or {}).get("promotionalOffers")) or []:
            active = [o for o in group.get("promotionalOffers", [])
                      if o.get("discountSetting", {}).get("discountPercentage") == 0
                      and _date(o["startDate"]) <= now < _date(o["endDate"])]
            if not active:
                continue
            mappings = (el.get("offerMappings") or []) + ((el.get("catalogNs") or {}).get("mappings") or [])
            slug = next((m.get("pageSlug") for m in mappings if m.get("pageSlug")), None) or el.get("productSlug")
            url = f"https://store.epicgames.com/ru/p/{slug}" if slug else "https://store.epicgames.com/ru/free-games"
            fmt = total.get("fmtPrice", {}).get("originalPrice", "")
            images = {k.get("type"): k.get("url") for k in el.get("keyImages") or []}
            image = images.get("OfferImageWide") or images.get("DieselStoreFrontWide") or ""
            result.append({"key": f'epic:{el.get("id")}:{active[0]["startDate"]}', "title": el.get("title", "?"),
                           "store": "Epic Games", "url": url,
                           "until": _date(active[0]["endDate"]).astimezone().strftime("%d.%m %H:%M"),
                           "worth": "" if fmt in ("", "0") else fmt, "image": image})
            break
    return result


def epic_free(cc="kz"):
    return parse_epic(fetch_json(EPIC_URL, {"locale": "ru", "country": cc.upper(), "allowCountries": cc.upper()}))


def parse_gamerpower(data):
    if not isinstance(data, list):  # когда раздач нет, приходит объект с сообщением
        return []
    result = []
    for g in data:
        platforms = g.get("platforms", "")
        store = next((s for s in ("Steam", "Epic Games", "GOG", "Itch.io", "Ubisoft") if s.lower() in platforms.lower()), "Другое")
        until = g.get("end_date", "")
        worth = g.get("worth", "")
        result.append({"key": f'gp:{g.get("id")}', "title": g.get("title", "?"), "store": store,
                       "url": g.get("open_giveaway_url") or g.get("gamerpower_url", ""),
                       "until": "" if until in ("N/A", None) else until[:16],
                       "worth": "" if worth == "N/A" else worth,
                       "image": g.get("image") or g.get("thumbnail", "")})
    return result


def gamerpower_free():
    return parse_gamerpower(fetch_json(GAMERPOWER_URL))


def all_giveaways(cc="kz"):
    """Возвращает (список, ошибки). Сбой одного источника не ломает остальные."""
    items, errors = [], []
    for name, func in (("Steam", lambda: steam_free(cc)), ("Epic", lambda: epic_free(cc)), ("Epic (скидки 100%)", epic_deals_free), ("GamerPower", gamerpower_free)):
        try:
            items += func()
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    # GamerPower дублирует официальные раздачи Steam/Epic — оставляем официальные
    def norm(t):
        t = re.sub(r"\(.*?\)|giveaway", "", t.lower())
        return re.sub(r"\W+", "", t)
    seen, unique = set(), []
    for item in items:
        k = (norm(item["title"]), item["store"])
        if k not in seen:
            seen.add(k)
            unique.append(item)
    return unique, errors
