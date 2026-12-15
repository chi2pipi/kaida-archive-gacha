#!/usr/bin/env python3
"""
유튜브 채널의 /streams 탭에서 방송 아카이브 목록을 수집해
index.html의 ARCHIVES 데이터를 교체해 주는 스크립트 (표준 라이브러리만 사용).

사용법:
  python3 fetch_streams.py @채널핸들
  예) python3 fetch_streams.py @KaidaHaru
"""

import json
import re
import sys
import urllib.request
from pathlib import Path

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,ko;q=0.9,en;q=0.8",
    "Accept-Encoding": "identity",
}


def post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={**HEADERS, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def parse_lockup(lm: dict) -> dict | None:
    vid = lm.get("contentId")
    if not vid:
        return None
    meta = lm.get("metadata", {}).get("lockupMetadataViewModel", {})
    title = meta.get("title", {}).get("content", "")
    if not title:
        return None
    rows = meta.get("metadata", {}).get("contentMetadataViewModel", {}).get("metadataRows", [])
    pub = ""
    for r in rows:
        for p in r.get("metadataParts", []):
            txt = p.get("text", {}).get("content", "")
            if any(k in txt for k in ("前", "配信", "予定", "ago", "Scheduled", "視聴中", "전", "예정")):
                pub = txt
    length = ""
    is_upcoming = False
    for ov in lm.get("contentImage", {}).get("thumbnailViewModel", {}).get("overlays", []):
        for b in ov.get("thumbnailBottomOverlayViewModel", {}).get("badges", []):
            t = b.get("thumbnailBadgeViewModel", {}).get("text", "")
            st = b.get("thumbnailBadgeViewModel", {}).get("badgeStyle", "")
            if ":" in t:
                length = t
            if "UPCOMING" in st or "予定" in t or "예정" in t or t in ("ライブ", "LIVE"):
                is_upcoming = True
    if is_upcoming and not length:
        length = "LIVE 예정"
    if is_upcoming and not pub:
        pub = "방송 대기소"
    raw_str = json.dumps(lm, ensure_ascii=False)
    is_member = ("メンバー限定" in raw_str) or ("Members only" in raw_str) or ("회원 전용" in raw_str)
    return {"id": vid, "t": title, "p": pub, "l": length, "m": is_member}


def extract_items_and_token(contents: list) -> tuple[list[dict], str | None]:
    found = []
    token = None
    for x in contents:
        if "richItemRenderer" in x:
            lm = x["richItemRenderer"]["content"].get("lockupViewModel")
            if lm:
                parsed = parse_lockup(lm)
                if parsed:
                    found.append(parsed)
        elif "continuationItemRenderer" in x:
            ep = x["continuationItemRenderer"].get("continuationEndpoint", {})
            token = ep.get("continuationCommand", {}).get("token")
    return found, token


def fetch_channel_streams(handle: str, max_pages: int = 30) -> list[dict]:
    handle = handle.strip()
    if not handle.startswith("@"):
        handle = "@" + handle
    url = f"https://www.youtube.com/{handle}/streams"

    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        html = resp.read(5_000_000).decode("utf-8", errors="ignore")

    m_data = re.search(r"var ytInitialData = (\{.*?\});</script>", html)
    if not m_data:
        raise RuntimeError("유튜브 페이지에서 ytInitialData를 찾지 못했습니다.")
    initial_data = json.loads(m_data.group(1))

    m_key = re.search(r'"INNERTUBE_API_KEY":"([^"]+)"', html)
    m_ver = re.search(r'"INNERTUBE_CONTEXT_CLIENT_VERSION":"([^"]+)"', html)
    api_key = m_key.group(1) if m_key else None
    client_ver = m_ver.group(1) if m_ver else "2.20241201.00.00"

    tabs = initial_data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"]
    selected = next((t for t in tabs if t.get("tabRenderer", {}).get("selected")), None)
    if not selected:
        raise RuntimeError("라이브(streams) 탭을 찾지 못했습니다.")

    contents = selected["tabRenderer"]["content"]["richGridRenderer"]["contents"]
    all_items: list[dict] = []
    seen: set[str] = set()

    items, token = extract_items_and_token(contents)
    for it in items:
        if it["id"] not in seen:
            seen.add(it["id"])
            all_items.append(it)

    page = 1
    while token and api_key and page < max_pages:
        page += 1
        payload = {
            "context": {
                "client": {
                    "clientName": "WEB",
                    "clientVersion": client_ver,
                    "hl": "ja",
                }
            },
            "continuation": token,
        }
        res = post_json(
            f"https://www.youtube.com/youtubei/v1/browse?key={api_key}",
            payload,
        )
        token = None
        for act in res.get("onResponseReceivedActions", []):
            cont_items = act.get("appendContinuationItemsAction", {}).get("continuationItems", [])
            items, next_token = extract_items_and_token(cont_items)
            for it in items:
                if it["id"] not in seen:
                    seen.add(it["id"])
                    all_items.append(it)
            if next_token:
                token = next_token

    return all_items


def update_index_html(items: list[dict], index_path: Path) -> None:
    text = index_path.read_text(encoding="utf-8")
    new_json = json.dumps(items, ensure_ascii=False)
    pattern = re.compile(r"(const ARCHIVES = )\[.*?\](;)", re.DOTALL)
    if not pattern.search(text):
        raise RuntimeError("index.html에서 `const ARCHIVES = [...]` 부분을 찾지 못했습니다.")
    updated = pattern.sub(rf"\g<1>{new_json}\g<2>", text, count=1)
    index_path.write_text(updated, encoding="utf-8")


def main() -> None:
    if len(sys.argv) < 2:
        print("사용법: python3 fetch_streams.py @유튜브핸들")
        sys.exit(1)

    handle = sys.argv[1]
    print(f"{handle} 채널에서 라이브 아카이브를 불러오는 중...")
    items = fetch_channel_streams(handle)
    print(f"총 {len(items)}개의 아카이브를 찾았습니다!")

    index_path = Path(__file__).parent / "index.html"
    if index_path.exists():
        update_index_html(items, index_path)
        print("index.html의 아카이브 데이터를 최신 목록으로 바꿨습니다!")
    else:
        out_path = Path(__file__).parent / "archives.json"
        out_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{out_path}에 저장했습니다.")


if __name__ == "__main__":
    main()
