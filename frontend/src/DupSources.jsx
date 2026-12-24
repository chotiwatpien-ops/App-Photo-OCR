import { forwardRef, useEffect, useState } from 'react'
import { embeddedFonts, savePicture } from './capture.js'
import { countsLine, fmt, summaryText } from './dupSources.js'
import Icon from './Icon.jsx'

// "งานซ้ำนี้ซ้ำกับงานไหน วีคไหน" (Fiat 2026-12-24): the answer for one album, one Admin or everyone,
// to send on in LINE as a picture or as text. The parts add up to ซ้ำ in the report above it.

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch { /* an http page, or a browser that refuses: the old way below */ }
  const box = document.createElement('textarea')
  box.value = text
  box.readOnly = true                                // no keyboard popping up on a phone
  box.style.cssText = 'position:fixed;top:0;opacity:0'
  document.body.appendChild(box)
  box.select()
  try { return document.execCommand('copy') } catch { return false } finally { box.remove() }
}

const MAKING = 'กำลังทำรูป…'

function Lines({ lines }) {
  return lines.map((l) => (
    <tr key={l.name} className="border-t border-line-soft">
      <td className="py-1.5 pl-6 pr-2 break-words">{l.name}</td>
      <td className="py-1.5 pl-2 pr-3 text-right whitespace-nowrap">{fmt(l.trips)}</td>
    </tr>
  ))
}

const DupSources = forwardRef(function DupSources({ s }, card) {
  const [status, setStatus] = useState('')
  useEffect(() => { embeddedFonts() }, [])
  useEffect(() => { setStatus('') }, [s.title, s.week])

  const save = async () => {
    setStatus(MAKING)
    try {
      const how = await savePicture(card.current, s.fileName)
      setStatus(how === 'downloaded' ? 'บันทึกรูปแล้ว' : '')
    } catch (e) {
      setStatus(`ทำรูปไม่สำเร็จ: ${e.message}`)
    }
  }
  const copy = async () => setStatus((await copyText(summaryText(s))) ? 'คัดลอกแล้ว' : 'คัดลอกไม่ได้ ลองบันทึกเป็นรูปแทน')
  const button = 'min-h-11 px-4 rounded-lg border border-line bg-white hover:bg-ground text-sm flex items-center gap-2 disabled:opacity-60'

  return (
    <section ref={card} aria-labelledby="dup-sources" className="scroll-mt-4 w-full max-w-2xl bg-white border border-line rounded-xl p-4 sm:p-5 flex flex-col gap-3">
      <div>
        <h2 id="dup-sources" className="text-sm text-muted">ซ้ำกับงานไหน วีคไหน</h2>
        <p className="text-xl font-semibold break-words">{s.title}</p>
        <p className="text-sm text-ink-soft flex flex-wrap items-center gap-x-2 gap-y-1">
          {s.week}
          {!s.closed && <span className="text-xs font-medium rounded-full px-2.5 py-0.5 whitespace-nowrap bg-warn-bg text-warn-ink">ยอดชั่วคราว</span>}
          <span className="text-muted">ข้อมูล ณ {s.asOf} น.</span>
        </p>
        <p className="font-medium mt-1.5">{countsLine(s)}</p>
      </div>
      <div data-capture-skip className="flex flex-wrap items-center gap-2">
        <button onClick={save} disabled={status === MAKING} className={button}><Icon name="download" size={18} />บันทึกเป็นรูป</button>
        <button onClick={copy} className={button}><Icon name="dups" size={18} />คัดลอกข้อความ</button>
        <span role="status" className="text-sm text-muted">{status}</span>
      </div>

      {s.dup === 0 ? <p className="text-sm text-ok-ink">ไม่มีงานซ้ำ</p> : (
        <table className="w-full text-sm tabular-nums border border-line">
          <thead className="sr-only"><tr><th scope="col">ซ้ำกับ</th><th scope="col">งาน</th></tr></thead>
          {s.weeks.map((w) => (
            <tbody key={w.title} className="border-b border-line">
              <tr className="bg-ground">
                <th scope="rowgroup" className="py-2 px-3 text-left font-semibold">{w.title}</th>
                <td className="py-2 pl-2 pr-3 text-right font-semibold whitespace-nowrap">{fmt(w.trips)} งาน</td>
              </tr>
              <Lines lines={w.lines} />
            </tbody>
          ))}
          <tfoot>
            <tr>
              <th scope="row" className="py-2 px-3 text-left font-semibold">รวมซ้ำ</th>
              <td className="py-2 pl-2 pr-3 text-right font-semibold whitespace-nowrap">{fmt(s.dup)} งาน</td>
            </tr>
          </tfoot>
        </table>
      )}

      {s.notes.map((n) => (
        <div key={n.title} className="text-sm text-ink-soft">
          <p>{n.title}</p>
          {n.lines.length > 0 && <table className="w-full tabular-nums"><tbody><Lines lines={n.lines} /></tbody></table>}
        </div>
      ))}
    </section>
  )
})

export default DupSources
