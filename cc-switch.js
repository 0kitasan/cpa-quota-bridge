({
  request: {
    url: "{{baseUrl}}".trim().replace(/\/+$/, "").replace(/\/v1$/, "") + "/v1/quota/codex",
    method: "GET",
    headers: { Authorization: "Bearer {{apiKey}}" }
  },
  extractor: function (response) {
    const invalid = (message) => ({
      planName: "Codex 订阅额度", isValid: false, invalidMessage: message
    });
    if (!response || response.schema_version !== 1 || !Array.isArray(response.accounts)) {
      return [invalid("额度响应格式不受支持")];
    }
    if (!response.accounts.length) {
      const messages = {
        credentials_missing: "服务端尚未配置管理凭据",
        no_accounts: "没有可查询的 Codex 账号",
        query_failed: "查询失败，暂无上次成功数据"
      };
      return [invalid(messages[response.query_status] || "暂无额度缓存")];
    }
    const now = Date.now() / 1000;
    const beijing = (s) => {
      if (!Number.isFinite(s)) return null;
      const date = new Date((s + 8 * 3600) * 1000);
      return Number.isFinite(date.getTime()) ? date.toISOString() : null;
    };
    const today = beijing(now).slice(0, 10);
    const format = (s, shortToday) => {
      const text = beijing(s);
      if (!text) return "未知";
      const time = text.slice(11, 16);
      return shortToday && text.slice(0, 10) === today
        ? time : text.slice(5, 10) + " " + time;
    };
    const letter = (index) => {
      let value = "";
      for (let n = index + 1; n > 0; n = Math.floor((n - 1) / 26)) {
        value = String.fromCharCode(65 + (n - 1) % 26) + value;
      }
      return value;
    };
    const accounts = response.accounts.slice().sort((a, b) =>
      a.id < b.id ? -1 : a.id > b.id ? 1 : 0
    );
    return accounts.flatMap((account, index) => [
      ["five_hour", "5 小时"], ["weekly", "每周"]
    ].map(([key, label]) => {
      const w = (account.windows || {})[key] || {};
      const expired = w.cache_expired || (Number.isFinite(w.reset_at) && w.reset_at <= now);
      const valid = !expired && Number.isFinite(w.remaining_percent) && Number.isFinite(w.reset_at);
      const times = [format(w.reset_at, false) + " 重置", format(w.last_success_at, true) + " 更新"];
      const status = [];
      if (expired) status.push("缓存过期");
      if (w.query_failed) status.push("查询失败");
      if (!valid && !expired && !w.query_failed) status.push("暂无额度");
      if (valid && w.status === "quota_exhausted") status.push("额度耗尽");
      if (response.activity_log_limited) status.push("活动日志受限");
      if (response.activity === "idle") status.push("空闲");
      const planName = "Codex " + label + (accounts.length > 1 ? " " + letter(index) : "");
      if (!valid) {
        return { planName, isValid: false, invalidMessage: status.concat(times).join(" · ") };
      }
      return { planName, isValid: true, remaining: w.remaining_percent,
        used: w.used_percent, total: 100, unit: "%", extra: times.concat(status).join(" · ") };
    }));
  }
})
