import { useCallback, useEffect, useRef, useState } from 'react'
import { api, PICTURE_NOT_RETURNED } from './api.js'
import { useConfirm } from './Confirm.jsx'
import { fmt, summarize, TH_MONTHS, weekLabel, when } from './dupSources.js'
import DupSources from './DupSources.jsx'
import Icon from './Icon.jsx'

// งานซ้ำ — one week answered top to bottom (Fiat 2026-11-11: "ดูง่ายๆ และตรวจสอบง่าย"):
//   1. the verdict: is any trip counted twice in the customer's file? (checked, not assumed)
//   2. what a person still has to decide
//   3. what the system already took out, by reason
//   4. albums, to know which admin to tell
// Above them, each Admin's report and what its repeats repeat (DupSources). One pick, an Admin or an
// album, holds for the whole tab.
// A trip that any week already counts is a repeat (Fiat 2026-12-14). Two requests per week from the
// server's cache, no polling, and pictures load from Drive in the viewer's browser first, so opening
// this tab adds next to nothing to the database.

const wk = (label) => (label || '').replace(/^\d{4}-W/, 'WK')
const day = (iso) => { if (!iso) return ''; const d = new Date(`${iso}T00:00:00`); return `${d.getDate()} ${TH_MONTHS[d.getMonth()]}` }
const baht = (n) => (n == null ? '' : `฿${fmt(n)}`)

// every reason a repeat is taken out, said the way Ops says it, and whether anyone has to act
const REASONS = {
  'ไฟล์เดิมส่งซ้ำ': { title: 'รูปเดียวกันทุกจุด อ่านแล้ว', why: 'ไฟล์เหมือนใบที่นับไปแล้วทุกไบต์' },
  'รหัสการจองซ้ำในสัปดาห์เดียวกัน': { title: 'เลขจองซ้ำในสัปดาห์นี้', why: 'สลิปคนละรูป แต่เป็นเที่ยวเดียวกัน (เลขจองตรงกัน)' },
  'รหัสการจองซ้ำข้ามสัปดาห์': { title: 'เลขจองซ้ำกับสัปดาห์อื่น', why: 'สลิปคนละรูป แต่เป็นเที่ยวเดียวกับที่สัปดาห์อื่นนับไปแล้ว (เลขจองตรงกัน)' },
  'ครึ่งล่างของงานที่นับไปแล้ว': { title: 'ครึ่งล่างของเที่ยวที่นับแล้ว', why: 'ส่วนล่างของสลิปที่จับคู่ไปแล้ว' },
  'ข้อมูลตรงกัน แต่เลขจองไม่ตรงทุกตัว': { title: 'ข้อมูลตรงกัน เลขจองต่างเล็กน้อย', why: 'AI อ่านเลขจองเพี้ยนตรงที่ขึ้นบรรทัดใหม่ หรือเส้นทาง ระยะ ยอดตรงกันทุกอย่าง' },
}
const reason = (k) => REASONS[k] || { title: k, why: '' }

const driveId = (url) => (url || '').match(/\/d\/([\w-]+)|[?&]id=([\w-]+)/)?.slice(1).find(Boolean)

/** Drive first (the viewer's own Google session, no load on our server or database), then the
 *  copy our server keeps, then a link. */
function Thumb({ tripId, drive, label }) {
  const id = driveId(drive)
  const steps = [id && `https://drive.google.com/thumbnail?id=${id}&sz=w600`, tripId && `/api/trips/${tripId}/image`].filter(Boolean)
  const [i, setI] = useState(0)
  const open = id ? `https://drive.google.com/file/d/${id}/view` : steps[steps.length - 1]
  return (
    <figure className="m-0 flex flex-col gap-1 min-w-0">
      {i < steps.length ? (
        <a href={open} target="_blank" rel="noreferrer">
          <img src={steps[i]} alt={label} loading="lazy" referrerPolicy="no-referrer" onError={() => setI((x) => x + 1)}
            className="w-full h-40 object-cover object-top rounded-lg border border-line bg-ground" />
        </a>
      ) : (
        <span className="w-full h-40 rounded-lg border border-line bg-ground flex flex-col items-center justify-center gap-1 text-xs text-muted text-center px-2">
          แสดงรูปไม่ได้
          {id && <a href={open} target="_blank" rel="noreferrer" className="text-accent hover:underline">เปิดใน Drive</a>}
        </span>
      )}
      <figcaption className="text-xs text-muted text-center">{label}</figcaption>
    </figure>
  )
}

