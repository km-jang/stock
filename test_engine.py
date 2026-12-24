"""python test_engine.py. 지어낸 시세만 쓰고 네트워크와 실제 자료는 쓰지 않는다."""
import copy
import json
import os
import tempfile
from datetime import datetime

import engine as E

DATES = ["2027-03-02", "2027-03-03", "2027-03-04", "2027-03-05", "2027-03-08", "2027-03-09", "2027-03-10",
         "2027-03-11", "2027-03-12", "2027-03-15", "2027-03-16", "2027-03-17", "2027-03-18"]


def stock(code, price, chg=0.0, op=None, **kw):
    return {"code": code, "name": "종목" + code, "price": price, "change_pct": chg, "day_open": op or price,
            "mktcap_100m": 5000, "volume": 10_000_000, **kw}


def day(d, *stocks, **kw):
    return E.make_day({"market_date": d, "all_stocks": list(stocks), **kw})


def buy(code, amount=2_000_000):
    return {"buy": {"code": code, "amount": amount}}


def bought(price=10_000):
    acc = E.new_account()
    d0, d1 = day(DATES[0], stock("A", price)), day(DATES[1], stock("A", price))
    E.step(acc, d0, d1, buy("A"))
    return acc, d1


def test_hand_calculation():
    # 시가 10,000 매수: 체결 10,010, 수수료 포함 한 주 10,011.5015, 200만 원이면 199주
    acc, d1 = bought()
    p = acc["positions"][0]
    assert p["qty"] == 199 and abs(p["cost"] - 1_992_288.7985) < .01
    assert abs(acc["equity"] - (10_000_000 - 1_992_288.7985 + 1_990_000)) < .01
    # 다음 날 시가 11,000 매도: 체결 10,989, 세금과 수수료 0.215%
    t, _ = E.step(acc, d1, day(DATES[2], stock("A", 11_500, 15, 11_000)), {"sell": [{"code": "A"}]})
    assert t[0]["amount"] == round(199 * 10_989 * .99785)
    assert abs(acc["cash"] - (10_000_000 - 1_992_288.7985 + 199 * 10_989 * .99785)) < .01
    assert t[0]["ret_pct"] == 9.53 and not acc["positions"]


def test_stop_uses_close_and_next_open():
    acc, d1 = bought()
    d2 = day(DATES[2], stock("A", 9_600, -4, 9_000))
    t, _ = E.step(acc, d1, d2, None)                    # 시가가 -10%여도 종가가 -5% 위면 유지
    assert not t
    d3 = day(DATES[3], stock("A", 9_500, -1.04))
    t, _ = E.step(acc, d2, d3, None)
    assert not t
    t, _ = E.step(acc, d3, day(DATES[4], stock("A", 9_400, -1.05, 9_200)), None)
    assert t[0]["why"] == "손절" and t[0]["price"] == 9190.8


def test_sell_on_tenth_day():
    acc, prev = bought()
    for i in range(2, 13):
        d = day(DATES[i], stock("A", 10_000))
        t, _ = E.step(acc, prev, d, None)
        prev = d
        if t:
            break
    assert t[0]["days"] == 10 and t[0]["why"] == "보유 기간 끝" and i == 10


def test_limit_up_down_and_no_open():
    acc = E.new_account()
    d0 = day(DATES[0], stock("A", 10_000))
    _, ev = E.step(acc, d0, day(DATES[1], stock("A", 13_000, 30, 13_000)), buy("A"))
    assert "상한가" in ev[0]["what"] and acc["cash"] == 10_000_000
    _, ev = E.step(acc, d0, day(DATES[1], stock("A", 10_000, day_open=None)), buy("A"))
    assert "시가 없음" in ev[0]["what"]
    acc, d1 = bought()
    d2 = day(DATES[2], stock("A", 7_000, -30, 7_000))
    t, ev = E.step(acc, d1, d2, {"sell": [{"code": "A"}]})
    assert not t and "하한가" in ev[0]["what"] and "A" in acc["pending_sells"]
    t, _ = E.step(acc, d2, day(DATES[3], stock("A", 7_000, 0, 7_100)), None)
    assert t and not acc["pending_sells"]


def test_limits_on_buying():
    acc = E.new_account()
    codes = "ABCDEFG"
    prev = day(DATES[0], *[stock(c, 1_000) for c in codes])
    for i in range(6):
        d = day(DATES[i + 1], *[stock(c, 1_000) for c in codes])
        _, ev = E.step(acc, prev, d, buy(codes[i], 9_000_000))
        prev = d
    assert len(acc["positions"]) == 5 and "5개" in ev[-1]["what"]
    assert all(p["cost"] <= 2_000_000 for p in acc["positions"]) and acc["cash"] >= 0
    acc["pending_sells"] = {}
    _, ev = E.step(acc, prev, d, buy("A"))
    assert "이미" in ev[-1]["what"]


