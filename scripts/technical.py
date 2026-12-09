"""技術指標：均線、K 線顏色與連續紅／黑 K、黃金／死亡交叉、KD、MACD、RSI、布林通道、N 日高點

給 reliability.py（進場條件）與 portfolio.py（出場條件）用。全部用還原價
（開高低 ＝ 原始價 × 當天的還原因子），依有交易的日子計算，第 p 天的值只用到第 p 天（含）以前的資料。
只用標準函式庫。

- 紅 K：收盤 > 開盤；黑 K：收盤 < 開盤（台股習慣紅漲綠跌，這裡的紅黑指 K 棒顏色，不是漲跌）
- KD：9 日 RSV，K ＝ 2/3 前一天 K ＋ 1/3 RSV，D ＝ 2/3 前一天 D ＋ 1/3 K，起始 50
- MACD：EMA12 − EMA26 ＝ DIF，DIF 的 EMA9 ＝ DEA（訊號線），柱狀體 ＝ DIF − DEA；前 34 天不算
- 布林通道：20 日均線 ± 2 個標準差（母體標準差）
"""
import math

MAS = (5, 10, 20, 60)

# 出場旗標（跟 reliability.price_rows 的漲跌停旗標共用一個整數，從 32 開始）
BELOW_MA5, BELOW_MA10, BELOW_MA60 = 32, 64, 128
DEATH_5_20, BLACK2, BLACK3, KD_DEATH, MACD_DOWN = 256, 512, 1024, 2048, 4096


def sma(x, n):
    """簡單移動平均（不滿 n 天為 None）"""
    out, acc = [None] * len(x), 0.0
    for i, v in enumerate(x):
        acc += v
        if i >= n:
            acc -= x[i - n]
        if i >= n - 1:
            out[i] = acc / n
    return out


def ema(x, n, start=0):
    """指數移動平均，從第 start 個值起算（之前為 None）"""
    out, a, cur = [None] * len(x), 2 / (n + 1), None
    for i in range(start, len(x)):
        if x[i] is None:
            continue
        cur = x[i] if cur is None else cur + a * (x[i] - cur)
        out[i] = cur
    return out


def runs(flags):
    """連續為真的天數"""
    out, n = [], 0
    for f in flags:
        n = n + 1 if f else 0
        out.append(n)
    return out


def tech(s):
    """股票 s 每個有交易日子（s.traded 的順序）的指標，算一次存在 s.tech 上"""
    if getattr(s, "tech", None) is not None:
        return s.tech
    c = s.ac
    o, h, lo = [], [], []
    for k, ck in zip(s.traded, c):
        f = ck / s.c[k] if s.c[k] else 1.0
        o.append(s.o[k] * f if s.o[k] else ck)
        h.append(s.h[k] * f if s.h[k] else ck)
        lo.append(s.l[k] * f if s.l[k] else ck)
    n = len(c)
    t = {"o": o, "h": h, "l": lo}
    for m in MAS:
        t[f"ma{m}"] = sma(c, m)
    t["red_run"] = runs([c[i] > o[i] for i in range(n)])
    t["black_run"] = runs([c[i] < o[i] for i in range(n)])
    t["up_run"] = runs([i > 0 and c[i] > c[i - 1] for i in range(n)])
    t["down_run"] = runs([i > 0 and c[i] < c[i - 1] for i in range(n)])

    # KD（9 日）
    k_, d_ = [None] * n, [None] * n
    kk = dd = 50.0
    for i in range(n):
        if i < 8:
            continue
        hi, low = max(h[i - 8:i + 1]), min(lo[i - 8:i + 1])
        rsv = (c[i] - low) / (hi - low) * 100 if hi > low else 50.0
        kk = kk * 2 / 3 + rsv / 3
        dd = dd * 2 / 3 + kk / 3
        k_[i], d_[i] = kk, dd
    t["k"], t["d"] = k_, d_

    # MACD（12, 26, 9）
    e12, e26 = ema(c, 12), ema(c, 26)
    dif = [None if i < 25 else e12[i] - e26[i] for i in range(n)]
    dea = ema(dif, 9, 25)
    t["hist"] = [None if i < 33 or dea[i] is None else dif[i] - dea[i] for i in range(n)]

    # 布林通道（20 日、2 個標準差）
    up, dn = [None] * n, [None] * n
    for i in range(19, n):
        w = c[i - 19:i + 1]
        mid = t["ma20"][i]
        sd = math.sqrt(sum((x - mid) ** 2 for x in w) / 20)
        up[i], dn[i] = mid + 2 * sd, mid - 2 * sd
    t["boll_up"], t["boll_dn"] = up, dn

    # 前 20 天（不含當天）的最高價
    t["hi20"] = [max(h[i - 20:i]) if i >= 20 else None for i in range(n)]
    s.tech = t
    return t


