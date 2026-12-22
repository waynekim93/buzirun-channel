"""무료 스톡 영상 검색/다운로드 (Pixabay / Pexels, 로컬 캐시).

.env에 PIXABAY_API_KEY 또는 PEXELS_API_KEY 중 있는 것을 사용 (둘 다 있으면 Pexels 먼저).
- 최근 영상들에 쓴 클립은 다시 안 씀 (history.json의 clips)
- 문장(context)을 주면 Gemini가 후보 미리보기 사진을 보고 내용에 맞는 영상을 고름
"""
import json
import os
import random
import time
import re
from pathlib import Path

import requests

from settings import BASE, load_env

CACHE = BASE / "cache"
HISTORY = BASE / "history.json"
RECENT_VIDEOS = 180  # 최근 이만큼의 영상(하루 3편 기준 약 두 달)에 쓴 클립은 제외 (12/22: 90→180, 재사용 클립 많은 영상이 조회수 낮음)
PICKED: list[str] = []  # 이번 영상에서 고른 클립 → autopilot이 history에 기록 (take_picked)


def take_picked() -> list[str]:
    """이번 영상에 쓴 클립 id 목록을 꺼내고 비움."""
    out = list(dict.fromkeys(PICKED))
    PICKED.clear()
    return out


def _recent_ids() -> set[str]:
    try:
        history = json.loads(HISTORY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        history = []
    return {c for h in history[-RECENT_VIDEOS:] for c in h.get("clips", [])} | set(PICKED)


def _download(url: str, path, tries: int = 5) -> str:
    """받기. Pixabay CDN이 429(요청 과다)를 주면 기다렸다가 다시 (11/22 투게독 닥스훈트 영상이 이것 때문에 빈 화면이 됨)."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        for n in range(tries):
            try:
                with requests.get(url, stream=True, timeout=90, headers={"User-Agent": "Mozilla/5.0"}) as d:
                    if d.status_code in (429, 500, 502, 503) and n < tries - 1:
                        wait = min(int(d.headers.get("Retry-After", 0) or 0), 60) or 8 * (2 ** n)
                        print(f"    (받기 {d.status_code} → {wait}초 뒤 다시)")
                        time.sleep(wait)
                        continue
                    d.raise_for_status()
                    tmp = path.with_suffix(".part")
                    with open(tmp, "wb") as out:
                        for chunk in d.iter_content(1 << 20):
                            out.write(chunk)
                    tmp.replace(path)
                    break
            except (requests.ConnectionError, requests.Timeout):
                if n == tries - 1:
                    raise
                time.sleep(5)
    return str(path)


# ---------- Pexels ----------
def _pexels(query, used, min_sec, key):
    r = requests.get("https://api.pexels.com/videos/search", headers={"Authorization": key}, timeout=20,
                     params={"query": query, "orientation": "portrait", "per_page": 15})
    r.raise_for_status()
    recent = _recent_ids()
    videos = [v for v in r.json().get("videos", [])
              if ("pexels", v["id"]) not in used and f"pexels:{v['id']}" not in recent]
    candidates = ([v for v in videos if v.get("duration", 0) >= min_sec] or videos)[:6]
    random.shuffle(candidates)
    for v in candidates:
        files = [f for f in v.get("video_files", []) if f.get("height") and f.get("width")
                 and f["height"] > f["width"] and f.get("file_type") == "video/mp4"]
        if not files:
            continue
        good = [f for f in files if f["height"] >= 1920]
        f = min(good, key=lambda x: x["height"]) if good else max(files, key=lambda x: x["height"])
        used.add(("pexels", v["id"]))
        PICKED.append(f"pexels:{v['id']}")
        return _download(f["link"], CACHE / "pexels" / f"{v['id']}_{f['height']}.mp4")
    return None


# ---------- Pixabay ----------
# 검색어 첫 단어 = 장면의 주인공. 태그에 이게 없으면 버림 (예: "cute puppy tilting head" → 다람쥐 'cute, head' 배제)
SYNONYMS = {"puppy": "dog", "puppies": "dog", "doggy": "dog", "kitten": "cat", "kitty": "cat", "kittens": "cat"}
SKIP_TAGS = {"cartoon", "animation", "illustration", "render", "3d"}
ADJECTIVES = {"cute", "happy", "little", "small", "big", "beautiful", "young", "old", "calm", "cozy", "bright", "golden"}
JUDGE_MAX = 10  # Gemini에게 한 번에 보여 줄 후보 수
JUDGE_ROUNDS = 4  # 장면 하나에 판단 최대 횟수 (시간·무료 한도 보호)
JUDGE_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash"]


def _norm(w: str) -> str:
    w = w.lower().strip()
    w = SYNONYMS.get(w, w)
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w


def _tag_words(tags: str) -> set[str]:
    return {_norm(w) for t in tags.split(",") for w in t.split()}


def _best_file(h):
    """세로 영상 우선, 그다음 해상도 높은 것 (가로 영상은 가운데를 세로로 잘라 씀)."""
    vids = [v for v in h["videos"].values() if v.get("url")]
    if not vids:
        return None
    portrait = [v for v in vids if v["height"] > v["width"]]
    pool = portrait or vids
    # 1080p 이상 중 가장 작은 것 (4K는 다운로드가 커서 1080p 우선)
    ok = [v for v in pool if min(v["width"], v["height"]) >= 1080]
    return min(ok, key=lambda v: v["width"]) if ok else max(pool, key=lambda v: v["width"])


def _pixabay_cands(query, used, min_sec, key, strict=True, lang="en") -> list[tuple]:
    """관련도 순으로 정렬한 후보 [(점수, 세로?, 충분히 김?, hit, 파일)]. 최근 영상에 쓴 클립은 제외.
    lang: 검색어 언어 (Pixabay 는 ko 등 여러 언어 검색 지원)."""
    r = requests.get("https://pixabay.com/api/videos/", timeout=20,
                     params={"key": key, "q": query[:100], "lang": lang, "per_page": 100, "safesearch": "true",
                             "order": "popular",
                             "video_type": "film"})  # 실사만 (일러스트/애니메이션 제외)
    r.raise_for_status()
    recent = _recent_ids()
    hits = [h for h in r.json().get("hits", [])
            if ("pixabay", h["id"]) not in used and f"pixabay:{h['id']}" not in recent]

    qwords = [_norm(w) for w in query.split() if len(w) > 2]
    subject = next((w for w in qwords if w not in ADJECTIVES), "")
    scored = []
    for h in hits:
        v = _best_file(h)
        tags = _tag_words(h.get("tags", ""))
        if not v or tags & SKIP_TAGS or (strict and subject and subject not in tags):
            continue
        # 태그가 검색어와 많이 겹칠수록 관련도 높음 (주인공 단어는 2점)
        match = sum(w in tags for w in qwords) + (subject in tags)
        scored.append((match, v["height"] > v["width"], h.get("duration", 0) >= min_sec, h, v))
    # 관련도 → 세로 → 충분히 긴 것 순
    scored.sort(key=lambda x: x[:3], reverse=True)
    return scored


def _thumb(h) -> bytes | None:
    urls = ([h["videos"].get(size, {}).get("thumbnail") for size in ("small", "medium", "tiny", "large")]
            if "videos" in h else [h.get("webformatURL"), h.get("previewURL")])
    for url in urls:
        if not url:
            continue
        try:
            r = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            continue
    return None


JUDGE_PROMPT = """유튜브 쇼츠 배경 영상을 고르는 중이야.
{context}
검색어: {query}

아래 사진 {n}장은 후보 영상의 한 장면이야 (순서대로 1번~{n}번).
이 문장이 나오는 동안 뒤에 깔렸을 때 가장 잘 어울리는 영상 번호를 골라.
- 문장이 말하는 대상(음식·동물·물건·장소·행동)이 실제로 화면에 보여야 함. 예: 돈가스 이야기인데 꽃이나 깃발이면 탈락
- 강아지·고양이 이야기면 그 동물이 화면에 크게 잘 보여야 함 (멀리 작게 보이면 감점), 품종이 나오면 그 품종에 가까울수록 좋음
- 큰 글자·로고·워터마크가 있거나, 너무 어둡거나, 흐릿하면 감점
- 문장의 핵심 대상 하나만 분명히 보이면 충분함 (문장 내용을 전부 담을 필요는 없음)
- 어울리는 게 하나도 없으면 0
JSON으로만 답해: {{"pick": 번호, "alt": "0일 때 다시 찾아볼 영어 검색어 2~3단어 — 지금 검색어보다 더 넓고 흔한 장면 (예: 돈가스→fried food plate, 양배추 보관→vegetables kitchen counter), 주인공 명사로 시작"}}"""


def _judge(pool: list, query: str, context: str) -> tuple[int | None, str]:
    """Gemini가 미리보기 사진으로 고르기 → (pool 인덱스 / -1 = 다 안 맞음 / None = 판단 실패, 대체 검색어)."""
    try:
        from google import genai
        from google.genai import types

        from script_writer import HTTP, _generate

        shown, parts = [], []
        for i, c in enumerate(pool):
            img = _thumb(c[3])
            if img:
                shown.append(i)
                parts.append(types.Part.from_bytes(data=img, mime_type="image/jpeg"))
        if not shown:
            return None, ""
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=HTTP)
        resp = _generate(client, JUDGE_MODELS, [JUDGE_PROMPT.format(context=context, query=query, n=len(shown)), *parts],
                         types.GenerateContentConfig(response_mime_type="application/json", temperature=0.2))
        data = json.loads(resp.text)
        pick, alt = int(data.get("pick") or 0), str(data.get("alt") or "").strip()
        return (shown[pick - 1] if 1 <= pick <= len(shown) else -1), alt
    except (Exception, SystemExit) as e:  # 판단이 실패해도 영상 제작은 계속 (예전 방식으로)
        print(f"    (배경 판단 건너뜀: {str(e)[:100]})")
        return None, ""


def _take(cand, used) -> str:
    *_, h, v = cand
    used.add(("pixabay", h["id"]))
    PICKED.append(f"pixabay:{h['id']}")
    others = sorted((x for x in h["videos"].values() if x.get("url") and x["url"] != v["url"]),
                    key=lambda x: x["width"], reverse=True)
    for f in [v, *others]:  # 큰 화질이 계속 막히면 작은 화질로라도
        try:
            return _download(f["url"], CACHE / "pixabay" / f"{h['id']}_{f['width']}x{f['height']}.mp4")
        except requests.RequestException as e:
            print(f"    (영상 {h['id']} {f['width']}px 받기 실패: {str(e)[:80]})")
    raise requests.RequestException(f"영상 {h['id']} 받기 실패")


PIXABAY_LANGS = {"en", "ko", "ja", "zh", "es", "de", "fr", "pt", "it", "ru", "th", "vi", "id", "tr", "nl", "pl", "sv"}


def _lang(q: str) -> str:
    """검색어 언어: 'es:검색어' 처럼 앞에 코드를 붙였으면 그 언어, 아니면 글자로 판단 (한글 · 가나 · 한자 · 그 외 영어)."""
    m = re.match(r"([a-z]{2}):", q)
    if m and m.group(1) in PIXABAY_LANGS:
        return m.group(1)
    if re.search("[가-힣]", q):
        return "ko"
    if re.search("[぀-ヿ]", q):
        return "ja"
    if re.search("[一-鿿]", q):
        return "zh"
    return "en"


def _bare(q: str) -> str:
    return re.sub(r"^[a-z]{2}:", "", q) if _lang(q) != "en" or re.match(r"en:", q) else q


def _mixed_pool(queries: list[str], used, min_sec, key) -> list:
    """여러 검색어(영어 · 다른 영어 표현 · 한국어)의 상위 후보를 번갈아 섞어 한 묶음으로 — 더 다양한 영상 중에서 고르게."""
    lists = []
    for q in queries:
        try:
            sc = _pixabay_cands(_bare(q), used, min_sec, key, strict=_lang(q) == "en", lang=_lang(q))
        except requests.RequestException as e:
            print(f"    pixabay 검색 실패({q}): {e}")
            continue
        if sc:
            sc = [x for x in sc if x[0] >= sc[0][0] - 1][:JUDGE_MAX * 2]
            random.shuffle(sc)
            lists.append(sc)
    pool, seen = [], set()
    while len(pool) < JUDGE_MAX and any(lists):
        for lst in lists:
            while lst:
                c = lst.pop(0)
                if c[3]["id"] not in seen:
                    seen.add(c[3]["id"])
                    pool.append(c)
                    break
            if len(pool) >= JUDGE_MAX:
                break
    return pool


def _pixabay_pick(tries: list[tuple[str, bool]], used, min_sec, key, context: str, extras=()) -> str | None:
    """검색어를 차례로 넓혀 가며 후보를 모으고, 문장에 맞는 영상을 골라 다운로드.
    extras(다른 영어 표현 · 한국어 검색어)가 있으면 첫 판단은 모든 검색어 후보를 섞은 묶음으로."""
    judging = bool(context and os.environ.get("GEMINI_API_KEY"))
    queue, tried, first, alts, judged = list(tries), set(), None, 0, 0
    if extras and judging:
        queries = list(dict.fromkeys([tries[0][0], *extras]))
        pool = _mixed_pool(queries, used, min_sec, key)
        tried.add(tries[0])
        if pool:
            idx, alt = _judge(pool, " / ".join(queries), context)
            judged += 1
            if idx is None:
                return _take(pool[0], used)
            if idx >= 0:
                print(f"    ✔ 검색어 {len(queries)}개({' / '.join(queries)}) 후보 {len(pool)}개 중 선택")
                return _take(pool[idx], used)
            print(f"    ✘ 섞은 후보 {len(pool)}개 모두 내용과 안 맞음" + (f" → '{alt}' 로 다시" if alt else ""))
            first = pool[0]
            if alt:
                queue.insert(0, (alt, True))
                alts += 1
    while queue and judged < JUDGE_ROUNDS:
        q, strict = queue.pop(0)
        if (q, strict) in tried:
            continue
        tried.add((q, strict))
        scored = _pixabay_cands(q, used, min_sec, key, strict)
        if not scored:
            continue
        if not judging:
            # 판단 없이: 관련도 최고점 후보 몇 개 중 랜덤 (매번 같은 영상 안 나오게)
            return _take(random.choice([x for x in scored if x[0] == scored[0][0]][:6]), used)
        # 관련도 최고점 -1 까지 넓게 모아 섞은 뒤 Gemini가 고름
        pool = [x for x in scored if x[0] >= scored[0][0] - 1][:JUDGE_MAX * 3]
        random.shuffle(pool)
        pool = pool[:JUDGE_MAX]
        idx, alt = _judge(pool, q, context)
        judged += 1
        if idx is None:
            return _take(pool[0], used)
        if idx >= 0:
            print(f"    ✔ '{q}' 후보 {len(pool)}개 중 내용에 맞는 영상 선택")
            return _take(pool[idx], used)
        print(f"    ✘ '{q}' 후보 {len(pool)}개 모두 내용과 안 맞음" + (f" → '{alt}' 로 다시" if alt and alts < 2 else ""))
        first = first or pool[0]
        if alt and alts < 2:  # Gemini가 제안한 더 넓은 검색어를 바로 다음에 (최대 2번)
            queue.insert(0, (alt, True))
            alts += 1
    # 끝까지 맞는 게 없으면 처음 후보 (그라데이션 배경보다는 나음)
    return _take(first, used) if first else None


# ---------- 견종 ----------
# 견종 이야기 장면엔 반드시 그 견종이 나와야 함. Pixabay엔 인기 소형견 영상이 거의 없어서(비숑·시츄 0개)
# 영상이 없으면 그 견종 사진(수십~수백 장)에 천천히 확대되는 움직임을 줘서 씀.
# 한국어 이름 → (Pixabay 검색어, 태그에 있어야 할 단어 묶음 — 묶음 하나의 단어가 다 있으면 그 견종)
BREEDS = {
    "골든리트리버": ("golden retriever", [{"golden", "retriever"}]),
    "래브라도리트리버": ("labrador retriever", [{"labrador"}]), "래브라도": ("labrador retriever", [{"labrador"}]),
    "리트리버": ("retriever dog", [{"retriever"}]),
    "토이푸들": ("poodle", [{"poodle"}]), "푸들": ("poodle", [{"poodle"}]),
    "말티즈": ("maltese dog", [{"maltese"}]), "말티푸": ("maltipoo", [{"maltipoo"}]),
    "비숑프리제": ("bichon frise", [{"bichon"}]), "비숑": ("bichon frise", [{"bichon"}]),
    "포메라니안": ("pomeranian", [{"pomeranian"}]), "포메": ("pomeranian", [{"pomeranian"}]),
    "시츄": ("shih tzu", [{"shih", "tzu"}, {"shihtzu"}, {"shih-tzu"}]),
    "치와와": ("chihuahua", [{"chihuahua"}]),
    "웰시코기": ("welsh corgi", [{"corgi"}]), "코기": ("welsh corgi", [{"corgi"}]),
    "시바이누": ("shiba inu", [{"shiba"}]), "시바견": ("shiba inu", [{"shiba"}]), "시바": ("shiba inu", [{"shiba"}]),
    "진돗개": ("jindo dog", [{"jindo"}]),
    "프렌치불독": ("french bulldog", [{"french", "bulldog"}]), "불독": ("bulldog", [{"bulldog"}]),
    "비글": ("beagle", [{"beagle"}]), "닥스훈트": ("dachshund", [{"dachshund"}]),
    "요크셔테리어": ("yorkshire terrier", [{"yorkshire"}, {"yorkie"}]),
    "요크셔": ("yorkshire terrier", [{"yorkshire"}, {"yorkie"}]),
    "시베리안허스키": ("husky dog", [{"husky"}]), "허스키": ("husky dog", [{"husky"}]),
    "보더콜리": ("border collie", [{"border", "collie"}]), "사모예드": ("samoyed", [{"samoyed"}]),
    "슈나우저": ("schnauzer", [{"schnauzer"}]), "퍼그": ("pug dog", [{"pug"}]),
    "저먼셰퍼드": ("german shepherd", [{"shepherd"}]), "셰퍼드": ("german shepherd", [{"shepherd"}]),
    "도베르만": ("doberman", [{"doberman"}]), "코카스파니엘": ("cocker spaniel", [{"cocker"}]),
    "잭러셀테리어": ("jack russell terrier", [{"jack", "russell"}, {"russell"}]),
    "잭러셀": ("jack russell terrier", [{"russell"}]),
    "달마시안": ("dalmatian", [{"dalmatian"}]), "보스턴테리어": ("boston terrier", [{"boston"}]),
    "스피츠": ("spitz dog", [{"spitz"}]), "파피용": ("papillon dog", [{"papillon"}]),
    "베들링턴테리어": ("bedlington terrier", [{"bedlington"}]), "베들링턴": ("bedlington terrier", [{"bedlington"}]),
    "그레이하운드": ("greyhound", [{"greyhound"}]), "말라뮤트": ("alaskan malamute", [{"malamute"}]),
}


def detect_breed(text: str) -> str:
    """글에 나온 견종(한국어 이름) — 긴 이름부터 찾음 ('토이푸들'이 '푸들'보다 먼저). 없으면 ''."""
    flat = (text or "").replace(" ", "")
    return next((k for k in sorted(BREEDS, key=len, reverse=True) if k in flat), "")


def _breed_hits(kind: str, breed: str, used, key, allow_recent: bool) -> list[dict]:
    q, groups = BREEDS[breed]
    url = "https://pixabay.com/api/videos/" if kind == "video" else "https://pixabay.com/api/"
    params = {"key": key, "q": q, "per_page": 100, "safesearch": "true", "order": "popular"}
    params.update({"video_type": "film"} if kind == "video" else {"image_type": "photo"})
    r = requests.get(url, params=params, timeout=20)
    r.raise_for_status()
    tag = "pixabay" if kind == "video" else "pixabay-img"
    recent = set() if allow_recent else _recent_ids()
    out = []
    for h in r.json().get("hits", []):
        tags = _tag_words(h.get("tags", ""))
        if (tag, h["id"]) in used or f"{tag}:{h['id']}" in recent or tags & SKIP_TAGS:
            continue
        if any(g <= tags for g in groups):
            out.append(h)
    return out


def _photo_clip(img: Path, sec: float) -> str:
    """사진 → 1080x1920 영상 (흐린 배경 위에 사진 전체, 천천히 확대)."""
    import subprocess

    from shorts_maker import FFMPEG
    n = max(int((sec + 1) * 30), 60)
    out = img.with_name(f"{img.stem}_{n}.mp4")
    if not out.exists():
        vf = ("split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
              "boxblur=24:2,eq=brightness=-0.08[bg];[b]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
              "[bg][fg]overlay=(W-w)/2:(H-h)/2,scale=2160:3840,"
              f"zoompan=z='1+0.08*on/{n}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s=1080x1920:fps=30,"
              "format=yuv420p")
        subprocess.run([FFMPEG, "-y", "-loop", "1", "-framerate", "30", "-i", str(img), "-frames:v", str(n),
                        "-vf", vf, "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(out)],
                       check=True, capture_output=True)
    return str(out)


def _breed_clip(breed: str, used, min_sec, key, context: str) -> str | None:
    """그 견종 영상 → 없으면 그 견종 사진. 최근 영상에 쓴 것밖에 없으면 다시 씀 (다른 견종보다는 나음)."""
    q = BREEDS[breed][0]
    ctx = f"{context}\n⚠️ 이 장면엔 반드시 {breed}({q})가 보여야 함. 다른 견종이면 0."
    judging = bool(context and os.environ.get("GEMINI_API_KEY"))
    rejected = set()  # 이미 안 맞는다고 본 후보는 다시 판단 안 함
    for kind in ("video", "photo"):
        for allow_recent in (False, True):
            hits = [h for h in _breed_hits(kind, breed, used, key, allow_recent) if (kind, h["id"]) not in rejected]
            if kind == "video":
                hits = [h for h in hits if _best_file(h)]
            if not hits:
                continue
            random.shuffle(hits)
            pool = [(0, 0, 0, h, _best_file(h) if kind == "video" else None) for h in hits[:JUDGE_MAX]]
            idx, _ = _judge(pool, q, ctx) if judging else (None, "")
            if idx == -1:
                rejected.update((kind, c[3]["id"]) for c in pool)
                print(f"    ✘ {breed} {'영상' if kind == 'video' else '사진'} {len(pool)}개 모두 장면과 안 맞음")
                continue
            pick = pool[idx if idx is not None else 0]
            if kind == "video":
                try:
                    path = _take(pick, used)
                except requests.RequestException:  # 받기가 계속 막히면 사진 등 다른 후보로
                    print(f"    ✘ {breed} 영상 받기 실패 → 다른 영상·사진으로")
                    rejected.add((kind, pick[3]["id"]))
                    continue
                print(f"    🐶 {breed} 영상 사용")
                return path
            h = pick[3]
            used.add(("pixabay-img", h["id"]))
            PICKED.append(f"pixabay-img:{h['id']}")
            img = Path(_download(h.get("largeImageURL") or h["webformatURL"], CACHE / "pixabay_img" / f"{h['id']}.jpg"))
            print(f"    🐶 {breed} 영상이 없어 {breed} 사진으로")
            return _photo_clip(img, min_sec)
    return None


def _any_fallback_clip(used, min_sec, key) -> str | None:
    """마지막 안전망 — 장면에 맞는 영상이 하나도 없거나 받기가 계속 막혀도 빈 화면(그라데이션) 대신
    부동산·건물 관련 아무 영상 · 사진(일러스트 포함)을 씀. 판단 없이, 최근에 쓴 것도 허용."""
    want = {'apartment', 'apartments', 'house', 'houses', 'building', 'buildings', 'city', 'architecture', 'home', 'homes', 'skyscraper', 'residential', 'estate', 'interior', 'property', 'urban', 'skyline'}
    ok = lambda h: (not want or _tag_words(h.get("tags", "").lower()) & want)  # noqa: E731
    for q in ['apartment building', 'house exterior', 'city skyline', 'modern interior']:
        for vtype in ("film", "all"):
            r = requests.get("https://pixabay.com/api/videos/", timeout=20,
                             params={"key": key, "q": q, "per_page": 100, "safesearch": "true",
                                     "order": "popular", "video_type": vtype})
            r.raise_for_status()
            hits = [h for h in r.json().get("hits", [])
                    if ("pixabay", h["id"]) not in used and _best_file(h) and ok(h)]
            hits.sort(key=lambda h: h.get("duration", 0) >= min_sec, reverse=True)
            top = hits[:15]
            random.shuffle(top)
            for h in top[:4]:
                try:
                    path = _take((0, 0, 0, h, _best_file(h)), used)
                except requests.RequestException:
                    continue
                print(f"    🎞 맞는 영상이 없어 일반 부동산·건물 영상으로 ({q})")
                return path
    for q in ['apartment building', 'house', 'city']:
        r = requests.get("https://pixabay.com/api/", timeout=20,
                         params={"key": key, "q": q, "per_page": 100, "safesearch": "true",
                                 "order": "popular", "image_type": "all", "orientation": "vertical"})
        r.raise_for_status()
        hits = [h for h in r.json().get("hits", []) if ("pixabay-img", h["id"]) not in used and ok(h)]
        if hits:
            h = random.choice(hits[:20])
            used.add(("pixabay-img", h["id"]))
            img = Path(_download(h.get("largeImageURL") or h["webformatURL"], CACHE / "pixabay_img" / f"{h['id']}.jpg"))
            print(f"    🎞 맞는 영상이 없어 일반 부동산·건물 사진·일러스트로 ({q})")
            return _photo_clip(img, min_sec)
    return None


def _fetch_clip_main(query: str, used: set, min_sec: float = 0, context: str = "", breed: str = "") -> str | None:
    """검색어에 맞는 영상 1개를 받아 로컬 경로 반환 (없으면 None → 그라데이션 배경).
    context = 영상 제목 + 이 장면의 문장 — 있으면 Gemini가 내용에 맞는 영상을 고름.
    breed = 이 장면의 견종(한국어, detect_breed) — 있으면 그 견종 영상·사진만.
    query 를 '|' 로 이어 주면 (예: "apartment complex aerial | residential towers drone | 아파트 단지")
    첫 번째가 기본 검색어, 나머지는 다른 표현 · 한국어 검색어로 후보를 더 모음."""
    load_env()
    query, *extras = [q.strip() for q in query.split("|") if q.strip()] or [query]
    if breed in BREEDS and os.environ.get("PIXABAY_API_KEY"):
        try:
            path = _breed_clip(breed, used, min_sec, os.environ["PIXABAY_API_KEY"], context)
            if path:
                return path
        except Exception as e:  # 견종 찾기가 실패해도 영상 제작은 계속 (일반 검색으로)
            print(f"    ({breed} 찾기 실패, 일반 검색으로: {str(e)[:100]})")
    words = query.split()
    # 주인공 단어가 태그에 있는 영상만 → 검색어 줄여서(주인공+1단어, 주인공만) → 그래도 없으면 제한 없이
    words = [w for w in words if w.lower() not in ADJECTIVES] or words
    tries = [(q, True) for q in dict.fromkeys([query, " ".join(words[:2]), " ".join(words[:1])])] + [(query, False)]
    if os.environ.get("PEXELS_API_KEY"):
        for q, _ in tries[:-1]:
            try:
                path = _pexels(q, used, min_sec, os.environ["PEXELS_API_KEY"])
            except requests.RequestException as e:
                print(f"    pexels 검색 실패({q}): {e}")
                break
            if path:
                return path
    if os.environ.get("PIXABAY_API_KEY"):
        try:
            return _pixabay_pick(tries, used, min_sec, os.environ["PIXABAY_API_KEY"], context, extras)
        except requests.RequestException as e:
            print(f"    pixabay 검색 실패({query}): {e}")
    return None


def fetch_clip(query: str, used: set, min_sec: float = 0, context: str = "", breed: str = "") -> str | None:
    """장면에 맞는 영상 → 없으면 일반 부동산·건물 영상 · 사진 (빈 화면은 마지막 수단)."""
    try:
        path = _fetch_clip_main(query, used, min_sec, context, breed)
    except requests.RequestException as e:  # 받기 실패가 새어 나와도 안전망으로
        print(f"    (영상 찾기·받기 실패: {str(e)[:100]})")
        path = None
    if path:
        return path
    load_env()
    key = os.environ.get("PIXABAY_API_KEY")
    if key:
        try:
            return _any_fallback_clip(used, min_sec, key)
        except Exception as e:
            print(f"    (일반 부동산·건물 찾기 실패: {str(e)[:100]})")
    return None
