# AGENTS.md — CodeShow 專案開發規則與驗收門禁

本專案為部署於 Google Apps Script（`Code.gs` 透過 `HtmlService.createTemplateFromFile("Index")` 輸出）的單一檔案 Vue 3 教學 SPA（`Index.html`）。修改 `Index.html` 前後請務必遵守以下規範：

## 1. 開發紅線（針對 GAS `HtmlService` 與跨網域 `<iframe>`）
1. **HTML / Vue 模板屬性內禁止裸 `<` 與 `->`**：
   不可在 `:class`、`:title`、`placeholder` 等 HTML 屬性寫裸 `<`（如 `< 12`、`i < 5`）或 `->`；請改寫為 Vue `computed`（例如 `isCarbonFontShrunk`）、`&lt;` 或 Unicode `➜`。
2. **`<script>` 內禁止 `</` 字串拼接、`</script>` 與 `document.write`**：
   不可在 `<script>` 內使用 `document.write(...)`、`<\/script>`，或以字串／正則拼接 HTML 關閉標籤（例如 `` `</${tag}>` ``、`</span>`）；需要動態拆行或包覆節點時，一律使用純 DOM API（`createElement`、`cloneNode`、`createTextNode`）。
3. **所有 `localStorage` / `sessionStorage` 讀寫必須有例外保護**：
   系統執行於 GAS 跨網域 `<iframe>`，無痕或封鎖第三方儲存空間時會拋出 `SecurityError`。所有存取都必須使用 `safeGetStorage` / `safeSetStorage`，或包在 `try { ... } catch (_) {}` 內，禁止於 `setup()` 頂層裸呼叫。
4. **雙處除錯介面同動原則**：
   題庫逐行除錯彈窗與自由練習沙盒若涉及彈窗控制、鍵盤 `Esc` 或共用除錯邏輯修改，兩處須同步檢視。

## 2. 改完必跑自動化門禁（不可跳過）
每次修改 `Index.html` 後、提交 Git 或回覆使用者前，**必須執行**以下指令並確認全數通過（`exit code 0`）：

```bash
python3 scripts/check_codeshow.py
```

若本次修改涉及 UI 版面、Carbon 圖片渲染或 Canvas 繪圖，建議另外使用無頭瀏覽器實際開啟確認畫面與匯出圖片正常。
