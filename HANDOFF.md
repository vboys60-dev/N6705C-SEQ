# N6705C-SEQ　交接文件

多台 N6705C 的**上電時序**工具。讀 CSV 表（每通道：延遲、低/高電壓、上升/維持/下降時間），在多台主機上依表上電。設計兩台（8 通道），程式不限台數。

最後更新：2026-12-28　`main` `d07a62c`（審查改善計畫 Wave 0–3 PR #65–#80 全部合併完成）。無未合併 PR；pytest 2603 過／7 跳過；`node --test` 120 過；GUI 是 pywebview。細節看 git log；本檔只留接手需要的事實。

| 區塊 | 狀態 |
|---|---|
| CSV 上電時序 | 單台單通道、N6785A CH1＋CH3 雙通道（空接）實機通過；帶載、跨台同步未量（§4、§5） |
| ARB List 模式 | 已解鎖（`LIST_VERIFIED=true`），N6781A 實機驗過 7 種波形等；H 部分完成、I 後半未開工（§9） |
| E36441A | 程式與驗證腳本完成，核心假設未實機驗證（§10） |
| 離線分析報告（第三分頁） | 已啟用；Windows 11 實機未驗（§11） |
| 搜尋儀器 | USB 實機通過；LAN、Windows 未驗（§12） |
| 即時紀錄 | 程式完成，`RECORD_ENABLED=True`（PR #61，2026-12-12 使用者裁決）；USB 實機通過，LAN／長時間未驗（§13） |
| 審查修復、停止流程、UI 主題 | 完成（§14、§15） |

## 0. 先讀這幾件事

1. 儀器控制核心 `n6705c.core` **已複製進本專案**（`src/n6705c/core`），不依賴也不改舊專案 `../N6705C-APP`；核心修正要手動同步（§13.5）。
   - ⚠️ 同一 Python 環境**不要 editable 安裝 `n6705c-app`**：import 名稱同為 `n6705c`，會先找到舊專案那份。`python3 -c "import n6705c; print(n6705c.__file__)"` 應指向本專案 `src/`。
2. 舊專案 `HANDOFF.md` 是儀器行為的權威來源：§3.1（`*TRG`）、§3.9（多機不同步）、§4.0（實機發現）。
3. 遠端：<https://github.com/vboys60-dev/N6705C-SEQ>（`main`）。換機器 `pip install -e ".[dev]"`。
4. 使用者用繁體中文；每個功能／Track 等使用者說「開工」才動程式碼；commit／push／PR／merge 都等使用者明說。
5. `hw_arb_results/`、`hw_list_results/` 是實機輸出資料夾，不要 commit。
6. 新工作一律從 `main` 開。本機 `test/record-enabled` 分支已無用（旗標已在 main 開啟），可刪（等使用者同意）。

## 0.1 最新進度：審查改善計畫 Wave 0–3 全部完成並合併（2026-12-28）

**接手現況**：本機 `docs/review-remediation-plan.md` 之 **Wave 0–3（PR #65–#80）已全數完成並合併至 `main`（`d07a62c`）**。後續待辦以 §5 實機／Windows 11 驗收、可選進階路線（T7 取樣復原、T8 `--resume` 需先跑 H-R、List I 後半）及 §13.5 core 同步為主。開工、commit、PR、merge 均等使用者明說。

### 已合併：Wave 2（PR #75–#80，Claude Code Sonnet high 實作＋AGY Neon High 驗收 PASS）

