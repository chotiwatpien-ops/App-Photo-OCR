// Errors the person can act on. The server's own message is kept when it sent one (they are
// written in Thai for people); a bare status or a dropped connection is said in plain words.
const PLAIN = {
  413: 'ไฟล์ใหญ่เกินไป ลองแบ่งส่งทีละน้อย',
  429: 'มีคนใช้งานพร้อมกันมาก รอสักครู่แล้วลองใหม่',
  500: 'ระบบขัดข้องชั่วคราว ลองใหม่อีกครั้ง ถ้ายังไม่ได้ให้แจ้งผู้ดูแลระบบ',
  502: 'ระบบกำลังเริ่มทำงานหรือขัดข้องชั่วคราว รอสักครู่แล้วลองใหม่',
  503: 'ระบบกำลังเริ่มทำงาน รอสักครู่แล้วลองใหม่',
  504: 'ระบบตอบช้าเกินไป ลองใหม่อีกครั้ง',
}

const fetch = (...args) => window.fetch(...args).catch(() => {
  throw new Error('เชื่อมต่อระบบไม่ได้ ตรวจอินเทอร์เน็ตแล้วลองใหม่')
})

async function handle(res) {
  if (!res.ok) {
    let msg = PLAIN[res.status] || (res.status >= 500 ? PLAIN[500] : `ทำไม่สำเร็จ (รหัส ${res.status})`)
    try {
      const j = await res.json()
      if (typeof j.detail === 'string') msg = j.detail
    } catch { /* keep the plain one */ }
    if (res.status === 401 && msg === 'login_required') {
      window.dispatchEvent(new Event('pocr:login-required'))
    }
    throw new Error(msg)
  }
  return res.json()
}

const json = (method, body) => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export function exportUrl({ dateFrom, dateTo, driver, jobId, committedOnly = true, status, q } = {}) {
  const p = new URLSearchParams()
  if (dateFrom) p.set('date_from', dateFrom)
  if (dateTo) p.set('date_to', dateTo)
  if (driver) p.set('driver', driver)
  if (jobId) p.set('job_id', jobId)
  // the ข้อมูล tab sends its own status and search, so the file holds exactly the rows on screen
  if (status) p.set('status', status)
  if (q) p.set('q', q)
  p.set('committed_only', committedOnly ? 'true' : 'false')
  return `/api/export?${p.toString()}`
}

// A restore answers 200 with picture_returned false when the web could not move the picture back
// (it has no Drive access of its own on some days). The row is back; the person has to hear the rest.
// "ถ้า": a row parked since the last round still has its picture in the rider's folder.
export const PICTURE_NOT_RETURNED = 'แถวกลับเข้าคิวตรวจแล้ว แต่ระบบย้ายรูปกลับเข้าโฟลเดอร์ไรเดอร์ให้ไม่ได้ — '
  + 'เปิดโฟลเดอร์ _ซ้ำ ของสัปดาห์นั้นบน Drive ถ้ารูปของเที่ยวนี้อยู่ในนั้น ให้ย้ายกลับเข้าโฟลเดอร์ของไรเดอร์เองก่อนปิดสัปดาห์ '
  + 'ไม่งั้นเที่ยวนี้จะไม่มีรูปส่งลูกค้า'