function PairCard({ p, children }) {
  const same = p.net != null && p.net === p.twin_net
  return (
    <li className="border border-line rounded-xl p-3 flex flex-col gap-2.5">
      <div className="grid grid-cols-2 gap-2">
        <Thumb label="ใบนี้" tripId={p.trip_id} drive={p.url} />
        <Thumb label="ใบที่นับไปแล้ว" tripId={p.twin_id} drive={p.twin_url} />
      </div>
      <dl className="text-sm grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5">
        <dt className="text-muted">เหตุผล</dt><dd>{reason(p.kind).title}</dd>
        <dt className="text-muted">เลขจอง</dt><dd className="font-mono break-all">{p.code || '—'}</dd>
        <dt className="text-muted">ยอด</dt>
        <dd>{baht(p.net)} · ใบที่นับแล้ว {baht(p.twin_net)} {same && <span className="text-ok-ink">· ตรงกัน</span>}</dd>
        <dt className="text-muted">ไรเดอร์</dt><dd>{[p.rider, day(p.date)].filter(Boolean).join(' · ')}</dd>
        <dt className="text-muted">อัลบั้ม</dt><dd className="break-words">{p.album}</dd>
        <dt className="text-muted">ซ้ำกับ</dt>
        <dd className="break-words">
          {p.twin_week ? `${p.twin_album === p.album ? 'อัลบั้มเดียวกัน' : p.twin_album} · ${weekLabel(p.twin_week)}` : 'ระบบหาใบเดิมไม่เจอ'}
        </dd>
      </dl>
      {children}
    </li>
  )
}

/** Approved trips with the same route and fare: a regular commute, or one trip counted twice under
 *  two codes. Only a person looking at the slips can tell. */
function SameRoute({ group, busy, onChecked }) {
  const first = group[0] || {}
  return (
    <li className="border border-line rounded-xl p-3 flex flex-col gap-2.5">
      <div className={`grid gap-2 ${group.length > 2 ? 'grid-cols-3' : 'grid-cols-2'}`}>
        {group.map((r) => <Thumb key={r.trip_id} tripId={r.trip_id} drive={r.url} label={`#${r.trip_id}`} />)}
      </div>
      <p className="text-sm text-ink-soft break-words">
        {first.pickup} → {first.dropoff} · {first.km} km · {baht(first.net)}
      </p>
      <ul className="text-sm flex flex-col gap-1">
        {group.map((r) => (
          <li key={r.trip_id} className="flex flex-wrap gap-x-2">
            <span className="text-muted">#{r.trip_id}</span>
            <span>{[r.rider, day(r.date)].filter(Boolean).join(' · ')}</span>
            <span className="font-mono break-all">{r.code || 'ไม่มีเลขจอง'}</span>
          </li>
        ))}
      </ul>
      <button onClick={() => onChecked(group)} disabled={busy}
        className="self-start min-h-10 px-3 rounded-lg border border-line hover:bg-ground text-sm disabled:opacity-50">
        ดูแล้ว ไม่ซ้ำ
      </button>
    </li>
  )
}

function Verdict({ d, onQueue }) {
  const twice = d.twice.length, decide = d.decide.length, suspect = (d.suspect || []).length
  const waiting = d.albums.reduce((s, a) => s + (a.waiting || 0), 0)
  const [tone, head, body] = twice
    ? ['danger', `ไฟล์ลูกค้ามีเที่ยวที่นับสองครั้ง ${fmt(twice)} เที่ยว`, 'แจ้งผู้ดูแลระบบ ห้ามส่งไฟล์สัปดาห์นี้จนกว่าจะแก้']
    : decide
      ? ['warn', `รอคนตัดสิน ${fmt(decide)} เที่ยว`, 'เที่ยวเหล่านี้ยังไม่อยู่ในไฟล์ลูกค้า ดูรูปคู่กันแล้วตัดสินในคิวตรวจ']
      : suspect
        ? ['warn', `อาจมีเที่ยวที่นับสองครั้ง ${fmt(suspect)} ชุด`, 'เปิดรูปดูด้านล่าง ถ้าเลขจองในรูปตรงกันคือเที่ยวเดียวกัน']
        : ['ok', 'เรียบร้อย ไม่มีเที่ยวไหนนับซ้ำ', 'ไม่มีอะไรต้องทำในหน้านี้']
  const box = { ok: 'bg-ok-bg text-ok-ink', warn: 'bg-warn-bg text-warn-ink', danger: 'bg-danger-bg text-danger-ink' }[tone]
  return (
    <section aria-label="ผลตรวจ" className={`rounded-xl px-4 py-4 sm:px-5 flex flex-wrap items-center gap-x-6 gap-y-3 ${box}`}>
      <div className="flex-1 min-w-[16rem]">
        <p className="text-xl font-semibold">{head}</p>
        <p className="text-sm">{body}</p>
        <p className="text-sm mt-1.5 opacity-90">
          ตรวจแล้ว: เที่ยวที่อนุมัติ {fmt(d.approved)} เที่ยว {twice ? `นับซ้ำ ${fmt(twice)} ชุด` : suspect ? '' : 'ไม่มีเที่ยวไหนนับสองครั้ง'}
          {suspect ? ` · เส้นทางและยอดตรงกัน ${fmt(suspect)} ชุด ควรเปิดรูปดู` : ''}
          {waiting ? ` · ยังรออ่านอีก ${fmt(waiting)} รูป ตัวเลขอาจเปลี่ยน` : ''}
        </p>
      </div>
      {decide > 0 && (
        <button onClick={onQueue} className="min-h-11 px-4 rounded-lg bg-ink text-white text-sm font-semibold">
          ไปตัดสินในคิวตรวจ ({fmt(decide)})
        </button>
      )}
    </section>
  )
}

