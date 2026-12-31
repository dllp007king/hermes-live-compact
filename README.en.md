# live_compact — Four-Layer Context Compression Engine for Hermes

> 中文版：[README.md](./README.md) · This page is the English version

> **Having trouble? (Self-fixable by an AI agent.)** This package ships a troubleshooting manual written for AI agents ([`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md)) and a dependency-free diagnostic script ([`diagnose.py`](./diagnose.py)). Hand the package directory (or archive path) to a Hermes agent and let it read `TROUBLESHOOTING.md` and run `python3 diagnose.py --json` (add `--fix` to auto-repair config, `--rollback-to-compressor` for an emergency rollback to the official compressor).
> Manual self-check: `python3 ~/.hermes/plugins/live_compact/diagnose.py` (or the `diagnose.py` in the extracted directory).

`live_compact` is an external Context Engine plugin for Hermes. Through four layers — **L1 ingress archiving + L2 local deterministic cuts + L3 stage folds + L4 official fallback** — it compresses the context sent to the model without ever rewriting Hermes' persisted session history, while keeping a verifiable, readable verbatim archive on local disk.

| Layer | Name | One-liner | Extra LLM summary calls | Default switch |
| --- | --- | --- | --- | --- |
| L1 | Ingress lossless archiving (Ingress Offload) | Oversized / high-value tool results are replaced by preview cards at ingress; the original is archived to disk with a read-back pointer | None | `ingress_offload: true` |
| L2 | Local deterministic cut (Local Cut) | Extracts constraints, error lines and tool evidence with regex into `Spine extract.` cards, replacing complete closed tool rounds | None (zero model calls) | `local_cut: true` |
| L3 | Stage fold (Stage Fold) | Invites the model to submit a stage summary on the current turn via `<live_compact_notice>`, replacing a historical range in place | None (rides the current turn; the model writes the summary itself) | `stage_fold: true` |
| L4 | Physical-window fallback (Official Fallback) | Near the context-window threshold, delegates to Hermes' official `stock_compressor()` for a large summary, after backing up the original | Yes (calls the official compressor) | Enabled with the engine (threshold-controlled) |

---

## Credits and Origins

This plugin stands on the work of two authors, to whom we pay tribute:

- **DSH-live-compact** ("compress as you go", a four-layer context engine) — by **MerkyorLynn** (`Tranquillitatis-Lab/dsh-live-compact`, MIT license). The four-layer architecture (L1 ingress archiving / L2 local cut / L3 stage fold / L4 official fallback), the lossless Shadow archive, Freeze semantics, and the core idea of "compress as you go while preserving the prefix cache" all draw on this public work. This project's license follows DSH-live-compact and uses **MIT**.
- **Penro Loop** (*Penro Loop: The Endless Ascent Inside a Finite Context Window*) — by **Xiangjin Xie** (`arXiv:2612.27532`; companion code `muzhi-xie/penro-loop`, Apache-2.0 license). The **cache economics** behind the L1 dynamic threshold and the L3 fold gate — the cost of rewriting a prefix (cache invalidation) vs. the cost of keeping the original (output / carry cost), together with read-back probability `q` and reuse interval `τ` — comes from the methods and ideas of this paper.

To be clear: **methods and ideas are not copyrightable**. This plugin is an independent Python implementation of the above public work (in a different language from both the TypeScript penro-loop and the npm-based DSH implementation; the code is an original rewrite). We credit the sources whenever we use their methods, and all formulas and explanations in this document are written in this project's own words — no text is copied verbatim from the paper or upstream documentation. Citation: Xiangjin Xie, *Penro Loop: The Endless Ascent Inside a Finite Context Window*, arXiv:2612.27532 (2026).

## A Note on Training Data (Author Statement)

This project is built entirely on open licenses and public attribution. The author explicitly opposes using unauthorized copyrighted works — including pirated books — as training fuel, and disagrees with Anthropic (the company behind Claude) on how its training data is sourced.

To clarify: this project is released under the **MIT License**. Anyone (including Anthropic) may legally use, modify and distribute this code. The statement above is the author's position only; it imposes no additional restriction on the license and does not alter the rights granted by MIT.

---

## Changelog

### v1.1.0 (2026-12-31) — aligned with DSH-live-compact v1.4.1 / Penro Loop v1.2.1

- **L3 economics (Penro estimator)**: new `rates.py` (USD/1M price snapshot + local time-cost rate card); τ/q, step stats, summary/fold ratio EWMA; presets `latest` / `paper-v1` / `experimental`; λ/h, pricing cliff; rent accumulation + payback; k\* prefix optimum; done/active/fold pools + piggyback; `archiveMisses` brake; estimator state persisted in `state.json`.
- **Billing modes**: `billing_mode` = `metered` (default), `local` (explicit; local time-cost card; L2/L3 keep working), `flat` (rent=0, urgent-only), `auto`.
- **L3 rules**: routine batch ≤4 changes, urgent ≤8, retry inherits the tier; routine invitations only on pure-text final turns (urgent/retry excepted).
- **Window**: `usableWindow = min(ctx − output_reserve_tokens, threshold line, usable_window_cap)`.
- **Shadow**: exclusive writes now use `O_EXCL`/`os.link` (true no-clobber), fail-closed.
- **Counters**: `l3_fold_calls` (calls) vs `l3_folds` (ranges).
- **Panel**: capsule covers all new keys, shows `foldCalls`, `billing_mode` in the simple view (`plugin.yaml` 0.3.0).
- **Tests**: 6-file suite 87 passed; 9 new test files 104 tests (total 191 passed / 6 skipped / 0 failed).
- **Deferred (next release)**: pressure-tiered folding (suggest / request / must) and archive-capacity accounting.

Earlier releases: see `git tag` (v1.0.0–v1.0.5).

---

## Contents

- [Credits and Origins](#credits-and-origins)
- [A Note on Training Data (Author Statement)](#a-note-on-training-data-author-statement)
- [Changelog](#changelog)
- [Directory and Naming Conventions (Important)](#directory-and-naming-conventions-important)
- [Installation](#installation)
- [Enabling Configuration](#enabling-configuration)
- [How It Works](#how-it-works)
- [The Four Layers in Detail](#the-four-layers-in-detail)
- [Ghost Requests: Discovery and Cure](#ghost-requests-discovery-and-cure)
- [Configuration Reference](#configuration-reference)
- [Built-in Tool `live_compact_context`](#built-in-tool-live_compact_context)
- [Version Compatibility and Notes](#version-compatibility-and-notes)
- [Troubleshooting Quick Reference](#troubleshooting-quick-reference)
- [Rollback and Uninstall](#rollback-and-uninstall)
- [License](#license)

---

## Directory and Naming Conventions (Important)

1. **Plugin location**: Hermes user-level Context Engines live under `$HERMES_HOME/plugins/<name>/`.
   - `$HERMES_HOME` defaults to `~/.hermes`, or can be set via the `HERMES_HOME` environment variable.
   - `<name>` must match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`.
   - This plugin mandates the directory name **`live_compact`**, so the final target is `$HERMES_HOME/plugins/live_compact/`.

2. **Do not nest an extra level**: the source lives in the `live_compact/` subdirectory of this repo; on install, copy the **contents** of that subdirectory directly into `$HERMES_HOME/plugins/live_compact/`, i.e. `$HERMES_HOME/plugins/live_compact/engine.py`, not `$HERMES_HOME/plugins/live_compact/live_compact/engine.py`.

3. **Shadow archive root**: by default `$HERMES_HOME/compaction-spine/shadow/<session_id>/` (configurable via `shadow_dir` / `LC_SHADOW_ROOT`).

---

## Installation

### Option A: One-click install script (recommended)

```bash
bash scripts/install.sh            # Linux / macOS
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1   # Windows
```

The script copies `live_compact/` into `$HERMES_HOME/plugins/live_compact/`, patches `config.yaml` (sets `context.engine: "live_compact"`, adds `live_compact` to `plugins.enabled`, and adds `context_engine` to every `platform_toolsets` entry), backs up the original config with a timestamp, and prints next steps. It does **not** restart the gateway automatically (see "Reload" below).

### Option B: Manual install

1. Copy the **contents** of `live_compact/` into `$HERMES_HOME/plugins/live_compact/`.
2. Edit `$HERMES_HOME/config.yaml` (back up first):
   - `context.engine: "live_compact"`
   - `plugins.enabled`: append `live_compact` (keep existing entries)
   - Every `platform_toolsets` entry: append `context_engine` (an explicit per-platform list **overrides** global inheritance — a platform without `context_engine` will not see the tool at all)
3. Run `python3 diagnose.py --json` (or `--fix` to auto-repair) to verify.

### Option C: Hand it to an AI agent

Give the agent this package directory and say: "Read `TROUBLESHOOTING.md` and `README.md`, then install following the AI Agent SOP." The SOP in the Chinese README (`交给 AI Agent 安装：一键顺利安装 SOP（实战验证版）`) and `TROUBLESHOOTING.md` §1 are written for agents; the agent should run `diagnose.py --json` first, then `--fix`, and never restart the gateway itself.

### Reload (do not hard-restart)

After installing or changing config, reload the gateway with a drain reload so the current turn is not killed:

```bash
systemctl --user reload hermes-gateway
```

Never run `systemctl --user restart hermes-gateway` from inside a live turn — it kills the current reply.

---

## Enabling Configuration

Minimal `config.yaml` snippet:

```yaml
context:
  engine: "live_compact"
plugins:
  enabled:
    - live_compact
    # ... keep your existing plugins
```

All `live_compact` tuning keys live under `context.live_compact:` and are documented in the [Configuration Reference](#configuration-reference) and `config.example.yaml`. A few keys have `LC_*` environment-variable overrides (`LC_ENABLED`, `LC_SHADOW_ROOT`, `LC_L2_MIN_TOKENS`, `LC_MIN_TOKENS`, …).

---

## How It Works

On every model request, `select_context()` projects the conversation through the layers in order:

1. **L1 (ingress)**: oversized tool results are replaced by preview cards; originals are archived as `raw-*.txt` with a `[shadow:ingress:<id>]` read-back pointer.
2. **L2 (local cut)**: when the projected context exceeds `l2_min_tokens`, old complete tool rounds are replaced by `Spine extract.` cards (regex-extracted constraints, error lines, evidence). Originals are archived as `cut-*.txt`.
3. **L3 (stage fold)**: an ephemeral `<live_compact_notice>` is merged into the tail message, inviting the model to fold an old stage into a summary on the current turn. Folded originals are archived as `fold-*.txt`.
4. **L4 (official fallback)**: only near the window threshold, the engine delegates to Hermes' official `stock_compressor()` after restoring L1 originals and backing up everything as `official:<id>`.

Persisted session history is **never rewritten** — all compression happens in the request projection only. Anything replaced can be read back verbatim with the `live_compact_context` tool (`ingress:`, `cut:`, `fold:`, `official:` targets).

---

## The Four Layers in Detail

### L1: Ingress lossless archiving (`ingress_offload`)

Thresholds are dynamic (Penro cache economics): ordinary tools use a threshold of roughly **1,300–12,000 tokens** computed from `q`, `rewrite_over_cache_ratio` (4.0) and `output_over_cache_ratio` (15.0); `read` tools use a fixed 12,000-token floor; error-like results use `max(8000, dynamic)`. Results over `ingress_large_chars` (200,000 chars) always offload. Preview budget: `ingress_preview_tokens` (default 650). L1 never re-archives its own preview cards (cache-hit idempotence).

### L2: Local deterministic cut (`local_cut`)

Zero model calls. Only complete, closed tool rounds are cuttable; the last `keep_rounds` rounds stay verbatim. Cuts only happen when the projected context exceeds `l2_min_tokens` (default 48,000) or, at turn end, `l2_turn_end_min_tokens` (default 20,000) with a minimum gain. Existing cut cards are prefix-stable (monotonic): appending new rounds never re-cuts or shifts an existing card.

### L3: Stage fold (`stage_fold`, Penro cache economics)

The model folds on the current turn (no extra summary request). A fold is only offered when the expected cache saving covers the rewrite cost, with thresholds scaled to the usable window (`usable = min(context_length - output_reserve_tokens, threshold line, usable_window_cap)`, clamped at 0; `output_reserve_tokens` defaults to 0 and the L4 threshold line is untouched): routine invitations cap at `min(0.20*usable, clamp(12000, 32000, 0.04*usable))` and only touch completed phases (groups before the latest real user turn); when the remaining headroom drops to the upstream `brakingMargin` (`clamp(max(2*gP90, gMax)+400, 12000, min(0.35*usable, 24000))`) the invitation switches to urgent mode, bypasses the economics (net saving >= 256) and may repeat once per step. Folding archives the original first, then replaces the range with the model's summary plus a `[fold-span:<id>]` pointer. `text: null` deletes reversibly (`<live_compact_deleted/>`). Folds never touch the L4 `compression_count` counter.

Batch size is per tier: routine (econ) folds accept up to `max_changes_econ` (default 4) `changes` per submission, urgent folds up to `max_changes_urgent` (default 8); a `retry` inherits the original grant's tier. Invitations are only issued when **no tool chain is pending** (start of a new user turn or a pure-text final turn), one per step.

Economics are rate-based (`c_fix` / `kRt` / `rent` / payback from a normalized `[1, c, o]` rate card). `billing_mode` selects the card: `metered` (default, built-in USD/1M price snapshot, overridable via `price_overrides`), `local` (explicit; local models priced by time cost — `C_h = local_power_kw * local_kwh_price_usd + local_depreciation_usd_per_hour`, `c = C_h / 3600`, `r_in = c*1e6 / local_prefill_tok_s`, `r_cr = c*1e6 / (cache_read_speed_ratio * local_prefill_tok_s)`, `r_out = c*1e6 / local_decode_tok_s`, defaults ≈ `[0.085, 0.0085, 2.12]` USD/1M; L2/L3 still work normally), or `flat` (subscription: marginal price 0, so `rent = 0` — routine economics never fires, urgent only). `penro_preset` picks the estimator preset: `latest` (default, no archive-miss decay), `paper-v1`, or `experimental` (archive-miss decay).

### L4: Physical-window fallback (Official Fallback)

When `should_compress()` trips (default 80% of the context window), the engine restores L1 originals, backs up the full conversation as `official:<id>`, then calls Hermes' official `stock_compressor()`. A strict success gate rejects fallback/aborted/would-grow/unchanged results — those do **not** increment `compression_count` and return the original messages unchanged.

---

## Ghost Requests: Discovery and Cure

### Symptom

Early versions appended the L3 fold invitation (`<live_compact_notice>`) as a **standalone `role="user"` message** at the end of the request. The model treated it as a brand-new human instruction — producing "ghost requests": an extra turn out of nowhere, the model believing the user had issued a new task, and even folding ranges unrelated to the current work. In logs: an action taken with no user input at all.

### Root cause

Not the prompt content, but the **message shape**:

- Models (OpenAI and Anthropic wire formats alike) key off `role` only — they cannot distinguish a plugin hint from the user's own words. Any trailing `role="user"` row reads as a new user turn.
- Appending a standalone row also breaks message counts and tool-call pairing, and makes OpenAI / Anthropic behavior diverge.

### Cure (shipped)

`engine.py`'s `_attach_notice_to_tail()`:

1. **Never append a standalone `role="user"` row** — merge the notice into the existing tail `tool` or genuine `user` message (concatenation; no new message).
2. If the tail is an `assistant` message (or unrecognized), **skip the notice for this call** — better no hint than a fabricated user message.
3. After merging, drop the `api_content` sidecar so wire serialization uses the updated content; tool-call pairing is untouched.

Result: message count unchanged, user–tool pairing unchanged, identical wire behavior on OpenAI and Anthropic formats. Regression tests: `tests/test_anti_ghost_notice.py` and `test_l3_notice_invitation_and_fold_commit_roundtrip` in `tests/test_live_compact.py` (asserts the notice is merged into the last message and never becomes a standalone user row).

### Self-check

- Use `live_compact_context(action="status")` to see `notices_sent`. If the model "acts on its own" with no user input, check whether the request tail contains a standalone `<live_compact_notice>` user row (an old-version signature).
- After upgrading, do one real L3 fold: the notice should sit at the end of the last tool/user message, and the request message count should match the pre-fold count.

---

## Configuration Reference

All 71 keys correspond one-to-one with `DEFAULTS` in `engine.py` and live under `context.live_compact:`. Highlights:

| Key | Default | Meaning |
| --- | --- | --- |
| `enabled` | `true` | Master switch for L1/L2/L3 projection (L4 threshold decisions unaffected) |
| `ingress_offload` | `true` | L1 on/off |
| `ingress_preview_tokens` | `650` | Preview card token budget |
| `ingress_large_chars` | `200000` | Hard offload threshold (chars) |
| `local_cut` | `true` | L2 on/off |
| `l2_min_tokens` | `48000` | Mid-turn cut threshold (0 = auto, scales with usable window) |
| `l2_turn_end_min_tokens` | `20000` | Turn-end cut threshold (0 = auto) |
| `l2_start_ratio` | `0.30` | Auto L2 start as a fraction of the usable window (upstream `hybridL2Start`) |
| `l2_start_ratio_cap` | `0.55` | Relative cap used inside `hybridL2Start` |
| `big_gate` | `0` | Absolute L2 stop line; `0` = follow the usable window (L4 threshold) |
| `output_reserve_tokens` | `0` | Output reserve: `usable = min(context_length - output_reserve_tokens, threshold line, usable_window_cap)` (clamped ≥ 0); default 0 = unchanged, L4 threshold untouched |
| `usable_window_cap` | `0` | Upstream `penroUsableWindow`: caps the usable window to `min(threshold line, cap)` when `> 0`, shifting L2 start/`big_gate`/pressure line/urgent margin/economic gates earlier while leaving the L4 threshold untouched |
| `max_changes_econ` / `max_changes_urgent` | `4` / `8` | Per-submission `changes` cap for routine / urgent folds; `retry` inherits the original grant's tier |
| `billing_mode` | `"metered"` | `metered` (default, priced snapshot) / `local` (explicit, time-cost rate card) / `flat` (rent = 0, urgent only) |
| `penro_preset` | `"latest"` | Estimator preset (`latest` / `paper-v1` / `experimental`) |
| `local_power_kw` / `local_kwh_price_usd` / `local_depreciation_usd_per_hour` | `0.6` / `0.085` / `0.56` | Local time-cost card inputs (kW, USD/kWh, USD/h depreciation) |
| `local_prefill_tok_s` / `local_decode_tok_s` | `2000` / `80` | Local prefill / decode speeds (token/s) driving `r_in` / `r_out` |
| `cache_read_speed_ratio` / `cache_write_multiplier` | `10.0` / `1.0` | Cache-read speed vs. prefill; cache-write price multiplier |
| `active_work_hysteresis` / `price_overrides` | `2.0` / `{}` | Done/active boundary hysteresis; per-model `[input, cache_read, output]` USD/1M overrides |
| `keep_rounds` | `3` | Complete rounds always kept verbatim at the tail |
| `stage_fold` | `true` | L3 on/off |
| `min_fold_saving` | `12000` | Explicit override of the routine fold saving threshold (0 = ratio-based) |
| `fold_relief_ratio` | `0.04` | Routine relief floor as a fraction of the usable window (clamped 12k-32k) |
| `fold_occupancy_floor` | `16000` | Occupancy floor: `min(0.45u, cap, floor + ratio*u)` base |
| `fold_retry` | `true` | One scoped re-invitation after a rejected fold / successful `find` |
| `urgent_gap_calls` | `4` | Minimum call gap between urgent invitations |
| `urgent_min_relief` | `256` | Net-saving floor for urgent/retry folds (economics bypassed) |
| `braking_min_tokens` | `12000` | Braking margin lower bound |
| `braking_max_tokens` | `24000` | Braking margin upper bound (also capped at 0.35u) |
| `rewrite_over_cache_ratio` | `4.0` | Penro cache-economics coefficient |
| `output_over_cache_ratio` | `15.0` | Penro output-cost coefficient |
| `threshold_percent` | `0.8` | L4 trigger as a fraction of the context window |
| `shadow_dir` | `$HERMES_HOME/compaction-spine/shadow` | Archive root |

See `config.example.yaml` for the fully commented template.

---

## Built-in Tool `live_compact_context`

Actions: `read` (verbatim read-back of `ingress:` / `cut:` / `fold:` / `official:` archives, with `offset`/`limit`/`query`), `find` (search archived originals), `fold` / `replace` (submit stage summaries; `text: null` deletes reversibly), `status` (counters and effective config). The tool is read-only for archives; `fold`/`replace` only take effect after a notice grants the range.

---

## Version Compatibility and Notes

- Requires Hermes with the Context Engine plugin interface (`agent.context_engine.ContextEngine`).
- Archival is best-effort: if the archive write fails, the original message is kept and no counter is incremented.
- Freeze (`/live-compact freeze` semantics in DSH; here via config/panel) pauses L1/L2/L3 writes while keeping read-back and L4 available.
- Tests: `python -m pytest tests/ -q` from the repo root (pure stdlib `unittest` also works via `python -m unittest discover -s tests`).

---

## Troubleshooting Quick Reference

Start with `python3 diagnose.py --json` (add `--fix` to auto-repair). Full manual: [`TROUBLESHOOTING.md`](./TROUBLESHOOTING.md).

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| Plugin not active | `context.engine` still `compressor`, or plugin not in `plugins.enabled` | `diagnose.py --fix` |
| Model cannot see `live_compact_context` | A `platform_toolsets` entry lacks `context_engine` | `diagnose.py --fix` |
| L4 counter rises with L3 folds | Old version bug (fixed) | Upgrade; counters are independent now |
| `/compress` succeeds but L4 stays put | Panel reads stale `panel-status.json` / temp-instance write-back (fixed) | Upgrade; counts persist from disk latest |
| Model "acts on its own" without user input | Ghost request (old notice delivery) | Upgrade; notice is merged into the tail message |
| Panel shows wrong session / zero counts | Recent-session selection hijacked by temp dirs (fixed) | Upgrade; explicit `session_id` always wins |
| L3 invitations never land / L4 keeps triggering | Rate-based economics never due, or invitations only fire outside a tool chain (new user turn / final text) | See `TROUBLESHOOTING.md` C19: check `billing_mode`, `penro_preset`, `price_overrides` and invitation timing |

---

## Rollback and Uninstall

100% lossless rollback to the official compressor:

```bash
python3 ~/.hermes/plugins/live_compact/diagnose.py --rollback-to-compressor
systemctl --user reload hermes-gateway
```

This restores `context.engine: "compressor"` (config backup kept). Archives under `compaction-spine/shadow/` are harmless to keep or delete manually.

---

## License

This project is released under the **MIT License** (see [`LICENSE`](./LICENSE)), following the license choice of upstream DSH-live-compact (MerkyorLynn). Free to use, modify, distribute and commercialize, provided the copyright and license notice are retained.

See [Credits and Origins](#credits-and-origins) for attribution, and [A Note on Training Data (Author Statement)](#a-note-on-training-data-author-statement) for the author's position — the latter is a statement of values only and imposes no additional restriction on the MIT grant.
