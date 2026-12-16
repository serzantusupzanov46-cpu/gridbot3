import base64, hashlib, hmac, json, os, ssl, threading, uuid
from datetime import datetime, timezone
from decimal import Decimal as D, ROUND_DOWN
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import certifi
from kivy.app import App
from kivy.clock import Clock
from kivy.core.window import Window
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.togglebutton import ToggleButton

CTX = ssl.create_default_context(cafile=certifi.where())


def floor(x, step):
    return (x / step).to_integral_value(ROUND_DOWN) * step


class OKX:
    def __init__(self, key, secret, phrase, demo):
        self.key, self.secret, self.phrase, self.demo = key, secret, phrase, demo

    def call(self, method, path, body=None):
        data = json.dumps(body) if body else ""
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        mac = hmac.new(self.secret.encode(), (ts + method + path + data).encode(), hashlib.sha256)
        headers = {
            "OK-ACCESS-KEY": self.key,
            "OK-ACCESS-SIGN": base64.b64encode(mac.digest()).decode(),
            "OK-ACCESS-TIMESTAMP": ts,
            "OK-ACCESS-PASSPHRASE": self.phrase,
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        }
        if self.demo:
            headers["x-simulated-trading"] = "1"
        req = Request("https://www.okx.com" + path, data.encode() or None, headers, method=method)
        try:
            with urlopen(req, timeout=15, context=CTX) as r:
                return json.load(r)
        except HTTPError as e:
            return json.loads(e.read())


class Bot:
    def __init__(self, api, cfg, path, log):
        self.api, self.path, self.log = api, path, log
        self.stop = threading.Event()
        if os.path.exists(path):
            with open(path) as f:
                saved = json.load(f)
            self.cfg, self.slots = saved["cfg"], saved["slots"]
        else:
            self.cfg = cfg
            self.slots = [{"side": "buy", "cid": None, "sz": None} for _ in range(cfg["n"])]

    def save(self):
        with open(self.path + ".tmp", "w") as f:
            json.dump({"cfg": self.cfg, "slots": self.slots}, f)
        os.replace(self.path + ".tmp", self.path)

    def setup(self):
        c = self.cfg
        r = self.api.call("GET", "/api/v5/account/balance")
        if r.get("code") != "0":
            raise ValueError(r.get("msg"))
        info = self.api.call("GET", f"/api/v5/public/instruments?instType=SPOT&instId={c['pair']}").get("data")
        if not info:
            raise ValueError("мұндай жұп жоқ")
        tick, self.lot, self.mn = (D(info[0][k]) for k in ("tickSz", "lotSz", "minSz"))
        low, high, n = D(c["low"]), D(c["high"]), c["n"]
        if not 0 < low < high or n < 2 or (high - low) / n / high < D("0.003"):
            raise ValueError("аралық қате немесе тор тым тығыз (қадам > 0.3% болсын)")
        if floor(D(c["usdt"]) / high, self.lot) < self.mn:
            raise ValueError("бір ордерге USDT тым аз")
        self.px = [floor(low + (high - low) * i / n, tick) for i in range(n + 1)]

    def step(self, i, price):
        s, pair = self.slots[i], self.cfg["pair"]
        buy = s["side"] == "buy"
        p = self.px[i if buy else i + 1]
        if not s["cid"]:
            if buy and price <= p:
                return
            sz = floor(D(self.cfg["usdt"]) / p, self.lot) if buy else D(s["sz"])
            s["cid"] = "g" + uuid.uuid4().hex[:30]
            self.save()  # id is stored before sending, so no duplicate orders
            r = self.api.call("POST", "/api/v5/trade/order", {
                "instId": pair, "tdMode": "cash", "side": s["side"], "ordType": "limit",
                "px": f"{p:f}", "sz": f"{sz:f}", "clOrdId": s["cid"]})
            if r.get("code") == "0":
                self.log(f"{s['side'].upper()} {sz:f} @ {p:f}")
            else:
                s["cid"] = None
                err = (r.get("data") or [r])[0]
                self.log(f"Қате: {err.get('sMsg') or err.get('msg')}")
            return
        r = self.api.call("GET", f"/api/v5/trade/order?instId={pair}&clOrdId={s['cid']}")
        if r.get("code") == "51603":  # order never reached the exchange
            s["cid"] = None
        if r.get("code") != "0":
            return
        o = r["data"][0]
        if o["state"] not in ("filled", "canceled"):
            return
        filled = D(o["accFillSz"] or "0")
        if buy:
            if o.get("feeCcy") == pair.split("-")[0]:
                filled += D(o.get("fee") or "0")  # fee is negative
            left = floor(filled, self.lot)
            s["side"] = "sell" if left >= self.mn else "buy"
        else:
            left = D(s["sz"]) - filled
            s["side"] = "sell" if left >= self.mn else "buy"
        s["sz"], s["cid"] = f"{left:f}", None

    def cancel(self):
        ok = True
        for s in self.slots:
            if s["cid"]:
                r = self.api.call("POST", "/api/v5/trade/cancel-order",
                                  {"instId": self.cfg["pair"], "clOrdId": s["cid"]})
                code = (r.get("data") or [{}])[0].get("sCode")
                ok = ok and code in ("0", "51400", "51603")
        if ok:
            if os.path.exists(self.path):
                os.remove(self.path)
            self.log("Тоқтады, ордерлер жойылды. Алынған монеталар шотта қалды.")
        else:
            self.log("Кейбір ордер жойылмады: биржадан тексеріңіз")

    def run(self):
        try:
            self.setup()
            self.log(f"Іске қосылды: {self.cfg['pair']}")
            while not self.stop.is_set():
                try:
                    t = self.api.call("GET", f"/api/v5/market/ticker?instId={self.cfg['pair']}")
                    price = D(t["data"][0]["last"])
                    for i in range(len(self.slots)):
                        if self.stop.is_set():
                            break
                        self.step(i, price)
                    self.save()
                except Exception as e:
                    self.log(f"Қате: {e}")
                self.stop.wait(10)
            self.cancel()
        except Exception as e:
            self.log(f"Қате: {e}")


