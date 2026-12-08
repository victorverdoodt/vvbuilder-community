// O navegador do MCP navegador (navegador_mcp.py): um Chromium do Playwright que fica aberto entre os pedidos, com uma
// página só. Lê um pedido JSON por linha na entrada ({id, acao, ...}) e responde uma linha ({id, ok, ...} ou
// {id, ok: false, erro}). Guarda os erros do console e as requests que falharam até o próximo pedido "avisos".

import { createInterface } from 'node:readline'
import { mkdirSync } from 'node:fs'
import path from 'node:path'

const pw = await import(process.env.PLAYWRIGHT_MODULE || 'playwright')
const chromium = pw.chromium ?? pw.default.chromium
const TEXTO_MAX = 12000
const ESPERA_MS = 15000

let browser, page
const avisos = []

async function pagina() {
  if (page && !page.isClosed()) return page
  // A aplicação está no próprio sandbox: direto, fora do proxy de saída do portão.
  browser ??= await chromium.launch({ args: ['--no-proxy-server'] })
  const context = await browser.newContext({ viewport: { width: 1366, height: 768 }, locale: 'pt-BR', timezoneId: 'America/Sao_Paulo' })
  page = await context.newPage()
  page.setDefaultTimeout(ESPERA_MS)
  page.on('console', (m) => { if (m.type() === 'error' || m.type() === 'warning') avisos.push(`console ${m.type()}: ${m.text()}`.slice(0, 500)) })
  page.on('pageerror', (e) => avisos.push(`erro na página: ${e.message}`.slice(0, 500)))
  page.on('requestfailed', (r) => avisos.push(`request falhou: ${r.method()} ${r.url()} (${r.failure()?.errorText ?? '?'})`.slice(0, 500)))
  page.on('response', (r) => { if (r.status() >= 400) avisos.push(`HTTP ${r.status()}: ${r.request().method()} ${r.url()}`.slice(0, 500)) })
  return page
}

const corta = (t) => (t.length > TEXTO_MAX ? `${t.slice(0, TEXTO_MAX)}\n… (+${t.length - TEXTO_MAX} caracteres)` : t)

async function ler(p, seletor) {
  const alvo = p.locator(seletor || 'body').first()
  // A árvore de acessibilidade é curta e diz o papel de cada coisa (botão, campo, link); sem ela, o texto.
  try {
    return corta(await alvo.ariaSnapshot())
  } catch {
    return corta((await alvo.innerText()).trim())
  }
}

const ACOES = {
  async abrir(p, { url }) {
    const r = await p.goto(url, { waitUntil: 'domcontentloaded' })
    await p.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {})
    return { status: r?.status() ?? null, url: p.url(), titulo: await p.title(), conteudo: await ler(p) }
  },
  async clicar(p, { seletor }) {
    await p.locator(seletor).first().click()
    await p.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {})
    return { url: p.url(), conteudo: await ler(p) }
  },
  async preencher(p, { seletor, valor }) {
    await p.locator(seletor).first().fill(String(valor ?? ''))
    return { url: p.url() }
  },
  async teclar(p, { tecla }) {
    await p.keyboard.press(tecla)
    await p.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {})
    return { url: p.url(), conteudo: await ler(p) }
  },
  async esperar(p, { seletor }) {
    await p.locator(seletor).first().waitFor()
    return { url: p.url(), conteudo: await ler(p, seletor) }
  },
  async ler(p, { seletor }) {
    return { url: p.url(), conteudo: await ler(p, seletor) }
  },
  async tela(p, { arquivo, seletor }) {
    mkdirSync(path.dirname(arquivo), { recursive: true })
    if (seletor) await p.locator(seletor).first().screenshot({ path: arquivo })
    else await p.screenshot({ path: arquivo, fullPage: true })
    return { arquivo }
  },
  async avisos() {
    return { avisos: avisos.splice(0) }
  },
}

const rl = createInterface({ input: process.stdin })
for await (const linha of rl) {
  if (!linha.trim()) continue
  let pedido
  try {
    pedido = JSON.parse(linha)
  } catch {
    continue
  }
  let resposta
  try {
    const acao = ACOES[pedido.acao]
    if (!acao) throw new Error(`ação desconhecida: ${pedido.acao}`)
    resposta = { id: pedido.id, ok: true, ...(await acao(await pagina(), pedido)) }
  } catch (e) {
    resposta = { id: pedido.id, ok: false, erro: String(e?.message ?? e).split('\n').slice(0, 6).join('\n') }
  }
  process.stdout.write(`${JSON.stringify(resposta)}\n`)
}
await browser?.close()
