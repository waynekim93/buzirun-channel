"""인스타 릴스 발행: R2 대기열(buzirun/*.json) 중 발행 시각이 된 것을 Instagram API 로 올린다.
YouTube 코드와 별개. 환경변수: IG_USER_ID · IG_ACCESS_TOKEN (+ R2_*, DISCORD_BOT_TOKEN)

  python reels_publish.py          # 시각이 된 것 발행
  python reels_publish.py --dry    # 무엇을 올릴지만 출력 (Instagram 호출 없음)
"""
import argparse
import json
import os
import time
from datetime import datetime, timedelta, timezone

import requests

import alert

# PowerShell 로 등록한 비밀값 앞에 붙는 보이지 않는 글자(BOM) · 공백 제거
for _k in list(os.environ):
    if _k.startswith(("R2_", "IG_")):
        os.environ[_k] = os.environ[_k].replace("﻿", "").strip()
import reels_r2

KST = timezone(timedelta(hours=9))
API = "https://graph.facebook.com/v23.0"
EARLY = timedelta(minutes=3)   # 정각보다 이만큼 일찍 와도 발행
BF_MAX = -1     # 지난 영상(backfill_) 이번 실행에서 올릴 최대 편수 (-1 = 제한 없음, 0 = 안 올림)
BF_POSTED = 0
STALE = timedelta(hours=6)     # 이보다 늦은 건 올리지 않고 건너뜀 (엉뚱한 시간대 방지)


def call(method: str, path: str, **params) -> dict:
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"]
    r = requests.request(method, f"{API}/{path}", data=params if method == "POST" else None,
                         params=params if method == "GET" else None, timeout=60)
    data = r.json() if r.content else {}
    if r.status_code >= 400 or "error" in data:
        raise RuntimeError(f"Instagram {path} {r.status_code}: {json.dumps(data.get('error', data), ensure_ascii=False)[:300]}")
    return data


def publish(meta: dict) -> str:
    uid = os.environ["IG_USER_ID"]
    base = dict(media_type="REELS", video_url=meta["video_url"], caption=meta["caption"], share_to_feed="true")
    try:  # AI 음성 해설이라 'AI 정보' 라벨 (공식 changelog 2026-06-22: is_ai_generated). 거부되면 라벨 없이라도 게시
        c = call("POST", f"{uid}/media", is_ai_generated="true", **base)["id"]
        meta["ai_label"] = True
    except RuntimeError as e:
        print(f"⚠ AI 라벨 거부됨, 라벨 없이 게시: {e}")
        c = call("POST", f"{uid}/media", **base)["id"]
    for _ in range(60):  # 최대 약 5분
        time.sleep(5)
        st = call("GET", c, fields="status_code,status")
        if st.get("status_code") == "FINISHED":
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"처리 실패: {st}")
    else:
        raise RuntimeError("영상 처리 시간 초과")
    mid = call("POST", f"{uid}/media_publish", creation_id=c)["id"]
    try:
        print("AI 라벨:", call("GET", mid, fields="is_ai_generated").get("is_ai_generated"))
    except Exception as e:
        print("AI 라벨 확인 불가:", str(e)[:120])
    return mid


def quota_left() -> int | None:
    """인스타 API 24시간 게시 한도(보통 50개) 중 남은 개수. 확인 실패하면 None."""
    try:
        d = call("GET", f"{os.environ['IG_USER_ID']}/content_publishing_limit", fields="quota_usage,config")["data"][0]
        return int(d["config"]["quota_total"]) - int(d["quota_usage"])
    except Exception as e:
        print("한도 확인 불가:", str(e)[:120])
        return None


