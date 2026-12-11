// 策略選股頁：讀取 data/screener/dates.json（有名單的日期）與 data/screener/<年>/<日期>.json。
// 每個策略照回測規則模擬持有（最多 10 檔），列出明天開盤要買的、今天出場的、目前持有的。
// 網址：screener.html#<日期>/<策略 id>，兩個都可以省略（預設最新一天、第一個策略）
// 共用的工具函式（格式、表格、搜尋、自選股）在 common.js

let dates = [];
let current = null;
let tab = null;

const pct1 = (v) => `<span class="${tone(v)}">${signed(v, 1)}</span>`;
const starButton = (code) => {
  const on = loadWatchlist().includes(code);
  const label = on ? "從自選移除" : "加入自選";
  return `<button type="button" class="star${on ? " on" : ""}" data-watch="${esc(code)}" aria-pressed="${on}" ` +
    `aria-label="${label} ${esc(code)}" title="${label}">${on ? "★" : "☆"}</button>`;
};

function regimeText(m) {
  const name = { "上市": "加權指數", "上櫃": "櫃買指數" };
  return Object.entries(m).map(([k, x]) => x.up == null ? `${name[k]}資料不足` :
    `${name[k]} ${nf(x.close, 2)}（60 日均線 ${nf(x.ma60, 2)}，<b class="${x.up ? "up" : "down"}">${x.up ? "之上" : "之下"}</b>）`).join("　");
}

const flagsOf = (x, filter) => [
  ...(filter && x.regime === "down" ? [`<span class="badge info">大盤在季線下</span>`] : []),
  ...(x.idle ? [`<span class="badge alert">停牌 ${x.idle} 天</span>`] : []),
  ...(x.unsold ? [`<span class="badge alert">該賣但賣不掉</span>`] : []),
  ...(x.disposition ? [`<span class="badge alert">處置中</span>`] : x.disposition_next ? [`<span class="badge alert">明天起處置</span>`] : []),
  ...(x.notice ? [`<span class="badge warn">注意股</span>`] : []),
].join(" ") || `<span class="muted">—</span>`;

async function render(d) {
  const el = $("screener");
  let r;
  try {
    r = await loadScreener(d);
  } catch (e) {
    if (current !== d) return;
    el.innerHTML = `<div class="empty">${d} 的名單載入失敗：${esc(e.message)}</div>`;
    return;
  }
  if (current !== d) return;
  const list = r.strategies;
  if (!list.some((x) => x.id === tab)) tab = list[0].id;
  const s = list.find((x) => x.id === tab);
  const i = dates.indexOf(d);
  const w = ["日", "一", "二", "三", "四", "五", "六"][new Date(d + "T00:00:00").getDay()];
  $("subtitle").textContent = `${d}（${w}）收盤後${i === dates.length - 1 ? "・最新" : ""}　下一個交易日 ${r.next_day}`;
  const tabs = list.map((x) => {
    const n = x.buys.length + x.sells.length;
    return `<button type="button" data-screener="${esc(x.id)}" class="${x.id === tab ? "on" : ""}">${esc(x.title)}` +
      `${n ? `（買 ${x.buys.length}・賣 ${x.sells.length}）` : ""}</button>`;
  }).join("");
  const flags = ["提醒", (x) => flagsOf(x, s.filter)];
  const star = ["自選", (x) => starButton(x.code)];
  const feat = [["20 日漲幅%", (x) => pct1(x.ret20)], ["營收年增%", (x) => pct1(x.yoy)],
    ...(s.id === "breakout_vol" ? [["量比", (x) => nf(x.vol_ratio, 2)]] : []), ["市值排名", (x) => nf(x.size)]];
  const held = [["買進日", (x) => x.entry.slice(5)], ["買進價", (x) => nf(x.entry_price, 2)], ["報酬%", (x) => pct1(x.ret)],
    ["持有天數", (x) => nf(x.days)]];
  const holdCols = [...STOCK_COLS, ...held,
    s.holdings.some((x) => x.trail_price != null) ? ["停利線", (x) => nf(x.trail_price, 2)] : ["剩幾天", (x) => nf(x.days_left)],
    flags, star];
  const tradeCols = [["買進日", (x) => x.entry.slice(5)], ["買進價", (x) => nf(x.entry_price, 2)], ["出場日", (x) => x.exit.slice(5)],
    ["出場價", (x) => nf(x.exit_price, 2)], ["報酬%", (x) => pct1(x.ret)], ["持有天數", (x) => nf(x.days)], ["原因", (x) => esc(x.reason)]];
  const b = s.backtest, bm = r.benchmark;
  el.innerHTML = `<div class="panel-head"><h2>策略</h2><div class="tabs">${tabs}</div></div>` +
    `<p class="note">大盤：${regimeText(r.market)}</p>` +
    `<dl class="rules">` +
    `<dt>進場</dt><dd>${esc(s.desc)}；隔天開盤買</dd>` +
    `<dt>範圍</dt><dd>市值前 ${s.size} 大的上市櫃普通股，前 20 日平均成交量 ≥ ${nf(r.min_lots)} 張；最多同時持有 ${s.slots} 檔、每檔一成資金，` +
    `同一天太多檔時${esc(s.rank)}</dd>` +
    `<dt>出場</dt><dd>${esc(s.exit_text)}；跌停或停牌賣不掉就隔天再賣</dd>` +
    `<dt>大盤濾網</dt><dd>${s.filter ? "有：股票所屬的大盤（上市看加權指數、上櫃看櫃買指數）收在 60 日均線之下時不開新倉" : "沒有"}</dd>` +
    `<dt>回測</dt><dd>年化 ${nf(b.cagr, 1)}%、最大回撤 ${nf(b.mdd, 1)}%、夏普值 訓練期 ${nf(b.sharpe_train, 2)} → 驗證期 ${nf(b.sharpe_test, 2)}` +
    `（0050 同期：年化 ${nf(bm.cagr, 1)}%、最大回撤 ${nf(bm.mdd, 1)}%、夏普值 ${nf(bm.sharpe_train, 2)} → ${nf(bm.sharpe_test, 2)}）</dd>` +
    `<dt>模擬</dt><dd>${r.start} 收盤空手開始，到這天報酬 ${pct1(s.equity)}%、已出場 ${nf(s.closed)} 筆</dd>` +
    `</dl>` +
    `<h3>明天（${r.next_day.slice(5)}）開盤買進</h3>${table(s.buys, [...STOCK_COLS, ...feat, flags, star], "沒有要買的", SHOW)}` +
    `<h3 class="gap">出場（回測在今天收盤賣出）</h3>${table(s.sells, [...STOCK_COLS, ...held, ["原因", (x) => esc(x.reason)], star], "沒有要賣的", SHOW)}` +
    `<h3 class="gap">持有中（${s.holdings.length}/${s.slots}）</h3>${table(s.holdings, holdCols, "目前空手", SHOW)}` +
    `<h3 class="gap">今天符合進場條件（${s.signals.length}）</h3>` +
    table(s.signals, [...STOCK_COLS, ...feat, flags, star], "今天沒有符合的股票", SHOW) +
    `<h3 class="gap">最近出場的交易${s.trades.length ? `（最近 ${s.trades.length} 筆，共 ${nf(s.closed)} 筆）` : ""}</h3>` +
    table([...s.trades].reverse(), tradeCols, "還沒有出場的交易", SHOW) +
    `<p class="note">符合條件但沒買，是因為已經持有、滿 ${s.slots} 檔或大盤濾網。開盤漲停買不到的，回測就不買。` +
    `跌停或停牌賣不掉的隔天再賣，停牌滿 20 個交易日以最後收盤價出場。` +
    `報酬含配息；出場的已扣手續費、證交稅、滑價，持有中的未扣。停利線是收盤跌破就賣的價格。收盤、漲跌% 是這一天的，出場價是出場日收盤。` +
    `${esc(r.backtest_note)}。回測試了很多組條件才挑出這幾組，表現難免偏樂觀；` +
    `每天的名單都會保存下來，之後可以用真實走勢檢驗。市值排名 ≈ 股價淨值比 × 最新已公布的股東權益。按 ☆ 加入自選（只存在這個瀏覽器）。</p>`;
}

