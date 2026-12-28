# N6705C-SEQ　交接文件

多台 Keysight N6705C（及 E36441A）的上電時序工具：讀 CSV 表或 ARB List 波形，依序輸出。設計兩台（8 通道），程式不限台數。

最後更新：2026-12-28　`main` `d07a62c`（PR #65–#80 全部合併完成，無未合併 PR）。`pytest` 2603 過／7 跳過；`node --test` 120 過；GUI 為 pywebview。細節看 git log；本檔只留接手需要的事實。

| 區塊 | 狀態 |
|---|---|
| CSV 上電時序 | 單台單通道、N6785A CH1＋CH3（空接）、MY56010362 N6752A 擷取實機通過；帶載、跨台同步未量（§4、§5） |
| ARB List 模式 | 已解鎖（`LIST_VERIFIED=true`），N6781A 驗過 7 種波形；H 剩 4 通道 `align`／帶載 `sinebw`，I 後半未開工（§9） |
| E36441A | 程式與驗證腳本完成（含 T6 安全與唯讀 `OUTP:DEL:RISE?` 探測），核心假設未實機驗（§10） |
| 離線分析報告（第三分頁） | 已啟用（`ANALYSIS_ENABLED=True`，`CACHE_VERSION=2`）；Windows 11 實機未驗（§11） |
| 搜尋儀器 | USB 實機通過；LAN、Windows 未驗（§12） |
| 即時紀錄 | 已啟用（`RECORD_ENABLED=True`，預設 ELOG）；USB 實機通過，LAN／≥1 h 未驗（§13） |
| 審查修復與 UI 主題 | PR #31–#80 全部完成並合併（§14、§15） |

## 0. 先讀這幾件事

1. 儀器控制核心 `n6705c.core` **已複製進本專案**（`src/n6705c/core`），不依賴也不改舊專案 `../N6705C-APP`；核心修正需手動同步（§13.5）。
   - ⚠️ 同一 Python 環境**不要 editable 安裝 `n6705c-app`**（同名 `n6705c` 會覆蓋本專案）。`python3 -c "import n6705c; print(n6705c.__file__)"` 應指向本專案 `src/`。
2. 舊專案 `HANDOFF.md` 是儀器行為的權威來源：§3.1（`*TRG`）、§3.9（多機不同步）、§4.0（實機發現）。
3. 遠端：<https://github.com/vboys60-dev/N6705C-SEQ>（`main`）。換機器 `pip install -e ".[dev]"`。
4. 使用者用繁體中文；**每個功能／Track 等使用者說「開工」才動程式碼；commit／push／PR／merge 都等使用者明說。**
5. `hw_arb_results/`、`hw_list_results/` 為實機輸出資料夾，不要 commit。
6. 新工作一律從 `main` 開。本機殘留分支 `test/record-enabled` 可刪（等使用者同意）。
7. **2026-12-28 使用者裁決**：LOD 邊界峰值暫不修改；E36441A `OUTP:DEL:RISE?` 先於 `hw_e36441a_check.py` 唯讀實機探測、暫不硬性拒絕；根目錄 `報告分析升級版/` 維持不動。

## 1. 安裝與常用指令

```bash
pip install -e ".[dev]"
PYTHONPATH=src python3 -m pytest -q -p no:cacheprovider
node --test tests/js/*.test.js    # 須用 glob，目錄形式會失敗
n6705c-seq check examples/powerup.csv [--suggest-out fixed.csv]
n6705c-seq run plan.csv --demo --yes
n6705c-seq run plan.csv --resource <VISA1> --resource <VISA2> [--hold-dc]
n6705c-seq-gui                    # 或雙擊 N6705C-SEQ.command／.bat
```

結束碼：0 正常；1 中止／錯誤；2 CSV 有誤；130 Ctrl-C。`run` 預設問 `[y/N]`，`--yes` 跳過。

## 2. CSV 格式

欄位：`enabled,name,delay_ms,low_v,high_v,rise_ms,hold_ms,fall_ms,current_limit_a,sense`（後兩欄可省略／留空；範例 `examples/powerup.csv`）。
- `current_limit_a` 留空＝不寫入限流、**沿用儀器目前設定**（不是不限流）；填了須有限且 `> 0`。所有時間／電壓須有限且 ≥ 0。
- `sense`：`""`／`2wire`／`4wire`；HIGH 頻寬＋2wire 拒絕；E36441A 填感測線拒絕。
- **列順序即通道號**：第 1–4 列＝機台 1 CH1–4，第 5–8 列＝機台 2；停用列須留佔位。

## 3. 架構

