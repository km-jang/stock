// 휴대폰 화면. 시즌 폴더의 ledger.json(엔진 기록)과 orders/날짜.json(주문표)을 읽어 보여 주기만 한다.
// 보여 줄 시즌은 여기서 바꾼다. 다른 시즌은 주소 뒤에 ?s=폴더이름
const SEASONS = { practice: { name: '연습', days: 5, practice: true }, season1: { name: '시즌 1', days: 60 } };
const NOW = 'practice';

const $ = i => document.getElementById(i);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const won = n => Math.round(n).toLocaleString('ko-KR') + '원';
const pc = x => { const r = Math.round(x * 10) / 10; return (r > 0 ? '+' : '') + (r || 0).toFixed(1) + '%'; };
const cls = x => x > 0 ? 'up' : x < 0 ? 'down' : '';
const md = d => `${+d.slice(5, 7)}월 ${+d.slice(8, 10)}일`;

const asked = new URLSearchParams(location.search).get('s');
const folder = /^[\w-]+$/.test(asked || '') ? asked : NOW;
const season = SEASONS[folder] || { name: folder, days: 60 };

// 없는 파일은 null, 그 밖의 실패는 오류
async function get(path) {
  const r = await fetch(`${folder}/${path}`, { cache: 'no-cache' });
  if (r.status === 404) return null;
  if (!r.ok) throw Error(r.status);
  return r.json();
}

async function start() {
  const led = await get('ledger.json');
  if (!led) { $('msgt').textContent = `${season.name} 운용을 아직 시작하지 않았습니다. 첫 주문이 올라오면 여기에 나옵니다.`; return; }
  const days = [...new Set([...Object.keys(led.orders), led.last])];
  const orders = Object.fromEntries(await Promise.all(days.map(async d => [d, await get(`orders/${d}.json`)])));
  show(led, orders);
  $('msg').hidden = true;
  $('app').hidden = false;
  const chart = () => draw(led.curve, led.config.start_cash);
  chart();
  addEventListener('resize', chart);
}

