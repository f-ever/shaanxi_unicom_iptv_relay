import os

import waitress

from app import store  # pyright: ignore[reportImplicitRelativeImport]
from app.web import app  # pyright: ignore[reportImplicitRelativeImport]


def main() -> None:
    store.init()                    # 首次运行自动创建 data/iptv.db 与表结构
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "23456"))
    threads = int(os.environ.get("THREADS", "8"))
    print("SQLite:", store.DB_PATH, flush=True)
    print("waitress: http://%s:%d（threads=%d）" % (host, port, threads), flush=True)
    waitress.serve(app, host=host, port=port, threads=threads)


if __name__ == "__main__":
    main()
