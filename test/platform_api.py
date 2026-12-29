"""Use only against a local instance initialized with schema.sql and seed.sql."""
import json
import time
import uuid
from http.cookiejar import CookieJar
from urllib.request import build_opener, HTTPCookieProcessor, Request
from urllib.error import HTTPError

BASE = "http://127.0.0.1:8081/api/"


def client():
    opener = build_opener(HTTPCookieProcessor(CookieJar()))

    def call(path, data=None, status=200, method=None):
        req = Request(BASE + path, data if isinstance(data, bytes) else
                      json.dumps(data, ensure_ascii=False).encode() if data is not None else None,
                      {"Content-Type": "application/json"}, method=method)
        try:
            response = opener.open(req, timeout=12)
        except HTTPError as err:
            response = err
        body = response.read()
        assert response.code == status, (path, response.code, body)
        return json.loads(body)

    return call


def account():
    call = client()
    credentials = dict(username="test" + uuid.uuid4().hex[:10], password="localTest123")
    call("register", credentials, 201)
    call("login", credentials)
    return call


def errors():
    anon = client()
    for path in ("login", "register"):
        assert anon(path, b"", 400)["error"] == "请求体不能为空"
    assert anon("missing", status=404)["error"] == "接口不存在"
    me = account()
    for path in ("problems/999999", "submissions/999999"):
        assert "不存在" in me(path, status=404)["error"]
    assert me("submissions/" + "9" * 40, status=500) == {"error": "服务器内部错误"}
    assert me("problems")
    print("API errors OK")


if __name__ == "__main__":
    errors()