- **W2-D（PR #75，`analysis/web/viewer.html`）**：`ensureRawWindow`／`serverBuckets` 匯出抓取錯誤不再靜默吞掉，失敗時中止 PNG／HTML 匯出並顯示錯誤；三個匯出按鈕全段 `try/catch` 並拒存空白 `data:,`／空 blob；`exportBaseName()` 全面淨化 `/ \ :` 與控制字元並依 code point 截斷至 ≤ 120 字元。
- **W2-F（PR #76，`core/transport.py`）**：SOCKET 連線 `query_binary()` 改解析 `#<D><LLL>` 並以 `read_bytes(n, break_on_termchar=False)` 精確讀滿（支援內含 `\n`、`,` 多區塊與 `#10`，非 `#` 安全退回 `read_raw`）；`_native_backend_safe()` 將 pipe 關閉與有界 `terminate -> join(1) -> kill -> join(2)` 全移入 `finally`。
- **W2-C（PR #77，`analysis/{core,contracts,storage,server}.py`、`docs/analysis-contract.md`）**：LOD／分桶改用 `np.fmin`／`np.fmax`（全 NaN 桶輸出 `+inf`／`-inf`），`CACHE_VERSION` 升為 2；`<model>` 限於所屬 `<channel>` 區塊內解析；Windows `_pid_is_alive` 改用 stdlib `ctypes`（64-bit 安全、`pid > 0xFFFFFFFF` 防截斷，守住 §10 零外部依賴）；`_send()` 改 `connection.send()` 逾時續傳且 `send()==0` 立即 `BrokenPipeError`；補 `GET/POST /prefs` 上限與 `RecursionError -> 400`。
- **W2-A（PR #78，`execute.py`、`core/arb/multi.py`）**：`_apply_levels` 逐台開輸出前查停；`MultiArbRunner.load`／`GroupArbRunner.load` 增 `before_each=None` 供逐通道查停；`_arm_capture`／`_fetch` 增 keyword-only `stop=None`（停止時保留已讀通道不設 `"error"`）；`connect_group` 於 `from_transport` 前移交 transport 所有權防雙 close；開輸出前驗 `fn.current` 有限且不超 `current_max`；補「正常結束關表格外通道」測試（完成 T5）。
- **W2-E（PR #79，4 支 `scripts/hw_*.py`）**：`hw_list_check.py` 預設 0.1 A 限流、確認前零寫入、`align` 驗 CH1–4 滿槽；`hw_elog_h0.py` SMU 用 `CURR:LIM`、`_set_arb_source_imm`、收尾讀回 `OUTP?` 失敗回非零碼並保護 `except` 內 `read_errors()`；`hw_arb_trig_check.py` 補 SMU 模式／`is_load`／`OUTP:DEL:RISE?` 前檢；`hw_e36441a_check.py` 補 `isfinite`／160 W 驗證與唯讀 `OUTP:DEL:RISE?` 探測。
- **W2-B（PR #80，`web/{app,list}.js`、`i18n.py`、`plan.py`、`listplan.py`）**：`app.js` 於 `pywebviewready` 依 `LIST_VERIFIED` 設 `tab-list.disabled`；`poll()` 改指數退避（100 ms→5 s 上限、每次斷線只報一次錯）與逐筆事件 `try/catch`；文案統一 `stair_time` 為「階梯總時間」及空白限流為「留空＝沿用儀器目前設定」；`list.js` 泳道點擊依 `rect.height` 補償 `fitZoom`，`editSegment(true)` 於 `await preview()` 後重驗 `selected`。

### 已合併：Wave 1（PR #72–#74，Claude Code Sonnet high 實作＋AGY Neon High 驗收 PASS）

- **W1-B（PR #72，`synth.py`）**：trapezoid 上升／下降段比例夾於 `[0, 1]`、下降段改 `lo + amp * (1 - frac)` 消除 `-4.44e-16` 負零外溢並依分段端點回傳正確終值（涵蓋正負振幅）；`step(end_time=0)` 於 `u >= delay` 回 `end` 並補 `repeat > 1` 邊界吸附；手動 `dwell = 0.30` 向下對齊至 `0.29999104`；`auto_dwell` 改為整數步階二分搜尋（`bisect_left`，上限 `29296`、涵蓋 65,535 段邊界）。
- **W1-C（PR #73，`e36441a.py`、`web_seq.py`、`cli.py`）**：`run_rows`／`run_resources` 單次快照 `stopped` 並回傳 `bool`，`web_seq.py` 改用回傳值；`hold_dc` 正常完成後關閉連線失敗於例外訊息明示 `outputs remain ON`（含 `cli.py` `--hold-dc`）；`check()` 先驗正整數通道與全數值 `isfinite`，160 W 改以 `max(low_v, high_v)` 計；`*TRG` 後立即 `check_errors("*TRG")`、settle 改 `stop.wait`（T6）、`_restore()` 對表格外通道只送 `OUTP OFF` 並全通道回讀 `OUTP?`（`OUTP:DEL:RISE?` 依裁決留待 `W2-E` 實機探測）。
- **W1-A（PR #74，`web/{app.js,index.html,style.css}`）**：新增頁內 `#run-notice` 非阻斷通知列（純 `textContent`、僅用現有 CSS token、自動重算 List `fitZoom`），執行中或 warning 訊息不再彈 modal 擋住 `■ Stop`，進入 `power` 自動清舊通知並關閉已開 modal，缺少 `#run-notice` 時退回 `showModal()`。

### 已合併：Wave 3（PR #67–#71，Codex `gpt-6.1-sol` high 實作＋Claude Opus High 驗收 PASS）

- **W3-A（PR #69，`core/dlog.py`）**：`transfer()` 於 `query_binary` 後立即 `check_errors`，改同目錄暫存檔＋`os.replace` 原子寫入並於失敗時保留遠端檔；`DlogConfig.validate()` 驗 `isfinite` 與拒絕重複通道。
- **W3-B（PR #71，`core/elog.py`）**：從 `STOPPED` 重新 `arm()` 時重設 `_pending`、`_next_index`、`stats` 與時間狀態；`ElogConfig.validate()` 驗 `isfinite`、拒絕重複通道並統一 `.strip()` `trigger_source`。
- **W3-C（PR #68，`core/{channels,function,delay,channel_delay,acquire}.py`、`core/arb/{models,delay}.py`）**：`channels.scpi_commands()` 依方向排序 sense／bandwidth（`HIGH*` 先 `EXT` 後 `BWID`，`LOW` 先 `BWID` 後 `INT`）消除 `-221`；7 個模組全面補 `isfinite` 檢查並保留 `exp_time=0` 契約。
- **W3-D（PR #67，`record/backend.py`）**：`_layout()` 於 `trigger == 0` 且 `write != records` 時拒絕發布並保留 `.part`，與 `analysis/core.py:parse_dlog` 對齊。
- **W3-E（PR #70，啟動器與 CI）**：`N6705C-SEQ.bat` 改以 `import n6705c_seq` 驗安裝並維持 CRLF；`N6705C-SEQ.command` 改自動偵測 `.venv`／`PATH`；`.github/workflows/ci.yml` 補頂層 `contents: read`、`timeout-minutes` 與 tag／version 比對；`packaging/build.ps1` 為 `--selftest` 加 60 s 逾時（相容 PowerShell 5.1／7）。

