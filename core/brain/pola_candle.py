"""16 pola candlestick (sumber ajar: finex.co.id/blog/menguasai-16-pola-candlestick-penting), dikenali dari candle SELESAI.

Prinsip dari sumber: pola hanya bermakna pada KONTEKS (pembalikan butuh tren sebelumnya & idealnya dekat support/resistance; Doji/Spinning Top =
ragu) dan butuh KONFIRMASI (volume, EMA, RSI, S/R). Karena itu modul ini hanya melaporkan pola + konteks; bobotnya sebagai bukti ada di skenario.py,
dan keampuhan tiap pola DIUJI dari hasil nyata lewat aturan_belajar (fitur "pola") — bukan diasumsikan benar.

Catatan sumber: deskripsi Rising/Falling Three Methods di artikel tertukar; dipakai definisi baku (naik: bullish panjang, tiga candle kecil di dalam
rentangnya, lalu bullish panjang yang menutup lebih tinggi; turun: cermin).
"""
from __future__ import annotations

# nama -> (jenis, keterangan)
POLA = {
    "hammer": ("bullish", "sumbu bawah panjang setelah turun"),
    "inverted_hammer": ("bullish", "sumbu atas panjang setelah turun (butuh konfirmasi)"),
    "bullish_engulfing": ("bullish", "candle bullish menelan bearish setelah turun"),
    "piercing_line": ("bullish", "bullish menembus lewat tengah badan bearish"),
    "morning_star": ("bullish", "bearish panjang, kecil, bullish panjang"),
    "three_white_soldiers": ("lanjut_naik", "tiga bullish berurutan"),
    "hanging_man": ("bearish", "bentuk hammer setelah naik (butuh konfirmasi)"),
    "shooting_star": ("bearish", "sumbu atas sangat panjang setelah naik"),
    "bearish_engulfing": ("bearish", "candle bearish menelan bullish setelah naik"),
    "evening_star": ("bearish", "bullish panjang, kecil, bearish panjang"),
    "three_black_crows": ("lanjut_turun", "tiga bearish berurutan"),
    "dark_cloud_cover": ("bearish", "bearish menutup di bawah tengah bullish sebelumnya"),
    "doji": ("netral", "buka≈tutup: ragu"),
    "spinning_top": ("netral", "badan kecil sumbu dua sisi: ragu"),
    "falling_three_methods": ("lanjut_turun", "bearish panjang, tiga kecil di dalam, bearish panjang"),
    "rising_three_methods": ("lanjut_naik", "bullish panjang, tiga kecil di dalam, bullish panjang"),
}


def _c(o, h, l, c, i):
    body = abs(c[i] - o[i])
    rng = max(h[i] - l[i], 1e-12)
    return body, rng, h[i] - max(o[i], c[i]), min(o[i], c[i]) - l[i]