class GridApp(App):
    def build(self):
        Window.softinput_mode = "below_target"
        self.bot = self.thread = self.confirmed = None
        root = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(5))
        hints = ["API Key", "Secret Key", "Passphrase", "Жұп (мыс. BTC-USDT)",
                 "Төменгі баға", "Жоғарғы баға", "Тор саны", "Бір ордерге USDT"]
        self.fields = [TextInput(hint_text=h, multiline=False, password=i < 3,
                                 size_hint_y=None, height=dp(40)) for i, h in enumerate(hints)]
        for w in self.fields:
            root.add_widget(w)
        self.real = ToggleButton(text="РЕЖИМ: DEMO", size_hint_y=None, height=dp(44))
        self.real.bind(state=lambda w, s: setattr(
            w, "text", "РЕЖИМ: НАҚТЫ АҚША" if s == "down" else "РЕЖИМ: DEMO"))
        root.add_widget(self.real)
        for text, fn in (("START", self.start), ("STOP", self.halt)):
            b = Button(text=text, size_hint_y=None, height=dp(44))
            b.bind(on_release=fn)
            root.add_widget(b)
        self.out = Label(halign="left", valign="top")
        self.out.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self.out)
        return root

    def log(self, msg):
        Clock.schedule_once(lambda dt: setattr(self.out, "text", (msg + "\n" + self.out.text)[:2000]))

    def start(self, *_):
        if self.thread and self.thread.is_alive():
            return
        real = self.real.state == "down"
        try:
            key, secret, phrase, pair, low, high, n, usdt = [w.text.strip() for w in self.fields]
            path = os.path.join(self.user_data_dir, "real.json" if real else "demo.json")
            cfg = None
            if not os.path.exists(path):
                cfg = dict(pair=pair.upper(), low=low, high=high, n=int(n), usdt=usdt)
            self.bot = Bot(OKX(key, secret, phrase, not real), cfg, path, self.log)
            c = self.bot.cfg
            if real and self.confirmed != c:
                self.confirmed = c
                return self.log(f"{c['pair']}: шамамен {c['n'] * D(c['usdt'])} USDT НАҚТЫ ақша. "
                                "Растау үшін START тағы басыңыз.")
        except Exception:
            return self.log("Барлық өрісті дұрыс толтырыңыз")
        self.thread = threading.Thread(target=self.bot.run, daemon=True)
        self.thread.start()

    def halt(self, *_):
        if self.thread and self.thread.is_alive():
            self.bot.stop.set()
            self.log("Тоқтатылуда...")
        else:
            self.log("Бот қосулы емес. Ордерді жою үшін: START, содан кейін STOP")

    def on_pause(self):
        return True


GridApp().run()