### 已合併：Wave 0（PR #65 `00f1770`＋PR #66 `5b1e3f1`）

- **PR #65（開輸出前安全檢查）**：
  - SMU 通道：`FUNC?` 須為 `VOLT`（全部 SMU）；`EMUL?` 須為 `PS4Q／PS2Q／PS1Q`，已限縮至實機確認支援的 `_EMUL_VERIFIED_MODELS = {"N6781A"}`（`499eabd`），避免誤擋未驗的 `N6785A`／`N6784A`。日後接上 `MY65000381`（N6785A CH1、CH3）可補跑唯讀查詢：
    ```bash
    /opt/anaconda3/bin/python -c "import pyvisa,sys; i=pyvisa.ResourceManager().open_resource(sys.argv[1]); print([i.query(f'{q} (@{c});:SYST:ERR?').strip() for c in (1,3) for q in ('FUNC?','EMUL?')])" '<VISA 位址>'
    ```
  - 計畫通道 `OUTP?` 須為 0（N6705C、E36441A）；`hold_dc` 後要先「全部關閉」才能再執行。
  - `hw_arb_trig_check.py`、`hw_elog_h0.py` 開輸出前查耦合；List 起始 DC 改為 `value(seg, 0)` 並於寫入前驗範圍。
- **PR #66（審查追蹤＋W0-N1）**：
  - **W0-N1（Claude Opus High 驗收 PASS）**：`execute._fetch` 改用 `parse_definite_block`，加入 `check_errors`、尾端多餘區塊／雜訊拒絕與樣本點數（`CAPTURE_POINTS`）檢查；`hw_list_check.align_capture` 暫設並保證復原 `CAPTURE_POINTS`（預留 `stop=None`）。
  - 擷取讀回失敗一律關輸出（含 `hold_dc`／`hold_last`），已讀通道保留並停止後續通道讀取，GUI 警告；逐通道查詢回覆數量不符改 raise；DLOG 下載失敗帶遠端路徑；E36441A restore 失敗警告。
  - **實機空接驗證（2026-12-28）**：`MY56010362`（`E.02.09.3271`，CH1 = N6752A）執行 0→1.8 V 梯形波＋`capture=True` 通過（6000 點、`dt=40.96 µs`、0.0114–1.8091 V、收尾 `OUTP?=0`、`+0,"No error"`）。
  - **2026-12-28 使用者裁決**：LOD 邊界峰值暫不修改（`compute_stats` 與放大原始點均精確）；E36441A `OUTP:DEL:RISE?` 先於 `W2-E` 的 `hw_e36441a_check.py` 實機探測、暫不硬性拒絕；根目錄 `報告分析升級版/` 維持不動。

## 1. 安裝與使用

```bash
pip install -e ".[dev]"
PYTHONPATH=src python3 -m pytest -q -p no:cacheprovider
node --test tests/js/*.test.js    # 要用 glob，目錄形式會失敗
n6705c-seq check examples/powerup.csv                       # 只驗證、印時間軸
n6705c-seq check plan.csv --suggest-out fixed.csv           # 跨台打平時另存建議分配
n6705c-seq run plan.csv --demo --yes                        # 模擬器
n6705c-seq run plan.csv --resource <VISA1> --resource <VISA2>   # 實機，依機台順序
n6705c-seq-gui                                              # GUI（或雙擊 N6705C-SEQ.command／.bat）
```

結束碼：0 正常；1 中止／錯誤；2 CSV 有誤；130 Ctrl-C。`run` 預設問 `[y/N]`，`--yes` 跳過。

## 2. CSV 格式

欄位：`enabled,name,delay_ms,low_v,high_v,rise_ms,hold_ms,fall_ms,current_limit_a,sense`（最後兩欄可省略／留空）。範例 `examples/powerup.csv`。
- `current_limit_a` 留空＝不寫入限流，儀器沿用目前設定（**不是不限流**）；填了必須 > 0。數字須有限且 ≥ 0。
- `sense`：`""` 維持／`2wire`／`4wire`；HIGH 電壓頻寬＋2wire 會被拒；E36441A 列填感測線被擋。
- **列順序就是通道編號**：第 1–4 列＝機台 1 CH1–4，第 5–8 列＝機台 2。停用列要留著佔位。