| 路徑（`src/n6705c_seq/`） | 責任 |
|---|---|
| `plan.py`、`form.py` | CSV 讀寫（`atomic_text`）、驗證、建議分配、時間軸、GUI 表單 |
| `execute.py` | `run_plan` → `run_functions`（CSV／List 共用）：預檢 → 開輸出 → load → 每台 `INIT:TRAN` → 等待／擷取 → 關輸出；`connect_group` |
| `listplan.py`、`synth.py`、`list_form.py`、`web_list.py`、`web/list.js` | ARB List 模式（§9） |
| `e36441a.py` | E36441A（§10） |
| `cli.py`、`webgui.py`、`web_seq.py`、`web/`、`i18n.py` | CLI、pywebview 殼、bridge、前端；字串 `STRINGS={key:(中,英)}` |
| `analysis/`、`record/`、`web_record.py` | 離線分析與即時紀錄；`analysis/*` 僅准 import stdlib、`numpy`、`n6705c_seq.analysis.*` |

另有 `scripts/hw_*.py`（實機量測腳本）、`packaging/`（PyInstaller）、`.github/workflows/ci.yml`（3 OS × py3.11/3.13＋`build-windows`）。

## 4. 關鍵設計決定

- **延遲折進 `start_time`，`ChannelFunction.delay` 保持 0**（避免雙重延遲，測試守著）。
- **開輸出前全檢**：所有驗證在開任何輸出前完成；例外或停止走 `all_outputs_off()` 並讀回 `OUTP?`，未關丟 `OutputsNotConfirmedOff`（`OUTP?` 是命令狀態，非實際軌壓）。
- **跨台時間差**：ARB 在 `INIT:TRAN` 當下起跑、不等 `*TRG`（F.1.1.0 實測），故每台一道 `INIT:TRAN (@全部通道)`，同台差 < 0.15 ms、跨台估 0.2–2 ms（`TRIGGER_SKEW_SECONDS=2e-3`，**未量**）；延遲差 < 2 ms 標警告，`suggest_assignment` 建議換槽（使用者須自行改接線）。
- **不支援查詢會 timeout**（`--timeout` 預設 10000 ms）；雙寬 N6785A 佔兩槽（CH1、CH3），`probe()` 用 `SYST:CHAN:MOD? (@n);:SYST:ERR?` 一次探測避免等逾時。
- **N6752A（F.1.1.0）`*IDN?` 亂碼**：pyvisa `encoding` 設 `latin-1` 繞過。
- **擷取實測波形**：`INIT:ACQ` 在 ARB 啟動前；`INIT:TRAN` 後立刻 `*TRG`，完成再 `OUTP OFF`（6000 點／通道；模擬器回 0 V）；讀回失敗一律關輸出（含 `hold_dc`／`hold_last`）。取樣設定會留在儀器上，本程式在 N6705C 不送 `MEAS`。
- **維持高點 DC（`--hold-dc`）**：改 `RampArb`，正常完成不關輸出；關閉連線失敗於例外明示 `outputs remain ON`。
- **E.02.09 韌體差異**：`TRIG:ARB:SOUR` 整台共用（帶通道清單會 `-108`，走 `_set_arb_source_imm`）；序列長度為 `ARB:SEQ:LENG?`；`OUTP:COUP:CHAN` 不帶括號。
- **GUI**：執行時才連線、跑完即關（VISA 非執行緒安全）；執行／錄製中拒絕關窗；執行中警告走頁內 `#run-notice` 不擋 `■ Stop`；設定存 `~/.n6705c_seq_gui.json`；`web/*`（不含 `analysis/web/viewer.html`）、`web_*.py`、`synth.py`、`listplan.py` 禁 CJK；`fitZoom` 依 `zoom` 縮小（Windows WebView2 未驗）。
- **原生 VISA 探測**（`transport._native_backend_safe()`）：子行程探測避免 `viOpenDefaultRM` 崩潰，入口須保留 `multiprocessing.freeze_support()`。
- **Windows 發佈**：改 `pyproject.toml` version → 推 `v*` tag 觸發 CI 建 Release（最新 `v0.2.0` pre-release）。USB 需另裝 Keysight IO Libraries／NI-VISA，LAN 走內含 `pyvisa-py`。詳見 `HANDOFF_WINDOWS.md`。
- **已測實機**：4× N6752A（F.1.1.0）；`MY56010362`（E.02.09.3271，CH1=N6752A）；`MY65000515`（E.02.09，CH1=N6791A 負載、CH2=N6781A）；`MY65000381`（E.02.09，CH1/CH3=N6785A）。

## 5. 尚未驗證與後續路線

