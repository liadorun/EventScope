// The price service returns New York timestamps and the last fully visible calendar day.
export function pricing(data, esc) {
  const d = data || {};
  const stamp = Date.parse(d.as_of);
  const eastern = String(d.as_of || '');
  if (!Number.isFinite(stamp) || !d.through) return '<p class="muted">当前工作区没有可用的行情时点。</p>';
  const day = eastern.slice(0, 10);
  const cutoff = eastern.slice(11, 19) < '23:59:59'
    ? new Date(Date.parse(day) - 86400000).toISOString().slice(0, 10) : day;
  const end = [cutoff, d.through, d.end || cutoff].sort()[0];
  const visible = date => /^\d{4}-\d{2}-\d{2}$/.test(date) && date >= d.start && date <= end;
  const quotes = (d.series || []).filter(p => visible(p.date) && p.kind === 'close' && Number.isFinite(p.close) && p.close > 0);
  const marks = (d.disclosures || []).filter(m => visible(m.date) && Date.parse(m.available_at) <= stamp)
    .sort((a, b) => a.available_at.localeCompare(b.available_at));
  const amount = (n, digits = 2) => Number.isFinite(n) ? n.toFixed(digits) : '—';
  const metric = (title, value) => `<div><div class="muted" style="font-size:13px">${title}</div><strong style="font-size:19px">${value}</strong></div>`;
  const row = 'display:flex;flex-wrap:wrap;gap:12px 32px;margin:14px 0';
  const box = 'class="panel id-section" style="padding:14px;min-width:0;margin:14px 0 0"';
  let html = `<section ${box}><h3>${esc(d.symbol)} · 未复权收盘价</h3>
    <p class="muted">美东日线截至 ${esc(end)} · 美元 · ${quotes.length} 个交易日</p>`;

  if (quotes.length) {
    const first = quotes[0], last = quotes[quotes.length - 1];
    const values = quotes.map(p => p.close);
    const low = Math.min(...values), high = Math.max(...values);
    const pad = (high - low || low * .1) * .12;
    const t0 = Date.parse([first.date, ...marks.map(m => m.date)].sort()[0]);
    const t1 = Date.parse([last.date, ...marks.map(m => m.date)].sort().pop());
    const x = date => t0 === t1 ? 500 : 8 + 984 * (Date.parse(date) - t0) / (t1 - t0);
    const y = v => 200 * (high + pad - v) / (high - low + 2 * pad);
    const points = quotes.map(p => x(p.date).toFixed(2) + ',' + y(p.close).toFixed(2)).join(' ');
    const ticks = [high, (high + low) / 2, low].filter((n, i, all) => all.indexOf(n) === i);
    const at = (date, v) => `position:absolute;left:${x(date)/10}%;top:${y(v)/2}%;transform:translate(-50%,-50%)`;
    html += `<div style="${row}">${metric('最近收盘 · ' + last.date, amount(last.close))}
      ${metric('区间最低收盘', amount(low))}${metric('区间最高收盘', amount(high))}</div>
      <div style="position:relative;height:195px;margin:16px 8px 4px 58px">
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 200" preserveAspectRatio="none" width="100%" height="100%" role="img" aria-label="可见区间的收盘价走势，虚线标记公告日期">
          ${ticks.map(n => `<path d="M0 ${y(n)}H1000" stroke="var(--line)" />`).join('')}
          ${marks.map(m => `<path d="M${x(m.date)} 0V200" stroke="var(--amber)" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>`).join('')}
          <polyline points="${points}" fill="none" stroke="var(--blue)" stroke-width="2" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
        </svg>
        ${ticks.map(n => `<span class="muted" style="position:absolute;right:calc(100% + 6px);top:${y(n)/2}%;transform:translateY(-50%);white-space:nowrap;font-size:12px">${amount(n)}</span>`).join('')}
        <span style="${at(last.date,last.close)};height:8px;width:8px;border-radius:50%;background:var(--blue)"></span>
      </div>
      <div class="muted" style="display:flex;justify-content:space-between;margin-left:58px;font-size:12px"><span>${new Date(t0).toISOString().slice(0,10)}</span>${t0 === t1 ? '' : '<span>' + new Date(t1).toISOString().slice(0,10) + '</span>'}</div>`;
  } else {
    html += `<p style="margin-top:14px">${d.status === 'unavailable' ? '当前数据源未收录该证券的行情。' : '所选时段暂无可见的收盘价。'}</p>`;
  }
  if (marks.length) {
    const close = new Map(quotes.map(p => [p.date, p.close]));
    html += `<table style="width:100%;border-collapse:collapse;text-align:left;margin-top:18px;font-size:13px">
      <thead class="muted"><tr><th>公告日期</th><th>公司与期次</th><th style="text-align:right">当日收盘（美元）</th></tr></thead>
      <tbody>${marks.map((m, i) => `<tr style="border-top:1px solid var(--line)"><td style="padding:8px 0">${m.date}</td><td title="SEC 申报号 · ${esc(m.accession)}">${esc(d.symbol)} · 第 ${i + 1} 期</td><td style="text-align:right">${amount(close.get(m.date))}</td></tr>`).join('')}</tbody></table>`;
  }
  html += '</section>';
  const s = d.simulation;
  if (s?.settlement && visible(s.date) && s.conversion?.date === s.date && s.entry?.date <= s.date) {
    const v = s.settlement;
    html += `<section ${box}><h3>固定持有区间模拟 · ${esc(s.entry.date)} 至 ${s.date}</h3>
      <div style="${row}">${metric('买入价（美元）', amount(s.entry.price))}
      ${metric('交割折算价值（美元/股）', amount(s.conversion.close, 4))}
      ${metric('现金股息（美元/股）', amount(v.income))}${metric('含息收益率', amount(v.totalPct) + '%')}</div>
      <p class="muted">${esc(s.scope)} 交割折算价值单列，不计入收盘价曲线。</p></section>`;
  }
  return html;
}