def test_split_keeps_value_and_no_false_stop():
    acc, d1 = bought()
    before = acc["equity"]
    d2 = day(DATES[2], stock("A", 2_000, 0, 2_000))      # 1주가 5주로 나뉨
    t, ev = E.step(acc, d1, d2, None)
    assert not t and "분할" in ev[0]["what"] and abs(acc["equity"] - before) < 1 and not E.forced_sells(acc)
    acc, d1 = bought()                                   # 같은 날 팔아도 값이 맞는다
    t, _ = E.step(acc, d1, d2, {"sell": [{"code": "A"}]})
    assert abs(t[0]["amount"] - 199 * 5 * 1_998 * .99785) < 1


def test_mismatch_skips_stop_one_day():
    acc, d1 = bought()
    d2 = day(DATES[2], stock("A", 9_000, -2))
    _, ev = E.step(acc, d1, d2, None)
    assert "어긋남" in ev[0]["what"] and not E.forced_sells(acc)
    E.step(acc, d2, day(DATES[3], stock("A", 9_000, 0)), None)
    assert E.forced_sells(acc) == {"A": "손절"}


def test_missing_stock_written_down():
    acc, prev = bought()
    for i in range(2, 7):
        d = day(DATES[i], stock("B", 1_000))
        t, _ = E.step(acc, prev, d, None)
        prev = d
    assert t[0]["price"] == 9_000 and not acc["positions"]


def test_keeps_buying_until_half():
    acc = E.new_account()
    d = [day(x, stock("A", 1_000), stock("B", 1_000)) for x in DATES]
    acc["cash"] = 5_100_000                              # -49%까지는 계속 산다
    t, ev = E.step(acc, d[0], d[1], buy("A"))
    assert t and not ev and not acc["halted"]
    acc["cash"] -= 200_000
    _, ev = E.step(acc, d[1], d[2], None)
    assert acc["halted"] and "중간점검" in ev[0]["what"]
    t, ev = E.step(acc, d[2], d[3], {"buy": {"code": "B", "amount": 1_000_000}, "sell": [{"code": "A"}]})
    assert [x["side"] for x in t] == ["sell"] and "중간점검" in ev[0]["what"]    # 파는 것은 된다


def test_eligibility():
    d = day(DATES[1], stock("A", 1_000), stock("B", 1_000, mktcap_100m=2999), stock("C", 1_000, volume=100),
            {**stock("D", 1_000), "name": "KODEX 200"}, stock("E", 1_000), stock("F", 1_500, 1), mines=[{"code": "E"}])
    assert E.eligible(d, day(DATES[0], stock("F", 1_000))) == ["A"]
    assert not E.is_index_product("BNK금융지주")


def test_rivals_follow_same_trades():
    # 살 수 있는 종목이 하나뿐이면 무작위 계좌도 같은 종목을 사서 성적이 같아야 한다 (주식 수 반올림 없음)
    old, E.CONFIG["rivals"] = E.CONFIG["rivals"], 3
    try:
        acc, riv = E.new_account(), E.new_rivals()
        ds = [day(DATES[0], stock("A", 10_000)), day(DATES[1], stock("A", 10_300, 3, 10_100)),
              day(DATES[2], stock("A", 10_500, 1.94)), day(DATES[3], stock("A", 11_000, 4.76, 10_800))]
        orders = [buy("A"), None, {"sell": [{"code": "A"}]}]
        for i in range(3):
            t, _ = E.step(acc, ds[i], ds[i + 1], orders[i])
            E.step_rivals(riv, ds[i], None, ds[i + 1], t, "s")
            assert all(abs(v - acc["equity"]) < 2 for v in E.rival_equity(riv))
        assert not riv["slots"] and riv["pnl"][0] > 0
    finally:
        E.CONFIG["rivals"] = old


class Fake(E.Data):
    def __init__(self, days):
        self.days, self.closed = {d["date"]: d for d in days}, set()

    def dates(self):
        return sorted(self.days)

    def day(self, d):
        return self.days.get(d)


def draft(d, **kw):
    return {"date": d, "note": "요약", "buy": {"code": "A", "name": "종목A", "amount": 2_000_000, "why": "이유",
                                             "wrong_if": "조건", "sources": ["data.json"]}, **kw}