def _cross_up(a, b, p):
    """第 p 天 a 從 b 下方（或相等）穿越到上方"""
    return p >= 1 and None not in (a[p], b[p], a[p - 1], b[p - 1]) and a[p] > b[p] and a[p - 1] <= b[p - 1]


def _cross_dn(a, b, p):
    return p >= 1 and None not in (a[p], b[p], a[p - 1], b[p - 1]) and a[p] < b[p] and a[p - 1] >= b[p - 1]


def entry_feats(s, p):
    """第 p 個交易日（s.traded 的位置）的進場條件：{名稱: True/False 或數值}"""
    t = tech(s)
    c = s.ac
    ma5, ma10, ma20, ma60 = t["ma5"], t["ma10"], t["ma20"], t["ma60"]

    def above(ma, q=p):
        return ma[q] is not None and c[q] > ma[q]

    align = [None if ma60[q] is None else ma5[q] > ma10[q] > ma20[q] > ma60[q] for q in (p - 1, p)] if p >= 1 else [None, None]
    k, d, hist = t["k"], t["d"], t["hist"]
    r = s.rsi
    return {
        "red_run": t["red_run"][p], "black_run": t["black_run"][p],
        "prev_black_run": t["black_run"][p - 1] if p >= 1 else 0,
        "up_run": t["up_run"][p], "down_run": t["down_run"][p],
        "above_ma20": above(ma20), "above_ma60": above(ma60),
        "ma20_rising": p >= 5 and None not in (ma20[p], ma20[p - 5]) and ma20[p] > ma20[p - 5],
        "cross_ma20": _cross_up(c, ma20, p), "cross_ma60": _cross_up(c, ma60, p),
        "touch_ma20": ma20[p] is not None and t["l"][p] <= ma20[p] < c[p],
        "gc_5_20": _cross_up(ma5, ma20, p), "gc_20_60": _cross_up(ma20, ma60, p),
        "align_first": bool(align[1]) and align[0] is False,
        "kd_gc": _cross_up(k, d, p), "k": k[p],
        "macd_up": p >= 1 and None not in (hist[p], hist[p - 1]) and hist[p] > 0 >= hist[p - 1],
        "rsi_up30": p >= 1 and None not in (r[p], r[p - 1]) and r[p] > 30 >= r[p - 1],
        "break_hi20": t["hi20"][p] is not None and c[p] > t["hi20"][p],
        "boll_up": _cross_up(c, t["boll_up"], p), "boll_dn": _cross_dn(c, t["boll_dn"], p),
    }


def exit_flags(s, p):
    """第 p 個交易日的出場旗標（BELOW_MA5 … MACD_DOWN 的組合）"""
    t = tech(s)
    c = s.ac
    f = 0
    for ma, bit in ((t["ma5"], BELOW_MA5), (t["ma10"], BELOW_MA10), (t["ma60"], BELOW_MA60)):
        if ma[p] is not None and c[p] < ma[p]:
            f |= bit
    if _cross_dn(t["ma5"], t["ma20"], p):
        f |= DEATH_5_20
    if t["black_run"][p] >= 2:
        f |= BLACK2
    if t["black_run"][p] >= 3:
        f |= BLACK3
    if _cross_dn(t["k"], t["d"], p):
        f |= KD_DEATH
    h = t["hist"]
    if p >= 1 and None not in (h[p], h[p - 1]) and h[p] < 0 <= h[p - 1]:
        f |= MACD_DOWN
    return f
