// A picture of one part of the page, to send on in LINE (Fiat 2026-12-16). No library: the element is
// copied with its computed styles into an SVG <foreignObject>, drawn on a canvas and saved as PNG.
// The Thai webfont is embedded as data URLs, or the picture would fall back to a system font.

const SKIP = '[data-capture-skip]'
let fontCss = null

async function dataUrl(url) {
  const blob = await fetch(url).then((r) => r.blob())
  return new Promise((ok) => { const f = new FileReader(); f.onload = () => ok(f.result); f.readAsDataURL(blob) })
}

/** The page's webfont rules with every font file inlined, fetched once. Call it when the page opens:
 * a phone opens its share sheet only for a few seconds after the tap, and the fonts take about five. */
export async function embeddedFonts() {
  if (fontCss !== null) return fontCss
  const links = [...document.querySelectorAll('link[rel="stylesheet"][href*="fonts.googleapis"]')]
  let css = ''
  try {
    for (const l of links) css += await fetch(l.href).then((r) => r.text())
    const urls = [...new Set([...css.matchAll(/url\((https:[^)]+)\)/g)].map((m) => m[1]))]
    const inlined = await Promise.all(urls.map(dataUrl))
    urls.forEach((u, i) => { css = css.split(u).join(inlined[i]) })
  } catch {
    css = '' // offline: the picture still draws, in a system font
  }
  fontCss = css
  return css
}

/** The clone of `el` with every element's computed style written inline, skipped parts removed.
 *  The styles hold fixed sizes, so `unfold` has hidden those parts first: no empty space stays. */
function styledClone(el) {
  const copy = el.cloneNode(true)
  const from = [el, ...el.querySelectorAll('*')]
  const to = [copy, ...copy.querySelectorAll('*')]
  from.forEach((src, i) => {
    const cs = getComputedStyle(src)
    const style = to[i].style
    for (const p of cs) style.setProperty(p, cs.getPropertyValue(p))
  })
  copy.querySelectorAll(SKIP).forEach((n) => n.remove())
  return copy
}

/** Lay `el` out at its full width while it is copied, without the skipped parts: nothing scrolls
 *  sideways, nothing is cut. */
function unfold(el) {
  const saved = [[el, el.style.cssText]]
  for (const n of el.querySelectorAll(SKIP)) {
    saved.push([n, n.style.cssText])
    n.style.display = 'none'
  }
  for (const n of el.querySelectorAll('*')) {
    if (/(auto|scroll|hidden)/.test(getComputedStyle(n).overflowX)) {
      saved.push([n, n.style.cssText])
      n.style.overflow = 'visible'
    }
  }
  el.style.width = `${Math.max(el.scrollWidth, el.offsetWidth)}px`
  return () => saved.reverse().forEach(([n, css]) => { n.style.cssText = css })
}

export async function pictureOf(el, { scale = 2, pad = 24 } = {}) {
  const fonts = await embeddedFonts()
  const restore = unfold(el)
  let copy, w, h
  try {
    w = el.scrollWidth + pad * 2
    h = el.scrollHeight + pad * 2
    copy = styledClone(el)
  } finally {
    restore()
  }
  const ground = getComputedStyle(document.body).backgroundColor
  const html = new XMLSerializer().serializeToString(copy)
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><foreignObject width="100%" height="100%">`
    + `<div xmlns="http://www.w3.org/1999/xhtml" style="padding:${pad}px;background:${ground}">`
    + `<style>${fonts.replace(/</g, '\\3c ')}</style>${html}</div></foreignObject></svg>`
  const img = new Image()
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`
  await img.decode()
  const canvas = document.createElement('canvas')
  canvas.width = w * scale
  canvas.height = h * scale
  const ctx = canvas.getContext('2d')
  ctx.scale(scale, scale)
  ctx.drawImage(img, 0, 0)
  return new Promise((ok, fail) => canvas.toBlob((b) => (b ? ok(b) : fail(new Error('ทำรูปไม่สำเร็จ'))), 'image/png'))
}

/** Share the picture where the device can (a phone: straight to LINE), else download it. */
export async function savePicture(el, fileName) {
  const blob = await pictureOf(el)
  const file = new File([blob], fileName, { type: 'image/png' })
  if (navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file], title: fileName.replace(/\.png$/, '') })
      return 'shared'
    } catch (e) {
      if (e?.name === 'AbortError') return 'cancelled'
    }
  }
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = fileName
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 10000)
  return 'downloaded'
}
