"""回歸測試：ETL 相關模組的 print 輸出必須能以 Windows 主控台預設編碼（cp950）輸出。

過去 print 內含 emoji，在 cp950 主控台會拋出 UnicodeEncodeError，導致 ETL 在開頭就失敗。
"""

from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
FILES = [
    "main.py",
    "services/chips_service.py",
    "services/etl_service.py",
    "services/financial_service.py",
]


@pytest.mark.parametrize("rel", FILES)
def test_print_lines_encode_in_cp950(rel):
    text = (APP_DIR / rel).read_text(encoding="utf-8")
    bad = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if "print(" not in line:
            continue
        try:
            line.encode("cp950")
        except UnicodeEncodeError:
            bad.append(lineno)
    assert not bad, f"{rel} 第 {bad} 行含有無法以 cp950 輸出的字元"
