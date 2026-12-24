"""클로드 모의 운용 체결 엔진. 외부 라이브러리 없음.

판단은 하지 않는다. 주문표(orders/날짜.json)를 읽어 다음 거래일 시가로 체결하고,
잔고와 비교 계좌를 계산해 ledger.json, rivals.json에 쓴다. 규칙 설명은 RULES.md.

  python engine.py order 시즌폴더 --data kr-idea폴더 --file 초안.json   주문표 검사 후 시각을 찍어 저장
  python engine.py run   시즌폴더 --data kr-idea폴더 [--start 날짜]      밀린 거래일을 순서대로 계산
"""
import argparse
import hashlib
import importlib.util
import json
import os
import random
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
CONFIG = {
    "start_cash": 10_000_000,
    "max_positions": 5,
    "max_buy": 2_000_000,       # 한 종목에 넣는 돈의 상한
    "stop": 0.05,               # 종가가 산 값보다 이만큼 이상 낮으면 다음 시가에 매도
    "max_hold": 10,             # 산 날이 1일째, 10일째 시가에 매도
    "min_cap_100m": 3000,
    "min_turnover": 3_000_000_000,
    "fee": 0.00015,
    "tax": 0.0020,              # 2026년 세율. 2027년 세율은 시즌 시작 전에 확인
    "slip": 0.001,
    "limit": 0.29,              # 시가가 전일 대비 이 이상 오르면 매수, 내리면 매도 실패
    "pause_dd": 0.10, "pause_days": 5,
    "halt_dd": 0.20,
    "mismatch_pp": 1.5,         # 가격 변화와 등락률이 이만큼 어긋나면 자료 어긋남
    "split_ratio": 0.25,        # 이보다 크게 어긋나면 분할·증자로 보고 수량을 맞춘다
    "missing_days": 5, "missing_cut": 0.10,
    "rivals": 1000,
}
ETF_PREFIXES = ("KODEX", "TIGER", "RISE", "PLUS", "ACE", "SOL", "KIWOOM", "HANARO", "ARIRANG",
                "KOSEF", "KoAct", "TIMEFOLIO", "WON", "BNK", "FOCUS", "KCGI", "히어로즈",
                "마이다스", "에셋플러스")   # kr-idea collect.py와 같은 목록
INDEX_CODE = "069500"           # KODEX 200


class RuleError(ValueError):
    pass


# ---------- 자료 읽기 ----------
def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, obj, indent=1):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent)
        f.write("\n")
    os.replace(tmp, path)


def is_final(raw):
    """마감 뒤에 모은 자료인가. kr-idea ops_log.is_final과 같은 기준."""
    gen, md = str(raw.get("generated_at") or ""), str(raw.get("market_date") or "")
    return bool(md) and not raw.get("sample") and gen[:16] >= f"{md} 15:40"


def make_day(raw):
    stocks = {s["code"]: s for s in raw.get("all_stocks") or [] if s.get("price")}
    return {"date": raw["market_date"], "stocks": stocks,
            "mines": {m.get("code") for m in raw.get("mines") or []},
            "ideas": [s["code"] for s in raw.get("ideas") or []]}