function Section({ title, sub, children }) {
  return (
    <section className="bg-white border border-line rounded-xl p-4 sm:p-5 flex flex-col gap-3">
      <div>
        <h2 className="text-[17px] font-semibold">{title}</h2>
        {sub && <p className="text-sm text-muted">{sub}</p>}
      </div>
      {children}
    </section>
  )
}

const pct = (part, whole) => (whole ? `${(part / whole * 100).toFixed(1)}%` : '0.0%')
const dash = (n) => (n ? fmt(n) : '–')
const pictureKinds = (x) => [x.full && `เต็ม ${fmt(x.full)}`, x.half && `ครึ่ง ${fmt(x.half)}`,
  x.unknown && `ไม่ทราบชนิด ${fmt(x.unknown)}`].filter(Boolean).join(' · ')

/** What each album sent and what came of it, to tell each Admin's group. */
function AlbumReport({ r, pick, onAdmin, onAlbum }) {
  const { admin } = pick
  const shown = r.admins.filter((a) => !admin || a.admin === admin)
  const albums = shown.flatMap((a) => a.albums)
  const sum = (k) => albums.reduce((s, a) => s + a[k], 0)
  const sent = sum('sent'), dup = sum('dup'), other = sum('other')
  const chip = (on) => `shrink-0 min-h-11 px-4 rounded-full text-sm border ${on ? 'bg-ink text-white border-ink' : 'bg-white text-ink-soft border-line'}`
  const allPictures = { full: sum('full'), half: sum('half'), unknown: sum('unknown') }
  const tiles = [[`รูปในอัลบั้ม · ${pictureKinds(allPictures) || 'ไม่มีรูป'}`, fmt(sum('pictures')), 'text-ink'],
    ['ส่งมา (งาน)', fmt(sent), 'text-ink'], ['ได้งาน', fmt(sum('final')), 'text-ok-ink'],
    [`ซ้ำ · ${pct(dup, sent)}`, fmt(dup), 'text-warn-ink'], ['รอดำเนินการ', fmt(sum('in_progress')), 'text-ink'],
    ['ติดปัญหารูป', fmt(sum('problem')), sum('problem') ? 'text-danger-ink' : 'text-ink']]
  const halves = r.closed ? 'รูปครึ่งหาคู่ไม่ได้' : 'รูปครึ่งยังไม่เจอคู่'
  const problemWhy = (x) => [x.unpaired && `${halves} ${fmt(x.unpaired)} รูป`, x.unreadable && `อ่านไม่ได้ ${fmt(x.unreadable)} งาน`]
    .filter(Boolean).join(' · ')

  return (
    <section aria-label="รายงานรายอัลบั้ม" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h2 className="text-[17px] font-semibold">รายงานรายอัลบั้ม</h2>
        <span className={`text-xs font-medium rounded-full px-2.5 py-0.5 whitespace-nowrap ${r.closed ? 'bg-ok-bg text-ok-ink' : 'bg-warn-bg text-warn-ink'}`}>
          {r.closed ? 'ปิดสัปดาห์แล้ว' : 'ยอดชั่วคราว ตัวเลขยังเปลี่ยนได้'}
        </span>
        <span className="text-sm text-muted">ข้อมูล ณ {when(r.made_at)} น.</span>
      </div>
      <div role="group" aria-label="เลือก Admin" className="flex gap-2 overflow-x-auto">
        <button onClick={() => onAdmin('')} aria-pressed={!admin} className={chip(!admin)}>ทุก Admin</button>
        {r.admins.map((a) => (
          <button key={a.admin} onClick={() => onAdmin(a.admin)} aria-pressed={admin === a.admin} className={chip(admin === a.admin)}>{a.admin}</button>
        ))}
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-px bg-line-soft border border-line rounded-xl overflow-hidden">
        {tiles.map(([label, v, tone]) => (
          <div key={label} className="bg-white px-4 py-3">
            <p className={`text-[22px] sm:text-[26px] leading-tight font-semibold tabular-nums ${tone}`}>{v}</p>
            <p className="text-sm text-muted">{label}</p>
          </div>
        ))}
      </div>
      <p className="text-sm text-ink-soft">
        รอดำเนินการ คืองานที่ยังอยู่ในขั้นตอน (รออ่าน · รอคนตรวจ · อ่านแล้วรอลงไฟล์) ไม่ต้องทำอะไรเพิ่ม ·
        ติดปัญหารูป คือรูปที่เป็นงานไม่ได้เพราะตัวรูป ({halves} · อ่านไม่ได้) แจ้ง Admin ส่งเฉพาะรูปที่ขาด ไม่ต้องส่งทั้งอัลบั้ม
      </p>
      <p className="text-sm text-ink-soft">กดชื่ออัลบั้มเพื่อดูว่างานซ้ำของอัลบั้มนั้นซ้ำกับงานไหน วีคไหน</p>
      {other > 0 && <p className="text-sm text-ink-soft">มีงานที่คนกดไม่ใช้หรือพักไว้ {fmt(other)} งาน จึงไม่อยู่ในช่องด้านบน</p>}
      <div className="bg-white border border-line rounded-xl overflow-x-auto">
        <table className="w-full text-sm tabular-nums">
          <thead>
            <tr className="text-muted border-b border-line">
              <th className="font-normal text-left py-2 px-4">อัลบั้ม</th>
              <th className="hidden sm:table-cell font-normal text-right py-2 px-4">รูปในอัลบั้ม</th>
              <th className="font-normal text-right py-2 px-2 sm:px-4">ส่งมา</th>
              <th className="font-normal text-right py-2 px-2 sm:px-4">ได้งาน</th>
              <th className="font-normal text-right py-2 px-2 sm:px-4">ซ้ำ</th>
              <th className="hidden sm:table-cell font-normal text-right py-2 px-4">% ซ้ำ</th>
              <th className="hidden sm:table-cell font-normal text-right py-2 px-4">รอดำเนินการ</th>
              <th className="hidden sm:table-cell font-normal text-right py-2 px-4">ติดปัญหารูป</th>
            </tr>
          </thead>
          {shown.map((g) => (
            <tbody key={g.admin}>
              {!admin && <tr className="border-b border-line-soft"><th colSpan={8} className="text-left font-semibold pt-3 pb-1.5 px-4">{g.admin}</th></tr>}
              {g.albums.map((a) => {
                const high = a.sent > 0 && a.dup / a.sent >= 0.1
                return (
                  <tr key={a.album} className={`border-b border-line-soft ${a.album === pick.album ? 'bg-accent-bg' : ''}`}>
                    <td className="py-2.5 px-4 break-words">
                      <AlbumButton album={a.album} pick={pick} onAlbum={onAlbum} />
                      <span className="sm:hidden block text-xs text-muted">{fmt(a.pictures)} รูป · {pictureKinds(a)}</span>
                      {a.ops != null && a.ops !== a.sent &&<span className="block text-xs text-warn-ink">ชื่ออัลบั้มระบุ {fmt(a.ops)} งาน นับจากรูปได้ {fmt(a.sent)}</span>}
                      {a.problem > 0 && <span className="block text-xs text-danger-ink">ติดปัญหารูป {fmt(a.problem)} งาน · {problemWhy(a)}</span>}
                      {a.in_progress > 0 && <span className="sm:hidden block text-xs text-muted">รอดำเนินการ {fmt(a.in_progress)} งาน</span>}
                      {a.other > 0 && <span className="block text-xs text-muted">กดไม่ใช้หรือพักไว้ {fmt(a.other)} งาน</span>}
                    </td>
                    <td className="hidden sm:table-cell py-2.5 px-4 text-right whitespace-nowrap">
                      {fmt(a.pictures)}
                      <span className="block text-xs text-muted">{pictureKinds(a)}</span>
                    </td>
                    <td className="py-2.5 px-2 sm:px-4 text-right">{fmt(a.sent)}</td>
                    <td className="py-2.5 px-2 sm:px-4 text-right font-semibold">{fmt(a.final)}</td>
                    <td className="py-2.5 px-2 sm:px-4 text-right">{dash(a.dup)}</td>
                    <td className="hidden sm:table-cell py-2.5 px-4 text-right">
                      {a.dup ? <span className={high ? 'inline-block rounded-full px-2 py-0.5 bg-warn-bg text-warn-ink font-medium' : ''}>{pct(a.dup, a.sent)}</span> : '–'}
                    </td>
                    <td className="hidden sm:table-cell py-2.5 px-4 text-right">{dash(a.in_progress)}</td>
                    <td className={`hidden sm:table-cell py-2.5 px-4 text-right ${a.problem ? 'text-danger-ink font-medium' : ''}`}>{dash(a.problem)}</td>
                  </tr>
                )
              })}
            </tbody>
          ))}
        </table>
      </div>
    </section>
  )
}