function show(led, orders) {
  const base = led.config.start_cash, curve = led.curve, N = curve.length - 1, end = curve[N], acc = led.claude;
  const rate = v => (v / base - 1) * 100, R = rate(acc.equity), pl = acc.equity - base;
  const orderFor = slot => {            // 체결일 직전 거래일 저녁의 주문
    const before = curve.filter(p => p.d < slot.slice(0, 10)).pop();
    const b = before && orders[before.d]?.buy;
    return b && b.code === slot.slice(11) ? b : null;
  };
  const reviews = {};
  for (const o of Object.values(orders)) for (const r of o?.review || []) reviews[r.slot] = r;

  $('when').textContent = `${season.name} · ` + (N ? `${season.days}거래일 중 ${N}일째` : '첫 체결 전');
  $('eq').textContent = won(acc.equity);
  $('ret').innerHTML = `<b class="${cls(pl)}">${pc(R)}</b> <span class="meta">(${pl > 0 ? '+' : ''}${won(pl)}) · KODEX 200은 ${pc(rate(end.index))} · ${md(led.last)} 종가 기준</span>`;
  const good = R > 0 && end.top_pct <= 5, over = N >= season.days;
  $('v').textContent = acc.halted ? '반토막, 새로 사는 것을 멈추고 중간점검 중' : season.practice ? '연습 중, 성적에 넣지 않습니다'
    : !N ? '아직 첫 체결 전입니다' : over ? (good ? '합격' : '운과 구분 안 됨') : good ? '지금은 합격선 안' : '아직 운과 구분 안 됨';
  $('v2').textContent = (N ? `무작위 계좌 1,000개 중 상위 ${end.top_pct}%. ` : '')
    + (season.practice ? '주문부터 체결까지 제대로 도는지 보는 기간입니다.' : `${season.days}거래일째에 상위 5% 안이고 수익이 나 있어야 합격입니다.`);

  // 오늘 한 일
  $('dh').textContent = `${md(led.last)}에 한 일`;
  const o = orders[led.last], out = [], add = (t, s) => out.push(`<div class="do"><b>${esc(t)}</b><span class="meta">${esc(s)}</span></div>`);
  for (const t of led.trades.filter(t => t.d === led.last))
    t.side === 'buy' ? add(`${t.name} ${won(t.amount)} 샀습니다`, `직전 거래일에 낸 주문이 시가로 체결됐습니다. ${t.qty}주.`)
      : add(`${t.name} 팔았습니다 (${pc(t.ret_pct)})`, `이유: ${t.why}. ${t.days}일째에 팔았습니다.`);
  for (const e of led.events.filter(e => e.d === led.last)) add(e.name || '알림', e.what);
  if (o?.buy) add(`${o.buy.name} ${won(o.buy.amount)}어치 매수 주문`, `다음 거래일 시가에 삽니다. ${o.buy.why} (확신 ${o.buy.confidence || '적지 않음'}) 틀렸다고 볼 조건: ${o.buy.wrong_if}`);
  const nameOf = c => acc.positions.find(p => p.code === c)?.name || c, selling = new Set();
  const sell = (c, why) => { if (!selling.has(c)) { selling.add(c); add(`${nameOf(c)} 매도 예정`, `다음 거래일 시가에 팝니다. 이유: ${why}`); } };
  for (const p of acc.positions) {      // 엔진의 forced_sells와 같은 규칙
    if (!p.alert && p.last <= p.entry * (1 - led.config.stop)) sell(p.code, '손절');
    else if (p.days + 1 >= led.config.max_hold) sell(p.code, '보유 기간 끝');
  }
  for (const x of o?.sell || []) sell(x.code, x.why);
  for (const c in acc.pending_sells) sell(c, acc.pending_sells[c]);
  if (o?.note) add('판단 요약', o.note);
  if (!o) add('새 주문이 아직 없습니다', '주문표가 올라오면 여기에 나옵니다.');
  $('today').innerHTML = out.join('');

  // 들고 있는 종목
  const px = v => (Math.max(-7, Math.min(10, v)) + 7) / 17 * 100;
  const link = s => /^https?:\/\//.test(s) ? `<a href="${esc(s)}" target="_blank" rel="noopener noreferrer">${esc(s.split('/')[2])}</a>` : esc(s);
  const reason = b => b ? `<p>산 이유: ${esc(b.why)}</p><p>틀렸다고 볼 조건: ${esc(b.wrong_if)}</p><p>확신: ${esc(b.confidence || '적지 않음')}</p><p>참고: ${[].concat(b.sources || []).map(link).join(', ')}</p>` : '<p>주문표를 찾지 못했습니다.</p>';
  $('hold').innerHTML = (acc.positions.map(p => {
    const r = (p.last / p.entry - 1) * 100, a = Math.min(px(0), px(r)), w = Math.abs(px(r) - px(0));
    return `<div class="h"><div class="row"><b>${esc(p.name)}</b><b class="${cls(r)}">${pc(r)}</b></div><div class="meta">산 금액 ${won(p.cost)} · ${p.days}일째, 늦어도 ${led.config.max_hold}일째 매도</div>
<div class="track"><em style="left:${a}%;width:${w}%;background:var(${r > 0 ? '--up' : '--down'})"></em><s style="left:${px(-5)}%"></s><s style="left:${px(0)}%"></s></div><div class="ends"><span>손절 -5%</span><span style="left:${px(0)}%">산 값</span></div>
<details><summary>산 이유와 틀렸다고 볼 조건</summary>${reason(orderFor(p.slot))}</details></div>`;
  }).join('') || '<p class="meta">아직 없습니다.</p>') + `<div class="h row"><b>현금</b><b>${won(acc.cash)}</b></div>`;

  // 끝난 거래
  const C = led.trades.filter(t => t.side === 'sell').reverse();
  $('cs').textContent = C.length ? `${C.length}건 중 ${C.filter(c => c.ret_pct > 0).length}건 수익, 평균 ${pc(C.reduce((a, c) => a + c.ret_pct, 0) / C.length)} (비용 뺀 값). 누르면 산 이유와 복기가 열립니다.` : '아직 없습니다.';
  const top = Math.max(10, ...C.map(c => Math.abs(c.ret_pct)));
  $('closed').innerHTML = C.map(c => {
    const v = reviews[c.slot], up = c.ret_pct > 0;
    return `<button class="t" aria-expanded="false"><span>${esc(c.name)}</span><span class="bar"><em style="${up ? 'left:50%;border-radius:0 4px 4px 0' : 'right:50%;border-radius:4px 0 0 4px'};width:${Math.abs(c.ret_pct) / top * 50}%;background:var(${up ? '--up' : '--down'})"></em><u></u></span><span>${pc(c.ret_pct)}</span></button>
<div class="why">${v ? `<p><b>${esc(v.verdict)}.</b> ${esc(v.text)}</p>` : '<p>복기는 아직 쓰지 않았습니다.</p>'}<p>${md(c.bought)}에 사서 ${md(c.d)}에 팔았습니다 (${esc(c.why)}).</p>${reason(orderFor(c.slot))}</div>`;
  }).join('');
  document.querySelectorAll('.t').forEach(b => b.onclick = () => b.setAttribute('aria-expanded', b.nextElementSibling.classList.toggle('on')));
}

