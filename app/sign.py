"""离线生成 GITV playAuthToken。

实测（2026-12-13，盒子 com.gitv.tv.live 4.3.97）：

    time   = 秒级时间戳（Unix seconds，与 token 第二段一致）
    expire = 120（固定，其它值服务端直接 401）
    index  = time % 109        # 109 = 128 - 20 + 1，表内可选窗口数
    key    = TABLE[index:index+20] + str(expire)
    token  = sha256(key) + "_" + time + "_" + expire

TABLE 是客户端内置的 128 字符串表；sha256 输入实测为 20 字符窗口 + "120"，
以真实 token 反查窗口偏移得到 index（与 time % 109 完全吻合），
并用服务端 playauth 逐个验证。expire 只接受 120。
"""

import hashlib
import time

# 客户端内置表（运行时从 native 层解密后落在 malloc 区，128 字节）
TABLE = "PEWs2dVC6Q0VSJLFo9ct2RiIbRKFaZEdqIxaeZUyPXAxX9U8id9GaEkztWkjbAfqclOMhcC0mjimLImAo4R32eiGQGl6KgLgC36p6DwccFdbZn9NZKxUQgvUVQuyukrf"

EXPIRE = 120
WINDOW = 20


def index_of(ts: int | str) -> int:
    return int(ts) % (len(TABLE) - WINDOW + 1)


def key_of(ts: int | str) -> str:
    i = index_of(ts)
    return TABLE[i:i + WINDOW] + str(EXPIRE)


def token(ts: int | str | None = None, expire: int = EXPIRE) -> str:
    """生成 playAuthToken：<sha256>_<ts>_<expire>。"""
    ts_int = int(time.time()) if ts is None else int(ts)
    idx = ts_int % (len(TABLE) - WINDOW + 1)
    raw = (TABLE[idx:idx + WINDOW] + str(expire)).encode()
    return "%s_%d_%d" % (hashlib.sha256(raw).hexdigest(), ts_int, expire)


if __name__ == "__main__":
    t = token()
    print(t)
    print("index", index_of(t.split("_")[1]), "key", key_of(t.split("_")[1]))