function AlbumButton({ album, pick, onAlbum }) {
  return (
    <button onClick={() => onAlbum(album)} aria-pressed={album === pick.album}
      className="min-h-11 sm:min-h-0 text-left hover:underline break-words">{album}</button>
  )
}

function Copies({ copies }) {
  const [open, setOpen] = useState(false)
  const [n, setN] = useState(20)
  if (!copies.length) return null
  const albums = new Set(copies.map((c) => c.album)).size
  return (
    <li className="border border-line rounded-xl p-3 flex flex-col gap-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="font-medium">ไฟล์รูปเดียวกันเป๊ะ ส่งมาซ้ำ <span className="text-danger-ink">{fmt(copies.length)} ใบ</span></p>
        <button onClick={() => setOpen((o) => !o)} aria-expanded={open} className="min-h-9 text-sm text-accent hover:underline">
          {open ? 'ซ่อนรายชื่อไฟล์' : 'ดูรายชื่อไฟล์'}
        </button>
      </div>
      <p className="text-sm text-ink-soft">
        ระบบตัดออกก่อนส่งให้ AI อ่าน จึงไม่เสียค่าอ่าน และไม่ได้นับเป็นงาน ส่วนใหญ่เกิดจาก LINE บันทึกรูปเดิมซ้ำ (ชื่อไฟล์ลงท้าย _1, _2)
        {albums > 1 ? ` · จาก ${fmt(albums)} อัลบั้ม` : ''} ไม่ต้องทำอะไร
      </p>
      {open && (
        <>
          <ul className="text-sm divide-y divide-line-soft border-t border-line-soft">
            {copies.slice(0, n).map((c, i) => (
              <li key={`${c.file}-${i}`} className="py-1.5 flex flex-wrap gap-x-2">
                {c.link ? <a href={c.link} target="_blank" rel="noreferrer" className="text-accent hover:underline">{c.file}</a> : <span>{c.file}</span>}
                <span className="text-muted break-all">= {c.same_as}</span>
              </li>
            ))}
          </ul>
          {n < copies.length && (
            <button onClick={() => setN((x) => x + 50)} className="self-start min-h-9 text-sm text-accent hover:underline">
              ดูเพิ่มอีก {fmt(Math.min(50, copies.length - n))} ใบ (จากทั้งหมด {fmt(copies.length)})
            </button>
          )}
        </>
      )}
    </li>
  )
}