**實機／平台待驗（需人在機器前）**
1. 帶載、兩台、ms 級精度與跨台 `INIT:TRAN` 實測值（回填 `core/group.py` `TRIGGER_SKEW_SECONDS`）。
2. `MY65000381`（N6785A CH1/CH3）唯讀補查 `EMUL?`（目前 `_EMUL_VERIFIED_MODELS = {"N6781A"}`）：
   ```bash
   /opt/anaconda3/bin/python -c "import pyvisa,sys; i=pyvisa.ResourceManager().open_resource(sys.argv[1]); print([i.query(f'{q} (@{c});:SYST:ERR?').strip() for c in (1,3) for q in ('FUNC?','EMUL?')])" '<VISA 位址>'
   ```
3. Windows 11 驗收（`HANDOFF_WINDOWS.md` §5、§6；`test_save_waiting_for_target_lock_is_cancellable` 重複 30 次）。
4. List H 剩餘項（§9）、E36441A 實機與 `OUTP:DEL:RISE?` 探測（§10）、即時紀錄 H8（§13.4）、H-S（E.02.09 `ARB:SEQ:RES` 預設步驟）。

**可選進階開發路線（等使用者開工）**
- **T7**：擷取前快照 `SENS:SWE:POIN?／TINT?／OFFS:POIN?`、`TRIG:ACQ:SOUR?`，`outputs_off` 後復原（需實機 H-C）。
- **T8（`hold_dc` 帶電接續 `--resume`）**：僅放行 `OUTP?=1`、`VOLT:MODE?=FIX`、`|VOLT?−起點|≤0.01 V`、感測線一致之通道；**須先跑實機 H-R** 驗證 `VOLT <高點>` 無突波。
- **List I 後半**：回填實測 `SINE_BW_HZ`、`compile_plan(plan, model=None)`、定案門檻與 dwell 規則。

**已知限制（刻意不修）**
- 無跨程序儀器互斥（同一台儀器一次只開一個控制程式）；連線逾時或單一 block 寫入中按停止須等底層逾時；「全部關閉」超 60 s 會進 `fault`；`list_form.plan_from_dict` 繞暫存檔；`core/acquire.py` 為保留 library 碼勿刪；不做 `--allow-skew`／YAML／driver 抽象基底。

## 6. 工作方式

- 平行實作採隔離 `git worktree`（嚴格零檔案重疊，合併前跑 `git diff --name-only` 稽核，合併後刪 worktree）。
- 測試一律在沙盒外執行（`/opt/anaconda3/bin/python -B -m pytest -q -p no:cacheprovider --timeout=120` + `node --test tests/js/*.test.js`）。
- 驗收必經獨立模型審查（P0 項目做突變驗證）；不信任未親跑的測試結果。

## 7. 其他文件

`README.md`、`HANDOFF_WINDOWS.md`、`docs/arb_list_mode.md`、`docs/analysis-contract.md`、`docs/live-logging-contract.md`、`報告分析升級版/升級報告.md`。

## 9. ARB List 模式

規格與合成規則 R1–R7 見 `docs/arb_list_mode.md`。
- **H（實機量測）**：`python scripts/hw_list_check.py <transfer|seam|align|sinebw|all> --resource <VISA>`（N6785A CH1 空接已過 `transfer` 1.57 s、`seam`；`sinebw` ~1.5 kHz 需帶載重測；`align` 需 CH1–4 滿槽）。

## 10. E36441A 支援（尚未實機驗）

- 無 ARB，用 LIST（≤100 點、dwell 10 ms–3600 s、解析 1 ms）；以 `VOLT:SLEW:RIS/FALL = |ΔV|/rise` 換算，delay 用 `TRIG:DEL`；完成靠計時。
- **未驗證假設（優先序）**：(1) `*TRG` 前 INIT 不動；(2) LIST 切換套用 SLEW；(3) dwell 從切換點起算；(4) `TRIG:DEL` 精度、`VOLT:MODE LIST`＋`CURR:MODE FIX`、restore 順序；(5) 跨機 skew；(6) `OUTP:PAIR?` 與 `INIT:CONT? (@n)`、`OUTP:DEL:RISE?`。
- 驗證腳本：`python scripts/hw_e36441a_check.py --resource <VISA> [--csv out.csv]`（含唯讀 `OUTP:DEL:RISE?` 探測；對整台送 `*RST`）。

## 11. 離線分析報告（Viewer 第三分頁）

