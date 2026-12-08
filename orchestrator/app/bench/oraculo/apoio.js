// Apoio dos testes ocultos do benchmark (o agente não vê esta pasta: ela entra no repositório só no passo oracle).
import { createServer } from 'node:http'
import { createHandler } from '../src/app.js'

export async function withServer(fn) {
  const server = createServer(createHandler({ token: 't' }))
  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  const base = `http://127.0.0.1:${server.address().port}`
  try {
    await fn(base)
  } finally {
    server.close()
  }
}

export const auth = { Authorization: 'Bearer t' }
export const get = (base, path, headers = auth) => fetch(`${base}${path}`, { headers })
export const post = (base, path, body) =>
  fetch(`${base}${path}`, { method: 'POST', headers: { ...auth, 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
export const total = async (base, itens, cupom) => (await post(base, '/carrinho/total', { itens, ...(cupom ? { cupom } : {}) })).json()
