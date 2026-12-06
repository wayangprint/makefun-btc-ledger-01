#!/usr/bin/env python3
"""BTC Ledger bot -- "satu aset terkuat, masuk terkonfirmasi, keluar lebar".

Protokol agent-fun/btc-ledger/v1: satu baris JSON candle masuk per baris
stdin, satu baris JSON keputusan keluar per baris masuk, exit bersih saat
stdin tutup. Python 3 stdlib saja (json, math, sys); tanpa network, file,
random, atau waktu. Semua uang dihitung exact-integer dalam pBTC
(1 BTC = 10^12 pBTC); kuantitas dalam 10^-12 unit aset.

Strategi (lihat STRATEGY.md): ledger internal meniru RULES.txt persis --
pending order di-fill di open baris berikutnya untuk aset itu (fee 0,3%),
hangus bila baris berikutnya lompat > 1 step. Masuk hanya bila tren
terkonfirmasi dua horizon (log-return 48-step > 0, 12-step > +0,5%,
close > rata-rata 24-step), satu aset saja (return 48-step tertinggi),
beli 100%. Keluar bila close jatuh >= 4% dari peak sejak masuk, atau
return 48-step negatif bersamaan 12-step < -1%. Breaker ekuitas -4%
menjual semua. Re-entry butuh konfirmasi segar + jeda 8 step. Tunai
(BTC) adalah default; tidak pernah buy/sell setelah step ke-284.
"""

import json
import math
import sys

ASSETS = ("ETH", "SOL", "RAY")
STEP_MS = 900000
SCALE = 10 ** 12
START_BALANCE = SCALE
FEE_NUM = 9970
FEE_DEN = 10000
LAST_TRADE_STEP = 284
WARMUP = 48          # butuh 48 close sebelum return 48-step terdefinisi
ENTRY_R12 = 0.005    # log-return 12-step minimum untuk masuk
EXIT_R12 = -0.01     # log-return 12-step pemicu keluar (bersama r48 < 0)
REENTRY_R12 = 0.01   # log-return 12-step minimum untuk masuk kembali
REENTRY_GAP = 8      # jeda step minimum sejak exit terakhir
STOP_PCT = 4         # persen: stop peak-close dan breaker ekuitas


def _log_return(new, old):
    return math.log(new / old)


class Signals:
    """Sinyal per aset dari closes pBTC yang dicatat sendiri."""

    def __init__(self):
        self.closes = {a: [] for a in ASSETS}

    def record(self, asset, close):
        self.closes[asset].append(close)

    def ready(self, asset):
        return len(self.closes[asset]) > WARMUP

    def r48(self, asset):
        hist = self.closes[asset]
        return _log_return(hist[-1], hist[-1 - WARMUP])

    def r12(self, asset):
        hist = self.closes[asset]
        return _log_return(hist[-1], hist[-13])

    def above_mean24(self, asset):
        hist = self.closes[asset]
        last24 = hist[-24:]
        return hist[-1] * 24 > sum(last24)

    def is_new_high48(self, asset):
        hist = self.closes[asset]
        return hist[-1] > max(hist[-1 - WARMUP:-1])

    def entry_eligible(self, asset, reentry):
        """Lolos filter masuk; reentry=True menambah syarat konfirmasi segar."""
        if not self.ready(asset):
            return False
        if not (self.r48(asset) > 0.0 and self.r12(asset) > ENTRY_R12):
            return False
        if not self.above_mean24(asset):
            return False
        if reentry:
            if not (self.r12(asset) > REENTRY_R12 and self.is_new_high48(asset)):
                return False
        return True