def run_once(dry: bool) -> tuple[int, list[str]]:
    """발행 시각이 된 것 올리기. (아직 남은 지난 영상 수, 실패 목록) 반환."""
    global BF_POSTED
    now = datetime.now(KST)
    failed, posted = [], []
    items = []
    for key in (k for k in reels_r2.list_keys("buzirun/") if k.endswith(".json")):
        meta = json.loads(reels_r2.get(key))
        if reels_r2.get(f"buzirun/done/{meta['id']}") is None:
            items.append((key, meta))
    # 새 영상(정시 예약)이 먼저, 지난 영상(backfill_)은 그 뒤 — 한도를 새 영상이 못 쓰는 일 방지
    items.sort(key=lambda x: (x[1]["id"].startswith("backfill_"), x[1]["publish_at"]))
    left = quota_left()
    print(f"대기 {len(items)}건 · 24시간 게시 한도 남음 {left}")
    for key, meta in items:
        sid, at = meta["id"], datetime.fromisoformat(meta["publish_at"])
        backfill = sid.startswith("backfill_")
        if at - now > EARLY:
            continue
        if not backfill and now - at > STALE:
            print(f"⏭ {sid} 너무 늦어 건너뜀")
            if not dry:
                reels_r2.put(f"buzirun/done/{sid}", b"skipped-stale")
            continue
        if backfill and 0 <= BF_MAX <= BF_POSTED:
            continue
        if left is not None and left <= 0:
            print("⛔ 24시간 게시 한도 도달 — 나머지는 한도가 풀리면 이어서 올림")
            break
        print(f"▶ {sid} {meta['title']}")
        if dry:
            print("  (dry) " + meta["video_url"])
            continue
        try:
            media_id = publish(meta)
        except Exception as e:
            print(f"❌ {sid}: {e}")
            failed.append(f"{sid} {str(e)[:150]}")
            if '"code": 4' in str(e) or "request limit" in str(e):  # 앱 호출 한도: 계속 두드려도 소용없음 → 중단, 다음 실행에서 이어서
                print("⛔ 인스타 호출 한도(#4) — 잠시 쉬고 다음 실행에서 이어 올림")
                break
            continue
        reels_r2.put(f"buzirun/done/{sid}", f"posted {media_id}".encode())
        for k in (meta["video_key"], key):
            reels_r2.delete(k)
        if left is not None:
            left -= 1
        posted.append(meta["title"])
        if backfill:
            BF_POSTED += 1
        print(f"✅ 릴스 게시 {media_id}")
        if not backfill:
            alert.send(f"📸 인스타 릴스 게시 완료 — {meta['title']}")
    remaining = sum(1 for k, m in items if m["id"].startswith("backfill_")
                    and reels_r2.get(f"buzirun/done/{m['id']}") is None)
    return remaining, failed


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true")
    p.add_argument("--loop", type=int, default=0, help="이 분 동안 1분마다 반복 (지난 영상 몰아 올리기용)")
    p.add_argument("--backfill-max", type=int, default=-1, help="지난 영상은 이번 실행에서 최대 이 편수만 (0이면 안 올림)")
    a = p.parse_args()
    global BF_MAX
    BF_MAX = a.backfill_max
    end = time.time() + a.loop * 60
    all_failed = []
    while True:
        t0 = time.time()
        remaining, failed = run_once(a.dry)
        all_failed += failed
        if any("request limit" in f for f in failed):
            break
        if a.dry or not a.loop or remaining == 0 or 0 <= BF_MAX <= BF_POSTED or time.time() + 60 > end:
            break
        if quota_left() == 0:
            break
        time.sleep(max(1, 60 - (time.time() - t0)))  # 1분에 한 편 정도 속도
    if a.loop and not a.dry:
        alert.send(f"📸 지난 영상 릴스 몰아 올리기 끝 — 남은 {remaining}편" + (f", 실패 {len(all_failed)}건" if all_failed else ""))
    if all_failed:
        alert.send("📸 인스타 릴스 발행 실패 — " + " / ".join(all_failed))
        raise SystemExit("❌ 릴스 실패 " + str(len(all_failed)) + "건")


if __name__ == "__main__":
    main()
