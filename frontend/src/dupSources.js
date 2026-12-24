// ซ้ำกับงานไหน วีคไหน: the numbers and the words of the summary, worked out once, so the card, its
// picture and the text for LINE cannot say different things.

export const fmt = (n) => (n ?? 0).toLocaleString('th-TH')
export const TH_MONTHS = ['ม.ค.', 'ก.พ.', 'มี.ค.', 'เม.ย.', 'พ.ค.', 'มิ.ย.', 'ก.ค.', 'ส.ค.', 'ก.ย.', 'ต.ค.', 'พ.ย.', 'ธ.ค.']
export const when = (s) => {
  if (!s) return ''
  const d = new Date(String(s).replace(' ', 'T'))
  if (Number.isNaN(d.getTime())) return s
  return `${d.getDate()} ${TH_MONTHS[d.getMonth()]} ${d.toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' })}`
}

const DAY = 86400000
const TOP = 5                                        // albums the text names per week
const utc = (monday) => Date.parse(`${monday}T00:00:00Z`)

/** '2026-12-14' → 'WK51'. The week belongs to the year of its Thursday (ISO), so 28 Dec 2026 is
 *  WK53 and 4 Jan 2027 is WK01. */
export function weekName(monday) {
  const thursday = utc(monday) + 3 * DAY
  const jan1 = Date.UTC(new Date(thursday).getUTCFullYear(), 0, 1)
  return `WK${String(Math.floor((thursday - jan1) / (7 * DAY)) + 1).padStart(2, '0')}`
}

/** '14–20 ธ.ค.', and '30 พ.ย.–6 ธ.ค.' when the week runs into the next month. */
export function weekRange(monday) {
  const a = new Date(utc(monday)), b = new Date(utc(monday) + 6 * DAY)
  const month = (d) => TH_MONTHS[d.getUTCMonth()]
  return `${a.getUTCDate()}${month(a) === month(b) ? '' : ` ${month(a)}`}–${b.getUTCDate()} ${month(b)}`
}

export const weekLabel = (monday) => `${weekName(monday)} (${weekRange(monday)})`

const sum = (list, k) => list.reduce((t, x) => t + x[k], 0)
const most = (a, b) => b.trips - a.trips

function lineName(s) {
  if (s.same) return s.copy ? 'ในอัลบั้มเดียวกัน (รูปไฟล์เดียวกัน ส่งซ้ำ)' : 'ในอัลบั้มเดียวกัน'
  if (s.album) return s.album
  return s.copy ? 'รูปที่เคยส่งแล้ว (ไม่มีชื่ออัลบั้ม)' : 'งานเก่า (ไม่มีชื่ออัลบั้ม)'
}

function weekTitle(s, thisWeek) {
  if (s.week) return s.week === thisWeek ? 'ซ้ำกันเองในวีคนี้' : `ซ้ำกับ ${weekLabel(s.week)}`
  return s.copy ? 'รูปไฟล์เดียวกัน ส่งซ้ำ' : 'ระบบหาใบเดิมไม่เจอ'
}

/** Source lines of any number of albums → [{title, trips, lines: [{name, album, trips}]}], one per
 *  week of the trip already counted, the week with the most first. */
function byWeek(sources, thisWeek) {
  const weeks = new Map()
  for (const s of sources) {
    const title = weekTitle(s, thisWeek)
    if (!weeks.has(title)) weeks.set(title, { title, trips: 0, lines: new Map() })
    const w = weeks.get(title)
    w.trips += s.trips
    if (!s.week && !s.copy) continue                 // no original: the title says all there is
    const name = lineName(s)
    const line = w.lines.get(name) || { name, album: !s.same && !!s.album, trips: 0 }
    line.trips += s.trips
    w.lines.set(name, line)
  }
  return [...weeks.values()].map((w) => ({ ...w, lines: [...w.lines.values()].sort(most) })).sort(most)
}

