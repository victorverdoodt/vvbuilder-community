// Capturas de tela pedidas pelo agente (screenshots.py): abre cada página da aplicação rodando nos gates com o
// Playwright e salva a página inteira ou só um elemento. Recebe o caminho de um JSON com
// { baseUrl, outDir, capturas: [...] } e escreve na saída uma linha por captura ("ok <nome>" ou "erro <nome>: ...")
// e, na última linha, o JSON com o resultado de cada uma.

import { readFileSync } from 'node:fs'
import path from 'node:path'

const DEVICES = {
  desktop: { viewport: { width: 1366, height: 768 }, deviceScaleFactor: 1 },
  celular: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
}

const spec = JSON.parse(readFileSync(process.argv[2], 'utf8'))
// Um caminho em PLAYWRIGHT_MODULE (pacote CommonJS) chega como default.
const pw = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const chromium = pw.chromium ?? pw.default.chromium
const browser = await chromium.launch()
const results = []

for (const c of spec.capturas) {
  const device = DEVICES[c.dispositivo] ?? DEVICES.desktop
  const viewport = { width: c.largura ?? device.viewport.width, height: c.altura ?? device.viewport.height }
  const context = await browser.newContext({ ...device, viewport, locale: 'pt-BR', timezoneId: 'America/Sao_Paulo' })
  try {
    // Sessão de mentira (token no sessionStorage, preferência no localStorage) antes do primeiro script da página.
    if (c.localStorage || c.sessionStorage) {
      await context.addInitScript(([local, session]) => {
        for (const [k, v] of Object.entries(local ?? {})) localStorage.setItem(k, typeof v === 'string' ? v : JSON.stringify(v))
        for (const [k, v] of Object.entries(session ?? {})) sessionStorage.setItem(k, typeof v === 'string' ? v : JSON.stringify(v))
      }, [c.localStorage, c.sessionStorage])
    }
    // Respostas da API simuladas: a tela aparece com dados sem precisar do backend.
    for (const r of c.respostas ?? []) {
      await context.route(r.url, (route) => {
        if (r.metodo && route.request().method() !== r.metodo.toUpperCase()) return route.fallback()
        return route.fulfill({ status: r.status ?? 200, contentType: 'application/json', body: JSON.stringify(r.json ?? null) })
      })
    }
    const page = await context.newPage()
    page.setDefaultTimeout(15000)
    await page.goto(new URL(c.caminho, spec.baseUrl).href, { waitUntil: 'load' })
    await page.waitForLoadState('networkidle', { timeout: 10000 }).catch(() => {})
    for (const a of c.acoes ?? []) {
      if (a.clicar) await page.locator(a.clicar).first().click()
      else if (a.preencher) await page.locator(a.preencher[0]).first().fill(String(a.preencher[1]))
      else if (a.esperar) await page.locator(a.esperar).first().waitFor()
      else if (a.pausa) await page.waitForTimeout(Math.min(Number(a.pausa), 5000))
    }
    if (c.esperar) await page.locator(c.esperar).first().waitFor()
    await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {})
    const file = path.join(spec.outDir, `${c.nome}.png`)
    if (c.elemento) await page.locator(c.elemento).first().screenshot({ path: file, animations: 'disabled' })
    else await page.screenshot({ path: file, fullPage: c.paginaInteira !== false, animations: 'disabled' })
    results.push({ nome: c.nome, ok: true, arquivo: file })
    console.log(`ok ${c.nome}`)
  } catch (e) {
    const erro = String(e?.message ?? e).replace(/\x1b\[[0-9;]*m/g, '').split('\n').slice(0, 6).join('\n')
    results.push({ nome: c.nome, ok: false, erro })
    console.log(`erro ${c.nome}: ${erro}`)
  } finally {
    await context.close()
  }
}

await browser.close()
console.log(JSON.stringify(results))
