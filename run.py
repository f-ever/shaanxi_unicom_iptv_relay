import os

from app import store  # pyright: ignore[reportImplicitRelativeImport]
from app.web import app  # pyright: ignore[reportImplicitRelativeImport]

if __name__ == "__main__":
    store.init()                    # 首次运行自动创建 data/iptv.db 与表结构
    print("SQLite:", store.DB_PATH)
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "23456")), threaded=True)