## 3. 架構

| 檔案（`src/n6705c_seq/`） | 責任 |
|---|---|
| `plan.py` | 資料列、CSV 讀寫（`atomic_text`）、警告、建議分配、時間軸 |
| `execute.py` | `run_plan` → `run_functions`（CSV 與 List 共用）：驗證 → 設定並開輸出 → load → 每台一道 `INIT:TRAN` → 等待 → 關輸出；`connect_group` |
| `listplan.py`、`synth.py`、`list_form.py`、`web_list.py`、`web/list.js` | List 模式（§9） |
| `e36441a.py` | E36441A（§10） |
| `cli.py`、`webgui.py`、`web_seq.py`、`form.py`、`web/`、`i18n.py` | CLI、pywebview 殼、bridge、表單驗證、前端；字串 `STRINGS={key:(中,英)}` |
| `analysis/`、`record/`、`web_record.py` | 離線分析與即時紀錄；`analysis/*` 禁止 import `n6705c.*`、`pyvisa`、`webgui`、`web_seq`、`web_list`、`execute`、`e36441a` |

另有 `scripts/hw_*.py`（實機量測腳本）、`packaging/`（PyInstaller）、`.github/workflows/ci.yml`（3 OS × py3.11/3.13＋`build-windows`）。

每個通道 = 一個 `TrapezoidArb`（`end_time=0`、`terminate_last=True`）。

## 4. 關鍵設計決定

- **延遲折進 `start_time`，`ChannelFunction.delay` 保持 0**：兩處都設會延遲兩次（測試守著）。
- **`run_plan` 自己開輸出**：所有驗證在開任何輸出前完成；任何例外或 Ctrl-C 走 `all_outputs_off()`；讀回 `OUTP?` 確認，未關或讀不到丟 `OutputsNotConfirmedOff`。`OUTP?` 是命令狀態、不是實際軌壓。
- **跨台時間差軟體消不掉**：ARB 在 `INIT:TRAN` 當下就開跑、不等 `*TRG`（F.1.1.0 實測，`TRIG:TRAN:SOUR` 對 ARB 無作用），所以每台一道 `INIT:TRAN (@全部通道)`，同台差 < 0.15 ms。跨台約 0.2–2 ms（`TRIGGER_SKEW_SECONDS=2e-3`，**未量**）；真解法是接線。
- **跨台打平**：不同機台、延遲差 < 2 ms 標警告；`suggest_assignment` 把打平群組放同一台。⚠️ 使用者要自己把 DUT 電源軌換接到新通道。
- **不支援的查詢會 timeout**（`--timeout` 預設 10000 ms）；查不存在的通道會等逾時並留下 `-222`。
- **通道號不連續**：雙寬 N6785A 佔兩插槽（CH1、CH3），`SYST:CHAN:COUN?` 是**模組數**。`probe()` 掃 CH1–4，用 `SYST:CHAN:MOD? (@n);:SYST:ERR?` 一次問完（缺號立即回 `-222`，不必等逾時）。
- **`*IDN?` 型號欄位在 N6752A（F.1.1.0）是固定亂碼**：pyvisa `encoding` 設 latin-1 繞過。
- **擷取實測波形**：`INIT:ACQ` 在 ARB 啟動**前**；`INIT:TRAN` 後立刻 `*TRG`，記錄完成**再** `OUTP OFF`；每通道 6000 點；模擬器只擷取到 0 V。**取樣設定會留在儀器上**，之後 `MEAS:VOLT?` 會跑滿整個視窗（60 s 波形約 72 s）：本程式在 N6705C 不送 `MEAS`，寫實機腳本要避開，逾時放棄會讓 USB 卡到要重插。
- **維持高點 DC**（`--hold-dc`）：改 `RampArb`，結束後**不關輸出**（出錯或停止仍強制關；**擷取讀回失敗也關**，已讀到的通道保留，GUI 顯示警告，2026-12-14）。
- **韌體差異（E.02.09）**：`TRIG:ARB:SOUR` 整台共用，帶通道清單會 `-108`（`_set_arb_source_imm` 先試帶、再試不帶）；序列長度查詢是 `ARB:SEQ:LENG?`；`OUTP:COUP:CHAN` 查詢與設定都不帶括號。
- **GUI**：執行時才連線、跑完就關（VISA session 非執行緒安全）；執行中拒絕關窗；設定存 `~/.n6705c_seq_gui.json`。「全部關閉」逐台獨立、有盲關退路。Python／JS 原始碼不得有 CJK（測試守著，翻譯在 `i18n.py`）。內容超高時 `fitZoom` 以 CSS `zoom`（0.5–1）縮小，Windows WebView2 下未驗。
- **發佈（Windows 11）**：推 `v*` tag 才建 Release（改 `pyproject.toml` version → `git tag vX.Y.Z && git push origin vX.Y.Z`），最新 `v0.2.0` pre-release。**USB 需另裝 Keysight IO Libraries 或 NI-VISA**，LAN 走內含 `pyvisa-py`。詳見 `HANDOFF_WINDOWS.md`。
- **實機紀錄**：4× N6752A（F.1.1.0，單通道空接）時序正確、空接約 20 mV 偏移、不支援 `DISP:VIEW SCOPe`；`MY65000515`（E.02.09）CH1=N6791A（電子負載，已被擋）、CH2=N6781A；`MY65000381`（E.02.09）CH1、CH3=N6785A。
- **原生 VISA 探測**（`transport._native_backend_safe()`）：某些機器 `pyvisa.ResourceManager("")` 會讓行程當掉，改用子行程探測；入口需 `multiprocessing.freeze_support()`。