const PAIRS = 20

/** Twenty pairs at a time: W51 had 867, and asking for all 1,700 pictures at once made the browser
 *  drop the report's own request ("เชื่อมต่อระบบไม่ได้"). */
function Pairs({ pairs, busy, onKeep }) {
  const [n, setN] = useState(PAIRS)
  return (
    <>
      <ul className="grid gap-3 md:grid-cols-2">
        {pairs.slice(0, n).map((p) => (
          <PairCard key={p.trip_id} p={p}>
            {p.restorable ? (
              <button onClick={() => onKeep(p)} disabled={busy}
                className="self-start min-h-10 px-3 rounded-lg border border-line hover:bg-ground text-sm disabled:opacity-50">
                ไม่ใช่งานซ้ำ · เก็บไว้
              </button>
            ) : (
              <p className="text-sm text-muted">เลขจองเดียวกับใบที่นับแล้ว ถ้าใบที่นับผิด ให้เอาใบนั้นออกจากงานก่อน</p>
            )}
          </PairCard>
        ))}
      </ul>
      {n < pairs.length && (
        <button onClick={() => setN((x) => x + PAIRS)} className="self-start min-h-11 sm:min-h-9 text-sm text-accent hover:underline">
          ดูเพิ่มอีก {fmt(Math.min(PAIRS, pairs.length - n))} เที่ยว (จากทั้งหมด {fmt(pairs.length)})
        </button>
      )}
    </>
  )
}