const LINES = [['클로드', '--me', 'claude'], ['KODEX 200', '--kx', 'index'], ['오늘의 5선', '--five', 'five']];
function draw(curve, base) {
  const N = curve.length - 1, X = Math.max(N, season.days), rate = v => (v / base - 1) * 100;
  const P = curve.map(p => Object.fromEntries(['claude', 'index', 'five', 'p5', 'p50', 'p95'].map(k => [k, rate(p[k])])));
  $('leg').innerHTML = LINES.map(r => `<span><i style="background:var(${r[1]})"></i>${r[0]} <b>${pc(P[N][r[2]])}</b></span>`).join('') + '<span><i class="b" style="background:var(--band)"></i>무작위 90%</span>';
  $('tb').innerHTML = '<tr><th>날짜</th>' + LINES.map(r => `<th>${r[0]}</th>`).join('') + '<th>무작위 하위 5%</th><th>상위 5%</th></tr>'
    + P.map((p, i) => `<tr><td>${md(curve[i].d)}</td>${LINES.map(r => `<td>${pc(p[r[2]])}</td>`).join('')}<td>${pc(p.p5)}</td><td>${pc(p.p95)}</td></tr>`).join('');

  const W = $('w').clientWidth, H = W < 500 ? 250 : 290, L = 42, Rr = 10, T = 10, B = 24;
  const all = P.flatMap(p => Object.values(p)), span = Math.max(2, ...all) - Math.min(-2, ...all);
  const gap = [1, 2, 5, 10, 20, 50].find(g => span / g <= 7) || 100;
  const lo = Math.floor(Math.min(-2, ...all) / gap) * gap, hi = Math.ceil(Math.max(2, ...all) / gap) * gap;
  const x = i => L + (W - L - Rr) * i / X, y = v => T + (H - T - B) * (hi - v) / (hi - lo);
  const line = k => P.map((p, i) => (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p[k]).toFixed(1)).join('');
  let o = '';
  for (let v = lo; v <= hi; v += gap) o += `<line x1="${L}" x2="${W - Rr}" y1="${y(v)}" y2="${y(v)}" stroke="var(${v ? '--grid' : '--mid'})"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${v > 0 ? '+' : ''}${v}%</text>`;
  const step = X <= 10 ? 1 : 20;
  for (let i = 0; i <= X; i += step) o += `<text x="${x(i)}" y="${H - 5}" text-anchor="${i === X ? 'end' : i ? 'middle' : 'start'}">${i ? i + '일' : '시작'}</text>`;
  o += `<path d="${line('p95')}${P.map((p, i) => 'L' + x(i) + ' ' + y(p.p5)).reverse().join('')}Z" fill="var(--band)" opacity=".75"/>`;
  for (const r of [...LINES].reverse()) o += `<path d="${line(r[2])}" fill="none" stroke="var(${r[1]})" stroke-width="${r[2] === 'claude' ? 3 : 2}" stroke-linejoin="round"/><circle cx="${x(N)}" cy="${y(P[N][r[2]])}" r="4.5" fill="var(${r[1]})" stroke="var(--card)" stroke-width="2"/>`;
  o += `<line id="xh" y1="${T}" y2="${H - B}" stroke="var(--mid)" visibility="hidden"/>`;
  const c = $('c'), tip = $('tip');
  c.setAttribute('viewBox', `0 0 ${W} ${H}`);
  c.innerHTML = o;
  c.onpointermove = c.onpointerdown = e => {
    const i = Math.max(0, Math.min(N, Math.round((e.clientX - c.getBoundingClientRect().left - L) / (W - L - Rr) * X))), h = $('xh');
    h.setAttribute('x1', x(i)); h.setAttribute('x2', x(i)); h.setAttribute('visibility', 'visible');
    tip.innerHTML = `<b>${md(curve[i].d)}</b><br>` + LINES.map(r => r[0] + ' ' + pc(P[i][r[2]])).join('<br>') + `<br>무작위 ${pc(P[i].p5)} ~ ${pc(P[i].p95)}`;
    tip.style.display = 'block';
    tip.style.left = Math.max(0, Math.min(x(i) + 10, W - tip.offsetWidth)) + 'px';
  };
  c.onpointerleave = () => { tip.style.display = 'none'; $('xh').setAttribute('visibility', 'hidden'); };
}

start().catch(() => { $('msg').hidden = false; $('app').hidden = true; $('msgt').textContent = '기록을 불러오지 못했습니다. 잠시 뒤 다시 열어 주세요.'; });