def deteksi(o: list[float], h: list[float], l: list[float], c: list[float]) -> list[dict]:
    """Pola pada candle terakhir (semua input = candle selesai). Mengembalikan [{nama, jenis, konteks}], kosong bila tak ada / data kurang."""
    n = len(c)
    if n < 14:
        return []
    avg_body = sum(abs(c[i] - o[i]) for i in range(n - 14, n)) / 14 or 1e-12
    avg_rng = sum(h[i] - l[i] for i in range(n - 14, n)) / 14 or 1e-12
    # tren sebelum pola (candle -9..-4 terhadap -4): turun/naik bila bergerak >= 1 rata-rata rentang
    def tren(akhir: int) -> int:
        d = c[akhir] - c[akhir - 5]
        return 1 if d > avg_rng else (-1 if d < -avg_rng else 0)
    out: list[dict] = []

    def add(nama, konteks=""):
        out.append({"nama": nama, "jenis": POLA[nama][0], "konteks": konteks})

    b1, r1, u1, w1 = _c(o, h, l, c, -1)
    bull1, bear1 = c[-1] > o[-1], c[-1] < o[-1]
    t1 = tren(-2)                                         # tren sebelum candle terakhir
    # bentuk satu candle
    kecil = b1 <= 0.35 * r1
    hammer_shape = kecil and w1 >= 2 * max(b1, 1e-12) and u1 <= 0.15 * r1
    inv_shape = kecil and u1 >= 2 * max(b1, 1e-12) and w1 <= 0.15 * r1
    if hammer_shape and t1 == -1:
        add("hammer", "setelah tren turun")
    if hammer_shape and t1 == 1:
        add("hanging_man", "setelah tren naik")
    if inv_shape and t1 == -1:
        add("inverted_hammer", "setelah tren turun")
    if inv_shape and t1 == 1 and u1 >= 0.6 * r1:
        add("shooting_star", "setelah tren naik")
    if b1 <= 0.1 * r1:
        add("doji")
    elif b1 <= 0.3 * r1 and u1 >= b1 and w1 >= b1 and not (hammer_shape or inv_shape):
        add("spinning_top")
    # dua candle
    if n >= 2:
        b2, r2, _, _ = _c(o, h, l, c, -2)
        bull2, bear2 = c[-2] > o[-2], c[-2] < o[-2]
        t2 = tren(-3)
        panjang2 = b2 >= avg_body
        if bear2 and bull1 and b1 > b2 and o[-1] <= c[-2] and c[-1] >= o[-2] and t2 == -1:
            add("bullish_engulfing", "menelan candle bearish setelah turun")
        if bull2 and bear1 and b1 > b2 and o[-1] >= c[-2] and c[-1] <= o[-2] and t2 == 1:
            add("bearish_engulfing", "menelan candle bullish setelah naik")
        if bear2 and bull1 and panjang2 and o[-1] <= l[-2] * 1.001 and (o[-2] + c[-2]) / 2 < c[-1] < o[-2] and t2 == -1:
            add("piercing_line", "setelah tren turun")
        if bull2 and bear1 and panjang2 and o[-1] >= h[-2] * 0.999 and o[-2] < c[-1] < (o[-2] + c[-2]) / 2 and t2 == 1:
            add("dark_cloud_cover", "setelah tren naik")
    # tiga candle
    if n >= 3:
        bt = [abs(c[i] - o[i]) for i in (-3, -2, -1)]
        t3 = tren(-4)
        if (c[-3] < o[-3] and bt[0] >= avg_body and bt[1] <= 0.5 * bt[0] and c[-1] > o[-1] and bt[2] >= avg_body
                and c[-1] > (o[-3] + c[-3]) / 2 and t3 == -1):
            add("morning_star", "setelah penurunan")
        if (c[-3] > o[-3] and bt[0] >= avg_body and bt[1] <= 0.5 * bt[0] and c[-1] < o[-1] and bt[2] >= avg_body
                and c[-1] < (o[-3] + c[-3]) / 2 and t3 == 1):
            add("evening_star", "setelah kenaikan")
        kuat = all(b >= 0.6 * avg_body for b in bt)
        if kuat and all(c[i] > o[i] for i in (-3, -2, -1)) and c[-3] < c[-2] < c[-1] and o[-3] <= o[-2] <= c[-3] * 1.002 and o[-2] <= o[-1] <= c[-2] * 1.002:
            if all(_c(o, h, l, c, i)[2] <= 0.3 * max(bt[k], 1e-12) for k, i in enumerate((-3, -2, -1))):
                add("three_white_soldiers")
        if kuat and all(c[i] < o[i] for i in (-3, -2, -1)) and c[-3] > c[-2] > c[-1] and o[-3] >= o[-2] >= c[-3] * 0.998 and o[-2] >= o[-1] >= c[-2] * 0.998:
            if all(_c(o, h, l, c, i)[3] <= 0.3 * max(bt[k], 1e-12) for k, i in enumerate((-3, -2, -1))):
                add("three_black_crows")
    # lima candle (Three Methods)
    if n >= 5:
        pj = abs(c[-5] - o[-5]) >= avg_body and abs(c[-1] - o[-1]) >= avg_body
        dalam = all(h[i] <= h[-5] and l[i] >= l[-5] for i in (-4, -3, -2))
        kecil3 = all(abs(c[i] - o[i]) <= 0.6 * abs(c[-5] - o[-5]) for i in (-4, -3, -2))
        if pj and dalam and kecil3 and c[-5] > o[-5] and c[-1] > o[-1] and c[-1] > c[-5]:
            add("rising_three_methods")
        if pj and dalam and kecil3 and c[-5] < o[-5] and c[-1] < o[-1] and c[-1] < c[-5]:
            add("falling_three_methods")
    return out


def dari_df(df) -> list[dict]:
    """Dari DataFrame 1H (candle terakhir BELUM selesai dibuang)."""
    try:
        o, h, l, c = ([float(v) for v in df[k].tolist()][:-1] for k in ("open", "high", "low", "close"))
    except Exception:                                              # noqa: BLE001
        return []
    return deteksi(o, h, l, c)
