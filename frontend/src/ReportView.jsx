import { Fragment, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import { embeddedFonts, savePicture } from './capture.js'
import Icon from './Icon.jsx'

// สรุปงาน — each Admin's work of one week and the week's file by Service Type (Fiat 2026-12-16,
// layout C: the three Service Types first, then one line per Admin; replaces the ข้อมูล tab).

const SERVICES = ['Saver Bike', 'Standard Bike', 'Standard Car']
const SHORT = { 'Saver Bike': 'Saver Bike', 'Standard Bike': 'Std Bike', 'Standard Car': 'Std Car' }
const WHEEL = { '2W': 'มอเตอร์ไซค์ (2W)', '4W': 'รถยนต์ (4W)' }
const TH_MONTHS = ['ม.ค.', 'ก.พ.', 'มี.ค.', 'เม.ย.', 'พ.ค.', 'มิ.ย.', 'ก.ค.', 'ส.ค.', 'ก.ย.', 'ต.ค.', 'พ.ย.', 'ธ.ค.']
const day = (iso) => { const d = new Date(`${iso}T00:00:00`); return `${d.getDate()} ${TH_MONTHS[d.getMonth()]}` }
const wk = (label) => (label || '').replace(/^\d{4}-W/, 'WK')
const fmt = (v) => (v ?? 0).toLocaleString('th-TH')
const dash = (v) => (v ? fmt(v) : '–')
// the Admins who filled a Service Type, biggest first; the track is drawn against the week's target
const SHARES = ['bg-accent', 'bg-ok', 'bg-warn', 'bg-[#6B4FA0]', 'bg-wait-ink']

function ServiceCard({ service, rows, target }) {
  const by = rows.filter((r) => r.file[service]).sort((a, b) => b.file[service] - a.file[service])
  const total = by.reduce((t, r) => t + r.file[service], 0)
  const top = by.slice(0, 5)
  const rest = by.slice(5).reduce((t, r) => t + r.file[service], 0)
  const short = target - total
  return (
    <section className="bg-white border border-line rounded-xl p-4">
      <div className="flex items-center gap-2 text-sm text-muted">
        {service}
        <span className={`text-xs font-semibold rounded-full px-2 py-px ${short <= 0 ? 'bg-ok-bg text-ok-ink' : 'bg-warn-bg text-warn-ink'}`}>
          {short <= 0 ? 'ครบ' : `ขาด ${fmt(short)}`}
        </span>
      </div>
      <p className="text-3xl font-semibold mt-1">{fmt(total)} <span className="text-base text-muted font-normal">/ {fmt(target)}</span></p>
      <div className="flex h-2.5 rounded-full overflow-hidden bg-line-soft mt-2" aria-hidden="true">
        {top.map((r, i) => <i key={r.wheel + r.admin} className={SHARES[i]} style={{ width: `${Math.min(100, r.file[service] / target * 100)}%` }} />)}
        {rest > 0 && <i className="bg-wait" style={{ width: `${Math.min(100, rest / target * 100)}%` }} />}
      </div>
      <p className="text-xs text-muted mt-1.5 leading-relaxed">
        {top.map((r) => `${r.admin} ${fmt(r.file[service])}`).join(' · ')}{rest ? ` · อื่น ๆ ${fmt(rest)}` : ''}
        {!total && 'ยังไม่มีงานลงไฟล์'}
      </p>
    </section>
  )
}

const lone = (r) => (r.lone ? <>{fmt(r.lone)} <span className="text-xs text-muted">({fmt(r.lone_pictures)} รูป)</span></> : '–')

function Cells({ r }) {
  return (
    <>
      <td className="px-3 py-2.5 text-right">{dash(r.sent)}</td>
      <td className="px-3 py-2.5 text-right text-ok-ink">{dash(r.usable)}</td>
      <td className="px-3 py-2.5 text-right text-danger-ink">{dash(r.dup)}</td>
      <td className="px-3 py-2.5 text-right text-warn-ink">{dash(r.unusable)}</td>
      <td className="px-3 py-2.5 text-right">{dash(r.waiting)}</td>
      <td className="px-3 py-2.5 text-right text-[#6B4FA0]">{lone(r)}</td>
      <td className="px-3 py-2.5 text-right font-semibold">{dash(r.total)}</td>
    </>
  )
}

function AdminRow({ r, week, open, onToggle }) {
  const next = `WK${Number(week.replace(/^\d{4}-W/, '')) + 1}`
  return (
    <>
      <tr className="border-t border-line-soft hover:bg-ground cursor-pointer" onClick={onToggle}>
        <td className="px-3 py-2.5">
          <button className="flex items-center gap-1.5 text-left" aria-expanded={open}>
            <Icon name="chevron" size={14} className={`text-muted transition-transform ${open ? 'rotate-90' : ''}`} />
            {r.admin}
          </button>
        </td>
        <Cells r={r} />
      </tr>
      {open && (
        <tr className="bg-ground/60">
          <td colSpan={8} className="px-4 pt-2 pb-3 text-[13px] text-ink-soft">
            <div className="flex flex-wrap gap-1.5 mb-2">
              {SERVICES.filter((s) => r.file[s]).map((s) => (
                <span key={s} className="rounded-full bg-wait-bg text-wait-ink px-2.5 py-0.5 text-xs">ลงไฟล์ {SHORT[s]} {fmt(r.file[s])}</span>
              ))}
              {r.later > 0 && <span className="rounded-full bg-accent-bg text-accent px-2.5 py-0.5 text-xs">ยกไป {next} {fmt(r.later)}</span>}
              {r.earlier > 0 && <span className="rounded-full bg-line-soft px-2.5 py-0.5 text-xs">มาจากอัลบั้มสัปดาห์ก่อน {fmt(r.earlier)}</span>}
            </div>
            {r.albums.length > 0 ? (
              <ul className="flex flex-col gap-1">
                {r.albums.map((a) => (
                  <li key={a.album}>
                    <span className="text-ink">{a.album}</span> — ส่งมา {fmt(a.sent)} · ลงสัปดาห์นี้ {fmt(a.here)}
                    {a.later ? ` · ยกไป ${next} ${fmt(a.later)}` : ''}{a.dup ? ` · ซ้ำ ${fmt(a.dup)}` : ''}
                    {a.unusable ? ` · ใช้ไม่ได้ ${fmt(a.unusable)}` : ''}{a.waiting ? ` · รอดำเนินการ ${fmt(a.waiting)}` : ''}
                    {a.lone ? ` · จับคู่/อ่านไม่ได้ ${fmt(a.lone)} (${fmt(a.lone_pictures)} รูป)` : ''}
                  </li>
                ))}
              </ul>
            ) : <p>ไม่มีอัลบั้มที่ส่งมาในสัปดาห์นี้ งานในไฟล์มาจากอัลบั้มของสัปดาห์ก่อน</p>}
          </td>
        </tr>
      )}
    </>
  )
}

export default function ReportView() {
  const [week, setWeek] = useState('')
  const [r, setR] = useState(null)
  const [error, setError] = useState('')
  const [open, setOpen] = useState({})
  const page = useRef(null)
  useEffect(() => { embeddedFonts() }, [])
  const [saving, setSaving] = useState('')

  useEffect(() => {
    let live = true
    setError('')
    api.weeklyReport(week).then((x) => { if (live) { setR(x); setOpen({}) } }).catch((e) => { if (live) setError(e.message) })
    return () => { live = false }
  }, [week])

  if (error) return <p className="text-danger-ink">โหลดสรุปงานไม่ได้: {error}</p>
  if (!r) return <p className="text-muted">กำลังโหลดสรุปงาน…</p>
  if (!r.week) return <p className="text-muted">ยังไม่มีงานให้สรุป</p>

  const stuck = r.whole_left || []
  const everyone = r.groups.flatMap((g) => g.rows)
  const toggle = (k) => setOpen((o) => ({ ...o, [k]: !o[k] }))
  const W = wk(r.label)
  const save = async () => {
    setSaving('กำลังทำรูป…')
    try {
      const how = await savePicture(page.current, `สรุปงาน-${W}.png`)
      setSaving(how === 'downloaded' ? 'บันทึกรูปแล้ว' : '')
    } catch (e) {
      setSaving(`ทำรูปไม่สำเร็จ: ${e.message}`)
    }
  }

  return (
    <div ref={page} className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-muted">
            {day(r.d_from)} – {day(r.d_to)} · {r.closed ? 'ปิดสัปดาห์แล้ว' : 'สัปดาห์ยังเปิด ตัวเลขยังเปลี่ยนได้'} · ข้อมูล ณ {r.made_at.slice(11, 16)} น.
          </p>
          <h1 className="text-2xl sm:text-[28px] font-semibold tracking-tight">สรุปงาน {W} ทุกชนิดรถ ราย Admin</h1>
        </div>
        <div data-capture-skip className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="เลือกสัปดาห์" className="flex gap-2 overflow-x-auto">
          {r.weeks.slice(0, 4).reverse().map((w) => {
            const on = w.date_from === r.week
            return (
              <button key={w.date_from} onClick={() => setWeek(w.date_from)} aria-pressed={on}
                className={`shrink-0 min-h-10 px-4 rounded-full text-sm border ${on ? 'bg-ink text-white border-ink' : 'bg-white text-ink-soft border-line'}`}>
                {wk(w.label)}{w.closed ? ' · ปิดแล้ว' : ''}
              </button>
            )
          })}
        </div>
        <button onClick={save} disabled={saving === 'กำลังทำรูป…'}
          className="min-h-10 px-4 rounded-lg border border-line bg-white hover:bg-ground text-sm flex items-center gap-2 disabled:opacity-60">
          <Icon name="download" size={18} />บันทึกเป็นรูป
        </button>
        {saving && <span role="status" className="text-sm text-muted">{saving}</span>}
        </div>
      </div>

      {stuck.length > 0 && (
        <section role="alert" data-capture-skip className="rounded-xl border border-warn bg-warn-bg text-warn-ink px-4 py-3 text-sm leading-relaxed">
          <p className="font-semibold">
            มีรูปค้าง {fmt(stuck.reduce((n, a) => n + a.pictures, 0))} รูปที่เห็นข้อมูลครบทั้งเที่ยวแล้ว แต่ระบบยังรออีกครึ่ง
          </p>
          <ul className="mt-1">
            {stuck.map((a) => <li key={a.album}>{a.album}: {fmt(a.pictures)} รูป</li>)}
          </ul>
          <p className="mt-1">เปิดรูปในอัลบั้มนี้ดู ถ้าเป็นสลิปเต็มไม่ต้องขอรูปเพิ่มจาก Admin ให้แจ้งคนดูแลระบบ</p>
        </section>
      )}

      <div className="grid gap-3 md:grid-cols-3">
        {SERVICES.map((s) => <ServiceCard key={s} service={s} rows={everyone} target={r.target} />)}
      </div>

      <section className="bg-white border border-line rounded-xl overflow-x-auto">
        <table className="w-full text-sm whitespace-nowrap">
          <thead>
            <tr className="bg-ink text-white text-[13px]">
              <th className="px-3 py-2.5 text-left font-medium">Admin</th>
              {['ส่งมา', 'ใช้ได้', 'ซ้ำ', 'ใช้ไม่ได้', 'รอดำเนินการ', 'จับคู่/อ่านไม่ได้', `ลงไฟล์ ${W}`].map((h) => (
                <th key={h} className="px-3 py-2.5 text-right font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {r.groups.map((g) => (
              <Fragment key={g.wheel}>
                <tr className="bg-wait-bg text-wait-ink"><td colSpan={8} className="px-3 py-2 font-semibold">{WHEEL[g.wheel] || g.wheel}</td></tr>
                {g.rows.map((row) => {
                  const k = `${g.wheel}|${row.admin}`
                  return <AdminRow key={k} r={row} week={r.label} open={!!open[k]} onToggle={() => toggle(k)} />
                })}
                <tr className="border-t-2 border-line font-semibold"><td className="px-3 py-2.5">{g.total.admin}</td><Cells r={g.total} /></tr>
              </Fragment>
            ))}
            <tr className="border-t-2 border-ink font-bold"><td className="px-3 py-3">รวมทั้งหมด</td><Cells r={r.total} /></tr>
          </tbody>
        </table>
      </section>

      <p className="text-[13px] text-muted leading-relaxed">
        ส่งมา = งานจากอัลบั้มที่วางครั้งแรกในสัปดาห์ {W} (รูปครึ่ง 2 รูป = 1 งาน) · ใช้ได้ = อนุมัติแล้ว ทั้งที่ลงสัปดาห์นี้และที่ยกไปสัปดาห์หน้า
        · จับคู่/อ่านไม่ได้ = รูปครึ่งที่หาอีกครึ่งไม่เจอ ให้ Admin ส่งรูปที่ขาดมา (อัลบั้มที่ส่งซ้ำนับเป็นซ้ำ)
        · ลงไฟล์ = แถวในไฟล์ {W} ที่ส่งลูกค้า นับใต้ Admin ของอัลบั้มที่งานมา รวมอัลบั้มสัปดาห์ก่อน · กดชื่อ Admin เพื่อดูรายอัลบั้ม
      </p>
    </div>
  )
}
