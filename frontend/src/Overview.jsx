import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import Icon from './Icon.jsx'

// ภาพรวม — the first screen (redesign 2026-10, approved on the design canvas). It answers, in
// order: what do I have to do now, how far is each Service Type, is the reading working, who can
// take more work, and did the latest albums repeat anything. Counted the way the customer counts:
// by Service Type, not by folder (overview.py).

const fmt = (n) => (n ?? 0).toLocaleString('th-TH')
const TH_MONTHS = ['ม.ค.', 'ก.พ.', 'มี.ค.', 'เม.ย.', 'พ.ค.', 'มิ.ย.', 'ก.ค.', 'ส.ค.', 'ก.ย.', 'ต.ค.', 'พ.ย.', 'ธ.ค.']
const day = (iso) => { const d = new Date(`${iso}T00:00:00`); return `${d.getDate()} ${TH_MONTHS[d.getMonth()]}` }
const range = (a, b) => `${day(a)} – ${day(b)} ${new Date(`${b}T00:00:00`).getFullYear()}`
const wk = (label) => (label || '').replace(/^\d{4}-W/, 'WK')
const clock = (s) => (s ? new Date(s).toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' }) : '–')
const ago = (s) => {
  if (!s) return ''
  const m = Math.round((Date.now() - new Date(s).getTime()) / 60000)
  return m < 1 ? 'เมื่อสักครู่' : m < 60 ? `${m} นาทีก่อน` : `${Math.round(m / 60)} ชม.ก่อน`
}
const when = (s) => {
  if (!s) return ''
  const d = new Date(String(s).replace(' ', 'T'))
  const today = new Date()
  const y = new Date(today); y.setDate(today.getDate() - 1)
  const t = d.toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' })
  if (d.toDateString() === today.toDateString()) return `วันนี้ ${t}`
  if (d.toDateString() === y.toDateString()) return `เมื่อวาน ${t}`
  return `${d.getDate()} ${TH_MONTHS[d.getMonth()]} ${t}`
}
const TONE = {
  danger: 'bg-danger-bg text-danger-ink', warn: 'bg-warn-bg text-warn-ink',
  wait: 'bg-wait-bg text-wait-ink', ok: 'bg-ok-bg text-ok-ink',
}

function Card({ children, className = '', ...rest }) {
  return <section className={`bg-white border border-line rounded-xl ${className}`} {...rest}>{children}</section>
}

function Todos({ todos, onAct }) {
  return (
    <Card aria-labelledby="todo-h" className="p-4 sm:px-6 sm:py-5">
      <h2 id="todo-h" className="text-[17px] font-semibold">ต้องทำต่อ</h2>
      <p className="text-sm text-muted mb-2">เรียงจากเรื่องที่ควรทำก่อน</p>
      <ul>
        {todos.map((t) => (
          <li key={t.kind} className="flex items-center gap-4 py-3.5 border-t border-line-soft">
            <span className={`w-9 h-9 shrink-0 rounded-[10px] flex items-center justify-center font-semibold text-[15px] ${TONE[t.tone]}`}>{t.mark}</span>
            <div className="flex-1 min-w-0">
              <p className="font-medium">{t.title}</p>
              <p className="text-sm text-muted">{t.sub}</p>
            </div>
            {t.action && (
              <button onClick={() => onAct(t.go)}
                className="shrink-0 min-h-10 px-4 rounded-lg border border-line hover:bg-ground text-sm font-medium flex items-center gap-1">
                <span className="hidden sm:inline">{t.action}</span>
                <Icon name="chevron" size={18} className="sm:hidden" label={t.action} />
              </button>
            )}
          </li>
        ))}
      </ul>
    </Card>
  )
}

/** What Gemini is doing with the pictures handed to it, asked live (/api/batches asks Gemini
 *  about each open batch). It lived on the old reading screen behind the gear; it is the one
 *  question asked between rounds: are the answers back yet? */
function useBatches() {
  const [b, setB] = useState(null)
  useEffect(() => {
    let alive = true
    const load = () => api.batches().then((d) => { if (alive) setB(d) }).catch(() => {})
    load()
    const t = setInterval(load, 60000)
    return () => { alive = false; clearInterval(t) }
  }, [])
  return b
}

/** Is a reading round running on GitHub right now (/api/ingest/live)? The database hears of a
 *  round only when its Python starts, minutes after the press, so this asks GitHub. Right after
 *  a press, and while GitHub has not started the run, it asks every 5 seconds; otherwise every 30. */
function useLive(onEnd) {
  const [live, setLive] = useState(null)
  const [watching, setWatching] = useState(false)
  const was = useRef(false)
  const load = useCallback(() => api.ingestLive().then(setLive).catch(() => setLive({ known: false })), [])
  const quick = watching || live?.state === 'queued'
  useEffect(() => {
    load()
    const t = setInterval(() => { if (!document.hidden) load() }, quick ? 5000 : 30000)
    const back = () => { if (!document.hidden) load() }
    document.addEventListener('visibilitychange', back)
    return () => { clearInterval(t); document.removeEventListener('visibilitychange', back) }
  }, [quick, load])
  useEffect(() => {
    if (!watching) return undefined
    const t = setTimeout(() => setWatching(false), 120000)
    return () => clearTimeout(t)
  }, [watching])
  useEffect(() => {
    if (live?.active) setWatching(false)
    if (was.current && live?.known && !live.active) onEnd()
    was.current = !!live?.active
  }, [live])                                       // eslint-disable-line react-hooks/exhaustive-deps
  return [live, watching, () => { setWatching(true); load() }, load]
}

function Reading({ r, onRead, onRoundEnd, busy, note }) {
  const [walk, setWalk] = useState(false)
  const [cancel, setCancel] = useState(false)
  const b = useBatches()
  const [live, watching, watch, recheck] = useLive(onRoundEnd)
  const out = b?.waiting_images || 0
  const ready = b?.ready_images || 0
  const oldest = (b?.batches || []).filter((x) => !x.finished_at).map((x) => x.created_at).sort()[0]
  const active = live?.known ? live.active : r.running
  const queued = active && live?.state === 'queued'
  const since = live?.started_at || (r.running ? r.last_started : null)
  const starting = watching && !active
  const press = () => onRead({ forceWalk: walk, cancelBatches: cancel }).then((ok) => (ok ? watch() : recheck()))
  return (
    <Card aria-labelledby="read-h" className="p-4 sm:px-6 sm:py-5 flex flex-col gap-3">
      <h2 id="read-h" className="text-[17px] font-semibold">การอ่านรูป</h2>
      <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-2.5 text-sm">
        <dt className="text-muted">อ่านรอบล่าสุด</dt>
        <dd>{active ? `${queued ? 'รอเริ่มรอบ' : 'กำลังอ่านอยู่'}${since ? ` · ${queued ? 'สั่งไว้' : 'เริ่ม'} ${clock(since)} (${ago(since)})` : ''}` : r.last_finished ? `${clock(r.last_finished)} · ${ago(r.last_finished)}` : 'ยังไม่เคยอ่าน'}</dd>
        <dt className="text-muted">รอบถัดไป</dt><dd>ประมาณ {r.next}</dd>
        <dt className="text-muted">รอผลอ่าน</dt><dd>{fmt(r.total)} รูป</dd>
        <dt className="text-muted">ส่งให้ AI อ่าน</dt>
        <dd>{!b ? '…' : out === 0 ? 'ไม่มีค้าง' : ready >= out ? `อ่านเสร็จแล้ว ${fmt(ready)} รูป`
          : `${fmt(out)} รูป · เสร็จแล้ว ${fmt(ready)}${oldest ? ` · ส่งไป ${ago(oldest)}` : ''}`}</dd>
        <dt className="text-muted">อัลบั้มใหม่วันนี้</dt><dd>{r.albums_today == null ? '–' : `${fmt(r.albums_today)} อัลบั้ม`}</dd>
      </dl>
      <p className="text-sm text-muted bg-ground rounded-lg px-3 py-2.5">
        รูปที่วางใน Drive ระบบอ่านเองทุก 2–3 ชั่วโมง และกลับมาเก็บผลภายในราว 1 ชั่วโมงหลังส่งให้ AI ไม่ต้องกดอะไร
      </p>
      {ready > 0 && !active && (
        <p role="status" className="text-sm text-ok-ink bg-ok-bg rounded-lg px-3 py-2.5">
          AI อ่านเสร็จแล้ว {fmt(ready)} รูป กดปุ่มด้านล่างเพื่อเก็บผลเข้าระบบเลย ไม่ต้องรอรอบถัดไป
        </p>
      )}
      {(active || starting) && (
        <p role="status" className="text-sm text-wait-ink bg-wait-bg rounded-lg px-3 py-2.5">
          {starting ? 'สั่งแล้ว กำลังรอ GitHub เริ่มรอบ' : queued ? 'สั่งรอบแล้ว รอเครื่อง GitHub เริ่มทำงาน'
            : 'ระบบกำลังอ่านรูปรอบนี้'} ระหว่างนี้กดสั่งซ้ำไม่ได้ จบรอบแล้วปุ่มจะกลับมาเอง
        </p>
      )}
      {note && <p className="text-sm text-ink-soft">{note}</p>}
      {/* the two exceptions that used to mean a trip to GitHub's Run workflow form */}
      <details className="text-sm">
        <summary className="cursor-pointer min-h-9 flex items-center text-ink-soft">ตัวเลือกเพิ่มเติม</summary>
        <label className="flex items-start gap-2 py-1.5">
          <input type="checkbox" checked={walk} onChange={(e) => setWalk(e.target.checked)} className="mt-1" />
          <span>เดินทุกโฟลเดอร์ <span className="text-muted">— ใช้เมื่อย้ายอัลบั้มที่มีอยู่แล้วเข้า Drive แล้วระบบไม่เห็น</span></span>
        </label>
        <label className="flex items-start gap-2 py-1.5">
          <input type="checkbox" checked={cancel} onChange={(e) => setCancel(e.target.checked)} className="mt-1" />
          <span>ยกเลิกผลอ่านที่ค้างแล้วอ่านสด <span className="text-muted">— ใช้เมื่อรอผลจาก Gemini เกิน 3 ชั่วโมง (จ่ายเต็มราคาเฉพาะรูปที่ค้าง)</span></span>
        </label>
      </details>
      <button onClick={press} disabled={busy || active || starting}
        className={`mt-auto min-h-10 rounded-lg text-sm flex items-center justify-center gap-2 disabled:cursor-not-allowed ${
          active || starting ? 'bg-line-soft text-ink-soft'
            : `disabled:opacity-50 ${ready > 0 ? 'bg-accent hover:bg-accent-hover text-white font-semibold' : 'border border-line hover:bg-ground'}`}`}>
        {(active || starting || busy) && <Icon name="refresh" size={16} className="motion-safe:animate-spin" />}
        {/* one round both collects what Gemini finished and files it into riders' folders;
            collecting inside the web app cannot reach Drive, so it is not offered here */}
        {starting || busy ? 'กำลังเริ่มรอบอ่าน…'
          : active ? (queued ? 'รอเริ่มรอบอ่าน' : 'กำลังอ่านรูปอยู่') + (since ? ` · ${queued ? 'สั่งไว้' : 'เริ่ม'} ${clock(since)}` : '')
            : ready > 0 ? `เก็บผลที่อ่านเสร็จเดี๋ยวนี้ (${fmt(ready)} รูป)` : 'อ่านรูปที่วางใหม่เดี๋ยวนี้'}
      </button>
    </Card>
  )
}

function Group({ g, target }) {
  const pct = (n) => `${Math.min(n, target) / target * 100}%`
  const full = g.short === 0
  return (
    <article className="bg-white border border-line rounded-xl p-4 sm:px-6 sm:py-5 flex flex-col gap-3.5">
      <div className="flex justify-between items-start gap-2">
        <div>
          <h3 className="font-semibold">{g.service}</h3>
          <p className="text-sm text-muted">{g.service.endsWith('Car') ? 'รถยนต์ · 4W' : 'มอเตอร์ไซค์ · 2W'}</p>
        </div>
        <span className={`text-sm font-medium rounded-full px-2.5 py-0.5 ${full ? TONE.ok : TONE.warn}`}>
          {g.over ? `เกินเป้า ${fmt(g.over)}` : full ? 'ครบเป้า' : `ยังขาด ${fmt(g.short)}`}
        </span>
      </div>
      <p className="text-[30px] leading-none font-semibold tracking-tight">{fmt(g.filed)}<span className="text-base font-normal text-muted"> / {fmt(target)}</span></p>
      <div aria-hidden="true" className="h-2.5 rounded-full bg-line-soft flex overflow-hidden">
        <span className="bg-ok" style={{ width: pct(g.filed) }} />
        <span className="bg-wait" style={{ width: pct(Math.max(0, Math.min(g.staged + g.reading, target - g.filed))) }} />
      </div>
      <dl className="grid grid-cols-2 gap-x-2 gap-y-3 text-sm">
        {[['ลงไฟล์แล้ว', g.filed, 'bg-ok'], ['รอตรวจ', g.review, 'bg-warn'], ['อ่านแล้ว รอลงไฟล์', g.staged, 'bg-wait'], ['รออ่าน', g.reading, 'bg-line']].map(([l, n, c]) => (
          <div key={l}>
            <dt className="text-muted flex items-center gap-1.5"><span className={`w-2 h-2 rounded-full ${c}`} />{l}</dt>
            <dd className="font-semibold text-[15px]">
              {fmt(n)}{l !== 'ลงไฟล์แล้ว' && n > 0 && <span className="text-xs font-normal text-muted"> ยังไม่นับ</span>}
            </dd>
          </div>
        ))}
      </dl>
      <p className={`pt-3 border-t border-line-soft text-sm ${full ? 'text-ink-soft' : 'text-warn-ink'}`}>
        {full
          ? (g.over ? `เกินเป้า ${fmt(g.over)} เที่ยว — รอบถัดไปยกไปสัปดาห์หน้าให้เอง` : 'ครบเป้าแล้ว')
          : g.ask ? `ต้องขอรูปเพิ่มอีก ${fmt(g.ask)} เที่ยว` : 'รูปพอแล้ว รอระบบลงไฟล์ให้ ไม่ต้องขอเพิ่ม'}
      </p>
    </article>
  )
}

export default function Overview({ onGo }) {
  const [week, setWeek] = useState('')
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [albums, setAlbums] = useState({})      // week -> albums of that week (loaded on its own)
  const ridersRef = useRef(null)
  const seen = useRef({})                          // week -> overview already fetched this visit

  // A week already seen shows at once and refreshes behind; the others are fetched ahead once
  // the first one is in, so switching weeks does not wait (Fiat 2026-10-02: "สลับวีคมันหน่วง").
  const load = useCallback((w) => {
    if (seen.current[w]) setData(seen.current[w])
    return api.overview(w).then((d) => {
      seen.current[d.week] = d
      if (!w) seen.current[''] = d
      setData((cur) => (!cur || cur.week === d.week || !w || w === d.week ? d : cur))
      setError('')
      return d
    }).catch((e) => setError(e.message))
  }, [])
  useEffect(() => {
    load(week).then((d) => {
      for (const x of d?.weeks || []) {
        if (!seen.current[x.date_from]) api.overview(x.date_from).then((o) => { seen.current[o.week] = o }).catch(() => {})
        fetchAlbums(x.date_from)
      }
    })
  }, [week, load])                                 // eslint-disable-line react-hooks/exhaustive-deps
  const choose = (w) => {
    if (seen.current[w]) setData(seen.current[w])    // same render as the click: nothing flashes
    setWeek(w)
  }
  // a dimmed page only after a real wait — a quick swap must not blink
  const [slow, setSlow] = useState(false)
  const waiting = !!data && !!week && week !== data.week
  useEffect(() => {
    if (!waiting) { setSlow(false); return undefined }
    const t = setTimeout(() => setSlow(true), 250)
    return () => clearTimeout(t)
  }, [waiting])
  // the albums card fills itself when its numbers come; the rest of the page does not wait.
  // Every listed week's albums are fetched ahead too, so the card is ready before it is shown.
  const asked = useRef({})
  const fetchAlbums = useCallback((w) => {
    if (!w || asked.current[w]) return
    asked.current[w] = true
    // a week from before the duplicate report existed answers with another week: count it as none
    api.duplicateAlbums(w).then((r) => setAlbums((a) => ({ ...a, [w]: r.week === w ? r.albums || [] : [] })))
      .catch(() => { asked.current[w] = false; setAlbums((a) => ({ ...a, [w]: null })) })
  }, [])
  const shownWeek = data?.week
  useEffect(() => { fetchAlbums(shownWeek) }, [shownWeek, fetchAlbums])

  if (error && !data) {
    return (
      <div className="max-w-xl mx-auto bg-white border border-line rounded-xl p-6 text-center space-y-3">
        <p className="font-medium">โหลดภาพรวมไม่ได้</p>
        <p className="text-sm text-muted">ลองใหม่อีกครั้ง ถ้ายังไม่ได้ให้แจ้งผู้ดูแลระบบ (รายละเอียด: {error})</p>
        <button onClick={() => load(week)} className="min-h-10 px-4 rounded-lg border border-line text-sm">ลองใหม่</button>
      </div>
    )
  }
  if (!data) return <p className="text-sm text-muted">กำลังโหลด…</p>
  if (!data.week) return <p className="text-sm text-muted">ยังไม่มีงานเข้าระบบ — วางอัลบั้มรูปใน Google Drive แล้วรอรอบอ่านรูปรอบถัดไป</p>

  const act = (go) => {
    if (go === 'riders') ridersRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    else if (go) onGo(go)
  }
  const readNow = (opts) => {
    setBusy(true); setNote('')
    return api.triggerIngest(opts).then(() => true)
      .catch((e) => { setNote(`สั่งไม่สำเร็จ: ${e.message}`); return false }).finally(() => setBusy(false))
  }
  const current = data.weeks.find((w) => w.date_from === data.week)
  const pending = slow                                     // asked for a week that is taking a while
  const all = albums[data.week]
  const todayIso = new Date().toISOString().slice(0, 10)
  const latest = all ? [...all].reverse().slice(0, 5) : []
  const nDup = all ? all.filter((a) => a.status === 'ซ้ำ').length : 0
  const reading = { ...data.reading, albums_today: all ? all.filter((a) => (a.first || '').startsWith(todayIso)).length : null }
  const daysLeft = (from) => Math.max(0, Math.round((new Date(`${from}T00:00:00`).getTime() + 6 * 86400000 - new Date(`${todayIso}T00:00:00`).getTime()) / 86400000))

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-muted">
            {data.closed ? 'สัปดาห์ที่ปิดแล้ว' : current?.current ? 'สัปดาห์ที่กำลังเก็บงาน' : 'สัปดาห์ที่ยังไม่ปิด'}
          </p>
          <h1 className="text-2xl sm:text-[28px] font-semibold tracking-tight">
            {wk(data.label)} <span className="font-normal text-ink-soft text-base sm:text-xl">· {range(data.week, data.week_to)}</span>
          </h1>
        </div>
        <div role="group" aria-label="เลือกสัปดาห์" className="flex gap-2 overflow-x-auto">
          {[...data.weeks].reverse().map((w) => {
            const on = w.date_from === (week || data.week)
            const left = daysLeft(w.date_from)
            const tag = w.closed ? 'ปิดแล้ว' : w.current ? (left ? `เหลือ ${left} วัน` : 'วันสุดท้าย') : 'ยังไม่ปิด'
            return (
              <button key={w.date_from} onClick={() => choose(w.date_from)} aria-pressed={on}
                className={`shrink-0 min-h-10 px-4 rounded-full text-sm border ${on ? 'bg-ink text-white border-ink' : 'bg-white text-ink-soft border-line'}`}>
                {wk(w.label)} · {tag}
              </button>
            )
          })}
        </div>
      </div>

      <p role="status" aria-live="polite" className="sr-only">{pending ? `กำลังโหลด ${wk(data.weeks.find((w) => w.date_from === week)?.label)}` : ''}</p>
      <div className={`flex flex-col gap-5 transition-opacity duration-200 ${pending ? 'opacity-50 pointer-events-none' : ''}`}>
      <div className="grid gap-5 lg:grid-cols-[2fr_1fr]">
        <Todos todos={data.todos} onAct={act} />
        <Reading r={reading} onRead={readNow} onRoundEnd={() => load(week)} busy={busy} note={note} />
      </div>

      <section aria-labelledby="grp-h">
        <div className="flex flex-wrap items-baseline justify-between gap-2 mb-3">
          <h2 id="grp-h" className="text-[17px] font-semibold">ความคืบหน้าตาม Service Type</h2>
          <p className="text-sm text-muted">เป้า {fmt(data.target)} เที่ยวต่อ Service Type</p>
        </div>
        <div className="grid gap-5 md:grid-cols-3">
          {data.groups.map((g) => <Group key={g.service} g={g} target={data.target} />)}
        </div>
      </section>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card aria-labelledby="riders-h" className="p-4 sm:px-6 sm:py-5">
          <div ref={ridersRef} className="scroll-mt-4" />
          <h2 id="riders-h" className="text-[17px] font-semibold">ไรเดอร์ที่ยังรับงานได้</h2>
          <p className="text-sm text-muted mb-2">ใช้ขอรูปเพิ่มจากกลุ่มที่ยังขาด · คนละไม่เกินโควตาของกลุ่ม</p>
          {data.riders.length === 0 ? (
            <p className="text-sm text-muted py-3">{data.groups.every((g) => !g.ask) ? 'ทุกกลุ่มครบเป้าแล้ว' : 'ไรเดอร์ที่มีอยู่รับครบโควตาแล้ว'}</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-muted">
                    <th scope="col" className="font-normal py-2 border-b border-line-soft">ไรเดอร์</th>
                    <th scope="col" className="font-normal py-2 border-b border-line-soft">Service Type</th>
                    <th scope="col" className="font-normal py-2 border-b border-line-soft text-right">มีแล้ว</th>
                    <th scope="col" className="font-normal py-2 border-b border-line-soft text-right">รับได้อีก</th>
                  </tr>
                </thead>
                <tbody>
                  {data.riders.map((r) => (
                    <tr key={`${r.name}-${r.service}`}>
                      <td className="py-2.5 border-b border-line-soft">{r.name}</td>
                      <td className="py-2.5 border-b border-line-soft text-ink-soft">{r.service}</td>
                      <td className="py-2.5 border-b border-line-soft text-right">{r.have}/{r.cap}</td>
                      <td className="py-2.5 border-b border-line-soft text-right font-semibold">{r.room}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {data.riders_total > data.riders.length && (
                <p className="text-sm text-muted pt-2">และอีก {fmt(data.riders_total - data.riders.length)} คน</p>
              )}
            </div>
          )}
        </Card>

        <Card aria-labelledby="alb-h" className="p-4 sm:px-6 sm:py-5">
          <div className="flex items-baseline justify-between gap-2">
            <h2 id="alb-h" className="text-[17px] font-semibold">งานซ้ำ · อัลบั้มที่วางล่าสุด</h2>
            <button onClick={() => onGo('dups')} className="text-sm text-accent hover:underline">ดูงานซ้ำทั้งสัปดาห์</button>
          </div>
          <p className="text-sm text-muted mb-1">
            {all === undefined ? 'กำลังโหลดอัลบั้ม…' : all === null ? 'โหลดรายการอัลบั้มไม่ได้'
              : all.length ? `${fmt(all.length)} อัลบั้มในสัปดาห์นี้ · ซ้ำ ${fmt(nDup)}` : 'ยังไม่มีอัลบั้มในสัปดาห์นี้'}
          </p>
          <ul className="min-h-[19rem]">
            {latest.map((a) => {
              const dup = a.status === 'ซ้ำ'
              return (
                <li key={a.album} className="flex items-center gap-3 py-2.5 border-b border-line-soft last:border-b-0">
                  <div className="flex-1 min-w-0">
                    <p className="text-sm font-medium break-words">{a.album}</p>
                    <p className="text-sm text-muted">
                      {when(a.first)} · อ่านแล้ว {fmt(a.read)}{a.waiting ? ` · รออ่าน ${fmt(a.waiting)}` : ''}
                    </p>
                  </div>
                  <span className={`shrink-0 text-sm font-medium rounded-full px-2.5 py-0.5 ${dup ? TONE.danger : TONE.ok}`}>
                    {dup ? `ซ้ำ ${fmt(a.dup)}` : 'ไม่ซ้ำ'}
                  </span>
                </li>
              )
            })}
          </ul>
        </Card>
      </div>
      </div>
    </div>
  )
}
