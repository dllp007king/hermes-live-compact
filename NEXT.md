# NEXT — 对齐 DSH-live-compact 1.4.1 / Penro Loop 1.2.1 工作单

> **状态（2026-12-31 晚）**：P0 + P1 全部已实现并合并到本地 `main`（10 个 worktree 并行，父级合并验收），**未提交 tag、未 push、未部署**——等用户确认后按 §6 发布。已定决策：1=A（默认 `metered`，local 显式）、2=全估计器含 experimental、3=A（仅纯文本最终回合发邀请）、4=A（价目快照随发布，不做自动拉价）、5=`plugin.yaml` 升 0.3.0。验收：6 文件套件 86 passed / 1 个已知基线失败（`test_register_and_abc_surface`）；新增 8 个测试文件 98 passed；`node --check`、TROUBLESHOOTING 两份一致；DEFAULTS 键数 71（文档已对齐）。
仓库根目录：本地工作副本（git `main`，最新 commit 388e203，tag v1.0.5）。

---

## 0. 用户已拍板的决策（直接照做）

- **单位统一为 USD / 百万 token**（`USD/1M`）。有标价的模型以**定价为准**；本地模型按**时间成本**折算成同单位三价。
- 本地成本 = 电费 + 折旧（用户强调"电费也不少"），不是只算电费。
- **本地 L2/L3 必须正常工作**（不要照搬上游 `local`/`flat` 停常规折叠的做法）；`flat`/coding plan 的语义另议（上游：rent=0，只剩 urgent）。
- **目标：L4 永不触发**（官方压缩只是最后保险）；L3 该折就折、成批折。
- L3 折叠**保留全量回读**（已具备，无需新建）：原文归档 `fold:<id>`，卡片 `[shadow:fold:<id>] [fold-span:<id>]`，`read target=fold:<id>` / `fold:<id>:catalog` / `fold:index`。
- 经济学：只借 Penro 的核心价值公式（c_fix / kRt / rent / payback），**不整套照搬**估计器（范围见 §4 待确认）。

## 1. 当日实测数据（动机）

同一会话（窗口 524,288；threshold 419,430；实测模型 deepseek1214Q2local）：
- 02:11:46 发生 **L4 官方压缩 1 次**（official 备份 fa0d…）——目标"永不 L4"已破一次。
- 02:11 之后：**L1 7 次 / 省 23,250 tok；L2 0；L3 0；read 4 次**。
- 整会话累计：L1 33 次/73,323 tok、L2 19 次/166,152 tok、L3 **0**、notices **23 次 / 0 成交** → 一路滑到 L4。
- 现状：latest≈166k（31%）；状态计数器在 `<session shadow dir>/state.json` 的 `counters`（`offload_count/offload_saved_tokens/l2_cut_count/l2_saved_tokens/l3_fold_count/l3_saved_tokens/compression_count/notice_count/q`），面板文件 `panel-status.json`。

结论：这段动作本身与上游 1.4.1 一致（L1 该做、L2 无压力不动、L3 无摘要条目上游也不折）；**真正要对齐的是 L3 经济学 + 提转化**，避免再出现"23 邀 0 成交 → L4"。

---

## 2. P0（先做，小改，低风险）

### P0-1 usableWindow 补组成项
- 上游：`usableWindow = min(window − reserve, hostPressureLimit, penroUsableWindow)`。
- 我们现状：`engine.py:2238 _usable_window()` 只取 `threshold_tokens` 或 `ctx×threshold_percent`，再被 `usable_window_cap`（0=off）封顶（`engine.py:142`）。缺"输出预留"项。
- 做法：新增 DEFAULTS 键 `output_reserve_tokens`（默认 **0**，保持行为不变）；`_usable_window()` 改为 `min(ctx − output_reserve_tokens, 阈值线, usable_window_cap)`（≥0 钳制）。阈值线（L4 用）不动。
- 涉及：`engine.py` DEFAULTS(120 起)、`_usable_window`(2238)；`config.example.yaml` + `README.md`(57 键表, 586 行)/`README.en.md` 键数同步；`tests/test_live_compact.py::WindowScalingTests`(1611) 加 case。

