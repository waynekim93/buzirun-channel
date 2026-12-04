"""릴스 준비(부지런): 방금 만든 쇼츠 mp4 를 R2 에 올려 (영상 + 문구 json) 인스타 릴스 발행 대기열에 넣는다.
autopilot 직후 별도 단계로 돌며, 실패해도 YouTube 쪽에는 영향 없음 (workflow 에서 continue-on-error).

  python reels_stage.py            # output/ 의 새 영상 중 아직 안 올린 것 (history.json 기준)
  python reels_stage.py --dry      # R2 에 안 올리고 문구만 출력
"""
import argparse
import json
from datetime import datetime, timedelta, timezone

import reels_r2
from settings import BASE

KST = timezone(timedelta(hours=9))
TAGS = {
    "subscription": ["청약", "전세", "월세", "내집마련"],
    "contract": ["아파트매매", "부동산상식", "내집마련"],
    "tax": ["부동산세금", "절세", "양도세", "부동산정책"],
    "commercial": ["꼬마빌딩", "상가투자", "건물투자"],
    "land": ["토지투자", "땅", "토지"],
    "auction": ["부동산경매", "경매", "공매"],
    "landlord": ["건물주", "임대수익", "월세수익"],
    "trivia": ["부동산역사", "부동산잡학", "재미있는부동산"],
    "basics": ["부동산기초", "부동산용어", "부동산공부"],
}


def slot_id(publish_at: str) -> str:
    return datetime.fromisoformat(publish_at).strftime("%Y%m%dT%H%M")


def caption(rec: dict) -> str:
    tags = list(dict.fromkeys(["릴스", "부지런", "부동산", "재테크"] + TAGS.get(rec.get("category"), ["부동산상식"])))
    return (rec["title"] + "\n\n🏠 부지런한 사람이 집을 산다 — 부동산 지식을 짧게, 매일\n팔로우하고 놓치지 마세요!\n\n"
            "※ 일반적인 부동산 정보이며 투자·세무·법률 자문이 아닙니다. 실제 결정 전 공식 자료와 전문가에게 확인하세요.\n\n"
            + " ".join("#" + t for t in tags))


def pending(history: list[dict]) -> list[dict]:
    now = datetime.now(KST)
    out = []
    for h in history:
        if not (h.get("publish_at") and h.get("video_id") and h.get("file")):
            continue
        at = datetime.fromisoformat(h["publish_at"])
        if at < now - timedelta(hours=2):  # 이미 지난 회차는 안 올림
            continue
        if not (BASE / "output" / h["file"]).exists():
            continue
        out.append(h)
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true")
    a = p.parse_args()
    history = json.loads((BASE / "history.json").read_text(encoding="utf-8"))
    todo = pending(history)
    print(f"릴스 준비 대상 {len(todo)}편")
    for h in todo:
        sid = slot_id(h["publish_at"])
        meta = {"id": sid, "publish_at": h["publish_at"], "title": h["title"], "caption": caption(h),
                "category": h.get("category"), "video_key": f"buzirun/{sid}.mp4"}
        if a.dry:
            print(json.dumps(meta, ensure_ascii=False, indent=1))
            continue
        if reels_r2.get(f"buzirun/{sid}.json") is not None or reels_r2.get(f"buzirun/done/{sid}") is not None:
            print(f"  {sid} 이미 준비됨 — 건너뜀")
            continue
        reels_r2.put(meta["video_key"], (BASE / "output" / h["file"]).read_bytes(), "video/mp4")
        meta["video_url"] = reels_r2.public_url(meta["video_key"])
        reels_r2.put(f"buzirun/{sid}.json", json.dumps(meta, ensure_ascii=False).encode(), "application/json")  # 영상 뒤에
        print(f"  ✅ {sid} {h['title']}")


if __name__ == "__main__":
    main()