export const api = {
  health: () => fetch('/api/health').then(handle),
  me: () => fetch('/api/me').then(handle),
  login: (password) => fetch('/api/login', json('POST', { password })).then(handle),
  logout: () => fetch('/api/logout', { method: 'POST' }).then(handle),
  jobs: () => fetch('/api/jobs').then(handle),
  job: (id) => fetch(`/api/jobs/${id}`).then(handle),
  drivers: () => fetch('/api/drivers').then(handle),
  createJob: (formData) => fetch('/api/jobs', { method: 'POST', body: formData }).then(handle),
  patchTrip: (id, fields) => fetch(`/api/trips/${id}`, json('PATCH', fields)).then(handle),
  setNotUsed: (id) => fetch(`/api/trips/${id}/not-used`, { method: 'POST' }).then(handle),
  weeks: () => fetch('/api/weeks').then(handle),
  // ปิดสัปดาห์ = ส่งไฟล์ให้ลูกค้าแล้ว งานอัตโนมัติจะไม่แตะสัปดาห์นั้นอีก (เก็บกวาดรูปซ้ำ,
  // สร้างรูปส่งลูกค้าทับของเดิม) เปิดใหม่ได้ถ้ายังต้องแก้ต่อ
  closeWeek: (dateFrom, dateTo) =>
    fetch(`/api/weeks/${dateFrom}/close?date_to=${dateTo || ''}`, { method: 'POST' }).then(handle),
  reopenWeek: (dateFrom) => fetch(`/api/weeks/${dateFrom}/reopen`, { method: 'POST' }).then(handle),
  overview: (week) => fetch(`/api/overview?week=${week || ''}`).then(handle),
  // the close-week button: checks, a plan, then the real close — run by GitHub Actions,
  // progress read back from the database (close_week.py)
  closeWeekPage: (week) => fetch(`/api/close-week?week=${week || ''}`).then(handle),
  closeWeekRun: (id) => fetch(`/api/close-week/runs/${id}`).then(handle),
  closeWeekStart: (dateFrom, mode) =>
    fetch(`/api/close-week/${dateFrom}/${mode}`, { method: 'POST' }).then(handle),
  batches: () => fetch('/api/batches').then(handle),
  collectBatches: () => fetch('/api/batches/collect', { method: 'POST' }).then(handle),
  renameJobRider: (jobId, name) => fetch(`/api/jobs/${jobId}/rider`, json('PATCH', { name })).then(handle),
  ingestLive: () => fetch('/api/ingest/live').then(handle),
  triggerIngest: ({ forceWalk = false, cancelBatches = false } = {}) =>
    fetch(`/api/ingest/trigger?force_walk=${forceWalk}&cancel_batches=${cancelBatches}`, { method: 'POST' }).then(handle),
  // the two customer workbooks, rebuilt from the database right now and pushed to Drive —
  // without waiting for an ingest round (Ops, 2026-09-09)
  exportSync: () => fetch('/api/export/sync', { method: 'POST' }).then(handle),
  exportSyncStatus: () => fetch('/api/export/sync').then(handle),
  summary: (params = {}) => fetch(`/api/summary?${new URLSearchParams(params)}`).then(handle),
  trips: (params = {}) => fetch(`/api/trips?${new URLSearchParams(params)}`).then(handle),
  reviewQueue: () => fetch('/api/review-queue').then(handle),
  reviewQueueCount: () => fetch('/api/review-queue/count').then(handle),
  completeness: () => fetch('/api/completeness').then(handle),
  // the 'งานซ้ำ' tab — every album of a week and whether it repeats (from W39)
  duplicateAlbums: (week = '') => fetch(`/api/duplicates/albums?week=${week}`).then(handle),
  duplicateWeek: (week = '') => fetch(`/api/duplicates/week?week=${week}`).then(handle),
  duplicateReportUrl: (week) => `/api/duplicates/report.xlsx?week=${week}`,
  accountingReportUrl: (week) => `/api/accounting.xlsx?week=${week}`,
  accountingAlbums: (week) => fetch(`/api/accounting/albums?week=${week}`).then(handle),
  // the สรุปงาน tab — each Admin's work of one week and the file by Service Type
  weeklyReport: (week = '') => fetch(`/api/report/weekly?week=${week}`).then(handle),
  weekFileUrl: (week) => `/api/export/week?week=${week}`,
  spreadDates: (jobId, allRows = false) =>
    fetch(`/api/jobs/${jobId}/spread-dates?all_rows=${allRows}`, { method: 'POST' }).then(handle),
  approveTrip: (id) => fetch(`/api/trips/${id}/approve`, { method: 'POST' }).then(handle),
  approvePassing: (jobId) => fetch('/api/review-queue/approve-passing' + (jobId ? `?job_id=${jobId}` : ''), { method: 'POST' }).then(handle),
  notUsedNofare: (week) => fetch(`/api/review-queue/not-used-nofare?week=${week}`, { method: 'POST' }).then(handle),
  discarded: (everything = false) =>
    fetch(`/api/review-queue/discarded?everything=${everything}`).then(handle),
  clearDiscarded: () =>
    fetch('/api/review-queue/discarded/clear', { method: 'POST' }).then(handle),
  markChecked: (ids) => fetch('/api/duplicates/checked', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids }),
  }).then(handle),
  // ชุดเฉลย: the report of a week, and one turn of the check loop (answer in, next slip out)
  answerKeyReport: (week = '') => fetch(`/api/answer-key/report?week=${week}`).then(handle),
  answerKeyCheck: (week, checker, answer) =>
    fetch('/api/answer-key/check', json('POST', { week, checker, answer })).then(handle),
  restoreTrip: (id) => fetch(`/api/trips/${id}/restore`, { method: 'POST' }).then(handle),
  commit: (id, force = false) =>
    fetch(`/api/jobs/${id}/commit${force ? '?force=true' : ''}`, { method: 'POST' }).then(handle),
}

// The job that holds pictures not in a rider's folder yet is stored as '(รออ่าน)' (db.HOLDING_RIDER),
// but most of its rows have been read; what they wait for is the folder.
export const riderLabel = (name) => (name === '(รออ่าน)' ? 'กองพัก (รอลงโฟลเดอร์)' : name)
