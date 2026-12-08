import { calcularTotal } from './carrinho.js'
import { novosDados } from './dados.js'
import { prazoDeEntrega } from './entrega.js'
import { ErroDeValidacao } from './erros.js'
import { buscarPedido, criarPedido, listarPedidos } from './pedidos.js'

function json(res, status, body) {
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8' })
  res.end(JSON.stringify(body))
}

async function corpo(req) {
  let texto = ''
  for await (const parte of req) texto += parte
  try {
    return texto ? JSON.parse(texto) : {}
  } catch {
    throw new ErroDeValidacao('JSON inválido')
  }
}

const inteiro = (valor, padrao) => (valor == null || valor === '' ? padrao : Number(valor))

/**
 * Handler HTTP da API. Tudo fora de /health exige "Authorization: Bearer <token>".
 * Cada handler tem os próprios dados em memória (novosDados).
 */
export function createHandler({ token, dados = novosDados() }) {
  async function rota(req, res, url) {
    if (req.method === 'GET' && url.pathname === '/health') return json(res, 200, { status: 'ok' })
    if (req.headers.authorization !== `Bearer ${token}`) return json(res, 401, { erro: 'não autorizado' })

    if (req.method === 'GET' && url.pathname === '/produtos') return json(res, 200, { itens: dados.produtos })
    if (req.method === 'GET' && url.pathname === '/pedidos') {
      const q = url.searchParams
      return json(res, 200, listarPedidos(dados, { status: q.get('status'), pagina: inteiro(q.get('pagina'), 1), tamanho: inteiro(q.get('tamanho'), 20) }))
    }
    if (req.method === 'POST' && url.pathname === '/pedidos') return json(res, 201, criarPedido(dados, await corpo(req)))
    const porId = url.pathname.match(/^\/pedidos\/([^/]+)$/)
    if (req.method === 'GET' && porId) {
      let id
      try {
        id = decodeURIComponent(porId[1])
      } catch {
        return json(res, 400, { erro: 'id inválido' })
      }
      const pedido = buscarPedido(dados, id)
      return pedido ? json(res, 200, pedido) : json(res, 404, { erro: 'pedido não encontrado' })
    }
    if (req.method === 'POST' && url.pathname === '/carrinho/total') {
      const b = await corpo(req)
      return json(res, 200, calcularTotal(dados, b.itens, b.cupom))
    }
    if (req.method === 'GET' && url.pathname === '/entrega/prazo') {
      const q = url.searchParams
      return json(res, 200, { data: prazoDeEntrega(q.get('data'), inteiro(q.get('dias'), NaN)) })
    }
    return json(res, 404, { erro: 'rota não encontrada' })
  }

  return (req, res) => {
    const url = new URL(req.url, 'http://localhost')
    rota(req, res, url).catch((e) => {
      if (e instanceof ErroDeValidacao) return json(res, e.status, { erro: e.message })
      console.error(e)
      json(res, 500, { erro: 'erro interno' })
    })
  }
}