const EVERYONE = { admin: '', album: '' }

export default function DupAlbums({ onGo }) {
  const [week, setWeek] = useState('')
  const [d, setD] = useState(null)
  const [error, setError] = useState('')
  const [pick, setPick] = useState(EVERYONE)   // the album decides, else the Admin
  const [report, setReport] = useState(null)   // {week, r} or {week, error}
  const summary = useRef(null)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState(null)   // {text, warn}
  const ask = useConfirm()

  const load = useCallback((w) => api.duplicateWeek(w).then((r) => { setD(r); setError('') })
    .catch((e) => setError(e.message)), [])
  useEffect(() => { setPick(EVERYONE); setNote(null); load(week) }, [week, load])
  useEffect(() => {
    if (!d?.week) return undefined
    let live = true
    api.accountingAlbums(d.week).then((r) => { if (live) setReport({ week: d.week, r }) })
      .catch((e) => { if (live) setReport({ week: d.week, error: e.message }) })
    return () => { live = false }
  }, [d])
  useEffect(() => {
    if (pick.album) summary.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [pick.album])

  const toQueue = () => {
    try { sessionStorage.setItem('queue.only', 'dup') } catch { /* private window: the queue opens on every row */ }
    onGo?.('queue')
  }
  const keep = async (p) => {
    if (!(await ask({
      text: 'ไม่ใช่งานซ้ำ เก็บเที่ยวนี้ไว้?\n\nแถวจะกลับเข้าคิวตรวจ ให้คนกดอนุมัติอีกครั้ง',
      confirm: 'เก็บไว้',
    }))) return
    setBusy(true)
    api.restoreTrip(p.trip_id)
      .then((r) => {
        setNote(r.picture_returned === false ? { warn: true, text: PICTURE_NOT_RETURNED } : { text: 'เก็บไว้แล้ว แถวกลับเข้าคิวตรวจ' })
        load(d.week)
      })
      .catch((e) => setNote({ warn: true, text: `เก็บไม่สำเร็จ: ${e.message}` })).finally(() => setBusy(false))
  }

  const checked = async (group) => {
    if (!(await ask({
      text: `ดูรูปแล้ว ${group.length} เที่ยวนี้เป็นคนละเที่ยวกัน?\n\nชุดนี้จะไม่ขึ้นในหน้านี้อีก ทุกเที่ยวยังนับในไฟล์ลูกค้าเหมือนเดิม`,
      confirm: 'ดูแล้ว ไม่ซ้ำ',
    }))) return
    setBusy(true)
    api.markChecked(group.map((r) => r.trip_id))
      .then(() => { setNote({ text: 'บันทึกแล้ว ชุดนี้ไม่ซ้ำ' }); load(d.week) })
      .catch((e) => setNote({ warn: true, text: `บันทึกไม่สำเร็จ: ${e.message}` })).finally(() => setBusy(false))
  }

  if (error && !d) return <p className="text-sm text-danger-ink">โหลดไม่ได้: {error}</p>
  if (!d) return <p className="text-sm text-muted">กำลังโหลด…</p>
  if (!d.week) return <p className="text-sm text-muted">ยังไม่มีสัปดาห์ให้ดู</p>

  const { admin, album } = pick
  // pressing the picked album again lets it go; the report keeps showing the Admin it was on
  const pickAlbum = (name, underAdmin) => setPick({ admin: underAdmin, album: name === album ? '' : name })
  const rep = report?.week === d.week ? report : {}
  const ofAdmin = new Set(d.albums.filter((a) => a.admin === admin).map((a) => a.album))
  const mine = (x) => (album ? x.album === album : !admin || ofAdmin.has(x.album))
  const decide = d.decide.filter(mine)
  const removed = d.removed.filter(mine)
  const copies = d.copies.filter(mine)
  const groups = Object.entries(removed.reduce((g, p) => ({ ...g, [p.kind]: [...(g[p.kind] || []), p] }), {}))
  const out = d.removed.length + d.copies.length
  const albums = [...d.albums].reverse()                 // newest first
  const pending = d.decide.reduce((m, p) => ({ ...m, [p.album]: (m[p.album] || 0) + 1 }), {})

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-muted">งานซ้ำ · เที่ยวที่สัปดาห์ไหนนับไปแล้ว ส่งมาอีกนับเป็นซ้ำ · ข้อมูล ณ {d.as_of.slice(11)} น.</p>
          <h1 className="text-2xl sm:text-[28px] font-semibold tracking-tight">{wk(d.label)}</h1>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="เลือกสัปดาห์" className="flex gap-2 overflow-x-auto">
            {d.weeks.slice(0, 4).reverse().map((w) => {
              const on = w.date_from === d.week
              return (
                <button key={w.date_from} onClick={() => setWeek(w.date_from)} aria-pressed={on}
                  className={`shrink-0 min-h-10 px-4 rounded-full text-sm border ${on ? 'bg-ink text-white border-ink' : 'bg-white text-ink-soft border-line'}`}>
                  {wk(w.label)}{w.closed ? ' · ปิดแล้ว' : ''}
                </button>
              )
            })}
          </div>
          <div className="flex gap-2 flex-wrap">
            <a href={api.duplicateReportUrl(d.week)}
              className="min-h-10 px-4 rounded-lg border border-line bg-white hover:bg-ground text-sm flex items-center gap-2">
              <Icon name="download" size={18} />รายงาน Excel
            </a>
            <a href={api.accountingReportUrl(d.week)} title="รูปที่แต่ละ Admin ส่งมา งานที่ใช้ได้ และงานที่ใช้ไม่ได้พร้อมเหตุผล"
              className="min-h-10 px-4 rounded-lg border border-line bg-white hover:bg-ground text-sm flex items-center gap-2">
              <Icon name="download" size={18} />รายงานบัญชี (จ่าย Admin)
            </a>
          </div>
        </div>
      </div>

      {rep.error ? <p className="text-sm text-danger-ink">โหลดรายงานรายอัลบั้มไม่ได้: {rep.error}</p>
        : !rep.r ? <p className="text-sm text-muted">กำลังโหลดรายงานรายอัลบั้ม…</p> : (
          <>
            <AlbumReport r={rep.r} pick={pick} onAdmin={(a) => setPick({ admin: a, album: '' })} onAlbum={(a) => pickAlbum(a, admin)} />
            <DupSources ref={summary} s={summarize(rep.r, pick)} />
          </>
        )}

      <Verdict d={d} onQueue={toQueue} />

      <div className="grid grid-cols-3 gap-3 text-center">
        {[['นับในไฟล์ลูกค้า', d.approved, 'text-ink'], ['รอคนตัดสิน', d.decide.length, d.decide.length ? 'text-warn-ink' : 'text-ink'],
          ['ระบบตัดออกให้แล้ว', out, 'text-ink']].map(([label, v, tone]) => (
          <div key={label} className="bg-white border border-line rounded-xl px-2 py-3">
            <p className={`text-[22px] sm:text-[26px] leading-tight font-semibold tabular-nums ${tone}`}>{fmt(v)}</p>
            <p className="text-sm text-muted">{label}</p>
          </div>
        ))}
      </div>

      {(album || admin) && (
        <p className="text-sm flex flex-wrap items-center gap-2">
          <span className="bg-accent-bg rounded-full px-3 py-1">เฉพาะ{album ? `อัลบั้ม ${album}` : ` Admin ${admin}`}</span>
          <button onClick={() => setPick(EVERYONE)} className="min-h-11 sm:min-h-9 text-accent hover:underline">ดูทุกอัลบั้ม</button>
        </p>
      )}
      {note && (note.warn
        ? <p role="alert" className="text-sm text-warn-ink bg-warn-bg rounded-lg px-3 py-2">{note.text}</p>
        : <p role="status" className="text-sm text-ok-ink">{note.text}</p>)}

      {decide.length > 0 && (
        <Section title={`รอคนตัดสิน ${fmt(decide.length)} เที่ยว`}
          sub="ตรงกับเที่ยวที่นับไปแล้ว (เลขจอง หรือเส้นทาง ระยะ ยอด) แต่ระบบไม่ตัดเอง ถ้าเป็นเที่ยวเดียวกันให้กดไม่ใช้งานนี้ในคิวตรวจ ถ้าไม่ใช่ให้อนุมัติ">
          <ul className="grid gap-3 md:grid-cols-2">
            {decide.map((p) => (
              <PairCard key={p.trip_id} p={p}>
                <button onClick={toQueue} className="self-start min-h-10 px-3 rounded-lg border border-line hover:bg-ground text-sm">ตัดสินในคิวตรวจ</button>
              </PairCard>
            ))}
          </ul>
        </Section>
      )}

      {d.suspect.length > 0 && (
        <Section title={`เส้นทางและยอดตรงกัน ${fmt(d.suspect.length)} ชุด`}
          sub="ทุกเที่ยวในชุดอนุมัติแล้วและนับในไฟล์ลูกค้า อาจเป็นเที่ยวเดียวกันที่อ่านเลขจองเพี้ยน หรือคนนั่งเส้นทางประจำ ดูเลขจองในรูป ถ้าต่างกันเป็นคนละเที่ยว กด “ดูแล้ว ไม่ซ้ำ” ถ้าเป็นเที่ยวเดียวกัน แจ้งผู้ดูแลระบบ">
          <ul className="grid gap-3 md:grid-cols-2">
            {d.suspect.map((g) => (
              <SameRoute key={g.map((r) => r.trip_id).join(',')} group={g} busy={busy} onChecked={checked} />
            ))}
          </ul>
        </Section>
      )}

      <Section title={`ระบบตัดออกให้แล้ว ${fmt(removed.length + copies.length)} รายการ`}
        sub="ไม่ได้นับในไฟล์ลูกค้า ดูเพื่อยืนยันหรือแจ้งแอดมินเจ้าของอัลบั้ม ถ้าระบบตัดผิด กด “ไม่ใช่งานซ้ำ”">
        {removed.length + copies.length === 0 ? <p className="text-sm text-muted">ไม่มี</p> : (
          <ul className="flex flex-col gap-3">
            <Copies copies={copies} />
            {groups.map(([kind, ps]) => (
              <li key={kind} className="flex flex-col gap-2">
                <p className="font-medium">{reason(kind).title} <span className="text-danger-ink">{fmt(ps.length)} เที่ยว</span>
                  <span className="block text-sm font-normal text-ink-soft">{reason(kind).why}</span></p>
                <Pairs key={album || admin} pairs={ps} busy={busy} onKeep={keep} />
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title={`อัลบั้มสัปดาห์นี้ ${fmt(albums.length)} อัลบั้ม`} sub="ใช้แจ้งแอดมินว่าอัลบั้มไหนส่งงานซ้ำ กดชื่ออัลบั้มเพื่อดูเฉพาะอัลบั้มนั้น ช่องซ้ำที่นี่นับรูปไฟล์เดียวกันทีละรูป จึงอาจมากกว่ารายงานด้านบน">
        <div className="overflow-x-auto -mx-4 sm:mx-0">
          <table className="w-full text-sm tabular-nums">
            <thead>
              <tr className="text-left text-muted border-b border-line">
                <th className="font-normal py-2 px-4 sm:px-2">อัลบั้ม</th>
                <th className="font-normal py-2 px-2 text-right">อ่านแล้ว</th>
                <th className="font-normal py-2 px-2 text-right">ซ้ำ</th>
                <th className="font-normal py-2 px-2 text-right">% ซ้ำ</th>
                <th className="font-normal py-2 px-2 text-right">รออ่าน</th>
              </tr>
            </thead>
            <tbody>
              {albums.map((a) => (
                <tr key={a.album} className={`border-b border-line-soft ${a.album === album ? 'bg-accent-bg' : ''}`}>
                  <td className="py-2 px-4 sm:px-2">
                    <AlbumButton album={a.album} pick={pick} onAlbum={(x) => pickAlbum(x, '')} />
                    <span className="block text-xs text-muted">{when(a.first)}{a.with ? ` · ซ้ำกับ ${a.with}` : ''}</span>
                    {a.elsewhere ? (
                      <span className="block text-xs text-muted">
                        อีกส่วนอยู่ {a.elsewhere} · รวมทุกสัปดาห์ {fmt(a.real_all)} เที่ยว{a.ops != null ? ` จาก Ops ${fmt(a.ops)}` : ''}
                      </span>
                    ) : null}
                  </td>
                  <td className="py-2 px-2 text-right">{fmt(a.read)}</td>
                  <td className={`py-2 px-2 text-right font-semibold ${a.dup ? 'text-danger-ink' : pending[a.album] ? 'text-warn-ink' : 'text-ok-ink'}`}>
                    {a.dup ? fmt(a.dup) : pending[a.album] ? 'รอตัดสิน' : 'ไม่ซ้ำ'}
                    {a.dup && pending[a.album] ? <span className="block text-xs font-normal text-warn-ink">+ รอตัดสิน {fmt(pending[a.album])}</span> : null}
                  </td>
                  <td className="py-2 px-2 text-right">{a.pct != null ? `${(a.pct * 100).toFixed(1)}%` : ''}</td>
                  <td className="py-2 px-2 text-right">{a.waiting ? fmt(a.waiting) : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Section>
    </div>
  )
}