### P0-2 折批次上限按档分（4 / 8 / retry 继承）
- 上游：`MAX_ECON_FOLD_CHANGES = 4`（常规），`MAX_FOLD_CHANGES = 8`（urgent/cliff），retry 继承原档。
- 我们现状：一律 1–8（`engine.py:1643` 校验、`:1187` schema 文案、`:2903` 邀请文案、以及 `:1640` 错误串）。grant 里没有 maxChanges。
- 做法：DEFAULTS 加 `max_changes_econ: 4`、`max_changes_urgent: 8`；`_maybe_stage_fold_notice`（2692）建 grant 时把该档上限写进 `self._grant["max_changes"]`（retry 继承被拒/原 grant 的档）；`_tool_fold`（1627）按 grant 上限校验，超限返回清晰错误（列出上限）；schema 描述改成"1-8，实际上限见邀请（常规 4 / 紧急·重试 8）"；邀请文案按档写 1~4 / 1~8。
- 注意：现有 FoldTests(818) 里若有一次提交 >4 段的 econ 用例，要按新语义改（或显式 urgent）。补测试：econ 5 段被拒、urgent 8 段通过、retry 继承。
- 相关：`_fold_err`(1329)、`_groups_to_labels_map` 等。

### P0-3 Shadow 写入真 no-clobber + 失败 fail-closed
- 我们现状：`archive.py:70 _write_atomic(path, data, exclusive=True)` 是"先 `exists()` 再 `os.replace`"（有竞态），且多数调用忽略返回值（112/119/157/167/201/214）。
- 上游：并发下不覆盖、写失败 fail-closed、发布前核对身份/大小/mtime。
- 做法：exclusive=True 时用 `os.open(path, O_CREAT|O_EXCL|O_WRONLY, 0o600)` 直接写临时名后 `os.link(tmp, path)`（POSIX；EEXIST→返回 False 并清理 tmp），或 open O_EXCL 直写 path+fsync（注意半写文件）；非 exclusive 保持 tmp+fsync+replace。调用方：`save_text_archive`（fold/cut 归档，147 起）返回值必须检查，失败要上抛/回滚（不能"卡片写了没归档"）；`save_raw`(538) 同类。补并发测试（threads 同时写同 id：只有一个 True、文件内容完整、sha256 一致）。
- 测试文件：`tests/test_live_compact.py`（归档/读取用例附近加）。

### P0 验收
- 全套 pytest（见 §6）除已知冻结失败外无新增失败；含新测试。
- `node --check live_compact/desktop/plugin.js`（若动前端）。
- 隐私复扫为空；commit + tag **v1.0.6** + push；同步三台机（按 skill：本机 plugins 副本 + 远程 18/19）；`systemctl --user reload hermes-gateway`（禁 restart；18 走 adopt 脚本）。

---

## 3. P1（P0 之后；其中经济学是重点）

### P1-1 计数器拆分（小改）
- 上游：`foldCallCount`（fold 工具被接受/发起的调用次数）与 `stageFoldCount`（被折的范围数）分开。
- 我们：只有 `l3_fold_count += len(parsed_items)`（`engine.py:1872`），并随 state/status 序列化（322-326、461-465、835-839、879-883、917-921、961-965、1093-1097）。
- 做法：加 `fold_call_count`（每次 `_tool_fold` 成功计数 1）；保留 `l3_fold_count`（范围数）；面板/状态同时输出 `l3_folds`、`l3FoldCalls`。旧状态文件兼容。

### P1-2 价目/费率模块 + L3 经济学替换（核心）

**价目卡（每模型三价 USD/1M + 可选速度）**：
- 云：直接取标价（快照内置；来源 Upstream 1.4.1 `penro-rates.js` 的 MODEL_CATALOG，快照日期 2026-12-30）：
  - `deepseek-flash` / `deepseek-v4-flash` / `deepseek-v4.1-flash` = `[0.15, 0.003, 0.6]`（注：上游标 off-peak）
  - `deepseek-v4-pro` = `[0.66, 0.022, 1.98]`
  - `gpt-6.3-astra` = `[8, 0.4, 40]`
  - `gpt-5.4` = `[2.5, 0.25, 15]`（`pricingCliffTokens: 272000`）
  - 其它见上游文件；未列价模型 fallback `UNLISTED_CLOUD_RATES = [1, 0.05, 5]`
  - 上游 `LOCAL_COMPUTE_RATES = [10, 1, 25]`（flat/local 用，我们**不学**其停折叠行为）
