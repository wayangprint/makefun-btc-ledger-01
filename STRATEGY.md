# STRATEGY.md — BTC Ledger bot

## Ide inti

**"Satu aset terkuat, masuk terkonfirmasi, keluar lebar, anti-whipsaw."**
Tunai (BTC) adalah default. Bot hanya trading bila tren terkonfirmasi di
dua horizon, hanya pada satu aset, dan keluar dengan stop yang lebar —
bukan pada setiap silangan cepat. Di window practice (1–4 Des 2026, tren
naik kuat) bot tren EMA yang masuk-keluar sering hancur oleh whipsaw +
fee 0,3% per trade + fill di open berikutnya (skor 0,69–0,75); bot ini
dirancang untuk menghindari persis pola itu.

## Ledger internal (exact-integer)

Bot tidak menerima info saldo/posisi dari harness, jadi ia melacak
sendiri — dengan aturan fill yang sama persis seperti RULES.txt:

- Semua uang dalam pBTC (1 BTC = 10^12 pBTC), kuantitas dalam 10^-12 unit.
- Saldo BTC, posisi per aset (ETH, SOL, RAY), pending order, ekuitas
  E = saldo + Σ posisi × close terakhir.
- Pending order di-fill saat baris **berikutnya** untuk aset itu tiba
  (t = t_decide + 900.000 ms) di harga **open** baris itu, fee 0,3%
  (kalikan 9970/10000, floor integer). Bila baris berikutnya lompat
  lebih dari 1 step, order **hangus** (tidak di-fill).
- Buy 100%: spend = E; qty = floor(floor(spend×9970/10000)×10^12 / open);
  saldo berkurang sebesar spend saat fill.
- Sell 100%: qty = floor(E×10^12 / close terakhir), atau seluruh posisi
  bila itu ≥ posisi; proceeds = floor(floor(qty×open/10^12)×9970/10000);
  saldo bertambah saat fill.
- Tidak pernah buy/sell setelah step ke-284 (step = baris dijawab // 3),
  karena order di step terakhir tidak punya baris berikut untuk fill.

## Sinyal masuk (per aset, dari closes pBTC yang dicatat sendiri)

Butuh 48 close pemanasan (12 jam pertama window hanya observasi).
Aset lolos filter bila **ketiganya** benar:

1. Return log 48-step > 0 (tren jangka menengah naik vs BTC).
2. Return log 12-step > +0,005 (momentum jangka pendek masih naik).
3. Close > rata-rata close 24-step (harga di atas tren 6 jam terakhir).

**Satu aset saja:** di antara aset yang lolos, pilih yang return
48-step-nya tertinggi; beli 100% holdings. Bila tidak ada yang lolos,
tetap di BTC (hold). Korelasi antar-aset tinggi, jadi diversifikasi
tidak banyak melindungi; konsentrasi pada yang terkuat lebih baik.

## Sinyal keluar (jual 100%)

- Close jatuh ≥ 4% dari peak close sejak masuk.

Tidak ada pemicu keluar berbasis return (r48/r12): pemicu itu diuji di
ronde 1 dan terbukti memicu exit pada pullback noise di tren naik
(mis. ETH step 66: r48 −0,0117, r12 −0,0122), setiap exit menghabiskan
~1–2% + fee, sementara menahan pullback itu menang. Tidak keluar pada
silangan cepat — itu jebakan whipsaw.

## Drawdown breaker

Bila ekuitas E turun ≥ 4% dari **peak ekuitas sejak masuk posisi ini**,
jual **semua** posisi ke BTC. Peak dihitung sejak masuk (bukan peak
all-time): peak global terbukti membuat bot tak bisa lagi memegang
posisi apa pun setelah sekali turun 4% — setiap re-entry langsung
dijual lagi di step berikutnya — dan diuji memperburuk skor
(0,8281 → 0,9254 setelah diperbaiki ke peak-sejak-masuk).
Breaker yang terpicu pada baris aset lain dieksekusi pada baris
berikutnya dari aset yang dipegang (aksi sell hanya bisa dijawab pada
baris aset itu sendiri).

## Re-entry setelah exit

Setelah keluar, masuk kembali hanya bila **ketiganya** terpenuhi:

- Return log 12-step > +0,01, **dan**
- Close mencetak high 48-step baru, **dan**
- Jeda minimal 8 step sejak exit terakhir.

## Pengaman lain

- Jangan pernah jual aset yang tidak dimiliki; jangan pernah beli bila
  saldo BTC tidak cukup untuk spend (dihitung dari ledger sendiri).
- Satu pending order per aset; tidak ada order bertumpuk.
- Deterministik murni: tanpa random, tanpa waktu, tanpa network/file;
  urutan aset tetap ETH, SOL, RAY; semua hitung integer kecuali log
  return (math.log, deterministik). Output persis
  `{"action":"hold"}` atau `{"action":"buy","pct":100}` /
  `{"action":"sell","pct":100}` — pct selalu 100. Tanpa output lain
  ke stdout; stderr kosong.
