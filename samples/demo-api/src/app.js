import { listarPedidos } from './pedidos.js'

function json(res, status, body) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(body))
}

/** Handler HTTP da API. Rotas em /pedidos exigem "Authorization: Bearer <API_TOKEN>". */
export function createHandler({ token }) {
  return (req, res) => {
    const url = new URL(req.url, 'http://localhost')
    if (req.method === 'GET' && url.pathname === '/health') return json(res, 200, { status: 'ok' })

    if (url.pathname.startsWith('/pedidos')) {
      if (req.headers.authorization !== `Bearer ${token}`) return json(res, 401, { erro: 'não autorizado' })
      if (req.method === 'GET' && url.pathname === '/pedidos') return json(res, 200, { itens: listarPedidos() })
    }

    json(res, 404, { erro: 'rota não encontrada' })
  }
}
