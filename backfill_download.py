"""지난 유튜브 쇼츠(이미 공개된 것)를 내려받아 ~/.buzirun/backfill/<video_id>.mp4 로 저장 — 인스타 릴스 일괄 게시용.
yt-dlp 가 든 파이썬으로 실행: ~/.buzirun/ytdlp-venv/Scripts/python backfill_download.py
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).parent
OUT = Path.home() / ".buzirun" / "backfill"
KST = timezone(timedelta(hours=9))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    now = datetime.now(KST)
    hist = json.loads((BASE / "history.json").read_text(encoding="utf-8"))
    for h in hist:
        vid = h.get("video_id")
        if not vid or (h.get("publish_at") and datetime.fromisoformat(h["publish_at"]) > now - timedelta(minutes=30)):
            continue  # 아직 공개 전(비공개 예약) 영상은 받을 수 없음
        dst = OUT / f"{vid}.mp4"
        if dst.exists():
            continue
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "-q", "--no-progress",
                            "-f", "bv*[vcodec^=avc1][ext=mp4]+ba[ext=m4a]/b[ext=mp4]",
                            "--merge-output-format", "mp4", "-o", str(OUT / "%(id)s.%(ext)s"),
                            f"https://www.youtube.com/shorts/{vid}"])
        print(("✅ " if r.returncode == 0 and dst.exists() else "❌ ") + vid + " " + h["title"], flush=True)


if __name__ == "__main__":
    main()