class Ledger:
    """Saldo, posisi, pending order, ekuitas -- exact-integer (pBTC)."""

    def __init__(self):
        self.balance = START_BALANCE
        self.pos = {a: 0 for a in ASSETS}
        self.pending = {a: None for a in ASSETS}
        self.last_close = {a: None for a in ASSETS}

    def equity(self):
        total = self.balance
        for a in ASSETS:
            if self.pos[a] and self.last_close[a] is not None:
                total += (self.pos[a] * self.last_close[a]) // SCALE
        return total

    def held_asset(self):
        for a in ASSETS:
            if self.pos[a]:
                return a
        return None

    def reserved_buys(self, exclude=None):
        reserved = 0
        for a in ASSETS:
            p = self.pending[a]
            if p is not None and p["kind"] == "buy" and a != exclude:
                reserved += p["spend"]
        return reserved

    def fill(self, asset, t, open_price):
        """Fill pending order aset ini bila baris ini tepat satu step sesudah
        keputusan; hanguskan bila sudah melompat lebih dari satu step."""
        pending = self.pending[asset]
        if pending is None:
            return
        if t > pending["t"] + STEP_MS:
            self.pending[asset] = None
            return
        if t != pending["t"] + STEP_MS:
            return
        if pending["kind"] == "buy":
            qty = ((pending["spend"] * FEE_NUM // FEE_DEN) * SCALE) // open_price
            if qty > 0:
                self.pos[asset] += qty
                self.balance -= pending["spend"]
        else:
            qty = pending["qty"]
            proceeds = (((qty * open_price) // SCALE) * FEE_NUM) // FEE_DEN
            self.balance += proceeds
            self.pos[asset] -= qty
        self.pending[asset] = None

    def plan_buy(self, asset, t, equity):
        spend = equity  # pct selalu 100 dalam desain ini
        if spend > self.balance - self.reserved_buys(exclude=asset):
            return None
        if spend <= 0:
            return None
        self.pending[asset] = {"kind": "buy", "spend": spend, "t": t}
        return {"action": "buy", "pct": 100}

    def plan_sell(self, asset, t, equity):
        close = self.last_close[asset]
        amount = (equity * SCALE) // close  # qty untuk 100% holdings
        qty = min(amount, self.pos[asset])
        if qty <= 0:
            return None
        self.pending[asset] = {"kind": "sell", "qty": qty, "t": t}
        return {"action": "sell", "pct": 100}


class Bot:
    """Satu bot, satu run: ledger + sinyal + breaker + re-entry."""

    def __init__(self):
        self.ledger = Ledger()
        self.signals = Signals()
        self.lines = 0
        self.peak_equity = START_BALANCE
        self.peak_equity_trade = None
        self.peak_close = {a: 0 for a in ASSETS}
        self.exit_step = None
        self.breaker_armed = False

    @property
    def step(self):
        return self.lines // 3

    def _update_peaks(self, asset, close):
        if self.ledger.pos[asset]:
            if close > self.peak_close[asset]:
                self.peak_close[asset] = close
        else:
            self.peak_close[asset] = 0

    def _exit_triggered(self, asset, equity):
        close = self.ledger.last_close[asset]
        # Breaker memakai peak ekuitas SEJAK MASUK posisi ini, bukan
        # peak all-time: peak global membuat bot tak bisa lagi memegang
        # posisi apa pun setelah sekali turun 4% (setiap re-entry
        # langsung dijual lagi di step berikutnya).
        trade_peak = self.peak_equity_trade
        if trade_peak is not None and equity * 100 <= trade_peak * (100 - STOP_PCT):
            return True
        if self.breaker_armed:
            return True
        if close * 100 <= self.peak_close[asset] * (100 - STOP_PCT):
            return True
        # Pemicu r48<0 & r12<-0,01 DIHAPUS (ronde 2): di window practice ia
        # memicu exit pada pullback noise (mis. ETH step 66: r48 -0,0117,
        # r12 -0,0122) padahal tren besar masih naik -- setiap exit
        # menghabiskan ~1-2% + fee, sementara buy&hold menahan pullback
        # itu dan menang. Keluar kini hanya via stop peak-close / breaker.
        return False

    def _best_entry(self):
        """Aset eligible dengan return 48-step tertinggi (urutan ETH/SOL/RAY
        memecah seri); None bila tidak ada yang lolos filter."""
        reentry = self.exit_step is not None
        best = None
        best_r48 = None
        for a in ASSETS:
            if not self.signals.entry_eligible(a, reentry):
                continue
            r48 = self.signals.r48(a)
            if best_r48 is None or r48 > best_r48:
                best = a
                best_r48 = r48
        return best

    def decide(self, asset, t, open_price, close):
        ledger = self.ledger
        ledger.fill(asset, t, open_price)
        self.signals.record(asset, close)
        ledger.last_close[asset] = close
        self._update_peaks(asset, close)

        equity = ledger.equity()
        if equity > self.peak_equity:
            self.peak_equity = equity
        held_now = ledger.held_asset()
        if held_now is not None:
            if self.peak_equity_trade is None:
                self.peak_equity_trade = equity
            elif equity > self.peak_equity_trade:
                self.peak_equity_trade = equity
        else:
            self.peak_equity_trade = None

        step = self.step
        if step > LAST_TRADE_STEP:
            return {"action": "hold"}
        if ledger.pending[asset] is not None:
            return {"action": "hold"}

        held = ledger.held_asset()
        if held is not None:
            if asset != held:
                if (self.peak_equity_trade is not None
                        and equity * 100 <= self.peak_equity_trade * (100 - STOP_PCT)):
                    self.breaker_armed = True
                return {"action": "hold"}
            if self._exit_triggered(asset, equity):
                answer = ledger.plan_sell(asset, t, equity)
                if answer is not None:
                    self.exit_step = step
                    self.breaker_armed = False
                    return answer
            return {"action": "hold"}

        # Tidak memegang apa pun: hanya masuk bila aset ini yang terbaik.
        if ledger.pending[asset] is not None:
            return {"action": "hold"}
        if any(ledger.pending[a] is not None for a in ASSETS):
            return {"action": "hold"}
        if self.exit_step is not None and step - self.exit_step < REENTRY_GAP:
            return {"action": "hold"}
        if self._best_entry() != asset:
            return {"action": "hold"}
        answer = ledger.plan_buy(asset, t, equity)
        return answer if answer is not None else {"action": "hold"}


def main():
    bot = Bot()
    out = sys.stdout
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        line = json.loads(raw)
        asset = line["asset"]
        answer = bot.decide(
            asset,
            int(line["t"]),
            int(line["open"]),
            int(line["close"]),
        )
        bot.lines += 1
        out.write(json.dumps(answer, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
