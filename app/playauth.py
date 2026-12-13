"""用离线签名的 playAuthToken 调官方 playauth，取 CDN authToken。

不改动任何鉴权逻辑：仅按官方 App 的请求形态（同 URL 参数、同 JSON body）
发起请求，并转发官方返回的播放地址。
"""

import json
import time
from typing import cast
from urllib.parse import parse_qs, urlparse

import requests
import urllib3

from . import settings
from . import sign

urllib3.disable_warnings()

# user_token 留空时的占位值：实测 playauth 不校验该字段（空串/随机 UUID 均返回 A000000），
# 仅保持请求体形态与官方一致。
UT_PLACEHOLDER = "3f2504e0-4f89-41d3-9a0c-0305e82c3301"

PARAMS = (
    "partnerCode={partner}&apkVersion=4.3.97&mac={gmac}"
    + "&gAreaId=CHN&gAppChannel=DEFAULT&gSoftTermId=TERMINAL"
    + "&gManufacturer=ZTE%20Corporation&gModel={model}&gMac={gmac}"
    + "&gStbId={stb}&gOsType=android&gOsVersion=9&gApiLevel=28"
    + "&gAppVersionCode=4397&gAppVersionName=4.3.97&gDowngrade=EMERGENCY"
    + "&gProductLineCode=LIVOD&gRomVersion={rom}&gTimestamp={ms}"
    + "&gRequests=1&gThirdPartyCDN=0&gGroupCode=&gUserId={uid}&isIty=1"
    + "&gCityCode=DEFAULT&verType=0"
)


def _params(ts_ms: int) -> str:
    return PARAMS.format(
        partner=settings.get("partner"),
        gmac=settings.get("mac"),
        model=settings.get("model"),
        stb=settings.get("sn"),
        rom=settings.get("rom"),
        ms=ts_ms,
        uid=settings.get("account"),
    )


def _body(content_id: str, play_url: str) -> str:
    return json.dumps({
        "userToken": settings.get("user_token") or UT_PLACEHOLDER,
        "stbId": settings.get("sn"),
        "contentId": content_id,
        "userId": settings.get("account"),
        "mac": settings.get("mac"),
        "playUrl": play_url,
    }, separators=(",", ":"))


def _cdn_play_url(content_id: str) -> str:
    return ("http://%s/gitv_live/%s/%s.m3u8?gMac=%s&partnerCode=%s"
            % (settings.get("cdn_live"), content_id, content_id,
               settings.get("mac"), settings.get("partner")))


def fetch(content_id: str, play_url: str | None = None,
          timeout: int = 15) -> tuple[str | None, str | None]:
    """返回 (authToken, playurl)；失败返回 (None, None)。"""
    ts = int(time.time())
    tok = sign.token(ts)
    url = "http://%s/itv/playauth?playAuthToken=%s&%s" % (
        settings.get("playauth_host"), tok, _params(ts * 1000))
    body = _body(content_id, play_url or _cdn_play_url(content_id))
    r = requests.post(url, data=body.encode(), timeout=timeout, verify=False)
    if r.status_code != 200:
        return None, None
    try:
        payload = cast("dict[str, object] | None", r.json())
    except ValueError:
        return None, None
    data = payload.get("data") if payload else None
    inner = cast("dict[str, object]", data) if isinstance(data, dict) else {}
    playurl_obj = inner.get("playurl")
    playurl = playurl_obj if isinstance(playurl_obj, str) else ""
    q = parse_qs(urlparse(playurl).query)
    at = q.get("authToken")
    return (at[0] if at else None), playurl


if __name__ == "__main__":
    at, pu = fetch(settings.get("default_chn"))
    print("authToken", (at or "")[:32], "...")
    print("playurl", (pu or "")[:120])