## 5. 尚未驗證與下一步

**實機／平台（要人在機器前）**
1. 帶載、兩台、ms 級精度（需第二台與示波器）；跨台 `INIT:TRAN` 實際時間差填回 `TRIGGER_SKEW_SECONDS`（`src/n6705c/core/group.py`）。
2. Windows 11 驗收（`HANDOFF_WINDOWS.md` §6、§8）；`test_save_waiting_for_target_lock_is_cancellable` 修法（PR #17）需在 Windows 重複約 30 次零失敗。
3. List H 量測（§9）、E36441A（§10）、即時紀錄 H8（§13.4）。
4. E36441A 上點停止鈕；耦合通道被一起開啟的真實行為（僅模擬器）。

**使用者 2026-12-12 已裁決**：打開 `RECORD_ENABLED`（PR #61 已合併）；sequence 步驟從 0 起算（PR #62 已合併）；正常結束關掉已連線機台的**全部通道**（含表格外）；支援 `hold_dc` 後帶電接續。

**修復路線（Opus 規劃 → Codex sol 編寫 → Opus 驗收；規劃全文不在 repo，摘要如下）**
- 第 1 波**已合併**：T1 RECORD_ENABLED（#61）、T2 步驟從 0 起算＋模擬器 `LENGth?`（#62）、T3 全部關閉逐台重新計時（#63）、T4 List 驗證合一 `listplan.parse_plan`（#64）。
- P0 PR #65 合併後（先做 `EMUL?` 實機查詢）：
  - 第 2 波**已合併**：T5 `execute.py`（Wave 2 PR #78）、T6 `e36441a.py`（Wave 1 PR #73）。
  - 第 3 波 T7：擷取前快照 `SENS:SWE:POIN?／TINT?／OFFS:POIN?`、`TRIG:ACQ:SOUR?`，`outputs_off` 後復原（失敗只記 log）；需實機 H-C。
  - 第 4 波 T8 `hold_dc` 帶電接續：`--resume`／GUI 勾選才生效，預設不變；只放行 `OUTP?` 明確為 1、`VOLT:MODE?=FIX`、`|VOLT?−起點|≤0.01 V`（校準常數）、感測線一致的通道；hold 正常結束要把電位 pin 回設定值（`VOLT`＋`VOLT:MODE FIX`）；接續中錯誤／停止全部關閉；E36441A 不支援。**先做實機 H-R**（`--hold-dc` 後查 `VOLT?`／`VOLT:MODE?`；送 `VOLT <高點>` 看突波）；有突波要重新設計。
  - T9：本檔其餘過時敘述、README `--resume`、§13.5 同步清單加 `arb/sequence.py`、`HANDOFF_WINDOWS.md` 第 99、101 行的 `RECORD_ENABLED=False`。
- 不做：連線逾時期間、單一 block 寫到一半的停止（pyvisa 卡 C 層，不能從別的執行緒關 session）。
- 實機待驗：EMUL（擋 #65）、H-R（擋 T8）、H-S（2 步 sequence 無多餘預設步驟）、H-C、H-E（E36441A 全通道關）、H-G（兩台停止）、H8。

**已知限制（2026-12-14 審查，不修）**
- **沒有跨程序儀器互斥**：GUI＋CLI（或兩個實例）同時操作同一台時，一邊的 V／I 可能在另一邊 `OUTP ON` 前被覆寫（前提是 VISA 連線允許多個 session，未實機驗證；`transport.open_resource` 不要求獨占，GUI gate 只管自己的行程）。**同一台儀器一次只開一個控制程式。** 若日後加鎖：不可讓殘留鎖擋住「全部關閉」；前面板／BenchVue 仍不受保護。

**2026-12-12 審查剩下未修（皆低）**
- 「全部關閉」超過 60 s 會讓 gate 進 FAULT，只能重開（`web_seq._off_work`）。
- `list_form.plan_from_dict` 繞暫存檔解析；`core/acquire.py` 專案內無人用（其他看似遺留的核心碼仍被 library 引用，勿批次刪）。
- `hw_list_check.py` 不論成敗都整台關斷（原本設計）。

**程式面可做但不急（有需求再做）**
- 連線逾時期間按停止沒有即時反應。
- 擷取後不復原儀器取樣設定。
- `listplan.load_json` 與 `synth._validate` 驗證重複。

