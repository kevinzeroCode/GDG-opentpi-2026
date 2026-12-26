"""回歸測試：輸出到 Windows 主控台（cp950）的訊息必須能編碼。

過去 print 內含 emoji，在 cp950 主控台會拋出 UnicodeEncodeError，導致 ETL 在開頭就失敗。
- main.py 仍使用 print：檢查 print 行可以 cp950 編碼。
- ETL services 已改用 logger：檢查不再有 print，且 logger 訊息可以 cp950 編碼。
"""

from pathlib import Path

import pytest

APP_DIR = Path(__file__).resolve().parents[1] / "app"
PRINT_FILES = ["main.py"]
LOGGER_FILES = [
    "services/chips_service.py",
    "services/etl_service.py",
    "services/financial_service.py",
]


def _lines(rel):
    return (APP_DIR / rel).read_text(encoding="utf-8").splitlines()


def _unencodable(lines, marker):
    bad = []
    for lineno, line in enumerate(lines, 1):
        if marker not in line:
            continue
        try:
            line.encode("cp950")
        except UnicodeEncodeError:
            bad.append(lineno)
    return bad


@pytest.mark.parametrize("rel", PRINT_FILES)
def test_print_lines_encode_in_cp950(rel):
    bad = _unencodable(_lines(rel), "print(")
    assert not bad, f"{rel} 第 {bad} 行含有無法以 cp950 輸出的字元"


@pytest.mark.parametrize("rel", LOGGER_FILES)
def test_etl_services_do_not_print(rel):
    assert not any("print(" in line for line in _lines(rel)), f"{rel} 仍含有 print，請改用 logger"


@pytest.mark.parametrize("rel", LOGGER_FILES)
def test_logger_messages_encode_in_cp950(rel):
    bad = _unencodable(_lines(rel), "logger.")
    assert not bad, f"{rel} 第 {bad} 行的 logger 訊息含有無法以 cp950 輸出的字元"