def world(n=5):
    return [day(DATES[i], *[stock(c, 1_000) for c in "ABCDEFGH"], stock("069500", 100), ideas=[{"code": "B"}])
            for i in range(n)]


def test_run_order_flow():
    now = datetime.fromisoformat(DATES[0] + "T21:20:00+09:00")
    with tempfile.TemporaryDirectory() as f:
        E.run(f, Fake(world(1)), DATES[0])
        E.save_order(f, Fake(world(1)), draft(DATES[0]), now)
        try:
            E.save_order(f, Fake(world(1)), draft(DATES[0]), now)
            assert False
        except E.RuleError as e:
            assert "이미" in str(e)
        assert E.run(f, Fake(world(3))) == DATES[1:3]
        a = open(f + "/ledger.json", encoding="utf-8").read()
        assert E.run(f, Fake(world(3))) == []            # 다시 돌려도 그대로
        assert a == open(f + "/ledger.json", encoding="utf-8").read()
        led = json.loads(a)
        assert led["trades"][0]["d"] == DATES[1] and led["five"]["positions"][0]["code"] == "B"
        o = E.read_json(E.order_path(f, DATES[0]))
        o["buy"]["why"] = "나중에 바꾼 이유"
        E.write_json(E.order_path(f, DATES[0]), o)
        try:
            E.run(f, Fake(world(4)))
            assert False
        except E.RuleError as e:
            assert "바뀜" in str(e)


def test_late_order_and_gap():
    with tempfile.TemporaryDirectory() as f:
        E.run(f, Fake(world(1)), DATES[0])
        E.write_json(E.order_path(f, DATES[0]), draft(DATES[0], decided_at=DATES[1] + "T09:00:00+09:00"))
        E.run(f, Fake(world(2)))
        led = E.read_json(f + "/ledger.json")
        assert not led["trades"] and "장 시작 뒤" in led["events"][0]["what"]
    with tempfile.TemporaryDirectory() as f:
        E.run(f, Fake(world(1)), DATES[0])
        E.write_json(E.order_path(f, DATES[0]), draft(DATES[0], decided_at=DATES[0] + "T21:20:00+09:00"))
        E.run(f, Fake([world(3)[0], world(3)[2]]))       # 가운데 날 자료가 빠짐
        led = E.read_json(f + "/ledger.json")
        assert not led["trades"] and "중간 거래일" in led["events"][0]["what"]


def test_order_check():
    d, acc = world(1)[0], E.new_account()
    assert E.check_order(draft(DATES[0]), acc, d, None) == []
    rest = {"date": DATES[0], "note": "요약", "buy": None}
    assert "쉬지 않고" in E.check_order(rest, acc, d, None)[0]
    assert E.check_order(rest, {**acc, "cash": 499_999}, d, None) == []
    assert E.check_order(rest, {**acc, "halted": True}, d, None) == []
    full = {**acc, "positions": [{"code": c, "qty": 1, "days": 1, "last": 1_000, "entry": 1_000, "alert": False} for c in "BCDEF"]}
    assert E.check_order(rest, full, d, None) == []
    assert "쉬지 않고" in E.check_order({**rest, "sell": [{"code": "B", "why": "x"}]}, full, d, None)[0]
    for key, val in (("why", ""), ("wrong_if", None), ("sources", []), ("amount", 2_000_001), ("amount", "많이"),
                     ("code", "069500"), ("name", "다른 이름")):
        o = copy.deepcopy(draft(DATES[0]))
        o["buy"][key] = val
        assert E.check_order(o, acc, d, None), key
    assert E.check_order(draft("2027-01-01"), acc, d, None)
    assert E.check_order({**draft(DATES[0]), "sell": [{"code": "Z", "why": "x"}]}, acc, d, None)


def test_is_final():
    assert E.is_final({"market_date": "2027-03-02", "generated_at": "2027-03-02 19:13 KST"})
    assert E.is_final({"market_date": "2027-03-02", "generated_at": "2027-03-03 01:00 KST"})
    assert not E.is_final({"market_date": "2027-03-02", "generated_at": "2027-03-02 12:06 KST"})
    assert not E.is_final({"market_date": "2027-03-02", "generated_at": "2027-03-02 19:13 KST", "sample": True})


if __name__ == "__main__":
    tests = [(k, v) for k, v in list(globals().items()) if k.startswith("test_")]
    for k, v in tests:
        v()
        print("통과", k)
    print(f"전체 {len(tests)}개 통과")
