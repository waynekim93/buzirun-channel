"""릴스용 Cloudflare R2 도구 (표준 라이브러리 + requests, SigV4 직접 서명 — 새 패키지 설치 없음).
YouTube 업로드 코드와 완전히 별개. 환경변수: R2_ACCOUNT_ID · R2_ACCESS_KEY_ID · R2_SECRET_ACCESS_KEY ·
R2_BUCKET(기본 buzirun-reels) · R2_PUBLIC_URL(https://pub-….r2.dev)
"""
import datetime
import hashlib
import hmac
import os
import re
import urllib.parse

import requests

# PowerShell 로 등록한 비밀값 앞에 붙는 보이지 않는 글자(BOM) · 공백 제거
for _k in list(os.environ):
    if _k.startswith(("R2_", "IG_")):
        os.environ[_k] = os.environ[_k].replace("﻿", "").strip()

BUCKET = os.environ.get("R2_BUCKET") or "buzirun-reels"


def _host() -> str:
    return f"{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"


def public_url(key: str) -> str:
    return os.environ["R2_PUBLIC_URL"].rstrip("/") + "/" + urllib.parse.quote(key)


def _sign(k: bytes, msg: str) -> bytes:
    return hmac.new(k, msg.encode(), hashlib.sha256).digest()


def _request(method: str, key: str = "", query: dict | None = None, body: bytes = b"",
             content_type: str = "") -> requests.Response:
    now = datetime.datetime.now(datetime.timezone.utc)
    amz, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    path = "/" + BUCKET + ("/" + urllib.parse.quote(key) if key else "")
    q = "&".join(f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(str(v), safe='')}"
                 for k, v in sorted((query or {}).items()))
    payload = hashlib.sha256(body).hexdigest()
    headers = {"host": _host(), "x-amz-content-sha256": payload, "x-amz-date": amz}
    if content_type:
        headers["content-type"] = content_type
    signed = ";".join(sorted(headers))
    canon = "\n".join([method, path, q, "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)), signed, payload])
    scope = f"{day}/auto/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz, scope, hashlib.sha256(canon.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + os.environ["R2_SECRET_ACCESS_KEY"]).encode(), day), "auto"), "s3"),
              "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (f"AWS4-HMAC-SHA256 Credential={os.environ['R2_ACCESS_KEY_ID']}/{scope}, "
                                f"SignedHeaders={signed}, Signature={sig}")
    headers.pop("host")
    r = requests.request(method, f"https://{_host()}{path}" + (f"?{q}" if q else ""), headers=headers,
                         data=body, timeout=300)
    return r


def put(key: str, data: bytes, content_type: str = "application/octet-stream"):
    r = _request("PUT", key, body=data, content_type=content_type)
    r.raise_for_status()


def get(key: str) -> bytes | None:
    r = _request("GET", key)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.content


def delete(key: str):
    _request("DELETE", key).raise_for_status()


def list_keys(prefix: str = "") -> list[str]:
    r = _request("GET", query={"list-type": 2, "prefix": prefix})
    r.raise_for_status()
    return re.findall(r"<Key>([^<]+)</Key>", r.text)
