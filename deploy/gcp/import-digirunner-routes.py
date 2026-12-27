#!/usr/bin/env python3
"""把 digirunner/apis-export.json 匯入 DigiRunner 並啟用（等同後台的「匯入註冊/組合API檔案」）。

用法（在主機上；密碼由環境變數或輸入提供，不會顯示）：
    python3 deploy/gcp/import-digirunner-routes.py http://<DigiRunner 位址>:18080
"""
import base64
import getpass
import hashlib
import json
import os
import random
import string
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = sys.argv[1].rstrip("/")
FILE = sys.argv[2] if len(sys.argv) > 2 else "digirunner/apis-export.json"
USER = os.environ.get("DIGIRUNNER_USERNAME", "manager")
PASSWORD = os.environ.get("DIGIRUNNER_PASSWORD") or getpass.getpass(f"{USER} 的密碼：")


def send(path, data=None, headers=None):
    req = urllib.request.Request(BASE + path, data=data, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"{path} 失敗：HTTP {e.code} {e.read()[:300].decode(errors='replace')}")


def req_header(tx):
    sn = "1" + time.strftime("%y%m%d%H%M%S") + "".join(random.choices(string.ascii_letters + string.digits, k=6))
    return {"txSN": sn, "txDate": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "txID": tx, "cID": client_id, "locale": "zh-TW"}


def check(tx, res):
    head = res.get("ResHeader", {})
    if head.get("rtnCode") not in ("0000", "1100"):
        sys.exit(f"{tx} 失敗：{head}")
    return res.get("RespBody") or {}


def call(tx, body):
    # 簽章是對「實際送出的 JSON 字串」計算，所以序列化一次後共用
    raw = json.dumps({"ReqHeader": req_header(tx), "ReqBody": body}, ensure_ascii=False, separators=(",", ":"))
    sign = hashlib.sha256((sign_block + raw).encode()).hexdigest()
    return check(tx, send(f"/dgrv4/11/{tx}", raw.encode(), {**auth, "Content-Type": "application/json", "SignCode": sign}))


def multipart(path, fields, headers=None):
    """fields：{欄位: 文字} 或 {欄位: (檔名, 內容)}；DigiRunner 的 token 與上傳都只收 multipart。"""
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in fields.items():
        extra, content = "", value
        if isinstance(value, tuple):
            extra, content = f'; filename="{value[0]}"\r\nContent-Type: application/json', value[1]
        content = content.encode() if isinstance(content, str) else content
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"{extra}\r\n\r\n'.encode() + content + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return send(path, body, {**(headers or {}), "Content-Type": f"multipart/form-data; boundary={boundary}"})


token = multipart("/dgrv4/tptoken/oauth/token", {
    "grant_type": "password", "username": USER, "password": base64.b64encode(PASSWORD.encode()).decode(),
})["access_token"]
auth = {"Authorization": f"Bearer {token}"}
payload = token.split(".")[1]
client_id = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("client_id", "")
sign_block = send("/dgrv4/getSignBlock", headers={**auth, "Content-Type": "application/json"})["Res_getSignBlock"]["signBlock"]

up = check("DPB0082", multipart("/dgrv4/11/DPB0082", {**req_header("DPB0082"), "file": ("apis-export.json", open(FILE, "rb").read())}, auth))
batch = call("AA0318", {"tempFileName": up["tempFileName"]})
apis = [{"moduleName": m["moduleName"], "apiKey": a["apiKey"]}
        for m in json.load(open(FILE, encoding="utf-8"))["r"] for a in m["apiList"]]
done = call("AA0319", {"batchNo": batch["batchNo"], "apiList": apis})
print("匯入結果：", json.dumps(done, ensure_ascii=False)[:400])
call("AA0303", {"ignoreAlert": "Y", "apiList": apis, "apiStatus": "1"})
print("已啟用：", ", ".join(a["apiKey"] for a in apis))
