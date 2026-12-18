"""測試用環境變數預設值。

app/config.py 在 import 時就會驗證 JWT_SECRET 與其他必要設定，
因此必須在載入任何 app 模組之前設定。已存在的環境變數不會被覆寫。
"""

import os

os.environ.setdefault("JWT_SECRET", "test-only-secret-key-0123456789abcdef")
os.environ.setdefault("DIGIRUNNER_PASSWORD", "test-only-password")
