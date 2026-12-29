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


def sets():
    me, other = account(), account()
    path = 'problem-sets'
    data = dict(title='练习 <A>', question_ids='1,2')
    client()(path, data, 401)
    for ids in ['', '1,1', '1,999999', '1,2x']:
        me(path, dict(data, question_ids=ids), 400)
    assert len(me(path)) == 4
    url = path + '/' + me(path, data)['id']
    assert me(path)[-1]['total_count'] == 2
    assert len(other(path)) == 4
    other(url, status=404)
    other(url, data, 404, 'PUT')
    other(url, None, 404, 'DELETE')
    me(url, dict(data, question_ids='999999'), 400, 'PUT')
    assert len(me(url)['problems']) == 2
    me(url, dict(title='修改', question_ids='2'), method='PUT')
    result = me(url)
    assert result['title'] == '修改' and [p['id'] for p in result['problems']] == [2]
    me(url, method='DELETE')
    me(url, status=404)
    assert len(me(path)) == 4
    print('Private sets OK')


def judge():
    me = account()
    me("submit", dict(question_id=1, code="x", language="ruby"), 400)
    def check(lang, code, expected, **opts):
        data = dict(question_id=1, code=code, **opts)
        if lang:
            data["language"] = lang
        sid = me("submit", data)["submission_id"]
        for _ in range(150):
            time.sleep(.2)
            result = me(f"submissions/{sid}")
            if result["status"] not in ("PENDING", "COMPILING", "RUNNING"):
                break
        print(lang or "legacy", result["status"], result["passed_count"], flush=True)
        assert result["status"] == expected, result
        assert result["language"] == (lang or "cpp")
        if opts.get("run_all"):
            assert len(result["detail_json"]) == 10
    check(None, "#include <iostream>\nint main(){int a,b;std::cin>>a>>b;std::cout<<a+b;}", "AC")
    check("python", "print(sum(map(int,input().split())))", "AC")
    check("java", """import java.util.Scanner;
public class Main {
    public static void main(String[] args) {
        Scanner s = new Scanner(System.in);
        System.out.println(s.nextInt()+s.nextInt());
    }
}""", "AC")
    check("python", "print(0)", "WA", run_all=True)
    check("java", "class Main { invalid }", "CE")
    check("python", "if :", "CE")
    check("cpp", "int main(){return 127;}", "RE")
    check("python", "while True: pass", "TLE")
    assert {v["language"] for v in me("user/ac-codes/1")} == {"cpp", "python", "java"}
    assert len(me("user/submissions")) >= 8
    me("problem-sets", dict(title="已通过", question_ids="1"))
    assert me("problem-sets")[-1]["solved_count"] == 1
    print("Judge OK")


if __name__ == "__main__":
    errors()
    sets()
    judge()
