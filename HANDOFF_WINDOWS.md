# N6705C-SEQ　Windows 版交接文件

通用設計見 `HANDOFF.md`；本文只講 Windows 散佈、已知問題與實機驗收清單。最後更新：2026-12-28。

## 1. 散佈形式與環境需求

| 形式 | 位置 | 需求 | 用法 |
|---|---|---|---|
| exe（onedir zip） | GitHub Release `N6705C-SEQ-<版本>-windows-x64.zip` | Edge WebView2 Runtime（Win 11 預裝） | 解壓 → `N6705C-SEQ.exe`（GUI）／`n6705c-seq-cli.exe` |
| 原始碼直跑 | repo 根目錄 | Python 3.11+、WebView2 Runtime | 雙擊 `N6705C-SEQ.bat`（自動建 `.venv` 並驗 `import n6705c_seq`） |

離線電腦需另裝 [WebView2 Standalone（offline）Installer](https://developer.microsoft.com/microsoft-edge/webview2/)。自訂入口（如 `run.py`）必須保留 `if __name__ == "__main__": multiprocessing.freeze_support()`，避免 VISA 子行程探測重開 GUI。

## 2. 打包與發版（exe）
- 本機（Windows）：`pip install -e ".[build]"` → `.\packaging\build.ps1`（建置 → `--demo` 與 60 s 逾時 `--selftest` → 產 zip）。
- CI（`.github/workflows/ci.yml`）：改 `pyproject.toml` version → 推 `v*` tag（須與 version 一致，CI 會檢查）自動建 Release。無程式碼簽章，SmartScreen 會警告。
- `v0.2.0` 目前為 pre-release（Latest 為 `v0.1.3`），通過 §5–§6 驗收後執行 `gh release edit v0.2.0 --prerelease=false --latest` 轉正式。

## 3. Windows 已知問題與診斷
1. **系統 VISA 損壞導致程式直接崩潰**（`viOpenDefaultRM` access violation，常見於僅裝 IVI 共用元件 `visa32.dll` 而無廠商實作）：
   - `core/transport.py` `_native_backend_safe()` 以子行程探測（8 s 逾時、快取），失敗則退回 `@py`（僅 LAN 可用；USB 須裝完整 Keysight IO Libraries／NI-VISA，或改 WinUSB 驅動搭配 `pyvisa-py`+`pyusb`，後者未實機驗）。
   - 診斷：`python -X faulthandler -c "import pyvisa; pyvisa.util.get_debug_info()"`。
2. **USB 找不到設備（待實機判讀）**：若 Connection Expert 看得到 `USB0::...` 但本程式找不到，看「測試連線」錯誤中的 `tried backends`：
   - `['@py']` ＝ 原生 VISA 探測誤判（可跑 `python -c "import time,pyvisa;t=time.time();rm=pyvisa.ResourceManager('');print(rm,time.time()-t);print(rm.list_resources())"` 核對耗時）。
   - `['', '@py']` 皆失敗 ＝ 另查驅動或權限。
3. **搜尋儀器**：子行程合併掃描原生與 `@py`（20 s 逾時、濾除 ASRL、只送 `*IDN?`）；打包 exe 內尚未實機驗證。
4. **PyInstaller 細節**：spec 須排除 `pyvisa_py.testsuite`；`build.ps1` 以絕對路徑啟動 exe（避開 UNC 路徑下 PowerShell 5.1 誤判）。

## 4. 尚未驗證（Windows 總覽）
- 實機 LAN／USB 連線、「測試連線」與「搜尋儀器」（含打包 exe 子行程掃描）。
- 乾淨 Windows 11 上驗證 CI Release zip（GUI、WebView2 `prefers-color-scheme`／`zoom`）。
- `tests/analysis/test_server_regressions.py::test_save_waiting_for_target_lock_is_cancellable`（Parallels Win 11 曾約 30–40% 報 `WinError 10054`）重複 30 次零失敗。

## 5. Windows 端到端驗收清單：分析分頁（未實機驗）

契約見 `docs/analysis-contract.md`。先決條件：`ANALYSIS_ENABLED = True`（預設）之 exe 或 `python -m n6705c_seq.webgui`。

| # | 項目 | 操作 | 通過條件 |
|---|---|---|---|
| 1 | iframe 開啟 | 切到「分析」分頁 | Viewer 正常載入、無空白／連線失敗／CSP 錯誤 |
| 2 | bridge | 進出分析分頁 | `analysis_enter` 成功，離開後 `analysis_leave` 回到 idle |
| 3 | 原生開檔 | 點開主檔／取消 | 跳出原生開檔對話框，可讀檔；取消不顯示錯誤 toast |
| 4 | 原生另存 | 四類匯出另存／取消 | 預設檔名正確；取消不留半成品 |
| 5 | 匯出 PNG | 匯出目前波形 | PNG 可開啟且與畫面一致 |
| 6 | 匯出 HTML 報告 | 匯出報告 | Edge 直接開啟可讀 |
| 7 | 匯出 Marker JSON | 匯出再匯入 | JSON 可解析並還原 Marker |
| 8 | 匯出 CSV | 全範圍匯出／中途取消 | 前 4 行為標題、Sampling Period、3 欄標籤，列數正確；取消無 `.part` 殘留 |
| 9 | 唯讀安裝位置 | 解壓至唯讀目錄（如 `C:\Program Files\`）以一般使用者執行 | 可開檔與匯出；快取與偏好寫至 `%LOCALAPPDATA%`，不寫安裝目錄 |
| 10 | 電源互斥 | 分析分頁開啟時查看電源按鈕 | 執行／全部關閉反灰，無法啟動電源控制 |
| 11 | 來回切頁 | 分析 ↔ 上電時序切換 | 每次正確 enter／leave、按鈕恢復、無殘留 toast |
| 12 | 關窗 | 分析中關窗 vs 電源執行中關窗 | 分析中 10 s 內結束且無殘留 exe；電源執行中拒關並提示 |
| 13 | 重啟快取 | 關窗重開同一檔 | 無錯誤視窗且快取命中 |
| 14 | 防毒 | 首次開檔與大檔快取 | 防毒未隔離 exe／DLL／`viewer.html` |
| 15 | 刪快取與鎖檔 | 關窗刪快取再開；模擬快取被占用 | 重建成功；單一目錄 `PermissionError` 跳過不影響 `/open` |

回報格式：逐項註明通過／失敗／未測＋Windows／WebView2 版本、是否唯讀安裝、防毒名稱；失敗附錯誤文字與 `%LOCALAPPDATA%` 日誌。

## 6. Windows 端到端驗收清單：即時錄製（未實機驗）

`RECORD_ENABLED = True`（預設）；先用 Demo 驗 UI，再接 N6705C 驗 USB／LAN。

```powershell
python -m pip install -e ".[build]"
.\packaging\build.ps1
$gui = (Resolve-Path ".\dist\N6705C-SEQ\N6705C-SEQ.exe").Path
Start-Process -FilePath $gui -Wait
# 檢查 exe 內含 record 模組：
pyi-archive_viewer -l -r $gui | Select-String 'n6705c_seq.record'
```

| # | 項目 | 操作 | 通過條件 |
|---|---|---|---|
| 1 | 旗標關閉 | 暫改 `RECORD_ENABLED = False` 重建測試 | 錄製入口隱藏，分析功能正常（測完改回 `True`） |
| 2 | 開始／停止 | 選機台通道開始錄製後停止；另測取消另存 | 顯示錄製／預覽，停止收尾完成才回 idle；取消不留暫存檔 |
| 3 | `.part` 與發布 | 錄製並停止後改名／刪檔 | 發布 `.dlog`＋`.dlog.json`（`complete=True`），`.part` 消失，無殘留檔案鎖 |
| 4 | 檔案鎖失敗 | 他程式鎖住目標檔再停止；解鎖重試 | 失敗提示錯誤、不標完成；解鎖後可重錄發布 |
| 5 | 零筆不發布 | 長週期開始後立刻停止（0 筆） | 回 `no_recording`，不發布且不覆蓋既有舊檔 |
| 6 | 錄製中關窗 | 錄製／收尾時按關窗，完成後再關 | 進行中拒關並提示；完成後正常關閉無殘留 exe |
| 7 | 三方互斥 | 錄製 vs 電源執行 vs 分析檢視 | 不可同時進行，停止收尾後才恢復 |
| 8 | exe record 匯入 | 檢查 archive 清單並用 exe 跑 Demo 錄一輪 | 含 `contracts/backend/dlogfile/snapshot` 且無 `ImportError` |
| 9 | Defender 鎖檔重試 | 開啟即時防護錄大檔並立刻停止 | 發布成功、`.dlog` 可讀、`complete=True`、無 `.part`（記錄耗時與重試） |

## 7. 開發環境筆記（Parallels ARM64 Win 11 VM）
- 專案位於 UNC 共享路徑（`\\psf\Home\Desktop\claude-cowork\N6705C-SEQ`）；開發 venv 須放本機磁碟（`C:\Users\lianshi\venvs\n6705c-seq`，Python 3.12.8 x64，預設編碼 cp950，無 `py`/`git`/`node`）。
- 執行指令：`& "$env:USERPROFILE\venvs\n6705c-seq\Scripts\python.exe" -m pytest -q --timeout=120`。