- 本地（时间成本，用户口径：decode 80 tok/s、prefill 2000 tok/s）：
  - `C_h` 综合小时成本：电费(整机 0.6kW × ¥0.6/kWh = ¥0.36/h ≈ **$0.051/h**) + 折旧(¥14万/4年 = ¥4.0/h ≈ **$0.56/h**) = ≈ **$0.614/h**
  - `c = C_h/3600`；`r_in = c×1e6/S_pre`、`r_cr = c×1e6/S_cr`、`r_out = c×1e6/S_dec`
  - 结果（含折旧）：`[0.0853, 0.00853, 2.13] /1M` → 归一化 `[1, 0.10, 25]`；仅电费：整体 ÷12.1 → `[0.00704, 0.000704, 0.176]`
  - 假设：`S_cr = 10 × S_pre`（未实测；上游 local 卡同比例）；`cw=1`
  - 配置键（拟）：`billing_mode`(auto|metered|local|flat，默认待定见 §4)、`local_power_kw`、`local_kwh_price`、`local_depreciation_usd_per_hour`（或 `local_hour_cost_usd`）、`local_prefill_tok_s`、`local_decode_tok_s`、`cache_read_speed_ratio`、`cache_write_multiplier`、`price_overrides_json` 等。
- 榜单（可选、仅展示）：有价模型有效成本 `E = p + ρ×1e6/S`（ρ 时间影子价），质量分档人工标。

**Penro 公式（1.4.1，照抄进实现）**：
```
归一化: [1, c, o] = [r_in, r_cr/r_in, r_out/r_in]         (r_cr=0 → c=0.05)
L3 clamp: c* = min(c, 0.10); o* = max(o, 50·c*)
          kIn = cw/c*; kRewrite = max(0, kIn−1); kOut = o*/c*

c_fix  = max(1, round(latest + kOut×compactOut + kRewrite×suffixRewrite))
kRt    = max(1, round(latest + kOut×350 + kRewrite×400 + kIn×itemTokens))
rent   = savedTokens（每步累加；折叠后/quiet 冻结）
paybackCalls = max(20, 3·τ)   (τ 冷启 10，在线估计可选)
due:  rent积累 ≥ c_fix 且 rent·paybackCalls ≥ c_fix（并且过占用地板/minRelief/冷却）
地板: economicOccupancyFloor(u)=min(0.45u, 96000, 16000+0.08u)
下限: minEconomicRelief(u)=min(0.20u, max(12000, min(32000, 0.04u)))
```
**算例（1M 窗 u=838,860；latest 700k；折 200k、摘要 8k、suffix 10k；净省 192k；τ=10→payback 30 次）**：
| 卡 | 归一化 | c_fix(等价 tok) | c_fix USD | 每步 rent | 回本次数 | 30 次内判定 |
|---|---|---|---|---|---|---|
| deepseek-flash | [1,.02,4] | 2.79M | $0.0084 | $0.000576 | 14.5 | ✓ |
| gpt-6.3-astra | [1,.05,5] | 1.69M | $0.68 | $0.0768 | 8.8 | ✓ |
| 本地(含折旧,80/2000) | [1,.10,25] | 2.79M | $0.0238 | $0.00164 | 14.5 | ✓ |
| 本地仅电费 | 同比例 | 2.79M | $0.0019 | $0.000135 | 14.5 | ✓ |
| flat/coding plan | [1,.10,2.5]→clamp | 1.19M | — | rent=0 | — | ✗ 常规永不触发 |

（`$99/$200 coding plan` 上游不区分档位：flat → 边际 token 价 0 → `rentCost=0` → 常规经济触发永不成立，只剩近窗 urgent；额度/限流不在模型里。）

**替换点**：`engine.py`：
- `_maybe_stage_fold_notice`（2692）：现在的 `est_card = max(300, 10% span)`、`c_fix = suffix×0.45 + est_card×15×0.08`（**2830**）、通过条件 `saved >= max(block_min, c_fix×fold_conservatism)`（**2831-2834**）、score（2837）——换成上面的 rate 版 c_fix / 判定；
- 新增 rent 累积状态（done/active/summary 三个桶，参照上游 `penro-policy.decide`）；
- 保守起步：加开关 `economics: simple|penro`，默认先用 simple（或按用户确认直接 penro），旧键 `rewrite_penalty_ratio/output_over_cache_ratio/min_fold_saving/fold_conservatism` 保留兼容/映射说明。

**测试**：新增 `tests/test_live_compact.py` 的 rate/economics 测试（用上表数字做 golden）；`tests/test_host_simulation.py::TestL3Fold` 适配。

