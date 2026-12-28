# ARB List 模式　規格與合成規則

每通道串接多段波形（`step`、`ramp`、`trapezoid`、`sine`、`triangle`、`staircase`、`exponential`），在電腦端合成單一 Constant-Dwell Waveform（CDW，上限 65,535 點、`dwell` 10.24 µs–0.30 s、步進 10.24 µs）下載執行；與 CSV 上電時序共用 `execute.run_functions`。

## 1. 關鍵設計決定
- **採單一 CDW 而非 ARB Sequence**：儀器端 Sequence 僅限 100 步且對不同形狀與重複次數限制多；單一 CDW 可自由組合 7 種波形並精確預覽。
- **不讓使用者自訂每段點數**：由全域 `dwell`（自動取最小可用格點，或手動指定）決定點數，避免各段取樣率不同造成相位／對齊錯誤。
- **整串重複**：全部通道一起重複（`ArbSpec(count=plan.repeat, terminate_last=True)`），較短通道補齊最後一點的值至全體最長點數 `N`。
- **即時預覽**：GUI 編輯段落時透過 `list_form` 即時重繪；`LIST_VERIFIED = true`（`web/app.js`）控制分頁解鎖。

## 2. 合成規則（`synth.py` 實作契約 R1–R7）

| # | 規則 | 理由 |
|---|---|---|
| R1 | **右端取樣**：第 `k` 點（`k >= 0`）取值於段內 `(k+1)·dwell`；**每段最後一點固定取終值 `value(seg, T)`**（含取整後 `n·dwell < T`） | Ramp 必達目標值，「維持最後電壓」維持即為設定值 |
| R2 | **累計取整**：段落邊界＝`round(累計理想時間 / dwell)`，每段點數＝相鄰邊界相減 | 誤差不逐段累積，總誤差 ≤ `dwell / 2` |
| R3 | 每段至少 1 點；若算出 0 則保底 1 點並警告（`auto_dwell` 二分搜尋計入保底點數，保證總點數 ≤ 65,535） | 不默默丟棄短段落 |
| R4 | 段內重複：`u = τ − T·(⌈τ/T⌉ − 1)` 映射至 `(0, T]`（`compile_plan` 邊界吸附涵蓋 `u ≈ 0` 與 `u ≈ T`） | 單一公式處理所有波形；Sine 不因逐週期取整漂移 |
| R5 | 通道延遲：`round(delay / dwell)` 點，值＝`value(第一段, 0)` | 延遲區間維持起始平線 |
| R6 | 通道補齊：各通道以最後一點補齊至 `N = max(各通道點數)` | 確保整串重複時各通道對齊 |
| R7 | `ChannelFunction.voltage = value(ch.segments[0], 0)`；結束是否關輸出由 `keep_on = plan.hold_last` 決定 | 開輸出前起始 DC 與 CSV 模式一致 |

### `value(seg, u)` 定義（`d`＝`delay`，時間欄位為 0 之區段跳過；整段 `base_duration == 0` 拒絕）
- `step`：`end_time == 0` 且 `u >= d` → `end`；否則 `u <= d` → `start`，餘 → `end`（`u == 0` 維持 `start`）。
- `ramp`：`u <= d` → `start`；`u <= d + ramp_time` → 線性內插 `start → end`；餘 → `end`。
- `trapezoid`：`lo = offset`、`hi = offset + amplitude`；上升／下降段比例夾於 `[0, 1]`、下降段採 `lo + amplitude * (1 - frac)` 並夾於 `[min(lo, hi), max(lo, hi)]`；無下降段且 `end_time == 0`（且 `up_time > 0` 或 `high_time > 0`）時終點停在 `hi`，否則回 `lo`。
- `sine`：`offset + amplitude · sin(2π·f·u + phase·π/180)`。
- `triangle`：`offset + amplitude · (2/π) · asin(sin(2π·f·u + phase·π/180))`（與 sine 同相位）。
- `staircase`：`u <= d` → `start`；`u <= d + stair_time` → `start + (end - start) · ⌈x·n⌉ / n`（`x = (u - d) / stair_time`）；餘 → `end`。
- `exponential`：`u <= d` → `start`；`u <= d + exp_time` → `end + (start - end) · exp(-(u - d) / tau)`；餘維持 `exp_time` 終值（`exp_time == 0` 鎖定契約保留）。

## 3. 尚未完成（Track I 後半，等使用者開工）
- 實機接負載重測 `sinebw` 與 4 通道 `align`（`scripts/hw_list_check.py`）。
- 回填實測 `SINE_BW_HZ`、擴充 `compile_plan(plan, model=None)`、定案 Sine／Triangle 門檻與 dwell 規則。