**不做**：打平當錯誤加 `--allow-skew`、YAML 設定檔、driver 抽象基底。

## 6. 工作方式

- 實作交 **Codex**（`gpt-6.1-sol`，`-c model_reasoning_effort=medium`），審查／規劃交 **Opus**，Claude 驗收。`codex exec` 結尾**必加 `</dev/null`**；審查 `-s read-only`、實作 `-s workspace-write`；macOS 無 `timeout`，用 `perl -e 'alarm N; exec @ARGV'`。
- Codex 沙盒禁 socket bind：測試一律在沙盒外重跑（本機用 `/opt/anaconda3/bin/python`）。
- 平行實作：每任務一個 `git worktree`（分支 `fix/Tn`），同波任兩任務不得寫同一檔，合併後刪除。
- 驗收：`git status` 確認範圍 → 對照合約 → 讀碼 → 探測邊界 → 完整測試。
- 給 Codex 的限制要寫清適用檔案（曾因「註解不可含 CJK」說太寬，刪掉 `viewer.html` 中文註解；該規則只適用外部 CSS 與 `list.js`）。
- BSD sed 不支援 GNU 語法；看 CI 先對 headSha；macOS CI job 偶爾卡 15 分鐘，重跑即可。

## 7. 其他文件

`README.md`、`HANDOFF_WINDOWS.md`、`docs/arb_list_mode*.md`、`docs/analysis-contract.md`、`docs/live-logging-*.md`、`docs/ui-theme-*.md`、`報告分析升級版/升級報告.md`。雙審報告在 `docs/*-review-*.md`。規劃類文件的舊段落編號指向本檔改版前的章節，現在請看 §4、§6、§13、§14。

## 9. ARB List 模式

每通道一串波形段落，電腦端合成一條 CDW（65,535 點）下載。CSV 時序表不動，GUI 另開分頁。設計 `docs/arb_list_mode.md`，合約與規則 R1–R7 `docs/arb_list_mode_plan.md`。

- 分頁鎖：`web/app.js` 的 `LIST_VERIFIED`（改回 `false` 要一併改 `tests/test_web_seq.py` 末段斷言）。
- 第一版不做頻寬警告（Triangle 沿用 Sine 門檻）。`DEMO_SLOTS` 為 N6752A。編譯輸出的電壓跳變是瞬間跳階，slew 前檢不警告（刻意）。
- **H（實機量測）**：`python scripts/hw_list_check.py all --resource <VISA>`（可單跑 `transfer`／`seam`／`align`／`sinebw`）。門檻：transfer ≤ 10 s；align spread ≤ 1 dwell；seam 無空隙／突波；sinebw 求 −3 dB。
  - 2026-12-11（N6785A CH1，空接）：`transfer` 1.57 s 通過；`seam` 未見空隙／突波（腳本印的約 1 V 是鋸齒回零約 100 µs 下降時間的假象）；`sinebw` −3 dB ≈ 1.5 kHz，但需接負載，**不可回填** `SINE_BW_HZ`；`align` 需 CH1–4，未做。
- **I 後半**（要使用者說開工）：回填 `SINE_BW_HZ`、`compile_plan(plan, model=None)`、Sine／Triangle 門檻、dwell 規則定案、README、Windows 打包。

## 10. E36441A 支援（無設備）

- 無 ARB，用 LIST（≤ 100 點、dwell 10 ms–3600 s、解析 1 ms）；沒有上升時間參數，以 `VOLT:SLEW:RIS/FALL = |ΔV|/rise` 換算（`high<low` 時對調，0 或 ΔV=0 送 INF）。SLEW 是持久狀態、也作用於輸出開關；delay 用 `TRIG:DEL`。資料表 settling（**未核實**）上升約 80 ms、空載下降 500 ms，`check()` 對更快的值警告。完成靠計時。
- 流程：`prepare`（SLEW INF → VOLT low）→ 等穩定 → `configure`（`VOLT:MODE LIST` 最後）→ `arm`（INIT）→ 每台一次 `*TRG` → `restore`。混用機型在送任何指令前拒絕。
- **未驗證假設（實機優先序）**：(1) `*TRG` 前 INIT 不會動；(2) **LIST 切換會套用 SLEW**（不成立 → 改多點階梯）；(3) dwell 從切換點起算；(4) `TRIG:DEL` 精度、`VOLT:MODE LIST`＋`CURR:MODE FIX` 是否報 801、restore 順序；(5) 跨機 skew；(6) `OUTP:PAIR?` 回 `0` 會被拒、`INIT:CONT? (@n)` 是否接受清單。
- 有設備時：`python scripts/hw_e36441a_check.py --resource <VISA> [--csv out.csv]`（對**整台**送 `*RST`）。

## 11. 離線分析報告（Viewer 第三分頁）

給超過 1000 萬筆的 `.dlog` 用。`analysis/contracts.py` 的 `ANALYSIS_ENABLED=True`。契約 `docs/analysis-contract.md`（型別以 `contracts.py` 為準）。