契約見 `docs/analysis-contract.md`（型別與常數以 `analysis/contracts.py` 為準；`ANALYSIS_ENABLED=True`、`CACHE_VERSION=2`）。
- iframe＋同進程 HTTP server（`127.0.0.1` 隨機埠＋token）；`analysis/gate.py` 六態硬互斥；原生對話框拿路徑後 mmap；偏好存 `analysis_prefs.json`。
- 凍結基準檔 `tests/analysis/parity_tools/original_before_python.html` 嚴禁修改；`js_api` 公開方法受白名單測試保護。
- 已知取捨：CSV 與原 JS 容許最後一位差 1；讀取中來源檔被外部截短在 mac／Linux 會 SIGBUS。

## 12. 搜尋儀器

`web_seq.scan_instruments` → power token → `transport.scan_resources`（子行程 20 s）→ `seq.js` 下拉。
- **不可改壞**：候選後端在父行程計算；ASRL 於 `*IDN?` 前濾掉；只送 `*IDN?`；逾時回傳部分結果。
- 限制：無 `zeroconf`（找不到 HiSLIP）；LAN 廣播不跨子網；單一後端列舉卡住會丟失該次其他後端結果。

## 13. 即時資料紀錄與 ARB 修補

契約見 `docs/live-logging-contract.md`（C1–C13）。`RECORD_ENABLED=True`、`RECORD_BACKEND="elog"`（可切 `"dlog"`）。
- Viewer 分頁「檢視／錄製」互斥；單 worker 執行全部 VISA I/O；每台產 `.dlog`＋`.dlog.json`（錄製中 `.part`，發布順序 `complete=False` → `os.replace` → `complete=True`）。
- **ARB**：`INIT:TRAN` 前走 `_set_arb_source_imm`；sequence 步驟從 0 起算（PR #62，待 H-S 確認 E.02.09 預設步驟）。
- **USB 實機結論（E.02.09.3271）**：預設 `AUTO OFF`＋`RANG MAX`；前面板勾電流量程 Auto 會導致 0 筆（啟動 `max(5 s, 3×週期)` 仍 0 筆即停並回 `no_data`）；停止先 drain 再 `ABOR:ELOG`（尾段少 1–2 筆）；已通過 N6781A 900 s 與 N6785A 雙通道 978 s（差 ≤ 0.007%）；速率差 ~8.6 ppm，≥1 h 可能誤報 `empty_backlog`／`tail_incomplete`。

### 13.4 H8（待實機）
LAN ≥15 min、≥1 h（含 H0 ≥4 h）、Windows exe 錄一輪、`scan_resources` 找 TCPIP 位址。

### 13.5 core 同步回 `../N6705C-APP`（等使用者開口）
APP 為手動副本（非 git），僅可 additive 合入，勿整目錄覆蓋。核對指令：`git diff d6b9d2a..HEAD -- src/n6705c/core/`。
自 `d6b9d2a` 起動到：`dlog.py`、`elog.py`、`fake.py`、`session.py`、`instrument.py`、`group.py`、`transport.py`、`channels.py`、`function.py`、`delay.py`、`channel_delay.py`、`acquire.py`、`arb/{models,delay,multi,runner,sequence}.py`。

## 14. 不可退回的安全與契約（PR #31–#80）

- **開輸出前拒絕（零寫入、不關既有輸出）**：SMU 非電壓優先／電源模式（`EMUL?` 限 `_EMUL_VERIFIED_MODELS`）、計畫通道輸出已開、耦合、重複機台、`MAX_FRAMES`、電子負載（N6791A／N6792A）、非閒置、非有限數值／超限流／E36441A 超 160 W；先寫 `CURR` 再寫 `VOLT`。
- **關斷與連線**：「全部關閉」逐台獨立；`all_outputs_off` 含 `ABOR:ACQ`；建構失敗不重複關閉；**不呼叫 `rm.close()`**。
- **停止覆蓋全週期**：每筆設定寫入、逐台 `OUTP ON`、逐通道 ARB 下載、E36441A settle、`INIT:TRAN`／`*TRG`、擷取 arm／fetch 前皆檢查停止；丟 `PlanStopped` 顯示「已停止」。
- **鎖定契約**：`e36441a` `on_cleanup` 雙呼叫、`recover_part` 覆寫、`exp_time=0`、`_r_open` 保留 handle 至 `leave()`、`_failure_code` 帶正負號比對、SCPI 字串 `quote_string`、寫檔 `atomic_text`。

## 15. UI 主題與版面（已完成）

- 色彩單一來源為 `web/style.css` `theme-tokens`（`viewer.html` 內聯同值），`test_viewer_tokens.py`、`test_css_tokens.py`、`test_theme_contract.py` 守護；token 區塊外禁硬編色碼。
- 主題：`theme=null` 首次依 `prefers-color-scheme` 決定、不寫回；比對檔顏色不隨主題變，列印映為深色版。Windows WebView2 外觀未驗。
