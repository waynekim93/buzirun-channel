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


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true")
    a = p.parse_args()
    now = datetime.now(KST)
    failed = []
    for key in sorted(k for k in reels_r2.list_keys("buzirun/") if k.endswith(".json")):
        meta = json.loads(reels_r2.get(key))
        sid, at = meta["id"], datetime.fromisoformat(meta["publish_at"])
        if reels_r2.get(f"buzirun/done/{sid}") is not None or at - now > EARLY:
            continue
        if now - at > STALE:
            print(f"⏭ {sid} 너무 늦어 건너뜀")
            if not a.dry:
                reels_r2.put(f"buzirun/done/{sid}", b"skipped-stale")
            continue
        print(f"▶ {sid} {meta['title']}")
        if a.dry:
            print("  (dry) " + meta["video_url"])
            continue
        try:
            media_id = publish(meta)
        except Exception as e:
            print(f"❌ {sid}: {e}")
            failed.append(f"{sid} {str(e)[:150]}")
            continue
        reels_r2.put(f"buzirun/done/{sid}", f"posted {media_id}".encode())
        for k in (meta["video_key"], key):
            reels_r2.delete(k)
        print(f"✅ 릴스 게시 {media_id}")
        alert.send(f"📸 인스타 릴스 게시 완료 — {meta['title']}")
    if failed:
        alert.send("📸 인스타 릴스 발행 실패 — " + " / ".join(failed))
        raise SystemExit("❌ 릴스 실패 " + str(len(failed)) + "건")


if __name__ == "__main__":
    main()