- iframe＋同進程背景 HTTP server（`127.0.0.1` 隨機埠＋token）；原生對話框拿路徑後 mmap；偏好存 `analysis_prefs.json`；不用 localStorage。
- **互斥（硬性）**：電源控制與分析不可同時。`analysis/gate.py` 六態 `idle | power | analysis | draining | closing | fault`（帶世代、compare-and-set；`closing` 終態、`fault` 只能到 `closing`；逾時不釋鎖）。
- 測試注意：`web/*` 不准有中文，Viewer HTML 放 `analysis/web/`；`js_api` 公開方法有白名單測試；`tests/analysis/parity_tools/original_before_python.html` 是基準檔，勿動。
- 已知取捨：CSV 與原 JS 容許最後一位差 1；分析中來源檔被截短在 mac／Linux 會 SIGBUS。
- 待辦：Windows 11 實機驗收（`HANDOFF_WINDOWS.md` §6）。

## 12. 搜尋儀器

`web_seq.scan_instruments` → power token → `transport.scan_resources`（子行程，20 s）→ `seq.js` 下拉。Demo 不掃描。

- **別改壞**：候選後端在**父行程**算好再傳進子行程（子行程內不可用 `auto`）；序列埠（ASRL）在送 `*IDN?` **之前**濾掉；只送 `*IDN?`；用 `<select>`；逾時要回傳部分結果。
- 合併所有後端（需 `psutil`）；沒裝 `zeroconf`，找不到 HiSLIP。
- 限制：LAN 廣播跨不了子網路；同一台網路儀器仍可能兩筆（USB 重複寫法已合併）；某後端卡住時該次其他後端結果會丟失。
- 未驗：LAN 廣播、Windows 原生 VISA 當機路徑、打包 exe 的子行程掃描。找不到就看 `HANDOFF_WINDOWS.md` §3.4。

## 13. 即時資料紀錄與 ARB 修補

契約 `docs/live-logging-contract.md`（C1–C13）。**`record/contracts.py` 的 `RECORD_ENABLED=True`（H8 未驗：LAN、≥1 h、Windows exe；≥1 h 可能因 8.6 ppm 速率差誤報 `empty_backlog`）**；`RECORD_BACKEND="elog"`（可切 `"dlog"`）。

### 13.1 架構
- Viewer 分頁內「檢視／錄製」兩模式互斥；錄製拿 power token，停止後釋放並載入 `.dlog`；程式放 `analysis/` 之外（`record/`、`web_record.py`）。
- ELOG 串流為主：單一 worker 做全部 VISA I/O，停止只設旗標；每步讀 `SYST:ERR?` 到 0（`+310`＝不支援 autorange）。DLOG 退路錄完下載，真機**沒有即時曲線**（錄製中 MEAS 回 `+319`）。
- 每台一檔 `.dlog`＋旁檔 `.dlog.json`（`complete` 旗標）；錄製中 `.part`；發布順序 `complete=False` 旁檔 → `os.replace` → `complete=True` 旁檔。
- `.dlog`：XML 標頭 → 兩個大端 UInt32（trigger、write）→ 大端 float32（每通道先 V 後 I）；trigger=`0xFFFFFFFF` 時以位元組長度定筆數，其他非零 trigger 拒絕。
- Gate `fault` 且 worker 仍活著時擋關窗，卡死只能強殺（刻意）。缺口數不等於遺失筆數。

### 13.2 ARB 修補
- `INIT:TRAN` 前送 `TRIG:ARB:SOUR IMM`（殘留 BUS 會擋住起跑）；slew 前檢僅 override=0 且 rate<required 警告。
- sequence 步驟編號已改從 0 起算（官方 0..99；PR #62）。E.02.09 在 `ARB:SEQ:RES` 後留一個預設步驟，待 H-S 確認。**core 變更**，§13.5 同步清單要加 `arb/sequence.py`。
- `hw_arb_trig_check.py` 的 `TRIG:ARB:SOUR?`／帶通道寫法在 E.02.09 仍會失敗。

### 13.3 實機結果（USB，E.02.09.3271）
- 預設量程送 `AUTO OFF`＋`RANG MAX`（`RANG:AUTO ON` 會只回空區塊）。
- **面板 Auto 量程**：前面板 Meter Properties 勾電流量程 Auto → ELOG 一筆都不回；SCPI 查詢偵測不到（恆回 0），指令也解不掉（`*RST` 未試）。對策：啟動後 `max(5 s, 3×實際週期)` 仍 0 筆就停止、不留檔，回 `no_data` 提示取消 Auto（`ELOG_NO_DATA_S`）。實機：勾 → 5.1 s 停止；取消 → 15 s 收 14992 筆。GUI 上的訊息只有 JS 測試覆蓋。
- 停止後尾段讀不到（abort 後 fetch 回 `+303`）→ 先 drain 再 `ABOR:ELOG`，結尾少 1–2 筆。
- DLOG 週期量化到 10.24 µs 格（1 ms → 1.00352 ms）。輸出關閉時 V、I 原始值剛好為 0，不是掉資料。
- 已通過：1 ms／10 ms、900 s 無 gap（N6781A）；雙通道 CH1＋CH3（N6785A）60 s、191 s、978 s，筆數差 ≤ 0.007%。使用者訂的長錄上限是 30 分鐘，只跑到約 16 分鐘。
- **風險**：實際速率比 1/period 慢約 8.6 ppm，≥1 h 可能誤報 `empty_backlog`／`tail_incomplete`；INIT 傳輸逾時後的儀器狀態、60 s 大週期格點量化未確認。