/** Albums whose repeats another week's report counts: told beside the total, never added to it. */
function notCounted(carried) {
  const filed = carried.filter((c) => c.first_week), never = carried.filter((c) => !c.first_week)
  const out = []
  if (filed.length) {
    out.push({
      title: `อีก ${fmt(sum(filed, 'dup'))} งานซ้ำ นับอยู่ในรายงานของวีคแรกที่ส่งอัลบั้ม ไม่รวมในยอดนี้`,
      lines: filed.map((c) => ({ name: `${c.album} (รายงาน ${weekName(c.first_week)})`, album: true, trips: c.dup })),
    })
  }
  if (never.length) {
    out.push({ title: `อีก ${fmt(sum(never, 'dup'))} งานซ้ำ จากอัลบั้มที่มีแต่รูปไฟล์ซ้ำ ไม่รวมในยอดนี้`, lines: [] })
  }
  return out
}

/** Everything the summary says for what is picked: an album, else an Admin, else everyone. */
export function summarize(report, { admin, album }) {
  const elsewhere = album && report.carried.find((c) => c.album === album)
  const albums = report.admins.flatMap((g) => g.albums.filter((a) => (album ? a.album === album : !admin || g.admin === admin)))
  const picked = elsewhere ? [elsewhere] : albums
  const week = weekName(report.d_from)
  const notes = album ? [] : notCounted(report.carried.filter((c) => !admin || c.admin === admin))
  if (elsewhere) {
    notes.push({
      title: elsewhere.first_week
        ? `ยอดนี้นับในรายงาน ${weekName(elsewhere.first_week)} ซึ่งเป็นวีคแรกของอัลบั้ม ไม่รวมในยอดของ ${week}`
        : `อัลบั้มนี้มีแต่รูปไฟล์ซ้ำ ไม่มีงานที่ลงไฟล์ จึงไม่รวมในยอดของ ${week}`,
      lines: [],
    })
  }
  return {
    title: album || (admin ? `Admin ${admin}` : 'ทุก Admin'),
    week: weekLabel(report.d_from),
    fileName: pictureName(week, album || admin || 'ทุก Admin'),
    asOf: when(report.made_at),
    closed: report.closed,
    sent: albums.length ? sum(albums, 'sent') : null,
    final: albums.length ? sum(albums, 'final') : null,
    dup: sum(picked, 'dup'),
    weeks: byWeek(picked.flatMap((a) => a.sources), report.d_from),
    notes,
  }
}

/** A name every phone and Windows accepts: albums are named by hand and hold '/', ':' and quotes. */
function pictureName(week, what) {
  const safe = what.replace(/[\\/:*?"<>|\p{Cc}]+/gu, ' ').replace(/\s+/g, ' ').trim().slice(0, 60)
  return `งานซ้ำ-${week}-${safe}.png`
}

export const countsLine = (s) => [s.sent != null && `ส่งมา ${fmt(s.sent)} งาน`, s.final != null && `ได้งาน ${fmt(s.final)}`,
  `ซ้ำ ${fmt(s.dup)} งาน`].filter(Boolean).join(' · ')

/** A long week's albums past the first five in one line. */
function folded(lines) {
  const rest = lines.filter((l) => l.album).slice(TOP)
  const out = lines.filter((l) => !rest.includes(l)).map((l) => `• ${l.name}: ${fmt(l.trips)} งาน`)
  if (rest.length) out.push(`• อื่น ๆ ${fmt(rest.length)} อัลบั้ม ${fmt(sum(rest, 'trips'))} งาน`)
  return out
}

/** The summary as plain text to paste in LINE. */
export function summaryText(s) {
  const out = [`งานซ้ำ ${s.title}`, s.week]
  if (!s.closed) out.push(`ยอดชั่วคราว ณ ${s.asOf} น.`)
  out.push(countsLine(s))
  if (!s.dup) out.push('ไม่มีงานซ้ำ')
  for (const w of s.weeks) out.push('', `${w.title}: ${fmt(w.trips)} งาน`, ...folded(w.lines))
  if (s.dup) out.push('', `รวมซ้ำ ${fmt(s.dup)} งาน`)
  for (const n of s.notes) out.push('', n.title, ...folded(n.lines))
  return out.join('\n')
}