function go(hash) {
  const [d0, id] = decodeURIComponent(hash).split("/");
  const d = dates.includes(d0) ? d0 : dates[dates.length - 1];
  if (id) tab = id;
  current = d;
  const i = dates.indexOf(d);
  $("date").value = d;
  $("prev").disabled = i === 0;
  $("next").disabled = i === dates.length - 1;
  $("back").href = `index.html#${d}`;
  // 載入完才知道預設的策略，再把日期、策略寫回網址（方便分享、重新整理）
  render(d).then(() => {
    const now = `#${current}/${encodeURIComponent(tab)}`;
    if (current === d && location.hash !== now) history.replaceState(null, "", now);
  });
}

async function init() {
  try {
    dates = await getJSON("data/screener/dates.json");
  } catch (e) {
    $("subtitle").textContent = `名單載入失敗：${e.message}`;
    return;
  }
  if (!dates.length) return void ($("subtitle").textContent = "還沒有名單");
  $("date").innerHTML = [...dates].reverse().map((d) => `<option value="${d}">${d}</option>`).join("");
  $("date").addEventListener("change", (e) => go(e.target.value));
  $("prev").addEventListener("click", () => go(dates[dates.indexOf(current) - 1]));
  $("next").addEventListener("click", () => go(dates[dates.indexOf(current) + 1]));
  document.addEventListener("keydown", (e) => {
    if (["SELECT", "INPUT"].includes(e.target.tagName)) return;
    if (e.key === "ArrowLeft" && !$("prev").disabled) $("prev").click();
    if (e.key === "ArrowRight" && !$("next").disabled) $("next").click();
  });
  $("screener").addEventListener("click", (e) => {
    const t = e.target.closest("[data-screener]");
    if (t) {
      tab = t.dataset.screener;
      return void go(current);
    }
    const w = e.target.closest("[data-watch]");
    if (!w) return;
    const code = w.dataset.watch, list = loadWatchlist();
    if (!saveWatchlist(list.includes(code) ? list.filter((c) => c !== code) : [...list, code])) {
      w.title = "這個瀏覽器不能儲存（例如無痕視窗）";
      return;
    }
    render(current);
  });
  window.addEventListener("hashchange", () => go(location.hash.slice(1)));
  setupStockSearch($("search"));
  go(location.hash.slice(1));
}

init();
