# TWSE-daily

每個交易日由 GitHub Actions 自動抓取臺灣證交所（上市）與櫃買中心（上櫃）資料，存成 CSV 累積歷史資料，
並可在本機匯入 SQLite、產生還原權息日 K 做技術分析。收盤報告只有上市；個股頁上市、上櫃都有。

## 資料集

| 資料夾 | 內容 | 證交所報表 |
|---|---|---|
| `stock_day_all/` | 個股日成交（K 線開高低收量） | [每日收盤行情](https://www.twse.com.tw/zh/trading/historical/mi-index.html) |
| `bwibbu_all/` | 本益比 / 殖利率 / 淨值比 | [個股日本益比、殖利率及股價淨值比](https://www.twse.com.tw/zh/trading/historical/bwibbu-day.html) |
| `margin/` | 融資融券 | [融資融券餘額](https://www.twse.com.tw/zh/trading/margin/mi-margn.html) |
| `institutional/` | 三大法人買賣超（不含權證） | [三大法人買賣超日報](https://www.twse.com.tw/zh/trading/foreign/t86.html) |
| `institutional_amount/` | 三大法人買賣金額（大盤實際金額） | [三大法人買賣金額統計表](https://www.twse.com.tw/zh/trading/foreign/bfi82u.html) |
| `sector_index/` | 加權指數與各類股指數收盤、漲跌 | [每日收盤行情](https://www.twse.com.tw/zh/trading/historical/mi-index.html)（類股指數） |
| `notice/` | 注意股（當天被列入的股票與原因；沒有也會產生只有標題的檔案） | [公布注意有價證券資訊](https://www.twse.com.tw/zh/announcement/notice.html) |
| `disposition/` | 處置股（當天在處置期間內的股票；同上） | [公布處置有價證券資訊](https://www.twse.com.tw/zh/announcement/punish.html) |
| `taiex/` | 加權指數日 K | [發行量加權股價指數歷史資料](https://www.twse.com.tw/zh/indices/taiex/mi-5min-hist.html) |
| `ex_rights/` | 除權除息計算結果（只在有除權息的日子產生） | [除權除息計算結果表](https://www.twse.com.tw/zh/announcement/ex-right/twt49u.html) |
| `ex_rights_detail/` | 除權（配股）明細：每股現金股利、每千股無償配股、每千股現金增資認購（只查 `ex_rights` 裡有「權」的股票，算配股後股數用） | 除權除息計算結果表的「詳細資料」 |
| `ex_rights_forecast/` | 除權除息預告（只保留最新一份） | [除權除息預告表](https://www.twse.com.tw/zh/announcement/ex-right/twt48u.html) |
| `day_trading/` | 個股當日沖銷成交股數與買賣金額（2017 年以前可當沖的股票較少） | [當日沖銷交易標的及成交量值](https://www.twse.com.tw/zh/trading/day-trading/twtb4u.html) |
| `sbl_short/` | 借券賣出餘額（含融券，單位：股） | [信用額度總量管制餘額表](https://www.twse.com.tw/zh/trading/margin/twt93u.html) |
| `monthly_revenue/` | 上市公司月營收（依資料年月存檔） | [OpenAPI](https://openapi.twse.com.tw/) 上市公司每月營業收入彙總表；歷史月份從[公開資訊觀測站](https://mopsov.twse.com.tw/nas/t21/sii/t21sc03_115_9_0.html)回補 |
| `income_statement/` | 季報綜合損益表（`<年>-Q<季>.csv`，金額千元，當年累計） | [公開資訊觀測站](https://mopsov.twse.com.tw/mops/web/t163sb04) 綜合損益表彙總 |
| `balance_sheet/` | 季報資產負債表（`<年>-Q<季>.csv`，金額千元，季底餘額） | [公開資訊觀測站](https://mopsov.twse.com.tw/mops/web/t163sb05) 資產負債表彙總 |
| `shareholding/` | 集保戶股權分散表（每週一份，只留上市、上櫃股票與 ETF） | [集保結算所開放資料](https://opendata.tdcc.com.tw/) 集保戶股權分散表 |
| `holiday_schedule/` | 休市日程（每年一個檔，例如 `2026.csv`；證交所年底換成公布明年的，今年的照樣保留） | [OpenAPI](https://openapi.twse.com.tw/) 有價證券集中交易市場開（休）市日期 |

上櫃股票來自櫃買中心，資料夾名稱是對應的上市資料集加上 `tpex_`，**欄位都轉成跟上市版相同的格式**
（例如 `tpex_stock_day_all/` 跟 `stock_day_all/` 一樣是 `Date, Code, Name, ...`），更新與覆寫規則也相同：

| 資料夾 | 內容 | 櫃買中心報表 |
|---|---|---|
| `tpex_stock_day_all/` | 上櫃個股日成交（不含權證） | [上櫃股票行情](https://www.tpex.org.tw/zh-tw/mainboard/trading/info/pricing.html) |
| `tpex_bwibbu_all/` | 本益比 / 殖利率 / 淨值比 | [個股本益比、殖利率、股價淨值比](https://www.tpex.org.tw/zh-tw/mainboard/trading/info/daily-pe.html) |
| `tpex_margin/` | 融資融券 | [融資融券餘額表](https://www.tpex.org.tw/zh-tw/mainboard/trading/margin-trading/transactions.html) |
| `tpex_institutional/` | 三大法人買賣超（不含權證） | 三大法人買賣明細資訊 |
| `tpex_notice/` | 注意股 | [上櫃公布注意有價證券](https://www.tpex.org.tw/zh-tw/announcement/mainboard/attention.html) |
| `tpex_disposition/` | 處置股（當天在處置期間內的股票） | [上櫃處置有價證券](https://www.tpex.org.tw/zh-tw/announcement/mainboard/disposal.html) |
| `tpex_index/` | 櫃買指數日 K | [櫃買指數（月查詢）](https://www.tpex.org.tw/zh-tw/indices/stock-index/industrial/inxh.html) |
| `tpex_ex_rights/` | 除權除息計算結果 | [除權除息計算結果表](https://www.tpex.org.tw/zh-tw/announce/market/ex/cal.html) |
| `tpex_ex_rights_forecast/` | 除權除息預告（只保留最新一份） | [OpenAPI](https://www.tpex.org.tw/openapi/) 上櫃股票除權除息預告表 |
| `tpex_day_trading/` | 當日沖銷成交股數與買賣金額 | [現股當沖交易統計資訊](https://www.tpex.org.tw/zh-tw/mainboard/trading/day-trading/statistics/day.html) |
| `tpex_sbl_short/` | 借券賣出餘額（含融券，單位：股） | [融券借券賣出餘額](https://www.tpex.org.tw/zh-tw/mainboard/trading/margin-trading/sbl.html) |
| `tpex_monthly_revenue/` | 上櫃公司月營收 | [OpenAPI](https://www.tpex.org.tw/openapi/) 上櫃公司每月營業收入彙總表；歷史月份從[公開資訊觀測站](https://mopsov.twse.com.tw/nas/t21/otc/t21sc03_115_9_0.html)回補 |
| `tpex_income_statement/` | 上櫃季報綜合損益表 | [公開資訊觀測站](https://mopsov.twse.com.tw/mops/web/t163sb04) 綜合損益表彙總（上櫃） |
| `tpex_balance_sheet/` | 上櫃季報資產負債表 | [公開資訊觀測站](https://mopsov.twse.com.tw/mops/web/t163sb05) 資產負債表彙總（上櫃） |

櫃買中心的交易日跟證交所相同，所以也用加權指數的日期判斷要查哪幾天。
上櫃三大法人的同名欄位依位置對應（外資自營商分開列以前 16 欄、之後 24 欄），外資合計等上市沒有的欄位不存；
處置期間的「~」改成上市用的「～」，除權息的「除息」改成上市用的「息」。

檔案路徑為 `data/<資料夾>/<年>/<日期>.csv`，例如 `data/stock_day_all/2026/2026-10-29.csv`；
日期是資料本身的交易日，假日不會產生檔案。已存在的檔案通常不會被覆寫，但以下資料集最近 2 個交易日每次都重新查、有資料就覆寫：

- 行情、本益比、融資融券、三大法人：公布後內容可能還會更正（例如 2026-10-30 行情 13:56 公布、14:53 又變了一次），
  重查後晚上的版本會蓋掉下午的版本；內容沒變（三大法人買賣超相同的股票，每次查詢的排列順序可能不同）
  或還沒公布時查到空的，都不會覆寫，所以 git 紀錄裡看得到的變動就是真的更正
- 注意股、處置股：當天沒有也是正常的，傍晚查到空的不代表晚點沒有

另外幾個不是每天一份的資料集：

- 月營收：OpenAPI 只有最新一個月，月初公司陸續申報，內容有變（多了公司或更正）就覆寫
- 季報：每次重查最近兩季（季報在季度結束後一個半月內陸續公布），內容有變就覆寫
- 集保股權分散：每週一份，開放資料只提供最新一週，**沒有辦法回補**，從開始抓的那週起累積

證交所、櫃買中心的資料都是用網站的查詢功能依日期抓取，收盤後當天就有資料，
欄位也轉成跟證交所 OpenAPI 相同的格式。OpenAPI 的每日行情要到隔天才更新，
所以只用在月營收、休市日程、上櫃除權息預告這類沒有日期問題的資料。
季報（上市、上櫃）和集保不是證交所的網站，連不上時只顯示警告、不算抓取失敗，下次執行再試。

查詢失敗會自動重試：一般錯誤等 15、45 秒；被證交所（含公開資訊觀測站）的防火牆擋下
（HTTP 307「因為安全性考量，您所執行的頁面無法呈現」）時，依序等 15、60、180、300 秒，最多約 9 分鐘。
同一次執行裡有一個網址等完還是被擋，之後再被擋就只照一般錯誤重試，避免整次執行被拖得很長；
失敗的資料集下次執行會再查。季報查到錯誤頁會顯示失敗，不會當成「還沒有資料」。

## 設定步驟

1. 在 GitHub 建立 repo，把這些檔案推上去
2. 到 Settings → Actions → General → Workflow permissions，選 **Read and write permissions**
3. 到 Settings → Pages → Build and deployment → Source，選 **GitHub Actions**（收盤後報告網頁用）
4. （選用）到 Settings → Secrets and variables → Actions 新增 `DISCORD_WEBHOOK_URL`，
   值為 Discord 頻道的 Webhook 網址（頻道設定 → 整合 → Webhook → 新 Webhook → 複製網址）
5. 到 Actions 分頁手動執行一次「每日抓取證交所資料」，確認正常
6. （建議）設定 Cloudflare Worker 準時觸發，見下方「準時觸發（Cloudflare Workers）」；沒設定的話只靠 GitHub 備援排程，資料會晚 4～5 小時

## 使用方式

### 每日自動抓取

不需要手動操作。「每日抓取證交所資料」workflow 每個平日執行三次：

| 台灣時間 | 觸發方式 | 做什麼 |
|---|---|---|
| 18:23 | Cloudflare Worker | 抓加權指數、個股收盤行情（約 14:00 公布）、本益比（約 17:10）、三大法人（約 16:20）等，更新網頁（不送通知） |
| 22:23 | Cloudflare Worker | 再抓一次（補上晚間公布的融資融券，通常約 21:00 前公布），更新網頁、送 Discord 通知 |
| 23:47 | GitHub 排程（備援） | 一樣抓資料；最新交易日的報告還不完整（Worker 沒觸發成功）才產生報告、更新網頁，實際多半凌晨 4～5 點才跑 |

原本 15:07 還有一次（先上收盤行情），為了省 Actions 時間（每月約 500 分鐘）拿掉了，收盤行情改在 18:23 一起上網頁。
Worker 觸發的執行每次都會更新網頁；備援排程只在 `python scripts/report.py --stale` 判斷最新交易日的報告還不完整時才產生報告，報告已完整就只抓資料、不重跑報告（省下 15～20 分鐘的 Actions 時間），這次抓到的季報、股權分散等新資料隔天下午的報告會一起上網頁。
Discord 通知只在最新交易日的報告「第一次有融資融券」時送一次，所以傍晚先更新的網頁不會觸發通知，晚上補齊後才通知，備援再跑也不會重複通知。
Discord 的大盤 K 線圖要用中文字型，workflow 只下載一個繁中字型檔（Noto Sans CJK TC，約 16 MB），不用 apt 安裝整包字型。

注意：repo 是私人的，Actions 時間算在每月額度內（Pro 方案每月 3,000 分鐘）。每日 workflow 一天跑 3 次，回補歷史資料一年份要好幾個小時，大量回補前先到 GitHub Settings → Billing 看剩餘分鐘數。

為什麼不用 GitHub 自己的排程：GitHub 排程在負載高時會延遲，
2026 年 6～10 月實測每天 UTC 00:00 的排程平均晚 4 小時才跑（10 月約 4.8 小時，最久 10.7 小時），
避開整點也一樣。workflow_dispatch（手動或用 API 觸發）則幾秒內就開始，所以改由 Worker 準時觸發。

每次執行會檢查最近 5 個交易日，缺的就補；某天沒抓到的資料（例如融資融券較晚公布），
下次執行時會自動補上。已經有檔案、只是重查最近 2 天有沒有更正的資料集，重查失敗只顯示警告，不算抓取失敗。
提交時遇到 GitHub 暫時錯誤（例如 push 回 500）會等 30 秒再試，最多 3 次。
發布網頁也一樣：GitHub 偶爾在網頁檔案剛上傳完時還查不到（`Found 0 artifact(s)`），失敗時等 30 秒再發布一次，
有一次成功就照樣送 Discord 通知。上傳的 artifact 名稱帶執行次數（`github-pages-<第幾次>`），
所以在 Actions 頁面按 Re-run 重跑失敗的 job 也能正常發布（同名的有兩份時 deploy-pages 會拒絕）。

在本機手動執行：

    pip install requests
    python scripts/fetch.py

### 準時觸發（Cloudflare Workers）

用 Cloudflare Workers 免費方案的 Cron Trigger，準時呼叫 GitHub API 觸發 workflow。程式在 `cloudflare/dispatch.js`。

**1. 建立 GitHub token**

1. GitHub 右上角頭像 → Settings → 左側最下面 Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token
2. Token name 填 `twse-daily-dispatch`；Expiration 選最長的期限（到期前 GitHub 會寄信提醒，到期後依同樣步驟換新 token）
3. Repository access 選 **Only select repositories**，只勾這個 repo
4. Permissions → Repository permissions → **Actions** 選 **Read and write**（Metadata 會自動變成 Read-only，其他都不用開）
5. 產生後複製 token（只會顯示這一次）

這個 token 只能觸發、取消這個 repo 的 workflow，改不了程式碼，也碰不到其他 repo。

**2. 建立 Worker**

1. 註冊並登入 [Cloudflare](https://dash.cloudflare.com/)，左側選 **Workers & Pages** → Create → Create Worker（從 Hello World 開始）
2. 名稱填 `twse-daily-dispatch` → Deploy
3. 按 **Edit code**，把編輯器裡的程式全部換成 `cloudflare/dispatch.js` 的內容 → Deploy
4. 回到 Worker 頁面 → Settings → **Variables and Secrets** → Add：Type 選 **Secret**，名稱 `GITHUB_TOKEN`，值貼上第 1 步的 token → Deploy
5. Settings → **Trigger Events** → Add → **Cron Triggers**，加入兩個（Cloudflare 也用 UTC）。
   星期要寫 `MON-FRI`：Cloudflare 的星期從 1 = 週日算起，寫 `1-5` 會變成週日到週四，跟 GitHub 不同。
   加好後看旁邊的「Runs」，應該顯示 Monday through Friday：

   | Cron | 台灣時間 |
   |---|---|
   | `23 10 * * MON-FRI` | 18:23 |
   | `23 14 * * MON-FRI` | 22:23 |

**3. 確認有沒有成功**

- 到 Worker 的 Logs（或 Observability）看執行紀錄，成功會印出「已觸發 daily.yml」
- 到 GitHub Actions 分頁看，Worker 觸發的執行會顯示為 `workflow_dispatch`
- 失敗時 Logs 會顯示 GitHub 的回應：401 是 token 貼錯或過期，403、404 多半是 token 沒開 Actions 權限或沒選到這個 repo

想調整觸發時間，改 Cron Triggers 即可，不用動 repo；記得同步更新 `cloudflare/dispatch.js` 開頭的註解和上面的排程表。

### 收盤後報告

網址：`https://<GitHub 帳號>.github.io/<repo 名稱>/`，網址後面加 `#2026-10-29` 可直接開某一天。

- 加權指數 K 線（含 MA5 / MA20 / MA60 / MA100 與成交金額）、三大法人買賣超走勢，可縮放、拖曳，點 K 棒切換日期
- 市場寬度走勢（2015 年起每天，跟 K 線同步縮放）：站上 MA20 / MA60 的股票比例、60 日新高減新低家數、
  漲跌家數累積線（ADL）、漲停 / 跌停家數（收在最高 / 最低價且漲跌幅達 9.5%，2015 年 6 月以前 6.5%）、全市場融資餘額
- 當日摘要：漲跌家數、成交金額、三大法人（證交所實際金額）、融資融券增減、站上均線比例與新高新低、漲跌停家數
- 自選股：在個股頁按「☆ 加入自選」，首頁列出最新交易日的收盤、漲跌、外資投信與當天的訊號、處置注意提醒；
  清單只存在瀏覽器（localStorage），不會上傳，也不在 repo 或網站上
- 類股漲跌（依漲跌幅排序）、注意股與處置股、除權息預告
- 排行（每項存前 20 檔，網頁先顯示 10 檔、可展開）：漲跌幅、成交金額、外資 / 投信買賣超、融資增減、
  外資 / 投信連買天數、借券賣出增減、當沖比率（成交金額 1 億以上）
- 月營收：交易日前一個月以前最新月份的年增率排行與營收創新高（比過去所有月份都高，至少有 3 年紀錄；當月營收 1 億元以上，年增率排行另外要去年同月營收 1 億元以上，避開營建股交屋這類基期幾乎是 0 的）
- 技術訊號：創 60 日新高 / 新低、MA5 與 MA20 黃金 / 死亡交叉、爆量上漲 / 下跌（以還原權息價格計算）
- 策略選股摘要：每個策略明天開盤要買、今天出場的股票、持有檔數、模擬報酬，完整名單在策略選股頁（見下方「策略選股」）
- 當日除權息股票
- 表格裡的股票代號、名稱可以點，右上角也能輸入代號或名稱查個股

報告的大盤、排行、技術訊號都只有上市股票；上櫃股票只出現在個股頁和策略選股。

策略選股頁（`screener.html#2026-12-11/breakout_vol`，日期、策略都可以省略）：幾組回測過的策略照規則模擬持有，列出明天開盤要買的、今天出場的、持有中的、今天符合進場條件的、最近出場的交易（含上櫃），附規則說明、回測摘要、大盤濾網狀態，可以往回看每天的名單，按 ☆ 可加入自選。

個股頁（`stock.html#2330`，上市、上櫃都有；上櫃股票的相對強弱比櫃買指數、Yahoo 連結是 `.TWO`）包含：

- 日 K 線（可切換還原權息 / 原始價格，說明列會標出目前是哪一種；含 MA5 / MA20 / MA60 / MA100、布林通道、除權息與減資、分割標記，
  以及可關閉的事件標記：注意股、處置開始日、無成交）
- K 線下方副圖可切換成交量（含 5 / 20 日均量）、MACD(12, 26, 9)、KD(9)、RSI(6, 12)、OBV，指標依目前顯示的價格計算
- 三大法人買賣超、融資融券餘額（含融資使用率）、當沖比率 / 借券賣出餘額 / 千張與 400 張大戶持股、
  本益比 / 殖利率 / 淨值比走勢與本益比河流圖，跟 K 線同步縮放
- 月營收（年增、月增、累計年增）、季報（單季 EPS、淨利、毛利率、營益率、淨利率；分頁切換單季與近四季 ROE）、除權息紀錄，以及 Yahoo 股市的外部連結
- 同業比較：同產業（公開資訊觀測站月營收的產業別）、最新交易日有交易的股票，列出收盤、漲跌、近 3 月漲幅、本益比、淨值比、殖利率、
  近四季 EPS 與 ROE、近四季毛利率與淨利率、營收年增、近 12 月營收；點欄位標題排序，並標出這一檔排第幾。
  預設依近 12 月營收排序、先列前 10 檔（這一檔一定列出），可以展開全部
- 技術訊號：條件跟收盤報告相同，但成交金額不到 1 億的日子也列出（灰字）；爆量分成上漲、下跌，並列出之後 5 / 20 日的報酬
- 訊號歷史表現：每種訊號之後 5 / 20 日上漲的比例與平均報酬，跟「所有交易日」比較
- 事件紀錄：注意股（含原因）、處置期間、無成交的日子
- 各張日線圖連動：游標所在那一天在每張圖都畫直線，主要的線的端點（K 棒為最高、最低，直方圖為柱子頂端）拉橫線到刻度，
  用各線的顏色標出數值（橫線固定在數值上，不跟著滑鼠上下移動）；K 線的最高、最低、均線、布林通道，以及河流圖的收盤價和各倍數，
  數值寫在圖表頂端、刻度不另外標，
  均量、MACD 柱、外資投信等看上方說明列，刻度才不會擠滿標籤。月營收、季報圖也一樣（各自連動）
- 融資融券圖的融券刻度在左側；為了讓各張日線圖的日期上下對齊，每張日線圖都留同樣寬的左側刻度
- 點一下圖表會用藍色直線、藍色虛線和深色標籤標記那一天（游標移開後說明列回到那一天，再點一次取消）；
  技術訊號、事件、除權息表格的日期點一下會跳到 K 線並標記那一天，旁邊的 ↗ 開當天的收盤報告
- 圖表拖曳到最舊、最新一筆資料就停住，不會拉出空白
- 摘要卡片：ATR(14)、20 日年化波動率、距一年最高收盤的回檔、近 20 日相對大盤強弱
- 標題下方提醒處置中、近 5 日被列注意股、即將除權息；三大法人卡片顯示外資、投信連買 / 連賣天數

還原權息價是把除權息日以前的價格依參考價往下調，讓配息配股不會在 K 線、均線、報酬率上變成假的下跌；
最新一天等於實際價格，但以前的價格會跟看盤軟體（原始價格）不同。技術訊號、風險指標一律用還原權息價計算。
減資、面額變更（分割）也一起還原（K 線標「減資」「分割」），例如 0050 在 2025-06 一拆四、減資停牌後 3.1 變 12.1，
都不會變成假的漲跌。`data/` 沒有這兩種事件，所以從交易所每天的參考價（收盤 − 漲跌價差）推導：
同一檔前後兩列相鄰（中間沒有「有列但沒成交」的日子）、漲跌價差不是 0、參考價跟前一天收盤差超過 5%，
而且兩天之間沒有除權息時，因子 = 參考價 ÷ 前一天收盤（正常交易日參考價就是前一天收盤，只有減資、分割會差這麼多）。
冷門股中間有沒成交的日子（漲跌價差不是跟前一個收盤比）、或歷史資料把漲跌價差記成 0 時推不出來，那幾次仍會跳空；
2015 年以來推導出約 230 次（普通股約 220 次）。演算法在 `build_db.ref_events()`，SQLite、個股頁、訊號腳本共用。

配股後的本益比、淨值比、殖利率：證交所、櫃買中心在除權後，還是用配股前的每股盈餘、淨值、股利計算，
要等下一次財報公布（殖利率要等下一次股利）才換成新的股數。例如緯穎 2026-09-02 每千股配 1,982.8 股，
股數變成約 3 倍，官方本益比從約 25 掉到約 8、殖利率從約 2.1% 變成約 6.3%。
個股頁與摘要會修正這段期間：以「收盤價 ÷ 本益比」反推的每股盈餘（淨值比、殖利率同理）跟除權前一樣，
就表示官方還沒換，依配股倍數（1 + 每千股配股 / 1000）修正；官方換了之後就不再修正。
季報的 EPS 也依之後的配股換算成現在的股數，配股前後的季度才能相加、相減。
ROE（股東權益報酬率）用歸屬母公司的淨利 ÷ 期初期末平均的歸屬母公司權益，不年化：單季的期初是上一季底，近四季的期初是四季前的季底。
配股倍數上市來自 `ex_rights_detail`、上櫃來自 `tpex_ex_rights`；CSV 與 `twse.db` 裡的仍是官方原始數字。

### 給排程任務讀的資料

開盤前、收盤後的報告任務可以直接讀網站上的 JSON，不必自己整理：

| 網址（接在網站網址後面） | 內容 |
|---|---|
| `data/latest.json` | 最新交易日 `date`、產生時間 `generated_at`、各資料是否已公布 `available`（例如 `margin: false` 表示融資融券還沒出來）、除權息預告 |
| `data/days/<年>/<日期>.json` | 單日報告：大盤、市場寬度 `breadth`、三大法人、融資融券、排行 `lists`、月營收排行 `revenue`、類股、注意 / 處置股、技術訊號 `signals`（`new_high`、`new_low`、`golden`、`death`、`volume_up`、`volume_down`；`volume` 是爆量上漲加下跌，保留給舊的讀取程式） |
| `data/summary/<代號>.json` | 個股摘要（約 3 KB，上市、上櫃都有，`market` 標示是哪一個）：最新行情、均線（還原 `ma` 與原始 `ma_raw`）、60 日高低（還原收盤 `high_60` / `low_60` 與原始盤中 `range_60`）、風險指標 `risk`（ATR、波動率、回檔、相對大盤；`rs_index` 是比較的指數）、三大法人與連買連賣天數、5 / 20 日法人合計、融資融券與融資使用率、當沖比率 `day_trading`、借券賣出 `sbl_short`、千張大戶 `shareholding`、最新一季財報 `financials`（含淨利 `net_income`、歸屬母公司權益 `equity`、單季 / 近四季 ROE `roe` / `roe_4q`）、本益比（配股後已修正，見上方說明）、月營收（年增、月增、累計）、注意 / 處置、除權息預告、最近 20 天走勢；`basis` 欄位說明哪些數字用還原權息價 |
| `data/industry/<產業別>.json` | 同業比較（每個產業一份，例如 `data/industry/半導體業.json`，網址要編碼）：`fields` 是欄位名稱、`rows` 每檔一列，依近 12 月營收由大到小；只有最新交易日有交易、有產業別的股票 |

建議任務先讀 `latest.json`，確認 `date` 是當天、需要的資料 `available` 為 true，再讀其他檔案，
避免把前一天的數字當成今天的。自選股清單放在任務那一端就好：每一檔股票都有摘要，
所以網站上看不出你追蹤哪些股票。

有設定 `DISCORD_WEBHOOK_URL` 的話，每天產生新報告時會送一則摘要和大盤 K 線圖到 Discord，附上網頁連結。

> **注意**：GitHub Pages 網站是公開的，就算 repo 設為私有也一樣，任何知道網址的人都看得到。
> 報告內容只有證交所、櫃買中心等機構的公開資料，但不要把個人持股之類的資訊放進報告。

每天的報告存在 `site/data/days/<年>/<日期>.json`；回補歷史資料後，下次產生報告時會自動補上那些日子的報告。
個股頁的資料（`site/data/stocks/<代號>.json`，每檔一個）、個股摘要、同業比較與 `latest.json` 每次發布時從 CSV 重新產生，不進 git；
網頁點到哪一檔才下載哪一檔，一檔一年約 20 KB（壓縮後更小）。
個股資料依 CPU 數開多個程序平行產生（每個程序自己讀資料庫、寫自己那幾檔，個股清單和同業比較依代號順序合併，輸出跟一個程序時完全一樣），
預設最多 8 個；記憶體小的機器（例如 4 GB 的 NAS）可以用環境變數 `STOCK_DATA_WORKERS` 設更少，設 1 就不另外開程序。
本機（16 執行緒）2,679 檔的時間和最高記憶體（所有程序加總）：

| 程序數 | 時間 | 記憶體 |
|---|---|---|
| 1 | 約 3 分鐘 | 約 50 MB |
| 2 | 79 秒 | 約 120 MB |
| 4 | 44 秒 | 約 200 MB |
| 8 | 27 秒 | 約 360 MB |
| 16 | 25 秒 | 約 670 MB |

每多一個程序約多 40 MB；`report.py` 的主程序另外約 160 MB；4 個程序時整個 `report.py` 量到最多約 310 MB。

在本機產生與預覽：

    pip install requests matplotlib
    python scripts/report.py                          # 產生報告資料
    python -m http.server --directory site            # 開 http://localhost:8000 預覽
    python scripts/report.py --notify 2026-10-29      # 送 Discord（需設定環境變數 DISCORD_WEBHOOK_URL）

### 自選股訊號腳本（給排程任務用）

`scripts/signals.py` 讓排程任務 clone repo 後直接算出自選股的訊號矩陣、⭐ 個股的價位地圖與技術／籌碼數字、
持股的停損停利線，以及訊號的後續驗證，任務只要讀結果、搜尋新聞、寫文件。
只讀 `data/` 的 CSV（不必等網站報告產生）、不連網、只用標準函式庫（不用 pip install），**不在 GitHub Actions 裡跑**，不增加 Actions 時間。

只 clone 需要的資料夾（今年＋去年），幾秒就好；repo 改回私有後 clone 網址要帶有讀取權限的 token：

    git clone -q --depth 1 --filter=blob:none --no-checkout https://github.com/joy40217/TWSE-daily repo
    cd repo
    git sparse-checkout set --no-cone /scripts/ /data/taiex/ /data/tpex_index/ /data/holiday_schedule/ \
      /data/ex_rights_forecast/ /data/tpex_ex_rights_forecast/ \
      /data/stock_day_all/2026/ /data/tpex_stock_day_all/2026/ ...   # 其他資料集同理，見 signals.py 開頭說明
    git checkout -q

    python scripts/signals.py --date auto --watch 2330,2317,0050 --star 2330 \
      --holdings holdings.json --backtest --out out/

| 參數 | 說明 |
|---|---|
| `--date` | `auto`＝`data/taiex/` 最新的交易日，或 `YYYY-MM-DD` |
| `--watch`、`--star` | 自選股、⭐ 特別關注的代號（逗號分隔） |
| `--holdings` | 持股 JSON `[{"code": "2330", "cost": 1050.5}, ...]`（代號可以不在自選股裡） |
| `--backtest`、`--backtest-days` | 另外輸出訊號驗證（預設回測 120 個交易日） |
| `--universe` | `watch`（預設）或 `all`（全部上市櫃，只用於回測研究） |
| `--out` | 輸出資料夾，預設 `out/`（不進 git） |

輸出 `signals_<日期>.json`（`ready` 資料就緒檢查、`market` 大盤、`matrix` 17 欄訊號矩陣與 `matrix_md`、`stocks` 每檔指標、
`star`、`holdings`）與 `backtest_<日期>.json`（`stats` 依方向、依訊號類型的 1／5／10 日後相對大盤報酬與命中率，
`weekly` 給週報用：第 5 個交易日落在本週的訊號、也就是大多是上週出現的訊號，5 日後的驗證結果），各有一份 `_latest` 複本；stdout 只印一行摘要。

持股的出場線每天拿「前一天的線」比：收盤跌破是 ⏳ 待確認（`pending`），之後一直跟**被跌破的那條線**比，
收盤還在線下是 ❌ 已觸發（`triggered`），站上去才算站回（`recovered`）；這段期間 `exit_line` 顯示被跌破的線，
依當天收盤重算的線在 `recalc_exit_line`。
結束代碼 0＝完成；2＝當天必要資料（行情、法人、融資融券、指數）還不齊，或 `--date auto` 時今天的資料還沒 commit
（`ready.stale`），等幾分鐘重新 clone 再跑；1＝程式錯誤。

均線、60 日高低、連買連賣、5／20 日法人合計跟網站的 `data/summary/<代號>.json` 算法相同（還原權息共用 `build_db.adjust_factors()`）；
`爆量`、`量縮` 的 20 日均量不含當天；收盤剛好等於之前 59 天的最高（最低）收盤也算 60 日新高（新低），
格子寫成 `● 新高（11/6）`，括號是上次出現那個價格的日子（60 天完全沒動的股票不算）。自選股和持股只在指令參數和任務那一端，不會進 repo 或網站。
測試：`python -m unittest scripts/test_signals.py`（本機有 `site/data/summary/` 時會順便逐檔對網站的數字）。

### 訊號長期可靠度

`scripts/reliability.py` 用 `data/` 全部歷史（2015 起）回測上面每一個訊號，看哪些訊號在不同年份、不同盤勢都站得住。
訊號直接呼叫 `signals.py` 的同一套規則（測試會逐筆比對兩邊產生的事件），一樣只讀 CSV、不連網、只用標準函式庫，在本機跑，不在 GitHub Actions 裡跑：

    python scripts/reliability.py --workers 3 --out out/

| 參數 | 說明 |
|---|---|
| `--from`、`--to` | 回測期間，預設 `data/taiex/` 第一天到最新交易日 |
| `--workers` | 同時跑幾年（預設 2）；每個程序約用 0.9 GB 記憶體，3 個程序全部跑完約 5 分鐘 |
| `--min-n` | 逐年統計時，筆數少於這個數字的年份不算進「有優勢的年數」（預設 30） |
| `--fee`、`--tax` | 買進角度的手續費（買、賣各收一次，%）與證交稅（%），預設 `0.1425`、`0.3`；有手續費折扣可以自己改 |
| `--min-lots` | 策略只看前 20 日平均成交量至少這麼多張的股票（預設 500） |
| `--split` | 策略的驗證期從這一年開始，之前是訓練期（預設 `2023`） |
| `--out` | 輸出資料夾，預設 `out/`（不進 git） |

- 對象是上市櫃普通股（4 位數、不是 0 開頭的代號），不含 ETF、ETN、受益憑證、TDR
- **基準**是同一段期間「每天每一檔」的 1／5／10 日後相對大盤報酬：偏多訊號的命中率要高過「跑贏大盤」的比例、
  偏空訊號要高過「跑輸」的比例才算有用，差多少就是**優勢**（百分點）。只看命中率會誤判，因為大部分股票本來就跑輸大盤
- 依年份（`by_year`）、依盤勢（`by_regime`：訊號當天所屬大盤在季線上 `up`／下 `down`）分開統計，
  `consistency` 是筆數夠的年份裡有幾年優勢為正；`first` 只算新出現的訊號，`by_direction` 把同一天同一檔同方向的訊號合併成一筆
- **命中率、優勢不是買進的勝率**：它們比的是「有沒有跑贏大盤」，而且從訊號當天收盤起算（實際上收盤後才看得到訊號）。
  另外算一組**買進角度**（每一格的 `buy`）：訊號隔天開盤買、持有 1／5／10 個交易日（買進當天算第 1 天）收盤賣，
  用還原權息價（配息算進報酬），扣掉買賣手續費與證交稅後的賺錢機率（`win_rate`）、平均與中位數報酬，
  也跟「每天每檔都隔天開盤買」的基準比；沒考慮漲停買不到、成交量不夠
- **策略**（`strategies`）：把訊號組合起來（例如「新高● ＋ 法人連買」「新高● ＋ 月營收年增 > 0」「新低● ＋ 連跌 ≥ 5 天 ＋ 爆量跌」），
  再加上技術指標的進場條件（`scripts/technical.py`：連 3 紅K、連 3 黑K後紅K、突破月線／季線、回測月線、黃金交叉 5/20、20/60、
  均線多頭排列、KD 低檔黃金交叉、MACD 柱翻正、RSI 回升到 30 以上、突破 20 日高點、突破／跌破布林通道，以及幾個加上季線或營收的組合），
  清單在 `STRATEGIES`，持有 5／10／20／60 天，只看成交量夠的股票，跟「成交量夠的每天每檔」比。
  進場分兩種：`open` 隔天開盤買；`close` 訊號當天收盤買，只算收盤前就知道的條件（價格、成交量、已公布的月營收；
  法人買賣超收盤後才公布，不能當天收盤買）。月營收規定次月 10 日前公布，所以 M 月的營收從 M+1 月 11 日起才拿來用。
  結果分**訓練期**（`--split` 以前）與**驗證期**：條件是看著整段結果想出來的，驗證期也成立、多數年份贏基準的才比較可信
- 每年分開載入（往前多載 300 個交易日，跟每天跑 `signals.py` 一樣），所以記憶體不會隨年數變大

輸出 `reliability_<結束日>.json`（完整數字）與 `reliability_<結束日>.md`（5 日後的排行、買進角度、策略、逐年優勢、盤勢對照），各有一份 `_latest` 複本。
測試：`python -m unittest scripts/test_reliability.py`。

### 投資組合回測

`scripts/portfolio.py` 把上面幾個策略當成真的操作：固定資金、最多同時持有 N 檔、每天依規則進出場，算出整條資金曲線。
一樣只讀 CSV、不連網、只用標準函式庫，在本機跑：

    python scripts/portfolio.py --workers 4 --out out/

參數跟 `reliability.py` 相同（`--from`、`--to`、`--workers`、`--fee`、`--tax`、`--min-lots`、`--split`、`--out`），
另外 `--slip` 是買、賣各一次的滑價（%，預設 `0.1`），`--slots` 是最多同時持有幾檔（預設 `10`，可以給 `5,10,20` 一起比，變化數會變三倍）。

- **進場條件 × 出場條件**全部組合都跑，分兩組（清單在 `GROUPS`）：
  - 順勢（新高、突破均線、回測月線、黃金交叉、均線多頭排列、MACD 柱翻正、突破 20 日高點、突破布林上軌、連 3 紅K…）配
    持有 20／60 天、停損 10%、移動停利 15%（從持有期間最高收盤回落）、跌破 10 日線／月線／季線、死亡交叉 5/20、
    連 3 黑K、KD 死亡交叉、MACD 柱翻負（沒寫天數的最多 60 天），以及較長的持有 120／250 天、跌破季線（最多 120／250 天）、
    移動停利 15%（最多 250 天）
  - 逆勢（新低 ＋ 爆量跌、連跌 ≥ 5 天、連 3 黑K後紅K、KD 低檔黃金交叉、RSI 回升到 30 以上、跌破布林下軌）配
    持有 5／10／20 天、停利 10%／停損 10%、跌破 5 日線、KD 死亡交叉（最多 20 天）
  - 每個組合再分當天收盤買／隔天開盤買（法人類條件只能隔天開盤買）、有沒有**大盤濾網**（所屬大盤在 60 日均線下不開新倉）
  - **基本面篩選**（`scripts/fundamentals.py`）：只買通過篩選的股票，跟沒篩選的同一組合逐一比較
    - 品質：近四季 ROE ≥ 10%、營業利益率 > 0、負債比 < 60%（金融業沒有營業利益率、負債比也高，自然排除）
    - 品質 ＋ 成長：再加最近 3 個月營收年增率平均 > 0
    - 品質 ＋ 價值：再加本益比 0～20（每天的本益比，虧損的沒有本益比）
    - 有篩選的只配幾個較好的出場條件（`SCREEN_EXITS`：順勢配持有 60 天、跌破季線、停損 10%，逆勢配持有 20 天）
  - **選股範圍**：全部成交量夠的股票，或只在**市值前 150 大**、**前 50 大**裡挑（接近 0050＋中型 100、0050 的範圍；
    上市櫃一起排名，0050 只有上市）。市值 ≈ 當天的股價淨值比 × 已公布最新一季的歸屬母公司權益（＝股價 × 股數，不用管面額），
    每天依當天的名次決定能不能買。大型股範圍只配沒有基本面篩選的組合，跟全部股票的同一組合逐一比較
  - **處置股不買**：沒有基本面篩選的組合都分「可買」「不買」兩種跑。當天收盤買的，當天在處置期間就不買；隔天開盤買的，
    隔天在處置期間（當天收盤前已公布）就不買；已持有的照規則出場。處置股要預收款、每 5 或 20 分鐘才撮合一次，
    回測假設的成交價最不可靠，用這個選項看策略是不是靠處置股賺錢
  - **每月換股**：每月第一個交易日收盤，在選股範圍內挑通過篩選、ROE 最高的 N 檔（沒篩選就是範圍內全部成交量夠的股票），
    掉出名單的賣掉、新進名單的買進，已持有的不動；不看技術訊號，用來判斷優勢是來自篩選本身還是技術進場
  - 要加新的條件：進場條件加在 `reliability.py` 的 `STRATEGIES`（技術指標在 `technical.py` 的 `entry_feats`），
    出場條件加在 `portfolio.py` 的 `EXITS`（技術指標旗標在 `technical.py` 的 `exit_flags`），再放進 `GROUPS`
- 每次買進用「當下總資產 ÷ N」，同一檔不重複持有；符合條件的比空位多時依策略的排序挑（營收年增率高的、20 日漲幅大或跌幅大的優先）
- **漲停買不到**（當天收盤買遇到收盤漲停、隔天開盤買遇到開盤漲停就換下一檔）、**跌停賣不掉**（隔天再賣）、停牌不交易（連續停牌 20 個交易日，例如下市，就以最後收盤價出場，不然會永遠佔一個名額）；
  沒考慮處置股的分盤交易與預收款（可以選處置股不買）、全額交割股、成交量占比
- 持有期間的價格用交易所的**參考價**逐日串接（收盤 ÷（收盤 − 漲跌價差））：參考價已經算進除權息、減資、面額變更（分割）；
  冷門股中間有沒成交的日子、或歷史資料漲跌價差記成 0 時，退回用還原權息價（減資、分割也從參考價推導，見上方「還原權息價」）
- 績效：年化報酬、最大回撤、夏普值、逐年報酬、交易數、勝率、平均持股比例，跟兩個基準比：
  - **0050 買進持有**：追蹤臺灣50指數＝市值最大的 50 家上市公司（不含上櫃），依市值加權、沒有個股上限，
    每季（3、6、9、12 月）檢查成分股，台積電占一半以上
  - **等權持有**（每個選股範圍各一條）：每月初等權買進範圍內全部成交量夠的股票、不扣成本。同範圍的策略是在這些股票裡挑、
    每檔買一樣多，這個才是比較公平的比較對象；2016～2026 年大型權值股（尤其台積電）漲最多，等權的起跑點就比 0050 低很多
- 防止過度擬合：同一份資料試了很多組變化，挑「全期最好」的一定偏樂觀。報告依**訓練期**夏普值排序，
  再看訓練期最好的那組在**驗證期**排第幾，以及所有變化在兩段期間的名次相關（接近 1 才代表訓練期的排名有參考價值）；
  另外有「進場 × 出場」對照表，每格是訓練期 → 驗證期的夏普值
- 技術指標全部用還原價（開高低 ＝ 原始價 × 當天的還原因子）：紅 K／黑 K 是收盤高於／低於開盤；
  KD 是 9 日、MACD 是 12／26／9、布林通道是 20 日 ± 2 個標準差
- 季報（綜合損益表、資產負債表）**從法定公布期限的隔天起**才拿來用：Q1 5/16、Q2 9/1（用金融業較晚的 8/31 期限，比較保守）、
  Q3 11/15、年報隔年 4/1。損益表是年初累計，先換成單季再加總近四季；ROE ＝ 近四季歸屬母公司淨利 ÷ 最新一季歸屬母公司權益。
  季報 2015 年起才有，近四季要到 2016-04-01（2015 年報公布）才湊得滿；比較篩選效果時用 `--from 2016-04-01`，
  不然有篩選的變化前 15 個月都是現金，訓練期會被拉低。
  歷史季報是事後補抓的版本，少數公司更正過的數字會跟當時看到的不同

輸出 `portfolio_<結束日>.json`／`.md` 與 `_latest` 複本，在 `out/`（不進 git）。測試：`python -m unittest scripts/test_portfolio.py`。

### 策略選股

網頁的策略選股頁（`site/screener.html`、`screener.js`；收盤報告只放摘要），以及給排程任務讀的每日名單：幾組回測過的策略，每個都照回測規則**模擬持有**
（最多 10 檔、每檔一成資金、同一檔不重複持有），每天列出明天開盤要買的、今天出場的、目前持有的。
候選股票與模擬直接用 `portfolio.candidates`、`portfolio.simulate`，跟投資組合回測同一套。

| 分頁 | 進場條件（隔天開盤買） | 選股範圍 | 同一天太多檔時 | 出場 | 大盤濾網 |
|---|---|---|---|---|---|
| 新高＋營收成長 | 新高●＋營收年增≥20% | 市值前 150 大 | 營收年增率高的優先 | 從最高收盤回落 15%（最多 250 天） | 有 |
| 突破＋爆量 | 突破 20 日高點＋量比≥1.5 | 市值前 50 大 | 20 日漲幅大的優先 | 從最高收盤回落 15%（最多 250 天） | 沒有 |
| 黃金交叉＋營收 | 黃金交叉 5/20＋營收年增>0 | 市值前 150 大 | 營收年增率高的優先 | 持有 60 天 | 有 |
| 大型股新高 | 新高● | 市值前 50 大 | 20 日漲幅大的優先 | 持有 60 天 | 有 |

- 範圍是上市櫃普通股、前 20 日平均成交量 500 張以上；市值 ≈ 股價淨值比 × 最新已公布的股東權益，上市櫃一起排名；
  大盤濾網＝股票所屬的大盤（加權／櫃買指數）收在 60 日均線之下時不開新倉
- 模擬持股從 `screener.py` 的 `START`（2026-12-09 收盤）空手開始，每天都從那天重新模擬到最新交易日，結果前後一致；
  改了 `START` 或策略，之前保存的名單就跟新的模擬接不起來
- 全部隔天開盤買（收盤後才知道訊號）；開盤漲停的買不到，要到隔天才知道。出場跟回測一樣在訊號當天收盤賣，
  但收盤後才知道訊號，照著做是隔天開盤賣，價格會有差。跌停或停牌賣不掉的隔天再賣（標「該賣但賣不掉」），停牌滿 20 個交易日以最後收盤價出場
- 回測數字寫死在 `scripts/screener.py` 的 `STRATEGIES`（`python scripts/portfolio.py --from 2016-04-01` 的結果），換策略或重跑回測後要手動更新
- 每日 workflow 在產生報告後執行 `python scripts/screener.py`（約 20 秒，模擬期間越長越久；候選股票一年一段、兩個程序同時跑，
  記憶體不會一直變大；失敗也照樣發布網頁），輸出 `site/data/screener/<年>/<日期>.json` 和日期清單 `dates.json`（策略選股頁的日期選單用）並 commit 進 repo，保留每天的名單，
  之後可以用真實走勢檢驗回測。內容跟已經有的一樣（只差產生時間）就不重寫，22:23 那次不會多一個 commit
- 當天的本益比、淨值比（上市 `bwibbu_all`、上櫃 `tpex_bwibbu_all`）有缺就不產生名單（結束代碼 1）：少一個市場，市值排名會只排另一個市場
- 只用公開的市場資料；網頁上按 ☆ 加入自選只存在瀏覽器，自選股、持股不會出現在 repo 或網站上

輸出的 JSON：

| 欄位 | 說明 |
|---|---|
| `date`、`next_day`、`start` | 資料日、下一個交易日（要執行買賣的日子）、模擬起始日 |
| `market` | 加權、櫃買指數的收盤、60 日均線、是否在均線之上 |
| `strategies[]` | 每個策略：`buys` 明天開盤買、`sells` 今天出場（`entry`、`entry_price`、`close` 今天收盤、`reason` 實際觸發的出場條件、`ret` 報酬 %）、`holdings` 持有中（`entry` 買進日、`entry_price` 買進價（開盤價）、`ret`、`days` 持有天數、`days_left` 到持有上限還有幾天、`trail_price` 移動停利線、`unsold` 該賣但賣不掉、`idle` 連續停牌幾天）、`signals` 今天符合進場條件的（含因為滿檔、大盤濾網沒買的）、`trades` 最近 30 筆已出場（含買進價、出場日收盤）、`equity` 模擬報酬 % |
| `summary_md` | 給排程任務直接貼的 Markdown 摘要 |

報酬含配息、扣手續費、證交稅、滑價（持有中的未扣）。

排程任務讀名單：每日 workflow 18:23 觸發、抓資料加產生報告約 20～30 分鐘後 commit，所以任務在 19:00 以後執行就拿得到當天的名單（22:23 那次會再算一次，結果相同）。
只要多 sparse-checkout 一個資料夾，不用自己算：

    git clone -q --depth 1 --filter=blob:none --no-checkout https://github.com/joy40217/TWSE-daily repo
    cd repo
    git sparse-checkout set --no-cone /site/data/screener/2026/ ...   # 加在原本 signals.py 要的資料夾後面
    git checkout -q
    python -c "import json,glob; f=sorted(glob.glob('site/data/screener/*/*.json'))[-1]; print(json.load(open(f,encoding='utf-8'))['summary_md'])"

確認 `date` 是今天（還不是就表示當天的報告還沒跑完）；1 月初最新的檔案可能還在去年的資料夾，兩年都抓比較保險。

本機執行：`python scripts/screener.py`（最新交易日）或 `--date 2026-12-10`。測試：`python -m unittest scripts/test_screener.py`。

### 回補歷史資料

在 Actions 分頁手動執行「回補歷史資料」，填入開始 / 結束日期（結束日期留空 = 昨天）。
也可以在本機執行：

    python scripts/backfill.py 2025-01-01                     # 從 2025-01-01 補到昨天
    python scripts/backfill.py 2025-01-01 2025-12-31          # 指定區間
    python scripts/backfill.py 2025-01-01 --only institutional,margin   # 只補部分資料集

- 可回補上表中所有「網站」來源的資料集（上市與 `tpex_` 開頭的上櫃），以及從公開資訊觀測站回補月營收、季報
  （`--only monthly_revenue,income_statement,balance_sheet`，2016 年起約 20 分鐘；上櫃是 `tpex_monthly_revenue,tpex_income_statement,tpex_balance_sheet`）；
  集保股權分散、除權息預告沒有歷史資料可補。格式跟每日抓的完全相同
- 已存在的檔案會略過，中斷後重跑即可接著補
- 每次查詢間隔 3 秒，連續失敗 5 次（多半是被證交所、櫃買中心暫時封鎖）會自動停止
- 上市：每次查詢連同等待約 5～6 秒；每個交易日要查 10 個資料集，一年約 3 小時 25 分～4 小時、約 100 MB（git 壓縮後約一半以下）
- 上櫃：`--only tpex`（workflow 的 `only` 填 `tpex`）代表全部上櫃資料集。在本機每個交易日 8 個資料集約 30 秒、一年約 2 小時；
  GitHub 連櫃買中心常被中途斷線（回應不完整、連線被重設），要等待重試，一年約 2.5～3 小時，**一次補一年**
  （2017～2018 兩年一起補時超過上限，只補到 2018-08）。櫃買中心的查詢最多試 5 次，仍失敗的日子重跑同樣的區間就會補上
- `only` 留空會上市、上櫃一起補，一年約 5.5～6 小時，超過上限，**上市、上櫃要分開補**
- workflow 單次上限 350 分鐘，上市**一次補一年**；逾時被中止時不保證會提交，快到上限還沒跑完就手動取消（取消會先提交已補的部分），再用同樣設定重跑接著補
- 已經補過的年份只要補新增的資料集：`--only institutional_amount,sector_index,notice,disposition`，一年約 1 小時 20 分～1 小時 40 分，一次最多補三年
- 配股明細（`--only ex_rights_detail`）：只查已存的 `ex_rights` 裡有「權」的股票（每年約 120～160 次），2015 年起約 2 小時，一次補完；
  要先補好那段期間的 `ex_rights`
- 當沖、借券賣出（`--only day_trading,sbl_short`）：一年約 40～50 分鐘，一次可以補五、六年
- 2015 年 6 月起漲跌幅改為 10%，技術分析建議從這之後開始補

### 檢查證交所網站端點

    python scripts/check_rwd.py               # 測試日期 = 最近一個平日
    python scripts/check_rwd.py 2018-10-02    # 指定日期

或在 Actions 分頁手動執行「檢查證交所網站端點」（可填日期）。會測證交所幾個主要端點，以及每個上櫃資料集用到的
櫃買中心端點（含 OpenAPI），列出 HTTP 狀態、筆數、大小與耗時。GitHub 主機在國外，兩邊結果可能不同：
例如 2018-10-02 的上櫃行情在 GitHub 上一直回 403、本機正常。回補某一天一直失敗時，可以填那天的日期在兩邊各跑一次，
如果只有 GitHub 回 403，就在本機用 `backfill.py` 補那一天再 push。

### 轉成 SQLite 分析

    python scripts/build_db.py          # 只匯入新增、修改的檔案
    python scripts/build_db.py --full   # 刪掉重建

會在本機產生 `twse.db`（約 4 GB，`report.py` 跑過之後加上個股頁用的索引約 5 GB，不會進 git；一次只讀一個 CSV 檔就寫入，記憶體最多約 170 MB）。
第一次全部匯入本機約 4～5 分鐘；之後資料庫留在硬碟上，`report.py` 每次也是呼叫它，只匯入新增、修改的檔案，
每天一次的新資料約 1 分鐘（大部分是重算 `stock_day_adj`），沒有新資料約 10 秒；
`report.py` 建的索引也留著不必重建，整個 `report.py` 從約 8 分鐘降到約 4 分鐘（再加上平行產生個股資料約 2.5 分鐘）：

- 每個匯入過的檔案記在 `_build_files`（大小、修改時間、sha1、欄位）。大小和修改時間都沒變就跳過；
  有變再比對 sha1，內容相同（例如 git checkout 改了修改時間）只更新紀錄
- 新增、修改的檔案排在該資料集最後面時（新的一天、當月月營收重抓），刪掉舊列再接著寫入，列的順序跟全部重建一樣；
  改到前面的檔案、出現新欄位、檔名重複或新增、刪掉整個資料集時，只重建那一張表
- `stock_day_adj` 用到的四張表（上市、上櫃日 K 和除權息）有變動才整張重算（約 45 秒）
- 沒有 `twse.db`、`build_db.py` 改過（`_build_info` 記著它的雜湊）或上次更新中斷時，自動全部重建
- GitHub Actions 每次都是新機器、沒有舊資料庫，所以每次都是全部重建

每個資料夾一張表，欄位都存成文字，另有 `_key` 欄是日期；
`stock_day_adj` 是整理好的上市、上櫃日 K，價格已轉成數字並附上還原權息價格（adj_open / adj_high / adj_low / adj_close），
`market` 欄是「上市」或「上櫃」；上櫃轉上市的股票代號不變，兩邊的日 K 接在一起。

    SELECT date, adj_open, adj_high, adj_low, adj_close, volume
    FROM stock_day_adj WHERE code = '2330' ORDER BY date;

還原價除了除權息，也還原減資、面額變更（分割）：這兩種不在 `ex_rights`、`tpex_ex_rights` 裡，從每天的參考價推導
（規則見上方「還原權息價」，`build_db.ref_events()`）；冷門股中間沒成交或漲跌價差記成 0 的那幾次推不出來，仍會跳空。

## 新增資料集

在 `scripts/fetch.py` 的 `DATASETS` 加一行：

- 網站來源、每天一份：寫一個 `函式(日期) -> list[dict]`，登記為 `{"by_day": 函式}`，回補也會自動支援；
  一次一個月（`{"by_month": 函式}`）、一段期間（`{"by_range": 函式}`）的也一樣
- 上櫃版本用 `tpex_` 加上市資料集的名稱、欄位轉成跟上市版相同，個股頁（`stock_data.py`）就會自動合在一起
- OpenAPI 來源：登記為 `{"url": ..., "mode": "monthly" 或 "snapshot"}`
- 每季一份：寫一個 `函式(年, 季) -> list[dict]`，登記為 `{"by_quarter": 函式}`；每週只有最新一份：`{"weekly": 函式}`，函式回傳 `(日期, rows)`
- 不是證交所的來源可加上 `"optional": True`，連不上時只顯示警告
