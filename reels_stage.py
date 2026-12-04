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


# 제목·주제에 이 낱말이 들어 있으면 그 영상에 맞는 세부 해시태그를 붙인다 (앞쪽 규칙이 우선, 최대 4개)
KEYWORD_TAGS = [
    (("건물주", "꼬마빌딩", "건물 살", "건물 옥상", "건물 임대"), ["건물주", "건물주의삶", "임대사업자", "종부세"]),
    (("상가", "권리금", "렌트프리", "원상복구", "공실"), ["상가투자", "상가임대차", "권리금", "자영업"]),
    (("전세", "보증금", "임차", "세입자", "묵시적", "확정일자", "전입신고"), ["전세사기예방", "전세보증금", "임대차3법", "세입자꿀팁"]),
    (("월세", "임대인", "제소전", "미납"), ["월세", "임대차", "집주인", "세입자꿀팁"]),
    (("경매", "공매", "낙찰", "입찰", "명도"), ["부동산경매", "경매초보", "공매", "낙찰"]),
    (("청약", "분양", "당첨", "1순위", "사전점검", "평형", "84"), ["청약", "분양", "청약당첨", "내집마련"]),
    (("양도세", "양도", "증여", "취득세", "보유세", "종부세", "세무", "세금", "공동명의"), ["부동산세금", "양도소득세", "절세", "증여세"]),
    (("토지", "맹지", "농막", "지목", "땅", "대지"), ["토지투자", "땅", "맹지", "토지매매"]),
    (("등기", "건축물대장", "등기부", "근저당", "압류", "법무사"), ["등기부등본", "부동산등기", "부동산공부", "권리분석"]),
    (("아파트", "계약", "잔금", "중도금", "가계약", "특약", "복비", "중개"), ["아파트매매", "부동산계약", "부동산중개", "내집마련"]),
    (("대출", "금리", "DSR", "LTV"), ["부동산대출", "주택담보대출", "금리", "내집마련"]),
    (("역사", "유래", "사라진", "이름이"), ["부동산잡학", "부동산이슈"]),
]


def hashtags(rec: dict) -> list[str]:
    """제목·주제에 가장 많이 맞는 규칙 2개에서 세부 태그를 뽑고(3+2개), 모자라면 카테고리 태그로 채운다."""
    text = f"{rec.get('title', '')} {rec.get('topic', '')}"
    scored = sorted(((sum(w in text for w in words), i, tags) for i, (words, tags) in enumerate(KEYWORD_TAGS)), key=lambda x: (-x[0], x[1]))
    picked: list[str] = []
    for n, (score, _, tags) in enumerate([x for x in scored if x[0] > 0][:2]):
        picked += [t for t in tags if t not in picked][:3 if n == 0 else 2]
    cat = [t for t in TAGS.get(rec.get("category"), ["부동산상식"]) if t not in picked][:max(0, 5 - len(picked))]
    return list(dict.fromkeys(["부동산"] + picked + cat + ["부지런", "릴스"]))


def caption(rec: dict) -> str:
    return (rec["title"] + "\n\n🏠 부지런한 사람이 집을 산다 — 부동산 지식을 짧게, 매일\n팔로우하고 놓치지 마세요!\n\n"
            "※ 일반적인 부동산 정보이며 투자·세무·법률 자문이 아닙니다. 실제 결정 전 공식 자료와 전문가에게 확인하세요.\n\n"
            + " ".join("#" + t for t in hashtags(rec)))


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