class Data:
    """kr-idea 폴더. history/와 휴장일 달력을 읽기만 한다."""

    def __init__(self, root):
        self.hist = os.path.join(root, "history")
        spec = importlib.util.spec_from_file_location("holidays_kr", os.path.join(root, "holidays_kr.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.closed = set(mod.KRX_CLOSED)

    def dates(self):
        return sorted(f[:10] for f in os.listdir(self.hist) if f.endswith(".json"))

    def day(self, d):
        raw = read_json(os.path.join(self.hist, d + ".json"))
        if not raw or raw.get("market_date") != d or not is_final(raw) or len(raw.get("all_stocks") or []) < 300:
            return None
        return make_day(raw)

    def next_trading_day(self, d):
        x = date.fromisoformat(d)
        while True:
            x += timedelta(days=1)
            if x.weekday() < 5 and x.isoformat() not in self.closed:
                return x.isoformat()


# ---------- 값 계산 ----------
def is_index_product(name):
    n = (name or "").strip()
    return "ETN" in n or n.startswith(tuple(p + " " for p in ETF_PREFIXES))


def prev_close(s, before):
    """오늘 시세와 이어지는 전일 종가. (값, 상태) 상태는 ok, alert(자료 어긋남), split(분할·증자)."""
    if before is None or s.get("change_pct") is None:
        return before or s["price"], "ok"
    implied = s["price"] / (1 + s["change_pct"] / 100)
    if abs((s["price"] / before - 1) * 100 - s["change_pct"]) <= CONFIG["mismatch_pp"]:
        return before, "ok"
    if abs(implied / before - 1) >= CONFIG["split_ratio"]:
        return implied, "split"
    return before, "alert"


def why_not_eligible(day, before, code):
    """그날 자료로 살 수 있는 종목인지. 살 수 있으면 None."""
    s = day["stocks"].get(code)
    if not s:
        return "자료에 없는 종목"
    if is_index_product(s["name"]):
        return "ETF·ETN"
    if (s.get("mktcap_100m") or 0) < CONFIG["min_cap_100m"]:
        return "시총 3,000억 미만"
    if (s.get("volume") or 0) * s["price"] < CONFIG["min_turnover"]:
        return "거래대금 30억 미만"
    if code in day["mines"]:
        return "지뢰 목록 종목"
    b = before["stocks"].get(code) if before else None
    if b and prev_close(s, b["price"])[1] != "ok":
        return "자료가 어긋난 종목"
    return None


def eligible(day, before):
    return sorted(c for c in day["stocks"] if why_not_eligible(day, before, c) is None)


def buy_fill(s, before_price):
    """매수 체결값. 체결할 수 없으면 (None, 이유)."""
    if not s or not s.get("day_open"):
        return None, "시가 없음"
    if s["day_open"] >= prev_close(s, before_price)[0] * (1 + CONFIG["limit"]):
        return None, "시가가 상한가 근처"
    return s["day_open"] * (1 + CONFIG["slip"]), None


def sell_fill(s, before_price):
    if not s or not s.get("day_open"):
        return None, "시가 없음"
    if s["day_open"] <= prev_close(s, before_price)[0] * (1 - CONFIG["limit"]):
        return None, "시가가 하한가 근처"
    return s["day_open"] * (1 - CONFIG["slip"]), None


# ---------- 계좌 ----------
def new_account():
    c = CONFIG["start_cash"]
    return {"cash": c, "positions": [], "pending_sells": {}, "equity": c, "peak": c,
            "pause_ref": c, "pause_left": 0, "halted": False}


def forced_sells(acc):
    """오늘 종가 기준으로 내일 시가에 팔아야 하는 종목."""
    out = {}
    for p in acc["positions"]:
        if p["days"] + 1 >= CONFIG["max_hold"]:
            out[p["code"]] = "보유 기간 끝"
        if not p["alert"] and p["last"] <= p["entry"] * (1 - CONFIG["stop"]):
            out[p["code"]] = "손절"
    return out


def step(acc, prev, day, order):
    """하루를 계산한다. prev는 직전 거래일, order는 prev 저녁에 낸 주문."""
    trades, events = [], []
    order = order or {}
    sells = {**acc["pending_sells"], **{x["code"]: "판단 매도" for x in order.get("sell") or []}, **forced_sells(acc)}

    for p in acc["positions"]:          # 분할·증자면 체결 전에 수량과 산 값을 맞춘다
        s = day["stocks"].get(p["code"])
        p["alert"] = False
        if s:
            base, state = prev_close(s, p["last"])
            if state == "split":
                k = p["last"] / base
                p["qty"], p["entry"], p["last"] = p["qty"] * k, p["entry"] / k, base
                events.append({"code": p["code"], "name": p["name"], "what": "분할·증자로 보고 수량 보정", "ratio": round(k, 4)})
            elif state == "alert":
                p["alert"] = True
                events.append({"code": p["code"], "name": p["name"], "what": "자료 어긋남, 오늘은 손절 판정을 쉼"})

    def close(p, price, why):
        got = p["qty"] * price * (1 - CONFIG["fee"] - CONFIG["tax"])
        acc["cash"] += got
        acc["positions"].remove(p)
        acc["pending_sells"].pop(p["code"], None)
        trades.append({"side": "sell", "code": p["code"], "name": p["name"], "price": round(price, 2),
                       "qty": round(p["qty"], 4), "amount": round(got), "why": why, "bought": p["bought"],
                       "days": p["days"] + 1, "ret_pct": round((got / p["cost"] - 1) * 100, 2), "slot": p["slot"]})

    for p in list(acc["positions"]):
        if p["code"] not in sells:
            continue
        price, no = sell_fill(day["stocks"].get(p["code"]), p["last"])
        if no:
            acc["pending_sells"][p["code"]] = sells[p["code"]]
            events.append({"code": p["code"], "name": p["name"], "what": f"매도 못 함: {no}, 다음 날 다시"})
        else:
            close(p, price, sells[p["code"]])

    b = order.get("buy")
    if b:
        no = None
        if acc["halted"]:
            no = "계좌 -20%로 운용 멈춤"
        elif acc["pause_left"] > 0:
            no = "계좌 -10%로 매수 쉬는 중"
        elif any(p["code"] == b["code"] for p in acc["positions"]):
            no = "이미 들고 있는 종목"
        elif len(acc["positions"]) >= CONFIG["max_positions"]:
            no = "보유 종목이 5개"
        else:
            before = prev["stocks"].get(b["code"])
            price, no = buy_fill(day["stocks"].get(b["code"]), before and before["price"])
        if not no:
            unit = price * (1 + CONFIG["fee"])
            qty = int(min(b["amount"], CONFIG["max_buy"], acc["cash"]) // unit)
            if qty < 1:
                no = "한 주도 살 수 없는 금액"
        if no:
            events.append({"code": b["code"], "name": b.get("name", ""), "what": f"매수 취소: {no}"})
        else:
            cost = qty * unit
            acc["cash"] -= cost
            name = day["stocks"][b["code"]]["name"]
            slot = f"{day['date']}:{b['code']}"
            acc["positions"].append({"code": b["code"], "name": name, "qty": qty, "entry": price, "cost": cost,
                                     "bought": day["date"], "days": 0, "last": price, "missing": 0,
                                     "alert": False, "slot": slot})
            trades.append({"side": "buy", "code": b["code"], "name": name, "price": round(price, 2),
                           "qty": qty, "amount": round(cost), "slot": slot})

    for p in list(acc["positions"]):    # 종가로 평가
        p["days"] += 1
        s = day["stocks"].get(p["code"])
        if s:
            p["last"], p["missing"] = s["price"], 0
        else:
            p["missing"] += 1
            events.append({"code": p["code"], "name": p["name"], "what": f"자료에 없음 {p['missing']}일째"})
            if p["missing"] >= CONFIG["missing_days"]:
                p["days"] -= 1
                close(p, p["last"] * (1 - CONFIG["missing_cut"]), "자료에서 사라져 10% 깎아 정리")

    acc["equity"] = acc["cash"] + sum(p["qty"] * p["last"] for p in acc["positions"])
    acc["peak"] = max(acc["peak"], acc["equity"])
    acc["pause_ref"] = max(acc["pause_ref"], acc["equity"])
    if acc["pause_left"] > 0:
        acc["pause_left"] -= 1
        if acc["pause_left"] == 0:
            acc["pause_ref"] = acc["equity"]    # 쉬고 나면 그때 잔고부터 다시 잰다
    elif acc["equity"] <= acc["pause_ref"] * (1 - CONFIG["pause_dd"]):
        acc["pause_left"] = CONFIG["pause_days"]
        events.append({"what": "계좌 -10%, 5거래일 매수 쉼"})
    if not acc["halted"] and acc["equity"] <= acc["peak"] * (1 - CONFIG["halt_dd"]):
        acc["halted"] = True
        events.append({"what": "계좌 -20%, 운용 멈춤. 소유자에게 보고"})
    return trades, events


# ---------- 비교 계좌 ----------
def five_order(acc, prev, before):
    """오늘의 5선 계좌의 주문: 5선 위에서부터 아직 없는 첫 종목."""
    held = {p["code"] for p in acc["positions"]}
    for c in prev["ideas"]:
        if c not in held and why_not_eligible(prev, before, c) is None:
            return {"buy": {"code": c, "amount": CONFIG["max_buy"]}}
    return None


def new_rivals():
    n = CONFIG["rivals"]
    return {"pnl": [0.0] * n, "slots": {}}


def step_rivals(riv, prev, before, day, trades, seed):
    """무작위 계좌: 클로드가 산 날 같은 금액으로 무작위 종목을 사고, 클로드가 판 날 같이 판다."""
    sold = {t["slot"] for t in trades if t["side"] == "sell"}
    buys = [t for t in trades if t["side"] == "buy"]
    cache = {}

    def move(code):                     # (시가까지 배율, 종가까지 배율)
        if code not in cache:
            s, b = day["stocks"].get(code), prev["stocks"].get(code)
            if not s or not b:
                cache[code] = (1.0, 1.0)
            else:
                base = prev_close(s, b["price"])[0]
                cache[code] = ((s.get("day_open") or s["price"]) / base, s["price"] / base)
        return cache[code]

    for slot, x in list(riv["slots"].items()):
        out = slot in sold
        for i, c in enumerate(x["codes"]):
            x["value"][i] *= move(c)[0 if out else 1]
        if out:
            k = (1 - CONFIG["slip"]) * (1 - CONFIG["fee"] - CONFIG["tax"])
            for i, v in enumerate(x["value"]):
                riv["pnl"][i] += v * k - x["amount"]
            del riv["slots"][slot]
    for t in buys:
        pool = [c for c in eligible(prev, before)
                if buy_fill(day["stocks"].get(c), prev["stocks"][c]["price"])[1] is None]
        rng = random.Random(f"{seed}:{t['slot']}")
        codes, value = [], []
        for i in range(len(riv["pnl"])):
            held = {x["codes"][i] for x in riv["slots"].values()}
            c = rng.choice(pool)
            while c in held:
                c = rng.choice(pool)
            s = day["stocks"][c]
            codes.append(c)
            value.append(t["amount"] / (1 + CONFIG["fee"]) / (1 + CONFIG["slip"]) * s["price"] / s["day_open"])
        riv["slots"][t["slot"]] = {"amount": t["amount"], "codes": codes, "value": value}
    for x in riv["slots"].values():
        x["value"] = [round(v, 1) for v in x["value"]]
    riv["pnl"] = [round(v, 1) for v in riv["pnl"]]


def rival_equity(riv):
    out = []
    for i, p in enumerate(riv["pnl"]):
        out.append(CONFIG["start_cash"] + p + sum(x["value"][i] - x["amount"] for x in riv["slots"].values()))
    return out


def rival_summary(riv, mine):
    v = sorted(rival_equity(riv))
    n = len(v)
    better = sum(x > mine for x in v) + sum(x == mine for x in v) / 2
    return {"p5": round(v[int(n * .05)]), "p50": round(v[n // 2]), "p95": round(v[min(n - 1, int(n * .95))]),
            "top_pct": round(better / n * 100, 1)}


def step_index(idx, prev, day):
    """KODEX 200을 첫날 시가에 사서 그대로 둔다."""
    s, b = day["stocks"].get(INDEX_CODE), prev["stocks"].get(INDEX_CODE)
    if not s:
        return
    if idx["value"] is None:
        if s.get("day_open"):
            idx["value"] = CONFIG["start_cash"] / (1 + CONFIG["fee"]) / (1 + CONFIG["slip"]) * s["price"] / s["day_open"]
            idx["last"] = s["price"]
    else:
        idx["value"] *= s["price"] / prev_close(s, idx["last"])[0]
        idx["last"] = s["price"]


# ---------- 주문표 ----------
def check_order(order, acc, day, before):
    """주문표 검사. 문제 목록을 돌려준다 (비면 통과)."""
    bad = []
    if order.get("date") != day["date"]:
        bad.append(f"날짜가 마지막 거래일({day['date']})과 다름")
    if not str(order.get("note") or "").strip():
        bad.append("오늘 판단 요약(note)이 없음")
    held = {p["code"] for p in acc["positions"]}
    sells = order.get("sell") or []
    for x in sells:
        if x.get("code") not in held:
            bad.append(f"매도 {x.get('code')}: 들고 있지 않은 종목")
        if not str(x.get("why") or "").strip():
            bad.append(f"매도 {x.get('code')}: 이유가 없음")
    b = order.get("buy")
    if b is not None:
        if not isinstance(b, dict):
            return bad + ["매수는 하루 한 종목만"]
        code = b.get("code")
        for k, label in (("why", "산 이유"), ("wrong_if", "틀렸다고 볼 조건"), ("sources", "참고한 출처")):
            if not b.get(k) or not str(b[k]).strip():
                bad.append(f"매수: {label}({k})이 없음")
        no = why_not_eligible(day, before, code)
        if no:
            bad.append(f"매수 {code}: {no}")
        elif b.get("name") != day["stocks"][code]["name"]:
            bad.append(f"매수 {code}: 이름이 자료({day['stocks'][code]['name']})와 다름")
        amt = b.get("amount")
        if isinstance(amt, bool) or not isinstance(amt, (int, float)) or not 0 < amt <= CONFIG["max_buy"]:
            bad.append("매수 금액은 0원보다 크고 200만 원 이하")
        if code in held:
            bad.append("이미 들고 있는 종목")
        leaving = ({x.get("code") for x in sells} | set(forced_sells(acc)) | set(acc["pending_sells"])) & held
        if len(held - leaving) >= CONFIG["max_positions"]:
            bad.append("보유 종목이 5개")
        if acc["halted"]:
            bad.append("계좌 -20%로 운용 멈춤")
        elif acc["pause_left"] > 0:
            bad.append("계좌 -10%로 매수 쉬는 중")
    return bad


def order_path(folder, d):
    return os.path.join(folder, "orders", d + ".json")


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read().replace(b"\r\n", b"\n")).hexdigest()


def load_order(folder, d, fill_day):
    """d 저녁 주문표. 장 시작 뒤에 적힌 것은 무효. (주문, 해시, 무효 이유)"""
    path = order_path(folder, d)
    if not os.path.exists(path):
        return None, None, None
    o = read_json(path)
    try:
        at = datetime.fromisoformat(o["decided_at"])
        late = at >= datetime.fromisoformat(fill_day + "T09:00:00+09:00")
    except (KeyError, TypeError, ValueError):
        return None, digest(path), "주문 시각을 읽을 수 없음"
    return (None, digest(path), "장 시작 뒤에 적힌 주문") if late else (o, digest(path), None)


# ---------- 실행 ----------
def run(folder, data, start=None):
    """밀린 거래일을 순서대로 계산한다. 새로 계산한 날짜 목록을 돌려준다."""
    lp, rp = os.path.join(folder, "ledger.json"), os.path.join(folder, "rivals.json")
    led, riv = read_json(lp), read_json(rp)
    if led is None:
        if not start or data.day(start) is None:
            raise RuleError("시작일의 마감 자료가 없음")
        c = CONFIG["start_cash"]
        led = {"start": start, "last": start, "before": None, "config": dict(CONFIG), "claude": new_account(),
               "five": new_account(), "index": {"value": None, "last": None},
               "curve": [{"d": start, "claude": c, "five": c, "index": c, "p5": c, "p50": c, "p95": c, "top_pct": 50.0}],
               "trades": [], "events": [], "orders": {}}
        riv = new_rivals()
        write_json(lp, led)
        write_json(rp, riv, indent=None)
    if led["config"] != CONFIG:
        raise RuleError("시즌 도중 규칙 숫자가 바뀜")
    for d, h in led["orders"].items():
        p = order_path(folder, d)
        if not os.path.exists(p) or digest(p) != h:
            raise RuleError(f"이미 체결에 쓴 주문표가 바뀜: {d}")
    done = []
    prev = data.day(led["last"])
    if prev is None:
        raise RuleError(f"직전 거래일 자료가 없음: {led['last']}")
    before = data.day(led["before"]) if led["before"] else None
    for d in (x for x in data.dates() if x > led["last"]):
        day = data.day(d)
        if day is None:
            continue
        gap = data.next_trading_day(prev["date"]) != d
        order, h, bad = load_order(folder, prev["date"], data.next_trading_day(prev["date"]))
        events = []
        if h:
            led["orders"][prev["date"]] = h
        if bad:
            events.append({"what": f"주문 무효: {bad}"})
        if order:
            probs = check_order(order, led["claude"], prev, before)
            if probs:
                events.append({"what": "주문 거절: " + ", ".join(probs)})
                order = None
        five = five_order(led["five"], prev, before)
        if gap:                         # 중간 거래일 자료가 빠졌으면 다음 날 시가를 모르니 사지 않는다
            events.append({"what": "중간 거래일 자료가 없어 매수 취소"})
            order = order and {**order, "buy": None}
            five = None
        trades, ev = step(led["claude"], prev, day, order)
        step(led["five"], prev, day, five)
        step_rivals(riv, prev, before, day, trades, led["start"])
        step_index(led["index"], prev, day)
        eq = led["claude"]["equity"]
        led["curve"].append({"d": d, "claude": round(eq), "five": round(led["five"]["equity"]),
                             "index": round(led["index"]["value"] or CONFIG["start_cash"]), **rival_summary(riv, eq)})
        led["trades"] += [{"d": d, **t} for t in trades]
        led["events"] += [{"d": d, **e} for e in events + ev]
        led["before"], led["last"] = prev["date"], d
        before, prev = prev, day
        done.append(d)
    if done:
        write_json(rp, riv, indent=None)
        write_json(lp, led)
    return done


def save_order(folder, data, draft, now=None):
    led = read_json(os.path.join(folder, "ledger.json"))
    if led is None:
        raise RuleError("먼저 run으로 시즌을 시작해야 함")
    now = now or datetime.now(KST)
    day = data.day(led["last"])
    bad = check_order(draft, led["claude"], day, data.day(led["before"]) if led["before"] else None)
    if now >= datetime.fromisoformat(data.next_trading_day(led["last"]) + "T09:00:00+09:00"):
        bad.append("다음 거래일 장이 이미 시작됨")
    if os.path.exists(order_path(folder, led["last"])):
        bad.append("그날 주문표가 이미 있음 (고치지 않는다)")
    if bad:
        raise RuleError(" / ".join(bad))
    write_json(order_path(folder, led["last"]), {**draft, "decided_at": now.isoformat(timespec="seconds")})
    return order_path(folder, led["last"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "order"])
    ap.add_argument("folder")
    ap.add_argument("--data", required=True)
    ap.add_argument("--start")
    ap.add_argument("--file")
    a = ap.parse_args()
    data = Data(a.data)
    try:
        if a.cmd == "order":
            print("저장:", save_order(a.folder, data, read_json(a.file) or {}))
        else:
            done = run(a.folder, data, a.start)
            led = read_json(os.path.join(a.folder, "ledger.json"))
            print("계산한 날:", ", ".join(done) or "없음")
            print("마지막:", json.dumps(led["curve"][-1], ensure_ascii=False))
            for e in led["events"]:
                if e["d"] in done:
                    print("알림:", json.dumps(e, ensure_ascii=False))
    except RuleError as e:
        raise SystemExit(f"거절: {e}")


if __name__ == "__main__":
    main()