### 13.4 H8（待條件具備）
LAN ≥15 min、≥1 h（含 H0 ≥4 h）、Windows exe 錄一輪、macOS 旗標暫開手動點過兩種模式、`scan_resources` 找不到 TCPIP 位址需先解。不需驗 14585A 開檔（使用者不再用）。已知缺口：原生 `.part` 無法被 `recover_part()` 復原；覆寫舊檔時第二次 replace 失敗，舊旁檔會變 `complete=False`。

### 13.5 core 同步回 `../N6705C-APP`（等使用者開口）
APP 是手動副本（非 git），只能 additive 合入，不要整目錄覆蓋、不要對它用 git。唯讀核對：

```bash
git diff d6b9d2a..HEAD -- src/n6705c/core/
diff -u ../N6705C-APP/src/n6705c/core/<file> src/n6705c/core/<file>
```

自 `d6b9d2a` 起動到：`dlog.py`、`elog.py`、`fake.py`、`session.py`、`instrument.py`、`group.py`、`transport.py`、`channels.py`、`function.py`、`delay.py`、`channel_delay.py`、`acquire.py`、`arb/models.py`、`arb/delay.py`、`arb/multi.py`、`arb/runner.py`、`arb/sequence.py`。
`instrument.py`：OUTP?／MEAS:VOLT?／MEAS:CURR?／STAT:OPER:COND?／STAT:QUES:COND? 回覆數量不符改 raise ValueError（`_per_channel`，PR #66）。

## 14. 審查與修復（PR #31–#80）

流程：Codex 審查 → Opus 複核 → 任務拆分 → Codex 各開 worktree 並行 → Opus 驗收（突變驗證）→ 合併。已修的問題看 git log；以下是**改動時不可退回的行為**：

- 開輸出前拒絕（拒絕時零寫入、不關既有輸出）：SMU 非電壓優先／電源模式、計畫通道輸出已開（見 §0.1）、耦合（查詢／解析失敗也拒絕）、重複機台、`MAX_FRAMES`、電子負載（N6791A／N6792A）、非閒置（不自動 ABOR）；先寫 `CURR` 再寫 `VOLT`。
- 關斷與連線：「全部關閉」逐台獨立；`all_outputs_off` 含 `ABOR:ACQ`；建構失敗回滾且不重複關閉；**不 `rm.close()`**（pyvisa 共用 ResourceManager）。
- **停止涵蓋整個執行週期**：每筆設定寫入、`OUTP ON`、ARB 下載、`INIT:TRAN`／`*TRG` 前都檢查；停止丟 `PlanStopped`（`PlanRejected` 子類），顯示「已停止」而非拒絕。List 啟動要自己 `clear()` 停止旗標。
- `_failure_code` 的 SCPI 比對只認帶正負號的 `+323,`／`-310,`（SCPI 錯誤被包成 `RuntimeError` 文字）。
- `Session.read_errors` 嚴格解析；SCPI 字串參數一律走 `quote_string`；存檔用 `atomic_text`；設定存檔失敗只警告、不擋執行。

**已知限制（刻意不修）**：停止檢查與寫入間有微秒級空隙（多台時可能 A 已 `INIT`、B 才停，結果仍是全部關輸出）；ELOG `stop()` 重試失敗仍釋放 token（只量測不驅動輸出）。

**實機確認**（E.02.09.3271）：耦合／非閒置／電子負載拒絕、感測線 INT／EXT、SEQ CH1（1.8 V）＋CH3（3.3 V）時序誤差 ≤ 0.2 ms、List／SEQ／擷取中按停止皆「已停止」且輸出關閉、`connect_group` 0.26 s。

## 15. UI 主題與版面（完成，使用者已驗證）

計畫：`docs/ui-theme-plan.md`、`docs/ui-theme-parallel.md`。

- 色彩單一來源是 `style.css` 的 `theme-tokens` 區塊，`viewer.html` 內聯同值；`test_viewer_tokens.py`、`test_css_tokens.py`、`test_theme_contract.py` 守著。
- 主題：`<html data-theme>`、`App.on("theme")`、`App.cssVar`；設定 `theme=null` 首次依 `prefers-color-scheme` 決定、不寫回。`_save_config` 省略的欄位保留目前值。
- 通道色取 `--chN`（`form.PALETTE` 後備），使用者改過的列不覆蓋；比對檔顏色不隨主題變，列印時映成深色版。
- 未驗：Windows WebView2 的 `prefers-color-scheme`、`<input type=color>`、`zoom`。
