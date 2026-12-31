(function () {
  "use strict";

  const SDK = window.__HERMES_PLUGIN_SDK__;
  if (!SDK || !window.__HERMES_PLUGINS__) return;

  const React = SDK.React;
  const h = React.createElement;
  const API_BASE = "/api/plugins/live_compact";

  async function apiGet(path, params) {
    const qs = new URLSearchParams();
    if (params) {
      Object.keys(params).forEach((k) => {
        const v = params[k];
        if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
      });
    }
    const url = API_BASE + path + (qs.toString() ? "?" + qs.toString() : "");
    const res = await fetch(url, { credentials: "same-origin" });
    let data = null;
    try { data = await res.json(); } catch (e) { data = { ok: false, error: "非 JSON 响应" }; }
    if (!res.ok) {
      const detail = data && data.detail ? data.detail : (res.status + " " + res.statusText);
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  async function apiPost(path, body) {
    const res = await fetch(API_BASE + path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    });
    let data = null;
    try { data = await res.json(); } catch (e) { data = { ok: false, error: "非 JSON 响应" }; }
    if (!res.ok) {
      const detail = data && data.detail ? data.detail : (res.status + " " + res.statusText);
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return data;
  }

  const S = {
    page: { padding: "20px", maxWidth: "1100px", margin: "0 auto", fontFamily: "inherit", color: "var(--foreground, #e5e7eb)" },
    h1: { fontSize: "20px", fontWeight: 700, margin: "0 0 4px 0" },
    sub: { fontSize: "12px", opacity: 0.7, marginBottom: "16px" },
    row: { display: "flex", flexWrap: "wrap", gap: "10px", alignItems: "center", marginBottom: "14px" },
    card: { background: "rgba(127,127,127,0.07)", border: "1px solid rgba(127,127,127,0.22)", borderRadius: "10px", padding: "14px", marginBottom: "14px" },
    grid4: { display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: "12px", marginBottom: "14px" },
    btn: { padding: "6px 12px", borderRadius: "6px", border: "1px solid rgba(127,127,127,0.35)", background: "rgba(127,127,127,0.12)", color: "inherit", cursor: "pointer", fontSize: "13px" },
    btnPrimary: { padding: "6px 12px", borderRadius: "6px", border: "1px solid rgba(99,102,241,0.6)", background: "rgba(99,102,241,0.25)", color: "inherit", cursor: "pointer", fontSize: "13px", fontWeight: 600 },
    input: { padding: "5px 8px", borderRadius: "6px", border: "1px solid rgba(127,127,127,0.35)", background: "transparent", color: "inherit", fontSize: "13px", width: "110px" },
    badge: { display: "inline-block", padding: "2px 8px", borderRadius: "999px", fontSize: "12px", fontWeight: 600 },
    pre: { whiteSpace: "pre-wrap", wordBreak: "break-word", fontSize: "12px", fontFamily: "monospace", background: "rgba(0,0,0,0.25)", padding: "10px", borderRadius: "6px", maxHeight: "420px", overflow: "auto" },
    label: { fontSize: "12px", display: "flex", flexDirection: "column", gap: "4px" },
  };

  function metricCard(title, count, saved, extra) {
    return h("div", { style: S.card, key: title },
      h("div", { style: { fontSize: "13px", opacity: 0.8, marginBottom: "6px" } }, title),
      h("div", { style: { fontSize: "24px", fontWeight: 700 } }, String(count)),
      h("div", { style: { fontSize: "12px", opacity: 0.7, marginTop: "4px" } }, "节省 tokens: " + String(saved || 0)),
      extra ? h("div", { style: { fontSize: "12px", opacity: 0.7, marginTop: "4px" } }, extra) : null
    );
  }

  const COMMON_FIELDS = [
    ["enabled", "总开关 (enabled)"],
    ["engine_mode", "引擎模式 (cloud/local)"],
    ["ingress_offload", "L1 入站归档"],
    ["ingress_preview_tokens", "L1 预览 token"],
    ["ingress_large_chars", "L1 大输入字符阈值"],
    ["ingress_min_tokens", "L1 最小 token"],
    ["read_tools", "L1 read 类工具(逗号分隔)"],
    ["exclude_tools", "L1 排除工具(逗号分隔)"],
    ["rewrite_over_cache_ratio", "重写/缓存比"],
    ["output_over_cache_ratio", "输出/缓存比"],
    ["local_cut", "L2 本地小切"],
    ["l2_min_tokens", "L2 轮中阈值"],
    ["l2_turn_end_min_tokens", "L2 轮末阈值"],
    ["l2_mid_turn_min_gain", "L2 最小净省"],
    ["l2_cooldown_calls", "L2 冷却调用"],
    ["keep_rounds", "保留最近轮数"],
    ["keep_round_tokens", "保留轮 token 预算"],
    ["chunk_min", "最小切块 token"],
    ["chunk_max", "最大切块 token"],
    ["l2_cross_user", "L2 可跨用户"],
    ["big_gate", "L2 停切线(0=auto)"],
    ["usable_window_cap", "可用窗口封顶(0=自动)"],
    ["stage_fold", "L3 阶段折叠"],
    ["fold_conservatism", "L3 保守系数"],
    ["penro_preset", "Penro 预设"],
    ["active_work_hysteresis", "活跃工作滞后"],
    ["rewrite_penalty_ratio", "L3 后缀重写惩罚"],
    ["min_fold_saving", "L3 最小节省(显式覆盖)"],
    ["fold_cooldown_calls", "L3 冷却调用"],
    ["hard_urgent_margin_tokens", "urgent 固定余量(0=auto)"],
    ["urgent_gap_calls", "urgent 间隔(调用)"],
    ["urgent_min_relief", "urgent 最小净省"],
    ["braking_p90_mult", "braking p90 倍数"],
    ["braking_padding_tokens", "braking padding"],
    ["braking_min_tokens", "braking 下限"],
    ["braking_max_tokens", "braking 上限"],
    ["braking_max_fraction", "braking 比例封顶"],
    ["l2_start_ratio", "L2 起线比例"],
    ["l2_start_ratio_cap", "L2 起线封顶比例"],
    ["l2_start_floor", "L2 起线绝对下限"],
    ["fold_occupancy_floor", "折叠占位门槛基数"],
    ["fold_occupancy_ratio", "折叠占位门槛比例"],
    ["fold_occupancy_cap", "折叠占位门槛上限"],
    ["fold_relief_ratio", "折叠最小净省比例"],
    ["fold_relief_cap_ratio", "折叠最小净省比例上限"],
    ["fold_relief_min", "折叠最小净省下限"],
    ["fold_relief_max", "折叠最小净省上限"],
    ["fold_self_pay_ratio", "单块自付比例"],
    ["fold_min_self_pay", "单块自付下限"],
    ["fold_retry", "拒绝/查询后重试邀请"],
    ["urgent_cooldown_calls", "urgent 冷却(调用)"],
    ["post_fold_gap_calls", "折叠后静默调用数"],
    ["fold_max_chars", "摘要最大字符"],
    ["threshold_percent", "L4 窗口比例"],
    ["threshold_tokens", "L4 绝对 token"],
    ["context_length_default", "默认窗口 token"],
    ["shadow_dir", "Shadow 目录"],
    ["shadow_max_mb", "Shadow 上限 MB"],
    ["restore_raw_for_official", "L4 前还原原文"],
    ["output_reserve_tokens", "输出预留 token"],
    ["max_changes_econ", "常规档单次折叠上限(段)"],
    ["max_changes_urgent", "紧急档单次折叠上限(段)"],
    ["billing_mode", "计费模式 (metered/local/flat/auto)"],
    ["local_power_kw", "本地整机功耗 kW"],
    ["local_kwh_price_usd", "电价 $/kWh"],
    ["local_depreciation_usd_per_hour", "折旧 $/小时"],
    ["local_prefill_tok_s", "本地 prefill 速度 tok/s"],
    ["local_decode_tok_s", "本地 decode 速度 tok/s"],
    ["cache_read_speed_ratio", "缓存读速度比"],
    ["cache_write_multiplier", "缓存写倍率"],
    ["penro_preset", "Penro 预设 (latest/paper-v1/experimental)"],
    ["active_work_hysteresis", "活跃工作滞回"],
    ["price_overrides", "价目覆盖(JSON 对象)"],
  ];

  function LiveCompactDashPage() {
    const [statusData, setStatusData] = React.useState(null);
    const [archives, setArchives] = React.useState([]);
    const [spans, setSpans] = React.useState([]);
    const [sessionId, setSessionId] = React.useState("");
    const [selectedTarget, setSelectedTarget] = React.useState("");
    const [readResult, setReadResult] = React.useState(null);
    const [query, setQuery] = React.useState("");
    const [formValues, setFormValues] = React.useState({});
    const [defaults, setDefaults] = React.useState({});
    const [message, setMessage] = React.useState("");
    const [error, setError] = React.useState("");

    const refresh = React.useCallback(async function () {
      try {
        setError("");
        const st = await apiGet("/status", { session_id: sessionId });
        setStatusData(st);
        if (!sessionId && st.active_session) setSessionId(st.active_session);
        const baseCfg = Object.assign({}, st.defaults || {}, st.live_compact_config || {});
        if (st.overrides && st.overrides.overrides) Object.assign(baseCfg, st.overrides.overrides);
        setFormValues(baseCfg);
        setDefaults(st.defaults || {});
        const sid = st.active_session || sessionId;
        const ar = await apiGet("/archives", { session_id: sid, limit: 40 });
        if (ar && ar.ok) {
          setArchives(ar.items || ar.archives || []);
          setSpans(ar.spans_preview || []);
        }
      } catch (e) {
        setError(String(e && e.message ? e.message : e));
      }
    }, [sessionId]);

    React.useEffect(() => {
      refresh();
      const t = setInterval(refresh, 5000);
      return () => clearInterval(t);
    }, [refresh]);

    async function doControl(action, persist) {
      try {
        setError("");
        const r = await apiPost("/control", { action: action, session_id: sessionId, persist: !!persist });
        if (!r.ok) setMessage(r.error || "操作未完成");
        else setMessage("操作成功: " + action);
        await refresh();
      } catch (e) {
        setError(String(e && e.message ? e.message : e));
      }
    }

    async function saveSessionSettings() {
      try {
        setError("");
        const r = await apiPost("/config/session", { session_id: sessionId, settings: formValues });
        if (r.ok) setMessage("会话热覆盖已生效（写入 panel-overrides.json）");
        else setMessage(r.error || "保存失败");
        await refresh();
      } catch (e) {
        setError(String(e && e.message ? e.message : e));
      }
    }

    async function savePersistentConfig(enableInPlugins) {
      try {
        setError("");
        const body = { settings: formValues };
        if (enableInPlugins !== null) body.enable_in_plugins = enableInPlugins;
        const r = await apiPost("/config", body);
        if (r.ok) setMessage(r.note || "已写入 config.yaml");
        else setMessage(r.error || "保存失败");
        await refresh();
      } catch (e) {
        setError(String(e && e.message ? e.message : e));
      }
    }

    async function readArchive(target, nextOffset) {
      try {
        setError("");
        setSelectedTarget(target);
        const r = await apiGet("/read", {
          target: target,
          offset: nextOffset || 1,
          limit: 120,
          query: query,
          session_id: sessionId,
        });
        if (nextOffset && readResult && readResult.target === target) {
          setReadResult(Object.assign({}, r, { lines: (readResult.lines || []).concat(r.lines || []) }));
        } else {
          setReadResult(r);
        }
      } catch (e) {
        setError(String(e && e.message ? e.message : e));
      }
    }

    const st = (statusData && statusData.status) || null;
    const isFrozen = st ? !!st.frozen : !!(statusData && statusData.frozen);
    const isEnabled = st ? st.enabled !== false : (statusData && statusData.enabled !== false);
    const overridesObj = (statusData && statusData.overrides) || null;
    const effectiveEnabled = overridesObj && overridesObj.overrides && typeof overridesObj.overrides.enabled === "boolean"
      ? overridesObj.overrides.enabled
      : isEnabled;

    return h("div", { style: S.page },
      h("div", { style: S.h1 }, "Live Compact 四层上下文压缩面板"),
      h("div", { style: S.sub }, "请求级投影压缩：L1 工具输出无损归档 · L2 本地确定性切割 · L3 缓存经济折叠 · L4 官方窗口兜底"),

      error ? h("div", { style: { ...S.card, borderColor: "#ef4444", color: "#fca5a5" } }, "错误：" + error) : null,
      message ? h("div", { style: { ...S.card, borderColor: "#10b981" } }, message) : null,

      h("div", { style: S.card },
        h("div", { style: S.row },
          h("span", { style: { ...S.badge, background: effectiveEnabled ? "rgba(16,185,129,0.2)" : "rgba(239,68,68,0.2)" } }, effectiveEnabled ? "引擎已启用" : "引擎已禁用"),
          isFrozen ? h("span", { style: { ...S.badge, background: "rgba(245,158,11,0.25)" } }, "已 Freeze（暂停 L1/L2/L3）") : null,
          h("span", { style: { ...S.badge, background: statusData && statusData.managed ? "rgba(99,102,241,0.25)" : "rgba(239,68,68,0.2)" } },
            "context.engine: " + ((statusData && statusData.config_engine) || "?")),
          h("span", { style: { fontSize: "12px", opacity: 0.75 } }, "模式: " + ((st && st.engine_mode) || (formValues.engine_mode) || "-")),
          h("span", { style: { fontSize: "12px", opacity: 0.75 } }, "模型: " + ((st && st.model) || "-"))
        ),
        h("div", { style: S.row },
          h("span", { style: { fontSize: "13px" } }, "会话 ID:"),
          h("input", {
            style: { ...S.input, width: "280px" },
            value: sessionId,
            placeholder: "留空自动选最近活跃会话",
            onChange: (e) => setSessionId(e.target.value),
          }),
          h("button", { style: S.btn, onClick: refresh }, "刷新"),
          h("button", { style: S.btnPrimary, onClick: () => doControl(isFrozen ? "unfreeze" : "freeze") }, isFrozen ? "解除 Freeze" : "Freeze（冻结压缩）"),
          h("button", { style: S.btn, onClick: () => doControl(effectiveEnabled ? "disable" : "enable") }, effectiveEnabled ? "禁用引擎" : "启用引擎"),
          h("button", { style: S.btn, onClick: () => doControl("force_fold_invite") }, "强制 L3 折叠邀请"),
          h("button", { style: S.btn, onClick: () => doControl("reset_overrides") }, "重置会话覆盖")
        ),
        h("div", { style: { fontSize: "12px", opacity: 0.7 } },
          "归档根目录: " + ((statusData && statusData.archive_root) || "-") +
          (statusData && statusData.is_config_only ? " ｜ 引擎尚未写入 panel-status.json（请先发送一条消息并确认 Gateway 已重启）" : "")
        )
      ),

      h("div", { style: S.grid4 },
        metricCard("L1 工具入站卸载", st ? st.l1_offloads : 0, st ? st.l1_saved_tokens : 0, "预览卡片替换原始长输出"),
        metricCard("L2 本地小切", st ? st.l2_cuts : 0, st ? st.l2_saved_tokens : 0, "活跃 spans: " + (st ? st.active_spans : 0)),
        metricCard("L3 阶段折叠", st ? st.l3_folds : 0, st ? st.l3_saved_tokens : 0, "邀请提醒次数: " + (st ? st.notices_sent : 0)),
        metricCard("L4 官方压缩兜底", st ? st.compression_count : 0, 0, "窗口阈值: " + (st && st.threshold_tokens ? st.threshold_tokens : "-") + " tokens")
      ),

      st ? h("div", { style: S.card },
        h("div", { style: { fontWeight: 600, marginBottom: "8px" } }, "上下文占用"),
        h("div", { style: { fontSize: "14px", marginBottom: "6px" } },
          "Prompt tokens: " + (st.last_prompt_tokens || 0) + " / " + (st.context_length || 0) +
          " (" + (st.usage_percent || 0) + "%) · 总 tokens: " + (st.last_total_tokens || 0)),
        h("div", { style: { height: "8px", background: "rgba(127,127,127,0.2)", borderRadius: "4px", overflow: "hidden" } },
          h("div", { style: { width: Math.min(100, st.usage_percent || 0) + "%", height: "100%", background: "#6366f1" } })
        )
      ) : null,

      h("div", { style: S.card },
        h("div", { style: { fontWeight: 600, marginBottom: "10px" } }, "阈值与行为参数"),
        h("div", { style: { display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(210px, 1fr))", gap: "10px", marginBottom: "12px" } },
          COMMON_FIELDS.map(([key, label]) => {
            const val = formValues[key];
            const proto = defaults[key];
            if (typeof proto === "boolean") {
              return h("label", { key: key, style: { ...S.label, flexDirection: "row", alignItems: "center", gap: "8px" } },
                h("input", {
                  type: "checkbox",
                  checked: !!val,
                  onChange: (e) => setFormValues(Object.assign({}, formValues, { [key]: e.target.checked })),
                }),
                label
              );
            }
            return h("label", { key: key, style: S.label },
              label,
              h("input", {
                style: S.input,
                type: typeof proto === "number" ? "number" : "text",
                step: typeof proto === "number" && !Number.isInteger(proto) ? "0.05" : "1",
                value: val === undefined || val === null ? "" : String(val),
                onChange: (e) => {
                  const raw = e.target.value;
                  const v = typeof proto === "number" ? (raw === "" ? "" : Number(raw)) : raw;
                  setFormValues(Object.assign({}, formValues, { [key]: v }));
                },
              })
            );
          })
        ),
        h("div", { style: S.row },
          h("button", { style: S.btnPrimary, onClick: saveSessionSettings }, "会话级热覆盖（立即生效）"),
          h("button", { style: S.btn, onClick: () => savePersistentConfig(null) }, "持久写入 config.yaml"),
          h("button", { style: S.btn, onClick: () => savePersistentConfig(true) }, "持久写入并启用 plugins.enabled"),
          h("button", { style: S.btn, onClick: () => savePersistentConfig(false) }, "从 plugins.enabled 移除")
        ),
        h("div", { style: { fontSize: "12px", opacity: 0.65 } }, "提示：会话热覆盖立即生效且重启会话前持续保留；写入 config.yaml 的持久配置通常在重载配置或新会话后生效。若 Web Dashboard 提示插件 API 未挂载，请在 config.yaml 的 plugins.enabled 中加入 \"live_compact\" 后重启。")
      ),

      h("div", { style: S.card },
        h("div", { style: { fontWeight: 600, marginBottom: "8px" } }, "活跃折叠/切割 Spans（内存预览）"),
        spans.length === 0 ? h("div", { style: { fontSize: "12px", opacity: 0.6 } }, "暂无活跃 span 记录") :
          h("div", null, spans.slice().reverse().map((sp, idx) =>
            h("div", { key: (sp.id || idx) + "_sp", style: { fontSize: "12px", padding: "4px 0", borderBottom: "1px solid rgba(127,127,127,0.1)" } },
              h("code", null, "[" + (sp.kind || "cut") + ":" + (sp.id || "") + "] "),
              "tokens=" + (sp.tokens || 0) + " saved=" + (sp.saved || 0) + " ｜ " + (sp.first_line || "")
            )
          ))
      ),

      h("div", { style: S.card },
        h("div", { style: { fontWeight: 600, marginBottom: "8px" } }, "磁盘归档原文回读（L2/L3/L4 原文 + L1 ingress 原文）"),
        h("div", { style: S.row },
          h("input", { style: { ...S.input, width: "200px" }, placeholder: "输入 ingress:<tool_call_id>", onChange: (e) => setSelectedTarget(e.target.value), value: selectedTarget && selectedTarget.startsWith("ingress:") ? selectedTarget : "" }),
          h("button", { style: S.btn, onClick: () => selectedTarget && readArchive(selectedTarget) }, "读取 ingress / 当前目标"),
          h("span", { style: { fontSize: "12px", opacity: 0.7 } }, "过滤 query:"),
          h("input", { style: S.input, value: query, onChange: (e) => setQuery(e.target.value) })
        ),
        archives.length === 0 ? h("div", { style: { fontSize: "12px", opacity: 0.6 } }, "暂无 cut / fold / official 磁盘归档") :
          h("div", { style: { maxHeight: "220px", overflow: "auto", marginBottom: "10px" } },
            archives.map((it) =>
              h("div", {
                key: it.target,
                style: { display: "flex", justifyContent: "space-between", alignItems: "center", padding: "5px 6px", fontSize: "12px", borderBottom: "1px solid rgba(127,127,127,0.12)", cursor: "pointer" },
                onClick: () => readArchive(it.target),
              },
                h("span", null, h("code", null, it.target), " ｜ " + (it.bytes || 0) + " B ｜ " + (it.first_line || "")),
                h("button", { style: S.btn, onClick: (e) => { e.stopPropagation(); readArchive(it.target); } }, "查看")
              )
            )
          ),
        readResult ? h("div", null,
          h("div", { style: { fontSize: "12px", marginBottom: "6px" } },
            "目标: " + readResult.target + " ｜ 总行数: " + (readResult.totalLines || readResult.total_lines) + " ｜ 本页返回 " + (readResult.lines || []).length + " 行"),
          h("pre", { style: S.pre },
            (readResult.lines || []).map((ln) => String(ln.line).padStart(4, " ") + " | " + ln.text).join("\n")
          ),
          readResult.nextOffset ? h("button", { style: { ...S.btn, marginTop: "8px" }, onClick: () => readArchive(readResult.target, readResult.nextOffset) }, "加载下一页 (offset=" + readResult.nextOffset + ")") : null
        ) : null
      )
    );
  }

  window.__HERMES_PLUGINS__.register("live_compact", LiveCompactDashPage);
})();