### P1-3 archiveMisses 最小版（可选）
- 上游：模型 read 回已折叠归档 = miss → `archiveMisses++`，τ 上调 ×1.35、冷却/门槛收紧；`latest` 预设不衰减（只 experimental 衰减）。
- 我们：有 `_q`（L1 动态阈值用，read 时 +0.02, cap 0.6，见 `_apply_ingress_l1` 1989 附近）。可先最小做"fold 归档被 read 计数 → 收紧下次邀请门槛/冷却"（不做全套 τ）。

---

## 4. 已确认的决定（2026-12-31）

1. `billing_mode` 默认 `metered`（A）；`local` 只由显式配置触发；`flat` → rent=0 只剩 urgent。
2. Penro **全估计器**：τ/q/步长统计/比率学习/三 preset（latest + paper-v1 + **experimental** 全做）/λ/h/cliff/rent/k\*/三池/piggyback/archiveMisses/冻结，全部实现。
3. L3 邀请时机选 **A**：仅在纯文本最终回合发常规邀请（urgent/retry 例外）。
4. 价目表只随发布打包快照（A），不做自动拉价。
5. `plugin.yaml` 已升 0.3.0。

---

## 5. 上游差异清单（1.4.1 / Penro 1.2.1，已核对）

要跟：usableWindow 组成(§2 P0-1)、maxChanges 4/8/retry(P0-2)、Shadow 写入(P0-3)、计数器拆分(P1-1)、rate 版经济学(P1-2)、archiveMisses(P1-3)、pricingCliff（`penro-rates.js` 卡里的 `pricingCliffTokens`，如 gpt-5.4 272k）、urgent 的 brakingMargin/重复一次（我们已有部分：`urgent_cooldown_calls`、`urgent_gap`）。
不照搬（DSH 宿主专属，Hermes 无对应物）：DSH 0.4.x 宿主版本压力公式、capsule/UI、prefix/first-step 优化、mounted presets、Windows 行为、native compaction 计数细节等。

**上游源码重取（GitHub raw 慢；用 npm/jsdelivr CDN）**：
```
mkdir -p /tmp/dshlc141 && cd /tmp/dshlc141 && \
curl -sfL https://registry.npmjs.org/dsh-live-compact/-/dsh-live-compact-1.4.1.tgz | tar xz --strip-components=1
# 关键文件: penro-rates.js(价目/CATALOG/local card) penro-policy.js(公式) penro-estimators.js penro-fold.js(守卫/决策)
# 版本查询: https://data.jsdelivr.com/v1/packages/gh/muzhi-xie/penro-loop → 最新 1.2.1
```

---

## 6. 明天开工 checklist

1. `skill_view(name='hermes-live-compact-maintenance')` + 读本文件；向用户复述要做哪几项（尤其 §4 的 1/2）再动手。
2. 按 §2 做 P0 三项（每项：改 → 加/改测试 → 跑）。
3. 测试：`~/.hermes/cache/scratch/pytest-venv/bin/python -m pytest tests/test_live_compact.py tests/test_panel_api.py tests/test_diagnose_script.py tests/test_host_simulation.py tests/test_anti_ghost_notice.py tests/test_panel_integration.py -q`
   - 已知历史失败（本轮改动前就存在，别误当回归）：`tests/test_panel_api.py::TestModuleImportAndRouter::test_import_with_mocked_fastapi_and_all_routes`、`tests/test_host_simulation.py::TestHostContract::test_register_and_abc_surface`、`tests/test_host_simulation.py::TestL3Fold::test_l3_invite_fold_and_atomic_rejection`、`tests/test_panel_integration.py::PanelIntegrationTest::test_freeze_and_unfreeze_via_overrides_file`。**其中 TestL3Fold 那条与 v1.0.3 的"一步一邀请"改动可能相关，先查清再判"已知"。**
4. 隐私复扫（skill 里的 grep）为空；`TROUBLESHOOTING.md` 与 `live_compact/TROUBLESHOOTING.md` `cmp` 一致；README 键数= DEFAULTS 键数（现 57，加键要改数字）。
5. 发布：commit → `git tag -a v1.0.6 -m ...`（或合并 P1 后 v1.1.0）→ push（key `~/.ssh/id_ed25519_github`）→ 同步三机 + reload（skill §"同步上线"/"远程两台机"；18 走 adopt 脚本；禁 restart）。
6. 汇报：给出改动表、测试结果、部署状态；并把本文件勾掉已做项。
